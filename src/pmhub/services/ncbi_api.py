"""NCBI 查询 API: ID Converter 与 E-utilities esearch.

两个接口, 两种用途:

- **ID Converter** —— 任意 ID 互转 (PMID / PMCID / MID / DOI), 用于校验与补全。
  它**没有批量下载能力**, 官方对全量建表明确指向 ``PMC-ids.csv.gz`` (见
  :mod:`pmhub.services.ncbi_ftp`), 所以这里只做按需查询。
- **esearch** —— 按入库日期发现增量。``[pmcrdat]`` 是**入库日期**, 不是版本重写
  日期, 存量重写捕捉不到 (见任务文档 §4)。

实测的几处与设计草案不符, 均已在 :mod:`pmhub.services.ids` 与本文档记录:

1. **JSON 响应里没有 ``IsLive`` / ``ReleaseDate``** —— 这两个字段只在 ``format=csv``
   里出现 (实测 csv 表头 ``"PMID","PMCID","DOI","IsLive","ReleaseDate","ErrorMessage"``,
   且 ``ReleaseDate`` 在本次样本里恒为空串)。JSON 用每条记录的
   ``{"status":"error","errmsg":...}`` 表达「没找到」。本模块**只走 JSON**
   (它独有 ``versions`` 与 ``requested-id``), 因此 :class:`IdConvRecord` 里没有
   ``is_live`` / ``release_date``, 改用 ``error``。
2. **``idtype`` 不必传** —— 源侧自己识别 (DOI 与 MID 都识别得出)。混类型才报 400
   ``invalid_pmids``, 本模块在客户端就拦下。
3. **esearch 的错误用 HTTP 200 返回** —— ``retstart > 9998`` 与非法 db 名都在
   ``esearchresult.ERROR`` 里。不识别它就会把错误当「0 条结果」。
"""

from __future__ import annotations

import logging
import urllib.parse
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pmhub.services import ids
from pmhub.services.net import FetchError

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

IDCONV_BASE = "https://pmc.ncbi.nlm.nih.gov"
EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov"

IDCONV_PATH = "/tools/idconv/api/v1/articles/"
ESEARCH_PATH = "/entrez/eutils/esearch.fcgi"

IDCONV_ENDPOINT = "ncbi-idconv"
ESEARCH_ENDPOINT = "ncbi-eutils"

MAX_IDS = 200
MAX_RETMAX = 10_000
# 实测 retstart 的硬上限: 9999 起源侧返回 ERROR "cannot be larger than 9998"
MAX_RETSTART = 9998
_ERROR_BODY_LIMIT = 8192

__all__ = [
    "MAX_IDS",
    "Caller",
    "IdConvRecord",
    "IdConvVersion",
    "NcbiApiError",
    "Paging",
    "SearchQuery",
    "SearchResult",
    "convert_ids",
    "iter_converted",
    "iter_ids",
    "search",
    "search_count",
]


class NcbiApiError(FetchError):
    """源侧返回了结构化错误, 而不是取数失败.

    两种形态: esearch 用 HTTP 200 + ``esearchresult.ERROR`` (分页越界 / db 名非法),
    ID Converter 用 HTTP 400 + ``errors[].message``。
    """


@dataclass(frozen=True, slots=True)
class Caller:
    """调用方身份 (``tool`` / ``email``).

    源侧对两者缺失只 warning, 但生产应补 (见 ``docs/fetch.md`` §6)。做成参数对象
    是因为每个请求函数都要带它, 而它是**不读环境变量**的契约的落点。
    """

    tool: str | None = None
    email: str | None = None


@dataclass(frozen=True, slots=True)
class SearchQuery:
    """一次 esearch 的输入.

    ``retmax`` / ``retstart`` 是**单次请求**的分页; :func:`iter_ids` 会按自己的
    节奏覆盖它们。
    """

    db: str
    term: str
    retmax: int = 20
    retstart: int = 0


@dataclass(frozen=True, slots=True)
class Paging:
    """翻页遍历的节奏."""

    page_size: int = 1000
    limit: int | None = None


