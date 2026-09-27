"""arxiv service 的测试.

离线: OAI XML fixture 是真实响应, bulk manifest 是官方文档给出的样例。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from tests.conftest import read_fixture

from pmhub.services import arxiv
from pmhub.services.arxiv import (
    PREFIXES,
    ArxivRecord,
    BulkFile,
    HarvestQuery,
    OaiAuthor,
    OaiIdentify,
    fetch_pdf_manifest,
    fetch_src_manifest,
    iter_records,
    oai_identify,
    oai_list_sets,
    parse_bulk_manifest,
)
from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

IDENTIFY = "tests/fixtures/arxiv_identify.xml"
SETS = "tests/fixtures/arxiv_sets.xml"
PAGE1 = "tests/fixtures/arxiv_oai_page1.xml"
SINGLE = "tests/fixtures/arxiv_oai_single.xml"
OLD = "tests/fixtures/arxiv_oai_old.xml"
RAW = "tests/fixtures/arxiv_oai_raw.xml"
DELETED = "tests/fixtures/arxiv_oai_deleted.xml"
ERROR = "tests/fixtures/arxiv_oai_error.xml"
MANIFEST = "tests/fixtures/arxiv_pdf_manifest.xml"

ENDPOINT = "arxiv-oai"
S3_ENDPOINT = "arxiv-s3"
# page1 里的那个 token, 与 fixture 一起抓下来的原样值
# 源侧给的 resumptionToken 原样值 (不是密码)
RESUMPTION = (
    "verb%3DListRecords%26metadataPrefix%3DarXiv%26from%3D2026-09-22%26set%3Dcs%26skip%3D337"
)


def fixture_bytes(path: str) -> bytes:
    """fixture 原始字节."""
    return read_fixture(path)


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """指向本地服务端的客户端."""
    return HttpClient(
        {
            ENDPOINT: Endpoint(ENDPOINT, server.base_url, max_in_flight=1, retries=retries),
            S3_ENDPOINT: Endpoint(S3_ENDPOINT, server.base_url, max_in_flight=2, retries=retries),
        }
    )


class TestEndpoints:
    """端点常量."""

    def test_registered(self) -> None:
        """两个端点都在表里; S3 那个是 Requester Pays."""
        assert ENDPOINTS["arxiv-oai"].base_url == "https://oaipmh.arxiv.org"
        assert ENDPOINTS["arxiv-s3"].base_url == "https://arxiv.s3.amazonaws.com"
        assert ENDPOINTS["arxiv-oai"].rate == 1.0


class TestIdentify:
    """Identify."""

    def test_identify_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """Identify 的字段解析正确, 且保留 dataPolicy 的原文."""
        routes.add("/oai?verb=Identify", fixture_bytes(IDENTIFY))
        info = oai_identify(make_client(local_server))
        assert isinstance(info, OaiIdentify)
        assert info.repository_name == "arXiv"
        assert info.base_url == "https://oaipmh.arxiv.org/oai"
        assert info.protocol_version == "2.0"
        assert info.earliest_datestamp == "2005-09-16"
        assert info.deleted_record == "persistent"
        assert info.granularity == "YYYY-MM-DD"

    def test_description_carries_data_policy(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``description`` 里能读到「不得全量抓全文」的许可声明."""
        routes.add("/oai?verb=Identify", fixture_bytes(IDENTIFY))
        info = oai_identify(make_client(local_server))
        assert "Full-content harvesting not permitted" in info.description

    def test_missing_block(self, routes: Routes, local_server: LocalServer) -> None:
        """没有 Identify 块时抛错."""
        routes.add("/oai?verb=Identify", b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'/>")
        with pytest.raises(FetchError, match="no Identify block"):
            oai_identify(make_client(local_server))

    def test_error_response(self, routes: Routes, local_server: LocalServer) -> None:
        """``<error>`` 冒泡为 FetchError."""
        routes.add("/oai?verb=Identify", fixture_bytes(ERROR))
        with pytest.raises(FetchError, match="cannotDisseminateFormat"):
            oai_identify(make_client(local_server))

    def test_invalid_xml(self, routes: Routes, local_server: LocalServer) -> None:
        """非 XML 响应抛错."""
        routes.add("/oai?verb=Identify", b"not xml")
        with pytest.raises(FetchError, match="not valid XML"):
            oai_identify(make_client(local_server))


class TestListSets:
    """ListSets."""

    def test_sets(self, routes: Routes, local_server: LocalServer) -> None:
        """``setSpec`` 列表."""
        routes.add("/oai?verb=ListSets", fixture_bytes(SETS))
        found = oai_list_sets(make_client(local_server))
        assert "physics" in found
        assert len(found) == 3

    def test_missing_block(self, routes: Routes, local_server: LocalServer) -> None:
        """没有 ListSets 块时抛错."""
        routes.add("/oai?verb=ListSets", b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'/>")
        with pytest.raises(FetchError, match="no ListSets block"):
            oai_list_sets(make_client(local_server))


class TestIterRecords:
    """harvest."""

    def test_single_page(self, routes: Routes, local_server: LocalServer) -> None:
        """单页记录字段解析正确."""
        routes.add(
            "/oai?verb=ListRecords&metadataPrefix=arXiv&set=cs&from=2026-09-22",
            fixture_bytes(SINGLE),
        )
        records = list(
            iter_records(
                make_client(local_server),
                HarvestQuery(prefix="arXiv", set_spec="cs", from_date="2026-09-22"),
            )
        )
        assert len(records) == 1
        record = records[0]
        assert isinstance(record, ArxivRecord)
        assert record.arxiv_id == "2107.07420"
        assert record.datestamp == "2026-09-21"
        assert record.deleted is False
        assert record.doi == "10.1007/978-3-032-08560-3_22"
        assert record.title == "Optimal Scoring Rule Design under Partial Knowledge"
        assert isinstance(record.authors[0], OaiAuthor)
        assert record.authors[0].keyname == "Chen"
        assert record.authors[0].forenames == "Yiling"
        assert record.categories == "cs.GT cs.LG math.ST stat.TH"
        assert "cs:cs:GT" in record.sets
        assert record.license is not None

    def test_resumption_token_is_not_reencoded(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """续页请求**对 token 原样拼接** —— 再编码一次会被判 badVerb."""
        routes.add(
            "/oai?verb=ListRecords&metadataPrefix=arXiv&set=cs&from=2026-09-22",
            fixture_bytes(PAGE1),
        )
        routes.add(
            f"/oai?verb=ListRecords&resumptionToken={RESUMPTION}",
            fixture_bytes(SINGLE),
        )
        records = list(
            iter_records(
                make_client(local_server),
                HarvestQuery(prefix="arXiv", set_spec="cs", from_date="2026-09-22"),
            )
        )
        assert len(records) == 2
        assert (
            local_server.tracker.count(f"/oai?verb=ListRecords&resumptionToken={RESUMPTION}") == 1
        )

    def test_old_style_ids_are_kept(self, routes: Routes, local_server: LocalServer) -> None:
        """旧式 ID (``math.GT/0309136``) 原样产出, 不筛不归一."""
        routes.add(
            "/oai?verb=ListRecords&metadataPrefix=arXiv&from=2005-09-16&until=2005-09-17",
            fixture_bytes(OLD),
        )
        records = list(
            iter_records(
                make_client(local_server),
                HarvestQuery(prefix="arXiv", from_date="2005-09-16", until_date="2005-09-17"),
            )
        )
        assert len(records) == 3
        assert records[0].arxiv_id == "adap-org/9710003"

    def test_deleted_records_are_marked(self, routes: Routes, local_server: LocalServer) -> None:
        """``status="deleted"`` 的记录被标记, 且其余字段为 None."""
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXiv", fixture_bytes(DELETED))
        records = list(iter_records(make_client(local_server)))
        assert len(records) == 2
        assert records[0].deleted is True
        assert records[0].arxiv_id == "2107.07420"
        assert records[0].title is None
        assert records[1].deleted is False
        assert records[1].title == "Live one"

    def test_arxiv_raw_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """``arXivRaw`` 前缀下的字段也能取到 (命名空间不同)."""
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXivRaw", fixture_bytes(RAW))
        records = list(iter_records(make_client(local_server), HarvestQuery(prefix="arXivRaw")))
        assert records[0].arxiv_id == "0807.1064"
        assert records[0].title == "Regular points in affine Springer fibers"
        assert records[0].categories == "math.RT"
        assert records[0].comments == "11 pages"

    def test_arxiv_raw_authors_are_not_split(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``arXivRaw`` 的作者是整串文本, 不做拆分 (拆了会丢机构)."""
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXivRaw", fixture_bytes(RAW))
        records = list(iter_records(make_client(local_server), HarvestQuery(prefix="arXivRaw")))
        assert records[0].authors == ()

    def test_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 到了就断开, 不再翻页."""
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXiv", fixture_bytes(DELETED))
        records = list(iter_records(make_client(local_server), limit=1))
        assert len(records) == 1
        assert local_server.tracker.count() == 1

    @pytest.mark.parametrize("limit", [0, -1])
    def test_nonpositive_limit(self, local_server: LocalServer, limit: int) -> None:
        """limit <= 0 时一个请求都不发."""
        assert list(iter_records(make_client(local_server), limit=limit)) == []
        assert local_server.tracker.count() == 0

    def test_bad_prefix(self, local_server: LocalServer) -> None:
        """非法 prefix 在客户端被拦下."""
        with pytest.raises(ValueError, match="metadataPrefix"):
            list(iter_records(make_client(local_server), HarvestQuery(prefix="bogus")))
        assert local_server.tracker.count() == 0

    def test_all_prefixes_accepted(self, local_server: LocalServer) -> None:
        """四种实测支持的 prefix 都通过客户端校验."""
        for prefix in PREFIXES:
            with pytest.raises(FetchError):  # 走到了网络层
                list(iter_records(make_client(local_server), HarvestQuery(prefix=prefix)))

    def test_error_response(self, routes: Routes, local_server: LocalServer) -> None:
        """``<error>`` 冒泡."""
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXiv", fixture_bytes(ERROR))
        with pytest.raises(FetchError, match="cannotDisseminateFormat"):
            list(iter_records(make_client(local_server)))

    def test_missing_list_records_block(self, routes: Routes, local_server: LocalServer) -> None:
        """缺少 ListRecords 块时抛错."""
        routes.add(
            "/oai?verb=ListRecords&metadataPrefix=arXiv",
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'/>",
        )
        with pytest.raises(FetchError, match="no ListRecords block"):
            list(iter_records(make_client(local_server)))

    def test_harvest_loop_guard(self, routes: Routes, local_server: LocalServer) -> None:
        """源侧永远给出新 token 时不会死循环."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><ListRecords>"
            b"<resumptionToken>loop</resumptionToken></ListRecords></OAI-PMH>"
        )
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXiv", body)
        routes.add("/oai?verb=ListRecords&resumptionToken=loop", body)
        original = arxiv.MAX_PAGES
        arxiv.MAX_PAGES = 3
        try:
            with pytest.raises(FetchError, match="did not terminate"):
                list(iter_records(make_client(local_server)))
        finally:
            arxiv.MAX_PAGES = original


class TestBulkManifest:
    """bulk 清单解析 (纯函数)."""

    def test_parse(self) -> None:
        """两个 file 条目的字段都对."""
        files = parse_bulk_manifest(fixture_bytes(MANIFEST))
        assert len(files) == 2
        first = files[0]
        assert isinstance(first, BulkFile)
        assert first.filename == "pdf/arXiv_pdf_0001_001.tar"
        assert first.yymm == "0001"
        assert first.seq_num == 1
        assert first.num_items == 1751
        assert first.size == 526080000
        assert first.md5sum == "4b5eeb603fd68bb05b9dd3341e9067fb"
        assert first.content_md5sum == "1852974c8570cdafd91522ee93719ee5"
        assert first.first_item == "astro-ph0001001"
        assert first.last_item == "hep-th0001208"
        assert first.timestamp == "2009-12-23 14:41:24"

    def test_md5_fields_are_distinct(self) -> None:
        """``md5sum`` (tar 包) 与 ``content_md5sum`` (包内文件串联) 是两个值."""
        files = parse_bulk_manifest(fixture_bytes(MANIFEST))
        assert files[0].md5sum != files[0].content_md5sum

    def test_invalid_xml(self) -> None:
        """非 XML 输入抛错."""
        with pytest.raises(FetchError, match="not valid XML"):
            parse_bulk_manifest(b"nope")

    def test_entry_without_filename_is_skipped(self) -> None:
        """缺 filename 的条目跳过."""
        data = b"<arXivPDF><file><yymm>0001</yymm></file><file><filename>a.tar</filename></file></arXivPDF>"
        files = parse_bulk_manifest(data)
        assert len(files) == 1
        assert files[0].filename == "a.tar"

    def test_non_numeric_numbers(self) -> None:
        """数字字段不是数字时归 0."""
        data = b"<arXivPDF><file><filename>a.tar</filename><seq_num>x</seq_num></file></arXivPDF>"
        files = parse_bulk_manifest(data)
        assert files[0].seq_num == 0
        assert files[0].size == 0

    def test_fetch_pdf_manifest(self, routes: Routes, local_server: LocalServer) -> None:
        """从端点取 PDF 清单."""
        routes.add("/pdf/arXiv_pdf_manifest.xml", fixture_bytes(MANIFEST))
        files = fetch_pdf_manifest(make_client(local_server))
        assert len(files) == 2

    def test_fetch_src_manifest(self, routes: Routes, local_server: LocalServer) -> None:
        """源码清单走 /src/ 路径 (Requester Pays, 凭证由端点提供)."""
        routes.add("/src/arXiv_src_manifest.xml", fixture_bytes(MANIFEST))
        files = fetch_src_manifest(make_client(local_server))
        assert len(files) == 2
        assert local_server.tracker.count("/src/arXiv_src_manifest.xml") == 1


class TestParsingRobustness:
    """畸形输入."""

    def test_record_without_metadata(self, routes: Routes, local_server: LocalServer) -> None:
        """没有 metadata 块的记录产出空的元数据字段, 不抛错."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><ListRecords><record>"
            b"<header><identifier>oai:arXiv.org:1.2</identifier><datestamp>2026-01-01</datestamp></header>"
            b"</record></ListRecords></OAI-PMH>"
        )
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXiv", body)
        records = list(iter_records(make_client(local_server)))
        assert records[0].arxiv_id == "1.2"
        assert records[0].title is None
        assert records[0].authors == ()
        assert records[0].sets == ()

    def test_metadata_without_known_payload(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``metadata`` 里没有 ``arXiv`` / ``arXivRaw`` 子元素时字段全回退."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><ListRecords><record>"
            b"<header><identifier>oai:arXiv.org:1.2</identifier><datestamp>d</datestamp></header>"
            b"<metadata><other/></metadata></record></ListRecords></OAI-PMH>"
        )
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXiv", body)
        record = next(iter(iter_records(make_client(local_server))))
        assert record.arxiv_id == "1.2"
        assert record.title is None
        assert record.authors == ()

    def test_record_without_header(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 header 时字段回退成空."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><ListRecords><record>"
            b"<metadata><arXiv xmlns='http://arxiv.org/OAI/arXiv/'><id>x</id></arXiv></metadata>"
            b"</record></ListRecords></OAI-PMH>"
        )
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXiv", body)
        records = list(iter_records(make_client(local_server)))
        assert records[0].arxiv_id == ""
        assert records[0].datestamp == ""
        assert records[0].deleted is False

    def test_author_without_keyname_is_skipped(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """缺 keyname 的 author 条目跳过."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><ListRecords><record>"
            b"<header><identifier>oai:arXiv.org:1.2</identifier><datestamp>d</datestamp></header>"
            b"<metadata><arXiv xmlns='http://arxiv.org/OAI/arXiv/'><id>1.2</id><authors>"
            b"<author><forenames>NoKey</forenames></author>"
            b"<author><keyname>Chen</keyname></author>"
            b"</authors></arXiv></metadata></record></ListRecords></OAI-PMH>"
        )
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXiv", body)
        records = list(iter_records(make_client(local_server)))
        assert len(records[0].authors) == 1
        assert records[0].authors[0].keyname == "Chen"
        assert records[0].authors[0].forenames is None

    def test_identify_without_description(self, routes: Routes, local_server: LocalServer) -> None:
        """没有 description 时该字段为空串."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><Identify>"
            b"<repositoryName>X</repositoryName></Identify></OAI-PMH>"
        )
        routes.add("/oai?verb=Identify", body)
        info = oai_identify(make_client(local_server))
        assert info.repository_name == "X"
        assert info.granularity == ""

    def test_record_is_frozen(self, routes: Routes, local_server: LocalServer) -> None:
        """结果是 frozen dataclass."""
        routes.add("/oai?verb=ListRecords&metadataPrefix=arXiv", fixture_bytes(DELETED))
        record = next(iter(iter_records(make_client(local_server))))
        with pytest.raises(AttributeError):
            record.__setattr__("arxiv_id", "x")
