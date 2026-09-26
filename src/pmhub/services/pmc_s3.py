"""PMC OA 公开 bucket: S3 Inventory 清单 + 逐篇 metadata JSON.

⚠️ **旧结构已全部删除** (2026-08 那一周): ``oa_package/`` ``oa_comm/``
``oa_noncomm/`` ``author_manuscript/`` 前缀、``oa_file_list.csv``、
``*.baseline.*.tar.gz`` 实测 KeyCount=0 或 404。网上绝大多数教程与第三方代码已失效。
现在的结构是按文章版本扁平的 ``PMC<id>.<version>/`` + ``metadata/<PMCID>.<version>.json``,
清单改用 S3 Inventory。

**一次 GET 拿全**: ``metadata/<PMCID>.<version>.json`` 同时给出 pmid / doi / mid /
license_code / 四个布尔位 / 三个全文对象的 URL, 不需要自己从 XML 抽 ID。

两个实测的坑:

1. manifest 里的 part 可能已 404 —— S3 Inventory 边生成边交付。拉清单前 HEAD 每个
   part, 失败重试或回退 T-1。
2. **幻影行**: 实测既有「inventory 里有 ``.319`` 但对象不存在」(``PMC10686310.319``
   → 404) 也有「``.1`` 不存在而 ``.319`` 存在」(``PMC9701239``)。版本号不是
   单调的, **不能靠阈值过滤** —— 权威判据是对象是否存在, 所以本模块用
   ``ListObjectsV2`` 与 GET 的 404 说话, ``iter_inventory`` 只负责如实产出。

## 与 `PMC-ids.csv.gz` 的分工

本模块给出**许可与可用性** (唯一权威), 以及 ``mid``; ID 三元组的完整覆盖仍以
[Europe PMC](europepmc.md) / [ncbi_ftp](ncbi_ftp.md) 为准。本模块**不做 ID 归一**
(返回原生字段), 归一交给 ``ingest/``。
"""

from __future__ import annotations

import csv
import gzip
import io
import logging
import re
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree as ET

from pmhub.services.net import FetchError, NotFound

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

S3_BASE = "https://pmc-oa-opendata.s3.amazonaws.com"
INVENTORY_PREFIX = "inventory-reports/pmc-oa-opendata/metadata"

OBJECT_ENDPOINT = "pmc-object"
INVENTORY_ENDPOINT = "pmc-inventory"

_S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
_INVENTORY_COLUMNS = 4
_MAX_PAGES = 200
# inventory 只保留 30 天, 列目录时不必翻很久
_MANIFEST_DAY = re.compile(r"/(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}Z)/?$")
_VERSIONED_KEY = re.compile(r"^metadata/(PMC\d+)\.(\d+)\.json$", re.IGNORECASE)


class PmcS3Error(FetchError):
    """S3 响应不符合预期形状 (清单损坏 / XML 结构变了)."""


@dataclass(frozen=True, slots=True)
class InventoryEntry:
    """S3 Inventory 的一行 (4 列, 无表头)."""

    bucket: str
    key: str
    last_modified: str
    etag: str

    @property
    def versioned_name(self) -> str:
        """``key`` 里的 ``PMC<id>.<version>`` 部分 (去掉 ``metadata/`` 前缀与 ``.json``)."""
        name = self.key.removeprefix("metadata/")
        return name.removesuffix(".json")

    @property
    def pmcid(self) -> str | None:
        """``key`` 指向的 PMCID; 不是 metadata 键则为 ``None``."""
        parsed = _VERSIONED_KEY.match(self.key)
        return parsed.group(1).upper() if parsed else None

    @property
    def version(self) -> int | None:
        """``key`` 指向的版本号; 不是 metadata 键则为 ``None``."""
        parsed = _VERSIONED_KEY.match(self.key)
        return int(parsed.group(2)) if parsed else None


@dataclass(frozen=True, slots=True)
class InventoryPart:
    """manifest 里的一个 part."""

    key: str
    size: int
    md5: str

    @property
    def path(self) -> str:
        """端点上的路径 (S3 的 key 加前导斜杠)."""
        return "/" + self.key


@dataclass(frozen=True, slots=True)
class InventoryManifest:
    """某一天的 S3 Inventory manifest."""

    source_bucket: str
    file_format: str
    file_schema: str
    files: tuple[InventoryPart, ...]

    @property
    def total_size(self) -> int:
        """全部 part 的声明大小之和."""
        return sum(part.size for part in self.files)


