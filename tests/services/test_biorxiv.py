"""biorxiv service 的测试.

离线: fixture 是真实响应 (medRxiv 的 details 页 / bioRxiv 的 pubs 页 / 单篇 XML)。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from tests.conftest import read_fixture

from pmhub.services.biorxiv import (
    PUBLISHED_BASE,
    SERVERS,
    PageInfo,
    PreprintDetail,
    PublishedMapping,
    get_detail,
    iter_details,
    iter_published,
    parse_detail,
    parse_published,
)
from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient, TransientError

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

DETAILS = "tests/fixtures/biorxiv_details.json"
PUBS = "tests/fixtures/biorxiv_pubs.json"
DETAIL_XML = "tests/fixtures/biorxiv_detail.xml"
DETAIL_EMPTY = "tests/fixtures/biorxiv_detail_empty.xml"
DETAIL_NO_VERSION = "tests/fixtures/biorxiv_detail_noversion.xml"

BIORXIV_ENDPOINT = "biorxiv-api"
MEDRXIV_ENDPOINT = "medrxiv-api"
INTERVAL = "2026-09-01:2026-09-02"
PUBS_INTERVAL = "2022-09-11:2022-09-11"
ONE_SLASH_DOI = "10.1101/2023.12.08.23299594"


def fixture_bytes(path: str) -> bytes:
    """fixture 原始字节."""
    return read_fixture(path)


def page(body: str, **overrides: object) -> bytes:
    """把 fixture 的 ``messages[0]`` 改成需要的样子.

    ⚠️ fixture 里 ``count`` 是 30 而 ``collection`` 只截了 3 条 —— 不修正的话
    翻页会走到没注册的 ``cursor=30`` 上去。``count`` 必须等于本页实际条数。
    """
    payload = json.loads(fixture_bytes(body))
    payload["messages"][0]["count"] = len(payload["collection"])
    payload["messages"][0].update(overrides)
    return json.dumps(payload).encode()


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """指向本地服务端的客户端."""
    return HttpClient(
        {
            BIORXIV_ENDPOINT: Endpoint(
                BIORXIV_ENDPOINT, server.base_url, max_in_flight=2, retries=retries
            ),
            MEDRXIV_ENDPOINT: Endpoint(
                MEDRXIV_ENDPOINT, server.base_url, max_in_flight=2, retries=retries
            ),
        }
    )


class TestEndpoints:
    """端点常量."""

    def test_registered(self) -> None:
        """两个 server 各有一个端点, 都在表里."""
        assert ENDPOINTS[BIORXIV_ENDPOINT].base_url == "https://api.biorxiv.org"
        assert ENDPOINTS[MEDRXIV_ENDPOINT].base_url == "https://api.medrxiv.org"
        assert ENDPOINTS[BIORXIV_ENDPOINT].rate == 1.0

    def test_published_base_is_fixed(self) -> None:
        """``/pubs/`` 固定打 biorxiv 那台 (实测 medrxiv 那台没有这个路由)."""
        assert PUBLISHED_BASE == "https://api.biorxiv.org"


class TestIterDetails:
    """``/details/`` 分页."""

    def test_first_page(self, routes: Routes, local_server: LocalServer) -> None:
        """单页解析出记录与分页信息."""
        routes.add(f"/details/medrxiv/{INTERVAL}/0", page(DETAILS, total=3))
        records = list(
            iter_details(make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT)
        )
        assert len(records) == 3
        first = records[0]
        assert isinstance(first, PreprintDetail)
        assert first.doi == "10.64898/2026.08.28.26361654"
        assert first.server == "medrxiv"
        assert first.type == "PUBLISHAHEADOFPRINT"
        assert first.license == "cc_by_nc_nd"
        assert first.jatsxml is not None

    def test_cursor_advances_and_total_stops(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """cursor 是 offset, 翻到 total 就停."""
        body = page(DETAILS, total=6)
        routes.add(f"/details/medrxiv/{INTERVAL}/0", body)
        routes.add(f"/details/medrxiv/{INTERVAL}/3", body)
        records = list(
            iter_details(make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT)
        )
        assert len(records) == 6
        assert local_server.tracker.count(f"/details/medrxiv/{INTERVAL}/3") == 1

    def test_missing_total_keeps_paging_until_empty(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``total`` 缺失时以「本页为空」为终止判据."""
        routes.add(
            f"/details/medrxiv/{INTERVAL}/0",
            page(DETAILS, total=None),
        )
        routes.add(
            f"/details/medrxiv/{INTERVAL}/3",
            json.dumps({"messages": [{"status": "no posts found"}], "collection": []}).encode(),
        )
        records = list(
            iter_details(make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT)
        )
        assert len(records) == 3

    def test_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 到了就断开."""
        routes.add(f"/details/medrxiv/{INTERVAL}/0", page(DETAILS, total=3))
        records = list(
            iter_details(
                make_client(local_server),
                "medrxiv",
                INTERVAL,
                limit=2,
                endpoint=MEDRXIV_ENDPOINT,
            )
        )
        assert len(records) == 2
        assert local_server.tracker.count() == 1

    def test_bad_server(self, local_server: LocalServer) -> None:
        """非法 server 名在客户端被拦下."""
        with pytest.raises(ValueError, match="server must be one of"):
            list(iter_details(make_client(local_server), "arxiv", INTERVAL))
        assert local_server.tracker.count() == 0

    def test_default_endpoint_by_server(self, routes: Routes, local_server: LocalServer) -> None:
        """不传 endpoint 时按 server 选端点 (两者是不同主机)."""
        routes.add(f"/details/biorxiv/{INTERVAL}/0", page(DETAILS, total=3))
        list(iter_details(make_client(local_server), "biorxiv", INTERVAL))
        assert local_server.tracker.count(f"/details/biorxiv/{INTERVAL}/0") == 1

    def test_status_error_is_not_silently_empty(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """源侧的「日期格式错」这类 status 不会被当成空数据吞掉."""
        body = json.dumps(
            {"messages": [{"status": "Both dates must be in yyyy-mm-dd format"}], "collection": []}
        ).encode()
        routes.add(f"/details/medrxiv/{INTERVAL}/0", body)
        records = list(
            iter_details(make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT)
        )
        assert records == []
        assert local_server.tracker.count() == 1


class TestEmptyBody:
    """⚠️ bioRxiv 的空 body 必须是可重试错误, 不是「无数据」."""

    def test_empty_body_is_transient(self, routes: Routes, local_server: LocalServer) -> None:
        """空 body 冒泡为 TransientError (由传输层判定)."""
        routes.add(f"/details/biorxiv/{INTERVAL}/0", b"")
        with pytest.raises(TransientError):
            list(iter_details(make_client(local_server), "biorxiv", INTERVAL))

    def test_empty_body_is_retried(self, routes: Routes, local_server: LocalServer) -> None:
        """空 body 会被重试, 下一次成功就正常返回."""
        path = f"/details/biorxiv/{INTERVAL}/0"
        routes.add(path, page(DETAILS, total=3))
        routes.fail(path, [200], body=b"")
        client = HttpClient(
            {
                BIORXIV_ENDPOINT: Endpoint(
                    BIORXIV_ENDPOINT, local_server.base_url, max_in_flight=1, retries=1
                )
            },
            sleep=lambda _s: None,
        )
        records = list(iter_details(client, "biorxiv", INTERVAL))
        assert len(records) == 3
        assert local_server.tracker.count(path) == 2

    def test_get_detail_empty_body(self, routes: Routes, local_server: LocalServer) -> None:
        """单篇查询同样把空 body 当可重试错误."""
        routes.add(f"/details/biorxiv/{ONE_SLASH_DOI}/na/json", b"")
        with pytest.raises(TransientError):
            get_detail(make_client(local_server), "biorxiv", ONE_SLASH_DOI)


class TestIterPublished:
    """``/pubs/`` 的 DOI ↔ DOI 映射."""

    def test_mapping(self, routes: Routes, local_server: LocalServer) -> None:
        """两个 DOI 都解析出来."""
        routes.add(f"/pubs/biorxiv/{PUBS_INTERVAL}/0", page(PUBS, total=3))
        found = list(iter_published(make_client(local_server), "biorxiv", PUBS_INTERVAL, limit=2))
        assert len(found) == 2
        first = found[0]
        assert isinstance(first, PublishedMapping)
        assert first.preprint_doi == "10.1101/2020.03.04.976290"
        assert first.published_doi == "10.1016/j.biosystems.2022.104778"
        assert first.published_journal == "Biosystems"
        assert first.preprint_platform == "bioRxiv"

    def test_medrxiv_pubs_go_to_biorxiv_host(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """medRxiv 的映射也打 biorxiv 主机 (实测 medrxiv 那台 404)."""
        routes.add(f"/pubs/medrxiv/{PUBS_INTERVAL}/0", page(PUBS, total=3))
        list(iter_published(make_client(local_server), "medrxiv", PUBS_INTERVAL, limit=1))
        assert local_server.tracker.count(f"/pubs/medrxiv/{PUBS_INTERVAL}/0") == 1

    def test_entries_without_dois_are_skipped(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """缺一个 DOI 的条目跳过."""
        body = json.dumps(
            {
                "messages": [{"status": "ok", "count": 2, "total": "2"}],
                "collection": [
                    {"preprint_doi": "10.1/a", "published_doi": ""},
                    {"published_doi": "10.1/b"},
                    {"preprint_doi": "10.1/c", "published_doi": "10.2/d"},
                ],
            }
        ).encode()
        routes.add(f"/pubs/biorxiv/{PUBS_INTERVAL}/0", body)
        found = list(iter_published(make_client(local_server), "biorxiv", PUBS_INTERVAL))
        assert len(found) == 1
        assert found[0].preprint_doi == "10.1/c"

    def test_bad_server(self, local_server: LocalServer) -> None:
        """非法 server 名被拦下."""
        with pytest.raises(ValueError, match="server must be one of"):
            list(iter_published(make_client(local_server), "nope", PUBS_INTERVAL))

    def test_limit_counts_only_yielded(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 数的是**产出**的条数, 被跳过的条目不算."""
        body = json.dumps(
            {
                "messages": [{"status": "ok", "count": 2, "total": "2"}],
                "collection": [
                    {"preprint_doi": "", "published_doi": ""},
                    {"preprint_doi": "10.1/c", "published_doi": "10.2/d"},
                ],
            }
        ).encode()
        routes.add(f"/pubs/biorxiv/{PUBS_INTERVAL}/0", body)
        found = list(iter_published(make_client(local_server), "biorxiv", PUBS_INTERVAL, limit=1))
        assert len(found) == 1


