"""scielo service 的测试.

离线: fixture 是真实响应 (标识列表 / 新旧两代文章记录 / 集合列表 / 未收录的 null)。
"""

from __future__ import annotations

import json
import urllib.parse
from typing import TYPE_CHECKING

import pytest
from tests.conftest import read_fixture

from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient
from pmhub.services.scielo import (
    MAX_LIMIT,
    ScieloArticle,
    ScieloCollection,
    ScieloFulltext,
    ScieloIdentifier,
    get_article,
    iter_identifiers,
    iter_journals,
    list_collections,
    parse_article,
)

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

IDENTIFIERS = "tests/fixtures/scielo_identifiers.json"
COLLECTIONS = "tests/fixtures/scielo_collections.json"
NEW_ARTICLE = "tests/fixtures/scielo_article_new.json"
OLD_ARTICLE = "tests/fixtures/scielo_article_old.json"
NULL = "tests/fixtures/scielo_null.json"

ENDPOINT = "scielo-api"
NEW_CODE = "S1983-71512026000101004"
OLD_CODE = "S0100-879X1998000800002"


def fixture_bytes(path: str) -> bytes:
    """fixture 原始字节."""
    return read_fixture(path)


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """指向本地服务端的客户端."""
    return HttpClient(
        {ENDPOINT: Endpoint(ENDPOINT, server.base_url, max_in_flight=1, retries=retries)}
    )


def identifiers_path(collection: str, *, limit: int = MAX_LIMIT, offset: int = 0) -> str:
    """标识列表路径."""
    params = urllib.parse.urlencode({"collection": collection, "limit": limit, "offset": offset})
    return f"/api/v1/article/identifiers/?{params}"


def journals_path(collection: str, *, limit: int = MAX_LIMIT, offset: int = 0) -> str:
    """期刊标识路径."""
    params = urllib.parse.urlencode({"collection": collection, "limit": limit, "offset": offset})
    return f"/api/v1/journal/identifiers/?{params}"


def article_path(code: str, collection: str) -> str:
    """单篇路径."""
    return f"/api/v1/article/?{urllib.parse.urlencode({'code': code, 'collection': collection})}"


class TestEndpoints:
    """端点常量."""

    def test_registered(self) -> None:
        """域名是 articlemeta (不是 scielo.br —— 那个有防护)."""
        endpoint = ENDPOINTS[ENDPOINT]
        assert endpoint.base_url == "https://articlemeta.scielo.org"
        assert endpoint.rate == 2.0