@dataclass(frozen=True, slots=True)
class ArticleMeta:
    """``metadata/<PMCID>.<version>.json`` 的原生内容 (15 个字段).

    字段名与源一致 (源的 ``mid`` 就叫 ``mid``)。``pdf_url`` / ``xml_url`` /
    ``text_url`` 是 ``s3://`` 形式的对象地址 (带 ``?md5=``), **不是可直接抓的
    HTTPS URL** —— 转换由调用方决定 (见 :func:`object_url`)。
    """

    pmcid: str
    version: int
    pmid: int | None
    doi: str | None
    mid: str | None
    title: str
    citation: str
    is_pmc_openaccess: bool
    is_manuscript: bool
    is_historical_ocr: bool
    is_retracted: bool
    license_code: str | None
    pdf_url: str | None
    xml_url: str | None
    text_url: str | None
    media_urls: tuple[str, ...]

    @property
    def has_pdf(self) -> bool:
        """该版本是否有 PDF 对象 (实测 88.8% 的版本有)."""
        return self.pdf_url is not None

    @property
    def key(self) -> str:
        """``metadata/`` 键里的 ``<PMCID>.<version>`` 部分."""
        return f"{self.pmcid}.{self.version}"


def list_manifest_days(
    http: HttpTransport,
    *,
    limit: int = 10,
    endpoint: str = INVENTORY_ENDPOINT,
) -> tuple[str, ...]:
    """列出可用的 inventory 日期目录 (源侧保留 30 天).

    Args:
        http: 传输层客户端.
        limit: 最多返回多少个日期 (按时间倒序取最近的).
        endpoint: 端点名.

    Returns:
        日期目录名 (如 ``2026-09-25T01-00Z``), **由新到旧**.

    Raises:
        PmcS3Error: 列举响应无法解析.
    """
    if limit <= 0:
        return ()
    days = _list_prefixes(http, f"{INVENTORY_PREFIX}/", endpoint=endpoint)
    found = [match.group(1) for prefix in days if (match := _MANIFEST_DAY.search(prefix))]
    return tuple(sorted(found, reverse=True)[:limit])


def fetch_manifest(
    http: HttpTransport,
    day: str,
    *,
    endpoint: str = INVENTORY_ENDPOINT,
) -> InventoryManifest:
    """取某天的 manifest.

    Args:
        http: 传输层客户端.
        day: 日期目录名 (如 ``2026-09-25T01-00Z``).
        endpoint: 端点名.

    Returns:
        解析后的 :class:`InventoryManifest`.

    Raises:
        PmcS3Error: 响应体不是对象, 或缺少 ``files`` 数组.
    """
    path = f"/{INVENTORY_PREFIX}/{day}/manifest.json"
    payload = http.get_json(path, endpoint=endpoint)
    if not isinstance(payload, dict):
        msg = "manifest is not an object"
        raise PmcS3Error(msg, url=path, body=repr(payload)[:256].encode())
    raw_files = payload.get("files")
    if not isinstance(raw_files, list):
        msg = "manifest has no files array"
        raise PmcS3Error(msg, url=path, body=repr(payload)[:256].encode())
    return InventoryManifest(
        source_bucket=_text(payload.get("sourceBucket")),
        file_format=_text(payload.get("fileFormat")),
        file_schema=_text(payload.get("fileSchema")),
        files=tuple(part for item in raw_files if (part := _part(item)) is not None),
    )


def fetch_latest_manifest(
    http: HttpTransport,
    *,
    days: int = 3,
    endpoint: str = INVENTORY_ENDPOINT,
) -> tuple[str, InventoryManifest]:
    """取最近一天**确实可用**的 manifest.

    实测最新一天的 manifest 可能引用尚未落盘 (或其后消失) 的分片, 所以逐个
    part HEAD 一遍; 全都在才算这天可用, 否则回退前一天。

    Args:
        http: 传输层客户端.
        days: 最多往回退多少天.
        endpoint: 端点名.

    Returns:
        ``(日期, manifest)``.

    Raises:
        PmcS3Error: 全部候选日期都有缺失分片.
        FetchError: 列举或下载本身失败.
    """
    tried: list[str] = []
    for day in list_manifest_days(http, limit=days, endpoint=endpoint):
        manifest = fetch_manifest(http, day, endpoint=endpoint)
        missing = _missing_parts(http, manifest, endpoint=endpoint)
        if not missing:
            return (day, manifest)
        logger.warning("%s: %d part(s) missing, falling back", day, len(missing))
        tried.append(day)
    msg = f"no usable manifest among {tried!r}"
    raise PmcS3Error(msg, url=INVENTORY_PREFIX)


