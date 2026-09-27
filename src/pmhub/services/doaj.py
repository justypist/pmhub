"""DOAJ: 期刊目录 + 文章检索 API + OAI-PMH + 期刊 CSV.

**DOAJ 不提供自己的全文** —— 能拿到的只是元数据加一个 ``link[].type=="fulltext"``
入口链接。实测该链接指向 ``europepmc.org`` 这类第三方 (而 ``europepmc.org`` 主站被
Cloudflare 全站拦), 所以本模块的定位是**期刊层面的 OA 判定**与落地页链接,
不是全文来源。

## 实测的几处与文档草案不符

1. **API 有一个 1000 条的硬上限** —— ``page=11&pageSize=100`` 与 ``page=100``
   都返回 HTTP 400 ``You cannot access results beyond 1000 records via this API``。
   所以 :func:`iter_articles` 只能拿到前 1000 条, **翻不到全量**。要全量必须走
   OAI-PMH (``completeListSize`` 实测 16,204,946)。本地在 ``page > 10`` 就停,
   不浪费一次 400。
2. **``pageSize`` 实测封顶 100** (请求 100/500/1000 都只回 100), 但**不报错** ——
   是静默钳制。本模块按「钳制」处理, 与任务文档的验收标准一致。
3. **期刊 CSV 是 302 跳转到 S3 预签名 URL**, 且预签名**一小时后过期**。传输层
   支持重定向, 所以正常; 断点续传要留意 URL 会变。
4. **``/search/journals`` 的 ISSN 有 ``pissn`` 与 ``eissn`` 两个字段**, 而
   ``/search/articles`` 的记录把 ISSN 塞在 ``bibjson.identifier[]`` 里
   (``type`` 为 ``pissn`` / ``eissn`` / ``doi``)。
"""

from __future__ import annotations

import csv
import io
import logging
import re
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree as ET

from pmhub.services.net import FetchError, TransientError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

API_BASE = "https://doaj.org"
OAI_BASE = "https://doaj.org"

API_PATH = "/api/search"
CSV_PATH = "/csv"
ARTICLE_OAI_PATH = "/oai.article"
JOURNAL_OAI_PATH = "/oai"

API_ENDPOINT = "doaj-api"
BULK_ENDPOINT = "doaj-bulk"

MAX_PAGE_SIZE = 100
MAX_PAGE = 10
PREFIXES = ("oai_dc", "oai_doaj")
_FULLTEXT = "fulltext"
_OAI_NS = "{http://www.openarchives.org/OAI/2.0/}"
_DOAJ_NS = "{http://doaj.org/features/oai_doaj/1.0/}"
_DC_NS = "{http://purl.org/dc/elements/1.1/}"
# ⚠️ ``oai_dc`` 前缀下有两层命名空间: 外层元素是 oai_dc 的, 里面 dc:* 是 DC 的
_OAIDC_NS = "{http://www.openarchives.org/OAI/2.0/oai_dc/}"
MAX_PAGES: int = 100_000
_TAG = re.compile(r"<[^>]+>")

__all__ = [
    "DoajArticle",
    "DoajJournal",
    "OaiPage",
    "fetch_journal_csv",
    "iter_articles",
    "iter_journals",
    "iter_oai_articles",
    "list_journals",
    "parse_journal_csv",
    "search_articles",
    "search_journals",
]


@dataclass(frozen=True, slots=True)
class DoajArticle:
    """``/search/articles`` 或 ``oai_doaj`` 的一条文章记录.

    **没有 PMID** —— 实测记录里只有 DOI 与期刊 ISSN。

    ``fulltext_links`` 只收 ``link[].type == "fulltext"`` 的条目。实测它就是**一个
    入口链接而不是稳定直链** (指向 ``europepmc.org`` 之类), 别当下载源用。
    """

    doi: str | None
    title: str | None
    journal_title: str | None
    journal_issns: tuple[str, ...]
    publication_date: str | None
    year: str | None
    month: str | None
    fulltext_links: tuple[str, ...]
    abstract: str | None
    oai_id: str | None


@dataclass(frozen=True, slots=True)
class DoajJournal:
    """一条期刊记录.

    来源有两个形态: ``/search/journals`` 的 ``bibjson`` 与 ``/csv`` 的宽表。
    这里取两边共有的核心字段。
    """

    title: str | None
    pissn: str | None
    eissn: str | None
    publisher: str | None
    country: str | None
    oa_start_year: int | None
    licenses: tuple[str, ...]
    apc_has: bool | None
    lcc_codes: tuple[str, ...]
    article_count: int | None
    doaj_id: str | None


