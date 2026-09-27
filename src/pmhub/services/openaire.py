"""OpenAIRE Graph: CC BY 4.0 全量 dump 与 Graph API.

**许可最干净的来源** —— 全量 dump 挂在 Zenodo 上, 许可是 CC BY 4.0, 只需署名。
dump 的 JSON 结构与 Graph API 的响应**实测一致** (同一批 key), 所以两边共用
:func:`parse_research_product`。

## 实测的几处与文档草案不符

1. **Graph API 的参数是 ``pid`` 不是 ``doi``, 分页是 ``page`` 或 ``cursor`` 而不是
   ``size``** —— 传错参数源侧回 HTTP 400 + ``{"message":"Unknown parameter: ..."}``。
   实测 ``?pid=10.1038/nature12373`` 精确命中 1 条, 没命中时是
   ``numFound: 0`` + 空数组 (HTTP 仍 200)。
2. **老 REST 接口 (``/search/publications``) 在本环境超时** (>30 s 无响应), 所以
   **不实现** —— 保留在任务文档里作为「已评估且不可用」的记录。
3. **dump 的每个文件是 ``≤10 GB`` 的 tar, 内含 ``publication/part-*.json.gz``** ——
   tar 本身**没有**压缩 (实测 ``application/x-tar``), 内部的 gz 才压缩。所以读法
   是 ``tarfile.open(mode="r|")`` 流式遍历, 不能 ``r:gz``。
4. **dump 的总容量实测约 1.1 TB / 67 个文件** (``publication_*.tar`` 9 个各约
   10.7 GB), 文档只给了「分文件 ≤10 GB」。**这一点决定了不能全量拉** ——
   ``publication_*`` 只覆盖论文, 且每次发布是完整快照, 没有增量分区。

**增量机制**: 实测 dump 是**版本化快照** (当前 11.1.1), 没有 OpenAlex 那样的
``updated_date`` 分区。记录里有 ``lastUpdateTimeStamp`` 与 ``dateOfCollection``,
可用于本地比水位线, 但每次仍要重下全量 —— 所以全量 dump 只适合一次性建库。
"""

from __future__ import annotations

import gzip
import io
import json
import logging
import tarfile
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pmhub.services.net import FetchError, TransientError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from typing import IO

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://api.openaire.eu"
ZENODO_BASE = "https://zenodo.org"

GRAPH_PATH = "/graph/v1/researchProducts"
DUMP_RECORD_ID = "20428976"
DUMP_DOI = "10.5281/zenodo.3516917"

GRAPH_ENDPOINT = "openaire-api"
ZENODO_ENDPOINT = "zenodo"

MAX_PAGE_SIZE = 100
JSON_SUFFIX = ".json.gz"
_MEMBER_LIMIT = 1 << 20

__all__ = [
    "AccessRight",
    "DumpFile",
    "ResearchProduct",
    "count",
    "fetch_dump_files",
    "get_by_pid",
    "iter_dump",
    "iter_search",
    "parse_research_product",
    "search",
]


@dataclass(frozen=True, slots=True)
class AccessRight:
    """``bestAccessRight`` —— 一个 COAR 词表里的取值."""

    code: str
    label: str
    scheme: str


@dataclass(frozen=True, slots=True)
class ResearchProduct:
    """一条研究产出.

    字段名与源一致。**``pids`` 里可能有 PMID 与 PMCID** —— 实测
    ``10.1038/nature12373`` 的 ``pids`` 同时给出 ``doi`` / ``pmid`` / ``pmc``,
    ``instances[].pids`` 里也有。这是本模块对 ID 图谱的主要贡献。

    ``fulltext_urls`` 汇总自 ``instances[].urls`` (去重, 保持源顺序) ——
    **OpenAIRE 自己不托管全文**, 这些 URL 指向各机构库或出版商。
    """

    id: str
    main_title: str | None
    publication_date: str | None
    publisher: str | None
    type: str | None
    language: str | None
    open_access_color: str | None
    best_access_right: AccessRight | None
    is_green: bool
    is_in_diamond_journal: bool
    publicly_funded: bool
    pids: tuple[tuple[str, str], ...]
    original_ids: tuple[str, ...]
    fulltext_urls: tuple[str, ...]
    last_update_timestamp: str | None

    def pid(self, scheme: str) -> tuple[str, ...]:
        """取某一 scheme 的全部取值 (源侧可能给多条, 不假设唯一)."""
        return tuple(value for name, value in self.pids if name == scheme)


