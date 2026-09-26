"""Sci-Hub: ``/scimag/`` 分片清单与种子内的号段索引.

⚠️ **实测推翻了两处任务文档的假设** (2026-09-26, 见 tasks/phase-2/01-scihub.md):

1. ``/scimag/`` **不是 HTML 目录页, 是 JSON 清单** (``Content-Type: application/json``,
   876 条 ``{name, type, mtime, size}``)。所以本模块用 ``json`` 解析,
   不需要 ``html.parser``。
2. **种子内部没有 DOI**。实测 ``sm_00000000-00099999.torrent`` 的 100 个文件是
   ``libgen.scimag00000000-00000999.zip`` 这种**按 Libgen scimag 记录号分段**的压缩包,
   号是 Libgen 的内部记录号, **不是 DOI 的数字部分**。所以「从种子抽 DOI」不成立 ——
   本模块给出的是**号段覆盖** (哪些 scimag 记录号在哪些种子里), DOI 的映射需要
   Libgen 侧的 scimag 元数据 (AA 的 ``scihub___dois-2022-02-12.7z``, 本机无法解压)。

**不做 P2P 传输** —— 只下 ``.torrent`` (几十 KB 级), 不下 94 TB 内容。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

from pmhub.services import bencode
from pmhub.services.net import FetchError, TransientError

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

# 实测 2026-09-26: .ee / .wf 返回 200 但内容是「如何找 DOI」的说明页;
# .st 与 .ru 返回 JSON 清单; .se 连不上。所以域名可用性只能靠**清单能否解析**判断。
KNOWN_MIRRORS: tuple[str, ...] = (
    "https://sci-hub.ee",
    "https://sci-hub.wf",
    "https://sci-hub.ru",
    "https://sci-hub.st",
    "https://sci-hub.hkvisa.net",
    "https://sci-hub.se",
)

LISTING_PATH = "/scimag/"
ENDPOINT = "scihub"

# 'sm_00000000-00099999.torrent' -> (0, 99999)
_SHARD_NAME = re.compile(r"^sm_(\d+)-(\d+)\.torrent$")
# 'libgen.scimag00000000-00000999.zip' -> (0, 999)
_SEGMENT_NAME = re.compile(r"^libgen\.scimag(\d+)-(\d+)\.zip$")
MAX_MIRROR_PROBES = len(KNOWN_MIRRORS)


class SciHubError(FetchError):
    """清单或种子不符合预期形状 (站点改版 / 被网关拦截)."""


@dataclass(frozen=True, slots=True)
class TorrentRef:
    """清单里的一个种子引用."""

    filename: str
    mtime: datetime
    size: int
    start: int
    end: int

    @property
    def path(self) -> str:
        """端点上的路径 (以 ``/`` 开头)."""
        return f"{LISTING_PATH}{self.filename}"

    @property
    def index_range(self) -> tuple[int, int]:
        """文件名给出的记录号段 (闭区间)."""
        return (self.start, self.end)


@dataclass(frozen=True, slots=True)
class Segment:
    """种子内一个 zip 覆盖的记录号段."""

    path: str
    start: int
    end: int
    length: int


@dataclass(frozen=True, slots=True)
class Shard:
    """一个分片解析后的结果.

    实测 ``files`` 里的名字全是 ``libgen.scimag<start>-<end>.zip``, 所以这里叫
    ``segments`` 而不是 ``dois`` —— 它给的是**记录号覆盖**, 不是 DOI。
    """

    ref: TorrentRef | None
    info_hash: bytes
    segments: tuple[Segment, ...]

    @property
    def btih(self) -> str:
        """40 字符小写十六进制 infohash."""
        return self.info_hash.hex()

    @property
    def total_size(self) -> int:
        """种子内全部内容的总字节数."""
        return sum(segment.length for segment in self.segments)


def probe_mirrors(
    http: HttpTransport,
    *,
    mirrors: Sequence[str] = KNOWN_MIRRORS,
    endpoint: str = ENDPOINT,
) -> tuple[str, ...]:
    """探测可用镜像, 返回**清单可解析**的 base URL.

    判据不是 HTTP 200 —— 实测 ``sci-hub.ee`` / ``sci-hub.wf`` 返回 200
    和一张「如何找 DOI」的说明页。只有能解析出分片的镜像才算可用。

    Args:
        http: 传输层客户端.
        mirrors: 待探测的 base URL 列表.
        endpoint: 端点名 (策略: 低速 + 长退避, 反爬目的).

    Returns:
        可用的 base URL, 保持入参顺序; 全部不可用时为空元组.
    """
    usable: list[str] = []
    for base in mirrors:
        try:
            list_torrents(http, base=base, endpoint=endpoint)
        except FetchError as exc:
            logger.warning("%s: listing unavailable (%s)", base, exc)
            continue
        usable.append(base)
    return tuple(usable)


def list_torrents(
    http: HttpTransport,
    *,
    base: str | None = None,
    endpoint: str = ENDPOINT,
) -> tuple[TorrentRef, ...]:
    """解析 ``/scimag/`` 清单.

    Args:
        http: 传输层客户端.
        base: 镜像 base URL; ``None`` 表示用端点的 ``base_url``.
        endpoint: 端点名.

    Returns:
        清单里的全部种子引用, 按入参顺序 (实测是记录号升序).

    Raises:
        SciHubError: 响应体不是 JSON, 或不是分片清单的形状.
    """
    url = LISTING_PATH if base is None else base + LISTING_PATH
    raw = http.get_bytes(url, endpoint=endpoint)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        msg = "listing is not JSON (mirror serves an HTML page instead)"
        raise SciHubError(msg, url=url, body=raw[:256]) from exc
    if not isinstance(payload, list):
        msg = "listing is not a list"
        raise SciHubError(msg, url=url, body=raw[:256])
    refs = [ref for entry in payload if (ref := _torrent_ref(entry)) is not None]
    if not refs:
        msg = "listing has no shard entries"
        raise SciHubError(msg, url=url, body=raw[:256])
    return tuple(refs)


def fetch_torrent(
    http: HttpTransport,
    ref: TorrentRef,
    *,
    endpoint: str = ENDPOINT,
) -> bytes:
    """下载种子原始字节 (约 20~290 KB).

    调用方负责把它存进 ``blob`` 表 —— 本模块不写磁盘。
    """
    return http.get_bytes(ref.path, endpoint=endpoint)


def parse_shard(data: bytes, *, ref: TorrentRef | None = None) -> Shard:
    """解析种子, 取出内部 zip 的号段覆盖.

    Args:
        data: 种子原始字节.
        ref: 对应的清单条目 (可选, 便于上层关联).

    Returns:
        含 infohash 与号段的 :class:`Shard`.

    Raises:
        TransientError: 字节流不像 bencode (多半是网关返回的错误页).
        SciHubError: 是 bencode 但不是种子, 或种子内没有号段形状的文件.
    """
    if not bencode.is_bencode_prefix(data):
        msg = "torrent bytes are not bencode (likely an error page)"
        raise TransientError(msg, url=ref.path if ref else LISTING_PATH)
    try:
        torrent = bencode.parse_torrent(data)
    except bencode.TorrentError as exc:
        msg = f"cannot parse torrent: {exc}"
        raise SciHubError(msg, url=ref.path if ref else LISTING_PATH) from exc
    segments = tuple(
        segment
        for entry in torrent.files
        if (segment := _segment(entry.name, entry.length)) is not None
    )
    if not segments:
        msg = "torrent has no libgen.scimag segments"
        raise SciHubError(msg, url=ref.path if ref else LISTING_PATH)
    return Shard(ref=ref, info_hash=torrent.info_hash, segments=segments)


def iter_shards(
    http: HttpTransport,
    *,
    refs: Sequence[TorrentRef] | None = None,
    base: str | None = None,
    limit: int | None = None,
    endpoint: str = ENDPOINT,
) -> Iterator[Shard]:
    """遍历分片, 逐个下载并解析.

    Args:
        http: 传输层客户端.
        refs: 要处理的分片; ``None`` 表示先拉清单再全量遍历.
        base: 拉清单用的镜像 base URL.
        limit: 最多处理多少个分片.
        endpoint: 端点名.

    Yields:
        逐个 :class:`Shard`.
    """
    if limit is not None and limit <= 0:
        return
    todo = refs if refs is not None else list_torrents(http, base=base, endpoint=endpoint)
    for count, ref in enumerate(todo, start=1):
        yield parse_shard(fetch_torrent(http, ref, endpoint=endpoint), ref=ref)
        if limit is not None and count >= limit:
            return


def _torrent_ref(entry: object) -> TorrentRef | None:
    """把清单里的一条转成 :class:`TorrentRef`; 形状不对返回 ``None``."""
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    if not isinstance(name, str):
        logger.debug("skipping listing entry without a name: %r", entry)
        return None
    parsed = _SHARD_NAME.match(name)
    if parsed is None:
        logger.debug("skipping listing entry %r", name)
        return None
    size = entry.get("size")
    return TorrentRef(
        filename=name,
        mtime=_http_date(entry.get("mtime")),
        size=size if isinstance(size, int) else 0,
        start=int(parsed.group(1)),
        end=int(parsed.group(2)),
    )


def _segment(name: str, length: int) -> Segment | None:
    """文件名匹配号段形状才认; 否则返回 ``None`` (不猜)."""
    parsed = _SEGMENT_NAME.match(name)
    if parsed is None:
        return None
    return Segment(path=name, start=int(parsed.group(1)), end=int(parsed.group(2)), length=length)


def _http_date(raw: object) -> datetime:
    """解析清单里的 ``mtime`` (HTTP 日期); 无法解析时给 Unix 纪元."""
    if not isinstance(raw, str):
        return datetime.fromtimestamp(0, tz=UTC)
    try:
        parsed = parsedate_to_datetime(raw)
    except TypeError, ValueError:
        return datetime.fromtimestamp(0, tz=UTC)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
