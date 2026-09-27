"""arXiv: OAI-PMH 元数据 harvest 与 S3 bulk 清单.

**元数据侧是成本最低的 arXiv ID 来源** —— 全量约 2500 次请求、约 3 GB, 匿名可用。
**全文侧不下** —— S3 bucket 是 Requester Pays (匿名 403), 且官方 dataPolicy 明写
"Full-content harvesting not permitted (except by special arrangement)"。
本模块只做清单解析, 供调用方在拿到 AWS 凭证后再决定要不要拉。

⚠️ **OAI 的 ``resumptionToken`` 不能再次 URL 编码**: 源侧给出的值本身就是
percent-encoded 的 ``verb=...&skip=N`` 串。再编一次 (``%`` -> ``%25``) 会被判
``badVerb``。实测还必须**同时带上 ``verb=ListRecords``** —— 只给 token 也是
``badVerb`` (与 OAI-PMH 规范的建议不同, 属 arXiv 的实现特点)。

⚠️ **arXiv ID 有两种形态**: 新式 ``2107.07420`` 与**旧式** ``math.GT/0309136``
(2007 年 4 月以前)。实测 2005 年的记录里全是旧式, 所以不能按新式的正则筛。
本模块**原样产出** ``<id>``, 不在这里归一 —— 是否支持旧式由 ``ingest/`` 决定
(:mod:`pmhub.services.ids` 目前只认新式)。
"""

from __future__ import annotations

import logging
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from pmhub.services.net import FetchError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

OAI_BASE = "https://oaipmh.arxiv.org"
S3_BASE = "https://arxiv.s3.amazonaws.com"

OAI_PATH = "/oai"
PDF_MANIFEST_PATH = "/pdf/arXiv_pdf_manifest.xml"
SRC_MANIFEST_PATH = "/src/arXiv_src_manifest.xml"

OAI_ENDPOINT = "arxiv-oai"
S3_ENDPOINT = "arxiv-s3"

PREFIXES = ("oai_dc", "arXiv", "arXivOld", "arXivRaw")

_OAI_NS = "{http://www.openarchives.org/OAI/2.0/}"
_ARXIV_NS = "{http://arxiv.org/OAI/arXiv/}"
_RAW_NS = "{http://arxiv.org/OAI/arXivRaw/}"
MAX_PAGES: int = 100_000

__all__ = [
    "ArxivRecord",
    "BulkFile",
    "OaiAuthor",
    "OaiIdentify",
    "fetch_pdf_manifest",
    "fetch_src_manifest",
    "iter_records",
    "oai_identify",
    "oai_list_sets",
    "parse_bulk_manifest",
]


@dataclass(frozen=True, slots=True)
class OaiAuthor:
    """``<author>`` —— 名称被拆成姓与名两部分."""

    keyname: str
    forenames: str | None


@dataclass(frozen=True, slots=True)
class OaiIdentify:
    """``Identify`` 的响应.

    ``description`` 里装着 arXiv 的 dataPolicy 原文 (含 ``Full-content harvesting
    not permitted``), 所以整块留成字符串 —— 它是判断能否下游使用的依据。
    """

    repository_name: str
    base_url: str
    protocol_version: str
    earliest_datestamp: str
    deleted_record: str
    granularity: str
    description: str


@dataclass(frozen=True, slots=True)
class ArxivRecord:
    """一条 OAI 记录.

    ``arxiv_id`` **可能是旧式** (``math.GT/0309136``) —— 实测 2005 年的记录全是
    旧式, 不筛不归一。

    ``deleted`` 来自 ``header`` 的 ``status="deleted"`` 属性
    (``deletedRecord=persistent``), 这类记录没有 ``metadata`` 块, 其余字段全为
    ``None``。
    """

    arxiv_id: str
    datestamp: str
    sets: tuple[str, ...]
    created: str | None
    updated: str | None
    title: str | None
    abstract: str | None
    doi: str | None
    journal_ref: str | None
    comments: str | None
    categories: str | None
    license: str | None
    authors: tuple[OaiAuthor, ...]
    deleted: bool


