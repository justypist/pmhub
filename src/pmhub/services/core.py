"""CORE: 聚合器里唯一自己托管 PDF 的那家.

CORE 的独特价值: OpenAIRE / BASE 只给元数据与外部链接, **只有 CORE 自己托管
5700 万份 PDF**, 所以它是「机构库绿 OA 全文」的实际下载源。:attr:`CoreWork.download_url`
就是那个直链。

## 实测的几处与文档草案不符

1. **路径必须带尾斜杠** —— ``/v3/search/works?q=...`` 返回 **301** 跳到
   ``/v3/search/works/?q=...``; 不跟随重定向就拿不到数据。本模块统一用带斜杠的
   路径。
2. **限额是 ``10 次 / 10 分钟`` 而不是文档写的「5 次 / 10 秒」**。实测响应头:
   ``x-ratelimit-limit: 10`` + ``x-ratelimit-retry-after: <now + 600s>``;
   连续请求会立刻 429, 且 Retry-After 一律指向 10 分钟后。对应
   ``net.Endpoint(window=(10, 600.0))``。
3. **``/v3/works/{id}`` 只有整数 id 一条路** —— ``/v3/works/doi:<DOI>`` 返回
   404 ``No route found``。按 DOI 查只能走检索 (``q=doi:"..."``), 而且实测会
   命中同一 DOI 的**多条**记录 (不同 data provider 各一条)。
4. **``fullText`` 对匿名用户是占位串** —— 实测恒为
   ``"Not available for public API users."``。别把它当正文。
5. **CORE 后端会返回 HTTP 200 + ``{"message":"Azure search failed ... 503"}``** ——
   这既不是空结果也不是 HTTP 层错误, 必须显式识别, 否则会被当成「0 条命中」。
6. **``offset`` 没有实测到的封顶** (offset=10000 仍正常), 但免费层限流下也跑不了
   多远; ``search_works`` 保留 ``offset`` 参数, 不假装有 cursor。
"""

from __future__ import annotations

import logging
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pmhub.services.net import FetchError, TransientError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

API_BASE = "https://api.core.ac.uk"
API_PATH = "/v3"

ENDPOINT = "core-api"

MAX_LIMIT = 100
_NOT_FOUND_STATUS = 404
_LIMIT_MESSAGE = "Azure search failed"
_RATE_MESSAGE = "rate has caused your service to exceed"

__all__ = [
    "CoreSearchPage",
    "CoreWork",
    "get_work",
    "iter_search",
    "search_works",
]


@dataclass(frozen=True, slots=True)
class CoreWork:
    """一条 CORE 记录 (只取与全文路由 / ID 图谱相关的字段).

    ``download_url`` 是 CORE **自托管**的 PDF 直链 —— 这是本模块存在的理由。
    实测它常常是空串 (记录来自 Crossref 这类只有元数据的 provider), 所以
    :attr:`has_fulltext` 会给出一个明确的判据。

    ``full_text`` 对匿名用户恒为 ``"Not available for public API users."``;
    这里原样保留而不是置 None —— 「源侧说了什么」比「我们猜它有没有正文」更可靠。
    """

    id: int
    doi: str | None
    title: str | None
    abstract: str | None
    year_published: int | None
    download_url: str | None
    full_text: str | None
    publisher: str | None
    language: str | None
    document_type: str | None
    arxiv_id: str | None
    pubmed_id: str | None
    mag_id: str | None
    source_fulltext_urls: tuple[str, ...]
    data_providers: tuple[str, ...]

    @property
    def has_fulltext(self) -> bool:
        """有没有可下载的自托管副本 (以 ``download_url`` 为准)."""
        return self.download_url is not None


@dataclass(frozen=True, slots=True)
class CoreSearchPage:
    """一页检索结果 (含总数, 供调用方判断要不要继续翻)."""

    total_hits: int
    limit: int
    offset: int
    results: tuple[CoreWork, ...]


