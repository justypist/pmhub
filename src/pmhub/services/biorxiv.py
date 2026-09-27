"""bioRxiv / medRxiv: 预印本元数据与「预印本 DOI ↔ 发表 DOI」映射.

本模块最有价值的输出是 :func:`iter_published` 的 DOI ↔ DOI 映射 —— 它把预印本
认到正式发表的版本上, 是 ``ingest/`` 做合并的依据。

## 实测的四处与文档草案不符

1. **``/pubs/`` 只在 ``api.biorxiv.org`` 上有**。``api.medrxiv.org/pubs/...`` 返回
   404 ``File not found.``, 而 ``api.biorxiv.org/pubs/medrxiv/...`` 正常返回
   medRxiv 的数据。所以 :data:`PUBLISHED_BASE` 是**固定**的, 与 ``server`` 无关。
2. **单篇 ``/details/{server}/{DOI}/na/{format}`` 只支持单斜杠 DOI**。
   2026 年新增的 medRxiv DOI 用 ``10.64898/2026.08.28.26361654`` (两个斜杠),
   该路由会把它当成 ``interval``/``cursor`` 而回 ``Both dates must be in yyyy-mm-dd
   format``; 整体 percent-encode 则 404。**两个斜杠的 DOI 只能走区间遍历**。
3. **dataclass 里没有 PMID / PMCID** —— 源侧不返回这两个字段 (任务文档 §7 的要
   求)。
4. **``published`` 字段在本环境样本里恒为 ``"NA"``** —— 正式发表版的 DOI 要从
   ``/pubs/`` 拿, 不能指望 ``/details/`` 的 ``published``。

## ⚠️ bioRxiv 的空 body

``api.biorxiv.org/details/...`` 实测**持续**返回 HTTP 200 + 零长度 body
(medRxiv 一直正常, 连 ``/pubs/`` 走 biorxiv host 也正常)。传输层已把空 body
归为 ``TransientError``, 所以这里什么都不用做 —— 但**不能**把它当成「无数据」,
这个区别由 :class:`TransientError` 承担。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree as ET

from pmhub.services.net import FetchError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

BIORXIV_BASE = "https://api.biorxiv.org"
MEDRXIV_BASE = "https://api.medrxiv.org"

API_BASES: Mapping[str, str] = {"biorxiv": BIORXIV_BASE, "medrxiv": MEDRXIV_BASE}
# ⚠️ 实测 medRxiv 的 /pubs/ 不存在, 两个 server 的映射都必须打 biorxiv 那台
PUBLISHED_BASE = BIORXIV_BASE

BIORXIV_ENDPOINT = "biorxiv-api"
MEDRXIV_ENDPOINT = "medrxiv-api"

SERVERS = ("biorxiv", "medrxiv")
DETAILS_FORMATS = ("json", "xml")

# 两个 server 的 Raw 前缀命名空间 (源侧的 medRxiv 那个把 biorxiv 拼错了, 如实照抄)
_MEDRXIV_NS = "https://api.bioriv.org/OAI/medRxivRaw/"
_BIORXIV_NS = "https://api.biorxiv.org/OAI/bioRxivRaw/"
_NO_POSTS = "no posts found"
# 单篇路由只认这一个 DOI 前缀 (见 get_detail 的说明)
_PREPRINT_PREFIX = "10.1101"

__all__ = [
    "API_BASES",
    "PUBLISHED_BASE",
    "PageInfo",
    "PreprintDetail",
    "PublishedMapping",
    "get_detail",
    "iter_details",
    "iter_published",
    "parse_detail",
    "parse_published",
]


@dataclass(frozen=True, slots=True)
class PageInfo:
    """响应里的 ``messages[0]``.

    ``total`` 在原响应里有时是字符串 (``"157"``), 这里统一成 ``int``。
    ``status`` 为 :data:`NO_POSTS_STATUS` 时 ``collection`` 必然为空。
    """

    status: str
    interval: str | None
    cursor: int | None
    count: int
    count_new_papers: int | None
    total: int | None

    @property
    def exhausted(self) -> bool:
        """这一页之后没有更多了 (源侧用 status 或空集合表达)."""
        return self.status == _NO_POSTS or self.count == 0


@dataclass(frozen=True, slots=True)
class PreprintDetail:
    """``/details/`` 的一条记录.

    **没有 pmid / pmcid** —— 实测源侧根本不返回这两个字段。

    ``published`` 在本环境样本里恒为 ``"NA"``; 预印本到正式发表版的映射要看
    :class:`PublishedMapping`。
    """

    doi: str
    server: str
    title: str | None
    authors: str | None
    author_corresponding: str | None
    author_corresponding_institution: str | None
    date: str | None
    version: str | None
    type: str | None
    license: str | None
    category: str | None
    jatsxml: str | None
    published: str | None
    abstract: str | None


@dataclass(frozen=True, slots=True)
class PublishedMapping:
    """预印本 DOI ↔ 正式发表 DOI.

    这是本模块最值钱的字段 —— 有了它, 预印本记录才能合并到已发表的文献上。
    ``preprint_platform`` 区分 bioRxiv / medRxiv (两个 server 的 ``/pubs/`` 都从
    同一台主机返回)。
    """

    preprint_doi: str
    published_doi: str
    published_journal: str | None
    published_date: str | None
    preprint_platform: str | None
    preprint_title: str | None
    preprint_date: str | None


def iter_details(
    http: HttpTransport,
    server: str,
    interval: str,
    *,
    limit: int | None = None,
    endpoint: str | None = None,
) -> Iterator[PreprintDetail]:
    """按区间遍历 ``/details/``, 每页 30 条.

    Args:
        http: 传输层客户端.
        server: ``biorxiv`` 或 ``medrxiv``.
        interval: ``YYYY-MM-DD:YYYY-MM-DD``.
        limit: 最多产出多少条; ``None`` 表示翻到底.
        endpoint: 端点名; 默认按 ``server`` 选 (两个 server 是不同主机).

    Yields:
        逐条 :class:`PreprintDetail`.

    Raises:
        ValueError: ``server`` 不在 :data:`SERVERS` 内.
        FetchError: 响应形状不符预期.
    """
    resolved = _endpoint(server, endpoint)
    produced = 0
    for page in _iter_pages(http, f"/details/{server}/{interval}", endpoint=resolved):
        for item in page.records:
            yield _detail(item, server)
            produced += 1
            if limit is not None and produced >= limit:
                return


def iter_published(
    http: HttpTransport,
    server: str,
    interval: str,
    *,
    limit: int | None = None,
    endpoint: str | None = None,
) -> Iterator[PublishedMapping]:
    """遍历 ``/pubs/`` 的预印本 → 发表映射, 每页 100 条.

    ⚠️ **固定走** ``api.biorxiv.org`` —— 实测 ``api.medrxiv.org/pubs/`` 返回 404,
    而 ``api.biorxiv.org/pubs/medrxiv/...`` 正常。

    Args:
        http: 传输层客户端.
        server: ``biorxiv`` 或 ``medrxiv``.
        interval: ``YYYY-MM-DD:YYYY-MM-DD``.
        limit: 最多产出多少条; ``None`` 表示翻到底.
        endpoint: 端点名; 默认 ``biorxiv-api`` (见上).

    Yields:
        逐条 :class:`PublishedMapping`.

    Raises:
        ValueError: ``server`` 不在 :data:`SERVERS` 内.
        FetchError: 响应形状不符预期.
    """
    if server not in SERVERS:
        msg = f"server must be one of {SERVERS}, got {server!r}"
        raise ValueError(msg)
    resolved = endpoint or BIORXIV_ENDPOINT
    produced = 0
    for page in _iter_pages(http, f"/pubs/{server}/{interval}", endpoint=resolved):
        for item in page.records:
            mapping = _published(item)
            if mapping is None:
                continue
            yield mapping
            produced += 1
            if limit is not None and produced >= limit:
                return


def get_detail(
    http: HttpTransport,
    server: str,
    doi: str,
    *,
    fmt: str = "json",
    endpoint: str | None = None,
) -> PreprintDetail | None:
    """按 DOI 取单篇.

    ⚠️ **只接受 ``10.1101/`` 前缀的 DOI**。实测两个斜杠的
    ``10.64898/...`` (2026 年起 medRxiv 新登记的那批) 在该路由上不通 ——
    源侧把它当成 ``interval``/``cursor`` 而回
    ``Both dates must be in yyyy-mm-dd format``; 整体 percent-encode 则 404。
    这类 DOI 请用 :func:`iter_details`。

    Args:
        http: 传输层客户端.
        server: ``biorxiv`` 或 ``medrxiv``.
        doi: 预印本 DOI (``10.1101/...``).
        fmt: ``json`` 或 ``xml``.
        endpoint: 端点名; 默认按 ``server`` 选.

    Returns:
        :class:`PreprintDetail`, 或 ``None`` 表示源侧没有这篇
        (``status: no posts found``)。

    Raises:
        ValueError: ``server`` / ``fmt`` 非法, 或 DOI 不是 ``10.1101/`` 前缀.
        FetchError: 源侧回了「日期格式错」这类结构错误, 或响应形状不符预期.
    """
    if fmt not in DETAILS_FORMATS:
        msg = f"fmt must be one of {DETAILS_FORMATS}, got {fmt!r}"
        raise ValueError(msg)
    if not _is_preprint_doi(doi):
        msg = (
            f"the single-detail route only accepts 10.1101/ DOIs, got {doi!r}; "
            "use iter_details() for other prefixes"
        )
        raise ValueError(msg)
    resolved = _endpoint(server, endpoint)
    path = f"/details/{server}/{doi}/na/{fmt}"
    if fmt == "xml":
        payload = _xml_detail(http, path, resolved)
        if payload is None:
            return None
        return _from_xml(payload, server)
    page = _page(http.get_json(path, endpoint=resolved), path)
    if page.info.status == _NO_POSTS:
        return None
    if page.info.status != "ok":
        msg = f"single-detail route rejected the request: {page.info.status}"
        raise FetchError(msg, url=path, body=page.info.status.encode())
    if not page.records:
        return None
    return _detail(page.records[0], server)


def _is_preprint_doi(doi: str) -> bool:
    """``10.1101/<suffix>`` 是唯一能走单篇路由的形态 (见 :func:`get_detail`)."""
    prefix, _, suffix = doi.partition("/")
    return prefix == _PREPRINT_PREFIX and bool(suffix)


def parse_detail(raw: Mapping[str, Any], server: str) -> PreprintDetail:
    """把一条 ``/details/`` 记录转成 :class:`PreprintDetail`.

    公开出来是为了让 ``ingest/`` 能复用同一套字段映射 (例如从落盘的 json 里读)。
    """
    return _detail(raw, server)


def parse_published(raw: Mapping[str, Any]) -> PublishedMapping | None:
    """把一条 ``/pubs/`` 记录转成 :class:`PublishedMapping`; 缺 DOI 时返回 ``None``."""
    return _published(raw)


@dataclass(frozen=True, slots=True)
class _Page:
    """一页响应 (info + 原始记录)."""

    info: PageInfo
    records: tuple[Mapping[str, Any], ...]


def _iter_pages(http: HttpTransport, base_path: str, *, endpoint: str) -> Iterator[_Page]:
    """按 ``cursor`` 翻页, **空页即终止** (调用方无需再判).

    ``cursor`` 实测就是 offset, 每次前进本页条数。源侧用
    ``{"status":"no posts found"}`` 或空 ``collection`` 表示到底。
    """
    cursor = 0
    seen_total: int | None = None
    while True:
        path = f"{base_path}/{cursor}"
        page = _page(http.get_json(path, endpoint=endpoint), path)
        if page.info.exhausted:
            return
        yield page
        seen_total = page.info.total if page.info.total is not None else seen_total
        cursor += page.info.count
        if seen_total is not None and cursor >= seen_total:
            return


def _page(payload: object, path: str) -> _Page:
    if not isinstance(payload, dict):
        msg = "preprint response is not an object"
        raise _malformed(msg, payload, path)
    collection = payload.get("collection")
    if not isinstance(collection, list):
        msg = "preprint response has no collection array"
        raise _malformed(msg, payload, path)
    return _Page(
        info=_page_info(payload.get("messages")),
        records=tuple(item for item in collection if isinstance(item, dict)),
    )


def _page_info(raw: object) -> PageInfo:
    """``messages`` 是单元素数组; 缺字段时按「到底」处理."""
    first = raw[0] if isinstance(raw, list) and raw else raw
    if not isinstance(first, dict):
        return PageInfo(
            status=_NO_POSTS, interval=None, cursor=None, count=0, count_new_papers=None, total=None
        )
    return PageInfo(
        status=_text(first.get("status")),
        interval=_text(first.get("interval")) or None,
        cursor=_int(first.get("cursor")),
        count=_int(first.get("count")),
        count_new_papers=_optional_int(first.get("count_new_papers")),
        total=_optional_int(first.get("total")),
    )


def _detail(raw: Mapping[str, Any], server: str) -> PreprintDetail:
    return PreprintDetail(
        doi=_text(raw.get("doi")),
        server=_text(raw.get("server")) or server,
        title=_optional(raw.get("title")),
        authors=_optional(raw.get("authors")),
        author_corresponding=_optional(raw.get("author_corresponding")),
        author_corresponding_institution=_optional(raw.get("author_corresponding_institution")),
        date=_optional(raw.get("date")),
        version=_optional(raw.get("version")),
        type=_optional(raw.get("type")),
        license=_optional(raw.get("license")),
        category=_optional(raw.get("category")),
        jatsxml=_optional(raw.get("jatsxml")),
        published=_optional(raw.get("published")),
        abstract=_optional(raw.get("abstract")),
    )


def _published(raw: Mapping[str, Any]) -> PublishedMapping | None:
    preprint_doi = _text(raw.get("preprint_doi"))
    published_doi = _text(raw.get("published_doi"))
    if not preprint_doi or not published_doi:
        logger.debug("skipping pubs entry without both DOIs")
        return None
    return PublishedMapping(
        preprint_doi=preprint_doi,
        published_doi=published_doi,
        published_journal=_optional(raw.get("published_journal")),
        published_date=_optional(raw.get("published_date")),
        preprint_platform=_optional(raw.get("preprint_platform")),
        preprint_title=_optional(raw.get("preprint_title")),
        preprint_date=_optional(raw.get("preprint_date")),
    )


def _xml_detail(http: HttpTransport, path: str, endpoint: str) -> ET.Element | None:
    """取 xml 形态的单篇.

    源侧把单篇包成 OAI-PMH 的 ``ListRecords``, 记录在 ``medRxivRaw`` /
    ``bioRxivRaw`` 命名空间下。**没有这篇时 ``<record>`` 存在但内容为空**
    (实测 ``<identifier>oai:bioRiv.org:</identifier>`` 且 ``<datestamp>`` 为空),
    所以判据是 ``<id>`` 有没有值, 不是 ``<record>`` 在不在。
    """
    raw = http.get_bytes(path, endpoint=endpoint)
    try:
        root = ET.fromstring(raw)  # noqa: S314  (源侧响应, 非用户输入)
    except ET.ParseError as exc:
        msg = "preprint xml response is not valid XML"
        raise _malformed(msg, raw[:256], path) from exc
    for child in root.iter():
        if child.tag in {f"{{{_MEDRXIV_NS}}}medRxivRaw", f"{{{_BIORXIV_NS}}}bioRxivRaw"}:
            return child
    return None


def _from_xml(payload: ET.Element, server: str) -> PreprintDetail | None:
    doi = _xml_text(payload, "id")
    if not doi:
        return None
    version = _xml_element(payload, "version")
    published = _xml_text(payload, "published")
    return PreprintDetail(
        doi=doi,
        server=server,
        title=_xml_text(payload, "title") or None,
        authors=_xml_text(payload, "authors") or None,
        author_corresponding=_xml_text(payload, "corresponding_author") or None,
        author_corresponding_institution=_xml_text(payload, "corresponding_author_institution")
        or None,
        date=_xml_text(version, "date") or None,
        version=version.get("version") if version is not None else None,
        type=None,
        license=None,
        category=_xml_text(payload, "categories") or None,
        jatsxml=None,
        published=None if published in {"", "NA"} else published,
        abstract=_xml_text(payload, "abstract") or None,
    )


def _xml_element(element: ET.Element | None, tag: str) -> ET.Element | None:
    """按**父元素自己的命名空间**找子元素.

    ``medRxivRaw`` 块从 ``root.iter()`` 取出时 tag 带命名空间, 它的子元素也都在
    同一个命名空间下; 单靠 ``find("version")`` 找不到。这里从父元素的 tag 里取出
    命名空间前缀, 不带前缀时按裸标签找 (hand-made 的 XML 没有命名空间)。
    """
    if element is None:
        return None
    namespace = element.tag.rpartition("}")[0] + "}" if element.tag.startswith("{") else ""
    return element.find(f"{namespace}{tag}")


def _xml_text(element: ET.Element | None, tag: str) -> str:
    found = _xml_element(element, tag)
    return (found.text or "").strip() if found is not None else ""


def _endpoint(server: str, endpoint: str | None) -> str:
    if server not in SERVERS:
        msg = f"server must be one of {SERVERS}, got {server!r}"
        raise ValueError(msg)
    return endpoint or (BIORXIV_ENDPOINT if server == "biorxiv" else MEDRXIV_ENDPOINT)


def _malformed(message: str, payload: object, path: str) -> FetchError:
    return FetchError(message, url=path, body=repr(payload)[:256].encode())


def _text(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _optional(raw: object) -> str | None:
    return raw if isinstance(raw, str) and raw else None


def _int(raw: object) -> int:
    """``count`` / ``cursor`` 实测有时是字符串 (``"30"``)."""
    if isinstance(raw, str) and raw.lstrip("-").isdigit():
        return int(raw)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _optional_int(raw: object) -> int | None:
    """``total`` / ``count_new_papers`` 既可能是数字也可能是字符串."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    return int(raw) if isinstance(raw, str) and raw.lstrip("-").isdigit() else None
