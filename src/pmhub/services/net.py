"""共享传输层: 匿名 HTTP 取数, 并发控制, 限流, 重试退避, 断点续传, 错误归一.

本模块**不含任何站点知识** —— 它不知道 PMC 是什么, 只回答「怎么把一个 URL 取回来」。
其余 service 的全部网络 IO 都必须经过这里, 这样解析逻辑才能离线测试。

两个旋钮的分工是这里最关键的约定:

- ``max_in_flight`` 是**批量下载的主控制** (下几个大文件、935 万个 metadata JSON 靠它)
- ``rate`` 只服务**分页 API** 这条支线, 绝大多数端点应当留 ``None``

把 ``rate`` 用到批量下载上是错的工具 —— 实测 PMC S3 单对象约 0.81 秒,
935 万个对象在 3 rps 下要跑 108 天, 而 100 并发只需约 21 小时。
"""

from __future__ import annotations

import contextlib
import http.client
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import IO, TYPE_CHECKING, Any, BinaryIO, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from contextlib import AbstractContextManager
    from email.message import Message
    from pathlib import Path

logger = logging.getLogger(__name__)

FTP_EBI = "https://ftp.ebi.ac.uk"
FTP_NCBI = "https://ftp.ncbi.nlm.nih.gov"
EPMC_REST = "https://www.ebi.ac.uk/europepmc/webservices/rest"
PMC_S3 = "https://pmc-oa-opendata.s3.amazonaws.com"
OPENALEX_S3 = "https://openalex.s3.amazonaws.com"
OPENALEX_API = "https://api.openalex.org"
UNPAYWALL_API = "https://api.unpaywall.org"
S2_API = "https://api.semanticscholar.org"
S2_SAMPLES = "https://s3-us-west-2.amazonaws.com"
SCI_HUB = "https://sci-hub.ru"
# Sci-Hub 的存储主机: 实测镜像页面里的 ``<iframe>`` 全部指向它, 而它本身就是个
# 安静的静态服务 —— 一个 HEAD 就回答「这篇有没有」, 一个 GET 就拿到 PDF。
# 镜像页面反而 92% 的时间回验证码, 所以判据走这里而不是镜像。
SCI_HUB_PDF = "https://sci.bban.top"
ANNAS = "https://annas-archive.gd"
NCBI_IDCONV = "https://pmc.ncbi.nlm.nih.gov"
NCBI_EUTILS = "https://eutils.ncbi.nlm.nih.gov"
ARXIV_OAI = "https://oaipmh.arxiv.org"
ARXIV_S3 = "https://arxiv.s3.amazonaws.com"
BIORXIV_API = "https://api.biorxiv.org"
MEDRXIV_API = "https://api.medrxiv.org"
CORE_API = "https://api.core.ac.uk"
OPENAIRE_API = "https://api.openaire.eu"
ZENODO = "https://zenodo.org"
DOAJ = "https://doaj.org"
SCIELO_API = "https://articlemeta.scielo.org"

# 有些存储主机按 UA 挡人: 实测 sci.bban.top 对 urllib 默认 UA / 空 UA / curl 的 UA
# 一律回 403, 只有浏览器 UA 放行。这是**反爬而不是配额**, 所以靠 header 解决,
# 不要用限速去绕。
HTTP_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
BROWSER_HEADERS: Mapping[str, str] = {"User-Agent": HTTP_UA}

_CHUNK = 1 << 20
_ERROR_BODY_LIMIT = 8192
_REDIRECT_STATUS = 300
_SERVER_ERROR = 500
_NOT_FOUND_STATUS = frozenset({404, 410})
_THROTTLED_STATUS = frozenset({429, 503})
_RESTART_STATUS = 416
# 实测 Europe PMC 用 500 表达「该篇不在 OA 集」这一确定性结果, 重试只是白等
UNRETRYABLE_SERVER_STATUS = frozenset({500, 501, 505, 507})


class FetchError(Exception):
    """取数失败的基类.

    ``status`` 与 ``body`` 供上层判断源的具体语义 (例如 Europe PMC 用 500
    表示「该篇不在 OA 集」), ``body`` 已被截断到数 KB。
    """

    def __init__(
        self, message: str, *, url: str, status: int | None = None, body: bytes = b""
    ) -> None:
        """记录失败消息与请求上下文."""
        super().__init__(message)
        self.url = url
        self.status = status
        self.body = body


