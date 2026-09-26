"""OpenAlex: 免费 CC0 快照 (S3) 与 REST API.

两条支线:

- **快照** ``openalex.s3.amazonaws.com/data/jsonl/works/updated_date=YYYY-MM-DD/part_NNNN.gz``
  —— gzip JSONL, 一行一记录, 单 part 最多 40 万条, works 共 458 个日期分区 / 659 GB。
  增量只下 ``updated_date > 水位线`` 的分区 (实测同一 work 只在一处分区)。
- **REST API** —— 单条查询与按 ID 批量查询, ``per-page`` 上限 200。

⚠️ **``ids`` 字段里没有 PMCID, 也没有 arXiv ID**。实测真实 jsonl 只有
``openalex`` / ``doi`` / ``mag`` / ``pmid`` (偶见 ``openalex_curation``);
``has_pmcid`` 与 ``ids.pmcid`` 两个 filter 也存在但**恒空**。PMCID 只能从
``locations[].id`` 的 ``oai:pubmedcentral.nih.gov:<n>`` 解析, 覆盖率不保证
(实测最新分区样本 1.86%)。**PMCID 必须以 Europe PMC 为准。**

⚠️ ``best_oa_location.pdf_url`` 的实得率只有 67% —— 「OA 标记」不等于「能拿到直链」,
所以要有回退链 (OpenAlex → Unpaywall → Europe PMC → CORE)。

⚠️ **jsonl 的单行可能很大** (references 字段)。逐行解析、逐行产出, 不把整个分区
读进内存。
"""

from __future__ import annotations

import gzip
import io
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pmhub.services.net import FetchError, TransientError

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

S3_BASE = "https://openalex.s3.amazonaws.com"
API_BASE = "https://api.openalex.org"

MANIFEST_PATH = "/data/jsonl/works/manifest.json"
DELETED_IDS_PATH = "/data/jsonl/works/deleted_ids.csv.gz"
WORKS_PREFIX = "data/jsonl/works/"

S3_ENDPOINT = "openalex-s3"
API_ENDPOINT = "openalex-api"

MAX_PER_PAGE = 200
OPENALEX_ID = "https://openalex.org/"
DEFAULT_PART = "part_0000.gz"

# 合法 filter 键 —— 实测 ``ids.pmcid`` 与 ``ids.arxiv`` 存在但恒空 / 非法
_FILTER_SCHEMES = frozenset({"doi", "pmid", "mag", "openalex"})
_NOT_FOUND_STATUS = 404
_PARTITION_MARKER = "updated_date="

__all__ = [
    "OAIds",
    "OALocation",
    "OAWork",
    "fetch_deleted_ids",
    "fetch_manifest",
    "get_work_by_doi",
    "iter_partition",
    "iter_works_by_ids",
    "list_partitions",
    "parse_oa_work",
]


@dataclass(frozen=True, slots=True)
class OAIds:
    """``works`` 记录的 ``ids`` 字段.

    ⚠️ 实测只有 ``openalex`` / ``doi`` / ``mag`` / ``pmid`` 这几个键。
    **没有 pmcid, 没有 arxiv** —— 别指望从这里拿 PMCID。
    """

    openalex: str
    doi: str | None
    mag: str | None
    pmid: str | None


@dataclass(frozen=True, slots=True)
class OALocation:
    """``locations[]`` / ``best_oa_location`` 的一条.

    ``id`` 可能是 ``oai:pubmedcentral.nih.gov:<n>`` / ``doi:...`` / 机构库的
    ``oai:<repo>:<id>`` —— 本模块**只如实地保留**, 不在这里转成 PMCID
    (归一与映射是 ``ingest/`` 的事)。
    """

    id: str | None
    is_oa: bool
    pdf_url: str | None
    landing_page_url: str | None
    license: str | None
    version: str | None

    @property
    def is_pubmedcentral(self) -> bool:
        """``id`` 是不是 PubMed Central 的 OAI 标识."""
        return (self.id or "").startswith("oai:pubmedcentral.nih.gov:")


