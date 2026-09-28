"""Sci-Hub 的 PDF 取数: 按 DOI 判断有无并下载全文.

⚠️ **与 :mod:`pmhub.services.scihub` 毫无关系**。那个模块处理的是 ``/scimag/``
的 876 个 torrent 分片 (号段覆盖 / infohash), 走的是 P2P 保存路线。本模块走的是
**按 DOI 取单篇**: 直接打存储主机, 一个 HEAD 回答有无, 一个 GET 拿到 PDF。
两者同源名字但不是一回事, 不要合并。

实测 (2026-09-27) 的三条硬规则, 每条都推翻了一个自然写法:

1. **判据是存储主机, 不是镜像页面**。``sci-hub.ru`` 现在回 Altcha proof-of-work
   挑战页, ``.st`` / ``.box`` 是 DDoS-Guard 403, ``.se`` / ``.ee`` / ``.wf`` 已死。
   能回文章页的几个镜像 (``.ren`` / ``.usualwant.com``) 里的 ``<iframe>`` 全部指向
   同一个 ``sci.bban.top`` —— 而且**有 iframe 不等于下得到** (实测抽查 30 个
   存储主机 404 的 DOI, 其中 6 个的镜像页面照样给了 iframe)。
2. **DOI 大小写敏感**。``10.1128/AAC.44...`` 能下, 全小写就 404。所以本模块不碰
   :func:`pmhub.services.ids.normalize` —— 它按设计会把 DOI 小写化。
3. **不支持 Range**。响应头声明 ``accept-ranges: bytes``, 但带 ``Range`` 请求实测
   回 200 + 完整 body。所以下载一律 ``resume=False``。
"""

from __future__ import annotations