class NotFound(FetchError):  # noqa: N818  (名字沿用 tasks/phase-1/00-net.md 的错误类型契约)
    """目标不存在 (404 / 410 / S3 NoSuchKey)."""


class RateLimited(FetchError):  # noqa: N818
    """被限流 (429 / 503). 可带源侧给出的 ``Retry-After``."""

    def __init__(
        self,
        message: str,
        *,
        url: str,
        status: int | None = None,
        body: bytes = b"",
        retry_after: float | None = None,
    ) -> None:
        """额外记录源侧要求的等待秒数."""
        super().__init__(message, url=url, status=status, body=body)
        self.retry_after = retry_after


class TransientError(FetchError):
    """可重试的失败: 超时, 连接重置, **空 body**, 502/504 等."""


class QuotaExceeded(FetchError):  # noqa: N818  (名字沿用 tasks/phase-1/00-net.md 的错误类型契约)
    """``daily_budget`` 用尽. 硬失败, 不是变慢."""


@dataclass(frozen=True, slots=True)
class Endpoint:
    """一个抓取目标的策略.

    键控单位是**命名端点**而不是 host —— 同一个 host 上不同路径的经济性完全不同
    (``ftp.ebi.ac.uk`` 上一个 342 MiB 的 csv 要拉满带宽, 而 ``www.ebi.ac.uk`` 上的
    REST API 必须限速到 2 rps), 用 host 做键无法区分。

    ``rate`` 是令牌桶, ``window`` 是滑动窗口 —— 两者互斥, 对应两种真实的配额形态。
    CORE 的 ``10 次 / 10 分钟`` 用令牌桶表达不了 (桶会在窗口边界放行一批),
    所以它走 ``window``。
    """

    name: str
    base_url: str
    max_in_flight: int
    rate: float | None = None
    burst: int = 1
    window: tuple[int, float] | None = None
    daily_budget: int | None = None
    retries: int = 5
    backoff_base: float = 0.5
    timeout: float = 30.0
    headers: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """校验并发与限速参数的合法取值."""
        if self.max_in_flight < 1:
            msg = "max_in_flight must be >= 1"
            raise ValueError(msg)
        if self.rate is not None and self.rate <= 0:
            msg = "rate must be > 0"
            raise ValueError(msg)
        if self.burst < 1:
            msg = "burst must be >= 1"
            raise ValueError(msg)
        if self.rate is not None and self.window is not None:
            msg = "rate and window are mutually exclusive"
            raise ValueError(msg)
        if self.window is not None:
            limit, seconds = self.window
            if limit < 1 or seconds <= 0:
                msg = "window must be (limit >= 1, seconds > 0)"
                raise ValueError(msg)

    def resolve(self, url: str) -> str:
        """把以 ``/`` 开头的路径补成绝对 URL, 其余原样返回."""
        if url.startswith("/"):
            return self.base_url + url
        return url