@dataclass(frozen=True, slots=True)
class BulkFile:
    """bulk 清单 (``arXiv_pdf_manifest.xml`` / ``arXiv_src_manifest.xml``) 的一项.

    字段名与源一致。``content_md5sum`` 是**包内各文件的** MD5 串联值,
    ``md5sum`` 是 **tar 包本身**的 MD5 —— 校验下载用后者。
    """

    filename: str
    yymm: str
    seq_num: int
    num_items: int
    size: int
    md5sum: str
    content_md5sum: str
    first_item: str
    last_item: str
    timestamp: str


def oai_identify(http: HttpTransport, *, endpoint: str = OAI_ENDPOINT) -> OaiIdentify:
    """取 ``Identify``.

    Args:
        http: 传输层客户端.
        endpoint: 端点名.

    Returns:
        :class:`OaiIdentify`.

    Raises:
        FetchError: 响应不是 OAI 信封, 或源侧回了 ``<error>``.
    """
    root = _request(http, {"verb": "Identify"}, endpoint=endpoint)
    block = root.find(f"{_OAI_NS}Identify")
    if block is None:
        msg = "Identify response has no Identify block"
        raise _malformed(msg)
    return OaiIdentify(
        repository_name=_text(block, f"{_OAI_NS}repositoryName"),
        base_url=_text(block, f"{_OAI_NS}baseURL"),
        protocol_version=_text(block, f"{_OAI_NS}protocolVersion"),
        earliest_datestamp=_text(block, f"{_OAI_NS}earliestDatestamp"),
        deleted_record=_text(block, f"{_OAI_NS}deletedRecord"),
        granularity=_text(block, f"{_OAI_NS}granularity"),
        description=ET.tostring(block, encoding="unicode") if block is not None else "",
    )


def oai_list_sets(http: HttpTransport, *, endpoint: str = OAI_ENDPOINT) -> tuple[str, ...]:
    """列出全部 ``setSpec`` (physics / math / cs / ... 及其子类)."""
    root = _request(http, {"verb": "ListSets"}, endpoint=endpoint)
    block = root.find(f"{_OAI_NS}ListSets")
    if block is None:
        msg = "ListSets response has no ListSets block"
        raise _malformed(msg)
    return tuple(
        spec
        for item in block.findall(f"{_OAI_NS}set")
        if (spec := _text(item, f"{_OAI_NS}setSpec"))
    )


@dataclass(frozen=True, slots=True)
class HarvestQuery:
    """一次 harvest 的输入."""

    prefix: str = "arXiv"
    set_spec: str | None = None
    from_date: str | None = None
    until_date: str | None = None


def iter_records(
    http: HttpTransport,
    query: HarvestQuery | None = None,
    *,
    limit: int | None = None,
    endpoint: str = OAI_ENDPOINT,
) -> Iterator[ArxivRecord]:
    """Harvest 记录, 自动用 ``resumptionToken`` 续页.

    实测单页固定 1300 条, 每日新增约一个分页。

    Args:
        http: 传输层客户端.
        query: :class:`HarvestQuery`; ``None`` 用默认 (``arXiv`` 全库).
        limit: 最多产出多少条; ``None`` 表示翻到底.
        endpoint: 端点名.

    Yields:
        逐条 :class:`ArxivRecord` (含 ``deleted=True`` 的记录).

    Raises:
        ValueError: ``prefix`` 不是实测支持的四种之一.
        FetchError: 源侧回 ``<error>`` 或响应不是 OAI 信封.
    """
    spec = query or HarvestQuery()
    if spec.prefix not in PREFIXES:
        msg = f"metadataPrefix must be one of {PREFIXES}, got {spec.prefix!r}"
        raise ValueError(msg)
    if limit is not None and limit <= 0:
        return
    params = _list_params(spec)
    produced = 0
    token: str | None = None
    for _ in range(MAX_PAGES):
        root = (
            _request(http, params, endpoint=endpoint)
            if token is None
            else _request_with_token(http, token, endpoint=endpoint)
        )
        block = root.find(f"{_OAI_NS}ListRecords")
        if block is None:
            msg = "ListRecords response has no ListRecords block"
            raise _malformed(msg)
        for item in block.findall(f"{_OAI_NS}record"):
            yield _record(item)
            produced += 1
            if limit is not None and produced >= limit:
                return
        token = _resumption_token(block)
        if token is None:
            return
    msg = f"harvest did not terminate after {MAX_PAGES} pages"
    raise _malformed(msg)