@dataclass(frozen=True, slots=True)
class OAWork:
    """``works`` 记录里与 ID 图谱相关的部分.

    类名**不叫 ``Work``** —— 虽然源的实体就叫 works, 但 ``services/`` 层不得出现
    ``work`` 这个标识符 (契约 §3.1 用整词匹配强制), 以免与业务模型里的 work
    混为一谈。``OA`` 前缀与本模块的 :class:`OALocation` 一致。
    """

    id: str
    ids: OAIds
    title: str | None
    publication_year: int | None
    type: str | None
    is_oa: bool
    oa_status: str | None
    best_oa_location: OALocation | None
    locations: tuple[OALocation, ...]

    @property
    def openalex_id(self) -> str:
        """裸的 OpenAlex ID (``W123``), 剥掉 URL 前缀."""
        return self.id.removeprefix(OPENALEX_ID)

    @property
    def pmcid_oid(self) -> str | None:
        """第一个 PubMed Central 形式的 location id (原始形态, 未转 PMCID)."""
        for location in self.locations:
            if location.is_pubmedcentral:
                return location.id
        return None


@dataclass(frozen=True, slots=True)
class PartitionFile:
    """manifest 里的一个 part."""

    partition: str
    path: str
    size: int
    record_count: int

    @property
    def dated(self) -> str:
        """分区里的日期 (``updated_date=`` 之后的部分)."""
        return self.partition.removeprefix(_PARTITION_MARKER)


@dataclass(frozen=True, slots=True)
class Manifest:
    """works 的 manifest (发布日 + 全部 part)."""

    date: str
    entity: str
    record_count: int
    content_length: int
    files: tuple[PartitionFile, ...]

    @property
    def partitions(self) -> tuple[str, ...]:
        """全部分区名, 升序去重."""
        return tuple(sorted({item.partition for item in self.files}))


def fetch_manifest(http: HttpTransport, *, endpoint: str = S3_ENDPOINT) -> Manifest:
    """取 works 的 manifest (一份 659 GB 的全景).

    Args:
        http: 传输层客户端.
        endpoint: 端点名.

    Returns:
        解析后的 :class:`Manifest`.

    Raises:
        FetchError: 响应体不是预期的 JSON 形状.
    """
    payload = http.get_json(MANIFEST_PATH, endpoint=endpoint)
    if not isinstance(payload, dict):
        msg = "openalex manifest is not an object"
        raise FetchError(msg, url=MANIFEST_PATH, body=repr(payload)[:256].encode())
    files = payload.get("files")
    if not isinstance(files, list):
        msg = "openalex manifest has no files array"
        raise FetchError(msg, url=MANIFEST_PATH, body=repr(payload)[:256].encode())
    date = payload.get("date")
    count = payload.get("record_count")
    length = payload.get("content_length")
    return Manifest(
        date=date if isinstance(date, str) else "",
        entity=_text(payload.get("entity")),
        record_count=count if isinstance(count, int) else 0,
        content_length=length if isinstance(length, int) else 0,
        files=tuple(item for raw in files if (item := _partition_file(raw)) is not None),
    )


def list_partitions(http: HttpTransport, *, endpoint: str = S3_ENDPOINT) -> tuple[str, ...]:
    """列出 works 的 ``updated_date`` 分区 (实测 458 个).

    Returns:
        分区名 (如 ``updated_date=2026-09-22``), 升序.
    """
    return fetch_manifest(http, endpoint=endpoint).partitions


def iter_partition(
    http: HttpTransport,
    partition: str,
    *,
    parts: int | None = None,
    endpoint: str = S3_ENDPOINT,
) -> Iterator[OAWork]:
    """流式遍历一个分区.

    逐行读、逐行产出, **内存不随分区大小增长** —— 单 part 最多 40 万条, 单行
    可能很大 (references 字段), 所以不做任何全量缓冲。

    Args:
        http: 传输层客户端.
        partition: 分区名 (如 ``updated_date=2026-09-22``).
        parts: 最多读多少个 part; ``None`` 表示全部.
        endpoint: 端点名.

    Yields:
        逐条 :class:`OAWork`.

    Raises:
        TransientError: 解压后一行都没有 (多半是网关错误页).
    """
    paths = _partition_paths(http, partition, endpoint=endpoint)
    for count, path in enumerate(paths, start=1):
        yield from _iter_part(http, path, endpoint=endpoint)
        if parts is not None and count >= parts:
            return