ENDPOINTS: Mapping[str, Endpoint] = {
    "epmc-bulk": Endpoint("epmc-bulk", FTP_EBI, max_in_flight=4, timeout=120.0),
    "ncbi-bulk": Endpoint("ncbi-bulk", FTP_NCBI, max_in_flight=4, timeout=120.0),
    "epmc-api": Endpoint("epmc-api", EPMC_REST, max_in_flight=2, rate=2.0),
    # 935 万个 metadata JSON 靠并发而不是限速: 单对象约 0.81 s, 100 并发约 21 小时
    "pmc-object": Endpoint("pmc-object", PMC_S3, max_in_flight=100, timeout=60.0),
    # S3 Inventory: 每天 15 个 part, 每个约 20 MB
    "pmc-inventory": Endpoint("pmc-inventory", PMC_S3, max_in_flight=4, timeout=120.0),
    # 单分区最大 400 MB; 数百个分区要断点续传
    "openalex-s3": Endpoint("openalex-s3", OPENALEX_S3, max_in_flight=4, timeout=120.0),
    # 带 key 时 $1/天 ≈ 1 万请求; 匿名额度是小一个量级的 1000
    "openalex-api": Endpoint(
        "openalex-api", OPENALEX_API, max_in_flight=2, rate=100.0, daily_budget=10_000
    ),
    # 硬配额 10 万/天: 超了必须失败而不是变慢
    "unpaywall-api": Endpoint(
        "unpaywall-api", UNPAYWALL_API, max_in_flight=2, rate=5.0, daily_budget=100_000
    ),
    # 免费 key 是 1 RPS (匿名是全局共享的 1000 req/s, 实测极拥堵)
    "s2-api": Endpoint("s2-api", S2_API, max_in_flight=1, rate=1.0),
    "s2-bulk": Endpoint("s2-bulk", S2_SAMPLES, max_in_flight=4, timeout=120.0),
    # 低速是反爬 (DDoS-Guard 同 IP 频次触发封禁), 不是配额
    "scihub": Endpoint("scihub", SCI_HUB, max_in_flight=1, rate=0.5, retries=3),
    # 存储主机与上面的镜像**完全是两回事**: 无挑战页, 无 DDoS-Guard。
    # 实测 24 并发 23 req/s 持续 500 次无异常, 32 并发下载 17 MB/s (64 反而退化)。
    # 唯一的要求是浏览器 UA —— 没有它一律 403。
    "scihub-pdf": Endpoint(
        "scihub-pdf",
        SCI_HUB_PDF,
        max_in_flight=32,
        timeout=60.0,
        retries=3,
        headers=BROWSER_HEADERS,
    ),
    "annas-list": Endpoint("annas-list", ANNAS, max_in_flight=2, retries=3),
    "annas-torrent": Endpoint("annas-torrent", ANNAS, max_in_flight=4, timeout=60.0, retries=3),
    # 无 key 无官方数字, 实测 30 并发全 200; 保守取 3 rps
    "ncbi-idconv": Endpoint("ncbi-idconv", NCBI_IDCONV, max_in_flight=2, rate=3.0),
    "ncbi-eutils": Endpoint("ncbi-eutils", NCBI_EUTILS, max_in_flight=2, rate=3.0),
    # OAI harvest 是分页 API, 单页 1300 条; 官方未给数字, 取 1 rps 保守
    "arxiv-oai": Endpoint("arxiv-oai", ARXIV_OAI, max_in_flight=1, rate=1.0),
    # Requester Pays: 匿名 403, 若要用须由调用方补 AWS 凭证
    "arxiv-s3": Endpoint("arxiv-s3", ARXIV_S3, max_in_flight=4, timeout=120.0),
    # 两个预印本服务器的 API 未给限额; 实测有 200 空 body 的服务端抖动
    "biorxiv-api": Endpoint("biorxiv-api", BIORXIV_API, max_in_flight=2, rate=1.0),
    "medrxiv-api": Endpoint("medrxiv-api", MEDRXIV_API, max_in_flight=2, rate=1.0),
    # ⚠️ CORE 是**滑动窗口**而不是令牌桶: 实测响应头 `x-ratelimit-limit: 10` +
    # `x-ratelimit-retry-after: <now+600s>`, 即 10 次 / 10 分钟
    "core-api": Endpoint("core-api", CORE_API, max_in_flight=1, window=(10, 600.0)),
    "openaire-api": Endpoint("openaire-api", OPENAIRE_API, max_in_flight=2, rate=2.0),
    "zenodo": Endpoint("zenodo", ZENODO, max_in_flight=2, timeout=120.0),
    "doaj-api": Endpoint("doaj-api", DOAJ, max_in_flight=2, rate=2.0),
    # 期刊 CSV 是单个 25.6 MB 文件, 与 API 的经济性不同
    "doaj-bulk": Endpoint("doaj-bulk", DOAJ, max_in_flight=2, timeout=120.0),
    "scielo-api": Endpoint("scielo-api", SCIELO_API, max_in_flight=2, rate=2.0),
}