class TestListCollections:
    """集合列表."""

    def test_collections(self, routes: Routes, local_server: LocalServer) -> None:
        """真实集合列表 (不硬编码)."""
        routes.add("/api/v1/collection/identifiers/", fixture_bytes(COLLECTIONS))
        found = list_collections(make_client(local_server))
        assert len(found) == 3
        first = found[0]
        assert isinstance(first, ScieloCollection)
        assert first.acron == "arg"
        assert first.domain == "www.scielo.org.ar"
        assert first.is_active is True
        assert first.name == "Argentina"
        assert first.journal_count == 128

    def test_collection_without_name(self, routes: Routes, local_server: LocalServer) -> None:
        """``name`` 只有非英文键时也能取到一个值."""
        body = json.dumps([{"acron": "x", "name": {"pt": "Nome"}, "is_active": False}]).encode()
        routes.add("/api/v1/collection/identifiers/", body)
        collection = list_collections(make_client(local_server))[0]
        assert collection.name == "Nome"
        assert collection.is_active is False
        assert collection.journal_count is None

    def test_name_as_string(self, routes: Routes, local_server: LocalServer) -> None:
        """``name`` 是字符串时直接取."""
        routes.add("/api/v1/collection/identifiers/", b'[{"acron": "x", "name": "Plain"}]')
        assert list_collections(make_client(local_server))[0].name == "Plain"

    def test_non_dict_and_keyless_entries_skipped(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """非对象与缺 acron 的条目跳过."""
        routes.add("/api/v1/collection/identifiers/", b'["junk", {"name": "x"}, {"acron": "ok"}]')
        found = list_collections(make_client(local_server))
        assert len(found) == 1
        assert found[0].acron == "ok"

    def test_not_an_array(self, routes: Routes, local_server: LocalServer) -> None:
        """响应不是数组时抛错."""
        routes.add("/api/v1/collection/identifiers/", b'{"objects": []}')
        with pytest.raises(FetchError, match="not an array"):
            list_collections(make_client(local_server))


class TestIterIdentifiers:
    """标识列表分页."""

    def test_page(self, routes: Routes, local_server: LocalServer) -> None:
        """单页解析出 code / collection / 处理日期."""
        routes.add(identifiers_path("scl", limit=3), fixture_bytes(IDENTIFIERS))
        found = list(iter_identifiers(make_client(local_server), "scl", limit=2, page_size=3))
        assert len(found) == 2
        first = found[0]
        assert isinstance(first, ScieloIdentifier)
        assert first.code == "S1983-71512026000101004"
        assert first.collection == "scl"
        assert first.processing_date == "2026-07-23"
        assert first.doi == "10.14210/TVA.V28.20950"

    def test_pages_by_offset(self, routes: Routes, local_server: LocalServer) -> None:
        """按 ``offset`` 前进 ``len(objects)``."""
        page = json.loads(fixture_bytes(IDENTIFIERS))
        page["objects"] = page["objects"][:1]
        body = json.dumps(page).encode()
        routes.add(identifiers_path("scl", limit=1, offset=0), body)
        routes.add(identifiers_path("scl", limit=1, offset=1), body)
        routes.add(
            identifiers_path("scl", limit=1, offset=2),
            json.dumps({"meta": {}, "objects": []}).encode(),
        )
        found = list(iter_identifiers(make_client(local_server), "scl", page_size=1))
        assert len(found) == 2
        assert local_server.tracker.count() == 3

    def test_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 到了就停."""
        routes.add(identifiers_path("scl", limit=1), fixture_bytes(IDENTIFIERS))
        found = list(iter_identifiers(make_client(local_server), "scl", limit=1, page_size=1))
        assert len(found) == 1
        assert local_server.tracker.count() == 1

    @pytest.mark.parametrize("limit", [0, -1])
    def test_nonpositive_limit(self, local_server: LocalServer, limit: int) -> None:
        """limit <= 0 时不发请求."""
        assert list(iter_identifiers(make_client(local_server), "scl", limit=limit)) == []
        assert local_server.tracker.count() == 0

    def test_page_size_clamped(self, routes: Routes, local_server: LocalServer) -> None:
        """``page_size > 1000`` 被钳制 (实测源侧静默钳制)."""
        routes.add(identifiers_path("scl", limit=MAX_LIMIT), fixture_bytes(IDENTIFIERS))
        list(iter_identifiers(make_client(local_server), "scl", page_size=99999, limit=1))
        assert local_server.tracker.count(identifiers_path("scl", limit=MAX_LIMIT)) == 1

    def test_unknown_collection_is_empty(self, routes: Routes, local_server: LocalServer) -> None:
        """集合名打错时源侧给 total: 0 + 空数组 (不是 404)."""
        routes.add(
            identifiers_path("zzz", limit=2),
            json.dumps({"meta": {"collection": "zzz", "total": 0}, "objects": []}).encode(),
        )
        assert list(iter_identifiers(make_client(local_server), "zzz", page_size=2)) == []

    def test_bad_entry_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 code 的条目跳过."""
        routes.add(
            identifiers_path("scl", limit=2),
            json.dumps(
                {"meta": {}, "objects": ["junk", {"collection": "scl"}, {"code": "c"}]}
            ).encode(),
        )
        routes.add(identifiers_path("scl", limit=2, offset=3), b'{"meta": {}, "objects": []}')
        found = list(iter_identifiers(make_client(local_server), "scl", page_size=2))
        assert len(found) == 1
        assert found[0].code == "c"

    def test_missing_objects(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 objects 数组时抛错."""
        routes.add(identifiers_path("scl", limit=2), b'{"meta": {}}')
        with pytest.raises(FetchError, match="no objects array"):
            list(iter_identifiers(make_client(local_server), "scl", page_size=2))

    def test_non_dict_payload(self, routes: Routes, local_server: LocalServer) -> None:
        """响应是数组时抛错."""
        routes.add(identifiers_path("scl", limit=2), b"[]")
        with pytest.raises(FetchError, match="not an object"):
            list(iter_identifiers(make_client(local_server), "scl", page_size=2))


class TestIterJournals:
    """期刊标识."""

    def test_journals(self, routes: Routes, local_server: LocalServer) -> None:
        """源的 code 就是 ISSN."""
        body = json.dumps(
            {"meta": {"total": 2}, "objects": [{"code": "1676-5648"}, {"code": "0101-8108"}]}
        ).encode()
        routes.add(journals_path("scl", limit=2), body)
        routes.add(journals_path("scl", limit=2, offset=2), b'{"meta": {}, "objects": []}')
        found = list(iter_journals(make_client(local_server), "scl", page_size=2))
        assert found == ["1676-5648", "0101-8108"]

    def test_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 到了就停."""
        body = json.dumps({"objects": [{"code": "a"}, {"code": "b"}]}).encode()
        routes.add(journals_path("scl", limit=2), body)
        assert list(iter_journals(make_client(local_server), "scl", limit=1, page_size=2)) == ["a"]

    @pytest.mark.parametrize("limit", [0, -1])
    def test_nonpositive_limit(self, local_server: LocalServer, limit: int) -> None:
        """limit <= 0 时不发请求."""
        assert list(iter_journals(make_client(local_server), "scl", limit=limit)) == []
        assert local_server.tracker.count() == 0

    def test_keyless_entries_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 code 的条目跳过."""
        routes.add(
            journals_path("scl", limit=2),
            json.dumps({"objects": ["junk", {}, {"code": ""}, {"code": "ok"}]}).encode(),
        )
        routes.add(journals_path("scl", limit=2, offset=4), b'{"meta": {}, "objects": []}')
        assert list(iter_journals(make_client(local_server), "scl", page_size=2)) == ["ok"]

    def test_empty_page_stops(self, routes: Routes, local_server: LocalServer) -> None:
        """空页结束."""
        routes.add(journals_path("scl", limit=2), b'{"objects": []}')
        assert list(iter_journals(make_client(local_server), "scl", page_size=2)) == []


class TestGetArticle:
    """单篇查询."""

    def test_new_style_article(self, routes: Routes, local_server: LocalServer) -> None:
        """2026 年的记录 (顶层有 doi / title / publication_year)."""
        routes.add(article_path(NEW_CODE, "scl"), fixture_bytes(NEW_ARTICLE))
        article = get_article(make_client(local_server), NEW_CODE, "scl")
        assert article is not None
        assert isinstance(article, ScieloArticle)
        assert article.code == NEW_CODE
        assert article.collection == "scl"
        assert article.doi == "10.14210/TVA.V28.20950"
        assert article.document_type == "research-article"
        assert article.publication_year == "2026"
        assert article.journal_title == "Turismo: Visão e Ação"
        assert article.journal_issns == ("1983-7151",)
        assert article.volume == "28"
        assert article.issue is None

    def test_multilingual_titles(self, routes: Routes, local_server: LocalServer) -> None:
        """标题是多语言的, 按语言取."""
        routes.add(article_path(NEW_CODE, "scl"), fixture_bytes(NEW_ARTICLE))
        article = get_article(make_client(local_server), NEW_CODE, "scl")
        assert article is not None
        assert article.title("pt") is not None
        assert article.title("en") is not None
        assert article.title("pt") != article.title("en")
        assert article.title("zz") == article.title("pt")

    def test_authors_and_keywords(self, routes: Routes, local_server: LocalServer) -> None:
        """作者拼成「名 姓」, 关键词取 ``k``."""
        routes.add(article_path(NEW_CODE, "scl"), fixture_bytes(NEW_ARTICLE))
        article = get_article(make_client(local_server), NEW_CODE, "scl")
        assert article is not None
        assert len(article.authors) == 2
        assert article.authors[0].startswith("Karem Maria")
        assert article.keywords

    def test_old_style_article_only_html(self, routes: Routes, local_server: LocalServer) -> None:
        """⚠️ 老记录**只有 html 没有 pdf** —— 不能假设 pdf 一定存在."""
        routes.add(article_path(OLD_CODE, "scl"), fixture_bytes(OLD_ARTICLE))
        article = get_article(make_client(local_server), OLD_CODE, "scl")
        assert article is not None
        assert {item.format for item in article.fulltexts} == {"html"}
        assert article.urls(format="pdf") == ()
        assert article.urls(format="html")

    def test_new_style_has_pdf_and_html(self, routes: Routes, local_server: LocalServer) -> None:
        """新记录两种格式都有."""
        routes.add(article_path(NEW_CODE, "scl"), fixture_bytes(NEW_ARTICLE))
        article = get_article(make_client(local_server), NEW_CODE, "scl")
        assert article is not None
        assert {item.format for item in article.fulltexts} == {"pdf", "html"}
        assert all(isinstance(item, ScieloFulltext) for item in article.fulltexts)
        assert all(item.language for item in article.fulltexts)

    def test_old_style_has_no_doi(self, routes: Routes, local_server: LocalServer) -> None:
        """老记录顶层没有 doi, 从 ``v337`` 也取不到 -> None."""
        routes.add(article_path(OLD_CODE, "scl"), fixture_bytes(OLD_ARTICLE))
        article = get_article(make_client(local_server), OLD_CODE, "scl")
        assert article is not None
        assert article.doi is None

    def test_not_indexed_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """⚠️ 未收录时源侧返回字面量 ``null`` (HTTP 200), 归一为 None."""
        routes.add(article_path("NOTACODE", "scl"), fixture_bytes(NULL))
        assert get_article(make_client(local_server), "NOTACODE", "scl") is None

    def test_wrong_collection_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """集合传错时同样是 ``null``."""
        routes.add(article_path(NEW_CODE, "mex"), fixture_bytes(NULL))
        assert get_article(make_client(local_server), NEW_CODE, "mex") is None

    def test_doi_from_fields_when_top_level_absent(self) -> None:
        """顶层没有 doi 时从 ``v337`` 取."""
        payload = {
            "code": "c",
            "collection": "scl",
            "article": {"v337": [{"d": "10.1/x", "l": "pt"}, {"d": "10.2/y"}]},
        }
        article = parse_article(payload)
        assert article.doi == "10.1/x"


class TestParseArticle:
    """解析 (公开给 ingest 复用)."""

    def test_non_dict_payload(self) -> None:
        """不是对象时抛错."""
        with pytest.raises(FetchError, match="not an object"):
            parse_article(["junk"])

    def test_missing_article_block(self) -> None:
        """缺 ``article`` 块时字段全回退."""
        article = parse_article({"code": "c", "collection": "scl"})
        assert article.code == "c"
        assert article.titles == ()
        assert article.abstracts == ()
        assert article.authors == ()
        assert article.keywords == ()
        assert article.fulltexts == ()
        assert article.journal_issns == ()

    def test_wrong_typed_entry_fields(self) -> None:
        """条目类型不对时跳过."""
        payload = {
            "code": "c",
            "collection": "scl",
            "fulltexts": {"pdf": "not a dict", "html": {"en": "u", "pt": ""}},
            "article": {
                "v12": ["junk", {"l": 5, "_": "t"}],
                "v10": ["junk", {"n": 1, "s": 2}],
                "v85": ["junk", {"k": 1}],
                "v35": "not a list",
            },
        }
        article = parse_article(payload)
        assert article.titles == (("", "t"),)
        assert article.authors == ()
        assert article.keywords == ()
        assert [(item.format, item.language, item.url) for item in article.fulltexts] == [
            ("html", "en", "u")
        ]

    def test_non_dict_entries_skipped(self) -> None:
        """``_entry_text`` / ``_doi_from_fields`` 对非对象条目跳过."""
        payload = {
            "collection": "scl",
            "article": {
                "v880": ["junk", {"_": ""}, {"_": "S1"}],
                "v35": ["junk"],
                "v337": ["junk", {"d": ""}],
            },
        }
        article = parse_article(payload)
        assert article.code == "S1"
        assert article.journal_issns == ()
        assert article.doi is None

    def test_code_falls_back_to_v880(self) -> None:
        """顶层没有 code 时从 ``v880`` 取."""
        payload = {"collection": "scl", "article": {"v880": [{"_": "S123"}]}}
        assert parse_article(payload).code == "S123"

    def test_journal_title_falls_back_to_v30(self) -> None:
        """``title`` 块里没有期刊名时从 ``v30`` 取."""
        payload = {"code": "c", "article": {"v30": [{"_": "Rev"}]}}
        assert parse_article(payload).journal_title == "Rev"

    def test_issns_deduped(self) -> None:
        """``title.issns`` 与 ``v35`` 重复时去重."""
        payload = {
            "code": "c",
            "title": {"issns": ["0100-879X", "0100-879X"]},
            "article": {"v35": [{"_": "0100-879X"}]},
        }
        assert parse_article(payload).journal_issns == ("0100-879X",)

    def test_abstract_falls_back(self) -> None:
        """新记录用 ``v83``, 老记录用 ``v978``."""
        payload = {"code": "c", "article": {"v978": [{"l": "en", "_": "old abstract"}]}}
        assert parse_article(payload).abstract("en") == "old abstract"
        assert parse_article(payload).abstract() == "old abstract"

    def test_empty_abstracts(self) -> None:
        """没有摘要时 abstract() 给 None."""
        assert parse_article({"code": "c"}).abstract() is None

    def test_article_is_frozen(self) -> None:
        """结果是 frozen dataclass."""
        article = parse_article({"code": "c"})
        with pytest.raises(AttributeError):
            article.__setattr__("code", "x")

    def test_volume_issue(self) -> None:
        """``v31`` / ``v32`` 分别是卷与期."""
        payload = {"code": "c", "article": {"v31": [{"_": "31"}], "v32": [{"_": "8"}]}}
        article = parse_article(payload)
        assert article.volume == "31"
        assert article.issue == "8"

    def test_author_without_surname(self) -> None:
        """缺姓时只给名."""
        payload = {"code": "c", "article": {"v10": [{"n": "Solo"}]}}
        assert parse_article(payload).authors == ("Solo",)
