"""Europe PMC: 一期主干. 单份性价比最高的 ID 映射来源.

两条支线:

- **主干文件** ``PMID_PMCID_DOI.csv.gz`` (342 MiB, 4235 万行) —— 流式解析, 支持
  ``limit`` 读够即断开 (实测下 100 万行只需约 8 MB)。它要的是并发与带宽, 不限速。
- **REST API** —— 分页遍历与单篇全文。这条支线必须节流 (实测突发会 503)。

来自 ``pmhub.services.net`` 的端点提供 origin, 本模块只提供路径 —— 这样测试注入本地
服务端时才真的能拦住请求 (写成绝对 URL 会绕过端点策略直奔真实网络)。

⚠️ **不碰 ``europepmc.org`` 主站** (Cloudflare 全站 403), 只打 ``ftp.ebi.ac.uk``
与 ``www.ebi.ac.uk``。
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pmhub.services import ids
from pmhub.services.net import EPMC_REST, FTP_EBI, FetchError, TransientError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

FTP_BASE = FTP_EBI
REST_BASE = EPMC_REST

ID_MAPPING_PATH = "/pub/databases/pmc/DOI/PMID_PMCID_DOI.csv.gz"
LITE_METADATA_ARCHIVE_PATH = "/pub/databases/pmc/PMCLiteMetadata/PMCLiteMetadata.tgz"

ID_MAPPING_ENDPOINT = "epmc-bulk"
API_ENDPOINT = "epmc-api"

_ID_MAPPING_HEADER = ("PMID", "PMCID", "DOI")
_ID_MAPPING_FIELDS = len(_ID_MAPPING_HEADER)
_MAX_PAGE_SIZE = 1000
_FULLTEXT_STATUS = 500


@dataclass(frozen=True, slots=True)
class IdMapping:
    """主干文件的一行. 三个字段都可能为 ``None``.

    DOI 已按 :mod:`pmhub.services.ids` 归一 (剥掉 ``https://doi.org/`` 前缀并小写) ——
    实测全量 33,608,807 行 DOI 里 33,606,854 行是全 URL 形式, 不归一就会把同一个
    DOI 分裂成两个 key。
    """

    pmid: str | None
    pmcid: str | None
    doi: str | None


@dataclass(frozen=True, slots=True)
class LiteRecord:
    """REST ``resultType=lite`` 的记录 (实测 27 字段, 这里取有用的部分)."""

    id: str
    source: str
    pmid: str | None
    pmcid: str | None
    doi: str | None
    title: str | None
    journal_title: str | None
    pub_year: str | None
    is_open_access: bool
    in_epmc: bool
    in_pmc: bool
    has_pdf: bool
    first_publication_date: str | None


def iter_id_mappings(http: HttpTransport, *, limit: int | None = None) -> Iterator[IdMapping]:
    """流式遍历主干文件 ``PMID_PMCID_DOI.csv.gz``.

    ``limit`` 行之后立即断开连接 —— 342 MiB 的文件只要前 100 万行时不应下完整个文件。
    必须用 ``csv`` 模块解析: 字段可能被引号包裹, 且实测有 143 行字段内嵌换行。

    Args:
        http: 传输层客户端.
        limit: 最多产出多少行 (不含表头); ``None`` 表示全量.

    Yields:
        每行的 :class:`IdMapping`. 无法归一的字段为 ``None``, 整行不丢弃.
    """
    if limit is not None and limit <= 0:
        return
    with (
        http.open_stream(ID_MAPPING_PATH, endpoint=ID_MAPPING_ENDPOINT) as raw,
        gzip.GzipFile(fileobj=raw) as gz,
    ):
        text = io.TextIOWrapper(gz, encoding="utf-8", errors="replace", newline="")
        reader = csv.reader(text)
        _consume_header(next(reader, None))
        for count, row in enumerate(reader, start=1):
            mapping = _id_mapping(row)
            if mapping is not None:
                yield mapping
            if limit is not None and count >= limit:
                return


def iter_lite(http: HttpTransport, query: str, *, page_size: int = 1000) -> Iterator[LiteRecord]:
    """按 ``cursorMark`` 遍历检索结果.

    ``pageSize`` 上限实测 1000 (1001 会被拒)。``idlist`` 从不返回 DOI, 所以默认用
    ``lite``。

    Args:
        http: 传输层客户端.
        query: Europe PMC 检索式.
        page_size: 每页条数, 上限 1000.

    Yields:
        逐条 :class:`LiteRecord`.

    Raises:
        ValueError: ``page_size`` 超出源允许的上限.
    """
    if not 1 <= page_size <= _MAX_PAGE_SIZE:
        msg = f"page_size must be within 1..{_MAX_PAGE_SIZE}, got {page_size}"
        raise ValueError(msg)
    cursor = "*"
    while True:
        payload = http.get_json(
            _search_url(query, cursor, page_size),
            endpoint=API_ENDPOINT,
        )
        if not isinstance(payload, dict):
            msg = "unexpected search payload"
            raise _malformed(msg, payload)
        result_list = payload.get("resultList")
        rows = result_list.get("result") if isinstance(result_list, dict) else None
        if not isinstance(rows, list):
            msg = "search payload has no resultList.result"
            raise _malformed(msg, payload)
        for row in rows:
            if isinstance(row, dict):
                yield _lite_record(row)
        next_cursor = payload.get("nextCursorMark")
        if not isinstance(next_cursor, str) or next_cursor == cursor or not rows:
            return
        cursor = next_cursor


def fetch_fulltext_xml(http: HttpTransport, pmcid: str) -> str | None:
    """取单篇全文 JATS XML. **不在 OA 集返回 ``None``**.

    实测: Europe PMC 对「不在 OA 集」与「ID 不存在」都回 **HTTP 500**, 且响应体是
    确定性的 JSON ``{"timestamp":...,"status":500,...,"path":".../<id>/fullTextXML"}``。
    因此 500 + body 指向本次请求的资源 = 无全文; 其余失败仍然冒泡。

    注意 Europe PMC 的 "Open Access" **包含 NC** (实测 ``PMC13177175`` 是 CC BY-NC
    仍返回 200), 与 PMC S3 的口径不同, 不要混用。

    Args:
        http: 传输层客户端.
        pmcid: PMCID, 可带版本后缀.

    Returns:
        JATS XML 文本, 或 ``None`` 表示该篇没有全文.
    """
    url = f"/{pmcid}/fullTextXML"
    try:
        body = http.get_bytes(url, endpoint=API_ENDPOINT)
    except FetchError as exc:
        if exc.status == _FULLTEXT_STATUS and _is_missing_fulltext(exc.body, pmcid):
            logger.debug("%s: no full text available", pmcid)
            return None
        raise
    return body.decode("utf-8")


def fetch_lite_metadata_archive(http: HttpTransport, dest: Path) -> Path:
    """下载 ``PMCLiteMetadata.tgz`` (1.83 GB) 到 ``dest``.

    支持断点续传; 解包不在本模块职责内。
    """
    return http.stream_to(LITE_METADATA_ARCHIVE_PATH, dest, endpoint=ID_MAPPING_ENDPOINT)


def download_id_mappings(http: HttpTransport, dest: Path) -> Path:
    """把 ``PMID_PMCID_DOI.csv.gz`` (342 MiB) 下到 ``dest``.

    支持断点续传; 解析不在本模块职责内。⚠️ 它的 DOI 是**全小写**的 (实测 4235 万行
    里只有 4 行带大写), 所以它只能**补** NCBI 那份没有的 PMID, 不能当主来源 ——
    存储主机大小写敏感, 见 :mod:`pmhub.ingest.dois`。
    """
    return http.stream_to(ID_MAPPING_PATH, dest, endpoint=ID_MAPPING_ENDPOINT)


def _search_url(query: str, cursor: str, page_size: int) -> str:
    params = urllib.parse.urlencode(
        {
            "query": query,
            "format": "json",
            "resultType": "lite",
            "pageSize": str(page_size),
            "cursorMark": cursor,
        }
    )
    return f"/search?{params}"


def _malformed(message: str, payload: object) -> FetchError:
    return FetchError(message, url=REST_BASE, body=repr(payload)[:256].encode())


def _consume_header(header: list[str] | None) -> None:
    """校验表头; 表头缺失说明响应体是空的, 归为 ``TransientError`` 而不是「无数据」."""
    if header is None:
        msg = "empty response: no CSV header"
        raise TransientError(msg, url=ID_MAPPING_PATH)
    found = tuple(cell.strip() for cell in header)
    if found != _ID_MAPPING_HEADER:
        logger.warning("unexpected header %r, expected %r", found, _ID_MAPPING_HEADER)


def _id_mapping(row: list[str]) -> IdMapping | None:
    if len(row) != _ID_MAPPING_FIELDS:
        logger.debug("skipping malformed row with %d fields", len(row))
        return None
    return IdMapping(
        pmid=_normalized(ids.Scheme.PMID, row[0]),
        pmcid=_normalized(ids.Scheme.PMCID, row[1]),
        doi=_normalized(ids.Scheme.DOI, row[2]),
    )


def _normalized(scheme: ids.Scheme, raw: str) -> str | None:
    """归一一个字段; 原始值为空或无法归一都返回 ``None``."""
    if not raw:
        return None
    ident = ids.normalize(scheme, raw)
    if ident is None:
        logger.debug("cannot normalize %s value %r", scheme, raw)
        return None
    return ident.value


def _lite_record(row: dict[str, object]) -> LiteRecord:
    return LiteRecord(
        id=_text(row.get("id")) or "",
        source=_text(row.get("source")) or "",
        pmid=_text(row.get("pmid")),
        pmcid=_text(row.get("pmcid")),
        doi=_text(row.get("doi")),
        title=_text(row.get("title")),
        journal_title=_text(row.get("journalTitle")),
        pub_year=_text(row.get("pubYear")),
        is_open_access=_flag(row.get("isOpenAccess")),
        in_epmc=_flag(row.get("inEPMC")),
        in_pmc=_flag(row.get("inPMC")),
        has_pdf=_flag(row.get("hasPDF")),
        first_publication_date=_text(row.get("firstPublicationDate")),
    )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _flag(value: object) -> bool:
    """Europe PMC 用 ``"Y"`` / ``"N"`` 表示布尔."""
    return value == "Y"


def _is_missing_fulltext(body: bytes, pmcid: str) -> bool:
    """判断 500 是「无全文」还是服务端故障.

    判据: 响应体是 JSON, ``status`` 为 500, 且 ``path`` 指向本次请求的资源。
    服务端故障的 body 也是同一个形状, 所以这个判据只能减少误判, 不能消除 ——
    见任务文档的风险节。
    """
    if not body:
        return False
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return False
    if not isinstance(payload, dict):
        return False
    path = payload.get("path")
    return payload.get("status") == _FULLTEXT_STATUS and isinstance(path, str) and pmcid in path
