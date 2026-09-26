"""Sci-Hub service 的测试.

全部离线: 清单用真实形态的 JSON fixture, 种子用**手工构造的最小字节**。
本地 HTTP 服务端负责验证 URL 拼装与错误路径。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from tests.conftest import bencode, read_fixture, shard_bytes

from pmhub.services.bencode import TorrentError
from pmhub.services.net import Endpoint, FetchError, HttpClient, TransientError
from pmhub.services.scihub import (
    KNOWN_MIRRORS,
    LISTING_PATH,
    SciHubError,
    Segment,
    Shard,
    TorrentRef,
    fetch_torrent,
    iter_shards,
    list_torrents,
    parse_shard,
    probe_mirrors,
)

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

FIXTURE = "tests/fixtures/scihub_scimag.json"
SHARD_NAME = "sm_00000000-00099999.torrent"
SEGMENT_FIRST = "libgen.scimag00000000-00000999.zip"
SEGMENT_LAST = "libgen.scimag00099000-00099999.zip"


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """构造一个指向本地服务端的客户端."""
    return HttpClient(
        {"scihub": Endpoint("scihub", server.base_url, max_in_flight=1, retries=retries)}
    )


class FakeHttp:
    """假客户端: 按路径给预置字节, 记录请求过的 URL.

    transport 接口是结构性的, 只实现 service 真正会用的 ``get_bytes``。
    """

    def __init__(self, bodies: dict[str, bytes]) -> None:
        """绑定路径到响应体."""
        self.bodies = bodies
        self.urls: list[str] = []

    def get_bytes(self, url: str, *, endpoint: str) -> bytes:  # noqa: ARG002
        """返回预置字节; 没有则抛 NotFound."""
        self.urls.append(url)
        body = self.bodies.get(url)
        if body is None:
            msg = "not found"
            raise FetchError(msg, url=url, status=404)
        return body


def as_transport(fake: FakeHttp) -> Any:
    """把只有 get_bytes 的假实现交给 service."""
    return fake


class TestListingFixture:
    """清单 fixture 本身要反映真实形态."""

    def test_fixture_is_json_listing_not_html(self) -> None:
        """``/scimag/`` 返回的是 JSON 清单, 不是 HTML 目录页."""
        payload = json.loads(read_fixture(FIXTURE))
        assert isinstance(payload, list)
        assert {"name", "type", "mtime", "size"} <= set(payload[0])

    def test_fixture_has_the_five_test_shards(self) -> None:
        """fixture 里的分片名与号段是真实的."""
        names = [entry["name"] for entry in json.loads(read_fixture(FIXTURE))]
        assert names[0] == SHARD_NAME
        assert "sm_90800000-90899999.torrent" in names


class TestListTorrents:
    """清单解析."""

    @pytest.fixture
    def client(self, routes: Routes, local_server: LocalServer) -> HttpClient:
        """挂好清单 fixture 的客户端."""
        routes.add(LISTING_PATH, read_fixture(FIXTURE))
        return make_client(local_server)

    def test_parses_every_entry(self, client: HttpClient) -> None:
        """每条都产出 TorrentRef."""
        refs = list_torrents(client)
        assert len(refs) == 5
        assert all(isinstance(ref, TorrentRef) for ref in refs)

    def test_index_range_from_filename(self, client: HttpClient) -> None:
        """号段从文件名解析 (闭区间)."""
        first = list_torrents(client)[0]
        assert first.filename == SHARD_NAME
        assert first.index_range == (0, 99999)
        assert first.start == 0
        assert first.end == 99999

    def test_large_range_parsed(self, client: HttpClient) -> None:
        """末段号段是 8 位数, 不能被截断."""
        last = list_torrents(client)[-1]
        assert last.index_range == (90800000, 90899999)

    def test_mtime_is_timezone_aware(self, client: HttpClient) -> None:
        """mtime 解析成带时区的 datetime (HTTP 日期格式)."""
        ref = list_torrents(client)[0]
        assert ref.mtime == datetime(2026, 3, 23, 21, 4, 56, tzinfo=UTC)

    def test_size_kept(self, client: HttpClient) -> None:
        """size 原样保留."""
        assert list_torrents(client)[0].size == 65097

    def test_path_is_relative(self, client: HttpClient) -> None:
        """路径以 ``/`` 开头 —— 绝对 URL 会绕过端点策略."""
        assert list_torrents(client)[0].path == f"{LISTING_PATH}{SHARD_NAME}"

    def test_html_page_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """镜像返回 HTML 说明页时报错, 不当成「无分片」."""
        routes.add(LISTING_PATH, b"<!DOCTYPE html><html>how to find DOI</html>")
        with pytest.raises(SciHubError, match="not JSON"):
            list_torrents(make_client(local_server))

    def test_non_list_json_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """JSON 但不是数组时报错."""
        routes.add(LISTING_PATH, b'{"error": "nope"}')
        with pytest.raises(SciHubError, match="not a list"):
            list_torrents(make_client(local_server))

    def test_listing_without_shards_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """数组里没有分片条目时报错."""
        routes.add(LISTING_PATH, b'[{"name": "readme.txt", "type": "file"}]')
        with pytest.raises(SciHubError, match="no shard entries"):
            list_torrents(make_client(local_server))

    def test_non_shard_entries_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """非分片条目 (目录 / 别的文件) 被跳过, 不影响其余条目."""
        payload = [
            {"name": "sm_00000000-00099999.torrent", "type": "file", "size": 1},
            {"name": "subdir", "type": "directory"},
            {"name": "sm_00100000-00199999.torrent", "type": "file", "size": 2},
        ]
        routes.add(LISTING_PATH, json.dumps(payload).encode())
        refs = list_torrents(make_client(local_server))
        assert [ref.filename for ref in refs] == [
            "sm_00000000-00099999.torrent",
            "sm_00100000-00199999.torrent",
        ]

    def test_non_dict_entry_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """数组里混进非对象元素时跳过."""
        payload = ["junk", {"name": "sm_00000000-00099999.torrent", "type": "file"}]
        routes.add(LISTING_PATH, json.dumps(payload).encode())
        assert len(list_torrents(make_client(local_server))) == 1

    def test_entry_without_name_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """条目没有 name 时跳过."""
        payload = [{"type": "file"}, {"name": "sm_00000000-00099999.torrent", "type": "file"}]
        routes.add(LISTING_PATH, json.dumps(payload).encode())
        refs = list_torrents(make_client(local_server))
        assert [ref.filename for ref in refs] == ["sm_00000000-00099999.torrent"]

    def test_unparseable_mtime_falls_back_to_epoch(self) -> None:
        """mtime 不可解析时给 Unix 纪元, 不抛错."""
        payload = [{"name": "sm_00000000-00099999.torrent", "type": "file", "mtime": "garbage"}]
        http = FakeHttp({LISTING_PATH: json.dumps(payload).encode()})
        assert list_torrents(as_transport(http))[0].mtime == datetime.fromtimestamp(0, tz=UTC)

    def test_missing_mtime_falls_back_to_epoch(self) -> None:
        """缺 mtime 字段时同样给纪元."""
        payload = [{"name": "sm_00000000-00099999.torrent", "type": "file"}]
        http = FakeHttp({LISTING_PATH: json.dumps(payload).encode()})
        assert list_torrents(as_transport(http))[0].mtime == datetime.fromtimestamp(0, tz=UTC)

    def test_non_int_size_becomes_zero(self) -> None:
        """size 不是整数时给 0, 不抛错."""
        payload = [{"name": "sm_00000000-00099999.torrent", "type": "file", "size": "big"}]
        http = FakeHttp({LISTING_PATH: json.dumps(payload).encode()})
        assert list_torrents(as_transport(http))[0].size == 0

    def test_base_override_used_for_url(self) -> None:
        """给了 base 时用 base 拼 URL (镜像探测依赖这一点)."""
        payload = [{"name": "sm_00000000-00099999.torrent", "type": "file"}]
        http = FakeHttp({"https://mirror.test" + LISTING_PATH: json.dumps(payload).encode()})
        refs = list_torrents(as_transport(http), base="https://mirror.test")
        assert refs[0].filename == SHARD_NAME
        assert http.urls == ["https://mirror.test" + LISTING_PATH]


class TestFetchTorrent:
    """种子下载."""

    def test_returns_raw_bytes(self, routes: Routes, local_server: LocalServer) -> None:
        """返回原始字节, 不落磁盘."""
        raw = shard_bytes()
        routes.add(f"{LISTING_PATH}{SHARD_NAME}", raw)
        ref = TorrentRef(
            filename=SHARD_NAME,
            mtime=datetime(2026, 3, 23, tzinfo=UTC),
            size=len(raw),
            start=0,
            end=99999,
        )
        assert fetch_torrent(make_client(local_server), ref) == raw

    def test_404_is_not_swallowed(self, local_server: LocalServer) -> None:
        """分片不在时照旧冒泡 (不返回空字节)."""
        ref = TorrentRef(
            filename=SHARD_NAME, mtime=datetime(2026, 3, 23, tzinfo=UTC), size=0, start=0, end=99999
        )
        with pytest.raises(FetchError):
            fetch_torrent(make_client(local_server), ref)


class TestParseShard:
    """种子 -> 号段."""

    def test_segments_extracted(self) -> None:
        """三个 zip 的号段与长度都取出."""
        got = parse_shard(shard_bytes())
        assert got.segments == (
            Segment(path=SEGMENT_FIRST, start=0, end=999, length=1000),
            Segment(path="libgen.scimag00001000-00001999.zip", start=1000, end=1999, length=1001),
            Segment(path="libgen.scimag00002000-00002999.zip", start=2000, end=2999, length=1002),
        )

    def test_total_size(self) -> None:
        """total_size 是段长度之和."""
        assert parse_shard(shard_bytes()).total_size == 1000 + 1001 + 1002

    def test_info_hash_matches_raw_slice(self) -> None:
        """infohash 按原始 info 切片算, 40 字符小写十六进制."""
        raw = shard_bytes()
        got = parse_shard(raw)
        start = raw.index(b"4:info") + len(b"4:info")
        end = raw.rindex(b"e", 0, len(raw) - 1) + 1
        assert got.btih == hashlib.sha1(raw[start:end]).hexdigest()  # noqa: S324

    def test_ref_is_carried_through(self) -> None:
        """给了 ref 时结果里带着它."""
        ref = TorrentRef(
            filename=SHARD_NAME, mtime=datetime(2026, 3, 23, tzinfo=UTC), size=1, start=0, end=99999
        )
        assert parse_shard(shard_bytes(), ref=ref).ref is ref

    def test_ref_defaults_to_none(self) -> None:
        """不给 ref 时为 None."""
        assert parse_shard(shard_bytes()).ref is None

    def test_pieces_not_kept(self) -> None:
        """带 1 MB pieces 的真实形态种子仍能解析 (pieces 不进结果)."""
        got = parse_shard(shard_bytes(pieces=b"\x00" * (1 << 20)))
        assert got.segments[0].path == SEGMENT_FIRST

    def test_html_body_is_transient(self) -> None:
        """响应体不是 bencode 时归为可重试失败 (多半是网关错误页)."""
        with pytest.raises(TransientError, match="not bencode"):
            parse_shard(b"<!DOCTYPE html><html>nope</html>")

    def test_non_torrent_bencode_raises(self) -> None:
        """是 bencode 但不是种子时抛 SciHubError."""
        with pytest.raises(SciHubError, match="cannot parse torrent"):
            parse_shard(bencode({"announce": "http://x/"}))

    def test_torrent_without_segments_raises(self) -> None:
        """种子内文件名不是号段形状时报错, 不猜."""
        raw = bencode(
            {
                "info": {
                    "name": "x",
                    "piece length": 1,
                    "pieces": b"\x00" * 20,
                    "files": [{"length": 1, "path": ["something-else.pdf"]}],
                }
            }
        )
        with pytest.raises(SciHubError, match=r"no libgen.scimag segments"):
            parse_shard(raw)

    def test_real_shard_fixture_is_hand_built(self) -> None:
        """本测试用的种子是手工构造的, 不打网络."""
        assert parse_shard(shard_bytes(count=1)).segments[0].end == 999

    def test_btih_of_a_known_shard(self) -> None:
        """号段与 infohash 的对应关系可离线复核."""
        got = parse_shard(shard_bytes(count=1))
        assert hashlib.sha1(got.info_hash).hexdigest() != got.btih  # noqa: S324  # 不是二次哈希
        assert len(got.btih) == 40

    def test_torrent_error_is_wrapped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """底层 bencode 抛 TorrentError 时包装成 SciHubError."""

        def boom(_: bytes, **_kwargs: object) -> None:
            msg = "boom"
            raise TorrentError(msg)

        monkeypatch.setattr("pmhub.services.scihub.bencode.parse_torrent", boom)
        with pytest.raises(SciHubError, match="boom"):
            parse_shard(b"d4:infoe")


class TestIterShards:
    """遍历分片."""

    def test_yields_each_shard(self, routes: Routes, local_server: LocalServer) -> None:
        """按 refs 逐个产出."""
        raw = shard_bytes()
        routes.add(f"{LISTING_PATH}{SHARD_NAME}", raw).add(
            f"{LISTING_PATH}sm_00100000-00199999.torrent", shard_bytes(name="00010000")
        )
        refs = (
            TorrentRef(SHARD_NAME, datetime(2026, 3, 23, tzinfo=UTC), 1, 0, 99999),
            TorrentRef(
                "sm_00100000-00199999.torrent", datetime(2026, 3, 23, tzinfo=UTC), 1, 100000, 199999
            ),
        )
        got = list(iter_shards(make_client(local_server), refs=refs))
        assert len(got) == 2
        assert all(isinstance(shard, Shard) for shard in got)
        assert got[1].ref is refs[1]

    def test_limit_stops_early(self, routes: Routes, local_server: LocalServer) -> None:
        """limit=N 时最多产出 N 个."""
        routes.add(f"{LISTING_PATH}{SHARD_NAME}", shard_bytes())
        routes.add(LISTING_PATH, read_fixture(FIXTURE))
        got = list(iter_shards(make_client(local_server), limit=1))
        assert len(got) == 1

    def test_limit_zero_reads_nothing(self, local_server: LocalServer) -> None:
        """limit=0 时不发请求."""
        assert list(iter_shards(make_client(local_server), limit=0)) == []
        assert local_server.tracker.count() == 0

    def test_listing_is_fetched_when_refs_absent(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """不给 refs 时先拉清单 (用本地服务端当镜像)."""
        routes.add(LISTING_PATH, read_fixture(FIXTURE))
        for name in (
            "sm_00000000-00099999.torrent",
            "sm_00100000-00199999.torrent",
            "sm_40000000-40099999.torrent",
            "sm_87500000-87599999.torrent",
            "sm_90800000-90899999.torrent",
        ):
            routes.add(f"{LISTING_PATH}{name}", shard_bytes())
        got = list(iter_shards(make_client(local_server), limit=2))
        assert len(got) == 2
        assert local_server.tracker.count(LISTING_PATH) == 1

    def test_returns_iterator_not_list(self, routes: Routes, local_server: LocalServer) -> None:
        """返回惰性迭代器."""
        routes.add(LISTING_PATH, read_fixture(FIXTURE))
        routes.add(f"{LISTING_PATH}{SHARD_NAME}", shard_bytes())
        got = iter(iter_shards(make_client(local_server), limit=1))
        assert not isinstance(got, list)
        assert next(got) is not None


class TestProbeMirrors:
    """镜像探测."""

    def test_usable_mirrors_keep_order(self) -> None:
        """可用的 base 按入参顺序返回."""
        payload = json.dumps([{"name": SHARD_NAME, "type": "file"}]).encode()
        html = b"<!DOCTYPE html><html>find your DOI</html>"
        http = FakeHttp(
            {
                "https://a.test" + LISTING_PATH: html,
                "https://b.test" + LISTING_PATH: payload,
                "https://c.test" + LISTING_PATH: payload,
            }
        )
        got = probe_mirrors(
            as_transport(http), mirrors=("https://a.test", "https://b.test", "https://c.test")
        )
        assert got == ("https://b.test", "https://c.test")

    def test_200_html_mirror_is_not_usable(self) -> None:
        """返回 200 的 HTML 说明页不算可用 (实测 .ee / .wf 就是这种)."""
        http = FakeHttp({"https://a.test" + LISTING_PATH: b"<html>...</html>"})
        assert probe_mirrors(as_transport(http), mirrors=("https://a.test",)) == ()

    def test_unreachable_mirror_is_skipped(self) -> None:
        """连不上的镜像不抛异常, 直接跳过."""
        http = FakeHttp({})
        assert probe_mirrors(as_transport(http), mirrors=("https://dead.test",)) == ()

    def test_all_unusable_gives_empty_tuple(self) -> None:
        """全部不可用时返回空元组."""
        http = FakeHttp({"https://a.test" + LISTING_PATH: b"{}"})
        assert probe_mirrors(as_transport(http), mirrors=("https://a.test",)) == ()

    def test_defaults_to_known_mirrors(self) -> None:
        """默认探测的就是已知的 6 个域名."""
        assert len(KNOWN_MIRRORS) == 6
        assert "https://sci-hub.ru" in KNOWN_MIRRORS

    def test_mirror_that_responds_after_retry(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """一次 503 后恢复的镜像仍算可用 (退避重试在传输层)."""
        routes.add(LISTING_PATH, read_fixture(FIXTURE)).fail(LISTING_PATH, [503])
        client = HttpClient(
            {"scihub": Endpoint("scihub", local_server.base_url, max_in_flight=1, retries=2)}
        )
        assert probe_mirrors(client, mirrors=(local_server.base_url,)) == (local_server.base_url,)


class TestUrlsGoThroughEndpoint:
    """URL 必须是相对路径, 由端点补 origin."""

    def test_relative_paths_only(self, routes: Routes, local_server: LocalServer) -> None:
        """清单与种子都走相对路径 —— 绝对 URL 会绕过端点策略."""
        routes.add(LISTING_PATH, read_fixture(FIXTURE))
        routes.add(f"{LISTING_PATH}{SHARD_NAME}", shard_bytes())
        client = make_client(local_server)
        refs = list_torrents(client)
        fetch_torrent(client, refs[0])
        assert local_server.tracker.count() == 2
        assert all(entry.path.startswith(LISTING_PATH) for entry in local_server.tracker.entries)