@dataclass(frozen=True, slots=True)
class OaiPage:
    """一页 OAI 响应."""

    records: tuple[DoajArticle, ...]
    token: str | None
    complete_list_size: int | None
    cursor: int | None


@dataclass(frozen=True, slots=True)
class OaiQuery:
    """OAI harvest 的输入."""

    prefix: str = "oai_doaj"
    from_date: str | None = None
    until_date: str | None = None
    set_spec: str | None = None


@dataclass(frozen=True, slots=True)
class ApiQuery:
    """``/api/search`` 的输入."""

    kind: str
    query: str
    page: int = 1
    page_size: int = MAX_PAGE_SIZE


def search_articles(
    http: HttpTransport,
    query: str,
    *,
    page: int = 1,
    page_size: int = MAX_PAGE_SIZE,
    endpoint: str = API_ENDPOINT,
) -> tuple[DoajArticle, ...]:
    """检索文章.

    Args:
        http: 传输层客户端.
        query: 检索式 (如 ``doi:10.1371/journal.pone.0000217``).
        page: 页码 (从 1 起). 实测 **page > 10 会被源侧以 400 拒绝**.
        page_size: 每页条数, 实测封顶 :data:`MAX_PAGE_SIZE`.
        endpoint: 端点名.

    Returns:
        :class:`DoajArticle` 元组.

    Raises:
        ValueError: ``page`` < 1.
        FetchError: 源侧拒绝 (含「超过 1000 条」的 400).
    """
    return tuple(
        _article(item)
        for item in _search(
            http,
            ApiQuery(kind="articles", query=query, page=page, page_size=page_size),
            endpoint=endpoint,
        )
    )


def iter_articles(
    http: HttpTransport,
    query: str,
    *,
    page_size: int = MAX_PAGE_SIZE,
    limit: int | None = None,
    endpoint: str = API_ENDPOINT,
) -> Iterator[DoajArticle]:
    """翻页遍历文章检索结果.

    ⚠️ **最多只有 1000 条** —— 源侧对 ``page > 10`` 直接返回 400。本函数翻到
    :data:`MAX_PAGE` 就停, 不发那次注定失败的请求。要更大范围请走
    :func:`iter_oai_articles`。
    """
    produced = 0
    for page in range(1, MAX_PAGE + 1):
        found = search_articles(http, query, page=page, page_size=page_size, endpoint=endpoint)
        if not found:
            return
        for article in found:
            yield article
            produced += 1
            if limit is not None and produced >= limit:
                return


def search_journals(
    http: HttpTransport,
    query: str,
    *,
    page: int = 1,
    page_size: int = MAX_PAGE_SIZE,
    endpoint: str = API_ENDPOINT,
) -> tuple[DoajJournal, ...]:
    """检索期刊. ``page_size`` 同样封顶 100, ``page`` 同样封顶 10."""
    return tuple(
        _journal(item)
        for item in _search(
            http,
            ApiQuery(kind="journals", query=query, page=page, page_size=page_size),
            endpoint=endpoint,
        )
    )


def iter_journals(
    http: HttpTransport,
    query: str,
    *,
    page_size: int = MAX_PAGE_SIZE,
    limit: int | None = None,
    endpoint: str = API_ENDPOINT,
) -> Iterator[DoajJournal]:
    """翻页遍历期刊检索结果 (同样受 1000 条上限约束)."""
    produced = 0
    for page in range(1, MAX_PAGE + 1):
        found = search_journals(http, query, page=page, page_size=page_size, endpoint=endpoint)
        if not found:
            return
        for journal in found:
            yield journal
            produced += 1
            if limit is not None and produced >= limit:
                return


def list_journals(
    http: HttpTransport,
    *,
    limit: int | None = None,
    chunk_size: int = MAX_PAGE_SIZE,
    endpoint: str = API_ENDPOINT,
) -> Iterator[DoajJournal]:
    """按 ``*`` 遍历期刊 —— 这是「遍历全部期刊」的唯一 API 途径.

    实测期刊总数 23,544, 远没到 1000 条上限对文章那样的瓶颈: ``page`` 到 10 就
    拿满了 1000 条, 剩下的要靠 ``chunk_size`` 之外的手段。**调用方应当优先用
    :func:`fetch_journal_csv`** —— 那个没有上限。
    """
    if limit is not None and limit <= 0:
        return
    cap = limit if limit is not None else 1000
    produced = 0
    page = 1
    while produced < cap and page <= MAX_PAGE:
        found = search_journals(http, "*", page=page, page_size=chunk_size, endpoint=endpoint)
        if not found:
            return
        for journal in found:
            yield journal
            produced += 1
            if produced >= cap:
                return
        page += 1