@dataclass(frozen=True, slots=True)
class IdConvVersion:
    """``versions=yes`` 时的一条版本记录.

    ``aiid`` (数字形态的 PMCID) 没有取 —— ``pmcid`` 已经蕴含它。
    """

    pmcid: str
    mid: str | None
    doi: str | None
    current: bool


@dataclass(frozen=True, slots=True)
class IdConvRecord:
    """ID Converter 的一条转换结果.

    ``requested_id`` 是**源侧回显的入参** —— 批量查询时靠它把结果对回请求。
    没找到的 ID 也在记录里 (``error`` 非空, 其余字段为 ``None``), 不抛异常:
    「这个 ID 不在 PMC 里」是正常结果, 不是失败。
    """

    requested_id: str
    pmid: str | None
    pmcid: str | None
    doi: str | None
    mid: str | None
    versions: tuple[IdConvVersion, ...]
    error: str | None

    @property
    def found(self) -> bool:
        """源侧是否给出了这条 ID 的映射."""
        return self.error is None


@dataclass(frozen=True, slots=True)
class SearchResult:
    """一次 esearch 的响应 (只取分页与命中数相关的部分)."""

    count: int
    retmax: int
    retstart: int
    ids: tuple[str, ...]
    query_translation: str | None


def convert_ids(
    http: HttpTransport,
    identifiers: Sequence[str],
    *,
    versions: bool = False,
    caller: Caller | None = None,
    endpoint: str = IDCONV_ENDPOINT,
) -> tuple[IdConvRecord, ...]:
    """批量转换 ID. 每条入参都会有一条对应的 :class:`IdConvRecord`.

    Args:
        http: 传输层客户端.
        identifiers: 待转换的 ID, **必须同类型**. 超过 :data:`MAX_IDS` 个,
            或混了不同类型, 都抛 ``ValueError`` 且**不发请求**.
        versions: 是否取全部版本 (``versions=yes``).
        caller: ``tool`` / ``email`` (缺失不影响结果, 源侧只 warning).
        endpoint: 端点名.

    Returns:
        与 ``identifiers`` 等长的记录元组, 顺序一致.

    Raises:
        ValueError: 数量超限或类型混杂, 或 ``identifiers`` 为空.
        NcbiApiError: 源侧以 400 拒绝 (客户端校验之外的形态).
        FetchError: 其余网络或服务端错误.

    """
    cleaned = _clean(identifiers)
    _check(cleaned)
    params: dict[str, str] = {"ids": ",".join(cleaned), "format": "json"}
    if versions:
        params["versions"] = "yes"
    _identify(params, caller)
    url = f"{IDCONV_PATH}?{urllib.parse.urlencode(params)}"
    payload = _get_json(http, url, endpoint)
    records = payload.get("records")
    if not isinstance(records, list):
        msg = "idconv payload has no records array"
        raise _malformed(msg, payload, url)
    return tuple(_record(item) for item in records if isinstance(item, dict))


def iter_converted(
    http: HttpTransport,
    identifiers: Sequence[str],
    *,
    versions: bool = False,
    caller: Caller | None = None,
    endpoint: str = IDCONV_ENDPOINT,
) -> Iterator[IdConvRecord]:
    """按 :data:`MAX_IDS` 分批转换任意长的 ID 列表.

    混类型仍会被拒 —— 分批只是解决数量上限, 分不开类型。整批都是空白的字串
    (或输入为空) 时**不发请求**, 直接产出空.
    """
    for start in range(0, len(identifiers), MAX_IDS):
        chunk = _clean(identifiers[start : start + MAX_IDS])
        if not chunk:
            continue
        yield from convert_ids(http, chunk, versions=versions, caller=caller, endpoint=endpoint)


