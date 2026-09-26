"""Anna's Archive service 的测试.

清单用真实形态的 JSON fixture (实测 20 字段, 含 magnet 与 btih), 种子用手工构造
的最小字节。全部离线。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from tests.conftest import read_fixture, shard_bytes

from pmhub.services.annas import (
    LISTING_ENDPOINT,
    LISTING_PATH,
    SCI_HUB_GROUP,
    GroupStats,
    TorrentEntry,
    fetch_listing,
    fetch_torrent,
    filter_group,
    group_stats,
    iter_group_shards,
    parse_listing,
    parse_torrent_bytes,
    reference_entries,
)
from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient, TransientError
from pmhub.services.scihub import Segment, Shard

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

FIXTURE = "tests/fixtures/annas_torrents.json"
SHARD_NAME = "sm_00000000-00099999.torrent"
SHARD_BTIH = "99663320037082381eab3876cd981c6941c2a656"


def listing_entries() -> list[dict[str, Any]]:
    """fixture 里的原始条目."""
    return json.loads(read_fixture(FIXTURE))


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """构造一个指向本地服务端的客户端."""
    return HttpClient(
        {
            "annas-list": Endpoint("annas-list", server.base_url, max_in_flight=2, retries=retries),
            "annas-torrent": Endpoint(
                "annas-torrent", server.base_url, max_in_flight=2, retries=retries
            ),
        }
    )


class TestListingFixture:
    """fixture 要反映真实形态."""

    def test_has_all_twenty_fields(self) -> None:
        """实测字段是 20 个, fixture 一个不少."""
        entry = listing_entries()[0]
        assert len(entry) == 20
        assert "magnet_link" in entry
        assert "btih" in entry
        assert "stats_scraped_at" in entry

    def test_contains_scihub_group(self) -> None:
        """含 scihub 组条目."""
        groups = {entry["group_name"] for entry in listing_entries()}
        assert SCI_HUB_GROUP in groups


class TestParseListing:
    """清单解析."""

    def test_all_fields_parsed(self) -> None:
        """字段逐一映到 dataclass, 名字与源一致."""
        entries = parse_listing(read_fixture(FIXTURE))
        first = next(entry for entry in entries if entry.display_name == SHARD_NAME)
        assert first.group_name == "scihub"
        assert first.top_level_group_name == "external"
        assert first.btih == SHARD_BTIH
        assert first.magnet_link.startswith("magnet:?xt=urn:btih:" + SHARD_BTIH)
        assert first.num_files == 100
        assert first.data_size == 42781286875
        assert first.torrent_size == 65097
        assert first.is_metadata is False
        assert first.obsolete is False
        assert first.seeders > 0
        assert first.partially_broken is False

    def test_types_are_right(self) -> None:
        """整数 / 布尔 / 字符串各归其位, 没有隐式转换."""
        entry = parse_listing(read_fixture(FIXTURE))[0]
        assert isinstance(entry.torrent_size, int)
        assert isinstance(entry.is_metadata, bool)
        assert isinstance(entry.magnet_link, str)

    def test_order_preserved(self) -> None:
        """顺序与源一致."""
        raw = listing_entries()
        entries = parse_listing(read_fixture(FIXTURE))
        assert [entry.display_name for entry in entries] == [item["display_name"] for item in raw]

    def test_not_json_raises(self) -> None:
        """响应体不是 JSON 时抛 FetchError."""
        with pytest.raises(FetchError, match="not JSON"):
            parse_listing(b"<html>nope</html>")

    def test_not_list_raises(self) -> None:
        """JSON 但不是数组时抛 FetchError."""
        with pytest.raises(FetchError, match="not a list"):
            parse_listing(b'{"torrents": []}')

    def test_empty_listing_raises(self) -> None:
        """数组为空时抛 FetchError, 不静默返回空."""
        with pytest.raises(FetchError, match="no usable entries"):
            parse_listing(b"[]")

    def test_entry_missing_url_is_skipped(self) -> None:
        """缺 url 的条目跳过."""
        payload = [
            {"group_name": "scihub", "btih": "abc"},
            {"url": "https://x/a.torrent", "group_name": "scihub", "btih": "def"},
        ]
        entries = parse_listing(json.dumps(payload).encode())
        assert [entry.btih for entry in entries] == ["def"]

    def test_entry_missing_btih_is_skipped(self) -> None:
        """缺 btih 的条目跳过."""
        payload = [{"url": "https://x/a.torrent", "group_name": "scihub"}]
        with pytest.raises(FetchError, match="no usable entries"):
            parse_listing(json.dumps(payload).encode())

    def test_entry_missing_group_is_skipped(self) -> None:
        """缺 group_name 的条目跳过."""
        payload = [{"url": "https://x/a.torrent", "btih": "def"}]
        with pytest.raises(FetchError, match="no usable entries"):
            parse_listing(json.dumps(payload).encode())

    def test_non_dict_entry_skipped(self) -> None:
        """数组里混进非对象元素时跳过."""
        payload = ["junk", {"url": "u", "group_name": "g", "btih": "b"}]
        assert len(parse_listing(json.dumps(payload).encode())) == 1

    def test_wrong_typed_fields_fall_back(self) -> None:
        """字段类型不对时回退到零值, 不抛错也不抛字段."""
        payload = [
            {
                "url": "https://x/a.torrent",
                "group_name": "scihub",
                "btih": "b",
                "torrent_size": "big",
                "is_metadata": "yes",
                "display_name": 42,
            }
        ]
        entry = parse_listing(json.dumps(payload).encode())[0]
        assert entry.torrent_size == 0
        assert entry.is_metadata is False
        assert entry.display_name == ""

    def test_real_entry_round_trips(self) -> None:
        """真实的 scihub 条目 20 个字段都能落到 dataclass."""
        raw = next(item for item in listing_entries() if item["display_name"] == SHARD_NAME)
        entry = parse_listing(json.dumps([raw]).encode())[0]
        assert entry.added_to_torrents_list_at == raw["added_to_torrents_list_at"]
        assert entry.random == raw["random"]
        assert entry.completed == raw["completed"]
        assert entry.stats_scraped_at == raw["stats_scraped_at"]


class TestGroupStats:
    """分组统计."""

    def test_counts_match_fixture(self) -> None:
        """分组计数与 fixture 吻合, 合计等于总条目数."""
        entries = parse_listing(read_fixture(FIXTURE))
        stats = group_stats(entries)
        assert sum(item.count for item in stats) == len(entries)
        assert all(isinstance(item, GroupStats) for item in stats)

    def test_scihub_count(self) -> None:
        """scihub 组的计数正确."""
        entries = parse_listing(read_fixture(FIXTURE))
        stats = {item.group_name: item for item in group_stats(entries)}
        expected = sum(1 for entry in entries if entry.group_name == SCI_HUB_GROUP)
        assert stats[SCI_HUB_GROUP].count == expected == 8

    def test_sums_are_per_group(self) -> None:
        """容量 / 文件数 / 做种数的合计只算本组."""
        entries = parse_listing(read_fixture(FIXTURE))
        scihub = filter_group(entries, SCI_HUB_GROUP)
        stats = next(item for item in group_stats(entries) if item.group_name == SCI_HUB_GROUP)
        assert stats.total_data_size == sum(entry.data_size for entry in scihub)
        assert stats.total_torrent_size == sum(entry.torrent_size for entry in scihub)
        assert stats.total_num_files == sum(entry.num_files for entry in scihub)
        assert stats.seeders == sum(entry.seeders for entry in scihub)

    def test_group_name_ascending(self) -> None:
        """组名升序, 结果确定."""
        names = [item.group_name for item in group_stats(parse_listing(read_fixture(FIXTURE)))]
        assert names == sorted(names)

    def test_empty_input(self) -> None:
        """空输入给空结果."""
        assert group_stats(()) == ()


class TestFilterGroup:
    """按组过滤."""

    def test_scihub_only(self) -> None:
        """只留 scihub 组."""
        entries = filter_group(parse_listing(read_fixture(FIXTURE)), SCI_HUB_GROUP)
        assert entries
        assert all(entry.group_name == SCI_HUB_GROUP for entry in entries)

    def test_order_preserved(self) -> None:
        """顺序与入参一致."""
        all_entries = parse_listing(read_fixture(FIXTURE))
        filtered = filter_group(all_entries, SCI_HUB_GROUP)
        assert [entry.display_name for entry in filtered] == [
            entry.display_name for entry in all_entries if entry.group_name == SCI_HUB_GROUP
        ]

    def test_unknown_group_is_empty(self) -> None:
        """不存在的组给空元组."""
        assert filter_group(parse_listing(read_fixture(FIXTURE)), "nope") == ()


class TestReferenceEntries:
    """一期只接 scihub 组."""

    def test_only_reference_groups(self) -> None:
        """非参考组被排除."""
        entries = parse_listing(read_fixture(FIXTURE))
        kept = reference_entries(entries)
        assert kept
        assert all(entry.group_name == SCI_HUB_GROUP for entry in kept)
        assert len(kept) < len(entries)

    def test_metadata_groups_excluded(self) -> None:
        """aa_derived_mirror_metadata 等元数据组不在参考组内."""
        entries = parse_listing(read_fixture(FIXTURE))
        groups = {entry.group_name for entry in reference_entries(entries)}
        assert "aa_derived_mirror_metadata" not in groups
        assert "other_metadata" not in groups


class TestFetchListing:
    """清单下载."""

    def test_goes_through_endpoint(self, routes: Routes, local_server: LocalServer) -> None:
        """路径是相对的, origin 由端点提供."""
        routes.add(LISTING_PATH, read_fixture(FIXTURE))
        assert fetch_listing(make_client(local_server)) == read_fixture(FIXTURE)
        assert local_server.tracker.count(LISTING_PATH) == 1

    def test_404_bubbles(self, local_server: LocalServer) -> None:
        """清单不在时抛异常, 不返回空."""
        with pytest.raises(FetchError):
            fetch_listing(make_client(local_server))


class TestFetchTorrent:
    """种子下载."""

    def test_uses_absolute_url_from_entry(self, routes: Routes, local_server: LocalServer) -> None:
        """用清单里的完整 URL (清单给的就是绝对地址)."""
        routes.add("/dyn/small_file/a.torrent", b"x")
        entry = TorrentEntry(
            url=local_server.url("/dyn/small_file/a.torrent"),
            top_level_group_name="external",
            group_name="scihub",
            display_name="a.torrent",
            added_to_torrents_list_at="2023-12-21",
            is_metadata=False,
            btih="b",
            magnet_link="magnet:?xt=urn:btih:b",
            torrent_size=1,
            num_files=1,
            data_size=1,
            aa_currently_seeding=False,
            obsolete=False,
            embargo=False,
            seeders=0,
            leechers=0,
            completed=0,
            stats_scraped_at="",
            partially_broken=False,
            random="r",
        )
        assert fetch_torrent(make_client(local_server), entry) == b"x"


class TestParseTorrentBytes:
    """种子字节 -> 号段 (复用 scihub 的解析)."""

    def test_segments(self) -> None:
        """号段与长度正确."""
        got = parse_torrent_bytes(shard_bytes())
        assert got.segments == (
            Segment(path="libgen.scimag00000000-00000999.zip", start=0, end=999, length=1000),
            Segment(path="libgen.scimag00001000-00001999.zip", start=1000, end=1999, length=1001),
            Segment(path="libgen.scimag00002000-00002999.zip", start=2000, end=2999, length=1002),
        )

    def test_html_body_is_transient(self) -> None:
        """非 bencode 的响应体归为可重试失败."""
        with pytest.raises(TransientError, match="not bencode"):
            parse_torrent_bytes(b"<!DOCTYPE html><html>nope</html>")

    def test_entry_url_in_error_message(self) -> None:
        """带 entry 时错误里带上它的 URL, 便于定位."""
        entry = TorrentEntry(
            url="https://annas-archive.gd/x.torrent",
            top_level_group_name="external",
            group_name="scihub",
            display_name="x",
            added_to_torrents_list_at="",
            is_metadata=False,
            btih="b",
            magnet_link="",
            torrent_size=0,
            num_files=0,
            data_size=0,
            aa_currently_seeding=False,
            obsolete=False,
            embargo=False,
            seeders=0,
            leechers=0,
            completed=0,
            stats_scraped_at="",
            partially_broken=False,
            random="",
        )
        with pytest.raises(TransientError) as exc:
            parse_torrent_bytes(b"<html/>", entry=entry)
        assert exc.value.url == entry.url


class TestIterGroupShards:
    """遍历组内种子."""

    def test_yields_entry_and_shard(self, routes: Routes, local_server: LocalServer) -> None:
        """产出 (条目, 分片) 对."""
        routes.add(f"{LISTING_PATH}", read_fixture(FIXTURE))
        routes.add("/dyn/small_file/sm_00000000-00099999.torrent", shard_bytes())
        routes.add("/dyn/small_file/sm_00100000-00199999.torrent", shard_bytes())
        entries = tuple(
            TorrentEntry(
                url=local_server.url(f"/dyn/small_file/{name}"),
                top_level_group_name="external",
                group_name="scihub",
                display_name=name,
                added_to_torrents_list_at="",
                is_metadata=False,
                btih="b",
                magnet_link="",
                torrent_size=0,
                num_files=0,
                data_size=0,
                aa_currently_seeding=False,
                obsolete=False,
                embargo=False,
                seeders=0,
                leechers=0,
                completed=0,
                stats_scraped_at="",
                partially_broken=False,
                random="",
            )
            for name in (SHARD_NAME, "sm_00100000-00199999.torrent")
        )
        got = list(iter_group_shards(make_client(local_server), entries))
        assert len(got) == 2
        assert got[0][0].display_name == SHARD_NAME
        assert isinstance(got[0][1], Shard)

    def test_limit_zero_reads_nothing(self, local_server: LocalServer) -> None:
        """limit=0 时不发请求."""
        assert list(iter_group_shards(make_client(local_server), (), limit=0)) == []
        assert local_server.tracker.count() == 0

    def test_limit_stops_early(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 生效, 不把 909 个种子全下完."""
        routes.add("/a.torrent", shard_bytes())
        routes.add("/b.torrent", shard_bytes())
        entries = tuple(
            TorrentEntry(
                url=local_server.url(path),
                top_level_group_name="external",
                group_name="scihub",
                display_name=path,
                added_to_torrents_list_at="",
                is_metadata=False,
                btih="b",
                magnet_link="",
                torrent_size=0,
                num_files=0,
                data_size=0,
                aa_currently_seeding=False,
                obsolete=False,
                embargo=False,
                seeders=0,
                leechers=0,
                completed=0,
                stats_scraped_at="",
                partially_broken=False,
                random="",
            )
            for path in ("/a.torrent", "/b.torrent")
        )
        assert len(list(iter_group_shards(make_client(local_server), entries, limit=1))) == 1
        assert local_server.tracker.count() == 1


class TestEndpointNames:
    """端点名与 net.py 里注册的一致."""

    def test_names_match_registered_endpoints(self) -> None:
        """两个端点名都在预置端点表里."""
        assert LISTING_ENDPOINT in ENDPOINTS
        assert "annas-torrent" in ENDPOINTS
        assert ENDPOINTS[LISTING_ENDPOINT].base_url.endswith("annas-archive.gd")
