"""doaj service 的测试.

离线: fixture 是真实响应 (文章 / 期刊检索 + OAI 页 + 期刊 CSV 的前 100 余行)。
"""

from __future__ import annotations

import json
import pathlib
import urllib.parse
from typing import TYPE_CHECKING

import pytest
from tests.conftest import read_fixture

from pmhub.services import doaj as doaj_module
from pmhub.services.doaj import (
    MAX_PAGE,
    MAX_PAGE_SIZE,
    ApiQuery,
    DoajArticle,
    DoajJournal,
    OaiQuery,
    fetch_journal_csv,
    iter_articles,
    iter_journals,
    iter_oai_articles,
    list_journals,
    parse_journal_csv,
    search_articles,
    search_journals,
)
from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient, TransientError

if TYPE_CHECKING:
    from pathlib import Path

    from tests.services._server import LocalServer, Routes

ARTICLE = "tests/fixtures/doaj_article.json"
JOURNAL = "tests/fixtures/doaj_journal.json"
NONE_FOUND = "tests/fixtures/doaj_article_none.json"
BEYOND_CAP = "tests/fixtures/doaj_beyond_cap.json"
OAI_PAGE1 = "tests/fixtures/doaj_oai_page1.xml"
JOURNAL_CSV = "tests/fixtures/doaj_journal.csv"

API_ENDPOINT = "doaj-api"
BULK_ENDPOINT = "doaj-bulk"
DOI = "10.1371/journal.pone.0000217"


def fixture_bytes(path: str) -> bytes:
    """fixture 原始字节."""
    return read_fixture(path)


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """指向本地服务端的客户端."""
    return HttpClient(
        {
            API_ENDPOINT: Endpoint(API_ENDPOINT, server.base_url, max_in_flight=1, retries=retries),
            BULK_ENDPOINT: Endpoint(
                BULK_ENDPOINT, server.base_url, max_in_flight=1, retries=retries
            ),
        }
    )


def article_path(query: str, *, page: int = 1, page_size: int = MAX_PAGE_SIZE) -> str:
    """文章检索路径 (query 被 quote 过)."""
    return f"/api/search/articles/{_quote(query)}?page={page}&pageSize={page_size}"


def journal_path(query: str, *, page: int = 1, page_size: int = MAX_PAGE_SIZE) -> str:
    """期刊检索路径."""
    return f"/api/search/journals/{_quote(query)}?page={page}&pageSize={page_size}"


def _quote(query: str) -> str:
    return urllib.parse.quote(query, safe="")


class TestEndpoints:
    """端点常量."""

    def test_registered(self) -> None:
        """API 与批量文件是两个端点 (限速完全不同)."""
        assert ENDPOINTS[API_ENDPOINT].base_url == "https://doaj.org"
        assert ENDPOINTS[API_ENDPOINT].rate == 2.0
        assert ENDPOINTS[BULK_ENDPOINT].rate is None
        assert ENDPOINTS[BULK_ENDPOINT].timeout == 120.0