def search(
    http: HttpTransport,
    query: SearchQuery,
    *,
    caller: Caller | None = None,
    endpoint: str = ESEARCH_ENDPOINT,
) -> SearchResult:
    """执行一次 esearch.

    Args:
        http: 传输层客户端.
        query: :class:`SearchQuery` (库名 / 检索式 / 单次分页).
        caller: ``tool`` / ``email``.
        endpoint: 端点名.

    Returns:
        :class:`SearchResult`.

    Raises:
        ValueError: ``retmax`` / ``retstart`` 越界.
        NcbiApiError: 源侧在 ``esearchresult.ERROR`` 里报了错 (HTTP 仍是 200).
        FetchError: 其余网络或服务端错误.

    """
    if not 0 <= query.retmax <= MAX_RETMAX:
        msg = f"retmax must be within 0..{MAX_RETMAX}, got {query.retmax}"
        raise ValueError(msg)
    if not 0 <= query.retstart <= MAX_RETSTART:
        msg = f"retstart must be within 0..{MAX_RETSTART}, got {query.retstart}"
        raise ValueError(msg)
    params: dict[str, str] = {
        "db": query.db,
        "term": query.term,
        "format": "json",
        "retmax": str(query.retmax),
        "retstart": str(query.retstart),
    }
    _identify(params, caller)
    url = f"{ESEARCH_PATH}?{urllib.parse.urlencode(params)}"
    payload = _get_json(http, url, endpoint)
    return _search_result(payload, url)


def search_count(
    http: HttpTransport,
    query: SearchQuery,
    *,
    caller: Caller | None = None,
    endpoint: str = ESEARCH_ENDPOINT,
) -> int:
    """只要命中数 (``retmax=0``)."""
    return search(http, replace(query, retmax=0), caller=caller, endpoint=endpoint).count


def iter_ids(
    http: HttpTransport,
    query: SearchQuery,
    paging: Paging | None = None,
    *,
    caller: Caller | None = None,
    endpoint: str = ESEARCH_ENDPOINT,
) -> Iterator[str]:
    """分页拿完一个检索式的全部 ID.

    ⚠️ **源侧看不全**: ``retstart`` 到 :data:`MAX_RETSTART` 就到底了, 再往后是
    ERROR。命中数超过 9999 时本函数**产出能拿到的部分并记 warning**, 不抛异常
    —— 「取不完」是源的固有限制, 不是调用出错。要全量请走 baseline。

    Args:
        http: 传输层客户端.
        query: :class:`SearchQuery` (``retmax`` / ``retstart`` 会被覆盖).
        paging: :class:`Paging` (每页条数 / 总上限).
        caller: ``tool`` / ``email``.
        endpoint: 端点名.

    Yields:
        PMID / PMCID (源侧返回的裸 ID 字符串).

    Raises:
        ValueError: ``page_size`` 越界.
        NcbiApiError: 源侧报错.
    """
    spec = paging or Paging()
    if not 1 <= spec.page_size <= MAX_RETMAX:
        msg = f"page_size must be within 1..{MAX_RETMAX}, got {spec.page_size}"
        raise ValueError(msg)
    if spec.limit is not None and spec.limit <= 0:
        return
    produced = 0
    for page in _pages(http, query, page_size=spec.page_size, caller=caller, endpoint=endpoint):
        for value in page.ids:
            yield value
            produced += 1
            if spec.limit is not None and produced >= spec.limit:
                return


def _pages(
    http: HttpTransport,
    query: SearchQuery,
    *,
    page_size: int,
    caller: Caller | None,
    endpoint: str,
) -> Iterator[SearchResult]:
    """按 ``retstart`` 翻页, 直到源侧翻不动."""
    retstart = 0
    while retstart <= MAX_RETSTART:
        result = search(
            http,
            replace(query, retmax=page_size, retstart=retstart),
            caller=caller,
            endpoint=endpoint,
        )
        if not result.ids:
            if result.count > retstart:
                logger.warning(
                    "%s: source returned no ids at retstart=%d of %d",
                    query.term,
                    retstart,
                    result.count,
                )
            return
        yield result
        retstart += len(result.ids)
        if retstart >= result.count:
            return
    logger.warning("%s: stopping early (source caps retstart at %d)", query.term, MAX_RETSTART)


