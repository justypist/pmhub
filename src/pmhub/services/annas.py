"""Anna's Archive: 全量种子清单, 按组过滤, 种子内号段索引.

清单是单个 JSON (~20 MB, 25,497 条), 每条含 magnet link 与 infohash ——
**拿 infohash 不需要下载种子**。但种子内部的记录号段仍要从种子里解。

⚠️ **实测推翻的假设** (2026-09-26): ``scihub`` 组的 909 个种子内部**不是 DOI**,
是 ``libgen.scimag<start>-<end>.zip`` 这类 **Libgen scimag 记录号**分段的压缩包
(见 [scihub](scihub.md))。所以 ``iter_group_shards`` 产出号段, 不产出 DOI。

**不做 P2P 传输** —— 只下 ``.torrent`` (几十 KB 级), 不下 1.1 PB 内容。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pmhub.services import bencode, scihub
from pmhub.services.net import FetchError, TransientError

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

LISTING_PATH = "/dyn/torrents.json"
LISTING_ENDPOINT = "annas-list"
TORRENT_ENDPOINT = "annas-torrent"

# 实测 2026-09-26: 909 条, 全部 ``sm_<start>-<end>.torrent``, 全在 ``external`` 顶层组
SCI_HUB_GROUP = "scihub"
# 其余 24,588 条是图书 / 漫画 / 杂志, 与文献 ID 图谱关系弱 (多数没有 DOI)
_REFERENCE_GROUPS = ("scihub",)


@dataclass(frozen=True, slots=True)
class TorrentEntry:
    """``torrents.json`` 的一条 (实测 20 个字段, 这里保留全部).

    字段名与源保持一致 (源的 ``btih`` 就叫 ``btih``)。
    """

    url: str
    top_level_group_name: str
    group_name: str
    display_name: str
    added_to_torrents_list_at: str
    is_metadata: bool
    btih: str
    magnet_link: str
    torrent_size: int
    num_files: int
    data_size: int
    aa_currently_seeding: bool
    obsolete: bool
    embargo: bool
    seeders: int
    leechers: int
    completed: int
    stats_scraped_at: str
    partially_broken: bool
    random: str


@dataclass(frozen=True, slots=True)
class GroupStats:
    """按 ``group_name`` 聚合的统计."""

    group_name: str
    count: int
    total_data_size: int
    total_torrent_size: int
    total_num_files: int
    seeders: int


def fetch_listing(http: HttpTransport, *, endpoint: str = LISTING_ENDPOINT) -> bytes:
    """取全量清单 (约 20 MB)."""
    return http.get_bytes(LISTING_PATH, endpoint=endpoint)


def parse_listing(data: bytes) -> tuple[TorrentEntry, ...]:
    """解析清单.

    Args:
        data: ``torrents.json`` 的原始字节.

    Returns:
        全部条目, 保持源顺序.

    Raises:
        FetchError: 响应体不是 JSON 数组, 或缺少必要字段.
    """
    try:
        payload = json.loads(data)
    except json.JSONDecodeError as exc:
        msg = "listing is not JSON"
        raise FetchError(msg, url=LISTING_PATH, body=data[:256]) from exc
    if not isinstance(payload, list):
        msg = "listing is not a list"
        raise FetchError(msg, url=LISTING_PATH, body=data[:256])
    entries: list[TorrentEntry] = []
    for index, item in enumerate(payload):
        entry = _entry(item, index)
        if entry is not None:
            entries.append(entry)
    if not entries:
        msg = "listing has no usable entries"
        raise FetchError(msg, url=LISTING_PATH, body=data[:256])
    return tuple(entries)


def group_stats(entries: Sequence[TorrentEntry]) -> tuple[GroupStats, ...]:
    """按组聚合, 组名升序 (结果确定性)."""
    buckets: dict[str, list[TorrentEntry]] = {}
    for entry in entries:
        buckets.setdefault(entry.group_name, []).append(entry)
    return tuple(
        GroupStats(
            group_name=name,
            count=len(group),
            total_data_size=sum(e.data_size for e in group),
            total_torrent_size=sum(e.torrent_size for e in group),
            total_num_files=sum(e.num_files for e in group),
            seeders=sum(e.seeders for e in group),
        )
        for name, group in sorted(buckets.items())
    )


def filter_group(entries: Sequence[TorrentEntry], group: str) -> tuple[TorrentEntry, ...]:
    """按 ``group_name`` 过滤, 保持入参顺序."""
    return tuple(entry for entry in entries if entry.group_name == group)


def reference_entries(entries: Sequence[TorrentEntry]) -> tuple[TorrentEntry, ...]:
    """一期关注的组 (实测只有 ``scihub`` 与文献 ID 图谱对得上).

    其余 24,588 条是图书 / 漫画 / 杂志 —— 只统计不解析, 下载 2 万多个种子、
    解析 384 TB 图书的文件列表性价比极低。
    """
    return tuple(entry for entry in entries if entry.group_name in _REFERENCE_GROUPS)


def fetch_torrent(
    http: HttpTransport,
    entry: TorrentEntry,
    *,
    endpoint: str = TORRENT_ENDPOINT,
) -> bytes:
    """下载种子原始字节.

    ⚠️ 用清单里的 ``url`` (绝对 URL, 指向 ``annas-archive.gd/dyn/small_file/...``),
    不走端点 base —— 清单给的就是完整地址。
    """
    return http.get_bytes(entry.url, endpoint=endpoint)


def parse_torrent_bytes(data: bytes, *, entry: TorrentEntry | None = None) -> scihub.Shard:
    """解析种子字节, 复用 [scihub](scihub.md) 的号段解析.

    AA 的 scihub 组种子与 Sci-Hub 自己的分片**同名同内容** (实测 ``btih`` 一致),
    所以解析逻辑共用一份。
    """
    if not bencode.is_bencode_prefix(data):
        msg = "torrent bytes are not bencode (likely an error page)"
        raise TransientError(msg, url=entry.url if entry else LISTING_PATH)
    return scihub.parse_shard(data)


def iter_group_shards(
    http: HttpTransport,
    entries: Sequence[TorrentEntry],
    *,
    limit: int | None = None,
    endpoint: str = TORRENT_ENDPOINT,
) -> Iterator[tuple[TorrentEntry, scihub.Shard]]:
    """下载种子并解析号段, 产出 (条目, 分片) 对.

    Args:
        http: 传输层客户端.
        entries: 待处理的条目 (通常来自 :func:`filter_group`).
        limit: 最多处理多少个.
        endpoint: 下载种子用的端点名.

    Yields:
        逐条 ``(TorrentEntry, Shard)``.
    """
    if limit is not None and limit <= 0:
        return
    for count, entry in enumerate(entries, start=1):
        raw = fetch_torrent(http, entry, endpoint=endpoint)
        yield (entry, parse_torrent_bytes(raw, entry=entry))
        if limit is not None and count >= limit:
            return


def _entry(item: object, index: int) -> TorrentEntry | None:
    """把清单里的一条转成 :class:`TorrentEntry`; 缺必要字符串则跳过."""
    if not isinstance(item, dict):
        logger.debug("skipping non-dict entry at %d", index)
        return None
    url = item.get("url")
    btih = item.get("btih")
    group = item.get("group_name")
    if not isinstance(url, str) or not url:
        logger.debug("skipping entry %d without url", index)
        return None
    if not isinstance(btih, str) or not btih:
        logger.debug("skipping entry %d without btih", index)
        return None
    if not isinstance(group, str) or not group:
        logger.debug("skipping entry %d without group_name", index)
        return None
    return TorrentEntry(
        url=url,
        top_level_group_name=_text(item.get("top_level_group_name")),
        group_name=group,
        display_name=_text(item.get("display_name")),
        added_to_torrents_list_at=_text(item.get("added_to_torrents_list_at")),
        is_metadata=_flag(item.get("is_metadata")),
        btih=btih,
        magnet_link=_text(item.get("magnet_link")),
        torrent_size=_int(item.get("torrent_size")),
        num_files=_int(item.get("num_files")),
        data_size=_int(item.get("data_size")),
        aa_currently_seeding=_flag(item.get("aa_currently_seeding")),
        obsolete=_flag(item.get("obsolete")),
        embargo=_flag(item.get("embargo")),
        seeders=_int(item.get("seeders")),
        leechers=_int(item.get("leechers")),
        completed=_int(item.get("completed")),
        stats_scraped_at=_text(item.get("stats_scraped_at")),
        partially_broken=_flag(item.get("partially_broken")),
        random=_text(item.get("random")),
    )


def _text(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _int(raw: object) -> int:
    return raw if isinstance(raw, int) else 0


def _flag(raw: object) -> bool:
    return raw if isinstance(raw, bool) else False