def fetch_journal_csv(
    http: HttpTransport,
    dest: Path,
    *,
    resume: bool = True,
    endpoint: str = BULK_ENDPOINT,
) -> Path:
    """下载期刊 CSV (实测 25.6 MB, 23,544 行, 52 列).

    源侧是 **302 跳转到 S3 预签名 URL**, 传输层自动跟随。断点续传仍可用, 但每次
    重试都会拿到新的预签名 URL —— 这不影响正确性, 只影响服务端日志。

    Args:
        http: 传输层客户端.
        dest: 落地路径.
        resume: 是否断点续传.
        endpoint: 端点名.

    Returns:
        落地路径.
    """
    return http.stream_to(CSV_PATH, dest, endpoint=endpoint, resume=resume)


def parse_journal_csv(data: str) -> Iterator[DoajJournal]:
    """把期刊 CSV 的内容解析成 :class:`DoajJournal`.

    纯函数, 不碰网络 —— 25.6 MB 的文件在测试里不必真下。列名很长且含空格, 所以按
    **表头名**取列而不是按下标, 这样列顺序变了也不会静默错位。
    """
    reader = csv.DictReader(io.StringIO(data))
    if reader.fieldnames is None:
        msg = "empty journal CSV: no header"
        raise TransientError(msg, url=CSV_PATH)
    for row in reader:
        yield _csv_journal(row)


def iter_oai_articles(
    http: HttpTransport,
    spec: OaiQuery | None = None,
    *,
    limit: int | None = None,
    endpoint: str = API_ENDPOINT,
) -> Iterator[DoajArticle]:
    """用 OAI-PMH harvest 文章 (**无 1000 条上限**, 每页 300 条).

    这是 DOAJ 文章元数据唯一能翻全量的途径。实测 ``completeListSize`` 为
    16,204,946 (按更新时间口径, 比 API 的 13,697,335 多)。

    Args:
        http: 传输层客户端.
        spec: :class:`OaiQuery`; ``None`` 用默认 (``oai_doaj`` 全量).
        limit: 最多产出多少条.
        endpoint: 端点名.

    Yields:
        逐条 :class:`DoajArticle`.

    Raises:
        ValueError: ``prefix`` 非法.
        FetchError: 源侧回 ``<error>``.
    """
    query = spec or OaiQuery()
    if query.prefix not in PREFIXES:
        msg = f"metadataPrefix must be one of {PREFIXES}, got {query.prefix!r}"
        raise ValueError(msg)
    if limit is not None and limit <= 0:
        return
    produced = 0
    for page in _iter_oai_pages(http, ARTICLE_OAI_PATH, query, endpoint=endpoint):
        for article in page.records:
            yield article
            produced += 1
            if limit is not None and produced >= limit:
                return


def _search(
    http: HttpTransport,
    spec: ApiQuery,
    *,
    endpoint: str,
) -> tuple[Mapping[str, Any], ...]:
    if spec.page < 1:
        msg = f"page must be >= 1, got {spec.page}"
        raise ValueError(msg)
    size = min(spec.page_size, MAX_PAGE_SIZE)
    if size != spec.page_size:
        logger.debug("page_size %d clamped to %d", spec.page_size, MAX_PAGE_SIZE)
    path = f"{API_PATH}/{spec.kind}/{urllib.parse.quote(spec.query, safe='')}"
    payload = http.get_json(
        f"{path}?{urllib.parse.urlencode({'page': spec.page, 'pageSize': size})}",
        endpoint=endpoint,
    )
    if not isinstance(payload, dict):
        msg = "search response is not an object"
        raise _malformed(msg, payload, path)
    results = payload.get("results")
    if not isinstance(results, list):
        msg = "search response has no results array"
        raise _malformed(msg, payload, path)
    return tuple(item for item in results if isinstance(item, dict))


def _article(raw: Mapping[str, Any]) -> DoajArticle:
    bibjson = _mapping(raw.get("bibjson"))
    return DoajArticle(
        doi=_identifier(bibjson, "doi"),
        title=_optional(bibjson.get("title")),
        journal_title=_optional(_mapping(bibjson.get("journal")).get("title")),
        journal_issns=tuple(
            value
            for item in _as_list(_mapping(bibjson.get("journal")).get("issns"))
            if (value := _str(item))
        ),
        publication_date=_publication_date(bibjson),
        year=_optional(bibjson.get("year")),
        month=_optional(bibjson.get("month")),
        fulltext_links=tuple(
            url
            for item in _as_list(bibjson.get("link"))
            if isinstance(item, dict)
            and item.get("type") == _FULLTEXT
            and (url := _str(item.get("url")))
        ),
        abstract=_strip_html(_optional(bibjson.get("abstract"))),
        oai_id=_optional(raw.get("id")),
    )