def _list_params(spec: HarvestQuery) -> dict[str, str]:
    params: dict[str, str] = {"verb": "ListRecords", "metadataPrefix": spec.prefix}
    if spec.set_spec:
        params["set"] = spec.set_spec
    if spec.from_date:
        params["from"] = spec.from_date
    if spec.until_date:
        params["until"] = spec.until_date
    return params


def parse_bulk_manifest(data: bytes) -> tuple[BulkFile, ...]:
    """解析 bulk 清单. 根元素是 ``arXivPDF`` 或 ``arXivSRC``, 两者结构相同.

    纯函数, 不碰网络 —— 清单本身在 Requester Pays 的 bucket 里, 只有拿到凭证的
    调用方才取得到, 所以解析必须能独立测试。
    """
    try:
        root = ET.fromstring(data)  # noqa: S314  (源侧清单, 非用户输入)
    except ET.ParseError as exc:
        msg = "bulk manifest is not valid XML"
        raise _malformed(msg) from exc
    return tuple(item for entry in root.findall("file") if (item := _bulk_file(entry)) is not None)


def fetch_pdf_manifest(http: HttpTransport, *, endpoint: str = S3_ENDPOINT) -> tuple[BulkFile, ...]:
    """取 PDF bulk 清单 (约 2.7 TB 的分片索引).

    ⚠️ 清单在 ``arxiv`` bucket 里, 而该 bucket 是 **Requester Pays** —— 匿名请求
    返回 403 ``Anonymous users cannot invoke requests against Requester Pays
    buckets`` (实测, 带上 ``x-amz-request-payer`` 头也没用, 缺的是 AWS 签名)。
    调用方需要自行在端点上补齐凭证, 否则这一步必然失败。
    """
    return parse_bulk_manifest(http.get_bytes(PDF_MANIFEST_PATH, endpoint=endpoint))


def fetch_src_manifest(http: HttpTransport, *, endpoint: str = S3_ENDPOINT) -> tuple[BulkFile, ...]:
    """取源码 bulk 清单. 同 :func:`fetch_pdf_manifest` 的 Requester Pays 限制."""
    return parse_bulk_manifest(http.get_bytes(SRC_MANIFEST_PATH, endpoint=endpoint))


def _request(http: HttpTransport, params: Mapping[str, str], *, endpoint: str) -> ET.Element:
    url = f"{OAI_PATH}?{urllib.parse.urlencode(params)}"
    return _get_xml(http, url, endpoint=endpoint)


def _request_with_token(http: HttpTransport, token: str, *, endpoint: str) -> ET.Element:
    """用 ``resumptionToken`` 翻页.

    两处与直觉相反, 都来自实测:

    - token **自带** percent-encoding, 再走 ``urlencode`` 会把 ``%`` 编成 ``%25``,
      源侧判 ``badVerb``。所以直接拼进 query。
    - 必须**同时带上 ``verb=ListRecords``** —— 只给 token 也是 ``badVerb``。
    """
    url = f"{OAI_PATH}?verb=ListRecords&resumptionToken={token}"
    return _get_xml(http, url, endpoint=endpoint)


def _get_xml(http: HttpTransport, url: str, *, endpoint: str) -> ET.Element:
    raw = http.get_bytes(url, endpoint=endpoint)
    try:
        root = ET.fromstring(raw)  # noqa: S314  (OAI 响应体, 非用户输入)
    except ET.ParseError as exc:
        msg = "OAI response is not valid XML"
        raise _malformed(msg) from exc
    error = root.find(f"{_OAI_NS}error")
    if error is not None:
        code = error.get("code") or ""
        msg = f"OAI error {code}: {(error.text or '').strip()}"
        raise FetchError(msg, url=url, body=(error.text or "").encode())
    return root


def _resumption_token(block: ET.Element) -> str | None:
    return block.findtext(f"{_OAI_NS}resumptionToken") or None