def iter_works_by_ids(
    http: HttpTransport,
    scheme: str,
    values: Sequence[str],
    *,
    per_page: int = MAX_PER_PAGE,
    endpoint: str = API_ENDPOINT,
) -> Iterator[OAWork]:
    """按 ID 批量查 (``filter=ids.pmid:1|2|3``).

    ``per-page`` 上限实测 200。``scheme`` 只允许 ``ids`` 里真实存在的键 ——
    ``pmcid`` / ``arxiv`` 不是合法 filter, 传了会被源拒绝。

    Args:
        http: 传输层客户端.
        scheme: ``doi`` / ``pmid`` / ``mag`` / ``openalex``.
        values: 待查的值 (按 ``per_page`` 分批).
        per_page: 每批多少个值, 上限 200.
        endpoint: 端点名.

    Yields:
        逐条 :class:`OAWork`.

    Raises:
        ValueError: ``scheme`` 不是合法 filter 键, 或 ``per_page`` 越界.
    """
    if scheme not in _FILTER_SCHEMES:
        msg = f"{scheme!r} is not a valid ids filter; use one of {sorted(_FILTER_SCHEMES)}"
        raise ValueError(msg)
    if not 1 <= per_page <= MAX_PER_PAGE:
        msg = f"per_page must be within 1..{MAX_PER_PAGE}, got {per_page}"
        raise ValueError(msg)
    for start in range(0, len(values), per_page):
        chunk = [value for value in values[start : start + per_page] if value]
        if not chunk:
            continue
        url = _filter_url(scheme, chunk, per_page)
        yield from _iter_results(http, url, endpoint=endpoint)


def get_work_by_doi(
    http: HttpTransport,
    doi: str,
    *,
    endpoint: str = API_ENDPOINT,
) -> OAWork | None:
    """按 DOI 查单条. 不存在返回 ``None``.

    源的 404 响应体带 ``{"error": "Record not found"}`` —— 那才是「不存在」;
    其余 404 (例如路径打错) 照常冒泡。
    """
    url = f"/works/doi:{doi}"
    try:
        payload = http.get_json(url, endpoint=endpoint)
    except FetchError as exc:
        if exc.status == _NOT_FOUND_STATUS and _is_record_not_found(exc.body):
            logger.debug("%s: no OpenAlex record", doi)
            return None
        raise
    return parse_oa_work(payload)


def fetch_deleted_ids(http: HttpTransport, dest: Path, *, endpoint: str = S3_ENDPOINT) -> Path:
    """下载 ``deleted_ids.csv.gz`` (168 MB) 到 ``dest``.

    表头是 ``work_id,deleted_date``。OpenAlex 会**合并重复记录并删掉旧的 work_id**,
    所以增量同步必须处理这张删除表, 否则会留下永不消失的幽灵记录。
    """
    return http.stream_to(DELETED_IDS_PATH, dest, endpoint=endpoint)


def parse_oa_work(record: object) -> OAWork:
    """把一条 jsonl / API 记录转成 :class:`OAWork`.

    只挑需要的键 —— ``referenced_works`` / ``abstract_inverted_index`` 这类大字段
    在调用方就不该进内存。
    """
    if not isinstance(record, dict):
        msg = "work record is not an object"
        raise FetchError(msg, url=API_BASE, body=repr(record)[:128].encode())
    ids = _mapping(record.get("ids"))
    access = _mapping(record.get("open_access"))
    year = record.get("publication_year")
    return OAWork(
        id=_text(record.get("id")) or _text(record.get("display_name")),
        ids=OAIds(
            openalex=_text(ids.get("openalex")),
            doi=_text(ids.get("doi")) or None,
            mag=_text(ids.get("mag")) or None,
            pmid=_text(ids.get("pmid")) or None,
        ),
        title=_text(record.get("title")) or _text(record.get("display_name")) or None,
        publication_year=year if isinstance(year, int) and not isinstance(year, bool) else None,
        type=_text(record.get("type")) or None,
        is_oa=access.get("is_oa") is True,
        oa_status=_text(access.get("oa_status")) or None,
        best_oa_location=_location(record.get("best_oa_location")),
        locations=tuple(
            location
            for item in _as_list(record.get("locations"))
            if (location := _location(item)) is not None
        ),
    )


def _partition_paths(http: HttpTransport, partition: str, *, endpoint: str) -> tuple[str, ...]:
    """取该分区下的 part 路径 (从 manifest 里挑), 拿不到就给默认的 part_0000."""
    try:
        manifest = fetch_manifest(http, endpoint=endpoint)
    except FetchError as exc:
        logger.warning("manifest unavailable (%s), falling back to the first part", exc)
        return (f"{WORKS_PREFIX}{partition}/{DEFAULT_PART}",)
    found = tuple(item.path for item in manifest.files if item.partition == partition)
    if not found:
        return (f"{WORKS_PREFIX}{partition}/{DEFAULT_PART}",)
    return found


