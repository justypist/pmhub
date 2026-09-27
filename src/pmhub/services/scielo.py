"""SciELO ArticleMeta: 拉美/伊比利亚的区域覆盖.

**只做元数据 + 全文链接** —— ``scielo.br`` 有 bunny-shield / Cloudflare 防护,
实测带 ``?format=xml`` 与脚本抓取均 403。所以本模块的定位是「元数据源 + 链接提供
者」, 实际下载不在这里。

## 实测的几处与文档草案不符

1. **``fulltexts`` 的形态是 ``{format: {language: url}}``**, 且**老文章常常只有
   html 没有 pdf** (实测 1998 年的记录只有 html)。所以 :class:`ScieloArticle`
   里存的是一串 :class:`ScieloFulltext` 而不是两个固定字段 —— 「有没有 pdf」
   是数据问题, 不是结构问题。
2. **``/article/`` 未收录时返回字面量 ``null``** (HTTP 仍 200), 不是 404。传错的
   ``collection`` 也一样。这两者本模块都归一成 ``None``。
3. **集合列表不硬编码** —— 代码里那份 14 个集合的清单无法验证, 而
   ``/collection/identifiers/`` 实测给出真实列表 (含 ``is_active`` /
   ``journal_count``)。:func:`list_collections` 走这个接口。
4. **``limit`` 实测封顶 1000** (请求 10000 只回 1000), 静默钳制。
5. **两代记录的字段布局不同**: 老记录 (有 ``v977``) 与新记录 (有 ``doi`` 顶层字段)
   字段号不一致。实测可靠的是 ``v12`` (标题, 多语言) / ``v880`` (code) / ``v337``
   (DOI) 这几个, 顶层 ``doi`` / ``title`` / ``publication_date`` 只在较新的记录上
   有。本模块**两条路都走**, 顶层优先。
"""

from __future__ import annotations

import logging
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pmhub.services.net import FetchError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

API_BASE = "https://articlemeta.scielo.org"
API_PATH = "/api/v1"

ENDPOINT = "scielo-api"

MAX_LIMIT = 1000
# 列表接口的默认页大小 —— 与上限一致, 少翻几页
DEFAULT_LIMIT = 1000

__all__ = [
    "ScieloArticle",
    "ScieloCollection",
    "ScieloFulltext",
    "ScieloIdentifier",
    "get_article",
    "iter_identifiers",
    "iter_journals",
    "list_collections",
    "parse_article",
]


@dataclass(frozen=True, slots=True)
class ScieloIdentifier:
    """``/article/identifiers/`` 的一条.

    ``code`` 是 SciELO 自己的 ID (如 ``S0034-89102020000100100``)。
    ``doi`` 只在较新的记录上出现 —— 没有 DOI 的文章连不到现有 ID 图谱。
    """

    code: str
    collection: str
    processing_date: str | None
    doi: str | None


@dataclass(frozen=True, slots=True)
class ScieloCollection:
    """``/collection/identifiers/`` 的一条."""

    acron: str
    name: str | None
    domain: str | None
    is_active: bool
    journal_count: int | None


@dataclass(frozen=True, slots=True)
class ScieloFulltext:
    """``fulltexts`` 里的一条.

    源结构是 ``{format: {language: url}}``, 这里摊平成 (format, language, url)
    三元组 —— 嵌套 dict 无法放进 frozen dataclass, 摊平后也更好筛。
    """

    format: str
    language: str
    url: str


@dataclass(frozen=True, slots=True)
class ScieloArticle:
    """一篇 SciELO 文章.

    ``fulltexts`` 摊平成元组 (见 :class:`ScieloFulltext`)。``titles`` 与
    ``abstracts`` 都是**多语言**的 (源用 ``{"l": "en", "_": "..."}`` 表达),
    所以按 ``(language, text)`` 保留而不是只挑一个。

    **没有 PMID / PMCID** —— 源侧不提供。
    """

    code: str
    collection: str
    doi: str | None
    document_type: str | None
    publication_date: str | None
    publication_year: str | None
    journal_title: str | None
    journal_issns: tuple[str, ...]
    volume: str | None
    issue: str | None
    titles: tuple[tuple[str, str], ...]
    abstracts: tuple[tuple[str, str], ...]
    authors: tuple[str, ...]
    keywords: tuple[str, ...]
    fulltexts: tuple[ScieloFulltext, ...]

    def title(self, language: str = "en") -> str | None:
        """取某语言的标题, 没有该语言时退回第一条."""
        return _pick(self.titles, language)

    def abstract(self, language: str = "en") -> str | None:
        """取某语言的摘要, 没有该语言时退回第一条."""
        return _pick(self.abstracts, language)

    def urls(self, *, format: str | None = None) -> tuple[str, ...]:  # noqa: A002  (与源的字段同名)
        """全文链接 (可按 format 过滤). 链接本身可用, 但**程序抓不动** (403)."""
        return tuple(item.url for item in self.fulltexts if format is None or item.format == format)