@dataclass(frozen=True, slots=True)
class HeadInfo:
    """``head`` 的探测结果."""

    url: str
    exists: bool
    size: int | None = None
    etag: str | None = None
    last_modified: datetime | None = None
    content_type: str | None = None
    accept_ranges: bool = False


class HttpTransport(Protocol):
    """service 依赖的取数接口.

    只声明 service 真正会用到的方法 —— 测试可以给一个满足同样形状的假实现,
    不必去构造端点表与真实连接。:class:`HttpClient` 结构性满足它。
    """

    def get_bytes(self, url: str, *, endpoint: str) -> bytes:
        """取小对象到内存."""
        ...

    def get_json(self, url: str, *, endpoint: str) -> Any:
        """取 JSON."""
        ...

    def stream_to(self, url: str, dest: Path, *, endpoint: str, resume: bool = True) -> Path:
        """流式下载到文件."""
        ...

    def head(self, url: str, *, endpoint: str) -> HeadInfo:
        """探测对象是否存在与大小."""
        ...

    def open_stream(self, url: str, *, endpoint: str) -> AbstractContextManager[IO[bytes]]:
        """打开原始字节流."""
        ...


class _TokenBucket:
    """令牌桶. ``capacity`` 决定可突发多少个请求, ``rate`` 决定长期速率."""

    def __init__(self, rate: float, capacity: int, clock: Callable[[], float]) -> None:
        """以满桶状态起步."""
        self._rate = rate
        self._capacity = float(capacity)
        self._tokens = float(capacity)
        self._clock = clock
        self._updated = clock()
        self._lock = threading.Lock()

    def acquire(self, sleep: Callable[[float], None]) -> float:
        """取走一个令牌, 必要时 sleep; 返回累计等待秒数."""
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                self._tokens = min(
                    self._capacity, self._tokens + (now - self._updated) * self._rate
                )
                self._updated = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return waited
                wait = (1.0 - self._tokens) / self._rate
            sleep(wait)
            waited += wait


class _SlidingWindow:
    """滑动窗口限流. 窗口内最多放行 ``limit`` 个请求.

    与 :class:`_TokenBucket` 的差别在**窗口边界**: 桶会因为「攒了一桶令牌」而在
    短时间放行两批, 而 CORE 的 ``10 次 / 10 分钟`` 实测是硬窗口 —— 超了直接 429
    并给出新的 ``x-ratelimit-retry-after``。要复现这个语义只能记录每次放行的时刻。
    """

    def __init__(self, limit: int, seconds: float, clock: Callable[[], float]) -> None:
        """以空窗口起步."""
        self._limit = limit
        self._seconds = seconds
        self._clock = clock
        self._hits: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self, sleep: Callable[[float], None]) -> float:
        """占一个窗口名额, 必要时 sleep; 返回累计等待秒数."""
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                self._expire(now)
                if len(self._hits) < self._limit:
                    self._hits.append(now)
                    return waited
                wait = self._seconds - (now - self._hits[0])
            sleep(wait)
            waited += wait

    def _expire(self, now: float) -> None:
        cutoff = now - self._seconds
        while self._hits and self._hits[0] <= cutoff:
            self._hits.popleft()


class _DailyBudget:
    """持久化的日配额计数器.

    计数器落 ``<state_dir>/quota/<endpoint>.json``, 进程重启**不重置** ——
    超配额必须硬失败而不是变慢, 所以内存计数是不够的。
    """

    def __init__(self, path: Path, limit: int) -> None:
        """绑定计数器文件与上限."""
        self._path = path
        self._limit = limit
        self._lock = threading.Lock()

    def consume(self, today: str) -> None:
        """占用一次配额; 用尽时抛 ``QuotaExceeded``."""
        with self._lock:
            used = self._read(today)
            if used >= self._limit:
                msg = f"daily budget of {self._limit} exhausted"
                raise QuotaExceeded(msg, url=str(self._path), status=None)
            self._write(today, used + 1)

    def used(self, today: str) -> int:
        """读当前已用配额 (仅用于观测)."""
        with self._lock:
            return self._read(today)

    def _read(self, today: str) -> int:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return 0
        if not isinstance(raw, dict) or raw.get("date") != today:
            return 0
        used = raw.get("used")
        return used if isinstance(used, int) else 0

    def _write(self, today: str, used: int) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + ".tmp")
        tmp.write_text(json.dumps({"date": today, "used": used}), encoding="utf-8")
        tmp.replace(self._path)


