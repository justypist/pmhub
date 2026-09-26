"""OpenAlex service 的测试.

离线: jsonl fixture 是真实分区里裁出的记录 (含只有 4 个 ids 键的真实形态、
含 ``oai:pubmedcentral.nih.gov:`` 的 location、完全无 ID 的记录), API 用假客户端。
"""

from __future__ import annotations

import gzip
import json
from typing import TYPE_CHECKING, Any

import pytest
from tests.conftest import read_fixture

from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient, TransientError
from pmhub.services.openalex import (
    API_ENDPOINT,
    DELETED_IDS_PATH,
    MANIFEST_PATH,
    MAX_PER_PAGE,
    S3_ENDPOINT,
    OAIds,
    OALocation,
    OAWork,
    fetch_deleted_ids,
    fetch_manifest,
    get_work_by_doi,
    iter_partition,
    iter_works_by_ids,
    list_partitions,
    parse_oa_work,
)

if TYPE_CHECKING:
    from pathlib import Path

    from tests.services._server import LocalServer, Routes

FIXTURE = "tests/fixtures/openalex_works.jsonl.gz"
MANIFEST_FIXTURE = "tests/fixtures/openalex_manifest.json"
PART_A = "/data/jsonl/works/updated_date=2016-06-24/part_0000.gz"


def records() -> list[dict[str, Any]]:
    """fixture 里的原始记录."""
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def part_bytes(items: list[dict[str, Any]]) -> bytes:
    """把记录压成一个 part 字节."""
    body = "\n".join(json.dumps(item, ensure_ascii=False) for item in items) + "\n"
    return gzip.compress(body.encode(), mtime=0)


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """构造一个指向本地服务端的客户端."""
    return HttpClient(
        {
            S3_ENDPOINT: Endpoint(S3_ENDPOINT, server.base_url, max_in_flight=4, retries=retries),
            API_ENDPOINT: Endpoint(API_ENDPOINT, server.base_url, max_in_flight=2, retries=retries),
        }
    )


def route_works(routes: Routes, path: str = PART_A) -> None:
    """把 jsonl fixture 挂到某条 part 路径."""
    routes.add(path, read_fixture(FIXTURE))


class TestEndpoints:
    """端点常量."""

    def test_registered(self) -> None:
        """两个端点名都在预置表里."""
        assert ENDPOINTS[S3_ENDPOINT].base_url.endswith("openalex.s3.amazonaws.com")
        assert ENDPOINTS[API_ENDPOINT].base_url.endswith("api.openalex.org")

    def test_api_has_quota_and_s3_does_not(self) -> None:
        """API 有日配额与限速, 快照只受并发约束."""
        assert ENDPOINTS[API_ENDPOINT].daily_budget == 10_000
        assert ENDPOINTS[API_ENDPOINT].rate == 100.0
        assert ENDPOINTS[S3_ENDPOINT].daily_budget is None
        assert ENDPOINTS[S3_ENDPOINT].rate is None

    def test_per_page_cap(self) -> None:
        """源侧 per-page 上限实测 200."""
        assert MAX_PER_PAGE == 200