def list_collections(
    http: HttpTransport, *, endpoint: str = ENDPOINT
) -> tuple[ScieloCollection, ...]:
    """列出真实存在的集合 (**不要硬编码**).

    实测返回 ``arg/mex/...`` 等, 每个带 ``is_active`` 与 ``journal_count`` ——
    任务文档里列的那些「其余集合」中确实有不存在的, 所以必须以这个接口为准。

    Args:
        http: 传输层客户端.
        endpoint: 端点名.

    Returns:
        :class:`ScieloCollection` 元组.

    Raises:
        FetchError: 响应不是数组.
    """
    payload = http.get_json(f"{API_PATH}/collection/identifiers/", endpoint=endpoint)
    if not isinstance(payload, list):
        msg = "collection listing is not an array"
        raise _malformed(msg, payload)
    return tuple(item for raw in payload if (item := _collection(raw)) is not None)


def iter_identifiers(
    http: HttpTransport,
    collection: str,
    *,
    limit: int | None = None,
    page_size: int = DEFAULT_LIMIT,
    endpoint: str = ENDPOINT,
) -> Iterator[ScieloIdentifier]:
    """按 ``limit``/``offset`` 遍历某集合的文章标识.

    ``total`` 来自 ``meta`` —— 实测 scl 为 564,934。翻页用 ``offset`` 前进
    ``len(objects)``, 不依赖 ``meta.total`` (它可能随入库变化)。

    Args:
        http: 传输层客户端.
        collection: 集合 acron (如 ``scl``).
        limit: 最多产出多少条; ``None`` 表示翻到底.
        page_size: 每页条数, 实测封顶 :data:`MAX_LIMIT`.
        endpoint: 端点名.

    Yields:
        逐条 :class:`ScieloIdentifier`.

    Raises:
        FetchError: 响应形状不符预期.

    ⚠️ 传错 ``collection`` 时源侧返回 ``total: 0`` 与空数组 (不是 404), 所以
    「集合名打错」与「集合为空」在本函数看来一样 —— 先用 :func:`list_collections`
    确认集合名。
    """
    if limit is not None and limit <= 0:
        return
    size = min(page_size, MAX_LIMIT)
    if size != page_size:
        logger.debug("page_size %d clamped to %d", page_size, MAX_LIMIT)
    produced = 0
    offset = 0
    while True:
        payload = _page(
            http,
            "/article/identifiers/",
            {"collection": collection, "limit": size, "offset": offset},
            endpoint=endpoint,
        )
        objects = _objects(payload)
        if not objects:
            return
        for raw in objects:
            item = _identifier(raw)
            if item is None:
                continue
            yield item
            produced += 1
            if limit is not None and produced >= limit:
                return
        offset += len(objects)


def iter_journals(
    http: HttpTransport,
    collection: str,
    *,
    limit: int | None = None,
    page_size: int = DEFAULT_LIMIT,
    endpoint: str = ENDPOINT,
) -> Iterator[str]:
    """遍历某集合的期刊 ISSN (源的 ``code`` 就是 ISSN).

    实测 scl 有 427 种。
    """
    if limit is not None and limit <= 0:
        return
    size = min(page_size, MAX_LIMIT)
    produced = 0
    offset = 0
    while True:
        payload = _page(
            http,
            "/journal/identifiers/",
            {"collection": collection, "limit": size, "offset": offset},
            endpoint=endpoint,
        )
        objects = _objects(payload)
        if not objects:
            return
        for raw in objects:
            code = raw.get("code") if isinstance(raw, dict) else None
            if not isinstance(code, str) or not code:
                continue
            yield code
            produced += 1
            if limit is not None and produced >= limit:
                return
        offset += len(objects)