def search_works(
    http: HttpTransport,
    query: str,
    *,
    limit: int = MAX_LIMIT,
    offset: int = 0,
    endpoint: str = ENDPOINT,
) -> CoreSearchPage:
    """检索一次.

    Args:
        http: 传输层客户端.
        query: CORE 检索式 (如 ``doi:"10.1038/nature12373"``).
        limit: 每次返回多少条, 上限 :data:`MAX_LIMIT`.
        offset: 从第几条开始.
        endpoint: 端点名.

    Returns:
        :class:`CoreSearchPage`.

    Raises:
        ValueError: ``limit`` / ``offset`` 越界.
        TransientError: 源侧后端过载 (HTTP 200 + ``Azure search failed``).
        FetchError: 响应形状不符预期.
    """
    if not 1 <= limit <= MAX_LIMIT:
        msg = f"limit must be within 1..{MAX_LIMIT}, got {limit}"
        raise ValueError(msg)
    if offset < 0:
        msg = f"offset must be >= 0, got {offset}"
        raise ValueError(msg)
    params = {"q": query, "limit": str(limit), "offset": str(offset)}
    path = f"{API_PATH}/search/works/?{urllib.parse.urlencode(params)}"
    payload = _json(http, path, endpoint)
    _check_backend(payload, path)
    results = payload.get("results")
    if not isinstance(results, list):
        msg = "search response has no results array"
        raise _malformed(msg, payload, path)
    return CoreSearchPage(
        total_hits=_count(payload.get("totalHits")),
        limit=_count(payload.get("limit")),
        offset=_count(payload.get("offset")),
        results=tuple(item for raw in results if (item := _work(raw)) is not None),
    )


def iter_search(
    http: HttpTransport,
    query: str,
    *,
    limit: int = MAX_LIMIT,
    max_results: int | None = None,
    endpoint: str = ENDPOINT,
) -> Iterator[CoreWork]:
    """按 ``offset`` 分页遍历检索结果.

    ⚠️ 免费层是 **10 次 / 10 分钟**, 所以这里**不追求翻到底** —— 调用方应当把它
    当按需富化用 (对已知 DOI 查全文直链), 全量遍历需要向 CORE 申请更高额度。
    ``max_results`` 是给调用方的刹车。

    Args:
        http: 传输层客户端.
        query: 检索式.
        limit: 每页条数.
        max_results: 最多产出多少条; ``None`` 表示翻到源侧给空页为止.
        endpoint: 端点名.

    Yields:
        逐条 :class:`CoreWork`.

    Raises:
        ValueError: ``limit`` 越界, 或 ``max_results`` 非正.
        TransientError: 源侧后端过载.
    """
    if max_results is not None and max_results <= 0:
        return
    produced = 0
    offset = 0
    while True:
        page = search_works(http, query, limit=limit, offset=offset, endpoint=endpoint)
        if not page.results:
            return
        for item in page.results:
            yield item
            produced += 1
            if max_results is not None and produced >= max_results:
                return
        offset += len(page.results)
        if offset >= page.total_hits:
            return


def get_work(http: HttpTransport, core_id: int, *, endpoint: str = ENDPOINT) -> CoreWork | None:
    """按 CORE 整数 id 取单条.

    ⚠️ 只支持整数 id。``/v3/works/doi:<DOI>`` 实测 404 ``No route found`` ——
    按 DOI 查请用 :func:`search_works` 的 ``q=doi:"..."``, 但那可能命中多条
    (同一 DOI 被不同 provider 各收录一次)。

    Args:
        http: 传输层客户端.
        core_id: CORE 记录 id.
        endpoint: 端点名.

    Returns:
        :class:`CoreWork`, 或 ``None`` 表示没有这条 (源侧是空 body 的 404).

    Raises:
        FetchError: 响应形状不符预期.
    """
    path = f"{API_PATH}/works/{core_id}"
    try:
        payload = http.get_json(path, endpoint=endpoint)
    except FetchError as exc:
        if exc.status == _NOT_FOUND_STATUS:
            logger.debug("CORE record %s does not exist", core_id)
            return None
        raise
    if not isinstance(payload, dict):
        msg = "single-record response is not an object"
        raise _malformed(msg, payload, path)
    return _work(payload)