import logging
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pmhub.services.net import (
    SCI_HUB_PDF,
    UNRETRYABLE_SERVER_STATUS,
    FetchError,
    NotFound,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

DEFAULT_HOST = SCI_HUB_PDF
ENDPOINT = "scihub-pdf"
PDF_MAGIC = b"%PDF-"
DOWNLOAD_SUFFIX = ".pdf"
# 实测 p95 约 12 MB、最大 51 MB, 所以不能按「10 MB 就跳过」来防异常 —— 那会砍掉
# 正常文章。只拦真正的异常值。
MAX_PDF_BYTES = 200 * 1024 * 1024
_NOT_FOUND_STATUS = 404

__all__ = [
    "DEFAULT_HOST",
    "ENDPOINT",
    "MAX_PDF_BYTES",
    "PDF_MAGIC",
    "NotAPdf",
    "PdfRef",
    "doi_variants",
    "fetch",
    "fetch_by_doi",
    "is_pdf",
    "pdf_path",
    "pdf_url",
    "probe",
    "probe_doi",
]


class NotAPdf(FetchError):  # noqa: N818 (名字是判据, 不是错误类型描述)
    """下回来的 body 不是 PDF (魔数不对 / 空 / 超限).

    单独成一类是因为它**不是「没问到」而是「没有」** —— 存储主机有些缺失的 DOI 会
    回落成 HTML 错误页并回 200, 与 :func:`probe` 判「不是 PDF 就当没有」是同一个
    语义。试错路径 (:func:`fetch_by_doi`) 要把它当 miss 而不是硬错误。
    """


@dataclass(frozen=True, slots=True)
class PdfRef:
    """一次命中的结果."""

    doi: str
    url: str
    size: int | None
    variant: int

    @property
    def size_mb(self) -> float:
        """体积 (MB); 源侧没给 ``Content-Length`` 时为 0."""
        return (self.size or 0) / 1_000_000


def pdf_path(doi: str) -> str:
    """DOI -> 存储主机上的路径.

    规则实测确认: **第一个 ``/`` 之前的 prefix 原样保留** (不编码、不改大小写),
    **suffix 做两次 ``quote``**。例:

    ``10.1016/S0140-6736(20)30183-5`` -> ``10.1016/S0140-6736%252820%252930183-5``

    ⚠️ 拼好的路径**不能再 quote 一次** —— 那会把 ``%`` 变成 ``%25``, 全部 404。
    """
    prefix, separator, suffix = doi.strip().partition("/")
    if not separator:
        return urllib.parse.quote(urllib.parse.quote(prefix, safe=""), safe="")
    encoded = urllib.parse.quote(urllib.parse.quote(suffix, safe=""), safe="")
    return f"{prefix}/{encoded}"


def pdf_url(doi: str, *, host: str = "") -> str:
    """DOI -> PDF URL.

    ``host`` 留空时返回**以 ``/`` 开头的路径** —— 这是 service 的默认形态, origin
    由 :class:`~pmhub.services.net.Endpoint` 提供。写成绝对 URL 会绕过端点策略,
    测试注入的本地服务端也就拦不住了。要绝对 URL 时显式传 ``host``。
    """
    return f"{host}/pdf/{pdf_path(doi)}{DOWNLOAD_SUFFIX}"


def doi_variants(doi: str) -> tuple[str, ...]:
    """大小写梯子: 原样 -> 全小写 -> 全大写 (去重保序).

    实测在 747 个 DOI 上, 第 1 级净赚 51 个、第 2 级再赚 5 个 —— 大小写敏感的
    DOI 是真实存在的, 不是边角情况。

    ⚠️ **实测成本**: 大约每个有 DOI 的 PMID 要 1.41 次 HEAD 探测 (命中在第 0/1/2
    级的比例约 76% / 7% / 1%, 剩下 16% 三级全落空) —— 而大小写有变的 DOI 只占
    约 17%, 其余只出 1 个变体。别按「1 次请求 1 个 DOI」估时间。
    """
    raw = doi.strip()
    return tuple(dict.fromkeys([raw, raw.lower(), raw.upper()]))


@dataclass(frozen=True, slots=True)
class _Attempt:
    """一次探测的位置: 在哪个主机上、问哪个 DOI 的哪个大小写变体."""

    doi: str
    candidate: str
    variant: int
    host: str
    endpoint: str


def probe(
    http: HttpTransport,
    doi: str,
    *,
    host: str = "",
    endpoint: str = ENDPOINT,
) -> PdfRef | None:
    """探测单个 DOI (只试原样那一级); 没有返回 ``None``.

    非 404 的错误**不吞** —— 403 / 429 / 5xx 是「没问到」而不是「没有」,
    静默当成后者会把整批数据标错。

    Source 侧保留大小写 (默认) 时用这个; 只有小写来源才需要
    :func:`probe_doi` 的梯子。
    """
    where = _Attempt(doi=doi, candidate=doi, variant=0, host=host, endpoint=endpoint)
    return _probe_one(http, where)


def probe_doi(
    http: HttpTransport,
    doi: str,
    *,
    host: str = "",
    endpoint: str = ENDPOINT,
) -> PdfRef | None:
    """按大小写梯子探测; 全部落空返回 ``None``.

    想省请求就用 :func:`probe` —— 但只有 DOI 来自保留大小写的来源
    (PubMed efetch 的 ``ArticleId IdType="doi"``) 时才省得掉。
    Europe PMC / OpenAlex 给的 DOI 全小写, 走这里才有意义。

    硬错误 (403 / 429 / 5xx) **立刻抛出**, 不继续试下一级 —— 那是「被挡了」,
    换个大小写也一样被挡。
    """
    for variant, candidate in enumerate(doi_variants(doi)):
        where = _Attempt(
            doi=doi, candidate=candidate, variant=variant, host=host, endpoint=endpoint
        )
        ref = _probe_one(http, where)
        if ref is not None:
            return ref
    return None


def is_pdf(head: bytes) -> bool:
    """前几字节是不是 PDF 魔数 (实测有 ``%PDF-1.3`` / ``.4`` / ``.5``)."""
    return head.startswith(PDF_MAGIC)


def fetch(  # noqa: PLR0913 (取数入口: 参数平级, 不合并成对象)
    http: HttpTransport,
    ref: PdfRef,
    dest: Path,
    *,
    max_bytes: int = MAX_PDF_BYTES,
    endpoint: str = ENDPOINT,
    resume: bool = False,
) -> Path:
    """把命中的 PDF 下到 ``dest``, 并校验魔数.

    ``dest`` 已存在且大小与 ``ref.size`` 一致时直接返回 (断点续跑的常态)。

    ⚠️ ``resume`` 默认 ``False`` —— 在**已知 ref** 的路径上必须如此: 存储主机不实现
    Range, 续传模式会让大文件 (实测最大 51 MB) 在每次重试时重下全量。只有
    :func:`fetch_by_doi` 的试错路径才传 ``True`` (那里的 ``ref`` 是猜的, 断点续传
    由 ``stream_to`` 自己兜)。

    Args:
        http: 传输层客户端.
        ref: :func:`probe` 的返回值.
        dest: 落盘路径.
        max_bytes: 硬上限, 超过就删掉并抛错.
        endpoint: 端点名.
        resume: 是否允许断点续传 (只给试错路径用).

    Returns:
        写好的 ``dest``.

    Raises:
        FetchError: 下载失败, 或响应不是 PDF.
    """
    if _complete(dest, ref.size):
        logger.debug("%s: already downloaded", dest)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    http.stream_to(ref.url, dest, endpoint=endpoint, resume=resume)
    if not _valid(dest, max_bytes=max_bytes):
        raise _invalid(ref)
    return dest


def fetch_by_doi(  # noqa: PLR0913 (取数入口: 参数平级, 不合并成对象)
    http: HttpTransport,
    doi: str,
    dest: Path,
    *,
    host: str = "",
    max_bytes: int = MAX_PDF_BYTES,
    endpoint: str = ENDPOINT,
) -> PdfRef | None:
    """按 DOI 直接下载: **GET 先试原样那一级, 落空才用 HEAD 走梯子**.

    这是「一次遍历」的入口 —— 调用方不必先探测再下载。

    ⚠️ **为什么要 GET-then-HEAD, 而不是三级都 GET**: HEAD 只回响应头 (约 1 KB),
    GET 回整个 body (实测均值 0.9 MB)。命中的 76% 落在原样那一级, 所以 GET 直达
    让这 76% 省掉一整次请求; 而落空的那批仍然用 HEAD 试另外两级, 不会把三个变体
    各下一遍 (那也是 1.41 个完整 PDF 的浪费)。

    ⚠️ 与 :func:`probe` 的判据**必须一致**: 200 但不是 PDF 也当「没有」。存储主机
    对缺失的 DOI 回 404 + 548 字节 nginx 错误页, 所以要靠状态码与 Content-Type
    两重判断, 不能只看「下载成功」。

    ⚠️ **每一级都要复核, 不能只在原样那一级复核**. HEAD 说 ``application/pdf``
    不等于 GET 拿到的就是 PDF: 实测有些 DOI 在某个大小写变体上 HEAD 回 200 + PDF,
    GET 却回落成 HTML 错误页; 也有些位置上是上一轮留下的垃圾文件。两者都由
    :func:`_attempt_rung` 判成「没有」并继续下一级, 而不是把 ``NotAPdf`` 冒给
    ``fetch_all`` —— 那会让单篇的脏答复把整批 70 万条带崩。

    Args:
        http: 传输层客户端.
        doi: 原始大小写的 DOI.
        dest: 落盘路径.
        host: 存储主机 (留空用端点上的 origin).
        max_bytes: 硬上限, 超过就删掉并当作「没有」.
        endpoint: 端点名.

    Returns:
        命中时返回 :class:`PdfRef` (``variant`` 是命中的那一级), 否则 ``None``。

    Raises:
        FetchError: 硬错误 (403 / 429 / 5xx) —— 「被挡了」或「暂时挂了」不是「没有」.
    """
    for variant, candidate in enumerate(doi_variants(doi)):
        url = pdf_url(candidate, host=host)
        if variant and _probe_one(http, _Attempt(doi, candidate, variant, host, endpoint)) is None:
            continue
        landed = _attempt_rung(
            http,
            doi,
            url,
            dest,
            variant=variant,
            resume=variant == 0,  # 原样那一级是直接 GET 试的; 其余两级 HEAD 已确认过
            max_bytes=max_bytes,
            endpoint=endpoint,
        )
        if landed is not None:
            return landed
    return None


def _attempt_rung(  # noqa: PLR0913 (入口函数的参数平级, 不合并成对象)
    http: HttpTransport,
    doi: str,
    url: str,
    dest: Path,
    *,
    variant: int,
    resume: bool,
    max_bytes: int,
    endpoint: str,
) -> PdfRef | None:
    """试梯子上的一级. 落到盘上且校验通过才算命中; 其余情形返回 ``None``.

    ``fetch`` 的重试会复用留下的 ``.part`` —— 那一半是它自己写的, 内容正确; 若是
    上一轮的残留, 魔数校验会把它拦下。

    ``fetch`` 只在自己**新建**文件时校验。``dest`` 上已有内容时它会当成「已完成」
    直接返回, 所以这里必须再复核一次 —— 否则上一轮留下的垃圾文件会被永久认成命中。
    """
    ref = PdfRef(doi=doi, url=url, size=None, variant=variant)
    try:
        fetch(http, ref, dest, max_bytes=max_bytes, endpoint=endpoint, resume=resume)
    except NotFound, NotAPdf:
        return None
    except FetchError as exc:
        _ensure_soft(exc, url)
        return None
    if not _valid(dest, max_bytes=max_bytes):
        return None
    return PdfRef(doi=doi, url=url, size=dest.stat().st_size, variant=variant)


def _probe_one(http: HttpTransport, where: _Attempt) -> PdfRef | None:
    url = pdf_url(where.candidate, host=where.host)
    try:
        info = http.head(url, endpoint=where.endpoint)
    except NotFound:
        return None
    except FetchError as exc:
        _ensure_soft(exc, url)
        return None
    if not info.exists:
        return None
    if not _is_pdf_type(info.content_type):
        logger.debug("%s: 200 but not a PDF (%s)", url, info.content_type)
        return None
    return PdfRef(doi=where.doi, url=url, size=info.size, variant=where.variant)


def _ensure_soft(exc: FetchError, url: str) -> None:
    """判「源侧的确定性答复」—— 这类等同于「没有」, 不该让整批失败.

    404 不会走到这里 (它在 :func:`_probe_one` 里被单独接住)。这里处理的是源侧
    用别的状态码表达的同类结果 (实测经 Cloudflare 时会变成 500/501 这类固定答复)。
    ``403`` / ``429`` / ``502`` 不在名单里 —— 那是「被挡了」或「暂时挂了」,
    必须抛出去, 否则会把「没问到」记成「没有」, 整批数据静默标错。
    """
    if exc.status is not None and exc.status in UNRETRYABLE_SERVER_STATUS:
        logger.debug("%s: source answered %s (treated as absent)", url, exc.status)
        return
    raise exc


def _is_pdf_type(content_type: str | None) -> bool:
    if content_type is None:
        return True
    return "pdf" in content_type.lower()


def _complete(dest: Path, size: int | None) -> bool:
    if not dest.exists():
        return False
    if dest.stat().st_size == 0:
        return False
    return size is None or dest.stat().st_size == size


def _valid(dest: Path, *, max_bytes: int) -> bool:
    size = dest.stat().st_size
    if size == 0 or size > max_bytes:
        logger.warning("%s: refusing %d bytes", dest, size)
        dest.unlink(missing_ok=True)
        return False
    with dest.open("rb") as fh:
        head = fh.read(len(PDF_MAGIC))
    if not is_pdf(head):
        logger.warning("%s: not a PDF (%r)", dest, head)
        dest.unlink(missing_ok=True)
        return False
    return True


def _invalid(ref: PdfRef) -> NotAPdf:
    msg = "downloaded body is not a PDF"
    return NotAPdf(msg, url=ref.url)