def get_article(
    http: HttpTransport,
    code: str,
    collection: str,
    *,
    endpoint: str = ENDPOINT,
) -> ScieloArticle | None:
    """取单篇完整元数据.

    ⚠️ 源侧**未收录时返回 ``null``** (HTTP 200), ``collection`` 传错也返回
    ``null``。两者都归一成 ``None``。

    Args:
        http: 传输层客户端.
        code: SciELO code (如 ``S0100-879X1998000800002``).
        collection: 集合 acron.
        endpoint: 端点名.

    Returns:
        :class:`ScieloArticle`, 或 ``None`` 表示未收录.

    Raises:
        FetchError: 响应形状不符预期.
    """
    path = f"{API_PATH}/article/?"
    url = path + urllib.parse.urlencode({"code": code, "collection": collection})
    payload = http.get_json(url, endpoint=endpoint)
    if payload is None:
        logger.debug("%s (%s) is not in SciELO", code, collection)
        return None
    return parse_article(payload)


def parse_article(payload: object) -> ScieloArticle:
    """把 ``/article/`` 的响应转成 :class:`ScieloArticle`.

    公开出来是为了让 ``ingest/`` 能复用同一套字段映射。``payload`` 为 ``None``
    时抛 ``FetchError`` —— 「未收录」的判定在 :func:`get_article` 里做。
    """
    if not isinstance(payload, dict):
        msg = "article payload is not an object"
        raise _malformed(msg, payload)
    fields = payload.get("article")
    article: Mapping[str, Any] = fields if isinstance(fields, dict) else {}
    journal = payload.get("title")
    journal_meta: Mapping[str, Any] = journal if isinstance(journal, dict) else {}
    return ScieloArticle(
        code=_text(payload.get("code")) or _entry_text(article, "v880"),
        collection=_text(payload.get("collection")),
        doi=_optional(payload.get("doi")) or _doi_from_fields(article),
        document_type=_optional(payload.get("document_type")),
        publication_date=_optional(payload.get("publication_date")),
        publication_year=_optional(payload.get("publication_year")),
        journal_title=_entry_text(journal_meta, "v100") or _entry_text(article, "v30") or None,
        journal_issns=_issns(journal_meta, article),
        volume=_entry_text(article, "v31") or None,
        issue=_entry_text(article, "v32") or None,
        titles=tuple(_lang_entries(article.get("v12")) + _lang_entries(article.get("v977"))),
        abstracts=tuple(_lang_entries(article.get("v83")) + _lang_entries(article.get("v978"))),
        authors=tuple(_author_names(article.get("v10"))),
        keywords=tuple(_keywords(article.get("v85")) + _keywords(article.get("v978"))),
        fulltexts=_fulltexts(payload.get("fulltexts")),
    )


def _page(
    http: HttpTransport,
    path: str,
    params: Mapping[str, str | int],
    *,
    endpoint: str,
) -> Mapping[str, Any]:
    url = f"{API_PATH}{path}?{urllib.parse.urlencode(params)}"
    payload = http.get_json(url, endpoint=endpoint)
    if not isinstance(payload, dict):
        msg = "listing payload is not an object"
        raise _malformed(msg, payload)
    return payload


def _objects(payload: Mapping[str, Any]) -> list[Any]:
    objects = payload.get("objects")
    if not isinstance(objects, list):
        msg = "listing payload has no objects array"
        raise _malformed(msg, payload)
    return objects


def _identifier(raw: object) -> ScieloIdentifier | None:
    if not isinstance(raw, dict):
        logger.debug("skipping non-dict SciELO identifier")
        return None
    code = _text(raw.get("code"))
    if not code:
        logger.debug("skipping SciELO identifier without code")
        return None
    return ScieloIdentifier(
        code=code,
        collection=_text(raw.get("collection")),
        processing_date=_optional(raw.get("processing_date")),
        doi=_optional(raw.get("doi")),
    )