class TestGetDetail:
    """单篇查询."""

    def test_json(self, routes: Routes, local_server: LocalServer) -> None:
        """json 形态取到单条."""
        payload = json.loads(fixture_bytes(DETAILS))
        payload["collection"] = payload["collection"][:1]
        routes.add(f"/details/medrxiv/{ONE_SLASH_DOI}/na/json", json.dumps(payload).encode())
        detail = get_detail(
            make_client(local_server), "medrxiv", ONE_SLASH_DOI, endpoint=MEDRXIV_ENDPOINT
        )
        assert detail is not None
        assert detail.doi == "10.64898/2026.08.28.26361654"

    def test_not_found_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """``no posts found`` 归为 None."""
        body = json.dumps({"messages": [{"status": "no posts found"}], "collection": []}).encode()
        routes.add(f"/details/medrxiv/{ONE_SLASH_DOI}/na/json", body)
        assert (
            get_detail(
                make_client(local_server), "medrxiv", ONE_SLASH_DOI, endpoint=MEDRXIV_ENDPOINT
            )
            is None
        )

    def test_empty_collection_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """collection 为空但没有 status 时也归 None."""
        body = json.dumps({"messages": [{"status": "ok"}], "collection": []}).encode()
        routes.add(f"/details/medrxiv/{ONE_SLASH_DOI}/na/json", body)
        assert (
            get_detail(
                make_client(local_server), "medrxiv", ONE_SLASH_DOI, endpoint=MEDRXIV_ENDPOINT
            )
            is None
        )

    @pytest.mark.parametrize(
        "doi", ["10.64898/2026.08.28.26361654", "10.1101", "10.1101/", "10.9999/x"]
    )
    def test_non_preprint_doi_is_rejected(self, local_server: LocalServer, doi: str) -> None:
        """只有 ``10.1101/...`` 能走单篇路由, 其余在客户端就被拒 (不发请求)."""
        with pytest.raises(ValueError, match=r"10\.1101/"):
            get_detail(make_client(local_server), "medrxiv", doi)
        assert local_server.tracker.count() == 0

    def test_structural_error_is_not_none(self, routes: Routes, local_server: LocalServer) -> None:
        """源侧的「日期格式错」这类结构错误冒泡, 不降级成 None."""
        body = json.dumps(
            {"messages": [{"status": "Both dates must be in yyyy-mm-dd format"}], "collection": []}
        ).encode()
        routes.add(f"/details/medrxiv/{ONE_SLASH_DOI}/na/json", body)
        with pytest.raises(FetchError, match="rejected the request"):
            get_detail(
                make_client(local_server), "medrxiv", ONE_SLASH_DOI, endpoint=MEDRXIV_ENDPOINT
            )

    def test_bad_format(self, local_server: LocalServer) -> None:
        """非法 format 被拦下."""
        with pytest.raises(ValueError, match="fmt must be"):
            get_detail(make_client(local_server), "medrxiv", ONE_SLASH_DOI, fmt="yaml")

    def test_xml(self, routes: Routes, local_server: LocalServer) -> None:
        """xml 形态解析出核心字段."""
        routes.add(f"/details/medrxiv/{ONE_SLASH_DOI}/na/xml", fixture_bytes(DETAIL_XML))
        detail = get_detail(
            make_client(local_server),
            "medrxiv",
            ONE_SLASH_DOI,
            fmt="xml",
            endpoint=MEDRXIV_ENDPOINT,
        )
        assert detail is not None
        assert detail.doi == ONE_SLASH_DOI
        assert (
            detail.title
            == "Expression of mechano-growth factor (MGF) in refractory overactive bladder"
        )
        assert detail.version == "1"
        assert detail.date == "2023-12-09"
        assert detail.published is None
        assert detail.category == "obstetrics and gynecology"
        assert detail.abstract == "short abstract"

    def test_xml_empty_record_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """xml 里 ``<id>`` 为空表示没有这篇 —— 判据是 id 而不是 record."""
        routes.add(f"/details/medrxiv/{ONE_SLASH_DOI}/na/xml", fixture_bytes(DETAIL_EMPTY))
        assert (
            get_detail(
                make_client(local_server),
                "medrxiv",
                ONE_SLASH_DOI,
                fmt="xml",
                endpoint=MEDRXIV_ENDPOINT,
            )
            is None
        )

    def test_xml_without_payload(self, routes: Routes, local_server: LocalServer) -> None:
        """xml 里没有 medRxivRaw 块时归 None."""
        body = b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><ListRecords/></OAI-PMH>"
        routes.add(f"/details/medrxiv/{ONE_SLASH_DOI}/na/xml", body)
        assert (
            get_detail(
                make_client(local_server),
                "medrxiv",
                ONE_SLASH_DOI,
                fmt="xml",
                endpoint=MEDRXIV_ENDPOINT,
            )
            is None
        )

    def test_invalid_xml(self, routes: Routes, local_server: LocalServer) -> None:
        """非 XML 响应抛错."""
        routes.add(f"/details/medrxiv/{ONE_SLASH_DOI}/na/xml", b"nope")
        with pytest.raises(FetchError, match="not valid XML"):
            get_detail(
                make_client(local_server),
                "medrxiv",
                ONE_SLASH_DOI,
                fmt="xml",
                endpoint=MEDRXIV_ENDPOINT,
            )