@dataclass(frozen=True, slots=True)
class DumpFile:
    """Zenodo 上的一个 dump 分片."""

    key: str
    size: int
    url: str
    checksum: str
    modified: str


def fetch_dump_files(
    http: HttpTransport,
    *,
    record_id: str = DUMP_RECORD_ID,
    endpoint: str = ZENODO_ENDPOINT,
) -> tuple[DumpFile, ...]:
    """列出 dump 的全部分片 (实测 67 个, 合计约 1.1 TB).

    走 Zenodo 的 files API 而不是 ``records/{id}`` —— 前者有分页与
    ``checksum`` 字段, 后者把全部文件塞在一个响应里。

    Args:
        http: 传输层客户端.
        record_id: Zenodo 记录 id.
        endpoint: 端点名.

    Returns:
        :class:`DumpFile` 元组。

    Raises:
        FetchError: 响应形状不符预期.
    """
    path = f"/api/records/{record_id}/files"
    payload = http.get_json(path, endpoint=endpoint)
    entries = _entries(payload, path)
    return tuple(item for raw in entries if (item := _dump_file(raw)) is not None)


def iter_dump(
    http: HttpTransport,
    url: str,
    *,
    limit: int | None = None,
    endpoint: str = ZENODO_ENDPOINT,
) -> Iterator[ResearchProduct]:
    """流式遍历一个 dump 分片.

    实测分片是未压缩的 tar, 内含 ``publication/part-*.json.gz``。本函数**不落盘**
    —— ``http.open_stream`` + ``tarfile`` 的流式模式直接过一遍, 内存不随分片增长
    (单个分片约 10.7 GB)。

    Args:
        http: 传输层客户端.
        url: 分片的下载 URL (取自 :func:`fetch_dump_files` 的 ``url``).
        limit: 最多产出多少条; ``None`` 表示整个分片.
        endpoint: 端点名.

    Yields:
        逐条 :class:`ResearchProduct`.

    Raises:
        FetchError: tar 流损坏, 或成员不是预期的 gz JSONL.
    """
    if limit is not None and limit <= 0:
        return
    produced = 0
    with (
        http.open_stream(url, endpoint=endpoint) as raw,
        tarfile.open(fileobj=raw, mode="r|") as archive,
    ):
        for member in archive:
            if not member.isfile() or not member.name.endswith(JSON_SUFFIX):
                continue
            extracted = archive.extractfile(member)
            if extracted is None:  # pragma: no cover
                # 前面已经用 isfile() 过滤过, 走到这里只可能是 tarfile 的行为变了
                logger.warning("tarfile returned no stream for %s", member.name)
                continue
            for record in _iter_jsonl(extracted, member.name):
                yield record
                produced += 1
                if limit is not None and produced >= limit:
                    return


def search(
    http: HttpTransport,
    query: str,
    *,
    page: int = 1,
    page_size: int = 10,
    endpoint: str = GRAPH_ENDPOINT,
) -> tuple[ResearchProduct, ...]:
    """Graph API 全文检索 (``search=``).

    Args:
        http: 传输层客户端.
        query: 检索词.
        page: 页码 (从 1 起).
        page_size: 每页条数, 上限实测 100.
        endpoint: 端点名.

    Returns:
        :class:`ResearchProduct` 元组.

    Raises:
        ValueError: ``page`` / ``page_size`` 越界.
        FetchError: 源侧拒绝参数或响应形状不符预期.
    """
    return _query(http, {"search": query}, page=page, page_size=page_size, endpoint=endpoint)


def get_by_pid(
    http: HttpTransport,
    value: str,
    *,
    scheme: str = "doi",
    endpoint: str = GRAPH_ENDPOINT,
) -> ResearchProduct | None:
    """按持久标识符查单条.

    ⚠️ 参数名是 ``pid`` (不是 ``doi``); 传 ``doi=`` 会被源侧以 400 拒绝。
    没命中时源侧返回 ``numFound: 0`` 与空数组 (HTTP 200), 这里归一成 ``None``。

    Args:
        http: 传输层客户端.
        value: 标识符取值 (如 ``10.1038/nature12373``).
        scheme: 标识符体系 (``doi`` / ``pmid`` / ...), 进 ``pid=<scheme>:<value>``.
        endpoint: 端点名.

    Returns:
        :class:`ResearchProduct`, 或 ``None`` 表示没有.
    """
    found = _query(http, {"pid": f"{scheme}:{value}"}, page=1, page_size=1, endpoint=endpoint)
    if not found:
        logger.debug("%s:%s has no OpenAIRE record", scheme, value)
        return None
    return found[0]


