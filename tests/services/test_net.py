"""共享传输层的测试.

需要观测 socket 层行为的部分 (并发上限、限速、Range 断点、提前断开) 一律打
**本地真实 HTTP 服务端**; 纯逻辑部分 (错误映射、令牌桶、配额计数器) 用假实现。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest

from pmhub.services.net import (
    ENDPOINTS,
    EPMC_REST,
    FTP_EBI,
    FTP_NCBI,
    HTTP_UA,
    SCI_HUB_PDF,
    UNRETRYABLE_SERVER_STATUS,
    Endpoint,
    FetchError,
    HttpClient,
    NotFound,
    QuotaExceeded,
    RateLimited,
    TransientError,
    _DailyBudget,
    _parse_http_date,
    _SlidingWindow,
    _TokenBucket,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from tests.services._server import LocalServer, Routes

JSON_BODY = b'{"x": [1, 2]}'
OK_BODY = b"ok"
MISSING = "/missing"
BIG_BODY = bytes(range(256)) * 400
SMALL_BODY = b"0123456789"
RATE_WINDOW_S = 0.25
BUDGET = 2
QUOTA_LIMIT = 5
CONCURRENCY = 2
BATCH = 8
FLAKY_WAITS = [0.5, 1.0]
RETRY_AFTER_S = 7


def make_client(
    server: LocalServer,
    *,
    max_in_flight: int = 1,
    rate: float | None = None,
    burst: int = 1,
    daily_budget: int | None = None,
    retries: int = 5,
    backoff_base: float = 0.0,
    state_dir: Path | None = None,
    sleep: Callable[[float], None] | None = None,
) -> HttpClient:
    """构造一个指向本地服务端的客户端."""
    ep = Endpoint(
        "local",
        server.base_url,
        max_in_flight=max_in_flight,
        rate=rate,
        burst=burst,
        daily_budget=daily_budget,
        retries=retries,
        backoff_base=backoff_base,
    )
    if sleep is None:
        return HttpClient({"local": ep}, state_dir=state_dir)
    return HttpClient({"local": ep}, state_dir=state_dir, sleep=sleep)


class TestEndpoints:
    """预置端点与端点解析."""

    def test_epmc_bulk_endpoint(self) -> None:
        """epmc-bulk 指向 ftp.ebi.ac.uk, 只受并发限制, 超时放宽到 120 秒."""
        ep = ENDPOINTS["epmc-bulk"]
        assert ep.base_url == FTP_EBI
        assert ep.rate is None
        assert ep.timeout == 120.0

    def test_ncbi_bulk_endpoint(self) -> None:
        """ncbi-bulk 指向 ftp.ncbi.nlm.nih.gov."""
        assert ENDPOINTS["ncbi-bulk"].base_url == FTP_NCBI

    def test_epmc_api_endpoint(self) -> None:
        """epmc-api 走 www.ebi.ac.uk 且必须限速."""
        ep = ENDPOINTS["epmc-api"]
        assert ep.base_url == EPMC_REST
        assert ep.rate is not None

    def test_scihub_pdf_endpoint_requires_browser_ua(self) -> None:
        """存储主机必须带浏览器 UA —— 实测 urllib / 空 / curl 的 UA 一律 403."""
        ep = ENDPOINTS["scihub-pdf"]
        assert ep.base_url == SCI_HUB_PDF
        assert ep.headers["User-Agent"] == HTTP_UA
        assert ep.rate is None
        assert ep.max_in_flight == 32

    def test_unretryable_server_status_is_public(self) -> None:
        """service 要能拿这份名单判「源侧的确定性答复」, 所以它不能是私有的."""
        assert 500 in UNRETRYABLE_SERVER_STATUS
        assert 502 not in UNRETRYABLE_SERVER_STATUS

    def test_resolve_relative_path(self) -> None:
        """以 / 开头的路径补成绝对 URL."""
        ep = ENDPOINTS["epmc-bulk"]
        assert ep.resolve("/pub/x.csv.gz") == FTP_EBI + "/pub/x.csv.gz"

    def test_resolve_absolute_untouched(self) -> None:
        """绝对 URL 原样返回."""
        assert ENDPOINTS["epmc-bulk"].resolve("https://a/b") == "https://a/b"

    def test_rejects_zero_in_flight(self) -> None:
        """max_in_flight 必须为正."""
        with pytest.raises(ValueError, match="max_in_flight"):
            Endpoint("x", "https://a", max_in_flight=0)

    def test_rejects_nonpositive_rate(self) -> None:
        """rate 必须为正."""
        with pytest.raises(ValueError, match="rate"):
            Endpoint("x", "https://a", max_in_flight=1, rate=0.0)

    def test_rejects_zero_burst(self) -> None:
        """burst 必须为正."""
        with pytest.raises(ValueError, match="burst"):
            Endpoint("x", "https://a", max_in_flight=1, burst=0)

    def test_rejects_rate_and_window_together(self) -> None:
        """rate 与 window 互斥 —— 一个是令牌桶, 一个是滑动窗口."""
        with pytest.raises(ValueError, match="mutually exclusive"):
            Endpoint("x", "https://a", max_in_flight=1, rate=1.0, window=(5, 10.0))

    @pytest.mark.parametrize(("limit", "seconds"), [(0, 1.0), (-1, 1.0), (1, 0.0), (1, -1.0)])
    def test_rejects_bad_window(self, limit: int, seconds: float) -> None:
        """窗口参数必须为正."""
        with pytest.raises(ValueError, match="window must be"):
            Endpoint("x", "https://a", max_in_flight=1, window=(limit, seconds))

    def test_client_rejects_mismatched_key(self, local_server: LocalServer) -> None:
        """端点的 key 与 name 不一致时报错."""
        ep = Endpoint("a", local_server.base_url, max_in_flight=1)
        with pytest.raises(ValueError, match="does not match"):
            HttpClient({"b": ep})

    def test_unknown_endpoint(self, local_server: LocalServer) -> None:
        """引用未注册的端点时报 KeyError."""
        client = make_client(local_server)
        with pytest.raises(KeyError, match="unknown endpoint"):
            client.get_bytes(local_server.url("/x"), endpoint="nope")

    def test_endpoint_is_frozen(self) -> None:
        """Endpoint 是 frozen dataclass, 不可改."""
        ep = ENDPOINTS["epmc-bulk"]
        with pytest.raises(AttributeError):
            ep.__setattr__("max_in_flight", 9)


class TestGetBytes:
    """小对象取回."""

    def test_get_bytes(self, routes: Routes, local_server: LocalServer) -> None:
        """取回服务端的原始字节."""
        routes.add("/a", b"hello")
        client = make_client(local_server)
        assert client.get_bytes(local_server.url("/a"), endpoint="local") == b"hello"

    def test_get_json(self, routes: Routes, local_server: LocalServer) -> None:
        """取回并解析 JSON."""
        routes.add("/a.json", JSON_BODY)
        client = make_client(local_server)
        assert client.get_json(local_server.url("/a.json"), endpoint="local") == {"x": [1, 2]}

    def test_get_json_invalid_body(self, routes: Routes, local_server: LocalServer) -> None:
        """响应体不是合法 JSON 时抛 FetchError 而不是 JSONDecodeError."""
        routes.add("/bad.json", b"<html>nope</html>")
        client = make_client(local_server)
        with pytest.raises(FetchError, match="not valid JSON"):
            client.get_json(local_server.url("/bad.json"), endpoint="local")

    def test_empty_body_is_transient(self, routes: Routes, local_server: LocalServer) -> None:
        """空 body 必须归为 TransientError, 不是「无数据」."""
        routes.add("/empty", b"").fail("/empty", [204])
        client = make_client(local_server, retries=0)
        with pytest.raises(TransientError, match="empty body"):
            client.get_bytes(local_server.url("/empty"), endpoint="local")

    def test_not_found(self, local_server: LocalServer) -> None:
        """404 抛 NotFound 且带状态码."""
        client = make_client(local_server, retries=0)
        with pytest.raises(NotFound) as info:
            client.get_bytes(local_server.url(MISSING), endpoint="local")
        assert info.value.status == 404

    def test_not_found_not_retried(self, local_server: LocalServer) -> None:
        """404 不重试."""
        client = make_client(local_server, retries=3)
        with pytest.raises(NotFound):
            client.get_bytes(local_server.url(MISSING), endpoint="local")
        assert local_server.tracker.count(MISSING) == 1


class TestRetry:
    """重试与退避."""

    def test_retries_503_then_succeeds(self, routes: Routes, local_server: LocalServer) -> None:
        """503 触发退避重试, 之后成功, 间隔符合指数策略."""
        routes.add("/flaky", OK_BODY).fail("/flaky", [503, 503])
        waits: list[float] = []
        client = make_client(local_server, backoff_base=0.5, sleep=waits.append)
        assert client.get_bytes(local_server.url("/flaky"), endpoint="local") == OK_BODY
        assert waits == FLAKY_WAITS
        assert local_server.tracker.count("/flaky") == len(FLAKY_WAITS) + 1

    def test_retries_exhausted(self, routes: Routes, local_server: LocalServer) -> None:
        """重试次数用尽后把异常冒泡出去."""
        routes.add("/down", OK_BODY).fail("/down", [503] * 10)
        client = make_client(local_server, retries=2, sleep=lambda _s: None)
        with pytest.raises(RateLimited):
            client.get_bytes(local_server.url("/down"), endpoint="local")
        assert local_server.tracker.count("/down") == 3

    def test_429_honours_retry_after(self, routes: Routes, local_server: LocalServer) -> None:
        """429 带 Retry-After (秒) 时用它而不是指数退避."""
        routes.add("/ra", OK_BODY).fail("/ra", [429], retry_after=str(RETRY_AFTER_S))
        waits: list[float] = []
        client = make_client(local_server, backoff_base=9.0, sleep=waits.append)
        assert client.get_bytes(local_server.url("/ra"), endpoint="local") == OK_BODY
        assert waits == [float(RETRY_AFTER_S)]

    def test_500_is_not_retried(self, routes: Routes, local_server: LocalServer) -> None:
        """500 是确定性结果 (实测 EPMC 用它表示无全文), 不重试."""
        routes.add("/e500", OK_BODY).fail("/e500", [500])
        client = make_client(local_server, retries=5, sleep=lambda _s: None)
        with pytest.raises(FetchError) as info:
            client.get_bytes(local_server.url("/e500"), endpoint="local")
        assert info.value.status == 500
        assert not isinstance(info.value, TransientError)
        assert local_server.tracker.count("/e500") == 1

    def test_502_is_retried(self, routes: Routes, local_server: LocalServer) -> None:
        """502 是网关抖动, 属于可重试."""
        routes.add("/g", OK_BODY).fail("/g", [502])
        client = make_client(local_server, sleep=lambda _s: None)
        assert client.get_bytes(local_server.url("/g"), endpoint="local") == OK_BODY

    def test_retry_after_http_date_is_used(self, routes: Routes, local_server: LocalServer) -> None:
        """Retry-After 是 HTTP 日期时换算成秒数."""
        routes.add("/date", OK_BODY).fail(
            "/date", [503], retry_after="Wed, 21 Oct 2099 07:28:00 GMT"
        )
        waits: list[float] = []
        client = make_client(local_server, backoff_base=9.0, sleep=waits.append)
        assert client.get_bytes(local_server.url("/date"), endpoint="local") == OK_BODY
        assert len(waits) == 1
        assert waits[0] > 1.0

    def test_retry_after_garbage_falls_back_to_backoff(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """Retry-After 既不是秒数也不是日期时退回指数退避."""
        routes.add("/junk", OK_BODY).fail("/junk", [503], retry_after="whenever")
        waits: list[float] = []
        client = make_client(local_server, backoff_base=9.0, sleep=waits.append)
        assert client.get_bytes(local_server.url("/junk"), endpoint="local") == OK_BODY
        assert waits == [9.0]

    def test_error_body_is_captured(self, routes: Routes, local_server: LocalServer) -> None:
        """错误响应体随异常带出, 供上层判断语义."""
        routes.add("/e500", OK_BODY).fail("/e500", [500])
        client = make_client(local_server, retries=0)
        with pytest.raises(FetchError) as info:
            client.get_bytes(local_server.url("/e500"), endpoint="local")
        assert info.value.body == b"injected failure"

    def test_rate_limited_carries_retry_after(self) -> None:
        """RateLimited 保留 retry_after 字段."""
        exc = RateLimited("x", url="u", status=503, retry_after=3.5)
        assert exc.retry_after == pytest.approx(3.5)


class TestConcurrency:
    """并发上限."""

    def test_max_in_flight_is_enforced(self, routes: Routes, local_server: LocalServer) -> None:
        """同时在飞数不超过 max_in_flight."""
        body = b"x" * 4096
        for i in range(BATCH):
            routes.add(f"/f{i}", body)
        client = make_client(local_server, max_in_flight=CONCURRENCY)
        urls = [local_server.url(f"/f{i}") for i in range(BATCH)]
        got = list(client.map("local", lambda u: len(client.get_bytes(u, endpoint="local")), urls))
        assert got == [len(body)] * BATCH
        assert local_server.tracker.max_in_flight <= CONCURRENCY

    def test_map_preserves_order(self, routes: Routes, local_server: LocalServer) -> None:
        """map 的结果顺序与入参一致."""
        for i in range(BATCH):
            routes.add(f"/o{i}", f"body-{i}".encode())
        client = make_client(local_server, max_in_flight=3)
        urls = [local_server.url(f"/o{i}") for i in range(BATCH)]
        out = list(client.map("local", lambda u: client.get_bytes(u, endpoint="local"), urls))
        assert out == [f"body-{i}".encode() for i in range(BATCH)]

    def test_map_propagates_errors(self, routes: Routes, local_server: LocalServer) -> None:
        """map 中的失败向上冒泡, 不被吞掉."""
        routes.add("/ok", OK_BODY)
        client = make_client(local_server, max_in_flight=CONCURRENCY, retries=0)
        urls = [local_server.url("/ok"), local_server.url(MISSING)]
        with pytest.raises(NotFound):
            list(client.map("local", lambda u: client.get_bytes(u, endpoint="local"), urls))

    def test_concurrent_threads_respect_limit(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """多线程并发调用时上限依然成立."""
        for i in range(BATCH * 2):
            routes.add(f"/c{i}", b"y" * 8192)
        client = make_client(local_server, max_in_flight=3)
        results: list[int] = []
        lock = threading.Lock()

        def worker(i: int) -> None:
            n = len(client.get_bytes(local_server.url(f"/c{i}"), endpoint="local"))
            with lock:
                results.append(n)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(BATCH * 2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results == [8192] * (BATCH * 2)
        assert local_server.tracker.max_in_flight <= 3


class TestRateLimit:
    """令牌桶限速."""

    def test_rate_is_not_exceeded(self, routes: Routes, local_server: LocalServer) -> None:
        """实测速率不超过配置的 rate (首个请求立即)."""
        routes.add("/r", OK_BODY)
        client = make_client(local_server, rate=20.0, burst=1)
        url = local_server.url("/r")
        start = time.monotonic()
        for _ in range(6):
            client.get_bytes(url, endpoint="local")
        # 首个立即, 其余 5 次各需 1/20 秒 => 至少 0.25 秒
        assert time.monotonic() - start >= RATE_WINDOW_S

    def test_burst_allows_immediate_requests(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """burst 决定可立即打出的请求数."""
        routes.add("/b", OK_BODY)
        client = make_client(local_server, rate=1.0, burst=4)
        url = local_server.url("/b")
        start = time.monotonic()
        for _ in range(4):
            client.get_bytes(url, endpoint="local")
        assert time.monotonic() - start < 1.0

    def test_bucket_wait_after_exhaustion(self) -> None:
        """桶空后 acquire 要求等待一个 token 的时间."""
        now = [0.0]
        bucket = _TokenBucket(rate=2.0, capacity=1, clock=lambda: now[0])
        waited = [0.0]

        def fake_sleep(seconds: float) -> None:
            waited[0] += seconds
            now[0] += seconds

        assert bucket.acquire(fake_sleep) == 0.0
        assert bucket.acquire(fake_sleep) == pytest.approx(0.5)


class TestSlidingWindow:
    """滑动窗口限速 (CORE 的 10 次 / 10 分钟)."""

    def _clock(self) -> tuple[Callable[[], float], Callable[[float], None], list[float]]:
        now = [0.0]
        waited: list[float] = []

        def sleep(seconds: float) -> None:
            waited.append(seconds)
            now[0] += seconds

        return (lambda: now[0], sleep, waited)

    def test_first_limit_requests_are_free(self) -> None:
        """窗口内的前 limit 次立即放行."""
        clock, sleep, _ = self._clock()
        window = _SlidingWindow(limit=3, seconds=600.0, clock=clock)
        assert [window.acquire(sleep) for _ in range(3)] == [0.0, 0.0, 0.0]

    def test_blocks_until_the_oldest_hit_expires(self) -> None:
        """第 limit+1 次要等到最早那次出窗口."""
        clock, sleep, waited = self._clock()
        window = _SlidingWindow(limit=2, seconds=10.0, clock=clock)
        window.acquire(sleep)
        clock_value = clock()
        window.acquire(sleep)
        assert clock() == clock_value  # 次次不等待
        assert window.acquire(sleep) == pytest.approx(10.0)
        assert waited == [pytest.approx(10.0)]

    def test_hits_expire_so_the_window_reopens(self) -> None:
        """窗口滑过之后又能放行."""
        now = [0.0]
        window = _SlidingWindow(limit=1, seconds=5.0, clock=lambda: now[0])
        assert window.acquire(lambda _s: None) == 0.0
        now[0] = 5.5
        assert window.acquire(lambda _s: None) == 0.0

    def test_client_paces_windowed_endpoint(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """端点配了 window 时客户端会等 —— 用假时钟验证等待量."""
        routes.add("/w", OK_BODY)
        now = [0.0]
        calls: list[float] = []

        def sleep(seconds: float) -> None:
            calls.append(seconds)
            now[0] += seconds

        ep = Endpoint("local", local_server.base_url, max_in_flight=1, window=(2, 10.0))
        client = HttpClient({"local": ep}, clock=lambda: now[0], sleep=sleep)
        for _ in range(3):
            client.get_bytes(local_server.url("/w"), endpoint="local")
        assert calls == [pytest.approx(10.0)]


class TestDailyBudget:
    """持久化日配额."""

    def test_budget_blocks_after_limit(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """配额用尽后抛 QuotaExceeded 而不是变慢."""
        routes.add("/q", OK_BODY)
        client = make_client(local_server, daily_budget=BUDGET, state_dir=tmp_path)
        url = local_server.url("/q")
        client.get_bytes(url, endpoint="local")
        client.get_bytes(url, endpoint="local")
        with pytest.raises(QuotaExceeded):
            client.get_bytes(url, endpoint="local")
        assert local_server.tracker.count("/q") == BUDGET

    def test_budget_survives_restart(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """新建客户端 (模拟进程重启) 后配额不重置."""
        routes.add("/q", OK_BODY)
        url = local_server.url("/q")
        first = make_client(local_server, daily_budget=BUDGET, state_dir=tmp_path)
        first.get_bytes(url, endpoint="local")
        second = make_client(local_server, daily_budget=BUDGET, state_dir=tmp_path)
        second.get_bytes(url, endpoint="local")
        third = make_client(local_server, daily_budget=BUDGET, state_dir=tmp_path)
        with pytest.raises(QuotaExceeded):
            third.get_bytes(url, endpoint="local")
        assert local_server.tracker.count("/q") == BUDGET

    def test_budget_written_to_state_dir(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """计数器落在 state_dir/quota/<endpoint>.json."""
        routes.add("/q", OK_BODY)
        client = make_client(local_server, daily_budget=QUOTA_LIMIT, state_dir=tmp_path)
        client.get_bytes(local_server.url("/q"), endpoint="local")
        written = json.loads((tmp_path / "quota" / "local.json").read_text(encoding="utf-8"))
        assert written["used"] == 1
        assert "date" in written

    def test_budget_needs_state_dir(self, routes: Routes, local_server: LocalServer) -> None:
        """没有 state_dir 时不启用配额, 也不崩."""
        routes.add("/q", OK_BODY)
        client = make_client(local_server, daily_budget=1)
        client.get_bytes(local_server.url("/q"), endpoint="local")
        client.get_bytes(local_server.url("/q"), endpoint="local")

    def test_quota_exceeded_is_fetch_error(self) -> None:
        """QuotaExceeded 是 FetchError 的子类."""
        assert issubclass(QuotaExceeded, FetchError)

    def test_used_reports_current_count(self, tmp_path: Path) -> None:
        """``used`` 反映已占用的次数 (仅用于观测)."""
        budget = _DailyBudget(tmp_path / "q.json", limit=5)
        assert budget.used("2026-09-26") == 0
        budget.consume("2026-09-26")
        budget.consume("2026-09-26")
        assert budget.used("2026-09-26") == 2

    def test_counter_from_a_previous_day_is_ignored(self, tmp_path: Path) -> None:
        """跨日时计数器归零, 不需要显式清理."""
        budget = _DailyBudget(tmp_path / "q.json", limit=5)
        budget.consume("2026-09-25")
        assert budget.used("2026-09-26") == 0
        budget.consume("2026-09-26")
        assert budget.used("2026-09-26") == 1

    def test_corrupt_counter_is_treated_as_zero(self, tmp_path: Path) -> None:
        """计数器文件损坏时当 0 处理, 不让进程起不来."""
        path = tmp_path / "q.json"
        path.write_text("not json", encoding="utf-8")
        budget = _DailyBudget(path, limit=5)
        assert budget.used("2026-09-26") == 0

    def test_counter_with_unexpected_shape_is_treated_as_zero(self, tmp_path: Path) -> None:
        """计数器是别的 JSON 形状时也当 0."""
        path = tmp_path / "q.json"
        path.write_text("[1, 2, 3]", encoding="utf-8")
        assert _DailyBudget(path, limit=5).used("2026-09-26") == 0
        path.write_text('{"date": "2026-09-26", "used": "many"}', encoding="utf-8")
        assert _DailyBudget(path, limit=5).used("2026-09-26") == 0


class TestStreamTo:
    """流式下载与断点续传."""

    def test_downloads_and_renames(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """下载到 .part 后原子 rename 到目标."""
        routes.add("/big", BIG_BODY)
        client = make_client(local_server, max_in_flight=4)
        dest = tmp_path / "big.bin"
        out = client.stream_to(local_server.url("/big"), dest, endpoint="local")
        assert out == dest
        assert dest.read_bytes() == BIG_BODY
        assert not (tmp_path / "big.bin.part").exists()

    def test_creates_parent_dirs(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """目标目录不存在时自动创建."""
        routes.add("/a", b"data")
        client = make_client(local_server)
        dest = tmp_path / "nested" / "deep" / "a.bin"
        client.stream_to(local_server.url("/a"), dest, endpoint="local")
        assert dest.read_bytes() == b"data"

    def test_resume_uses_range(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """已有 .part 时带 Range 续传, 只补下缺的部分."""
        routes.add("/big", BIG_BODY)
        dest = tmp_path / "big.bin"
        part = tmp_path / "big.bin.part"
        part.write_bytes(BIG_BODY[:5000])
        client = make_client(local_server)
        client.stream_to(local_server.url("/big"), dest, endpoint="local")
        assert dest.read_bytes() == BIG_BODY
        entry = local_server.tracker.entries[-1]
        assert entry.range_header == "bytes=5000-"
        assert entry.bytes_sent == len(BIG_BODY) - 5000

    def test_resume_false_starts_over(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """resume=False 时忽略已有 .part, 从头发起."""
        routes.add("/z", BIG_BODY)
        dest = tmp_path / "z.bin"
        dest.with_name("z.bin.part").write_bytes(b"garbage")
        client = make_client(local_server)
        client.stream_to(local_server.url("/z"), dest, endpoint="local", resume=False)
        assert dest.read_bytes() == BIG_BODY
        assert local_server.tracker.entries[-1].range_header is None

    def test_server_ignoring_range_restarts_from_zero(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """服务端忽略 Range 直接回 200 时, 从零开始写而不是追加在旧内容后面."""
        routes.add("/ignore", b"abcdefghij").ignore_range("/ignore")
        dest = tmp_path / "ignore.bin"
        dest.with_name("ignore.bin.part").write_bytes(b"XXXXX")
        client = make_client(local_server)
        client.stream_to(local_server.url("/ignore"), dest, endpoint="local")
        assert dest.read_bytes() == b"abcdefghij"

    def test_416_restarts_download(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """服务端回 416 时丢掉 .part 重新下, 最终内容正确."""
        routes.add("/y", b"y" * 100)
        dest = tmp_path / "y.bin"
        dest.with_name("y.bin.part").write_bytes(b"x" * 500)
        client = make_client(local_server, retries=1, sleep=lambda _s: None)
        client.stream_to(local_server.url("/y"), dest, endpoint="local")
        assert dest.read_bytes() == b"y" * 100
        assert not (tmp_path / "y.bin.part").exists()

    def test_part_moved_away_by_a_twin_is_not_an_error(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """⭐ ``.part`` 在 rename 之前被另一个线程搬走时不算失败.

        复现的是实测里那个 ``FileNotFoundError``: 两个线程抢同一个 ``dest``, 两边
        都下完了, 先到的把 ``.part`` rename 成 ``dest``, 后到的再 rename 就没有源
        了。那时 ``dest`` 已经是结果本身, 应该照常返回, 而不是把整批带崩。

        这里用「下完就把 ``.part`` 搬成 ``dest``」的客户端模拟先到的那个线程 ——
        真的开两个线程抢同一路径是竞态, 测不稳。
        """

        class Racer(HttpClient):
            def _download_once(self, url: str, part: Path, ep: Endpoint, *, resume: bool) -> None:
                super()._download_once(url, part, ep, resume=resume)
                part.replace(part.with_name(part.name.removesuffix(".part")))

        routes.add("/race", BIG_BODY)
        client = Racer(
            {
                "local": Endpoint("local", local_server.base_url, max_in_flight=1),
            }
        )
        dest = tmp_path / "race.bin"
        assert client.stream_to(local_server.url("/race"), dest, endpoint="local") == dest
        assert dest.read_bytes() == BIG_BODY
        assert not (tmp_path / "race.bin.part").exists()

    def test_non_416_error_mid_download_is_raised(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """下载途中遇到 416 以外的错误照旧冒泡, 不丢 .part."""
        routes.add("/gone", b"z" * 100).fail("/gone", [404])
        dest = tmp_path / "gone.bin"
        client = make_client(local_server, retries=0)
        with pytest.raises(NotFound):
            client.stream_to(local_server.url("/gone"), dest, endpoint="local")
        assert not dest.exists()

    def test_resume_matches_source_md5(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """续传后的文件 MD5 与完整下载一致."""
        payload = bytes(range(256)) * 1000
        routes.add("/md5", payload)
        dest = tmp_path / "md5.bin"
        dest.with_name("md5.bin.part").write_bytes(payload[:12345])
        client = make_client(local_server)
        client.stream_to(local_server.url("/md5"), dest, endpoint="local")
        assert hashlib.md5(dest.read_bytes()).hexdigest() == hashlib.md5(payload).hexdigest()  # noqa: S324

    def test_truncated_body_is_transient(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """服务端声明的大小与实际发完的不符时抛 TransientError."""
        routes.add("/t", b"x" * 5000).send_half("/t")
        client = make_client(local_server, retries=0)
        dest = tmp_path / "t.bin"
        with pytest.raises(TransientError, match="truncated body"):
            client.stream_to(local_server.url("/t"), dest, endpoint="local")
        assert not dest.exists()

    def test_retry_resumes_after_transient(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """首次响应被截断时重试会从断点续上, 而不是从头重下."""
        payload = b"z" * 40_000
        routes.add("/resume", payload).send_half("/resume")
        client = make_client(local_server, retries=1, sleep=lambda _s: None)
        dest = tmp_path / "resume.bin"
        dest.with_name("resume.bin.part").write_bytes(payload[:10_000])
        routes.truncated.clear()
        client.stream_to(local_server.url("/resume"), dest, endpoint="local")
        assert dest.read_bytes() == payload


class TestStreamLines:
    """按行流式读取."""

    def test_reads_all_lines(self, routes: Routes, local_server: LocalServer) -> None:
        """不带 limit 时读完所有行, 行尾换行被剥掉."""
        routes.add("/lines", b"a\nb\nc\n")
        client = make_client(local_server)
        got = list(client.stream_lines(local_server.url("/lines"), endpoint="local"))
        assert got == ["a", "b", "c"]

    def test_limit_disconnects_early(self, routes: Routes, local_server: LocalServer) -> None:
        """limit=N 时只读 N 行就断开, 不把整个响应体读完."""
        body = b"".join(b"line-%07d\n" % i for i in range(200_000))
        routes.add("/huge", body)
        client = make_client(local_server, max_in_flight=1)
        lines = list(client.stream_lines(local_server.url("/huge"), endpoint="local", limit=1000))
        assert len(lines) == 1000
        assert lines[0] == "line-0000000"
        assert lines[-1] == "line-0000999"
        assert local_server.tracker.bytes_sent < len(body) // 2

    def test_limit_zero_reads_nothing(self, routes: Routes, local_server: LocalServer) -> None:
        """limit=0 时一行都不读, 且不发请求."""
        routes.add("/x", b"a\nb\n")
        client = make_client(local_server)
        assert list(client.stream_lines(local_server.url("/x"), endpoint="local", limit=0)) == []
        assert local_server.tracker.count() == 0

    def test_strips_crlf(self, routes: Routes, local_server: LocalServer) -> None:
        """CRLF 行尾被剥掉."""
        routes.add("/crlf", b"a\r\nb\r\n")
        client = make_client(local_server)
        got = list(client.stream_lines(local_server.url("/crlf"), endpoint="local"))
        assert got == ["a", "b"]

    def test_line_without_trailing_newline(self, routes: Routes, local_server: LocalServer) -> None:
        """最后一行没有换行符时原样产出."""
        routes.add("/nonl", b"a\nb")
        client = make_client(local_server)
        assert list(client.stream_lines(local_server.url("/nonl"), endpoint="local")) == ["a", "b"]

    def test_releases_slot_on_early_exit(self, routes: Routes, local_server: LocalServer) -> None:
        """提前断开后并发槽位被归还, 下一次请求不会卡死."""
        routes.add("/many", b"".join(b"%d\n" % i for i in range(1000)))
        client = make_client(local_server, max_in_flight=1)
        url = local_server.url("/many")
        list(client.stream_lines(url, endpoint="local", limit=1))
        assert list(client.stream_lines(url, endpoint="local", limit=1)) == ["0"]


class TestOpenStream:
    """原始字节流."""

    def test_yields_raw_bytes(self, routes: Routes, local_server: LocalServer) -> None:
        """open_stream 交出未解析的原始响应对象."""
        routes.add("/raw", b"raw-bytes")
        client = make_client(local_server)
        with client.open_stream(local_server.url("/raw"), endpoint="local") as resp:
            assert resp.read() == b"raw-bytes"

    def test_gzip_roundtrip(self, routes: Routes, local_server: LocalServer) -> None:
        """用 open_stream + gzip.GzipFile 能解压 (net.py 不懂格式)."""
        payload = b"col1,col2\n1,2\n" * 10
        routes.add("/f.csv.gz", gzip.compress(payload, mtime=0))
        client = make_client(local_server)
        with client.open_stream(local_server.url("/f.csv.gz"), endpoint="local") as resp:
            reader = gzip.GzipFile(fileobj=resp)
            assert reader.read() == payload

    def test_releases_slot_after_context(self, routes: Routes, local_server: LocalServer) -> None:
        """退出上下文后槽位归还."""
        routes.add("/raw", b"x")
        client = make_client(local_server, max_in_flight=1)
        url = local_server.url("/raw")
        for _ in range(3):
            with client.open_stream(url, endpoint="local") as resp:
                resp.read()


class TestHead:
    """探测对象."""

    def test_head_existing(self, routes: Routes, local_server: LocalServer) -> None:
        """存在的对象返回大小与 Last-Modified."""
        routes.add("/h", SMALL_BODY)
        client = make_client(local_server)
        info = client.head(local_server.url("/h"), endpoint="local")
        assert info.exists is True
        assert info.size == len(SMALL_BODY)
        assert info.accept_ranges is True
        assert info.last_modified is not None
        assert info.last_modified.tzinfo is not None

    def test_head_missing(self, local_server: LocalServer) -> None:
        """不存在的对象返回 exists=False 而不抛异常."""
        client = make_client(local_server)
        info = client.head(local_server.url("/nope"), endpoint="local")
        assert info.exists is False
        assert info.size is None

    def test_head_without_content_length(self, routes: Routes, local_server: LocalServer) -> None:
        """响应没有 Content-Length 时 size 为 None, 不崩."""
        routes.add("/nolength", SMALL_BODY).omit_content_length("/nolength")
        client = make_client(local_server)
        info = client.head(local_server.url("/nolength"), endpoint="local")
        assert info.exists is True
        assert info.size is None

    def test_head_unparsable_last_modified(self, routes: Routes, local_server: LocalServer) -> None:
        """Last-Modified 不可解析时给出 None, 不抛异常."""
        routes.add("/weird", SMALL_BODY).with_weird_last_modified("/weird", "not a date at all")
        client = make_client(local_server)
        info = client.head(local_server.url("/weird"), endpoint="local")
        assert info.last_modified is None

    def test_head_without_last_modified(self, routes: Routes, local_server: LocalServer) -> None:
        """完全没有 Last-Modified 头时给出 None."""
        routes.add("/nolm", SMALL_BODY).with_weird_last_modified("/nolm", "")
        client = make_client(local_server)
        info = client.head(local_server.url("/nolm"), endpoint="local")
        assert info.last_modified is None


class TestFakeHttpClient:
    """HttpClient 可被替换成假实现, 上层 service 的测试不打网络."""

    def test_layer_can_use_a_fake(self, routes: Routes, local_server: LocalServer) -> None:
        """只要方法形状一致, 调用方无需知道背后是真网络还是假的."""
        routes.add("/a", b"real")

        class Fake:
            def get_bytes(self, url: str, *, endpoint: str) -> bytes:  # noqa: ARG002
                return b"fake"

        def load(http: HttpClient, url: str) -> bytes:
            return http.get_bytes(url, endpoint="local")

        assert load(cast("HttpClient", Fake()), "u") == b"fake"
        assert load(make_client(local_server), local_server.url("/a")) == b"real"


class TestHttpDateParsing:
    """HTTP 日期解析 (仅用于 Last-Modified / Retry-After)."""

    def test_parses_rfc1123(self) -> None:
        """标准 HTTP 日期带时区."""
        got = _parse_http_date("Tue, 01 Sep 2026 03:55:00 GMT")
        assert got == datetime(2026, 9, 1, 3, 55, tzinfo=UTC)

    def test_naive_date_is_assumed_utc(self) -> None:
        """没有时区的日期按 UTC 处理, 不产生 naive datetime."""
        got = _parse_http_date("Tue, 01 Sep 2026 03:55:00")
        assert got is not None
        assert got.tzinfo is UTC

    def test_absent_value(self) -> None:
        """None 与空串都返回 None."""
        assert _parse_http_date(None) is None
        assert _parse_http_date("") is None

    def test_garbage_returns_none(self) -> None:
        """不可解析的取值返回 None, 不抛异常."""
        assert _parse_http_date("not a date at all") is None


class TestSlotAccounting:
    """并发槽位在各种失败路径上都要归还."""

    def test_slot_released_on_404(self, local_server: LocalServer) -> None:
        """404 之后槽位归还, 不卡死后续请求."""
        client = make_client(local_server, max_in_flight=1, retries=0)
        with pytest.raises(NotFound):
            client.get_bytes(local_server.url(MISSING), endpoint="local")
        assert local_server.tracker.count() == 1
        assert client._sems["local"].acquire(timeout=2)  # noqa: SLF001
        client._sems["local"].release()  # noqa: SLF001
