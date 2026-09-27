"""PubMed 配套文件 service 的测试.

全部离线, 用 gz fixture。
"""

from __future__ import annotations

import gzip
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest

from pmhub.services.ncbi_ftp import (
    DELETED_PMIDS_PATH,
    ENDPOINT,
    ID_LIST_PATH,
    PMC_IDS_PATH,
    PmcIdRow,
    download_pmc_ids,
    fetch_deleted_pmids,
    fetch_id_list,
    iter_pmc_ids,
    last_modified,
)
from pmhub.services.net import Endpoint, FetchError, HttpClient

if TYPE_CHECKING:
    from pathlib import Path

    from tests.services._server import LocalServer, Routes

    from pmhub.services.net import HttpTransport

PMC_FIXTURE = "tests/fixtures/pmc_ids.csv.gz"
ID_LIST_FIXTURE = "tests/fixtures/pubmed_id_list.txt.gz"
DELETED_FIXTURE = "tests/fixtures/deleted_pmids.txt.gz"


def read(path: str) -> bytes:
    """读取 fixture 原始字节."""
    with open(path, "rb") as fh:  # noqa: PTH123
        return fh.read()


def make_client(server: LocalServer, *, retries: int = 3) -> HttpClient:
    """构造一个指向本地服务端的客户端."""
    endpoints = {ENDPOINT: Endpoint(ENDPOINT, server.base_url, max_in_flight=4, retries=retries)}
    return HttpClient(endpoints)


def route_all(routes: Routes) -> None:
    """把三个 fixture 挂到各自路径."""
    routes.add(PMC_IDS_PATH, read(PMC_FIXTURE))
    routes.add(ID_LIST_PATH, read(ID_LIST_FIXTURE))
    routes.add(DELETED_PMIDS_PATH, read(DELETED_FIXTURE))


class TestPaths:
    """三个文件的实际位置."""

    def test_pmc_ids_lives_under_pub_pmc(self) -> None:
        """PMC-ids.csv.gz 在 /pub/pmc/ 下."""
        assert PMC_IDS_PATH == "/pub/pmc/PMC-ids.csv.gz"

    def test_aux_files_live_under_pubmed(self) -> None:
        """两个小清单实际在 /pubmed/ 下, 不在 /pub/pmc/ 下 (实测 404)."""
        assert ID_LIST_PATH == "/pubmed/id_list.txt.gz"
        assert DELETED_PMIDS_PATH == "/pubmed/deleted.pmids.gz"

    def test_single_endpoint(self) -> None:
        """三个文件同属一个 host, 共用一个端点."""
        assert ENDPOINT == "ncbi-bulk"


class TestDownloadPmcIds:
    """``--online`` 用的下载入口 (在线取数与离线解析分家的落点)."""

    def test_streams_to_dest_with_resume(self, tmp_path: Path) -> None:
        """走 ``stream_to`` (断点续传), 落点是调用方给的路径."""

        class Fake:
            def __init__(self) -> None:
                self.calls: list[tuple[str, Path, str, bool]] = []

            def stream_to(
                self, url: str, dest: Path, *, endpoint: str, resume: bool = True
            ) -> Path:
                self.calls.append((url, dest, endpoint, resume))
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"x")
                return dest

        fake = Fake()
        dest = tmp_path / "pmc_ids.csv.gz"
        got = download_pmc_ids(cast("HttpTransport", fake), dest)
        assert got == dest
        assert fake.calls == [(PMC_IDS_PATH, dest, ENDPOINT, True)]