def count(http: HttpTransport, query: str, *, endpoint: str = GRAPH_ENDPOINT) -> int:
    """只要命中数 (``numFound``)."""
    path = _graph_path({"search": query, "pageSize": "1"})
    header = _header(_json(http, path, endpoint), path)
    return _int(header.get("numFound"))


def iter_search(
    http: HttpTransport,
    query: str,
    *,
    page_size: int = 100,
    pages: int | None = None,
    endpoint: str = GRAPH_ENDPOINT,
) -> Iterator[ResearchProduct]:
    """按 ``page`` 分页遍历检索结果.

    ⚠️ 实测 ``numFound`` 在两次请求间会**轻微漂移** (7673935 -> 7673938), 是索引
    持续更新所致。所以终止判据是「本页为空」而不是「到达 numFound」。``pages``
    只用于给调用方封顶, 不参与正确性。

    Args:
        http: 传输层客户端.
        query: 检索词.
        page_size: 每页条数, 上限 100.
        pages: 最多翻多少页; ``None`` 表示翻到空页为止.
        endpoint: 端点名.

    Yields:
        逐条 :class:`ResearchProduct`.
    """
    page = 1
    while pages is None or page <= pages:
        found = _query(http, {"search": query}, page=page, page_size=page_size, endpoint=endpoint)
        if not found:
            return
        yield from found
        page += 1


def parse_research_product(record: object) -> ResearchProduct:
    """把 dump 或 API 的一条记录转成 :class:`ResearchProduct`.

    两边结构实测一致, 所以共用一个解析器 —— ``instances`` / ``pids`` 这些嵌套字段
    在 dump 里同样是数组。
    """
    if not isinstance(record, dict):
        msg = "research product is not an object"
        raise FetchError(msg, url=GRAPH_BASE, body=repr(record)[:256].encode())
    return ResearchProduct(
        id=_text(record.get("id")),
        main_title=_optional(record.get("mainTitle")),
        publication_date=_optional(record.get("publicationDate")),
        publisher=_optional(record.get("publisher")),
        type=_optional(record.get("type")),
        language=_language(record.get("language")),
        open_access_color=_optional(record.get("openAccessColor")),
        best_access_right=_access(record.get("bestAccessRight")),
        is_green=record.get("isGreen") is True,
        is_in_diamond_journal=record.get("isInDiamondJournal") is True,
        publicly_funded=record.get("publiclyFunded") is True,
        pids=tuple(
            dict.fromkeys(_pids(record.get("pids")) + _instance_pids(record.get("instances")))
        ),
        original_ids=tuple(
            value for item in _as_list(record.get("originalIds")) if (value := _str(item))
        ),
        fulltext_urls=_urls(record.get("instances")),
        last_update_timestamp=_optional(record.get("lastUpdateTimeStamp")),
    )


def _query(
    http: HttpTransport,
    params: Mapping[str, str],
    *,
    page: int,
    page_size: int,
    endpoint: str,
) -> tuple[ResearchProduct, ...]:
    if page < 1:
        msg = f"page must be >= 1, got {page}"
        raise ValueError(msg)
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        msg = f"page_size must be within 1..{MAX_PAGE_SIZE}, got {page_size}"
        raise ValueError(msg)
    merged = dict(params)
    merged["page"] = str(page)
    merged["pageSize"] = str(page_size)
    path = _graph_path(merged)
    payload = _json(http, path, endpoint)
    header = _header(payload, path)
    _check_header(header, path)
    results = payload.get("results")
    if not isinstance(results, list):
        msg = "graph response has no results array"
        raise _malformed(msg, payload, path)
    return tuple(parse_research_product(item) for item in results)


def _graph_path(params: Mapping[str, str]) -> str:
    return f"{GRAPH_PATH}?{urllib.parse.urlencode(params)}"


def _json(http: HttpTransport, path: str, endpoint: str) -> dict[str, Any]:
    payload = http.get_json(path, endpoint=endpoint)
    if not isinstance(payload, dict):
        msg = "response is not an object"
        raise _malformed(msg, payload, path)
    return payload


