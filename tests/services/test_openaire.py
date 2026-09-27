"""openaire service 的测试.

离线: fixture 是真实响应 (Graph API 的两条记录) 与一份按真实 dump 结构手工打包的
tar (内含 gz JSONL, 与 ``publication_3.tar`` 的形态一致)。
"""

from __future__ import annotations

import gzip
import io
import json
import tarfile
import urllib.parse
from typing import TYPE_CHECKING

import pytest
from tests.conftest import read_fixture

from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient, TransientError
from pmhub.services.openaire import (
    MAX_PAGE_SIZE,
    AccessRight,
    DumpFile,
    ResearchProduct,
    count,
    fetch_dump_files,
    get_by_pid,
    iter_dump,
    iter_search,
    parse_research_product,
    search,
)

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

PRODUCT = "tests/fixtures/openaire_product.json"
CLOSED = "tests/fixtures/openaire_closed.json"
EMPTY = "tests/fixtures/openaire_empty.json"
BADPARAM = "tests/fixtures/openaire_badparam.json"
ZENODO_FILES = "tests/fixtures/zenodo_files.json"
DUMP = "tests/fixtures/openaire_dump.tar"

ENDPOINT = "openaire-api"
ZENODO_ENDPOINT = "zenodo"
DOI = "10.1038/nature12373"


def fixture_bytes(path: str) -> bytes:
    """fixture 原始字节."""
    return read_fixture(path)


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """指向本地服务端的客户端."""
    return HttpClient(
        {
            ENDPOINT: Endpoint(ENDPOINT, server.base_url, max_in_flight=1, retries=retries),
            ZENODO_ENDPOINT: Endpoint(
                ZENODO_ENDPOINT, server.base_url, max_in_flight=1, retries=retries
            ),
        }
    )


def graph_path(query: str, *, page: int = 1, page_size: int = 10) -> str:
    """Graph API 的检索路径 (参数名为 ``search`` 而不是 ``query``)."""
    return f"/graph/v1/researchProducts?search={query}&page={page}&pageSize={page_size}"


def pid_path(value: str, *, scheme: str = "doi") -> str:
    """按 pid 查的路径 —— ⚠️ 参数名是 ``pid`` 不是 ``doi``."""
    params = urllib.parse.urlencode({"pid": f"{scheme}:{value}", "page": 1, "pageSize": 1})
    return f"/graph/v1/researchProducts?{params}"


def product_record() -> dict[str, object]:
    """fixture 里的第一条记录."""
    payload = json.loads(fixture_bytes(PRODUCT))
    assert isinstance(payload, dict)
    results = payload["results"]
    assert isinstance(results, list)
    return results[0]  # type: ignore[no-any-return]


class TestEndpoints:
    """端点常量."""

    def test_registered(self) -> None:
        """Graph API 与 Zenodo 各一个端点."""
        assert ENDPOINTS[ENDPOINT].base_url == "https://api.openaire.eu"
        assert ENDPOINTS[ZENODO_ENDPOINT].base_url == "https://zenodo.org"
        assert ENDPOINTS[ZENODO_ENDPOINT].timeout == 120.0


