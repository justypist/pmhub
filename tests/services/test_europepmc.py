"""Europe PMC service 的测试.

全部离线: 主干文件用 gz fixture, REST 用本地 HTTP 服务端。CI 无网络必须能过。
"""

from __future__ import annotations

import gzip
import json
from typing import TYPE_CHECKING, cast

import pytest

from pmhub.services.europepmc import (
    API_ENDPOINT,
    FTP_BASE,
    ID_MAPPING_ENDPOINT,
    ID_MAPPING_PATH,
    LITE_METADATA_ARCHIVE_PATH,
    REST_BASE,
    IdMapping,
    LiteRecord,
    download_id_mappings,
    fetch_fulltext_xml,
    fetch_lite_metadata_archive,
    iter_id_mappings,
    iter_lite,
)
from pmhub.services.net import Endpoint, FetchError, HttpClient

if TYPE_CHECKING:
    from pathlib import Path

    from tests.services._server import LocalServer, Routes

    from pmhub.services.net import HttpTransport

FIXTURE = "tests/fixtures/epmc_id_mapping.csv.gz"
DOI_URL = "https://doi.org/10.1038/nature12373"
FULLTEXT_BODY = b"<?xml version='1.0'?><article><front/></article>"
MISSING_FULLTEXT_500 = json.dumps(
    {
        "timestamp": "2026-09-26T10:47:27.769+00:00",
        "status": 500,
        "error": "Internal Server Error",
        "path": "/europepmc/webservices/rest/PMC13588171/fullTextXML",
    }
).encode()


def fixture_bytes() -> bytes:
    """读取不经过改写的 fixture 原始字节."""
    with open(FIXTURE, "rb") as fh:  # noqa: PTH123
        return fh.read()


def make_client(server: LocalServer, *, retries: int = 5) -> HttpClient:
    """构造一个指向本地服务端的客户端 (端点名与 service 里用的一致)."""
    endpoints = {
        ID_MAPPING_ENDPOINT: Endpoint(
            ID_MAPPING_ENDPOINT, server.base_url, max_in_flight=4, retries=retries
        ),
        API_ENDPOINT: Endpoint(
            API_ENDPOINT, server.base_url, max_in_flight=2, rate=100.0, retries=retries
        ),
    }
    return HttpClient(endpoints)


def route_fixture(routes: Routes, path: str = ID_MAPPING_PATH) -> None:
    """把主干文件 fixture 挂到指定路径."""
    routes.add(path, fixture_bytes())


class TestConstants:
    """模块常量."""

    def test_bases_avoid_main_site(self) -> None:
        """两个 base 都不指向被 Cloudflare 拦的 europepmc.org 主站."""
        assert "ftp.ebi.ac.uk" in FTP_BASE
        assert "www.ebi.ac.uk" in REST_BASE
        assert "europepmc.org" not in FTP_BASE
        assert "europepmc.org" not in REST_BASE