class HttpClient:
    """匿名 HTTP 客户端. 按命名端点应用对应策略."""

    def __init__(
        self,
        endpoints: Mapping[str, Endpoint],
        *,
        state_dir: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """绑定端点表; 配额计数器落在 ``state_dir/quota/`` 下."""
        for key, endpoint in endpoints.items():
            if endpoint.name != key:
                msg = f"endpoint key {key!r} does not match Endpoint.name {endpoint.name!r}"
                raise ValueError(msg)
        self._endpoints = dict(endpoints)
        self._sems = {key: threading.Semaphore(ep.max_in_flight) for key, ep in endpoints.items()}
        self._buckets = {
            key: _TokenBucket(ep.rate, ep.burst, clock)
            for key, ep in endpoints.items()
            if ep.rate is not None
        }
        self._windows = {
            key: _SlidingWindow(ep.window[0], ep.window[1], clock)
            for key, ep in endpoints.items()
            if ep.window is not None
        }
        self._budgets = {
            key: _DailyBudget(state_dir / "quota" / f"{key}.json", ep.daily_budget)
            for key, ep in endpoints.items()
            if ep.daily_budget is not None and state_dir is not None
        }
        self._sleep = sleep

    def get_bytes(self, url: str, *, endpoint: str) -> bytes:
        """取小对象到内存. 空 body 视为 ``TransientError``."""
        ep = self._endpoint(endpoint)
        return self._retrying(ep, url, lambda: self._get_bytes_once(url, ep))

    def get_json(self, url: str, *, endpoint: str) -> Any:
        """取 JSON 并解析. 响应体不是合法 JSON 时抛 ``FetchError``."""
        raw = self.get_bytes(url, endpoint=endpoint)
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            msg = "response body is not valid JSON"
            raise FetchError(msg, url=url, body=raw[:_ERROR_BODY_LIMIT]) from exc

    def stream_to(self, url: str, dest: Path, *, endpoint: str, resume: bool = True) -> Path:
        """流式下载到 ``<dest>.part``, 完成后原子 rename 到 ``dest``.

        ``resume`` 为真时用 ``Range`` 从断点续传; 重试也在断点处继续, 因此
        中途断开不会让已下载的几百 MB 白费。

        ``.part`` 在 rename 之前被**另一个线程**搬走 (两个线程抢同一个 ``dest`` 时,
        先到的那个已经把它搬成 ``dest`` 了) 不算失败: 那时 ``dest`` 就是结果本身,
        照常返回。只有 ``part`` 与 ``dest`` 双双不见才是真丢了。
        """
        ep = self._endpoint(endpoint)
        part = dest.with_name(dest.name + ".part")
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._retrying(ep, url, lambda: self._download_once(url, part, ep, resume=resume))
        try:
            part.replace(dest)
        except FileNotFoundError:
            if not dest.exists():
                raise
        return dest

    def stream_lines(self, url: str, *, endpoint: str, limit: int | None = None) -> Iterator[str]:
        """按行流式读取文本, 不落盘.

        ``limit`` 行之后**立即断开连接**, 不读余下内容 —— 这是
        ``iter_*(limit=N)`` 能把 342 MiB 的文件只下 8 MB 的前提。
        返回的是未解压的原始字节按行切分, 需要 gzip 的调用方自己套一层。
        """
        if limit is not None and limit <= 0:
            return
        ep = self._endpoint(endpoint)
        with self._stream(url, ep) as resp:
            for count, block in enumerate(_iter_lines(resp, url), start=1):
                yield _decode_line(block)
                if limit is not None and count >= limit:
                    return

    @contextlib.contextmanager
    def open_stream(self, url: str, *, endpoint: str) -> Iterator[IO[bytes]]:
        """打开原始字节流 (不解压, 不解析), 退出时关闭连接.

        需要自己套 ``gzip`` / ``csv`` 的 service 用这个 —— ``net.py`` 不懂格式。
        只在首次建连时重试; 流已经产出字节后再失败会直接抛 ``TransientError``。
        """
        ep = self._endpoint(endpoint)
        with self._stream(url, ep) as resp:
            yield resp

    def head(self, url: str, *, endpoint: str) -> HeadInfo:
        """探测对象是否存在与大小. 不存在时返回 ``exists=False`` 而不抛异常."""
        ep = self._endpoint(endpoint)

        def once() -> HeadInfo:
            try:
                with self._stream(url, ep, method="HEAD") as resp:
                    return _head_info(url, resp)
            except NotFound:
                return HeadInfo(url=url, exists=False)

        return self._retrying(ep, url, once)

    def map[T](self, endpoint: str, fn: Callable[[str], T], urls: Iterable[str]) -> Iterator[T]:
        """按端点的并发上限并行处理一批 URL, 结果保持入参顺序.

        用滑动窗口提交, 不一次性把 900 万个 URL 塞进内存。
        """
        ep = self._endpoint(endpoint)
        window = ep.max_in_flight
        with ThreadPoolExecutor(max_workers=window) as pool:
            pending: deque[Future[T]] = deque()
            for url in urls:
                pending.append(pool.submit(fn, url))
                if len(pending) >= window:
                    yield pending.popleft().result()
            while pending:
                yield pending.popleft().result()

    def _endpoint(self, name: str) -> Endpoint:
        try:
            return self._endpoints[name]
        except KeyError as exc:
            msg = f"unknown endpoint {name!r}"
            raise KeyError(msg) from exc

    def _pace(self, ep: Endpoint) -> None:
        bucket = self._buckets.get(ep.name)
        if bucket is not None:
            bucket.acquire(self._sleep)
        window = self._windows.get(ep.name)
        if window is not None:
            window.acquire(self._sleep)
        budget = self._budgets.get(ep.name)
        if budget is not None:
            budget.consume(datetime.now(UTC).date().isoformat())

    @contextlib.contextmanager
    def _stream(
        self,
        url: str,
        ep: Endpoint,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
    ) -> Iterator[http.client.HTTPResponse]:
        """占一个并发槽位, 打开响应, 退出时关闭并归还槽位."""
        sem = self._sems[ep.name]
        sem.acquire()
        resp: http.client.HTTPResponse | None = None
        try:
            self._pace(ep)
            resp = self._open(url, ep, method=method, headers=headers)
            yield resp
        finally:
            if resp is not None:
                resp.close()
            sem.release()

    def _retrying[T](self, ep: Endpoint, url: str, fn: Callable[[], T]) -> T:
        """反复尝试 ``fn``, 只对 ``TransientError`` / ``RateLimited`` 退避重试."""
        attempt = 0
        while True:
            try:
                return fn()
            except (TransientError, RateLimited) as exc:
                if attempt >= ep.retries:
                    raise
                delay = self._delay(ep, attempt, exc)
                logger.warning("%s: %s, retrying in %.2fs", url, exc, delay)
                self._sleep(delay)
                attempt += 1

    @staticmethod
    def _delay(ep: Endpoint, attempt: int, exc: FetchError) -> float:
        if isinstance(exc, RateLimited) and exc.retry_after is not None:
            return exc.retry_after
        return ep.backoff_base * 2**attempt

    def _open(
        self,
        url: str,
        ep: Endpoint,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
    ) -> http.client.HTTPResponse:
        merged = dict(ep.headers)
        if headers:
            merged.update(headers)
        target = ep.resolve(url)
        request = urllib.request.Request(target, method=method, headers=merged)  # noqa: S310
        try:
            resp = urllib.request.urlopen(request, timeout=ep.timeout)  # noqa: S310
        except urllib.error.HTTPError as exc:
            raise _http_error(exc, url=target) from exc
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException) as exc:
            msg = f"connection failed: {exc}"
            raise TransientError(msg, url=target) from exc
        return cast("http.client.HTTPResponse", resp)

    def _get_bytes_once(self, url: str, ep: Endpoint) -> bytes:
        with self._stream(url, ep) as resp:
            body = _read_all(resp, url)
        if not body:
            msg = "empty body"
            raise TransientError(msg, url=url)
        return body

    def _download_once(self, url: str, part: Path, ep: Endpoint, *, resume: bool) -> None:
        start = part.stat().st_size if resume and part.exists() else 0
        headers = {"Range": f"bytes={start}-"} if start else {}
        expected: int | None = None
        written = 0
        try:
            with self._stream(url, ep, headers=headers) as resp:
                if start and resp.status != _PARTIAL_STATUS:
                    start = 0
                expected = _content_length(resp) if resp.status != _PARTIAL_STATUS else None
                with part.open("ab" if start else "wb") as fh:
                    written = _copy(resp, fh, url=url)
        except FetchError as exc:
            if exc.status != _RESTART_STATUS:
                raise
            part.unlink(missing_ok=True)
            msg = "range not satisfiable, restarting download"
            raise TransientError(msg, url=url, status=exc.status) from exc
        if expected is not None and written != expected:
            msg = f"truncated body: got {written} of {expected} bytes"
            raise TransientError(msg, url=url)