class TestFetchManifest:
    """manifest 解析."""

    def test_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """日期 / 记录数 / part 都取出."""
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        manifest = fetch_manifest(make_client(local_server))
        assert manifest.entity == "works"
        assert manifest.record_count == 476196327
        assert manifest.date == "2026-09-23"
        assert manifest.content_length == 659026072445
        assert len(manifest.files) == 1

    def test_partition_file(self, routes: Routes, local_server: LocalServer) -> None:
        """part 的分区名 / 路径 / 元信息正确."""
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        part = fetch_manifest(make_client(local_server)).files[0]
        assert part.partition == "updated_date=2016-06-24"
        assert part.dated == "2016-06-24"
        assert part.path == "data/jsonl/works/updated_date=2016-06-24/part_0000.gz"
        assert part.record_count == 1578

    def test_path_is_relative(self, routes: Routes, local_server: LocalServer) -> None:
        """part 路径不带 s3:// 前缀 (相对路径由端点补 origin)."""
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        part = fetch_manifest(make_client(local_server)).files[0]
        assert not part.path.startswith("s3://")
        assert not part.path.startswith("/")

    def test_not_object_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """manifest 不是对象时抛错."""
        routes.add(MANIFEST_PATH, b"[]")
        with pytest.raises(FetchError, match="not an object"):
            fetch_manifest(make_client(local_server))

    def test_missing_files_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 files 数组时抛错."""
        routes.add(MANIFEST_PATH, b'{"date": "2026-09-23"}')
        with pytest.raises(FetchError, match="no files array"):
            fetch_manifest(make_client(local_server))

    def test_bad_entries_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """坏条目跳过, 不中断."""
        payload = {
            "files": [
                "junk",
                {"meta": {}},
                {"url": "s3://openalex/data/jsonl/works/other.txt"},
                {"url": "s3://openalex/data/jsonl/works/updated_date=2026-09-22/part_0000.gz"},
                {
                    "url": "s3://openalex/data/jsonl/works/updated_date=2026-09-22/part_0001.gz",
                    "meta": {"content_length": "big", "record_count": 5},
                },
            ]
        }
        routes.add(MANIFEST_PATH, json.dumps(payload).encode())
        manifest = fetch_manifest(make_client(local_server))
        assert [item.path for item in manifest.files] == [
            "data/jsonl/works/updated_date=2026-09-22/part_0000.gz",
            "data/jsonl/works/updated_date=2026-09-22/part_0001.gz",
        ]
        assert manifest.files[1].size == 0
        assert manifest.files[1].record_count == 5

    def test_missing_scalar_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """顶层标量缺失时给零值."""
        routes.add(MANIFEST_PATH, b'{"files": []}')
        manifest = fetch_manifest(make_client(local_server))
        assert manifest.date == ""
        assert manifest.entity == ""
        assert manifest.record_count == 0
        assert manifest.content_length == 0


class TestListPartitions:
    """分区列举."""

    def test_sorted_and_deduped(self, routes: Routes, local_server: LocalServer) -> None:
        """分区名升序去重."""
        payload = {
            "files": [
                {"url": "s3://openalex/data/jsonl/works/updated_date=2026-09-22/part_0001.gz"},
                {"url": "s3://openalex/data/jsonl/works/updated_date=2016-06-24/part_0000.gz"},
                {"url": "s3://openalex/data/jsonl/works/updated_date=2026-09-22/part_0000.gz"},
            ]
        }
        routes.add(MANIFEST_PATH, json.dumps(payload).encode())
        assert list_partitions(make_client(local_server)) == (
            "updated_date=2016-06-24",
            "updated_date=2026-09-22",
        )

    def test_no_partitions(self, routes: Routes, local_server: LocalServer) -> None:
        """没有可识别的分区时给空元组."""
        routes.add(MANIFEST_PATH, b'{"files": [{"url": "s3://openalex/other"}]}')
        assert list_partitions(make_client(local_server)) == ()


class TestIterPartition:
    """分区流式遍历."""

    def test_yields_all_records(self, routes: Routes, local_server: LocalServer) -> None:
        """fixture 里每行都产出."""
        route_works(routes)
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        got = list(iter_partition(make_client(local_server), "updated_date=2016-06-24"))
        assert len(got) == len(records())
        assert all(isinstance(work, OAWork) for work in got)

    def test_ids_have_exactly_four_keys(self, routes: Routes, local_server: LocalServer) -> None:
        """真实的 ids 只有 openalex / doi / mag / pmid —— 没有 pmcid / arxiv."""
        route_works(routes)
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        for work in iter_partition(make_client(local_server), "updated_date=2016-06-24"):
            assert not hasattr(work.ids, "pmcid")
        assert set(OAIds.__dataclass_fields__) == {"openalex", "doi", "mag", "pmid"}

    def test_missing_ids_become_none(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 doi / pmid 的记录正确产出 None."""
        routes.add(PART_A, part_bytes([records()[-1]]))
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        work = next(iter_partition(make_client(local_server), "updated_date=2016-06-24"))
        assert work.ids.doi is None
        assert work.ids.pmid is None
        assert work.ids.mag is None
        assert work.ids.openalex == "https://openalex.org/W1"

    def test_openalex_id_property(self, routes: Routes, local_server: LocalServer) -> None:
        """openalex_id 剥掉 URL 前缀."""
        routes.add(PART_A, part_bytes([records()[-1]]))
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        work = next(iter_partition(make_client(local_server), "updated_date=2016-06-24"))
        assert work.openalex_id == "W1"

    def test_pubmedcentral_location_kept_but_not_converted(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``oai:pubmedcentral.nih.gov:`` 形式的 id 被识别, 但**不在这里转成 PMCID**."""
        route_works(routes)
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        works = [
            w
            for w in iter_partition(make_client(local_server), "updated_date=2016-06-24")
            if w.pmcid_oid
        ]
        assert works, "fixture 里应当有带 pubmedcentral location 的记录"
        first = works[0]
        assert first.pmcid_oid is not None
        assert first.pmcid_oid.startswith("oai:pubmedcentral.nih.gov:")
        assert not hasattr(first, "pmcid")

    def test_location_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """location 的 is_oa / pdf_url / license / version 都取出."""
        route_works(routes)
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        found = [
            loc
            for work in iter_partition(make_client(local_server), "updated_date=2016-06-24")
            for loc in work.locations
            if loc.pdf_url
        ]
        assert found
        assert any(loc.license for loc in found)
        assert all(isinstance(loc, OALocation) for loc in found)

    def test_non_dict_locations_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """locations 里混进非对象元素时跳过."""
        payload = {
            "id": "https://openalex.org/W9",
            "ids": {"openalex": "x"},
            "locations": ["junk", None],
        }
        routes.add(PART_A, part_bytes([payload]))
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        work = next(iter_partition(make_client(local_server), "updated_date=2016-06-24"))
        assert work.locations == ()
        assert work.best_oa_location is None

    def test_malformed_line_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """坏行跳过, 不让整条流断掉."""
        body = b'{"id": "https://openalex.org/W1", "ids": {"openalex": "x"}}\nnot json\n\n'
        routes.add(PART_A, gzip.compress(body, mtime=0))
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        works = list(iter_partition(make_client(local_server), "updated_date=2016-06-24"))
        assert len(works) == 1

    def test_empty_part_is_transient(self, routes: Routes, local_server: LocalServer) -> None:
        """解压后一行都没有时抛 TransientError (多半是网关错误页)."""
        routes.add(PART_A, gzip.compress(b"", mtime=0))
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        with pytest.raises(TransientError, match="empty partition"):
            list(iter_partition(make_client(local_server), "updated_date=2016-06-24"))

    def test_parts_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """parts=N 时最多读 N 个 part."""
        payload = {
            "files": [
                {"url": "s3://openalex/data/jsonl/works/updated_date=2016-06-24/part_0000.gz"},
                {"url": "s3://openalex/data/jsonl/works/updated_date=2016-06-24/part_0001.gz"},
            ]
        }
        routes.add(MANIFEST_PATH, json.dumps(payload).encode())
        routes.add(PART_A, part_bytes([records()[0]]))
        routes.add(
            "/data/jsonl/works/updated_date=2016-06-24/part_0001.gz", part_bytes([records()[1]])
        )
        assert (
            len(list(iter_partition(make_client(local_server), "updated_date=2016-06-24", parts=1)))
            == 1
        )

    def test_unknown_partition_falls_back_to_part_0000(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """分区不在 manifest 里时回退到 part_0000.gz."""
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        routes.add(
            "/data/jsonl/works/updated_date=2026-01-01/part_0000.gz", part_bytes([records()[0]])
        )
        got = list(iter_partition(make_client(local_server), "updated_date=2026-01-01"))
        assert len(got) == 1

    def test_manifest_unavailable_falls_back(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """manifest 拿不到时也回退到 part_0000, 不整体失败."""
        routes.add(PART_A, part_bytes([records()[0]]))
        got = list(iter_partition(make_client(local_server), "updated_date=2016-06-24"))
        assert len(got) == 1

    def test_returns_iterator(self, routes: Routes, local_server: LocalServer) -> None:
        """返回惰性迭代器."""
        route_works(routes)
        routes.add(MANIFEST_PATH, read_fixture(MANIFEST_FIXTURE))
        got = iter(iter_partition(make_client(local_server), "updated_date=2016-06-24"))
        assert not isinstance(got, list)
        assert next(got) is not None


class FakeApi:
    """假客户端: 按 URL 给预置的 API 响应."""

    def __init__(self, pages: list[bytes]) -> None:
        """绑定分页响应体."""
        self.pages = pages
        self.urls: list[str] = []

    def get_json(self, url: str, *, endpoint: str) -> object:  # noqa: ARG002
        """按顺序返回下一页; 用尽后返回空结果."""
        self.urls.append(url)
        index = len(self.urls) - 1
        if index >= len(self.pages):
            return {"results": [], "meta": {"next_cursor": None}}
        return json.loads(self.pages[index])


def as_transport(fake: FakeApi) -> Any:
    """把只有 get_json 的假实现交给 service."""
    return fake


def api_page(results: list[object], cursor: str | None) -> bytes:
    """构造一页 API 响应."""
    meta: dict[str, object] = {"count": len(results), "next_cursor": cursor}
    return json.dumps({"results": results, "meta": meta}).encode()


class TestIterWorksByIds:
    """按 ID 批量查询."""

    def test_rejects_pmcid_filter(self) -> None:
        """``pmcid`` 不是合法 filter (实测 ids.pmcid 恒空)."""
        fake = FakeApi([])
        with pytest.raises(ValueError, match="not a valid ids filter"):
            list(iter_works_by_ids(as_transport(fake), "pmcid", ["PMC1"]))

    def test_rejects_arxiv_filter(self) -> None:
        """``arxiv`` 不是合法 filter."""
        fake = FakeApi([])
        with pytest.raises(ValueError, match="not a valid ids filter"):
            list(iter_works_by_ids(as_transport(fake), "arxiv", ["1304.1068"]))

    def test_rejects_oversized_per_page(self) -> None:
        """per-page 超 200 时抛错."""
        fake = FakeApi([])
        with pytest.raises(ValueError, match="per_page"):
            list(iter_works_by_ids(as_transport(fake), "pmid", ["1"], per_page=201))

    def test_rejects_zero_per_page(self) -> None:
        """per-page 为 0 时抛错."""
        fake = FakeApi([])
        with pytest.raises(ValueError, match="per_page"):
            list(iter_works_by_ids(as_transport(fake), "pmid", ["1"], per_page=0))

    def test_batches_values(self) -> None:
        """值按 per_page 分批, 每批一个请求."""
        fake = FakeApi(
            [api_page([{"id": "https://openalex.org/W1", "ids": {"openalex": "x"}}], None)]
        )
        got = list(iter_works_by_ids(as_transport(fake), "pmid", ["1", "2", "3"], per_page=2))
        assert len(fake.urls) == 2
        assert "ids.pmid:1|2" in fake.urls[0]
        assert "ids.pmid:3" in fake.urls[1]
        assert len(got) == 1

    def test_empty_values_skipped(self) -> None:
        """空白值不发出请求."""
        fake = FakeApi([])
        assert list(iter_works_by_ids(as_transport(fake), "pmid", ["", ""])) == []
        assert fake.urls == []

    def test_follows_cursor(self) -> None:
        """按 next_cursor 翻页."""
        pages = [
            api_page([{"id": "https://openalex.org/W1", "ids": {"openalex": "x"}}], "c2"),
            api_page([{"id": "https://openalex.org/W2", "ids": {"openalex": "x"}}], None),
        ]
        fake = FakeApi(pages)
        got = list(iter_works_by_ids(as_transport(fake), "doi", ["10.1/a"]))
        assert [work.openalex_id for work in got] == ["W1", "W2"]
        assert len(fake.urls) == 2

    def test_stops_when_cursor_repeats(self) -> None:
        """cursor 不再前进时终止."""
        page = api_page([{"id": "https://openalex.org/W1", "ids": {"openalex": "x"}}], "*")
        fake = FakeApi([page, page, page])
        assert len(list(iter_works_by_ids(as_transport(fake), "doi", ["10.1/a"]))) == 1

    def test_malformed_payload_raises(self) -> None:
        """响应结构不对时抛 FetchError."""
        fake = FakeApi([b'{"meta": {}}'])
        with pytest.raises(FetchError, match="no results array"):
            list(iter_works_by_ids(as_transport(fake), "doi", ["10.1/a"]))

    def test_non_object_payload_raises(self) -> None:
        """响应是数组时抛 FetchError."""
        fake = FakeApi([b"[1, 2]"])
        with pytest.raises(FetchError, match="not an object"):
            list(iter_works_by_ids(as_transport(fake), "doi", ["10.1/a"]))

    def test_request_carries_select(self) -> None:
        """请求只 select 需要的字段 (单行可能很大)."""
        fake = FakeApi([api_page([], None)])
        list(iter_works_by_ids(as_transport(fake), "doi", ["10.1/a"]))
        assert "select=id,ids" in fake.urls[0]


class TestGetWorkByDoi:
    """单条查询."""

    def test_found(self, routes: Routes, local_server: LocalServer) -> None:
        """找到时解析成 OAWork."""
        payload = {
            "id": "https://openalex.org/W1",
            "ids": {"openalex": "https://openalex.org/W1", "doi": "https://doi.org/10.1/a"},
            "title": "t",
            "open_access": {"is_oa": True},
        }
        routes.add("/works/doi:10.1/a", json.dumps(payload).encode())
        work = get_work_by_doi(make_client(local_server), "10.1/a")
        assert work is not None
        assert work.ids.doi == "https://doi.org/10.1/a"
        assert work.is_oa is True

    def test_not_found_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """404 + ``Record not found`` 归为 None."""
        body = b'{"error": "Record not found", "message": "..."}'
        routes.add("/works/doi:10.1/nope", body).fail("/works/doi:10.1/nope", [404], body=body)
        assert get_work_by_doi(make_client(local_server), "10.1/nope") is None

    def test_other_404_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """404 但不是「记录不存在」的形状时冒泡."""
        body = b"<html>Not Found</html>"
        routes.add("/works/doi:10.1/x", body).fail("/works/doi:10.1/x", [404], body=body)
        with pytest.raises(FetchError):
            get_work_by_doi(make_client(local_server), "10.1/x")

    def test_500_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """500 照旧冒泡, 不降级成 None."""
        routes.add("/works/doi:10.1/y", b"{}").fail("/works/doi:10.1/y", [500])
        with pytest.raises(FetchError):
            get_work_by_doi(make_client(local_server), "10.1/y")

    def test_json_array_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """404 而体是 JSON 数组时冒泡."""
        body = b"[1, 2, 3]"
        routes.add("/works/doi:10.1/z", body).fail("/works/doi:10.1/z", [404], body=body)
        with pytest.raises(FetchError):
            get_work_by_doi(make_client(local_server), "10.1/z")

    def test_empty_body_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """404 而体为空时冒泡 (拿不到判据就不猜)."""
        routes.add("/works/doi:10.1/e", b"{}").fail("/works/doi:10.1/e", [404], body=b"")
        with pytest.raises(FetchError):
            get_work_by_doi(make_client(local_server), "10.1/e")


class TestFetchDeletedIds:
    """删除日志下载."""

    def test_streams_to_dest(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """下载到指定路径."""
        payload = b"work_id,deleted_date\nhttps://openalex.org/W1,2026-01-01\n"
        routes.add(DELETED_IDS_PATH, payload)
        dest = tmp_path / "deleted_ids.csv.gz"
        assert fetch_deleted_ids(make_client(local_server), dest) == dest
        assert dest.read_bytes() == payload

    def test_missing_bubbles(self, local_server: LocalServer, tmp_path: Path) -> None:
        """对象不在时冒泡."""
        with pytest.raises(FetchError):
            fetch_deleted_ids(make_client(local_server), tmp_path / "x.gz")


class TestParseWork:
    """单条解析."""

    def test_non_dict_raises(self) -> None:
        """记录不是对象时抛错."""
        with pytest.raises(FetchError, match="not an object"):
            parse_oa_work([1, 2, 3])

    def test_ids_not_a_dict(self) -> None:
        """ids 不是对象时全部给 None / 空串."""
        work = parse_oa_work({"id": "https://openalex.org/W1", "ids": "broken"})
        assert work.ids.openalex == ""
        assert work.ids.doi is None

    def test_open_access_not_a_dict(self) -> None:
        """open_access 不是对象时给 False / None."""
        work = parse_oa_work({"id": "https://openalex.org/W1"})
        assert work.is_oa is False
        assert work.oa_status is None

    def test_title_falls_back_to_display_name(self) -> None:
        """没有 title 时用 display_name."""
        work = parse_oa_work({"id": "https://openalex.org/W1", "display_name": "fallback"})
        assert work.title == "fallback"

    def test_id_falls_back_to_display_name(self) -> None:
        """没有 id 时用 display_name 兜底."""
        work = parse_oa_work({"display_name": "only-name"})
        assert work.id == "only-name"

    def test_bool_year_is_not_accepted(self) -> None:
        """publication_year 是布尔时给 None (布尔是 int 的子类)."""
        work = parse_oa_work({"id": "https://openalex.org/W1", "publication_year": True})
        assert work.publication_year is None

    def test_non_int_year_is_none(self) -> None:
        """publication_year 不是整数时给 None."""
        work = parse_oa_work({"id": "https://openalex.org/W1", "publication_year": "2020"})
        assert work.publication_year is None

    def test_empty_strings_become_none(self) -> None:
        """空字符串归成 None (源会用空串表示缺失)."""
        work = parse_oa_work({"id": "https://openalex.org/W1", "ids": {"openalex": "x", "doi": ""}})
        assert work.ids.doi is None

    def test_locations_not_a_list(self) -> None:
        """locations 不是数组时给空元组."""
        work = parse_oa_work({"id": "https://openalex.org/W1", "locations": {"a": 1}})
        assert work.locations == ()

    def test_location_booleans(self) -> None:
        """location 的 is_oa 只认真布尔."""
        work = parse_oa_work(
            {
                "id": "https://openalex.org/W1",
                "locations": [{"id": "x", "is_oa": "true"}, {"id": "y", "is_oa": True}],
            }
        )
        assert work.locations[0].is_oa is False
        assert work.locations[1].is_oa is True

    def test_real_record_round_trips(self) -> None:
        """真实记录的字段都落到 OAWork 上."""
        raw = next(item for item in records() if item.get("locations"))
        work = parse_oa_work(raw)
        assert work.id == raw["id"]
        assert work.oa_status == raw["open_access"]["oa_status"]
        assert len(work.locations) == len(raw["locations"])