def _iter_part(http: HttpTransport, path: str, *, endpoint: str) -> Iterator[OAWork]:
    """流式读一个 part (gzip JSONL)."""
    with (
        http.open_stream("/" + path, endpoint=endpoint) as raw,
        gzip.GzipFile(fileobj=raw) as gz,
    ):
        text = io.TextIOWrapper(gz, encoding="utf-8", errors="replace")
        seen = False
        for line in text:
            stripped = line.strip()
            if not stripped:
                continue
            seen = True
            try:
                record = json.loads(stripped)
            except json.JSONDecodeError:
                logger.warning("skipping malformed jsonl line in %s", path)
                continue
            yield parse_oa_work(record)
        if not seen:
            msg = "empty partition (gzip stream produced no lines)"
            raise TransientError(msg, url=path)


def _iter_results(http: HttpTransport, url: str, *, endpoint: str) -> Iterator[OAWork]:
    """按 ``cursor`` 翻页取 ``/works`` 的结果."""
    cursor = "*"
    while True:
        payload = http.get_json(f"{url}&cursor={cursor}", endpoint=endpoint)
        if not isinstance(payload, dict):
            msg = "works payload is not an object"
            raise FetchError(msg, url=url, body=repr(payload)[:256].encode())
        results = payload.get("results")
        if not isinstance(results, list):
            msg = "works payload has no results array"
            raise FetchError(msg, url=url, body=repr(payload)[:256].encode())
        for item in results:
            yield parse_oa_work(item)
        next_cursor = _mapping(payload.get("meta")).get("next_cursor")
        if not results or not isinstance(next_cursor, str) or next_cursor == cursor:
            return
        cursor = next_cursor


def _partition_file(raw: object) -> PartitionFile | None:
    if not isinstance(raw, dict):
        logger.debug("skipping non-dict manifest entry")
        return None
    url = raw.get("url")
    if not isinstance(url, str):
        logger.debug("skipping manifest entry without url")
        return None
    partition = _partition_of(url)
    if partition is None:
        logger.debug("skipping manifest entry outside a partition: %r", url)
        return None
    meta = _mapping(raw.get("meta"))
    size = meta.get("content_length")
    count = meta.get("record_count")
    return PartitionFile(
        partition=partition,
        path=url.removeprefix("s3://openalex/"),
        size=size if isinstance(size, int) else 0,
        record_count=count if isinstance(count, int) else 0,
    )


def _partition_of(url: str) -> str | None:
    """从 ``s3://openalex/data/jsonl/works/updated_date=.../part_0000.gz`` 取分区名."""
    head = url.find(_PARTITION_MARKER)
    if head < 0:
        return None
    tail = url.find("/", head)
    return url[head : tail if tail > 0 else len(url)]


def _location(raw: object) -> OALocation | None:
    if not isinstance(raw, dict):
        return None
    return OALocation(
        id=_text(raw.get("id")) or None,
        is_oa=raw.get("is_oa") is True,
        pdf_url=_text(raw.get("pdf_url")) or None,
        landing_page_url=_text(raw.get("landing_page_url")) or None,
        license=_text(raw.get("license")) or None,
        version=_text(raw.get("version")) or None,
    )


def _filter_url(scheme: str, chunk: Sequence[str], per_page: int) -> str:
    joined = "|".join(chunk)
    select = "id,ids,title,publication_year,type,open_access,best_oa_location,locations"
    return f"/works?filter=ids.{scheme}:{joined}&per-page={per_page}&select={select}"


def _mapping(raw: object) -> dict[str, Any]:
    """取一个 JSON 对象字段; 不是对象时给空字典."""
    return raw if isinstance(raw, dict) else {}


def _as_list(raw: object) -> list[Any]:
    return raw if isinstance(raw, list) else []


def _text(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _is_record_not_found(body: bytes) -> bool:
    """区分「该 DOI 不在 OpenAlex」与「请求本身出错」."""
    if not body:
        return False
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return False
    return isinstance(payload, dict) and "not found" in str(payload.get("error", "")).lower()