def iter_inventory(
    http: HttpTransport,
    manifest: InventoryManifest,
    *,
    endpoint: str = INVENTORY_ENDPOINT,
) -> Iterator[InventoryEntry]:
    """流式遍历清单.

    一个 part 取不到就记日志并跳过 (实测 manifest 可能引用已消失的分片),
    其余 part 照常产出。**不做版本号过滤** —— 实测幻影行的版本号既可能是
    ``319`` 也可能是 ``1``, 权威判据是对象是否存在 (用 :func:`fetch_article_meta`)。

    Args:
        http: 传输层客户端.
        manifest: 要遍历的 manifest.
        endpoint: 端点名.

    Yields:
        逐行 :class:`InventoryEntry`.
    """
    for part in manifest.files:
        try:
            yield from _iter_part(http, part, endpoint=endpoint)
        except FetchError as exc:
            logger.warning("skipping part %s: %s", part.key, exc)


def list_versions(
    http: HttpTransport,
    pmcid: str,
    *,
    endpoint: str = OBJECT_ENDPOINT,
) -> tuple[int, ...]:
    """列举某 PMCID 在 bucket 里**真实存在**的版本号 (升序).

    用 ``ListObjectsV2 + delimiter=/`` 取前缀 —— 直接 GET ``PMC12345678.1/``
    会 404, 前缀是伪目录。

    Args:
        http: 传输层客户端.
        pmcid: 不带版本号的 PMCID.
        endpoint: 端点名.

    Returns:
        升序的版本号元组; 该 PMCID 不存在时为空元组.
    """
    prefix = f"{pmcid.upper()}."
    paths = _list_prefixes(http, prefix, endpoint=endpoint)
    found: set[int] = set()
    for path in paths:
        tail = path[len(prefix) :].rstrip("/")
        if tail.isdigit():
            found.add(int(tail))
    return tuple(sorted(found))


def fetch_article_meta(
    http: HttpTransport,
    pmcid: str,
    version: int,
    *,
    endpoint: str = OBJECT_ENDPOINT,
) -> ArticleMeta | None:
    """取单篇元数据.

    **对象不存在返回 ``None``** —— 这是判断「幻影行」的权威判据。

    Args:
        http: 传输层客户端.
        pmcid: 不带版本号的 PMCID.
        version: 版本号.
        endpoint: 端点名.

    Returns:
        :class:`ArticleMeta`, 或 ``None`` 表示该版本不存在.

    Raises:
        PmcS3Error: 对象存在但内容不是预期的 JSON 形状.
    """
    path = f"/metadata/{pmcid.upper()}.{version}.json"
    try:
        payload = http.get_json(path, endpoint=endpoint)
    except NotFound:
        logger.debug("%s does not exist", path)
        return None
    if not isinstance(payload, dict):
        msg = "article metadata is not an object"
        raise PmcS3Error(msg, url=path, body=repr(payload)[:256].encode())
    return _article_meta(payload)


def object_url(location: str) -> str:
    """把 ``s3://pmc-oa-opendata/<key>?md5=...`` 转成匿名可读的 HTTPS URL.

    ``?md5=`` 保留 —— 它是对象 MD5, 可直接做完整性校验, 无需额外请求。
    桶名用源侧给的那个 (写法可能是 ``pmc-oa-opendata.s3.amazonaws.com``),
    而不是拼一个固定的 host —— 两种写法实测都通。
    """
    parsed = urllib.parse.urlsplit(location)
    if parsed.scheme != "s3" or not parsed.netloc:
        return location
    authority = parsed.netloc if "." in parsed.netloc else f"{parsed.netloc}.s3.amazonaws.com"
    url = f"https://{authority}{parsed.path}"
    return f"{url}?{parsed.query}" if parsed.query else url


def _iter_part(
    http: HttpTransport,
    part: InventoryPart,
    *,
    endpoint: str,
) -> Iterator[InventoryEntry]:
    """流式读一个 part (gzip CSV, 4 列无表头)."""
    with (
        http.open_stream(part.path, endpoint=endpoint) as raw,
        gzip.GzipFile(fileobj=raw) as gz,
    ):
        text = io.TextIOWrapper(gz, encoding="utf-8", errors="replace", newline="")
        reader = csv.reader(text)
        for row in reader:
            entry = _inventory_entry(row)
            if entry is not None:
                yield entry


def _inventory_entry(row: list[str]) -> InventoryEntry | None:
    if len(row) != _INVENTORY_COLUMNS:
        logger.debug("skipping inventory row with %d fields", len(row))
        return None
    return InventoryEntry(bucket=row[0], key=row[1], last_modified=row[2], etag=row[3])


