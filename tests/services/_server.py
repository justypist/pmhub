"""测试用本地 HTTP 服务端.

用标准库 ``http.server`` 起一个**真实**的 HTTP 服务端 —— 并发上限、限速、Range
断点这些传输层行为, 打桩替换掉 socket 就测不到了, 只有真连接才测得出。

服务端记录每次请求的到达/结束时刻与已发送字节数, 供测试断言
「同时在飞数」「提前断开时实际只发了多少字节」。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterator

RANGE_PREFIX = "bytes="
DEFAULT_CHUNK = 1 << 16
DEFAULT_LAST_MODIFIED = "Tue, 01 Sep 2026 03:55:00 GMT"
PARTIAL_STATUS = 206
NOT_FOUND_STATUS = 404
RANGE_NOT_SATISFIABLE = 416
_EMPTY_BODY_STATUS = frozenset({204, 304})


@dataclass
class Failure:
    """注入的故障响应."""

    status: int
    retry_after: str | None = None
    body: bytes | None = None


@dataclass
class RequestLog:
    """一次请求的观测记录."""

    path: str
    method: str
    range_header: str | None
    started: float
    finished: float | None = None
    bytes_sent: int = 0
    status: int = 0


class Routes:
    """服务端的路由表: 路径 -> 字节内容, 以及可选的故障注入."""

    def __init__(self, bodies: dict[str, bytes] | None = None) -> None:
        """可用一个字典初始化."""
        self.bodies: dict[str, bytes] = dict(bodies or {})
        self.failures: dict[str, list[Failure]] = {}
        self.truncated: set[str] = set()
        self.ignores_range: set[str] = set()
        self.no_length: set[str] = set()
        self.last_modified: dict[str, str] = {}
        self._served: dict[str, int] = {}
        self._lock = threading.Lock()

    def add(self, path: str, body: bytes) -> Routes:
        """注册一个路径的内容, 返回自身以便链式调用."""
        self.bodies[path] = body
        return self

    def fail(
        self,
        path: str,
        statuses: list[int],
        *,
        retry_after: str | None = None,
        body: bytes | None = None,
    ) -> Routes:
        """让该路径按顺序先返回这些状态码, 用完之后走正常响应."""
        self.failures[path] = [
            Failure(status=s, retry_after=retry_after, body=body) for s in statuses
        ]
        return self

    def send_half(self, path: str) -> Routes:
        """让该路径只发声明大小的一半就断开 (模拟被截断的响应)."""
        self.truncated.add(path)
        return self

    def ignore_range(self, path: str) -> Routes:
        """让该路径忽略 Range 直接回 200 全量 (模拟不支持断点的服务端)."""
        self.ignores_range.add(path)
        return self

    def omit_content_length(self, path: str) -> Routes:
        """让该路径不声明 Content-Length (chunked 响应)."""
        self.no_length.add(path)
        return self

    def with_weird_last_modified(self, path: str, value: str) -> Routes:
        """覆盖该路径的 Last-Modified 响应头 (用于测不可解析的取值)."""
        self.last_modified[path] = value
        return self

    def next_failure(self, path: str) -> Failure | None:
        """取该路径的下一个注入故障, 用尽后返回 None."""
        with self._lock:
            queue = self.failures.get(path)
            if not queue:
                return None
            index = self._served.get(path, 0)
            if index >= len(queue):
                return None
            self._served[path] = index + 1
            return queue[index]


class Tracker:
    """记录请求日志、同时在飞数与已发送字节数."""

    def __init__(self) -> None:
        """初始化空日志."""
        self._lock = threading.Lock()
        self.entries: list[RequestLog] = []
        self._in_flight = 0
        self.max_in_flight = 0

    def begin(self, path: str, method: str, range_header: str | None) -> RequestLog:
        """登记一次请求的开始."""
        entry = RequestLog(
            path=path, method=method, range_header=range_header, started=time.monotonic()
        )
        with self._lock:
            self.entries.append(entry)
            self._in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self._in_flight)
        return entry

    def end(self, entry: RequestLog, bytes_sent: int, status: int) -> None:
        """登记一次请求的结束."""
        with self._lock:
            entry.finished = time.monotonic()
            entry.bytes_sent = bytes_sent
            entry.status = status
            self._in_flight -= 1

    @property
    def bytes_sent(self) -> int:
        """所有请求已发送的字节总数."""
        with self._lock:
            return sum(e.bytes_sent for e in self.entries)

    def count(self, path: str | None = None) -> int:
        """请求次数, 可按路径过滤."""
        with self._lock:
            return sum(1 for e in self.entries if path is None or e.path == path)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "pmhub-test"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """静音默认的 stderr 日志."""

    @property
    def _routes(self) -> Routes:
        server = cast("_Server", self.server)
        return server.routes

    @property
    def _tracker(self) -> Tracker:
        server = cast("_Server", self.server)
        return server.tracker

    def _response_delay(self) -> float:
        server = cast("_Server", self.server)
        return server.response_delay

    def _chunk_size(self) -> int:
        server = cast("_Server", self.server)
        return server.chunk_size

    def do_HEAD(self) -> None:
        """探测对象是否存在与大小."""
        entry = self._tracker.begin(self.path, self.command, None)
        body = self._routes.bodies.get(self.path)
        if body is None:
            self.send_error(NOT_FOUND_STATUS)
            self._tracker.end(entry, 0, NOT_FOUND_STATUS)
            return
        self.send_response(200)
        if self.path not in self._routes.no_length:
            self.send_header("Content-Length", str(len(body)))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Accept-Ranges", "bytes")
        stamp = self._routes.last_modified.get(self.path, DEFAULT_LAST_MODIFIED)
        if stamp:
            self.send_header("Last-Modified", stamp)
        self.end_headers()
        self._tracker.end(entry, 0, 200)

    def do_GET(self) -> None:
        """返回内容, 支持 Range 与故障注入."""
        tracker = self._tracker
        routes = self._routes
        entry = tracker.begin(self.path, self.command, self.headers.get("Range"))
        failure = routes.next_failure(self.path)
        if failure is not None:
            self._send_failure(entry, failure)
            return
        body = routes.bodies.get(self.path)
        delay = self._response_delay()
        if delay:
            time.sleep(delay)
        if body is None:
            self.send_error(NOT_FOUND_STATUS)
            tracker.end(entry, 0, NOT_FOUND_STATUS)
            return
        self._send_body(entry, body)

    def _send_failure(self, entry: RequestLog, failure: Failure) -> None:
        if failure.body is not None:
            body = failure.body
        elif failure.status in _EMPTY_BODY_STATUS:
            body = b""
        else:
            body = b"injected failure"
        self.send_response(failure.status)
        if failure.retry_after is not None:
            self.send_header("Retry-After", failure.retry_after)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)
        self._tracker.end(entry, len(body), failure.status)

    def _range_start(self) -> tuple[int, bool]:
        if self.path in self._routes.ignores_range:
            return 0, False
        raw = self.headers.get("Range")
        if not raw or not raw.startswith(RANGE_PREFIX):
            return 0, False
        spec = raw[len(RANGE_PREFIX) :].split("-", 1)[0]
        return (int(spec), True) if spec.isdigit() else (0, False)

    def _send_body(self, entry: RequestLog, body: bytes) -> None:
        start, partial = self._range_start()
        if partial and start >= len(body):
            self.send_response(RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Length", "0")
            self.end_headers()
            self._tracker.end(entry, 0, RANGE_NOT_SATISFIABLE)
            return
        chunk = body[start:]
        self.send_response(PARTIAL_STATUS if partial else 200)
        if self.path not in self._routes.no_length:
            self.send_header("Content-Length", str(len(chunk)))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
        self.end_headers()
        sent = self._write_chunked(chunk, truncate=self.path in self._routes.truncated)
        if self.path in self._routes.truncated:
            self.close_connection = True
        self._tracker.end(entry, sent, PARTIAL_STATUS if partial else 200)

    def _write_chunked(self, chunk: bytes, *, truncate: bool) -> int:
        step = self._chunk_size()
        limit = len(chunk) // 2 if truncate else len(chunk)
        sent = 0
        try:
            while sent < limit:
                block = chunk[sent : min(sent + step, limit)]
                self.wfile.write(block)
                self.wfile.flush()
                sent += len(block)
        except BrokenPipeError, ConnectionResetError:
            pass
        return sent


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        routes: Routes,
        tracker: Tracker,
        *,
        chunk_size: int,
        response_delay: float,
    ) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.routes = routes
        self.tracker = tracker
        self.chunk_size = chunk_size
        self.response_delay = response_delay


class LocalServer:
    """测试用的本地 HTTP 服务端."""

    tracker: Tracker

    def __init__(
        self,
        routes: Routes,
        *,
        chunk_size: int = DEFAULT_CHUNK,
        response_delay: float = 0.0,
    ) -> None:
        """启动后台线程监听随机端口."""
        self.tracker = Tracker()
        self._server = _Server(
            routes, self.tracker, chunk_size=chunk_size, response_delay=response_delay
        )
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        """服务端根地址."""
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def url(self, path: str) -> str:
        """拼出某个路径的绝对 URL."""
        return self.base_url + path

    def close(self) -> None:
        """关闭服务端并等待线程退出."""
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> LocalServer:  # noqa: PYI034  (返回类型写成自身, 便于注解)
        """支持 with 语法."""
        return self

    def __exit__(self, *exc: object) -> None:
        """退出时关闭."""
        self.close()


def serve(
    routes: Routes,
    *,
    chunk_size: int = DEFAULT_CHUNK,
    response_delay: float = 0.0,
) -> Iterator[LocalServer]:
    """给 pytest fixture 用的上下文管理器."""
    server = LocalServer(routes, chunk_size=chunk_size, response_delay=response_delay)
    try:
        yield server
    finally:
        server.close()