def _record(raw: dict[str, Any]) -> IdConvRecord:
    return IdConvRecord(
        requested_id=_text(raw.get("requested-id")),
        pmid=_number(raw.get("pmid")),
        pmcid=_text(raw.get("pmcid")) or None,
        doi=_text(raw.get("doi")) or None,
        mid=_text(raw.get("mid")) or None,
        versions=tuple(
            version for item in raw.get("versions") or [] if (version := _version(item)) is not None
        ),
        error=_text(raw.get("errmsg")) or None,
    )


def _version(raw: object) -> IdConvVersion | None:
    if not isinstance(raw, dict):
        logger.debug("skipping non-dict idconv version")
        return None
    pmcid = _text(raw.get("pmcid"))
    if not pmcid:
        return None
    return IdConvVersion(
        pmcid=pmcid,
        mid=_text(raw.get("mid")) or None,
        doi=_text(raw.get("doi")) or None,
        current=raw.get("current") is True,
    )


def _search_result(payload: dict[str, Any], url: str) -> SearchResult:
    found = payload.get("esearchresult")
    if not isinstance(found, dict):
        msg = "esearch payload has no esearchresult"
        raise _malformed(msg, payload, url)
    error = found.get("ERROR")
    if isinstance(error, str) and error:
        raise NcbiApiError(error.strip(), url=url, status=None, body=error.encode())
    raw_ids = found.get("idlist")
    return SearchResult(
        count=_int(found.get("count")),
        retmax=_int(found.get("retmax")),
        retstart=_int(found.get("retstart")),
        ids=tuple(item for item in raw_ids if isinstance(item, str))
        if isinstance(raw_ids, list)
        else (),
        query_translation=_text(found.get("querytranslation")) or None,
    )


def _get_json(http: HttpTransport, url: str, endpoint: str) -> dict[str, Any]:
    payload = http.get_json(url, endpoint=endpoint)
    if not isinstance(payload, dict):
        msg = "response is not an object"
        raise _malformed(msg, payload, url)
    return payload


def _malformed(message: str, payload: object, url: str) -> FetchError:
    return FetchError(message, url=url, body=repr(payload)[:_ERROR_BODY_LIMIT].encode())


def _identify(params: dict[str, str], caller: Caller | None) -> None:
    """补上 ``tool`` / ``email``. 缺失只 warning, 所以是真可选."""
    if caller is None:
        return
    if caller.tool:
        params["tool"] = caller.tool
    if caller.email:
        params["email"] = caller.email


def _clean(identifiers: Sequence[str]) -> tuple[str, ...]:
    return tuple(value.strip() for value in identifiers if value and value.strip())


def _check(cleaned: tuple[str, ...]) -> None:
    """数量与类型的客户端校验 —— 提前失败, 不浪费一次 400."""
    if not cleaned:
        msg = "no identifiers given"
        raise ValueError(msg)
    if len(cleaned) > MAX_IDS:
        msg = f"ID Converter accepts at most {MAX_IDS} identifiers, got {len(cleaned)}"
        raise ValueError(msg)
    schemes = {_scheme(value) for value in cleaned}
    if len(schemes) > 1:
        msg = (
            "ID Converter cannot mix identifier types in one request; "
            f"got {sorted(str(scheme) for scheme in schemes)}"
        )
        raise ValueError(msg)


def _scheme(value: str) -> ids.Scheme | None:
    """按 :mod:`pmhub.services.ids` 的规则判类型; 认不出的归为一类交由源侧报错."""
    parsed = ids.parse(value)
    return parsed.scheme if parsed is not None else None


def _text(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _number(raw: object) -> str | None:
    """源侧把 pmid 写成数字, 这里统一成字符串 (归一在 ``ingest/``)."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return str(raw)
    return raw if isinstance(raw, str) and raw else None


def _int(raw: object) -> int:
    if isinstance(raw, str) and raw.lstrip("-").isdigit():
        return int(raw)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0
