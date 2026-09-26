"""Unpaywall service 的测试.

离线: 三份 fixture 是真实响应 (bronze 有 4 个 location / gold 有 5 个 / closed)。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from tests.conftest import read_fixture

from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient
from pmhub.services.unpaywall import (
    DAILY_QUOTA,
    ENDPOINT,
    InvalidEmail,
    OaLocation,
    UnpaywallRecord,
    get_by_doi,
)

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

BRONZE = "tests/fixtures/unpaywall_bronze.json"
GOLD = "tests/fixtures/unpaywall_gold.json"
CLOSED = "tests/fixtures/unpaywall_closed.json"
NATURE_DOI = "10.1038/nature12373"
PLOS_DOI = "10.1186/s13059-014-0550-8"
EMAIL = "typist@example.org"


def fixture_bytes(path: str) -> bytes:
    """fixture 原始字节."""
    return read_fixture(path)


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """构造一个指向本地服务端的客户端."""
    return HttpClient(
        {ENDPOINT: Endpoint(ENDPOINT, server.base_url, max_in_flight=2, retries=retries)}
    )


def route(routes: Routes, doi: str, path: str, *, email: str = EMAIL) -> None:
    """把 fixture 挂到 ``/<doi>?email=...``."""
    routes.add(f"/{doi}?email={email}", fixture_bytes(path))


class TestEndpoint:
    """端点常量."""

    def test_registered_with_daily_quota(self) -> None:
        """端点带 10 万/天的硬配额."""
        assert ENDPOINTS[ENDPOINT].base_url.endswith("api.unpaywall.org")
        assert ENDPOINTS[ENDPOINT].daily_budget == DAILY_QUOTA == 100_000
        assert ENDPOINTS[ENDPOINT].rate is not None

    def test_module_does_not_read_env(self) -> None:
        """email 由调用方传入, service 不读环境变量 (契约 §3.3)."""
        source = read_fixture("src/pmhub/services/unpaywall.py").decode()
        assert "os.environ" not in source
        assert "getenv" not in source


class TestGetByDoi:
    """单 DOI 查询."""

    def test_bronze_record(self, routes: Routes, local_server: LocalServer) -> None:
        """bronze 记录解析正确."""
        route(routes, NATURE_DOI, BRONZE)
        record = get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)
        assert record is not None
        assert isinstance(record, UnpaywallRecord)
        assert record.doi == NATURE_DOI
        assert record.is_oa is True
        assert record.oa_status == "bronze"
        assert record.data_standard == 2
        assert record.has_repository_copy is True
        assert record.journal_is_in_doaj is False

    def test_best_location_pdf_url(self, routes: Routes, local_server: LocalServer) -> None:
        """``best_oa_location.url_for_pdf`` 取出 (实测就是出版商直链)."""
        route(routes, NATURE_DOI, BRONZE)
        record = get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)
        assert record is not None
        assert record.pdf_url == "https://www.nature.com/articles/nature12373.pdf"
        assert record.best_oa_location is not None
        assert record.best_oa_location.host_type == "publisher"

    def test_all_locations_kept(self, routes: Routes, local_server: LocalServer) -> None:
        """全部 location 都保留, 不止 best."""
        route(routes, NATURE_DOI, BRONZE)
        record = get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)
        assert record is not None
        assert len(record.oa_locations) == 4
        assert all(isinstance(location, OaLocation) for location in record.oa_locations)

    def test_repository_fallback_available(self, routes: Routes, local_server: LocalServer) -> None:
        """能拿到另一个可下载副本 (实测至少一条仓储版)."""
        route(routes, NATURE_DOI, BRONZE)
        record = get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)
        assert record is not None
        assert record.oa_locations
        assert any(location.is_repository for location in record.oa_locations)
        assert record.repository_pdf_urls

    def test_repository_urls_deduped(self, routes: Routes, local_server: LocalServer) -> None:
        """仓储版 PDF 链接去重且保持源顺序."""
        route(routes, NATURE_DOI, BRONZE)
        record = get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)
        assert record is not None
        urls = record.repository_pdf_urls
        assert len(urls) == len(set(urls))

    def test_gold_record(self, routes: Routes, local_server: LocalServer) -> None:
        """gold 记录解析正确."""
        route(routes, PLOS_DOI, GOLD)
        record = get_by_doi(make_client(local_server), PLOS_DOI, email=EMAIL)
        assert record is not None
        assert record.oa_status == "gold"
        assert record.is_oa is True
        assert len(record.oa_locations) == 5

    def test_closed_record(self, routes: Routes, local_server: LocalServer) -> None:
        """closed 记录: is_oa 为假, 没有 location."""
        route(routes, "10.1016/j.tree.2010.01.001", CLOSED)
        record = get_by_doi(make_client(local_server), "10.1016/j.tree.2010.01.001", email=EMAIL)
        assert record is not None
        assert record.is_oa is False
        assert record.oa_status == "closed"
        assert record.oa_locations == ()
        assert record.best_oa_location is None
        assert record.pdf_url is None
        assert record.repository_pdf_urls == ()

    def test_first_oa_location(self, routes: Routes, local_server: LocalServer) -> None:
        """``first_oa_location`` 也取出."""
        route(routes, NATURE_DOI, BRONZE)
        record = get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)
        assert record is not None
        assert record.first_oa_location is not None

    def test_updated_fields_are_absent(self, routes: Routes, local_server: LocalServer) -> None:
        """``updated`` 不进入 dataclass —— location 上的那个实测恒为 'deprecated'."""
        route(routes, NATURE_DOI, BRONZE)
        record = get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)
        assert record is not None
        assert "updated" not in UnpaywallRecord.__dataclass_fields__
        assert "updated" not in OaLocation.__dataclass_fields__
        # fixture 里确实有这两个字段, 只是都被丢掉了
        raw = json.loads(fixture_bytes(BRONZE))
        assert raw["best_oa_location"]["updated"] == "deprecated"
        assert raw["oa_locations"][0]["updated"] == "deprecated"
        assert isinstance(raw["updated"], str)

    def test_not_found_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """404 归为 None (该 DOI 没记录)."""
        routes.add(f"/10.9/nope?email={EMAIL}", b"nope").fail(f"/10.9/nope?email={EMAIL}", [404])
        assert get_by_doi(make_client(local_server), "10.9/nope", email=EMAIL) is None

    def test_404_body_is_not_parsed_as_record(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """404 的 HTML 体不会被当成记录 (实测 404 回的是 HTML 页)."""
        body = b"<!doctype html><html><h1>Not Found</h1></html>"
        routes.add(f"/10.9/x?email={EMAIL}", body).fail(f"/10.9/x?email={EMAIL}", [404], body=body)
        assert get_by_doi(make_client(local_server), "10.9/x", email=EMAIL) is None

    def test_server_error_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """500 照旧冒泡."""
        routes.add(f"/{NATURE_DOI}?email={EMAIL}", b"{}").fail(
            f"/{NATURE_DOI}?email={EMAIL}", [500]
        )
        with pytest.raises(FetchError):
            get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)

    def test_json_array_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """响应是数组时抛错, 不返回 None."""
        routes.add(f"/{NATURE_DOI}?email={EMAIL}", b"[1, 2]")
        with pytest.raises(FetchError, match="not an object"):
            get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)


class TestEmailHandling:
    """邮箱是必填参数, 且 422 要能诊断."""

    @pytest.mark.parametrize("email", ["", "not-an-email", "no-at-sign.example.com"])
    def test_missing_or_bad_email_raises_before_request(
        self, local_server: LocalServer, email: str
    ) -> None:
        """邮箱不合格时抛 ValueError, 且**不发出请求**."""
        with pytest.raises(ValueError, match="real email"):
            get_by_doi(make_client(local_server), NATURE_DOI, email=email)
        assert local_server.tracker.count() == 0

    def test_422_is_a_distinct_error(self, routes: Routes, local_server: LocalServer) -> None:
        """422 (假邮箱) 冒泡为 InvalidEmail, 不被当成「未找到」."""
        body = json.dumps(
            {
                "HTTP_status_code": 422,
                "error": True,
                "message": "Please use your own email address in API calls.",
            }
        ).encode()
        routes.add(f"/{NATURE_DOI}?email=someone@made-up.invalid", body).fail(
            f"/{NATURE_DOI}?email=someone@made-up.invalid", [422], body=body
        )
        with pytest.raises(InvalidEmail) as exc:
            get_by_doi(make_client(local_server), NATURE_DOI, email="someone@made-up.invalid")
        assert exc.value.status == 422
        assert b"Please use your own email" in exc.value.body

    def test_422_is_not_none(self, routes: Routes, local_server: LocalServer) -> None:
        """422 绝不会被降级成「没找到」."""
        routes.add(f"/{NATURE_DOI}?email=x@y.z", b"{}").fail(
            f"/{NATURE_DOI}?email=x@y.z", [422], body=b"{}"
        )
        with pytest.raises(InvalidEmail):
            get_by_doi(make_client(local_server), NATURE_DOI, email="x@y.z")

    def test_email_is_in_the_url(self, routes: Routes, local_server: LocalServer) -> None:
        """邮箱进了 query 参数 (源侧校验真实性)."""
        route(routes, NATURE_DOI, BRONZE, email="real@person.edu")
        get_by_doi(make_client(local_server), NATURE_DOI, email="real@person.edu")
        assert local_server.tracker.count(f"/{NATURE_DOI}?email=real@person.edu") == 1


class TestParsingRobustness:
    """畸形 / 缺字段的响应."""

    def test_missing_optional_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """字段缺失时回退, 不抛错."""
        routes.add(f"/10.1/minimal?email={EMAIL}", b'{"doi": "10.1/minimal", "is_oa": false}')
        record = get_by_doi(make_client(local_server), "10.1/minimal", email=EMAIL)
        assert record is not None
        assert record.oa_status is None
        assert record.oa_locations == ()
        assert record.best_oa_location is None
        assert record.data_standard is None

    def test_wrong_typed_fields_fall_back(self, routes: Routes, local_server: LocalServer) -> None:
        """类型不对时回退到零值."""
        payload = {
            "doi": 5,
            "is_oa": "yes",
            "oa_status": 7,
            "data_standard": True,
            "has_repository_copy": 1,
            "journal_is_in_doaj": "true",
            "journal_is_oa": None,
            "oa_locations": "broken",
        }
        routes.add(f"/10.1/bad?email={EMAIL}", json.dumps(payload).encode())
        record = get_by_doi(make_client(local_server), "10.1/bad", email=EMAIL)
        assert record is not None
        assert record.doi == ""
        assert record.is_oa is False
        assert record.oa_status is None
        assert record.data_standard is None
        assert record.has_repository_copy is False
        assert record.journal_is_in_doaj is False
        assert record.journal_is_oa is False
        assert record.oa_locations == ()

    def test_non_dict_location_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """location 里混进非对象元素时跳过."""
        payload = {
            "doi": "10.1/mix",
            "is_oa": True,
            "oa_locations": ["junk", None, {"url_for_pdf": "u"}],
        }
        routes.add(f"/10.1/mix?email={EMAIL}", json.dumps(payload).encode())
        record = get_by_doi(make_client(local_server), "10.1/mix", email=EMAIL)
        assert record is not None
        assert len(record.oa_locations) == 1
        assert record.oa_locations[0].url_for_pdf == "u"

    def test_empty_strings_become_none(self, routes: Routes, local_server: LocalServer) -> None:
        """空串归成 None."""
        payload = {"doi": "10.1/e", "oa_status": "", "oa_locations": [{"url_for_pdf": ""}]}
        routes.add(f"/10.1/e?email={EMAIL}", json.dumps(payload).encode())
        record = get_by_doi(make_client(local_server), "10.1/e", email=EMAIL)
        assert record is not None
        assert record.oa_status is None
        assert record.oa_locations[0].url_for_pdf is None

    def test_repository_without_pdf_is_not_in_fallback(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """仓储版但没有 pdf_url 的条目不进回退链."""
        payload = {
            "doi": "10.1/r",
            "oa_locations": [
                {"host_type": "repository", "url_for_pdf": None, "url_for_landing_page": "l"},
                {"host_type": "repository", "url_for_pdf": "p"},
            ],
        }
        routes.add(f"/10.1/r?email={EMAIL}", json.dumps(payload).encode())
        record = get_by_doi(make_client(local_server), "10.1/r", email=EMAIL)
        assert record is not None
        assert record.repository_pdf_urls == ("p",)

    def test_publisher_location_not_in_fallback(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """出版商直链不算「仓储副本」."""
        payload = {
            "doi": "10.1/p",
            "oa_locations": [{"host_type": "publisher", "url_for_pdf": "p"}],
        }
        routes.add(f"/10.1/p?email={EMAIL}", json.dumps(payload).encode())
        record = get_by_doi(make_client(local_server), "10.1/p", email=EMAIL)
        assert record is not None
        assert record.repository_pdf_urls == ()

    def test_location_is_frozen(self) -> None:
        """结果是 frozen dataclass."""
        location = OaLocation(
            url_for_pdf=None,
            url_for_landing_page=None,
            host_type="repository",
            version=None,
            license=None,
            evidence=None,
        )
        with pytest.raises(AttributeError):
            location.__setattr__("host_type", "publisher")

    def test_record_is_frozen(self, routes: Routes, local_server: LocalServer) -> None:
        """记录也是 frozen."""
        route(routes, NATURE_DOI, BRONZE)
        record = get_by_doi(make_client(local_server), NATURE_DOI, email=EMAIL)
        assert record is not None
        with pytest.raises(AttributeError):
            record.__setattr__("is_oa", False)

    def test_repository_urls_helper_without_best(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """没有 best location 时 pdf_url 给 None, 但回退链仍可用."""
        payload = {
            "doi": "10.1/n",
            "is_oa": True,
            "oa_locations": [{"host_type": "repository", "url_for_pdf": "https://repo/x.pdf"}],
        }
        routes.add(f"/10.1/n?email={EMAIL}", json.dumps(payload).encode())
        record = get_by_doi(make_client(local_server), "10.1/n", email=EMAIL)
        assert record is not None
        assert record.pdf_url is None
        assert record.repository_pdf_urls == ("https://repo/x.pdf",)