def _journal(raw: Mapping[str, Any]) -> DoajJournal:
    bibjson = _mapping(raw.get("bibjson"))
    publisher = _mapping(bibjson.get("publisher"))
    oa_start = bibjson.get("oa_start")
    return DoajJournal(
        title=_optional(bibjson.get("title")),
        pissn=_optional(bibjson.get("pissn")),
        eissn=_optional(bibjson.get("eissn")),
        publisher=_optional(publisher.get("name")),
        country=_optional(publisher.get("country")),
        oa_start_year=oa_start
        if isinstance(oa_start, int) and not isinstance(oa_start, bool)
        else None,
        licenses=tuple(
            value
            for item in _as_list(bibjson.get("license"))
            if isinstance(item, dict) and (value := _str(item.get("type")))
        ),
        apc_has=_bool(_mapping(bibjson.get("apc")).get("has_apc")),
        lcc_codes=tuple(
            code
            for item in _as_list(bibjson.get("subject"))
            if isinstance(item, dict) and (code := _str(item.get("code")))
        ),
        article_count=None,
        doaj_id=_optional(raw.get("id")),
    )


def _csv_journal(row: Mapping[str, str]) -> DoajJournal:
    count = row.get("Number of Article Records", "").strip()
    return DoajJournal(
        title=_column(row, "Journal title"),
        pissn=_column(row, "Journal ISSN (print version)"),
        eissn=_column(row, "Journal EISSN (online version)"),
        publisher=_column(row, "Publisher"),
        country=_column(row, "Country of publisher"),
        oa_start_year=_year(
            row.get("When did the journal start to publish all content using an open license?")
        ),
        licenses=tuple(
            part.strip() for part in (row.get("Journal license") or "").split(",") if part.strip()
        ),
        apc_has=_yes_no(row.get("APC")),
        lcc_codes=tuple(
            part.strip() for part in (row.get("LCC Codes") or "").split(",") if part.strip()
        ),
        article_count=int(count) if count.isdigit() else None,
        doaj_id=_column(row, "URL in DOAJ"),
    )


def _iter_oai_pages(
    http: HttpTransport,
    path: str,
    spec: OaiQuery,
    *,
    endpoint: str,
) -> Iterator[OaiPage]:
    params: dict[str, str] = {"verb": "ListRecords", "metadataPrefix": spec.prefix}
    if spec.from_date:
        params["from"] = spec.from_date
    if spec.until_date:
        params["until"] = spec.until_date
    if spec.set_spec:
        params["set"] = spec.set_spec
    token: str | None = None
    for _ in range(MAX_PAGES):
        url = (
            f"{path}?{urllib.parse.urlencode(params)}"
            if token is None
            else f"{path}?{urllib.parse.urlencode({'verb': 'ListRecords', 'resumptionToken': token})}"
        )
        root = _get_xml(http, url, endpoint=endpoint)
        block = root.find(f"{_OAI_NS}ListRecords")
        if block is None:
            msg = "ListRecords response has no ListRecords block"
            raise _malformed(msg, ET.tostring(root, encoding="unicode"), path)
        page = OaiPage(
            records=tuple(_oai_article(item) for item in block.findall(f"{_OAI_NS}record")),
            token=_token(block),
            complete_list_size=_int_or_none(_token_element(block)),
            cursor=_cursor(block),
        )
        yield page
        token = page.token
        if token is None:
            return
    msg = f"harvest did not terminate after {MAX_PAGES} pages"
    raise _malformed(msg, path, path)