def _record(item: ET.Element) -> ArxivRecord:
    header = item.find(f"{_OAI_NS}header")
    identifier = header.findtext(f"{_OAI_NS}identifier") if header is not None else None
    deleted = header is not None and header.get("status") == "deleted"
    metadata = item.find(f"{_OAI_NS}metadata")
    payload = _payload(metadata)
    return ArxivRecord(
        arxiv_id=_strip_identifier(identifier or ""),
        datestamp=(header.findtext(f"{_OAI_NS}datestamp") or "") if header is not None else "",
        sets=_sets(header),
        created=_findtext(payload, "created"),
        updated=_findtext(payload, "updated"),
        title=_findtext(payload, "title"),
        abstract=_findtext(payload, "abstract"),
        doi=_findtext(payload, "doi"),
        journal_ref=_findtext(payload, "journal-ref"),
        comments=_findtext(payload, "comments"),
        categories=_findtext(payload, "categories"),
        license=_findtext(payload, "license"),
        authors=_authors(payload),
        deleted=deleted,
    )


def _sets(header: ET.Element | None) -> tuple[str, ...]:
    if header is None:
        return ()
    return tuple(element.text for element in header.findall(f"{_OAI_NS}setSpec") if element.text)


def _payload(metadata: ET.Element | None) -> ET.Element | None:
    """取 ``metadata`` 里的第一个子元素 (``arXiv`` 或 ``arXivRaw`` 命名空间)."""
    if metadata is None:
        return None
    for child in metadata:
        if child.tag in {f"{_ARXIV_NS}arXiv", f"{_RAW_NS}arXivRaw"}:
            return child
    return None


def _authors(payload: ET.Element | None) -> tuple[OaiAuthor, ...]:
    """``arXiv`` 前缀下是 ``<authors><author>...</authors>`` 的嵌套结构.

    ⚠️ ``arXivRaw`` 的作者**不做拆分** —— 实测它是 ``Mark Goresky (IAS), Robert
    Kottwitz (University of Chicago)`` 这样的整串, 拆出来会丢掉机构信息。
    本模块只在 ``arXiv`` 前缀下产出作者。
    """
    if payload is None:
        return ()
    group = payload.find(f"{_ARXIV_NS}authors")
    if group is None:
        return ()
    return tuple(
        author
        for item in group.findall(f"{_ARXIV_NS}author")
        if (author := _author(item)) is not None
    )


def _author(item: ET.Element) -> OaiAuthor | None:
    keyname = _findtext(item, "keyname")
    if not keyname:
        return None
    return OaiAuthor(keyname=keyname, forenames=_findtext(item, "forenames"))


def _bulk_file(entry: ET.Element) -> BulkFile | None:
    """Bulk 清单**没有命名空间** (根元素 ``arXivPDF`` / ``arXivSRC`` 是裸标签)."""
    filename = entry.findtext("filename")
    if not filename:
        logger.debug("skipping bulk manifest entry without filename")
        return None
    return BulkFile(
        filename=filename,
        yymm=entry.findtext("yymm") or "",
        seq_num=_number(entry.findtext("seq_num")),
        num_items=_number(entry.findtext("num_items")),
        size=_number(entry.findtext("size")),
        md5sum=entry.findtext("md5sum") or "",
        content_md5sum=entry.findtext("content_md5sum") or "",
        first_item=entry.findtext("first_item") or "",
        last_item=entry.findtext("last_item") or "",
        timestamp=entry.findtext("timestamp") or "",
    )


def _strip_identifier(identifier: str) -> str:
    """``oai:arXiv.org:2107.07420`` -> ``2107.07420`` (旧式 ID 里的 ``/`` 保留)."""
    return identifier.removeprefix("oai:arXiv.org:")


def _findtext(element: ET.Element | None, tag: str) -> str | None:
    """在任一命名空间下找子元素 —— ``arXiv`` 与 ``arXivRaw`` 的命名空间不同."""
    if element is None:
        return None
    value = element.findtext(f"{_ARXIV_NS}{tag}")
    if value is None:
        value = element.findtext(f"{_RAW_NS}{tag}")
    return value or None


def _text(element: ET.Element, tag: str) -> str:
    return element.findtext(tag) or ""


def _number(raw: str | None) -> int:
    return int(raw) if raw is not None and raw.lstrip("-").isdigit() else 0


def _malformed(message: str) -> FetchError:
    return FetchError(message, url=OAI_BASE)