class TestIterIdMappings:
    """主干文件的流式解析."""

    @pytest.fixture
    def client(self, routes: Routes, local_server: LocalServer) -> HttpClient:
        """挂好 fixture 的客户端."""
        route_fixture(routes)
        return make_client(local_server)

    def test_yields_normalized_rows(self, client: HttpClient) -> None:
        """每行产出 IdMapping, DOI 已归一."""
        rows = list(iter_id_mappings(client))
        assert rows
        assert all(isinstance(r, IdMapping) for r in rows)
        assert IdMapping("23903748", "PMC4221854", "10.1038/nature12373") in rows

    def test_doi_prefix_never_survives(self, client: HttpClient) -> None:
        """解析出的 DOI 里不残留 doi.org 前缀."""
        dois = [r.doi for r in iter_id_mappings(client) if r.doi]
        assert dois
        assert not any(d.startswith("http") for d in dois)

    def test_url_and_bare_doi_collapse_to_same_value(self, client: HttpClient) -> None:
        """同一个 DOI 的两种写法在输出里是同一个字符串."""
        rows = list(iter_id_mappings(client))
        assert IdMapping(None, "PMC1000744", "10.1136/ard.40.4.430") in rows
        assert IdMapping(None, "PMC1000744", "https://doi.org/10.1136/ard.40.4.430") not in rows

    def test_null_fields_become_none(self, client: HttpClient) -> None:
        """空字段产出 None 而不报错."""
        rows = list(iter_id_mappings(client))
        assert IdMapping(None, "PMC10000002", None) in rows

    def test_broken_doi_becomes_none(self, client: HttpClient) -> None:
        """坏死值 (缺前导 1) 归为 None, 但整行保留."""
        rows = list(iter_id_mappings(client))
        broken = [r for r in rows if r.pmcid == "PMC85068"]
        assert len(broken) == 1
        assert broken[0].doi is None
        assert broken[0].pmid == "10594015"

    def test_versioned_pmcid_stripped(self, client: HttpClient) -> None:
        """PMCID 的版本后缀不进规范值."""
        rows = list(iter_id_mappings(client))
        versions = {r.pmcid for r in rows}
        assert "PMC8939488" in versions
        assert not any(p and "." in p for p in versions)

    def test_one_pmid_can_map_to_many_dois(self, client: HttpClient) -> None:
        """一个 PMID 对多个 DOI 时逐行产出, 不做聚合."""
        rows = [r for r in iter_id_mappings(client) if r.pmid == "33043826"]
        assert len(rows) > 1
        assert len({r.doi for r in rows}) == len(rows)

    def test_limit_stops_at_n_rows(self, client: HttpClient) -> None:
        """limit=N 时最多产出 N 行 (不含表头)."""
        assert len(list(iter_id_mappings(client, limit=3))) == 3

    def test_limit_zero_reads_nothing(self, client: HttpClient, local_server: LocalServer) -> None:
        """limit=0 时不发请求."""
        assert list(iter_id_mappings(client, limit=0)) == []
        assert local_server.tracker.count() == 0

    def test_limit_disconnects_early(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 生效时不会读完整个响应体."""
        payload = b"PMID,PMCID,DOI\n" + b"".join(
            b"%d,PMC%d,https://doi.org/10.1/x%d\n" % (i, i, i) for i in range(200_000)
        )
        routes.add(ID_MAPPING_PATH, gzip.compress(payload, mtime=0))
        client = make_client(local_server)
        rows = list(iter_id_mappings(client, limit=1000))
        assert len(rows) == 1000
        assert local_server.tracker.bytes_sent < len(payload) // 2

    def test_header_is_not_yielded(self, client: HttpClient) -> None:
        """表头不算一行数据."""
        rows = list(iter_id_mappings(client))
        assert all(r.pmid != "PMID" for r in rows)

    def test_embedded_newline_row_does_not_crash(self, client: HttpClient) -> None:
        """字段内嵌换行的行不会让解析崩掉."""
        rows = list(iter_id_mappings(client))
        assert len(rows) > 10

    def test_returns_iterator_not_list(self, client: HttpClient) -> None:
        """返回惰性迭代器, 不是一次性读进内存的列表."""
        got = iter(iter_id_mappings(client))
        assert not isinstance(got, list)
        assert next(got) is not None

    def test_field_count_mismatch_row_skipped(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """列数不对的行被跳过, 不让整条流断掉."""
        payload = b"PMID,PMCID,DOI\n1,PMC1,https://doi.org/10.1/a\nbroken,row\n2,PMC2,https://doi.org/10.1/b\n"
        routes.add(ID_MAPPING_PATH, gzip.compress(payload, mtime=0))
        rows = list(iter_id_mappings(make_client(local_server)))
        assert [r.pmid for r in rows] == ["1", "2"]

    def test_unexpected_header_does_not_abort(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """表头变了也只是告警, 照旧按列位解析."""
        payload = b"pmid,pmcid,doi\n1,PMC1,https://doi.org/10.1/a\n"
        routes.add(ID_MAPPING_PATH, gzip.compress(payload, mtime=0))
        rows = list(iter_id_mappings(make_client(local_server)))
        assert rows == [IdMapping("1", "PMC1", "10.1/a")]

    def test_empty_response_body_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """响应体为空 (可重试的失败) 会冒泡, 不静默产出空结果."""
        routes.add(ID_MAPPING_PATH, b"").fail(ID_MAPPING_PATH, [204])
        with pytest.raises(FetchError):
            list(iter_id_mappings(make_client(local_server, retries=0)))


class TestDownloadIdMappings:
    """``--online`` 用的下载入口 (342 MiB, 断点续传)."""

    def test_streams_to_dest(self, tmp_path: Path) -> None:
        """走 ``stream_to``, 端点是 epmc-bulk."""

        class Fake:
            def __init__(self) -> None:
                self.calls: list[tuple[str, Path, str]] = []

            def stream_to(
                self,
                url: str,
                dest: Path,
                *,
                endpoint: str,
                resume: bool = True,  # noqa: ARG002
            ) -> Path:
                self.calls.append((url, dest, endpoint))
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"x")
                return dest

        fake = Fake()
        dest = tmp_path / "mapping.csv.gz"
        assert download_id_mappings(cast("HttpTransport", fake), dest) == dest
        assert fake.calls == [(ID_MAPPING_PATH, dest, ID_MAPPING_ENDPOINT)]


class FakeHttp:
    """假客户端: 按 cursorMark 顺序返回预置页, 并记录请求过的 URL.

    只实现 service 真正会用的 ``get_json`` —— transport 接口是结构性的,
    测试不必凑齐全部方法 (``cast`` 只是让类型检查知道这一点)。
    """

    def __init__(self, pages: list[bytes]) -> None:
        """绑定分页响应体."""
        self.pages = pages
        self.urls: list[str] = []

    def get_json(self, url: str, *, endpoint: str) -> object:  # noqa: ARG002
        """返回下一页; 用尽后返回空结果."""
        self.urls.append(url)
        index = len(self.urls) - 1
        if index >= len(self.pages):
            return {"resultList": {"result": []}}
        return json.loads(self.pages[index])


def as_transport(fake: FakeHttp) -> HttpTransport:
    """把只有 ``get_json`` 的假实现交给 service."""
    return cast("HttpTransport", fake)


class TestIterLite:
    """REST 分页遍历."""

    @staticmethod
    def _page(rows: list[object], cursor: str | None) -> bytes:
        payload: dict[str, object] = {"hitCount": 5000, "resultList": {"result": rows}}
        if cursor is not None:
            payload["nextCursorMark"] = cursor
        return json.dumps(payload).encode()

    def test_single_page(self) -> None:
        """单页时按 lite 字段解析."""
        row: dict[str, object] = {
            "id": "23903748",
            "source": "MED",
            "pmid": "23903748",
            "pmcid": "PMC4221854",
            "doi": "10.1038/nature12373",
            "title": "Nanometre-scale thermometry in a living cell.",
            "journalTitle": "Nature",
            "pubYear": "2013",
            "isOpenAccess": "N",
            "inEPMC": "Y",
            "inPMC": "Y",
            "hasPDF": "Y",
            "firstPublicationDate": "2013-08-01",
        }
        http = FakeHttp([self._page([row], None)])
        got = list(iter_lite(as_transport(http), "x"))
        assert got == [
            LiteRecord(
                id="23903748",
                source="MED",
                pmid="23903748",
                pmcid="PMC4221854",
                doi="10.1038/nature12373",
                title="Nanometre-scale thermometry in a living cell.",
                journal_title="Nature",
                pub_year="2013",
                is_open_access=False,
                in_epmc=True,
                in_pmc=True,
                has_pdf=True,
                first_publication_date="2013-08-01",
            )
        ]

    def test_paging_follows_cursor_mark(self) -> None:
        """按 nextCursorMark 翻页, 能翻完 5 页以上."""
        pages = 7
        bodies = [
            self._page(
                [{"id": f"id{i}", "source": "MED"}],
                None if i == pages - 1 else f"c{i + 1}",
            )
            for i in range(pages)
        ]
        http = FakeHttp(bodies)
        got = list(iter_lite(as_transport(http), "x"))
        assert [r.id for r in got] == [f"id{i}" for i in range(pages)]
        assert len(http.urls) == pages
        assert "cursorMark=%2A" in http.urls[0]
        assert "cursorMark=c6" in http.urls[-1]

    def test_stops_when_cursor_repeats(self) -> None:
        """nextCursorMark 不再前进时终止, 不无限循环."""
        body = self._page([{"id": "1", "source": "MED"}], "*")
        http = FakeHttp([body, body, body])
        assert len(list(iter_lite(as_transport(http), "x"))) == 1
        assert len(http.urls) == 1

    def test_stops_on_empty_page(self) -> None:
        """结果为空时终止."""
        http = FakeHttp([self._page([], None)])
        assert list(iter_lite(as_transport(http), "x")) == []

    def test_rejects_oversized_page(self, local_server: LocalServer) -> None:
        """page_size 超上限时报错 (源返回 400)."""
        client = make_client(local_server)
        with pytest.raises(ValueError, match="page_size"):
            list(iter_lite(client, "x", page_size=1001))

    def test_rejects_zero_page(self, local_server: LocalServer) -> None:
        """page_size 为 0 时报错."""
        client = make_client(local_server)
        with pytest.raises(ValueError, match="page_size"):
            list(iter_lite(client, "x", page_size=0))

    def test_preprint_without_pmid(self) -> None:
        """PPR 记录没有 pmid / pmcid, 只有 doi."""
        http = FakeHttp(
            [self._page([{"id": "PPR1326334", "source": "PPR", "doi": "10.6/x"}], None)]
        )
        got = list(iter_lite(as_transport(http), "x"))
        assert got[0].pmid is None
        assert got[0].pmcid is None
        assert got[0].doi == "10.6/x"
        assert got[0].is_open_access is False

    def test_malformed_payload_raises(self) -> None:
        """响应结构不对时抛 FetchError 而不是静默产出空结果."""
        http = FakeHttp([b'{"hitCount": 1}'])
        with pytest.raises(FetchError, match="resultList"):
            list(iter_lite(as_transport(http), "x"))

    def test_non_object_payload_raises(self) -> None:
        """响应体是 JSON 数组而不是对象时抛 FetchError."""
        http = FakeHttp([b"[1, 2, 3]"])
        with pytest.raises(FetchError, match="unexpected search payload"):
            list(iter_lite(as_transport(http), "x"))

    def test_non_object_rows_are_skipped(self) -> None:
        """result 数组里混进非对象元素时跳过它, 不让整页断掉."""
        http = FakeHttp([self._page([{"id": "ok", "source": "MED"}, "junk"], None)])
        got = list(iter_lite(as_transport(http), "x"))
        assert [r.id for r in got] == ["ok"]


class TestFetchFulltextXml:
    """单篇全文."""

    def test_returns_xml(self, routes: Routes, local_server: LocalServer) -> None:
        """OA 集内返回 XML 文本."""
        routes.add("/PMC3257301/fullTextXML", FULLTEXT_BODY)
        client = make_client(local_server)
        assert fetch_fulltext_xml(client, "PMC3257301") == FULLTEXT_BODY.decode()

    def test_returns_none_when_not_in_oa_set(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """不在 OA 集时源返回 500, service 归为 None."""
        routes.add("/PMC13588171/fullTextXML", MISSING_FULLTEXT_500).fail(
            "/PMC13588171/fullTextXML", [500], body=MISSING_FULLTEXT_500
        )
        client = make_client(local_server, retries=0)
        assert fetch_fulltext_xml(client, "PMC13588171") is None

    def test_500_without_matching_path_is_raised(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """500 但体不是「本次资源不存在」的形状时照旧抛异常."""
        body = b'{"status": 500, "path": "/other/thing"}'
        routes.add("/PMC1/fullTextXML", body).fail("/PMC1/fullTextXML", [500], body=body)
        client = make_client(local_server, retries=0)
        with pytest.raises(FetchError):
            fetch_fulltext_xml(client, "PMC1")

    def test_500_with_non_json_body_is_raised(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """500 但体不是 JSON 时照旧抛异常 (服务端故障的可能更大)."""
        body = b"<html>bad gateway</html>"
        routes.add("/PMC2/fullTextXML", body).fail("/PMC2/fullTextXML", [500], body=body)
        client = make_client(local_server, retries=0)
        with pytest.raises(FetchError):
            fetch_fulltext_xml(client, "PMC2")

    def test_500_with_empty_body_is_raised(self, routes: Routes, local_server: LocalServer) -> None:
        """500 但体为空时照旧抛异常 (拿不到判据就不猜)."""
        routes.add("/PMC4/fullTextXML", b"{}").fail("/PMC4/fullTextXML", [500], body=b"")
        client = make_client(local_server, retries=0)
        with pytest.raises(FetchError):
            fetch_fulltext_xml(client, "PMC4")

    def test_500_with_json_array_body_is_raised(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """500 而体是 JSON 数组 (非对象) 时照旧抛异常."""
        body = b"[1, 2, 3]"
        routes.add("/PMC5/fullTextXML", body).fail("/PMC5/fullTextXML", [500], body=body)
        client = make_client(local_server, retries=0)
        with pytest.raises(FetchError):
            fetch_fulltext_xml(client, "PMC5")

    def test_503_is_retried_then_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """503 属于可重试, 退避用尽后仍然冒泡 (不当成「无全文」)."""
        routes.add("/PMC3/fullTextXML", b"{}").fail("/PMC3/fullTextXML", [503, 503, 503])
        client = make_client(local_server, retries=2)
        with pytest.raises(FetchError):
            fetch_fulltext_xml(client, "PMC3")
        assert local_server.tracker.count("/PMC3/fullTextXML") == 3

    def test_404_is_raised(self, local_server: LocalServer) -> None:
        """404 仍然冒泡 (路径打错与「无全文」不是一回事)."""
        client = make_client(local_server, retries=0)
        with pytest.raises(FetchError):
            fetch_fulltext_xml(client, "PMC99999999999")


class TestFetchLiteMetadataArchive:
    """大归档下载."""

    def test_streams_to_dest(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """下载到指定路径, 支持续传, 完成后没有 .part 残留."""
        payload = b"tgz-bytes" * 1000
        routes.add(LITE_METADATA_ARCHIVE_PATH, payload)
        client = make_client(local_server)
        dest = tmp_path / "PMCLiteMetadata.tgz"
        out = fetch_lite_metadata_archive(client, dest)
        assert out == dest
        assert dest.read_bytes() == payload
        assert not dest.with_name(dest.name + ".part").exists()
