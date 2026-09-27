"""ncbi_api service 的测试.

离线: 8 份 JSON fixture 是真实响应 (ID Converter 的四种形态 + esearch 的四种)。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from tests.conftest import read_fixture

from pmhub.services.ncbi_api import (
    MAX_IDS,
    MAX_RETSTART,
    Caller,
    IdConvRecord,
    IdConvVersion,
    NcbiApiError,
    Paging,
    SearchQuery,
    SearchResult,
    convert_ids,
    iter_converted,
    iter_ids,
    search,
    search_count,
)
from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

IDCONV = "tests/fixtures/ncbi_idconv_versions.json"
PLAIN = "tests/fixtures/ncbi_idconv_plain.json"
MISSING = "tests/fixtures/ncbi_idconv_missing.json"
EMPTY = "tests/fixtures/ncbi_idconv_empty.json"
REJECTED = "tests/fixtures/ncbi_idconv_rejected.json"
ESEARCH_OK = "tests/fixtures/ncbi_esearch_ok.json"
ESEARCH_EMPTY = "tests/fixtures/ncbi_esearch_empty.json"
ESEARCH_RETSTART = "tests/fixtures/ncbi_esearch_retstart.json"
ESEARCH_BADDB = "tests/fixtures/ncbi_esearch_baddb.json"

IDCONV_ENDPOINT = "ncbi-idconv"
ESEARCH_ENDPOINT = "ncbi-eutils"
PMCID = "PMC12805672"
DOI = "10.1093/sysbio/syaf054"
DOI_ENCODED = "10.1093%2Fsysbio%2Fsyaf054"


def fixture_bytes(path: str) -> bytes:
    """fixture 原始字节."""
    return read_fixture(path)


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """指向本地服务端的客户端."""
    return HttpClient(
        {
            IDCONV_ENDPOINT: Endpoint(
                IDCONV_ENDPOINT, server.base_url, max_in_flight=2, retries=retries
            ),
            ESEARCH_ENDPOINT: Endpoint(
                ESEARCH_ENDPOINT, server.base_url, max_in_flight=2, retries=retries
            ),
        }
    )


class TestEndpoints:
    """端点常量."""

    def test_registered(self) -> None:
        """两个端点都带 3 rps 的保守限速."""
        assert ENDPOINTS["ncbi-idconv"].base_url == "https://pmc.ncbi.nlm.nih.gov"
        assert ENDPOINTS["ncbi-eutils"].base_url == "https://eutils.ncbi.nlm.nih.gov"
        assert ENDPOINTS["ncbi-idconv"].rate == 3.0
        assert ENDPOINTS["ncbi-eutils"].rate == 3.0


class TestConvertIds:
    """ID Converter."""

    def test_single_pmcid(self, routes: Routes, local_server: LocalServer) -> None:
        """单条 PMCID 转换."""
        path = f"/tools/idconv/api/v1/articles/?ids={PMCID}&format=json&versions=yes"
        routes.add(path, fixture_bytes(IDCONV))
        records = convert_ids(make_client(local_server), [PMCID], versions=True)
        assert len(records) == 1
        record = records[0]
        assert isinstance(record, IdConvRecord)
        assert record.pmid == "40795361"
        assert record.pmcid == PMCID
        assert record.doi == DOI
        assert record.requested_id == PMCID
        assert record.error is None
        assert record.found is True

    def test_versions_parsed(self, routes: Routes, local_server: LocalServer) -> None:
        """``versions=yes`` 的版本列表与 current 标志."""
        path = f"/tools/idconv/api/v1/articles/?ids={PMCID}&format=json&versions=yes"
        routes.add(path, fixture_bytes(IDCONV))
        records = convert_ids(make_client(local_server), [PMCID], versions=True)
        versions = records[0].versions
        assert len(versions) == 2
        assert all(isinstance(version, IdConvVersion) for version in versions)
        assert versions[0].current is True
        assert versions[1].current is False
        assert versions[1].mid == "NIHMS2177273"
        assert versions[0].mid is None

    def test_versions_absent_by_default(self, routes: Routes, local_server: LocalServer) -> None:
        """不传 versions 时源侧不给版本数组."""
        path = f"/tools/idconv/api/v1/articles/?ids={DOI_ENCODED}&format=json"
        routes.add(path, fixture_bytes(PLAIN))
        records = convert_ids(make_client(local_server), [DOI])
        assert records[0].versions == ()
        assert records[0].pmid == "40795361"

    def test_not_found_is_not_an_exception(self, routes: Routes, local_server: LocalServer) -> None:
        """未找到的 ID 产出记录而不是抛异常, 其余条目不受影响."""
        path = "/tools/idconv/api/v1/articles/?ids=40795361%2C99999999999&format=json"
        routes.add(path, fixture_bytes(MISSING))
        records = convert_ids(make_client(local_server), ["40795361", "99999999999"])
        assert len(records) == 2
        assert records[0].found is True
        assert records[1].found is False
        assert records[1].error == "Identifier not found in PMC"
        assert records[1].pmid == "99999999999"

    def test_empty_records(self, routes: Routes, local_server: LocalServer) -> None:
        """源侧回了空数组时不抛错."""
        routes.add("/tools/idconv/api/v1/articles/?ids=1&format=json", fixture_bytes(EMPTY))
        assert convert_ids(make_client(local_server), ["1"]) == ()

    def test_caller_parameters_go_into_the_query(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``tool`` / ``email`` 确实是可选参数, 不读环境变量."""
        path = f"/tools/idconv/api/v1/articles/?ids={PMCID}&format=json&tool=pmhub&email=a%40b.c"
        routes.add(path, fixture_bytes(PLAIN))
        convert_ids(make_client(local_server), [PMCID], caller=Caller(tool="pmhub", email="a@b.c"))
        assert local_server.tracker.count(path) == 1

    def test_empty_caller_adds_nothing(self, routes: Routes, local_server: LocalServer) -> None:
        """``Caller`` 全空时 query 里不出现这两个键."""
        path = f"/tools/idconv/api/v1/articles/?ids={PMCID}&format=json"
        routes.add(path, fixture_bytes(PLAIN))
        convert_ids(make_client(local_server), [PMCID], caller=Caller())
        assert local_server.tracker.count(path) == 1

    @pytest.mark.parametrize("count", [201, 500])
    def test_too_many_ids_raises_before_request(
        self, local_server: LocalServer, count: int
    ) -> None:
        """超过 200 个时客户端就抛 ValueError, **不发请求**."""
        with pytest.raises(ValueError, match="at most 200"):
            convert_ids(make_client(local_server), [str(i) for i in range(count)])
        assert local_server.tracker.count() == 0

    def test_exactly_max_ids_is_allowed(self, local_server: LocalServer) -> None:
        """正好 200 个是合法的 (边界)."""
        with pytest.raises(FetchError):  # 只关心它走到了网络层
            convert_ids(make_client(local_server), [str(i) for i in range(MAX_IDS)])
        assert local_server.tracker.count() == 1

    def test_mixed_types_raise_before_request(self, local_server: LocalServer) -> None:
        """混类型在客户端被拦下, 不发请求."""
        with pytest.raises(ValueError, match="cannot mix"):
            convert_ids(make_client(local_server), ["40795361", DOI])
        assert local_server.tracker.count() == 0

    def test_mixed_pmcid_and_pmid_raise(self, local_server: LocalServer) -> None:
        """PMCID + PMID 也是混类型."""
        with pytest.raises(ValueError, match="cannot mix"):
            convert_ids(make_client(local_server), [PMCID, "40795361"])

    def test_empty_input_raises(self, local_server: LocalServer) -> None:
        """空输入直接抛错."""
        with pytest.raises(ValueError, match="no identifiers"):
            convert_ids(make_client(local_server), [])
        assert local_server.tracker.count() == 0

    def test_whitespace_only_input_raises(self, local_server: LocalServer) -> None:
        """只有空白字符等于空输入."""
        with pytest.raises(ValueError, match="no identifiers"):
            convert_ids(make_client(local_server), ["  ", ""])

    def test_values_are_trimmed(self, routes: Routes, local_server: LocalServer) -> None:
        """入参两侧的空白被剥掉."""
        path = f"/tools/idconv/api/v1/articles/?ids={PMCID}&format=json"
        routes.add(path, fixture_bytes(PLAIN))
        convert_ids(make_client(local_server), [f"  {PMCID}  "])
        assert local_server.tracker.count(path) == 1

    def test_400_becomes_fetch_error(self, routes: Routes, local_server: LocalServer) -> None:
        """源侧的 400 冒泡为 FetchError (客户端校验之外的形态)."""
        path = "/tools/idconv/api/v1/articles/?ids=12345&format=json"
        routes.add(path, fixture_bytes(REJECTED)).fail(path, [400], body=fixture_bytes(REJECTED))
        with pytest.raises(FetchError) as exc:
            convert_ids(make_client(local_server), ["12345"])
        assert exc.value.status == 400

    def test_missing_records_array_is_an_error(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """响应里没有 records 数组时抛错, 不静默产出空."""
        routes.add("/tools/idconv/api/v1/articles/?ids=1&format=json", b'{"status":"ok"}')
        with pytest.raises(FetchError, match="no records array"):
            convert_ids(make_client(local_server), ["1"])

    def test_non_dict_payload_is_an_error(self, routes: Routes, local_server: LocalServer) -> None:
        """响应是数组时抛错."""
        routes.add("/tools/idconv/api/v1/articles/?ids=1&format=json", b"[1, 2]")
        with pytest.raises(FetchError, match="not an object"):
            convert_ids(make_client(local_server), ["1"])

    def test_malformed_entries_are_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """records 里混进非对象 / 版本里混进非对象时跳过."""
        payload = {
            "records": [
                "junk",
                {"pmcid": PMCID, "versions": ["junk", {"pmcid": "PMC1.1", "current": True}]},
                {"pmcid": PMCID, "versions": [{"no_pmcid": True}]},
            ]
        }
        routes.add("/tools/idconv/api/v1/articles/?ids=1&format=json", json.dumps(payload).encode())
        records = convert_ids(make_client(local_server), ["1"])
        assert len(records) == 2
        assert len(records[0].versions) == 1
        assert records[1].versions == ()

    def test_wrong_typed_fields_fall_back(self, routes: Routes, local_server: LocalServer) -> None:
        """类型不对时回退到零值."""
        payload: dict[str, object] = {
            "records": [
                {"pmid": True, "pmcid": 7, "doi": [], "mid": 3, "errmsg": 9, "requested-id": 1}
            ]
        }
        routes.add("/tools/idconv/api/v1/articles/?ids=1&format=json", json.dumps(payload).encode())
        records = convert_ids(make_client(local_server), ["1"])
        assert records[0].pmid is None
        assert records[0].pmcid is None
        assert records[0].error is None

    def test_record_is_frozen(self, routes: Routes, local_server: LocalServer) -> None:
        """结果是 frozen dataclass."""
        routes.add(f"/tools/idconv/api/v1/articles/?ids={PMCID}&format=json", fixture_bytes(PLAIN))
        record = convert_ids(make_client(local_server), [PMCID])[0]
        with pytest.raises(AttributeError):
            record.__setattr__("pmid", "1")


class TestIterConverted:
    """分批转换."""

    def test_chunks_over_max(self, routes: Routes, local_server: LocalServer) -> None:
        """超过 200 个时分两批请求."""
        first = [str(i) for i in range(MAX_IDS)]
        second = ["3000001"]
        routes.add(
            "/tools/idconv/api/v1/articles/?ids=" + "%2C".join(first) + "&format=json",
            fixture_bytes(EMPTY),
        )
        routes.add("/tools/idconv/api/v1/articles/?ids=3000001&format=json", fixture_bytes(EMPTY))
        list(iter_converted(make_client(local_server), [*first, *second]))
        assert local_server.tracker.count() == 2

    def test_empty_input_makes_no_request(self, local_server: LocalServer) -> None:
        """空列表不发请求."""
        assert list(iter_converted(make_client(local_server), [])) == []
        assert local_server.tracker.count() == 0

    def test_blank_chunk_is_skipped(self, local_server: LocalServer) -> None:
        """整块都是空字符串时不发请求."""
        assert list(iter_converted(make_client(local_server), ["", " "])) == []
        assert local_server.tracker.count() == 0


class TestSearch:
    """esearch."""

    def test_search_ok(self, routes: Routes, local_server: LocalServer) -> None:
        """正常响应解析出 count 与 idlist."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=3&retstart=0"
        routes.add(path, fixture_bytes(ESEARCH_OK))
        result = search(make_client(local_server), SearchQuery(db="pmc", term="x", retmax=3))
        assert isinstance(result, SearchResult)
        assert result.count == 6776
        assert result.retmax == 3
        assert result.retstart == 0
        assert result.ids == ("13596047", "13596689", "13596686")
        assert result.query_translation is not None

    def test_caller_in_query(self, routes: Routes, local_server: LocalServer) -> None:
        """``tool`` / ``email`` 进 query."""
        path = (
            "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=3&retstart=0"
            "&tool=pmhub&email=a%40b.c"
        )
        routes.add(path, fixture_bytes(ESEARCH_OK))
        search(
            make_client(local_server),
            SearchQuery(db="pmc", term="x", retmax=3),
            caller=Caller(tool="pmhub", email="a@b.c"),
        )
        assert local_server.tracker.count(path) == 1

    def test_empty_result(self, routes: Routes, local_server: LocalServer) -> None:
        """0 条命中不是错误."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=z&format=json&retmax=20&retstart=0"
        routes.add(path, fixture_bytes(ESEARCH_EMPTY))
        result = search(make_client(local_server), SearchQuery(db="pmc", term="z"))
        assert result.count == 0
        assert result.ids == ()

    @pytest.mark.parametrize("retmax", [-1, 10_001])
    def test_retmax_out_of_range(self, local_server: LocalServer, retmax: int) -> None:
        """retmax 越界抛 ValueError, 不发请求."""
        query = SearchQuery(db="pmc", term="x", retmax=retmax)
        with pytest.raises(ValueError, match="retmax"):
            search(make_client(local_server), query)
        assert local_server.tracker.count() == 0

    @pytest.mark.parametrize("retstart", [-1, MAX_RETSTART + 1])
    def test_retstart_out_of_range(self, local_server: LocalServer, retstart: int) -> None:
        """retstart 越界抛 ValueError (上限 9998 是源侧的硬限制)."""
        query = SearchQuery(db="pmc", term="x", retstart=retstart)
        with pytest.raises(ValueError, match="retstart"):
            search(make_client(local_server), query)
        assert local_server.tracker.count() == 0

    def test_error_in_body_becomes_ncbi_api_error(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """HTTP 200 + ``esearchresult.ERROR`` 是错误, 不是「0 条结果」."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=20&retstart=0"
        routes.add(path, fixture_bytes(ESEARCH_RETSTART))
        with pytest.raises(NcbiApiError, match="retstart"):
            search(make_client(local_server), SearchQuery(db="pmc", term="x"))

    def test_bad_db_is_an_error(self, routes: Routes, local_server: LocalServer) -> None:
        """非法 db 名同样走 ERROR 字段."""
        path = "/entrez/eutils/esearch.fcgi?db=nosuchdb&term=x&format=json&retmax=20&retstart=0"
        routes.add(path, fixture_bytes(ESEARCH_BADDB))
        with pytest.raises(NcbiApiError, match="Invalid db"):
            search(make_client(local_server), SearchQuery(db="nosuchdb", term="x"))

    def test_missing_esearchresult(self, routes: Routes, local_server: LocalServer) -> None:
        """响应缺 esearchresult 时抛错."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=20&retstart=0"
        routes.add(path, b'{"header":{}}')
        with pytest.raises(FetchError, match="no esearchresult"):
            search(make_client(local_server), SearchQuery(db="pmc", term="x"))

    def test_non_dict_payload(self, routes: Routes, local_server: LocalServer) -> None:
        """响应是数组时抛错."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=20&retstart=0"
        routes.add(path, b"[]")
        with pytest.raises(FetchError, match="not an object"):
            search(make_client(local_server), SearchQuery(db="pmc", term="x"))

    def test_wrong_typed_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """count 非数字时归 0; idlist 非数组时归空."""
        payload = {"esearchresult": {"count": "abc", "idlist": "broken", "retmax": True}}
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=20&retstart=0"
        routes.add(path, json.dumps(payload).encode())
        result = search(make_client(local_server), SearchQuery(db="pmc", term="x"))
        assert result.count == 0
        assert result.ids == ()
        assert result.retmax == 0

    def test_idlist_filters_non_strings(self, routes: Routes, local_server: LocalServer) -> None:
        """idlist 里混进非字符串时跳过."""
        payload = {"esearchresult": {"count": 2, "idlist": ["1", 2, None, "3"]}}
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=20&retstart=0"
        routes.add(path, json.dumps(payload).encode())
        result = search(make_client(local_server), SearchQuery(db="pmc", term="x"))
        assert result.ids == ("1", "3")

    def test_error_message_is_stripped(self, routes: Routes, local_server: LocalServer) -> None:
        """ERROR 首尾的空白被剥掉."""
        payload = {"esearchresult": {"ERROR": "  boom  "}}
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=20&retstart=0"
        routes.add(path, json.dumps(payload).encode())
        with pytest.raises(NcbiApiError, match=r"^boom$"):
            search(make_client(local_server), SearchQuery(db="pmc", term="x"))


class TestSearchCount:
    """只要命中数."""

    def test_count(self, routes: Routes, local_server: LocalServer) -> None:
        """retmax 被覆盖为 0."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=0&retstart=0"
        routes.add(path, fixture_bytes(ESEARCH_OK))
        assert search_count(make_client(local_server), SearchQuery(db="pmc", term="x")) == 6776


class TestIterIds:
    """分页遍历."""

    def _page(self, retstart: int, ids: list[str], count: int = 3) -> bytes:
        payload = {
            "esearchresult": {
                "count": str(count),
                "retmax": str(len(ids)),
                "retstart": str(retstart),
                "idlist": ids,
            }
        }
        return json.dumps(payload).encode()

    def test_pages_until_count_reached(self, routes: Routes, local_server: LocalServer) -> None:
        """按 retstart 翻到 count 为止."""
        base = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=2"
        routes.add(f"{base}&retstart=0", self._page(0, ["1", "2"]))
        routes.add(f"{base}&retstart=2", self._page(2, ["3"]))
        found = list(
            iter_ids(
                make_client(local_server),
                SearchQuery(db="pmc", term="x"),
                Paging(page_size=2),
            )
        )
        assert found == ["1", "2", "3"]
        assert local_server.tracker.count() == 2

    def test_limit_stops_early(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 到了就停, 不再发下一次请求."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=2&retstart=0"
        routes.add(path, self._page(0, ["1", "2"], count=10))
        found = list(
            iter_ids(
                make_client(local_server),
                SearchQuery(db="pmc", term="x"),
                Paging(page_size=2, limit=2),
            )
        )
        assert found == ["1", "2"]
        assert local_server.tracker.count() == 1

    @pytest.mark.parametrize("limit", [0, -1])
    def test_nonpositive_limit_makes_no_request(
        self, local_server: LocalServer, limit: int
    ) -> None:
        """limit <= 0 时不发请求."""
        found = list(
            iter_ids(
                make_client(local_server),
                SearchQuery(db="pmc", term="x"),
                Paging(limit=limit),
            )
        )
        assert found == []
        assert local_server.tracker.count() == 0

    def test_empty_first_page_stops(self, routes: Routes, local_server: LocalServer) -> None:
        """第一页就空时直接结束."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=2&retstart=0"
        routes.add(path, self._page(0, []))
        assert (
            list(
                iter_ids(
                    make_client(local_server),
                    SearchQuery(db="pmc", term="x"),
                    Paging(page_size=2),
                )
            )
            == []
        )

    def test_empty_page_with_zero_count_does_not_warn(
        self,
        routes: Routes,
        local_server: LocalServer,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """空页且 count 为 0 是正常结束, 不该记 warning."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=2&retstart=0"
        routes.add(path, self._page(0, [], count=0))
        with caplog.at_level("WARNING"):
            found = list(
                iter_ids(
                    make_client(local_server),
                    SearchQuery(db="pmc", term="x"),
                    Paging(page_size=2),
                )
            )
        assert found == []
        assert caplog.text == ""

    def test_empty_page_with_remaining_warns(
        self,
        routes: Routes,
        local_server: LocalServer,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """源侧中途返回空页但 count 说还有时记 warning 并结束."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=2&retstart=0"
        routes.add(path, self._page(0, [], count=5))
        with caplog.at_level("WARNING"):
            found = list(
                iter_ids(
                    make_client(local_server),
                    SearchQuery(db="pmc", term="x"),
                    Paging(page_size=2),
                )
            )
        assert found == []
        assert "source returned no ids" in caplog.text

    def test_retstart_cap_warns(
        self,
        routes: Routes,
        local_server: LocalServer,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """源侧翻不动时记 warning 并结束, 不抛异常."""
        base = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=2"
        # 每页都给满, count 永远说还有更多 —— 于是 retstart 会一路顶到上限
        for start in range(0, MAX_RETSTART + 2, 2):
            routes.add(f"{base}&retstart={start}", self._page(start, ["1", "2"], count=10**6))
        with caplog.at_level("WARNING"):
            found = list(
                iter_ids(
                    make_client(local_server),
                    SearchQuery(db="pmc", term="x"),
                    Paging(page_size=2),
                )
            )
        assert len(found) == MAX_RETSTART + 2
        assert "caps retstart" in caplog.text

    @pytest.mark.parametrize("page_size", [0, 10_001])
    def test_page_size_out_of_range(self, local_server: LocalServer, page_size: int) -> None:
        """page_size 越界抛 ValueError."""
        with pytest.raises(ValueError, match="page_size"):
            list(
                iter_ids(
                    make_client(local_server),
                    SearchQuery(db="pmc", term="x"),
                    Paging(page_size=page_size),
                )
            )
        assert local_server.tracker.count() == 0

    def test_propagates_ncbi_error(self, routes: Routes, local_server: LocalServer) -> None:
        """源侧错误照常冒泡."""
        path = "/entrez/eutils/esearch.fcgi?db=pmc&term=x&format=json&retmax=2&retstart=0"
        routes.add(path, fixture_bytes(ESEARCH_RETSTART))
        with pytest.raises(NcbiApiError):
            list(
                iter_ids(
                    make_client(local_server),
                    SearchQuery(db="pmc", term="x"),
                    Paging(page_size=2),
                )
            )
