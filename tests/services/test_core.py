"""core service 的测试.

离线: fixture 是真实响应 (含一次实测的「HTTP 200 + 后端 503」伪成功)。
"""

from __future__ import annotations

import json
import urllib.parse
from typing import TYPE_CHECKING

import pytest
from tests.conftest import read_fixture

from pmhub.services.core import (
    MAX_LIMIT,
    CoreSearchPage,
    CoreWork,
    get_work,
    iter_search,
    search_works,
)
from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient, TransientError

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

SEARCH = "tests/fixtures/core_search.json"
HOSTED = "tests/fixtures/core_search_hosted.json"
THROTTLED = "tests/fixtures/core_throttled.json"
NOTFOUND = "tests/fixtures/core_notfound.json"
BADROUTE = "tests/fixtures/core_badroute.json"

ENDPOINT = "core-api"
DOI = "10.1038/nature12373"


def fixture_bytes(path: str) -> bytes:
    """fixture 原始字节."""
    return read_fixture(path)


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """指向本地服务端的客户端."""
    return HttpClient(
        {ENDPOINT: Endpoint(ENDPOINT, server.base_url, max_in_flight=1, retries=retries)}
    )


def search_path(query: str, *, limit: int = MAX_LIMIT, offset: int = 0) -> str:
    """带尾斜杠的检索路径 (实测不带会 301), query 的编码与模块一致."""
    params = urllib.parse.urlencode({"q": query, "limit": limit, "offset": offset})
    return f"/v3/search/works/?{params}"


class TestEndpoint:
    """端点常量."""

    def test_registered_with_sliding_window(self) -> None:
        """⚠️ CORE 的限额是 **滑动窗口** 而不是令牌桶."""
        endpoint = ENDPOINTS[ENDPOINT]
        assert endpoint.base_url == "https://api.core.ac.uk"
        assert endpoint.window == (10, 600.0)
        assert endpoint.rate is None
        assert endpoint.max_in_flight == 1