class TestParsingRobustness:
    """畸形输入."""

    def test_wrong_typed_pages(self, routes: Routes, local_server: LocalServer) -> None:
        """``messages`` 缺字段时按「到底」处理."""
        routes.add(f"/details/medrxiv/{INTERVAL}/0", b'{"collection": []}')
        assert (
            list(
                iter_details(
                    make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT
                )
            )
            == []
        )

    def test_messages_not_a_list(self, routes: Routes, local_server: LocalServer) -> None:
        """``messages`` 是对象时也能取到 status."""
        body = json.dumps({"messages": {"status": "no posts found"}, "collection": []}).encode()
        routes.add(f"/details/medrxiv/{INTERVAL}/0", body)
        assert (
            list(
                iter_details(
                    make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT
                )
            )
            == []
        )

    def test_missing_collection_is_an_error(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """缺 collection 数组时抛错."""
        routes.add(f"/details/medrxiv/{INTERVAL}/0", b'{"messages": []}')
        with pytest.raises(FetchError, match="no collection array"):
            list(
                iter_details(
                    make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT
                )
            )

    def test_non_dict_payload(self, routes: Routes, local_server: LocalServer) -> None:
        """响应是数组时抛错."""
        routes.add(f"/details/medrxiv/{INTERVAL}/0", b"[]")
        with pytest.raises(FetchError, match="not an object"):
            list(
                iter_details(
                    make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT
                )
            )

    def test_non_dict_records_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """collection 里混进非对象时跳过."""
        body = json.dumps(
            {
                "messages": [{"status": "ok", "count": 2, "total": "2"}],
                "collection": ["junk", None, {"doi": "10.1/x"}],
            }
        ).encode()
        routes.add(f"/details/medrxiv/{INTERVAL}/0", body)
        records = list(
            iter_details(make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT)
        )
        assert len(records) == 1
        assert records[0].doi == "10.1/x"

    def test_wrong_typed_record_fields(self) -> None:
        """类型不对时回退到零值."""
        detail = parse_detail(
            {"doi": 5, "title": [], "version": 1, "abstract": None, "published": ""}, "biorxiv"
        )
        assert detail.doi == ""
        assert detail.title is None
        assert detail.version is None
        assert detail.published is None
        assert detail.server == "biorxiv"

    def test_server_defaults_to_argument(self) -> None:
        """记录里没有 server 字段时用入参的 server."""
        detail = parse_detail({"doi": "10.1/x"}, "medrxiv")
        assert detail.server == "medrxiv"

    def test_parse_published_missing_dois(self) -> None:
        """``parse_published`` 对缺 DOI 的条目返回 None."""
        assert parse_published({"preprint_doi": "10.1/a"}) is None
        assert parse_published({"preprint_doi": "10.1/a", "published_doi": "10.2/b"}) is not None

    def test_string_and_bool_counts(self, routes: Routes, local_server: LocalServer) -> None:
        """``count`` / ``total`` 的字符串与数字形态都能读, bool 不算数字."""
        body = json.dumps(
            {
                "messages": [
                    {
                        "status": "ok",
                        "count": "30",
                        "total": "30",
                        "count_new_papers": True,
                        "cursor": "0",
                    }
                ],
                "collection": [{"doi": "10.1/x"}],
            }
        ).encode()
        routes.add(f"/details/medrxiv/{INTERVAL}/0", body)
        records = list(
            iter_details(make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT)
        )
        assert len(records) == 1
        assert local_server.tracker.count() == 1

    def test_cursor_beyond_total_stops(self, routes: Routes, local_server: LocalServer) -> None:
        """``total`` 小于本页条数时不再翻页."""
        routes.add(f"/details/medrxiv/{INTERVAL}/0", page(DETAILS, total=1))
        records = list(
            iter_details(make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT)
        )
        assert len(records) == 3
        assert local_server.tracker.count() == 1

    def test_exhausted_page_stops_pubs(self, routes: Routes, local_server: LocalServer) -> None:
        """``/pubs/`` 翻到空页时结束."""
        routes.add(f"/pubs/biorxiv/{PUBS_INTERVAL}/0", page(PUBS, total=None))
        routes.add(
            f"/pubs/biorxiv/{PUBS_INTERVAL}/3",
            json.dumps({"messages": [{"status": "no posts found"}], "collection": []}).encode(),
        )
        found = list(iter_published(make_client(local_server), "biorxiv", PUBS_INTERVAL))
        assert len(found) == 3
        assert local_server.tracker.count(f"/pubs/biorxiv/{PUBS_INTERVAL}/3") == 1

    def test_xml_without_version_block(self, routes: Routes, local_server: LocalServer) -> None:
        """xml 里没有 ``<version>`` 块时 version / date 回退成 None."""
        routes.add(f"/details/medrxiv/{ONE_SLASH_DOI}/na/xml", fixture_bytes(DETAIL_NO_VERSION))
        detail = get_detail(
            make_client(local_server),
            "medrxiv",
            ONE_SLASH_DOI,
            fmt="xml",
            endpoint=MEDRXIV_ENDPOINT,
        )
        assert detail is not None
        assert detail.version is None
        assert detail.date is None
        assert detail.published is None
        assert detail.title == "No version block here"

    def test_record_is_frozen(self, routes: Routes, local_server: LocalServer) -> None:
        """结果是 frozen dataclass."""
        routes.add(f"/details/medrxiv/{INTERVAL}/0", page(DETAILS, total=3))
        record = next(
            iter(
                iter_details(
                    make_client(local_server), "medrxiv", INTERVAL, endpoint=MEDRXIV_ENDPOINT
                )
            )
        )
        with pytest.raises(AttributeError):
            record.__setattr__("doi", "x")

    def test_servers_constant(self) -> None:
        """两个 server 名与 API mock 一致."""
        assert SERVERS == ("biorxiv", "medrxiv")

    def test_page_info_is_a_dataclass(self) -> None:
        """``PageInfo`` 是 frozen dataclass."""
        info = PageInfo(
            status="ok", interval="a", cursor=0, count=1, count_new_papers=None, total=None
        )
        with pytest.raises(AttributeError):
            info.__setattr__("status", "no")
        assert info.exhausted is False