class TestSearchArticles:
    """文章检索."""

    def test_article_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """记录字段解析正确."""
        routes.add(article_path(DOI), fixture_bytes(ARTICLE))
        found = search_articles(make_client(local_server), DOI)
        assert len(found) == 1
        article = found[0]
        assert isinstance(article, DoajArticle)
        assert article.doi == DOI
        assert article.title is not None
        assert article.journal_title == "PLoS ONE"
        assert article.journal_issns == ("1932-6203",)
        assert article.year == "2007"
        assert article.month == "2"

    def test_publication_date_is_synthesised(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """源侧只给 year / month, 这里拼成 ``YYYY-MM``."""
        routes.add(article_path(DOI), fixture_bytes(ARTICLE))
        assert search_articles(make_client(local_server), DOI)[0].publication_date == "2007-02"

    def test_fulltext_links_are_entry_links(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """⚠️ ``fulltext_links`` 是入口链接而不是稳定直链 (实测指向 europepmc)."""
        routes.add(article_path(DOI), fixture_bytes(ARTICLE))
        article = search_articles(make_client(local_server), DOI)[0]
        assert len(article.fulltext_links) == 1
        assert "europepmc.org" in article.fulltext_links[0]

    def test_only_fulltext_type_links_kept(self, routes: Routes, local_server: LocalServer) -> None:
        """只收 ``type == "fulltext"`` 的 link."""
        body = json.dumps(
            {
                "results": [
                    {
                        "bibjson": {
                            "link": [
                                {"type": "other", "url": "u1"},
                                {"type": "fulltext", "url": "u2"},
                                {"type": "fulltext", "url": ""},
                                "junk",
                            ]
                        }
                    }
                ]
            }
        ).encode()
        routes.add(article_path("x"), body)
        article = search_articles(make_client(local_server), "x")[0]
        assert article.fulltext_links == ("u2",)

    def test_abstract_html_stripped(self, routes: Routes, local_server: LocalServer) -> None:
        """``abstract`` 里的 HTML 标签被剥掉."""
        body = json.dumps(
            {"results": [{"bibjson": {"abstract": "<p>hello</p><b>world</b>"}}]}
        ).encode()
        routes.add(article_path("x"), body)
        assert search_articles(make_client(local_server), "x")[0].abstract == "helloworld"

    def test_plain_abstract_untouched(self, routes: Routes, local_server: LocalServer) -> None:
        """没有尖括号时不走正则, 原样返回."""
        body = json.dumps({"results": [{"bibjson": {"abstract": "a < b and c"}}]}).encode()
        routes.add(article_path("x"), body)
        assert search_articles(make_client(local_server), "x")[0].abstract == "a < b and c"

    def test_empty_abstract(self, routes: Routes, local_server: LocalServer) -> None:
        """``abstract`` 缺失时为 None."""
        routes.add(article_path("x"), b'{"results": [{"bibjson": {}}]}')
        assert search_articles(make_client(local_server), "x")[0].abstract is None

    def test_not_found(self, routes: Routes, local_server: LocalServer) -> None:
        """0 命中不是错误."""
        routes.add(article_path("zzz"), fixture_bytes(NONE_FOUND))
        assert search_articles(make_client(local_server), "zzz") == ()

    def test_page_size_is_clamped_not_rejected(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``page_size > 100`` 被钳制到 100, 发出的请求就是 100."""
        routes.add(article_path("x", page_size=MAX_PAGE_SIZE), fixture_bytes(ARTICLE))
        search_articles(make_client(local_server), "x", page_size=500)
        assert local_server.tracker.count(article_path("x", page_size=MAX_PAGE_SIZE)) == 1

    def test_beyond_1000_records_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """源侧对 page > 10 回 400, 这里照常冒泡."""
        path = article_path("x", page=11)
        routes.add(path, fixture_bytes(BEYOND_CAP)).fail(
            path, [400], body=fixture_bytes(BEYOND_CAP)
        )
        with pytest.raises(FetchError) as exc:
            search_articles(make_client(local_server), "x", page=11)
        assert exc.value.status == 400

    @pytest.mark.parametrize("page", [0, -1])
    def test_bad_page(self, local_server: LocalServer, page: int) -> None:
        """page < 1 抛 ValueError, 不发请求."""
        with pytest.raises(ValueError, match="page must be"):
            search_articles(make_client(local_server), "x", page=page)
        assert local_server.tracker.count() == 0

    def test_missing_results(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 results 数组时抛错."""
        routes.add(article_path("x"), b'{"total": 0}')
        with pytest.raises(FetchError, match="no results array"):
            search_articles(make_client(local_server), "x")

    def test_non_dict_payload(self, routes: Routes, local_server: LocalServer) -> None:
        """响应是数组时抛错."""
        routes.add(article_path("x"), b"[]")
        with pytest.raises(FetchError, match="not an object"):
            search_articles(make_client(local_server), "x")

    def test_non_dict_results_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """results 里混进非对象时跳过."""
        routes.add(article_path("x"), b'{"results": ["junk", {"bibjson": {"title": "t"}}]}')
        found = search_articles(make_client(local_server), "x")
        assert len(found) == 1
        assert found[0].title == "t"


class TestSearchJournals:
    """期刊检索."""

    def test_journal_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """期刊字段解析正确."""
        routes.add(journal_path("issn:1932-6203"), fixture_bytes(JOURNAL))
        found = search_journals(make_client(local_server), "issn:1932-6203")
        assert len(found) == 1
        journal = found[0]
        assert isinstance(journal, DoajJournal)
        assert journal.title == "PLoS ONE"
        assert journal.eissn == "1932-6203"
        assert journal.pissn is None
        assert journal.publisher == "Public Library of Science (PLoS)"
        assert journal.country == "US"
        assert journal.oa_start_year == 2006
        assert journal.licenses == ("CC BY",)
        assert journal.apc_has is True
        assert journal.doaj_id is not None

    def test_identifier_with_empty_id(self, routes: Routes, local_server: LocalServer) -> None:
        """``identifier`` 里 type 匹配但 id 为空时继续往后找, 找不到给 None."""
        body = json.dumps(
            {
                "results": [
                    {"bibjson": {"identifier": [{"type": "doi", "id": ""}, "junk"]}},
                ]
            }
        ).encode()
        routes.add(article_path("x"), body)
        assert search_articles(make_client(local_server), "x")[0].doi is None

    def test_identifier_absent(self, routes: Routes, local_server: LocalServer) -> None:
        """没有 ``identifier`` 时 doi 为 None."""
        routes.add(article_path("x"), b'{"results": [{"bibjson": {}}]}')
        assert search_articles(make_client(local_server), "x")[0].doi is None

    def test_publication_date_without_month(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """只有 year 时 publication_date 就是 year."""
        routes.add(article_path("x"), b'{"results": [{"bibjson": {"year": "2007"}}]}')
        assert search_articles(make_client(local_server), "x")[0].publication_date == "2007"
        routes.add(article_path("y"), b'{"results": [{"bibjson": {"month": "2"}}]}')
        assert search_articles(make_client(local_server), "y")[0].publication_date is None

    def test_journal_without_issns_list(self, routes: Routes, local_server: LocalServer) -> None:
        """``journal.issns`` 缺失时 issn 元组为空."""
        routes.add(article_path("x"), b'{"results": [{"bibjson": {"journal": {"title": "J"}}}]}')
        article = search_articles(make_client(local_server), "x")[0]
        assert article.journal_title == "J"
        assert article.journal_issns == ()

    def test_journal_not_a_dict(self, routes: Routes, local_server: LocalServer) -> None:
        """``journal`` 不是对象时按钮回退."""
        routes.add(article_path("x"), b'{"results": [{"bibjson": {"journal": "J"}}]}')
        article = search_articles(make_client(local_server), "x")[0]
        assert article.journal_title is None
        assert article.journal_issns == ()

    def test_wrong_typed_journal_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """类型不对时回退."""
        body = json.dumps(
            {
                "results": [
                    {
                        "id": 5,
                        "bibjson": {
                            "title": [],
                            "oa_start": True,
                            "publisher": "not a dict",
                            "license": ["junk", {"type": ""}],
                            "subject": ["junk"],
                            "apc": "not a dict",
                        },
                    }
                ]
            }
        ).encode()
        routes.add(journal_path("x"), body)
        journal = search_journals(make_client(local_server), "x")[0]
        assert journal.title is None
        assert journal.oa_start_year is None
        assert journal.publisher is None
        assert journal.licenses == ()
        assert journal.lcc_codes == ()
        assert journal.apc_has is None
        assert journal.doaj_id is None


class TestIterArticles:
    """文章分页."""

    def _page(self, ids: list[str], page: int) -> bytes:  # noqa: ARG002  (page 只影响路由, 不影响 body)
        return json.dumps(
            {"results": [{"id": value, "bibjson": {"title": value}} for value in ids]}
        ).encode()

    def test_stops_at_page_cap(self, routes: Routes, local_server: LocalServer) -> None:
        """⚠️ 最多只有 1000 条 —— 翻到第 10 页就停, 不发注定 400 的第 11 次."""
        for page in range(1, MAX_PAGE + 1):
            routes.add(article_path("x", page=page), self._page([f"p{page}"], page))
        found = [article.title for article in iter_articles(make_client(local_server), "x")]
        assert found == [f"p{page}" for page in range(1, MAX_PAGE + 1)]
        assert local_server.tracker.count() == MAX_PAGE

    def test_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 到了就停."""
        routes.add(article_path("x"), self._page(["a", "b"], 1))
        found = list(iter_articles(make_client(local_server), "x", limit=1))
        assert len(found) == 1
        assert local_server.tracker.count() == 1

    def test_empty_page_stops(self, routes: Routes, local_server: LocalServer) -> None:
        """空页结束."""
        routes.add(article_path("x"), self._page([], 1))
        assert list(iter_articles(make_client(local_server), "x")) == []


class TestIterJournals:
    """期刊分页."""

    def test_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 到了就停."""
        body = json.dumps(
            {"results": [{"bibjson": {"title": "a"}}, {"bibjson": {"title": "b"}}]}
        ).encode()
        routes.add(journal_path("x"), body)
        assert len(list(iter_journals(make_client(local_server), "x", limit=1))) == 1

    def test_empty_stops(self, routes: Routes, local_server: LocalServer) -> None:
        """空页结束."""
        routes.add(journal_path("x"), b'{"results": []}')
        assert list(iter_journals(make_client(local_server), "x")) == []

    def test_stops_at_page_cap(self, routes: Routes, local_server: LocalServer) -> None:
        """翻到第 10 页就停 (源的 1000 条上限)."""
        for page in range(1, MAX_PAGE + 1):
            routes.add(
                journal_path("x", page=page),
                json.dumps({"results": [{"bibjson": {"title": str(page)}}]}).encode(),
            )
        found = list(iter_journals(make_client(local_server), "x"))
        assert [journal.title for journal in found] == [
            str(page) for page in range(1, MAX_PAGE + 1)
        ]
        assert local_server.tracker.count() == MAX_PAGE


class TestListJournals:
    """``*`` 遍历."""

    def test_gives_up_at_cap(self, routes: Routes, local_server: LocalServer) -> None:
        """⚠️ API 只有 1000 条上限, ``list_journals`` 到顶就停在 1000."""
        for page in range(1, MAX_PAGE + 1):
            routes.add(
                journal_path("*", page=page),
                json.dumps({"results": [{"bibjson": {"title": str(page)}}]}).encode(),
            )
        found = list(list_journals(make_client(local_server)))
        assert len(found) == MAX_PAGE

    def test_limit_below_default(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 小于 1000 时按 limit 停."""
        routes.add(
            journal_path("*"),
            json.dumps(
                {"results": [{"bibjson": {"title": "a"}}, {"bibjson": {"title": "b"}}]}
            ).encode(),
        )
        assert len(list(list_journals(make_client(local_server), limit=2))) == 2

    @pytest.mark.parametrize("limit", [0, -1])
    def test_nonpositive_limit(self, local_server: LocalServer, limit: int) -> None:
        """limit <= 0 时不发请求."""
        assert list(list_journals(make_client(local_server), limit=limit)) == []
        assert local_server.tracker.count() == 0

    def test_empty_stops(self, routes: Routes, local_server: LocalServer) -> None:
        """空页结束."""
        routes.add(journal_path("*"), b'{"results": []}')
        assert list(list_journals(make_client(local_server))) == []


class TestJournalCsv:
    """期刊 CSV."""

    def test_download(self, routes: Routes, local_server: LocalServer, tmp_path: Path) -> None:
        """下载到指定路径."""
        routes.add("/csv", fixture_bytes(JOURNAL_CSV))
        dest = tmp_path / "doaj.csv"
        assert fetch_journal_csv(make_client(local_server), dest) == dest
        assert dest.exists()

    def test_parse(self) -> None:
        """按表头名取列, 含 null 与后续列."""
        data = fixture_bytes(JOURNAL_CSV).decode("utf-8")
        journals = list(parse_journal_csv(data))
        assert len(journals) > 50
        first = journals[0]
        assert isinstance(first, DoajJournal)
        assert first.title == "Keria: Studia Latina et Graeca"
        assert first.pissn == "1580-0261"
        assert first.eissn == "2350-4234"
        assert first.oa_start_year == 1999
        assert first.publisher == "University of Ljubljana Press (Založba Univerze v Ljubljani)"
        assert first.country == "Slovenia"
        assert first.licenses == ("CC BY-SA",)
        assert first.apc_has is False
        assert first.lcc_codes == ("PA",)
        assert first.article_count == 640

    def test_empty_csv(self) -> None:
        """空 CSV 抛 TransientError 而不是静默产出 0 行."""
        with pytest.raises(TransientError, match="no header"):
            list(parse_journal_csv(""))

    def test_unusual_values(self) -> None:
        """APC / 年份 / 文章数不是预期形态时回退."""
        data = (
            "Journal title,APC,When did the journal start to publish all content using an open license?,"
            "Number of Article Records\nX,maybe,nope,abc\n"
        )
        journal = next(iter(parse_journal_csv(data)))
        assert journal.apc_has is None
        assert journal.oa_start_year is None
        assert journal.article_count is None


class TestOaiArticles:
    """OAI-PMH harvest —— 唯一能翻全量的途径."""

    def test_page_records(self, routes: Routes, local_server: LocalServer) -> None:
        """``oai_doaj`` 前缀的字段解析正确."""
        routes.add(
            "/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", fixture_bytes(OAI_PAGE1)
        )
        found = list(iter_oai_articles(make_client(local_server), limit=1))
        assert len(found) == 1
        article = found[0]
        assert article.doi == "10.2196/104269"
        assert article.journal_title is not None
        assert article.journal_issns == ("1438-8871",)
        assert article.publication_date == "2026-08-01"
        assert article.abstract is not None

    def test_fulltext_urls_from_oai(self, routes: Routes, local_server: LocalServer) -> None:
        """``oai_doaj`` 的 ``fullTextUrl`` 取到 (带 format 属性)."""
        routes.add(
            "/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", fixture_bytes(OAI_PAGE1)
        )
        article = next(iter(iter_oai_articles(make_client(local_server))))
        assert article.fulltext_links
        assert article.fulltext_links[0].startswith("https://www.jmir.org/")

    def test_resumption_token(self, routes: Routes, local_server: LocalServer) -> None:
        """带 token 续页 (token 走 urlencode, 与 arXiv 的裸拼不同)."""
        second = pathlib.Path(OAI_PAGE1).read_bytes()
        tokenless = (
            second[: second.find(b"<resumptionToken")]
            + second[second.find(b"</resumptionToken>") + len(b"</resumptionToken>") :]
        )
        routes.add("/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", second)
        routes.add(
            "/oai.article?verb=ListRecords&resumptionToken=eyJtIjogIm9haV9kb2FqIn0%3D", tokenless
        )
        found = list(iter_oai_articles(make_client(local_server), limit=2))
        assert len(found) == 2
        assert local_server.tracker.count() == 2

    def test_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 到了就停."""
        routes.add(
            "/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", fixture_bytes(OAI_PAGE1)
        )
        assert len(list(iter_oai_articles(make_client(local_server), limit=1))) == 1

    @pytest.mark.parametrize("limit", [0, -1])
    def test_nonpositive_limit(self, local_server: LocalServer, limit: int) -> None:
        """limit <= 0 时不发请求."""
        assert list(iter_oai_articles(make_client(local_server), limit=limit)) == []
        assert local_server.tracker.count() == 0

    def test_from_until_set_parameters(self, routes: Routes, local_server: LocalServer) -> None:
        """``from`` / ``until`` / ``set`` 都进 query."""
        path = (
            "/oai.article?verb=ListRecords&metadataPrefix=oai_doaj"
            "&from=2026-01-01&until=2026-02-01&set=x"
        )
        routes.add(path, fixture_bytes(OAI_PAGE1))
        list(
            iter_oai_articles(
                make_client(local_server),
                OaiQuery(from_date="2026-01-01", until_date="2026-02-01", set_spec="x"),
                limit=1,
            )
        )
        assert local_server.tracker.count(path) == 1

    def test_metadata_without_known_payload(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``metadata`` 里没有已知子元素时产出空记录."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><ListRecords><record>"
            b"<header><identifier>oai:doaj.org/article:1</identifier><datestamp>d</datestamp></header>"
            b"<metadata><other/></metadata></record></ListRecords></OAI-PMH>"
        )
        routes.add("/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", body)
        article = next(iter(iter_oai_articles(make_client(local_server))))
        assert article.doi is None
        assert article.oai_id == "oai:doaj.org/article:1"

    def test_bad_prefix(self, local_server: LocalServer) -> None:
        """非法 prefix 被拦下."""
        with pytest.raises(ValueError, match="metadataPrefix"):
            list(iter_oai_articles(make_client(local_server), OaiQuery(prefix="bogus")))
        assert local_server.tracker.count() == 0

    def test_oai_dc_prefix(self, routes: Routes, local_server: LocalServer) -> None:
        """``oai_dc`` 前缀下用 Dublin Core 的命名空间取字段."""
        body = (
            b"<?xml version='1.0'?><OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'>"
            b"<ListRecords><record><header><identifier>oai:doaj.org/article:1</identifier>"
            b"<datestamp>2026-01-01</datestamp></header><metadata>"
            b"<oai_dc:dc xmlns:oai_dc='http://www.openarchives.org/OAI/2.0/oai_dc/' "
            b"xmlns:dc='http://purl.org/dc/elements/1.1/'>"
            b"<dc:title>T</dc:title><dc:identifier>10.1/x</dc:identifier>"
            b"</oai_dc:dc></metadata></record></ListRecords></OAI-PMH>"
        )
        routes.add("/oai.article?verb=ListRecords&metadataPrefix=oai_dc", body)
        article = next(
            iter(iter_oai_articles(make_client(local_server), OaiQuery(prefix="oai_dc")))
        )
        assert article.title == "T"
        assert article.abstract is None

    def test_record_without_metadata(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 metadata 的记录产出一条空记录, 不抛错."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><ListRecords><record>"
            b"<header><identifier>oai:doaj.org/article:1</identifier><datestamp>d</datestamp></header>"
            b"</record></ListRecords></OAI-PMH>"
        )
        routes.add("/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", body)
        article = next(iter(iter_oai_articles(make_client(local_server))))
        assert article.oai_id == "oai:doaj.org/article:1"
        assert article.doi is None
        assert article.fulltext_links == ()

    def test_error_response(self, routes: Routes, local_server: LocalServer) -> None:
        """``<error>`` 冒泡."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'>"
            b"<error code='badArgument'>nope</error></OAI-PMH>"
        )
        routes.add("/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", body)
        with pytest.raises(FetchError, match="badArgument"):
            list(iter_oai_articles(make_client(local_server)))

    def test_invalid_xml(self, routes: Routes, local_server: LocalServer) -> None:
        """非 XML 抛错."""
        routes.add("/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", b"nope")
        with pytest.raises(FetchError, match="not valid XML"):
            list(iter_oai_articles(make_client(local_server)))

    def test_missing_list_records_block(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 ListRecords 块时抛错."""
        routes.add(
            "/oai.article?verb=ListRecords&metadataPrefix=oai_doaj",
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'/>",
        )
        with pytest.raises(FetchError, match="no ListRecords block"):
            list(iter_oai_articles(make_client(local_server)))

    def test_page_without_token_ends(self, routes: Routes, local_server: LocalServer) -> None:
        """没有 resumptionToken 时结束."""
        raw = pathlib.Path(OAI_PAGE1).read_bytes()
        tokenless = (
            raw[: raw.find(b"<resumptionToken")]
            + raw[raw.find(b"</resumptionToken>") + len(b"</resumptionToken>") :]
        )
        routes.add("/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", tokenless)
        assert len(list(iter_oai_articles(make_client(local_server)))) == 1

    def test_harvest_loop_guard(self, routes: Routes, local_server: LocalServer) -> None:
        """源侧永远给 token 时不会死循环."""
        body = (
            b"<OAI-PMH xmlns='http://www.openarchives.org/OAI/2.0/'><ListRecords>"
            b"<resumptionToken>loop</resumptionToken></ListRecords></OAI-PMH>"
        )
        routes.add("/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", body)
        routes.add("/oai.article?verb=ListRecords&resumptionToken=loop", body)
        original = doaj_module.MAX_PAGES
        doaj_module.MAX_PAGES = 3
        try:
            with pytest.raises(FetchError, match="did not terminate"):
                list(iter_oai_articles(make_client(local_server)))
        finally:
            doaj_module.MAX_PAGES = original

    def test_article_is_frozen(self, routes: Routes, local_server: LocalServer) -> None:
        """结果是 frozen dataclass."""
        routes.add(
            "/oai.article?verb=ListRecords&metadataPrefix=oai_doaj", fixture_bytes(OAI_PAGE1)
        )
        article = next(iter(iter_oai_articles(make_client(local_server))))
        with pytest.raises(AttributeError):
            article.__setattr__("doi", "x")

    def test_api_query_dataclass_is_frozen(self) -> None:
        """``ApiQuery`` 是 frozen dataclass."""
        spec = ApiQuery(kind="articles", query="x")
        with pytest.raises(AttributeError):
            spec.__setattr__("page", 9)
        assert spec.page_size == MAX_PAGE_SIZE