def _header(payload: dict[str, Any], path: str) -> dict[str, Any]:
    header = payload.get("header")
    if not isinstance(header, dict):
        msg = "graph response has no header"
        raise _malformed(msg, payload, path)
    return header


def _check_header(header: Mapping[str, Any], path: str) -> None:
    """400 形态的响应里 header 缺失, 所以这里只兜 ``numFound`` 缺失."""
    if "numFound" not in header:
        msg = "graph header has no numFound"
        raise _malformed(msg, header, path)


def _entries(payload: object, path: str) -> list[object]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("entries"), list):
        return payload["entries"]
    msg = "zenodo files response has no entries"
    raise _malformed(msg, payload, path)


def _dump_file(raw: object) -> DumpFile | None:
    if not isinstance(raw, dict):
        logger.debug("skipping non-dict dump file entry")
        return None
    key = _str(raw.get("key"))
    if not key:
        logger.debug("skipping dump file entry without key")
        return None
    links = raw.get("links")
    url = _str(links.get("content")) if isinstance(links, dict) else ""
    size = raw.get("size")
    return DumpFile(
        key=key,
        size=size if isinstance(size, int) and not isinstance(size, bool) else 0,
        url=url,
        checksum=_str(raw.get("checksum")),
        modified=_str(raw.get("updated")),
    )


def _iter_jsonl(raw: IO[bytes], name: str) -> Iterator[ResearchProduct]:
    """流式读一个成员的 gz JSONL, 逐行产出."""
    with gzip.GzipFile(fileobj=raw) as gz:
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
                logger.warning("skipping malformed jsonl line in %s", name)
                continue
            yield parse_research_product(record)
        if not seen:
            msg = f"dump member {name} produced no lines"
            raise TransientError(msg, url=name)


def _access(raw: object) -> AccessRight | None:
    if not isinstance(raw, dict):
        return None
    return AccessRight(
        code=_str(raw.get("code")),
        label=_str(raw.get("label")),
        scheme=_str(raw.get("scheme")),
    )


def _language(raw: object) -> str | None:
    """``language`` 是对象 (``{"code":"eng","label":"English"}``), 取 code."""
    if isinstance(raw, dict):
        return _optional(raw.get("code"))
    return _optional(raw)


def _pids(raw: object) -> tuple[tuple[str, str], ...]:
    """``pids`` 是 ``[{scheme, value}]`` 数组, 保留全部 (同一 scheme 可能多条)."""
    found: list[tuple[str, str]] = []
    for item in _as_list(raw):
        if not isinstance(item, dict):
            continue
        scheme = _str(item.get("scheme"))
        value = _str(item.get("value"))
        if scheme and value:
            found.append((scheme, value))
    return tuple(found)


def _instance_pids(raw: object) -> tuple[tuple[str, str], ...]:
    """``instances[].pids`` 是另一处 PID 来源, 实测比 ``pids`` 更全.

    实例上的 ``alternateIdentifiers`` 也一并收 —— 实测 PMID/PMCID 有时只出现在
    某一条 instance 的 ``pids`` 里, 另一条只有 ``alternateIdentifiers``。
    """
    found: list[tuple[str, str]] = []
    for instance in _as_list(raw):
        if not isinstance(instance, dict):
            continue
        found.extend(_pids(instance.get("pids")))
        found.extend(_pids(instance.get("alternateIdentifiers")))
    return tuple(dict.fromkeys(found))


def _urls(raw: object) -> tuple[str, ...]:
    """汇总 ``instances[].urls``, 去重且保持源顺序."""
    found: list[str] = []
    for instance in _as_list(raw):
        if not isinstance(instance, dict):
            continue
        found.extend(value for item in _as_list(instance.get("urls")) if (value := _str(item)))
    return tuple(dict.fromkeys(found))


def _as_list(raw: object) -> list[Any]:
    return raw if isinstance(raw, list) else []


def _str(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _text(raw: object) -> str:
    return _str(raw)


def _optional(raw: object) -> str | None:
    value = _str(raw)
    return value or None


def _int(raw: object) -> int:
    if isinstance(raw, str) and raw.lstrip("-").isdigit():
        return int(raw)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _malformed(message: str, payload: object, path: str) -> FetchError:
    return FetchError(message, url=path, body=repr(payload)[:256].encode())