class TestSearch:
    """Graph API 检索."""

    def test_search_page(self, routes: Routes, local_server: LocalServer) -> None:
        """命中一条, 记录字段解析正确."""
        routes.add(graph_path("x"), fixture_bytes(PRODUCT))
        found = search(make_client(local_server), "x")
        assert len(found) == 1
        product = found[0]
        assert isinstance(product, ResearchProduct)
        assert product.main_title == "Nanometre-scale thermometry in a living cell"
        assert product.publication_date == "2013-07-31"
        assert product.publisher == "Springer Science and Business Media LLC"
        assert product.type == "publication"
        assert product.language == "eng"
        assert product.open_access_color == "bronze"
        assert product.is_green is True
        assert product.publicly_funded is False

    def test_pids_include_pmid_and_pmc(self, routes: Routes, local_server: LocalServer) -> None:
        """⭐ ``pids`` 里同时有 doi / pmid / pmc —— 这是对 ID 图谱的主要贡献."""
        routes.add(graph_path("x"), fixture_bytes(PRODUCT))
        product = search(make_client(local_server), "x")[0]
        assert product.pid("doi") == (DOI,)
        assert product.pid("pmid") == ("23903748",)
        assert product.pid("pmc") == ("PMC4221854",)

    def test_instance_pids_merged(self, routes: Routes, local_server: LocalServer) -> None:
        """``instances[].pids`` 与 ``alternateIdentifiers`` 也收进来, 且去重."""
        routes.add(graph_path("x"), fixture_bytes(PRODUCT))
        product = search(make_client(local_server), "x")[0]
        assert ("doi", DOI) in product.pids
        assert len(product.pids) == len(set(product.pids))

    def test_fixture_keeps_all_pid_sources(self) -> None:
        """fixture 都保留了 ``pids`` 与至少一条带 PMID/PMCID 的 instance."""
        record = product_record()
        assert isinstance(record["pids"], list)
        instances = record["instances"]
        assert isinstance(instances, list)
        assert any(isinstance(item, dict) and item.get("pids") for item in instances)

    def test_fulltext_urls_deduped(self, routes: Routes, local_server: LocalServer) -> None:
        """``instances[].urls`` 汇总去重."""
        routes.add(graph_path("x"), fixture_bytes(PRODUCT))
        product = search(make_client(local_server), "x")[0]
        assert f"https://doi.org/{DOI}" in product.fulltext_urls
        assert len(product.fulltext_urls) == len(set(product.fulltext_urls))

    def test_best_access_right(self, routes: Routes, local_server: LocalServer) -> None:
        """``bestAccessRight`` 解析成 ``AccessRight``."""
        routes.add(graph_path("x"), fixture_bytes(PRODUCT))
        product = search(make_client(local_server), "x")[0]
        right = product.best_access_right
        assert right is not None
        assert isinstance(right, AccessRight)
        assert right.label == "OPEN"

    def test_closed_records(self, routes: Routes, local_server: LocalServer) -> None:
        """无 OA 颜色的记录里 ``open_access_color`` 为 None."""
        routes.add(graph_path("x"), fixture_bytes(CLOSED))
        found = search(make_client(local_server), "x")
        assert len(found) == 2
        assert found[0].open_access_color is None
        assert found[0].best_access_right is not None
        assert found[0].best_access_right.label == "EMBARGO"
        assert found[1].open_access_color == "hybrid"
        assert found[1].is_green is True

    def test_empty_result(self, routes: Routes, local_server: LocalServer) -> None:
        """0 命中不是错误, 返回空元组."""
        routes.add(graph_path("x"), fixture_bytes(EMPTY))
        assert search(make_client(local_server), "x") == ()

    def test_bad_parameter_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """源侧 400 (参数名错) 冒泡 —— 说明参数名不能想当然."""
        path = graph_path("x")
        routes.add(path, fixture_bytes(BADPARAM)).fail(path, [400], body=fixture_bytes(BADPARAM))
        with pytest.raises(FetchError) as exc:
            search(make_client(local_server), "x")
        assert exc.value.status == 400

    @pytest.mark.parametrize("page", [0, -1])
    def test_bad_page(self, local_server: LocalServer, page: int) -> None:
        """page < 1 抛 ValueError."""
        with pytest.raises(ValueError, match="page must be"):
            search(make_client(local_server), "x", page=page)
        assert local_server.tracker.count() == 0

    @pytest.mark.parametrize("page_size", [0, MAX_PAGE_SIZE + 1])
    def test_bad_page_size(self, local_server: LocalServer, page_size: int) -> None:
        """page_size 越界抛 ValueError."""
        with pytest.raises(ValueError, match="page_size"):
            search(make_client(local_server), "x", page_size=page_size)
        assert local_server.tracker.count() == 0

    def test_missing_header(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 header 时抛错."""
        routes.add(graph_path("x"), b'{"results": []}')
        with pytest.raises(FetchError, match="no header"):
            search(make_client(local_server), "x")

    def test_header_without_numfound(self, routes: Routes, local_server: LocalServer) -> None:
        """header 里没有 numFound 时抛错."""
        routes.add(graph_path("x"), b'{"header": {"page": 1}, "results": []}')
        with pytest.raises(FetchError, match="no numFound"):
            search(make_client(local_server), "x")

    def test_missing_results(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 results 数组时抛错."""
        routes.add(graph_path("x"), b'{"header": {"numFound": 0}}')
        with pytest.raises(FetchError, match="no results array"):
            search(make_client(local_server), "x")

    def test_non_dict_payload(self, routes: Routes, local_server: LocalServer) -> None:
        """响应是数组时抛错."""
        routes.add(graph_path("x"), b"[]")
        with pytest.raises(FetchError, match="not an object"):
            search(make_client(local_server), "x")


class TestGetByPid:
    """按持久标识符查."""

    def test_uses_pid_parameter(self, routes: Routes, local_server: LocalServer) -> None:
        """⚠️ 参数名是 ``pid`` —— 传 ``doi=`` 会被源侧以 400 拒绝."""
        path = pid_path(DOI)
        routes.add(path, fixture_bytes(PRODUCT))
        found = get_by_pid(make_client(local_server), DOI)
        assert found is not None
        assert found.main_title is not None
        assert local_server.tracker.count(path) == 1

    def test_not_found_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """``numFound: 0`` 归为 None."""
        routes.add(pid_path("10.9/nope"), fixture_bytes(EMPTY))
        assert get_by_pid(make_client(local_server), "10.9/nope") is None

    def test_custom_scheme(self, routes: Routes, local_server: LocalServer) -> None:
        """scheme 可换 (如 pmid)."""
        routes.add(pid_path("23903748", scheme="pmid"), fixture_bytes(PRODUCT))
        assert get_by_pid(make_client(local_server), "23903748", scheme="pmid") is not None


class TestCount:
    """命中数."""

    def test_count(self, routes: Routes, local_server: LocalServer) -> None:
        """``retmax`` 式的轻量查询取 numFound."""
        routes.add("/graph/v1/researchProducts?search=x&pageSize=1", fixture_bytes(PRODUCT))
        assert count(make_client(local_server), "x") == 1

    def test_string_numfound(self, routes: Routes, local_server: LocalServer) -> None:
        """``numFound`` 是字符串时也能读."""
        routes.add(
            "/graph/v1/researchProducts?search=x&pageSize=1",
            b'{"header": {"numFound": "42"}, "results": []}',
        )
        assert count(make_client(local_server), "x") == 42


class TestIterSearch:
    """分页遍历."""

    def _page(self, ids: list[str], page: int, page_size: int) -> bytes:
        return json.dumps(
            {
                "header": {"numFound": 100, "page": page, "pageSize": page_size},
                "results": [{"id": value, "mainTitle": value} for value in ids],
            }
        ).encode()

    def test_pages_until_empty(self, routes: Routes, local_server: LocalServer) -> None:
        """翻到空页为止 (不以 numFound 为准 —— 实测它会漂移)."""
        routes.add(graph_path("x", page=1, page_size=2), self._page(["a", "b"], 1, 2))
        routes.add(graph_path("x", page=2, page_size=2), self._page(["c"], 2, 2))
        routes.add(graph_path("x", page=3, page_size=2), self._page([], 3, 2))
        found = [item.id for item in iter_search(make_client(local_server), "x", page_size=2)]
        assert found == ["a", "b", "c"]
        assert local_server.tracker.count() == 3

    def test_pages_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """``pages`` 只做封顶, 不参与正确性."""
        routes.add(graph_path("x", page=1, page_size=2), self._page(["a", "b"], 1, 2))
        routes.add(graph_path("x", page=2, page_size=2), self._page(["c"], 2, 2))
        found = [
            item.id for item in iter_search(make_client(local_server), "x", page_size=2, pages=2)
        ]
        assert found == ["a", "b", "c"]
        assert local_server.tracker.count() == 2

    def test_first_page_empty(self, routes: Routes, local_server: LocalServer) -> None:
        """第一页就空时立刻结束."""
        routes.add(graph_path("x", page=1, page_size=2), self._page([], 1, 2))
        assert list(iter_search(make_client(local_server), "x", page_size=2)) == []


class TestDumpFiles:
    """Zenodo 的 dump 清单."""

    def test_files(self, routes: Routes, local_server: LocalServer) -> None:
        """分片清单 (名称 / 大小 / 下载 URL / 校验和)."""
        routes.add("/api/records/20428976/files", fixture_bytes(ZENODO_FILES))
        files = fetch_dump_files(make_client(local_server))
        assert len(files) == 2
        first = files[0]
        assert isinstance(first, DumpFile)
        assert first.key == "publication_3.tar"
        assert first.size == 10742440960
        assert first.url.endswith("/publication_3.tar/content")
        assert first.checksum.startswith("md5:")

    def test_bare_array_also_works(self, routes: Routes, local_server: LocalServer) -> None:
        """响应是裸数组时也能解析."""
        routes.add("/api/records/20428976/files", b'[{"key": "a.tar", "size": 1}]')
        assert len(fetch_dump_files(make_client(local_server))) == 1

    def test_entry_without_key_is_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 key 的条目与非对象条目都跳过."""
        routes.add(
            "/api/records/20428976/files",
            b'{"entries": ["junk", {"size": 1}, {"key": "a.tar"}]}',
        )
        files = fetch_dump_files(make_client(local_server))
        assert len(files) == 1
        assert files[0].key == "a.tar"
        assert files[0].url == ""

    def test_wrong_typed_size(self, routes: Routes, local_server: LocalServer) -> None:
        """size 类型不对时归 0."""
        routes.add("/api/records/20428976/files", b'{"entries": [{"key": "a.tar", "size": true}]}')
        assert fetch_dump_files(make_client(local_server))[0].size == 0

    def test_missing_entries(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 entries 时抛错."""
        routes.add("/api/records/20428976/files", b'{"nope": 1}')
        with pytest.raises(FetchError, match="no entries"):
            fetch_dump_files(make_client(local_server))

    def test_custom_record_id(self, routes: Routes, local_server: LocalServer) -> None:
        """record_id 可换."""
        routes.add("/api/records/1/files", b'{"entries": []}')
        assert fetch_dump_files(make_client(local_server), record_id="1") == ()


class TestIterDump:
    """流式遍历 dump 分片."""

    def test_streams_records(self, routes: Routes, local_server: LocalServer) -> None:
        """tar 内 gz JSONL 逐行产出, 内存不随分片增长."""
        routes.add("/publication_3.tar", fixture_bytes(DUMP))
        found = list(
            iter_dump(make_client(local_server), "/publication_3.tar", endpoint=ZENODO_ENDPOINT)
        )
        assert len(found) == 2
        assert found[0].main_title == "Nanometre-scale thermometry in a living cell"
        assert found[0].pid("pmid") == ("23903748",)

    def test_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 到了就停."""
        routes.add("/publication_3.tar", fixture_bytes(DUMP))
        found = list(
            iter_dump(
                make_client(local_server), "/publication_3.tar", limit=1, endpoint=ZENODO_ENDPOINT
            )
        )
        assert len(found) == 1

    @pytest.mark.parametrize("limit", [0, -1])
    def test_nonpositive_limit(self, local_server: LocalServer, limit: int) -> None:
        """limit <= 0 时不发请求."""
        assert (
            list(
                iter_dump(
                    make_client(local_server), "/x.tar", limit=limit, endpoint=ZENODO_ENDPOINT
                )
            )
            == []
        )
        assert local_server.tracker.count() == 0

    def test_ignores_blank_lines(self, routes: Routes, local_server: LocalServer) -> None:
        """成员里的空行跳过."""
        body = gzip.compress(b'\n{"id": "a::1"}\n\n', mtime=0)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            info = tarfile.TarInfo("publication/part-0.json.gz")
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
        routes.add("/x.tar", buffer.getvalue())
        found = list(iter_dump(make_client(local_server), "/x.tar", endpoint=ZENODO_ENDPOINT))
        assert len(found) == 1
        assert found[0].id == "a::1"

    def test_ignores_non_json_members(self, routes: Routes, local_server: LocalServer) -> None:
        """tar 里非 ``.json.gz`` 的成员跳过."""
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            payload = b"hello"
            info = tarfile.TarInfo("publication/README.txt")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        routes.add("/x.tar", buffer.getvalue())
        assert list(iter_dump(make_client(local_server), "/x.tar", endpoint=ZENODO_ENDPOINT)) == []

    def test_empty_member_is_transient(self, routes: Routes, local_server: LocalServer) -> None:
        """成员解压后一行都没有 -> TransientError (多半是网关错误页)."""
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            payload = gzip.compress(b"", mtime=0)
            info = tarfile.TarInfo("publication/part-0.json.gz")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        routes.add("/x.tar", buffer.getvalue())
        with pytest.raises(TransientError, match="produced no lines"):
            list(iter_dump(make_client(local_server), "/x.tar", endpoint=ZENODO_ENDPOINT))

    def test_malformed_jsonl_line_is_skipped(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """坏行跳过, 好行照常产出."""
        body = gzip.compress(
            b'{"id": "a::1", "mainTitle": "good"}\nnot json\n{"id": "b::2"}\n', mtime=0
        )
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            info = tarfile.TarInfo("publication/part-0.json.gz")
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
        routes.add("/x.tar", buffer.getvalue())
        found = list(iter_dump(make_client(local_server), "/x.tar", endpoint=ZENODO_ENDPOINT))
        assert len(found) == 2
        assert found[0].id == "a::1"
        assert found[1].id == "b::2"


class TestParseResearchProduct:
    """记录解析 (公开给 ingest 复用)."""

    def test_matches_fixture(self) -> None:
        """与 fixture 的记录形状一致."""
        product = parse_research_product(product_record())
        assert product.main_title == "Nanometre-scale thermometry in a living cell"
        assert product.id.startswith("doi_dedup___::")

    def test_non_dict_record(self) -> None:
        """非对象记录抛错."""
        with pytest.raises(FetchError, match="not an object"):
            parse_research_product(["junk"])

    def test_language_as_string(self) -> None:
        """``language`` 是字符串时直接取."""
        assert parse_research_product({"id": "x", "language": "eng"}).language == "eng"
        assert parse_research_product({"id": "x", "language": None}).language is None

    def test_access_right_non_dict(self) -> None:
        """``bestAccessRight`` 非对象时归 None."""
        assert (
            parse_research_product({"id": "x", "bestAccessRight": "open"}).best_access_right is None
        )

    def test_pids_skip_non_dicts(self) -> None:
        """``pids`` 里混进非对象或空值条目时跳过."""
        product = parse_research_product(
            {
                "id": "x",
                "pids": [
                    "junk",
                    {"scheme": "doi"},
                    {"value": "1"},
                    {"scheme": "doi", "value": "d"},
                ],
            }
        )
        assert product.pids == (("doi", "d"),)

    def test_instances_non_dicts_skipped(self) -> None:
        """``instances`` 里混进非对象时跳过."""
        product = parse_research_product({"id": "x", "instances": ["junk", {"urls": ["u", 1]}]})
        assert product.fulltext_urls == ("u",)

    def test_original_ids_skip_non_strings(self) -> None:
        """``originalIds`` 里混进非字符串时跳过."""
        product = parse_research_product({"id": "x", "originalIds": ["a", 1, None]})
        assert product.original_ids == ("a",)

    def test_missing_optional_fields(self) -> None:
        """字段缺失时全部回退."""
        product = parse_research_product({"id": "x"})
        assert product.main_title is None
        assert product.pids == ()
        assert product.fulltext_urls == ()
        assert product.is_green is False
        assert product.best_access_right is None

    def test_record_is_frozen(self) -> None:
        """结果是 frozen dataclass."""
        product = parse_research_product({"id": "x"})
        with pytest.raises(AttributeError):
            product.__setattr__("id", "y")