class TestSearchWorks:
    """检索."""

    def test_page_with_total(self, routes: Routes, local_server: LocalServer) -> None:
        """总数与记录都解析出来."""
        routes.add(search_path(DOI, limit=1), fixture_bytes(SEARCH))
        page = search_works(make_client(local_server), DOI, limit=1)
        assert isinstance(page, CoreSearchPage)
        assert page.total_hits == 3
        assert page.offset == 0
        assert len(page.results) == 1

    def test_work_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """记录字段解析正确."""
        routes.add(search_path(DOI, limit=1), fixture_bytes(SEARCH))
        work = search_works(make_client(local_server), DOI, limit=1).results[0]
        assert isinstance(work, CoreWork)
        assert work.id == 72404683
        assert work.doi == DOI
        assert work.title == "Nanometre-scale thermometry in a living cell"
        assert work.year_published == 2013
        assert work.publisher == "Springer Science and Business Media LLC"
        assert "Crossref" in work.data_providers

    def test_placeholder_fulltext_is_kept_verbatim(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``fullText`` 的占位串原样保留 —— 别把它当正文, 也别丢掉源侧说的话."""
        routes.add(search_path(DOI, limit=1), fixture_bytes(SEARCH))
        work = search_works(make_client(local_server), DOI, limit=1).results[0]
        assert work.full_text == "Not available for public API users."

    def test_metadata_only_record_has_no_download(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """来自 Crossref 的记录没有自托管 PDF."""
        routes.add(search_path("x", limit=1), fixture_bytes(SEARCH))
        work = search_works(make_client(local_server), "x", limit=1).results[0]
        assert work.download_url is None
        assert work.has_fulltext is False

    def test_hosted_record_has_download_url(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """机构库记录带自托管 PDF 直链 —— 这是 CORE 的价值所在."""
        routes.add(search_path("curves", limit=2), fixture_bytes(HOSTED))
        page = search_works(make_client(local_server), "curves", limit=2)
        assert page.total_hits == 2
        hosted = page.results[0]
        assert hosted.download_url == "https://core.ac.uk/download/234834911.pdf"
        assert hosted.has_fulltext is True
        assert hosted.language == "en"
        assert hosted.source_fulltext_urls == ("https://core.ac.uk/download/234834911.pdf",)
        plain = page.results[1]
        assert plain.download_url is None

    def test_trailing_slash_is_used(self, routes: Routes, local_server: LocalServer) -> None:
        """路径必须带尾斜杠 —— 不带会被 301, 拿不到数据."""
        path = search_path("x", limit=1)
        assert path.startswith("/v3/search/works/?")
        routes.add(path, fixture_bytes(SEARCH))
        search_works(make_client(local_server), "x", limit=1)
        assert local_server.tracker.count(path) == 1

    def test_backend_503_in_body_is_transient(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """⚠️ HTTP 200 + ``Azure search failed`` 是配额用尽, 不是「0 条命中」."""
        routes.add(search_path("x", limit=1), fixture_bytes(THROTTLED))
        with pytest.raises(TransientError, match="quota exceeded"):
            search_works(make_client(local_server), "x", limit=1)

    def test_backend_overload_is_not_auto_retried(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """⚠️ **不自动重试**: 这个过载是 10 分钟的配额窗口, 十几秒的退避毫无意义.

        ``TransientError`` 是可重试的**信号**, 但节奏必须由调用方按窗口来。
        """
        path = search_path("x", limit=1)
        routes.add(path, fixture_bytes(SEARCH))
        routes.fail(path, [200], body=fixture_bytes(THROTTLED))
        client = HttpClient(
            {ENDPOINT: Endpoint(ENDPOINT, local_server.base_url, max_in_flight=1, retries=3)},
            sleep=lambda _s: None,
        )
        with pytest.raises(TransientError):
            search_works(client, "x", limit=1)
        assert local_server.tracker.count(path) == 1

    def test_other_message_is_not_retried(self, routes: Routes, local_server: LocalServer) -> None:
        """别的 ``message`` 是硬错误, 不重试."""
        routes.add(search_path("x", limit=1), fixture_bytes(BADROUTE))
        with pytest.raises(FetchError, match="error message") as exc:
            search_works(make_client(local_server), "x", limit=1)
        assert not isinstance(exc.value, TransientError)

    @pytest.mark.parametrize("limit", [0, -1, MAX_LIMIT + 1])
    def test_limit_out_of_range(self, local_server: LocalServer, limit: int) -> None:
        """limit 越界抛 ValueError, 不发请求."""
        with pytest.raises(ValueError, match="limit"):
            search_works(make_client(local_server), "x", limit=limit)
        assert local_server.tracker.count() == 0

    def test_negative_offset(self, local_server: LocalServer) -> None:
        """offset 为负抛 ValueError."""
        with pytest.raises(ValueError, match="offset"):
            search_works(make_client(local_server), "x", offset=-1)
        assert local_server.tracker.count() == 0

    def test_missing_results(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 results 数组时抛错."""
        routes.add(search_path("x", limit=1), b'{"totalHits": 0}')
        with pytest.raises(FetchError, match="no results array"):
            search_works(make_client(local_server), "x", limit=1)

    def test_non_dict_payload(self, routes: Routes, local_server: LocalServer) -> None:
        """响应是数组时抛错."""
        routes.add(search_path("x", limit=1), b"[]")
        with pytest.raises(FetchError, match="not an object"):
            search_works(make_client(local_server), "x", limit=1)


class TestIterSearch:
    """分页遍历."""

    def _page(self, total: int, ids: list[int], offset: int, limit: int = 2) -> bytes:
        return json.dumps(
            {
                "totalHits": total,
                "limit": limit,
                "offset": offset,
                "results": [{"id": core_id, "title": f"t{core_id}"} for core_id in ids],
            }
        ).encode()

    def test_pages_until_total(self, routes: Routes, local_server: LocalServer) -> None:
        """按 offset 翻到 total 为止."""
        routes.add(search_path("x", limit=2, offset=0), self._page(3, [1, 2], 0))
        routes.add(search_path("x", limit=2, offset=2), self._page(3, [3], 2))
        found = [work.id for work in iter_search(make_client(local_server), "x", limit=2)]
        assert found == [1, 2, 3]
        assert local_server.tracker.count() == 2

    def test_max_results_stops_early(self, routes: Routes, local_server: LocalServer) -> None:
        """max_results 到了就不再发请求."""
        routes.add(search_path("x", limit=2, offset=0), self._page(10, [1, 2], 0))
        found = [
            work.id for work in iter_search(make_client(local_server), "x", limit=2, max_results=2)
        ]
        assert found == [1, 2]
        assert local_server.tracker.count() == 1

    @pytest.mark.parametrize("max_results", [0, -5])
    def test_nonpositive_max_results(self, local_server: LocalServer, max_results: int) -> None:
        """max_results <= 0 时不发请求."""
        assert list(iter_search(make_client(local_server), "x", max_results=max_results)) == []
        assert local_server.tracker.count() == 0

    def test_empty_page_stops(self, routes: Routes, local_server: LocalServer) -> None:
        """空页结束."""
        routes.add(search_path("x", limit=2, offset=0), self._page(0, [], 0))
        assert list(iter_search(make_client(local_server), "x", limit=2)) == []

    def test_skips_records_without_integer_id(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """缺整数 id 的记录跳过, 其余照常产出."""
        body = json.dumps(
            {
                "totalHits": 3,
                "limit": 3,
                "offset": 0,
                "results": [{"id": "junk"}, {"id": True}, {"id": 7}],
            }
        ).encode()
        routes.add(search_path("x", limit=3, offset=0), body)
        routes.add(search_path("x", limit=3, offset=1), self._page(3, [], 1, limit=3))
        found = [work.id for work in iter_search(make_client(local_server), "x", limit=3)]
        assert found == [7]

    def test_propagates_overload(self, routes: Routes, local_server: LocalServer) -> None:
        """过载照常冒泡."""
        routes.add(search_path("x", limit=2, offset=0), fixture_bytes(THROTTLED))
        with pytest.raises(TransientError):
            list(iter_search(make_client(local_server), "x", limit=2))


class TestGetWork:
    """按 id 取单条."""

    def test_found(self, routes: Routes, local_server: LocalServer) -> None:
        """取到单条."""
        body = json.loads(fixture_bytes(SEARCH))["results"][0]
        routes.add("/v3/works/72404683", json.dumps(body).encode())
        work = get_work(make_client(local_server), 72404683)
        assert work is not None
        assert work.id == 72404683
        assert work.doi == DOI

    def test_not_found_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """源侧的 404 (空 message) 归为 None."""
        path = "/v3/works/99999999999"
        routes.add(path, fixture_bytes(NOTFOUND)).fail(path, [404], body=fixture_bytes(NOTFOUND))
        assert get_work(make_client(local_server), 99999999999) is None

    def test_other_404_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """非 404 的错误照常冒泡.

        ⚠️ ``/v3/works/doi:<DOI>`` 实测就是 404 ``No route found`` —— 这里用
        500 演示「不是 404 就冒泡」。
        """
        path = "/v3/works/1"
        routes.add(path, b"boom").fail(path, [500], body=b"boom")
        with pytest.raises(FetchError):
            get_work(make_client(local_server), 1)

    def test_non_dict_payload(self, routes: Routes, local_server: LocalServer) -> None:
        """响应不是对象时抛错."""
        routes.add("/v3/works/1", b"[]")
        with pytest.raises(FetchError, match="not an object"):
            get_work(make_client(local_server), 1)

    def test_record_without_id(self, routes: Routes, local_server: LocalServer) -> None:
        """记录缺 id 时归 None."""
        routes.add("/v3/works/1", b'{"title": "no id"}')
        assert get_work(make_client(local_server), 1) is None


class TestParsingRobustness:
    """畸形输入."""

    def test_wrong_typed_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """类型不对时回退到零值."""
        body = json.dumps(
            {
                "totalHits": "abc",
                "limit": True,
                "offset": 0,
                "results": [
                    {
                        "id": 1,
                        "doi": 5,
                        "title": [],
                        "abstract": None,
                        "yearPublished": True,
                        "downloadUrl": "",
                        "fullText": 0,
                        "language": {"code": "en"},
                        "sourceFulltextUrls": "broken",
                        "dataProviders": "broken",
                    },
                    "junk",
                ],
            }
        ).encode()
        routes.add(search_path("x", limit=2, offset=0), body)
        page = search_works(make_client(local_server), "x", limit=2)
        assert page.total_hits == 0
        assert page.limit == 0
        assert len(page.results) == 1
        work = page.results[0]
        assert work.doi is None
        assert work.title is None
        assert work.year_published is None
        assert work.download_url is None
        assert work.full_text is None
        assert work.language == "en"
        assert work.source_fulltext_urls == ()
        assert work.data_providers == ()

    def test_language_as_plain_string(self, routes: Routes, local_server: LocalServer) -> None:
        """``language`` 是字符串时也能取."""
        routes.add(
            search_path("x", limit=1, offset=0),
            json.dumps({"totalHits": 1, "results": [{"id": 1, "language": "pt"}]}).encode(),
        )
        work = search_works(make_client(local_server), "x", limit=1).results[0]
        assert work.language == "pt"

    def test_language_without_code(self, routes: Routes, local_server: LocalServer) -> None:
        """``language`` 对象里没有 code 时退回 name."""
        routes.add(
            search_path("x", limit=1, offset=0),
            json.dumps(
                {"totalHits": 1, "results": [{"id": 1, "language": {"name": "X"}}]}
            ).encode(),
        )
        assert search_works(make_client(local_server), "x", limit=1).results[0].language == "X"

    def test_providers_without_name(self, routes: Routes, local_server: LocalServer) -> None:
        """``dataProviders`` 里缺 name 的条目跳过."""
        routes.add(
            search_path("x", limit=1, offset=0),
            json.dumps(
                {
                    "totalHits": 1,
                    "results": [{"id": 1, "dataProviders": ["junk", {"id": 2}]}],
                }
            ).encode(),
        )
        assert search_works(make_client(local_server), "x", limit=1).results[0].data_providers == ()

    def test_record_is_frozen(self, routes: Routes, local_server: LocalServer) -> None:
        """结果是 frozen dataclass."""
        routes.add(search_path("x", limit=1, offset=0), fixture_bytes(SEARCH))
        work = search_works(make_client(local_server), "x", limit=1).results[0]
        with pytest.raises(AttributeError):
            work.__setattr__("doi", "x")

    def test_string_counts(self, routes: Routes, local_server: LocalServer) -> None:
        """``totalHits`` / ``limit`` / ``offset`` 是字符串时也能读."""
        routes.add(
            search_path("x", limit=1, offset=0),
            json.dumps(
                {"totalHits": "7", "limit": "1", "offset": "0", "results": [{"id": 1}]}
            ).encode(),
        )
        page = search_works(make_client(local_server), "x", limit=1)
        assert page.total_hits == 7
        assert page.limit == 1
        assert page.offset == 0

    def test_empty_message_is_not_an_error(self, routes: Routes, local_server: LocalServer) -> None:
        """空串 ``message`` 不算错误 (实测 404 的 body 就是 ``{"message":""}``)."""
        routes.add(
            search_path("x", limit=1, offset=0),
            json.dumps({"totalHits": 0, "results": [], "message": ""}).encode(),
        )
        page = search_works(make_client(local_server), "x", limit=1)
        assert page.total_hits == 0
        assert page.results == ()