def _check_backend(payload: Mapping[str, Any], path: str) -> None:
    """识别「HTTP 200 但后端过载」的伪成功响应.

    实测响应体是 ``{"message": "Azure search failed with status code: 503. ...
    the request rate has caused your service to exceed the limits ..."}`` ——
    CORE 用它表达**配额用尽** (10 次 / 10 分钟), HTTP 状态仍是 200。

    ⚠️ **这个错误不会被传输层自动重试** —— ``net`` 的退避只覆盖它自己抛出的错误,
    而这里是在 service 里判出来的。用 ``TransientError`` 是给调用方一个「可重试」
    的信号, 但**重试的节奏必须自己按 600 秒的窗口来**, 端点默认那十几秒的退避
    对它是杯水车薪。
    """
    message = payload.get("message")
    if not isinstance(message, str) or not message:
        return
    if _LIMIT_MESSAGE in message and _RATE_MESSAGE in message:
        msg = "CORE quota exceeded (10 requests per 10 minutes)"
        raise TransientError(msg, url=path, body=message.encode())
    msg = "CORE returned an error message"
    raise FetchError(msg, url=path, body=message.encode())


def _work(raw: object) -> CoreWork | None:
    """把一条记录转成 :class:`CoreWork`.

    ⚠️ ``results`` 里可能混进非对象元素 (实测与 fixture 都保留了这种可能性),
    所以这一层必须自己判类型而不是靠调用方。
    """
    if not isinstance(raw, dict):
        logger.debug("skipping non-dict CORE record")
        return None
    core_id = raw.get("id")
    if not isinstance(core_id, int) or isinstance(core_id, bool):
        logger.debug("skipping CORE record without an integer id")
        return None
    language = raw.get("language")
    return CoreWork(
        id=core_id,
        doi=_optional(raw.get("doi")),
        title=_optional(raw.get("title")),
        abstract=_optional(raw.get("abstract")),
        year_published=_year(raw.get("yearPublished")),
        download_url=_optional(raw.get("downloadUrl")),
        full_text=_optional(raw.get("fullText")),
        publisher=_optional(raw.get("publisher")),
        language=_language(language),
        document_type=_optional(raw.get("documentType")),
        arxiv_id=_optional(raw.get("arxivId")),
        pubmed_id=_optional(raw.get("pubmedId")),
        mag_id=_optional(raw.get("magId")),
        source_fulltext_urls=_urls(raw.get("sourceFulltextUrls")),
        data_providers=_providers(raw.get("dataProviders")),
    )


def _language(raw: object) -> str | None:
    """``language`` 有时是对象 (``{"code":"en","name":"English"}``), 有时是字符串."""
    if isinstance(raw, dict):
        return _optional(raw.get("code")) or _optional(raw.get("name"))
    return _optional(raw)


def _providers(raw: object) -> tuple[str, ...]:
    """取 ``dataProviders[].name`` —— 判「这份记录来自 Crossref 还是机构库」用."""
    if not isinstance(raw, list):
        return ()
    return tuple(
        name for item in raw if isinstance(item, dict) and (name := _optional(item.get("name")))
    )


def _urls(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(value for item in raw if (value := _optional(item)))


def _json(http: HttpTransport, path: str, endpoint: str) -> dict[str, Any]:
    payload = http.get_json(path, endpoint=endpoint)
    if not isinstance(payload, dict):
        msg = "response is not an object"
        raise _malformed(msg, payload, path)
    return payload


def _optional(raw: object) -> str | None:
    return raw if isinstance(raw, str) and raw else None


def _year(raw: object) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _count(raw: object) -> int:
    if isinstance(raw, str) and raw.lstrip("-").isdigit():
        return int(raw)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _malformed(message: str, payload: object, path: str) -> FetchError:
    return FetchError(message, url=path, body=repr(payload)[:256].encode())