def _missing_parts(
    http: HttpTransport,
    manifest: InventoryManifest,
    *,
    endpoint: str,
) -> tuple[str, ...]:
    """HEAD 每个 part, 返回缺失的 key 列表."""
    missing: list[str] = []
    for part in manifest.files:
        info = http.head(part.path, endpoint=endpoint)
        if not info.exists:
            missing.append(part.key)
        elif info.size is not None and info.size != part.size:
            logger.warning(
                "%s: manifest says %d bytes, object is %d", part.key, part.size, info.size
            )
    return tuple(missing)


def _list_prefixes(http: HttpTransport, prefix: str, *, endpoint: str) -> tuple[str, ...]:
    """列举某前缀下的「目录」(``delimiter=/``), 处理分页.

    S3 的列举接口回 XML 而不是 JSON, 所以走 ``get_bytes`` 自己解析。
    """
    found: list[str] = []
    token: str | None = None
    for _ in range(_MAX_PAGES):
        url = _list_url(prefix, token)
        root = _get_xml(http, url, endpoint=endpoint)
        found.extend(_common_prefixes(root))
        if root.findtext(f"{_S3_NS}IsTruncated") != "true":
            return tuple(found)
        token = root.findtext(f"{_S3_NS}NextContinuationToken")
        if not token:
            return tuple(found)
    msg = f"listing {prefix!r} did not terminate after {_MAX_PAGES} pages"
    raise PmcS3Error(msg, url=prefix)


def _common_prefixes(root: ET.Element) -> tuple[str, ...]:
    """取 ``CommonPrefixes/Prefix`` 的文本 (Element.iter 只吃 tag, 不吃路径)."""
    return tuple(
        prefix.text or ""
        for group in root.iter(f"{_S3_NS}CommonPrefixes")
        for prefix in group.iter(f"{_S3_NS}Prefix")
    )


def _list_url(prefix: str, token: str | None) -> str:
    params = {"list-type": "2", "prefix": prefix, "delimiter": "/"}
    if token is not None:
        params["continuation-token"] = token
    return f"/?{urllib.parse.urlencode(params)}"


def _get_xml(http: HttpTransport, url: str, *, endpoint: str) -> ET.Element:
    """取并解析 S3 的 XML 响应."""
    raw = http.get_bytes(url, endpoint=endpoint)
    try:
        return ET.fromstring(raw)  # noqa: S314  (S3 响应体, 非用户输入)
    except ET.ParseError as exc:
        msg = "listing response is not valid XML"
        raise PmcS3Error(msg, url=url, body=raw[:256]) from exc


def _part(item: object) -> InventoryPart | None:
    if not isinstance(item, dict):
        logger.debug("skipping non-dict manifest file entry")
        return None
    key = item.get("key")
    if not isinstance(key, str) or not key:
        logger.debug("skipping manifest file entry without a key")
        return None
    size = item.get("size")
    md5 = item.get("MD5checksum")
    return InventoryPart(
        key=key, size=size if isinstance(size, int) else 0, md5=md5 if isinstance(md5, str) else ""
    )


def _article_meta(payload: Mapping[str, Any]) -> ArticleMeta:
    """按 key 取值 —— **字段顺序不固定**, 且有的版本没有 pdf_url / media_urls."""
    return ArticleMeta(
        pmcid=_text(payload.get("pmcid")),
        version=_number(payload.get("version")),
        pmid=_number(payload.get("pmid")) or None,
        doi=_optional_text(payload.get("doi")),
        mid=_optional_text(payload.get("mid")),
        title=_text(payload.get("title")),
        citation=_text(payload.get("citation")),
        is_pmc_openaccess=payload.get("is_pmc_openaccess") is True,
        is_manuscript=payload.get("is_manuscript") is True,
        is_historical_ocr=payload.get("is_historical_ocr") is True,
        is_retracted=payload.get("is_retracted") is True,
        license_code=_optional_text(payload.get("license_code")),
        pdf_url=_optional_text(payload.get("pdf_url")),
        xml_url=_optional_text(payload.get("xml_url")),
        text_url=_optional_text(payload.get("text_url")),
        media_urls=tuple(
            url
            for item in payload.get("media_urls") or []
            if isinstance(item, str) and (url := item)
        ),
    )


def _text(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _optional_text(raw: object) -> str | None:
    return raw if isinstance(raw, str) and raw else None


def _number(raw: object) -> int:
    if isinstance(raw, bool):
        return 0
    return raw if isinstance(raw, int) else 0