_PARTIAL_STATUS = 206


def _read_all(resp: http.client.HTTPResponse, url: str) -> bytes:
    try:
        return resp.read()
    except (OSError, http.client.HTTPException) as exc:
        msg = "body read failed"
        raise TransientError(msg, url=url) from exc


def _copy(resp: http.client.HTTPResponse, fh: BinaryIO, *, url: str) -> int:
    written = 0
    while True:
        try:
            block = resp.read(_CHUNK)
        except (OSError, http.client.HTTPException) as exc:
            msg = "body read failed"
            raise TransientError(msg, url=url) from exc
        if not block:
            return written
        fh.write(block)
        written += len(block)


def _iter_lines(resp: http.client.HTTPResponse, url: str) -> Iterator[bytes]:
    try:
        yield from resp
    except (OSError, http.client.HTTPException) as exc:
        msg = "line read failed"
        raise TransientError(msg, url=url) from exc


def _decode_line(raw: bytes) -> str:
    """剥掉行尾的换行与回车 (``str.splitlines`` 对 bytes 的等价行为)."""
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    if raw.endswith(b"\r"):
        raw = raw[:-1]
    return raw.decode("utf-8", errors="replace")


def _content_length(resp: http.client.HTTPResponse) -> int | None:
    raw = resp.headers.get("Content-Length")
    if raw is None or not raw.isdigit():
        return None
    return int(raw)


