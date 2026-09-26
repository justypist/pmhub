"""Semantic Scholar (S2AG): **唯一能一次给全五种外部 ID 的来源**.

两条支线:

- **免费样本** (``ai2-s2ag/samples``) —— 无需 API key, 用来验证解析逻辑。
- **papers 数据集** (30 x 1.5 GB, 约 45 GB) —— **下载链接需 API key** (免费申请),
  无 key 时源回 ``{"error":"A valid API key is required"}``。

⚠️ **键名大小写不统一**: jsonl 里是**小写** ``externalids``, Graph API 返回**驼峰**
``externalIds``。解析要同时容忍两种写法。

⚠️ ``pubmed_central`` 是**裸数字** (``4221854``), 不是 ``PMC4221854`` ——
补 ``PMC`` 前缀交给 ``ingest/``。

⚠️ Graph API 的 **``PMC:`` 前缀查不到** (实测 ``Paper with id PMC:4221854 not found``),
要用 ``DOI:`` / ``PMID:`` / ``arXiv:``。

⚠️ 匿名 API 是**全局共享 1000 req/s**, 实测极拥堵、多次 429; 免费 key 是 1 RPS。
但**下载走 S3 直链而非 API**, 所以 1 RPS 只限制「列链接」的次数。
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

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

API_BASE = "https://api.semanticscholar.org"
DATASETS_BASE = f"{API_BASE}/datasets/v1/release"
SAMPLE_ENDPOINT_BASE = "https://s3-us-west-2.amazonaws.com"
SAMPLE_PREFIX = "/ai2-s2ag/samples"
# 免费样本的文件清单 (无需 key); 列样本文件用
SAMPLE_MANIFEST = f"{SAMPLE_PREFIX}/MANIFEST.txt"

API_ENDPOINT = "s2-api"
SAMPLE_ENDPOINT = "s2-bulk"

# 实测可用 (PMC: 前缀查不到, 不要用)
ID_PREFIXES = frozenset({"DOI", "PMID", "ARXIV", "CORPUSID", "MAG", "ACL", "DBLP"})
# jsonl 与 API 的键名差异
_EXTERNAL_IDS_KEYS = ("externalids", "externalIds")

__all__ = [
    "ExternalIds",
    "InvalidApiKey",
    "Paper",
    "fetch_release_readme",
    "get_paper",
    "iter_papers",
    "iter_sample_papers",
    "list_dataset_files",
    "list_releases",
    "list_sample_files",
]


class InvalidApiKey(FetchError):  # noqa: N818  (名字表达语义而不是异常惯例)
    """源侧拒绝 API key (401). 这是配置错误, 不是「没找到」."""


@dataclass(frozen=True, slots=True)
class ExternalIds:
    """``papers`` 数据集的 ``externalIds`` 字段.

    ⚠️ ``pubmed_central`` 是**裸数字** (``4221854``), 不是 ``PMC4221854`` ——
    补前缀是 ``ingest/`` 的事, service 保持源的形态 (契约 §3.2)。
    """

    corpus_id: int | None
    doi: str | None
    pubmed: str | None
    pubmed_central: str | None
    arxiv: str | None
    mag: str | None
    acl: str | None
    dblp: str | None

    @property
    def has_any_external(self) -> bool:
        """除 corpusId 外还有没有任何外部 ID."""
        return any(
            value is not None
            for value in (
                self.doi,
                self.pubmed,
                self.pubmed_central,
                self.arxiv,
                self.mag,
                self.acl,
                self.dblp,
            )
        )


@dataclass(frozen=True, slots=True)
class Paper:
    """``papers`` 记录里与 ID 图谱相关的部分."""

    corpus_id: int
    external_ids: ExternalIds | None
    title: str | None
    year: int | None
    venue: str | None


def list_releases(http: HttpTransport, *, endpoint: str = API_ENDPOINT) -> tuple[str, ...]:
    """列出版本 (历史 198 个, 现每周一次).

    Returns:
        版本号 (如 ``2026-09-22``), 源顺序.

    Raises:
        FetchError: 响应体不是字符串数组.
    """
    payload = http.get_json("/datasets/v1/release/", endpoint=endpoint)
    if not isinstance(payload, list) or not all(isinstance(item, str) for item in payload):
        msg = "release list is not an array of strings"
        raise FetchError(msg, url=DATASETS_BASE, body=repr(payload)[:256].encode())
    return tuple(payload)


def fetch_release_readme(
    http: HttpTransport,
    release: str = "latest",
    *,
    endpoint: str = API_ENDPOINT,
) -> str:
    """取版本元数据里的 README (含各数据集的规模描述)."""
    payload = http.get_json(f"/datasets/v1/release/{release}", endpoint=endpoint)
    if not isinstance(payload, dict):
        msg = "release metadata is not an object"
        raise FetchError(msg, url=DATASETS_BASE, body=repr(payload)[:256].encode())
    readme = payload.get("README")
    if not isinstance(readme, str):
        msg = "release metadata has no README"
        raise FetchError(msg, url=DATASETS_BASE, body=repr(payload)[:256].encode())
    return readme


def list_dataset_files(
    http: HttpTransport,
    name: str,
    *,
    api_key: str,
    release: str = "latest",
    endpoint: str = API_ENDPOINT,
) -> tuple[str, ...]:
    """列出某数据集的下载链接.

    **需要 API key** —— 无 key 时源回 401 ``{"error":"A valid API key is required"}``。

    Args:
        http: 传输层客户端.
        name: 数据集名 (``papers`` / ``paper-ids`` …).
        api_key: 免费的 partner key.
        release: 版本号或 ``latest``.
        endpoint: 端点名.

    Returns:
        下载链接 (S3 直链), 源顺序.

    Raises:
        ValueError: ``api_key`` 为空.
        InvalidApiKey: 源侧拒绝该 key (401).
        FetchError: 响应形状不对.
    """
    if not api_key:
        msg = "a Semantic Scholar API key is required to list dataset files"
        raise ValueError(msg)
    url = f"/datasets/v1/release/{release}/dataset/{name}?api_key={api_key}"
    try:
        payload = http.get_json(url, endpoint=endpoint)
    except FetchError as exc:
        if exc.status == _UNAUTHORIZED_STATUS and _is_missing_key(exc.body):
            msg = "Semantic Scholar rejected the API key"
            raise InvalidApiKey(msg, url=url, status=exc.status, body=exc.body) from exc
        raise
    if not isinstance(payload, dict):
        msg = "dataset metadata is not an object"
        raise FetchError(msg, url=url, body=repr(payload)[:256].encode())
    files = payload.get("files")
    if not isinstance(files, list):
        msg = "dataset metadata has no files array"
        raise FetchError(msg, url=url, body=repr(payload)[:256].encode())
    return tuple(item for item in files if isinstance(item, str))


def list_sample_files(
    http: HttpTransport,
    *,
    endpoint: str = SAMPLE_ENDPOINT,
) -> tuple[str, ...]:
    """列出免费样本目录下的文件 (无需 key).

    源是一份纯文本清单 (`MANIFEST.txt`), 一行一个相对路径。

    Returns:
        相对路径 (如 ``samples/papers/papers-sample.jsonl.gz``), 源顺序.

    Raises:
        FetchError: 清单为空 (多半是网关错误页).
    """
    raw = http.get_bytes(SAMPLE_MANIFEST, endpoint=endpoint)
    lines = tuple(line.strip() for line in raw.decode("utf-8", errors="replace").splitlines())
    found = tuple(line for line in lines if line)
    if not found:
        msg = "sample manifest is empty"
        raise FetchError(msg, url=SAMPLE_MANIFEST, body=raw[:128])
    return found


def iter_sample_papers(
    http: HttpTransport,
    *,
    name: str = "papers",
    limit: int | None = None,
    endpoint: str = SAMPLE_ENDPOINT,
) -> Iterator[Paper]:
    """遍历免费样本 (无需 key).

    样本里**很多记录 ``externalids`` 为 ``null``** —— 那要产出
    ``external_ids=None`` 而不是报错。

    Args:
        http: 传输层客户端.
        name: 数据集名.
        limit: 最多产出多少条.
        endpoint: 端点名.

    Yields:
        逐条 :class:`Paper`.
    """
    if limit is not None and limit <= 0:
        return
    path = f"{SAMPLE_PREFIX}/{name}/{name}-sample.jsonl.gz"
    for count, paper in enumerate(_iter_jsonl(http, path, endpoint=endpoint), start=1):
        yield paper
        if limit is not None and count >= limit:
            return


def iter_papers(
    http: HttpTransport,
    urls: Sequence[str],
    *,
    limit: int | None = None,
    endpoint: str = SAMPLE_ENDPOINT,
) -> Iterator[Paper]:
    """遍历 papers 数据集的分片.

    下载走 S3 直链 (而非 API), 所以 1 RPS 的 API 限额不限制吞吐。

    Args:
        http: 传输层客户端.
        urls: :func:`list_dataset_files` 给出的分片链接.
        limit: 最多产出多少条.
        endpoint: 端点名.

    Yields:
        逐条 :class:`Paper`.
    """
    if limit is not None and limit <= 0:
        return
    produced = 0
    for url in urls:
        for paper in _iter_jsonl(http, _relative(url), endpoint=endpoint):
            yield paper
            produced += 1
            if limit is not None and produced >= limit:
                return


def get_paper(
    http: HttpTransport,
    id_prefix: str,
    value: str,
    *,
    fields: Sequence[str] = ("externalIds",),
    endpoint: str = API_ENDPOINT,
) -> Paper | None:
    """按前缀查单条. 不存在返回 ``None``.

    ⚠️ **不要用 ``PMC:`` 前缀** (实测查不到), 用 ``DOI:`` / ``PMID:`` / ``arXiv:``。

    Args:
        http: 传输层客户端.
        id_prefix: ``DOI`` / ``PMID`` / ``arXiv`` / ``CorpusId`` 等.
        value: ID 值.
        fields: 要返回的字段.
        endpoint: 端点名.

    Returns:
        :class:`Paper`, 或 ``None`` 表示该 ID 不存在.

    Raises:
        ValueError: 用了 ``PMC:`` 前缀或别的不支持的前缀.
        FetchError: 其余错误.
    """
    normalized = id_prefix.upper()
    if normalized not in ID_PREFIXES:
        msg = f"{id_prefix!r} is not a supported id prefix; use one of {sorted(ID_PREFIXES)}"
        raise ValueError(msg)
    url = f"/graph/v1/paper/{normalized}:{value}?fields={','.join(fields)}"
    try:
        payload = http.get_json(url, endpoint=endpoint)
    except FetchError as exc:
        if exc.status == _NOT_FOUND_STATUS:
            logger.debug("%s:%s not found", id_prefix, value)
            return None
        raise
    return _paper(payload)


def _iter_jsonl(http: HttpTransport, path: str, *, endpoint: str) -> Iterator[Paper]:
    """流式读 gzip JSONL (样本与分片都是这个格式)."""
    with (
        http.open_stream(path, endpoint=endpoint) as raw,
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
            yield _paper(record)
        if not seen:
            msg = "empty jsonl stream (gzip produced no lines)"
            raise TransientError(msg, url=path)


def _paper(record: object) -> Paper:
    if not isinstance(record, dict):
        msg = "paper record is not an object"
        raise FetchError(msg, url=SAMPLE_MANIFEST, body=repr(record)[:128].encode())
    year = record.get("year")
    corpus = record.get("corpusid")
    return Paper(
        corpus_id=corpus if isinstance(corpus, int) and not isinstance(corpus, bool) else 0,
        external_ids=_external_ids(record),
        title=_text(record.get("title")) or None,
        year=year if isinstance(year, int) and not isinstance(year, bool) else None,
        venue=_text(record.get("venue")) or None,
    )


def _external_ids(record: dict[str, Any]) -> ExternalIds | None:
    """取 ``externalids`` —— jsonl 是小写, API 是驼峰, 两种都认.

    实测样本里很多记录该字段为 ``null``, 那要返回 ``None`` 而不是空对象。
    """
    for key in _EXTERNAL_IDS_KEYS:
        if key not in record:
            continue
        raw = record[key]
        if raw is None:
            return None
        if isinstance(raw, dict):
            return _external_ids_from(raw)
        logger.debug("external ids field is a %s, not an object", type(raw).__name__)
        return None
    return None


def _external_ids_from(raw: dict[str, Any]) -> ExternalIds:
    lookup = {key.lower(): value for key, value in raw.items()}
    corpus = lookup.get("corpusid")
    return ExternalIds(
        corpus_id=corpus
        if isinstance(corpus, int) and not isinstance(corpus, bool)
        else _digits(_text(corpus)) or None,
        doi=_text(lookup.get("doi")) or None,
        pubmed=_text(lookup.get("pubmed")) or None,
        pubmed_central=_text(lookup.get("pubmedcentral")) or None,
        arxiv=_text(lookup.get("arxiv")) or None,
        mag=_text(lookup.get("mag")) or None,
        acl=_text(lookup.get("acl")) or None,
        dblp=_text(lookup.get("dblp")) or None,
    )


def _relative(url: str) -> str:
    """把绝对链接剥成路径 —— origin 由端点提供.

    写成绝对 URL 会绕过端点策略, 测试注入的本地服务端也拦不住 (契约 §5)。
    """
    for prefix in ("http://", "https://"):
        if not url.startswith(prefix):
            continue
        host_end = url.find("/", len(prefix))
        return url[host_end:] if host_end > 0 else "/"
    return url


def _digits(text: str) -> int | None:
    return int(text) if text.isdigit() else None


def _text(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _is_missing_key(body: bytes) -> bool:
    """401 是不是「key 无效 / 缺失」."""
    if not body:
        return False
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return False
    return isinstance(payload, dict) and "api key" in str(payload.get("error", "")).lower()


_UNAUTHORIZED_STATUS = 401
_NOT_FOUND_STATUS = 404