def _collection(raw: object) -> ScieloCollection | None:
    if not isinstance(raw, dict):
        return None
    acron = _text(raw.get("acron"))
    if not acron:
        return None
    counts = raw.get("journal_count")
    current = counts.get("current") if isinstance(counts, dict) else None
    return ScieloCollection(
        acron=acron,
        name=_name(raw.get("name")),
        domain=_optional(raw.get("domain")),
        is_active=raw.get("is_active") is True,
        journal_count=current
        if isinstance(current, int) and not isinstance(current, bool)
        else None,
    )


def _name(raw: object) -> str | None:
    """``name`` 是 ``{"en": ..., "pt": ...}`` 形式的多语言对象."""
    if isinstance(raw, dict):
        return (
            _optional(raw.get("en"))
            or _optional(raw.get("pt"))
            or next((value for value in raw.values() if isinstance(value, str) and value), None)
        )
    return _optional(raw)


def _fulltexts(raw: object) -> tuple[ScieloFulltext, ...]:
    """``{format: {language: url}}`` 摊平成元组, **不假设 pdf 一定存在**."""
    if not isinstance(raw, dict):
        return ()
    found: list[ScieloFulltext] = []
    for fmt, by_language in raw.items():
        if not isinstance(by_language, dict):
            continue
        for language, url in by_language.items():
            if isinstance(url, str) and url:
                found.append(ScieloFulltext(format=str(fmt), language=str(language), url=url))
    return tuple(found)


def _entry_text(fields: Mapping[str, Any], key: str) -> str:
    """取 ``vNNN`` 字段里第一条的 ``_`` (源的字段是内容与语言的混合体)."""
    for entry in _as_list(fields.get(key)):
        if isinstance(entry, dict):
            value = entry.get("_")
            if isinstance(value, str) and value:
                return value
    return ""


def _lang_entries(raw: object) -> list[tuple[str, str]]:
    """``[{"l": "en", "_": "..."}]`` -> ``[("en", "...")]``.

    ``l`` 缺失时语言记 ``""`` —— 源里确有这种条目。
    """
    found: list[tuple[str, str]] = []
    for entry in _as_list(raw):
        if not isinstance(entry, dict):
            continue
        text = entry.get("_")
        if isinstance(text, str) and text:
            found.append((_text(entry.get("l")), text))
    return found


def _author_names(raw: object) -> list[str]:
    """作者是 ``{"n": 名, "s": 姓, ...}``; 拼成 ``名 姓``, 缺姓时只给名."""
    found: list[str] = []
    for entry in _as_list(raw):
        if not isinstance(entry, dict):
            continue
        given = _text(entry.get("n")).strip()
        surname = _text(entry.get("s")).strip()
        name = " ".join(part for part in (given, surname) if part)
        if name:
            found.append(name)
    return found


def _keywords(raw: object) -> list[str]:
    """``v85`` / ``v978`` 是 ``[{"k": ..., "l": ...}]`` (源里确有 ``{"d":"nd"}`` 这种占位)."""
    found: list[str] = []
    for entry in _as_list(raw):
        if not isinstance(entry, dict):
            continue
        value = entry.get("k")
        if isinstance(value, str) and value:
            found.append(value)
    return found


def _issns(journal: Mapping[str, Any], article: Mapping[str, Any]) -> tuple[str, ...]:
    """``title.issns`` 是数组; 老记录只在 ``v35`` 里有一个 ISSN."""
    listed = [item for item in _as_list(journal.get("issns")) if isinstance(item, str) and item]
    single = _entry_text(article, "v35")
    if single:
        listed.append(single)
    return tuple(dict.fromkeys(listed))


def _doi_from_fields(article: Mapping[str, Any]) -> str | None:
    """``v337`` 是 ``[{"d": "10.14210/tva.v28.20950", "l": "pt"}]`` 形式."""
    for entry in _as_list(article.get("v337")):
        if isinstance(entry, dict):
            value = entry.get("d")
            if isinstance(value, str) and value:
                return value
    return None


def _as_list(raw: object) -> list[Any]:
    return raw if isinstance(raw, list) else []


def _text(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _optional(raw: object) -> str | None:
    value = _text(raw).strip()
    return value or None


def _pick(entries: Sequence[tuple[str, str]], language: str) -> str | None:
    for code, text in entries:
        if code == language:
            return text
    return entries[0][1] if entries else None


def _malformed(message: str, payload: object) -> FetchError:
    return FetchError(message, url=API_BASE, body=repr(payload)[:256].encode())