def _head_info(url: str, resp: http.client.HTTPResponse) -> HeadInfo:
    headers = resp.headers
    return HeadInfo(
        url=url,
        exists=True,
        size=_content_length(resp),
        etag=headers.get("ETag"),
        last_modified=_parse_http_date(headers.get("Last-Modified")),
        content_type=headers.get("Content-Type"),
        accept_ranges=headers.get("Accept-Ranges") == "bytes",
    )


def _parse_http_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except TypeError, ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _retry_after(headers: Message) -> float | None:
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    if raw.strip().isdigit():
        return float(raw.strip())
    when = _parse_http_date(raw)
    if when is None:
        return None
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def _http_error(exc: urllib.error.HTTPError, *, url: str) -> FetchError:
    """把 HTTP 状态映射成统一错误类型.

    ``500`` 归入不可重试的 ``FetchError``: 实测 Europe PMC 用 500 表达
    「该篇不在 OA 集」这一**确定性**结果, 重试 5 次只会白等十几秒。
    响应体随错误带出, 由 service 判断真实语义。
    """
    status = exc.code
    body = b""
    with contextlib.suppress(OSError, http.client.HTTPException):
        body = exc.read(_ERROR_BODY_LIMIT)
    exc.close()
    if status in _NOT_FOUND_STATUS:
        return NotFound("not found", url=url, status=status, body=body)
    if status in _THROTTLED_STATUS:
        return RateLimited(
            "throttled by source",
            url=url,
            status=status,
            body=body,
            retry_after=_retry_after(exc.headers),
        )
    if status >= _SERVER_ERROR and status not in UNRETRYABLE_SERVER_STATUS:
        return TransientError("server error", url=url, status=status, body=body)
    return FetchError(f"unexpected status {status}", url=url, status=status, body=body)