def _oai_article(item: ET.Element) -> DoajArticle:
    header = item.find(f"{_OAI_NS}header")
    identifier = header.findtext(f"{_OAI_NS}identifier") if header is not None else None
    metadata = item.find(f"{_OAI_NS}metadata")
    payload = _payload(metadata)
    if payload is None:
        return DoajArticle(
            doi=None,
            title=None,
            journal_title=None,
            journal_issns=(),
            publication_date=None,
            year=None,
            month=None,
            fulltext_links=(),
            abstract=None,
            oai_id=identifier,
        )
    return DoajArticle(
        doi=_oai_text(payload, "doi"),
        title=_oai_text(payload, "title"),
        journal_title=_oai_text(payload, "journalTitle"),
        journal_issns=tuple(
            value for tag in ("issn", "eissn") if (value := _oai_text(payload, tag)) is not None
        ),
        publication_date=_oai_text(payload, "publicationDate"),
        year=None,
        month=None,
        fulltext_links=tuple(
            (element.text or "").strip()
            for element in payload.iter()
            if element.tag == f"{_DOAJ_NS}fullTextUrl" and (element.text or "").strip()
        ),
        abstract=_oai_text(payload, "abstract"),
        oai_id=identifier,
    )


def _payload(metadata: ET.Element | None) -> ET.Element | None:
    """``metadata`` 下的第一个子元素 (``doajArticle`` 或 ``dc``)."""
    if metadata is None:
        return None
    for child in metadata:
        if child.tag in {f"{_DOAJ_NS}doajArticle", f"{_OAIDC_NS}dc"}:
            return child
    return None


def _oai_text(payload: ET.Element, tag: str) -> str | None:
    """两种 prefix 的命名空间不同, 依次试."""
    for namespace in (_DOAJ_NS, _DC_NS):
        found = payload.find(f"{namespace}{tag}")
        if found is not None and found.text and found.text.strip():
            return found.text.strip()
    return None


def _get_xml(http: HttpTransport, url: str, *, endpoint: str) -> ET.Element:
    raw = http.get_bytes(url, endpoint=endpoint)
    try:
        root = ET.fromstring(raw)  # noqa: S314  (OAI 响应体, 非用户输入)
    except ET.ParseError as exc:
        msg = "OAI response is not valid XML"
        raise _malformed(msg, raw[:256], url) from exc
    error = root.find(f"{_OAI_NS}error")
    if error is not None:
        msg = f"OAI error {error.get('code') or ''}: {(error.text or '').strip()}"
        raise FetchError(msg, url=url, body=(error.text or "").encode())
    return root


def _token_element(block: ET.Element) -> ET.Element | None:
    return block.find(f"{_OAI_NS}resumptionToken")


def _token(block: ET.Element) -> str | None:
    element = _token_element(block)
    value = element.text.strip() if element is not None and element.text else ""
    return value or None


def _cursor(block: ET.Element) -> int | None:
    element = _token_element(block)
    if element is None:
        return None
    raw = element.get("cursor")
    return int(raw) if raw is not None and raw.isdigit() else None


def _int_or_none(element: ET.Element | None) -> int | None:
    if element is None:
        return None
    raw = element.get("completeListSize")
    return int(raw) if raw is not None and raw.isdigit() else None


def _identifier(bibjson: Mapping[str, Any], kind: str) -> str | None:
    for item in _as_list(bibjson.get("identifier")):
        if isinstance(item, dict) and item.get("type") == kind:
            value = _str(item.get("id"))
            if value:
                return value
    return None


def _publication_date(bibjson: Mapping[str, Any]) -> str | None:
    """源侧把年月拆成 ``year`` / ``month`` 两个字段, 没有现成的完整日期."""
    year = _str(bibjson.get("year"))
    if not year:
        return None
    month = _str(bibjson.get("month"))
    return f"{year}-{int(month):02d}" if month.isdigit() else year


def _strip_html(value: str | None) -> str | None:
    """``abstract`` 里带 ``<p>`` 之类的标签 (实测), 直接留着会污染下游."""
    if value is None:
        return None
    if "<" not in value:
        return value
    return _TAG.sub("", value).strip() or None


def _column(row: Mapping[str, str], name: str) -> str | None:
    value = (row.get(name) or "").strip()
    return value or None


def _year(raw: str | None) -> int | None:
    value = (raw or "").strip()
    return int(value) if value.isdigit() else None


def _yes_no(raw: str | None) -> bool | None:
    value = (raw or "").strip().lower()
    if value in {"yes", "y", "true"}:
        return True
    if value in {"no", "n", "false"}:
        return False
    return None


def _bool(raw: object) -> bool | None:
    return raw if isinstance(raw, bool) else None


def _mapping(raw: object) -> Mapping[str, Any]:
    return raw if isinstance(raw, dict) else {}


def _as_list(raw: object) -> list[Any]:
    return raw if isinstance(raw, list) else []


def _str(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _optional(raw: object) -> str | None:
    value = _str(raw).strip()
    return value or None


def _malformed(message: str, payload: object, url: str) -> FetchError:
    return FetchError(message, url=url, body=repr(payload)[:256].encode())