class TestIterPmcIds:
    """主表解析."""

    @pytest.fixture
    def client(self, routes: Routes, local_server: LocalServer) -> HttpClient:
        """挂好 fixture 的客户端."""
        route_all(routes)
        return make_client(local_server)

    def test_parses_twelve_columns(self, client: HttpClient) -> None:
        """12 列全部解析出来."""
        first = next(iter(iter_pmc_ids(client)))
        assert first == PmcIdRow(
            journal_title="Breast Cancer Res",
            issn="1465-5411",
            eissn="1465-542X",
            year="2000",
            volume="3",
            issue="1",
            page="55",
            doi="10.1186/bcr271",
            pmcid="PMC13900",
            pmid="11250746",
            manuscript_id=None,
            release_date="live",
        )

    def test_header_not_yielded(self, client: HttpClient) -> None:
        """表头不算一行数据."""
        rows = list(iter_pmc_ids(client))
        assert all(r.journal_title != "Journal Title" for r in rows)

    def test_manuscript_id_present(self, client: HttpClient) -> None:
        """Manuscript Id 有值时为 NIHMS 形态."""
        rows = list(iter_pmc_ids(client))
        assert (
            PmcIdRow(
                journal_title="Breast Cancer Res",
                issn="1465-5411",
                eissn="1465-542X",
                year="2000",
                volume="3",
                issue="1",
                page="61",
                doi="10.1186/bcr272",
                pmcid="PMC13901",
                pmid="11250747",
                manuscript_id="NIHMS2177273",
                release_date="live",
            )
            in rows
        )

    def test_missing_manuscript_id_is_none(self, client: HttpClient) -> None:
        """多数行的 Manuscript Id 为空, 产出 None."""
        rows = list(iter_pmc_ids(client))
        assert any(r.manuscript_id is None for r in rows)

    def test_release_date_keeps_raw_string(self, client: HttpClient) -> None:
        """Release Date 保留原始字符串, 实测取值是 'live' 而不是日期."""
        rows = list(iter_pmc_ids(client))
        assert {r.release_date for r in rows} == {"live"}
        assert all(isinstance(r.release_date, str) for r in rows)

    def test_empty_doi_is_none(self, client: HttpClient) -> None:
        """DOI 为空时产出 None."""
        rows = list(iter_pmc_ids(client))
        no_doi = [r for r in rows if r.journal_title == "J NoDoi"]
        assert len(no_doi) == 1
        assert no_doi[0].doi is None

    def test_all_empty_ids_still_a_row(self, client: HttpClient) -> None:
        """三个 ID 全空的行仍然产出, 不丢行."""
        rows = list(iter_pmc_ids(client))
        blank = [r for r in rows if r.journal_title == "J NoIds"]
        assert len(blank) == 1
        assert blank[0].pmcid is None
        assert blank[0].pmid is None
        assert blank[0].doi is None

    def test_doi_is_not_normalized(self, client: HttpClient) -> None:
        """DOI 原样返回 (URL 形式不剥离) —— 归一是 ingest 的职责."""
        rows = list(iter_pmc_ids(client))
        assert any(r.doi == "https://doi.org/10.1000/xyz" for r in rows)

    def test_limit_stops_early(self, client: HttpClient) -> None:
        """limit=N 时最多产出 N 行, 且不做多余的整文件读取."""
        assert len(list(iter_pmc_ids(client, limit=2))) == 2

    def test_limit_zero_reads_nothing(self, client: HttpClient, local_server: LocalServer) -> None:
        """limit=0 时不发请求."""
        assert list(iter_pmc_ids(client, limit=0)) == []
        assert local_server.tracker.count() == 0

    def test_negative_limit_raises(self, client: HttpClient) -> None:
        """负数 limit 是编程错误."""
        with pytest.raises(ValueError, match="limit"):
            list(iter_pmc_ids(client, limit=-1))

    def test_limit_disconnects_early(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 生效时不会读完整个响应体."""
        rows = [
            ",".join(
                ["J", "1", "2", "2024", "1", "1", "1", f"10.1/{i}", f"PMC{i}", f"{i}", "", "live"]
            )
            for i in range(100_000)
        ]
        payload = (
            "Journal Title,ISSN,eISSN,Year,Volume,Issue,Page,DOI,PMCID,PMID,Manuscript Id,Release Date\n"
            + "\n".join(rows)
            + "\n"
        ).encode()
        routes.add(PMC_IDS_PATH, gzip.compress(payload, mtime=0))
        client = make_client(local_server)
        got = list(iter_pmc_ids(client, limit=1000))
        assert len(got) == 1000
        assert local_server.tracker.bytes_sent < len(payload) // 2

    def test_field_count_mismatch_row_skipped(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """列数不对的行被跳过, 不影响其余行."""
        payload = (
            b"Journal Title,ISSN,eISSN,Year,Volume,Issue,Page,DOI,PMCID,PMID,Manuscript Id,Release Date\n"
            b"J,1,2,2024,1,1,1,10.1/a,PMC1,1,,live\n"
            b"broken,row\n"
            b"K,1,2,2024,1,1,1,10.1/b,PMC2,2,,live\n"
        )
        routes.add(PMC_IDS_PATH, gzip.compress(payload, mtime=0))
        rows = list(iter_pmc_ids(make_client(local_server)))
        assert [r.pmcid for r in rows] == ["PMC1", "PMC2"]

    def test_unexpected_header_does_not_abort(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """表头变了也只是告警, 照旧按列位解析."""
        payload = (
            b"journal,issn,eissn,year,volume,issue,page,doi,pmcid,pmid,mid,release\n"
            b"J,1,2,2024,1,1,1,10.1/a,PMC1,1,,live\n"
        )
        routes.add(PMC_IDS_PATH, gzip.compress(payload, mtime=0))
        rows = list(iter_pmc_ids(make_client(local_server)))
        assert rows[0].pmcid == "PMC1"
        assert rows[0].release_date == "live"

    def test_empty_response_body_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """响应体为空 (可重试的失败) 会冒泡, 不静默产出空结果."""
        routes.add(PMC_IDS_PATH, b"").fail(PMC_IDS_PATH, [204])
        with pytest.raises(FetchError):
            list(iter_pmc_ids(make_client(local_server, retries=0)))


class TestFetchDeletedPmids:
    """删除记录."""

    @pytest.fixture
    def client(self, routes: Routes, local_server: LocalServer) -> HttpClient:
        """挂好 fixture 的客户端."""
        route_all(routes)
        return make_client(local_server)

    def test_returns_frozenset(self, client: HttpClient) -> None:
        """返回 frozenset[str]."""
        got = fetch_deleted_pmids(client)
        assert isinstance(got, frozenset)
        assert got == {"2893", "2945", "3062", "11250746", "42762072", "42762071"}

    def test_all_numeric(self, client: HttpClient) -> None:
        """实测全部是纯数字."""
        assert all(value.isdigit() for value in fetch_deleted_pmids(client))


class TestFetchIdList:
    """全 PMID 清单."""

    @pytest.fixture
    def client(self, routes: Routes, local_server: LocalServer) -> HttpClient:
        """挂好 fixture 的客户端."""
        route_all(routes)
        return make_client(local_server)

    def test_yields_raw_values(self, client: HttpClient) -> None:
        """按原样产出, 不改写也不过滤形态."""
        got = list(fetch_id_list(client))
        assert "0000152" in got
        assert "1550590R" in got
        assert "7601095A" in got
        assert "9918284269506676" in got

    def test_leading_zeros_preserved(self, client: HttpClient) -> None:
        """前导零保留 (归一是 ingest 的事)."""
        got = list(fetch_id_list(client))
        assert "0000214" in got

    def test_limit(self, client: HttpClient) -> None:
        """limit 生效."""
        assert len(list(fetch_id_list(client, limit=3))) == 3

    def test_limit_zero(self, client: HttpClient, local_server: LocalServer) -> None:
        """limit=0 时不发请求."""
        assert list(fetch_id_list(client, limit=0)) == []
        assert local_server.tracker.count() == 0

    def test_blank_lines_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """空行不出现在输出里."""
        routes.add(ID_LIST_PATH, gzip.compress(b"111\n\n222\n\n", mtime=0))
        assert list(fetch_id_list(make_client(local_server))) == ["111", "222"]


class TestLastModified:
    """更新时间探测."""

    def test_reads_header(self, routes: Routes, local_server: LocalServer) -> None:
        """返回带时区的 datetime."""
        route_all(routes)
        client = make_client(local_server)
        when = last_modified(client, PMC_IDS_PATH, endpoint=ENDPOINT)
        assert when.tzinfo is not None
        assert when == datetime(2026, 9, 1, 3, 55, tzinfo=UTC)

    def test_missing_object_raises(self, local_server: LocalServer) -> None:
        """对象不存在时 head 返回 exists=False, 没有时间可读."""
        client = make_client(local_server, retries=0)
        with pytest.raises(ValueError, match="Last-Modified"):
            last_modified(client, "/nope", endpoint=ENDPOINT)
