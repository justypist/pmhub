"""PMC OA (S3) service 的测试.

全部离线: 清单用真实行 (含实测的 ``.319`` / ``.2530`` 形态) 的 gz fixture,
元数据 JSON 用真实对象, 都是真的 HTTP 服务端拦下来的。
"""

from __future__ import annotations

import gzip
import json
from typing import TYPE_CHECKING, Any

import pytest
from tests.conftest import read_fixture

from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient
from pmhub.services.pmc_s3 import (
    INVENTORY_ENDPOINT,
    INVENTORY_PREFIX,
    OBJECT_ENDPOINT,
    S3_BASE,
    ArticleMeta,
    InventoryEntry,
    InventoryManifest,
    InventoryPart,
    PmcS3Error,
    fetch_article_meta,
    fetch_latest_manifest,
    fetch_manifest,
    iter_inventory,
    list_manifest_days,
    list_versions,
    object_url,
)

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

INVENTORY_FIXTURE = "tests/fixtures/pmc_inventory.csv.gz"
MANIFEST_FIXTURE = "tests/fixtures/pmc_manifest.json"
METADATA_FIXTURE = "tests/fixtures/pmc_metadata.json"
PART_A = f"/{INVENTORY_PREFIX}/data/part-a.csv.gz"
PART_B = f"/{INVENTORY_PREFIX}/data/part-b.csv.gz"
NEXT_TOKEN = "contin"  # noqa: S105  (S3 的 continuation token, 不是凭据)


def metadata_fixture() -> dict[str, Any]:
    """元数据 fixture (键是 ``<PMCID>.<version>``)."""
    return json.loads(read_fixture(METADATA_FIXTURE))


def manifest_fixture() -> dict[str, Any]:
    """manifest fixture."""
    return json.loads(read_fixture(MANIFEST_FIXTURE))


def list_xml(prefixes: list[str], *, truncated: bool = False, token: str = NEXT_TOKEN) -> bytes:
    """构造 S3 ListObjectsV2 的 XML 响应."""
    body = "".join(
        f"<CommonPrefixes><Prefix>{prefix}</Prefix></CommonPrefixes>" for prefix in prefixes
    )
    tail = f"<NextContinuationToken>{token}</NextContinuationToken>" if truncated else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>"
        f"{body}{tail}</ListBucketResult>"
    ).encode()


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """构造一个指向本地服务端的客户端."""
    return HttpClient(
        {
            OBJECT_ENDPOINT: Endpoint(
                OBJECT_ENDPOINT, server.base_url, max_in_flight=4, retries=retries
            ),
            INVENTORY_ENDPOINT: Endpoint(
                INVENTORY_ENDPOINT, server.base_url, max_in_flight=4, retries=retries
            ),
        }
    )


def route_manifest(routes: Routes, day: str = "2026-09-25T01-00Z") -> str:
    """把 manifest fixture 挂到某天的路径下, 并给出 part A/B 的内容."""
    routes.add(f"/{INVENTORY_PREFIX}/{day}/manifest.json", read_fixture(MANIFEST_FIXTURE))
    routes.add(PART_A, read_fixture(INVENTORY_FIXTURE))
    routes.add(
        PART_B, gzip.compress(b'"pmc-oa-opendata","metadata/PMC1.1.json","x","y"\n', mtime=0)
    )
    return day


def route_metadata(routes: Routes) -> None:
    """把元数据 fixture 里的对象逐一挂上."""
    for key, payload in metadata_fixture().items():
        routes.add(f"/metadata/{key}.json", json.dumps(payload).encode())


class TestConstants:
    """端点与路径常量."""

    def test_paths_are_relative(self) -> None:
        """service 只提供路径, origin 由端点提供."""
        assert S3_BASE.startswith("https://")
        assert not INVENTORY_PREFIX.startswith("/")
        assert INVENTORY_ENDPOINT == "pmc-inventory"
        assert OBJECT_ENDPOINT == "pmc-object"

    def test_inventory_endpoints_registered(self) -> None:
        """两个端点名都在预置端点表里, 且逐篇路径是并发而非限速."""
        assert ENDPOINTS[OBJECT_ENDPOINT].base_url == S3_BASE
        assert ENDPOINTS[OBJECT_ENDPOINT].rate is None
        assert ENDPOINTS[OBJECT_ENDPOINT].max_in_flight >= 50
        assert ENDPOINTS[INVENTORY_ENDPOINT].rate is None


class TestInventoryEntry:
    """清单行的结构解析."""

    def test_key_helpers(self) -> None:
        """从 key 里拆出 PMCID 与版本号."""
        entry = InventoryEntry("pmc-oa-opendata", "metadata/PMC10686310.1.json", "t", "e")
        assert entry.pmcid == "PMC10686310"
        assert entry.version == 1
        assert entry.versioned_name == "PMC10686310.1"

    def test_pmcid_uppercased(self) -> None:
        """小写输入也归成大写 PMCID."""
        entry = InventoryEntry("b", "metadata/pmc123.4.json", "t", "e")
        assert entry.pmcid == "PMC123"
        assert entry.version == 4

    def test_non_metadata_key(self) -> None:
        """不是 metadata 键时两个属性都给 None."""
        entry = InventoryEntry("b", "PMC123.1/PMC123.1.xml", "t", "e")
        assert entry.pmcid is None
        assert entry.version is None

    def test_high_version_is_not_special(self) -> None:
        """``.319`` / ``.2530`` 这样的版本号**不做任何过滤** —— 实测它们可能是真的."""
        entry = InventoryEntry("b", "metadata/PMC9751226.2530.json", "t", "e")
        assert entry.version == 2530

    def test_versioned_name_keeps_dots(self) -> None:
        """versioned_name 只剥 metadata/ 前缀与 .json 后缀."""
        entry = InventoryEntry("b", "metadata/PMC9701239.319.json", "t", "e")
        assert entry.versioned_name == "PMC9701239.319"


class TestListManifestDays:
    """日期目录列举."""

    def test_days_newest_first(self, routes: Routes, local_server: LocalServer) -> None:
        """日期由新到旧, 且非日期目录被滤掉."""
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            list_xml(
                [
                    f"{INVENTORY_PREFIX}/2026-09-22T01-00Z/",
                    f"{INVENTORY_PREFIX}/2026-09-25T01-00Z/",
                    f"{INVENTORY_PREFIX}/data/",
                    f"{INVENTORY_PREFIX}/hive/",
                ]
            ),
        )
        days = list_manifest_days(make_client(local_server))
        assert days == ("2026-09-25T01-00Z", "2026-09-22T01-00Z")

    def test_limit_keeps_newest(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 取最近的若干个."""
        prefixes = [f"{INVENTORY_PREFIX}/2026-09-{day:02d}T01-00Z/" for day in range(1, 12)]
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            list_xml(prefixes),
        )
        assert list_manifest_days(make_client(local_server), limit=3) == (
            "2026-09-11T01-00Z",
            "2026-09-10T01-00Z",
            "2026-09-09T01-00Z",
        )

    def test_limit_zero_reads_nothing(self, local_server: LocalServer) -> None:
        """limit=0 时不发请求."""
        assert list_manifest_days(make_client(local_server), limit=0) == ()
        assert local_server.tracker.count() == 0

    def test_pagination_follows_token(self, routes: Routes, local_server: LocalServer) -> None:
        """IsTruncated 为真时按 token 翻页."""
        first = (
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F"
        )
        second = first + f"&continuation-token={NEXT_TOKEN}"
        routes.add(first, list_xml([f"{INVENTORY_PREFIX}/2026-09-24T01-00Z/"], truncated=True))
        routes.add(second, list_xml([f"{INVENTORY_PREFIX}/2026-09-25T01-00Z/"]))
        days = list_manifest_days(make_client(local_server))
        assert days == ("2026-09-25T01-00Z", "2026-09-24T01-00Z")

    def test_truncated_without_token_stops(self, routes: Routes, local_server: LocalServer) -> None:
        """声明截断却不给 token 时停止, 不无限循环."""
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            b'<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            b"<IsTruncated>true</IsTruncated></ListBucketResult>",
        )
        assert list_manifest_days(make_client(local_server)) == ()

    def test_non_xml_response_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """列举接口回的体不是 XML 时抛 PmcS3Error."""
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            b"<html>gateway error</html",
        )
        with pytest.raises(PmcS3Error, match="not valid XML"):
            list_manifest_days(make_client(local_server))


class TestFetchManifest:
    """manifest 解析."""

    def test_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """bucket / 格式 / schema / part 列表都取出."""
        route_manifest(routes)
        manifest = fetch_manifest(make_client(local_server), "2026-09-25T01-00Z")
        assert manifest.source_bucket == "pmc-oa-opendata"
        assert manifest.file_format == "CSV"
        assert manifest.file_schema == "Bucket, Key, LastModifiedDate, ETag"
        assert len(manifest.files) == 2
        assert manifest.total_size == sum(part.size for part in manifest.files)

    def test_part_path_has_leading_slash(self, routes: Routes, local_server: LocalServer) -> None:
        """part 的 path 以 ``/`` 开头 (相对路径, origin 由端点给)."""
        route_manifest(routes)
        manifest = fetch_manifest(make_client(local_server), "2026-09-25T01-00Z")
        assert manifest.files[0].path == PART_A
        assert manifest.files[0].md5 == "8cb281fa2ae396516d15eeafe299e538"

    def test_not_an_object_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """manifest 是数组时抛错."""
        routes.add(f"/{INVENTORY_PREFIX}/x/manifest.json", b"[]")
        with pytest.raises(PmcS3Error, match="not an object"):
            fetch_manifest(make_client(local_server), "x")

    def test_missing_files_array_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 files 数组时抛错."""
        routes.add(f"/{INVENTORY_PREFIX}/x/manifest.json", b'{"sourceBucket": "b"}')
        with pytest.raises(PmcS3Error, match="no files array"):
            fetch_manifest(make_client(local_server), "x")

    def test_bad_part_entries_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """part 条目缺 key 或不是对象时跳过, 不中断."""
        payload = {
            "sourceBucket": "b",
            "files": [
                "junk",
                {"size": 1},
                {"key": "a.csv.gz", "size": 2, "MD5checksum": "m"},
                {"key": "b.csv.gz", "size": "big"},
            ],
        }
        routes.add(f"/{INVENTORY_PREFIX}/x/manifest.json", json.dumps(payload).encode())
        manifest = fetch_manifest(make_client(local_server), "x")
        assert [part.key for part in manifest.files] == ["a.csv.gz", "b.csv.gz"]
        assert manifest.files[1].size == 0
        assert manifest.files[1].md5 == ""

    def test_missing_scalar_fields_default(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 sourceBucket / fileFormat 等标量字段时给空串."""
        routes.add(f"/{INVENTORY_PREFIX}/x/manifest.json", b'{"files": []}')
        manifest = fetch_manifest(make_client(local_server), "x")
        assert manifest.source_bucket == ""
        assert manifest.file_format == ""
        assert manifest.files == ()


class TestFetchLatestManifest:
    """「最新一天不可用就回退」."""

    def test_returns_newest_when_all_parts_present(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """分片齐全时取最新一天."""
        route_manifest(routes, "2026-09-25T01-00Z")
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            list_xml([f"{INVENTORY_PREFIX}/2026-09-25T01-00Z/"]),
        )
        day, manifest = fetch_latest_manifest(make_client(local_server))
        assert day == "2026-09-25T01-00Z"
        assert len(manifest.files) == 2

    def test_falls_back_when_a_part_is_missing(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """最新一天的 part 404 时回退到前一天 (实测 2026-09-22 就是这种)."""
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            list_xml(
                [f"{INVENTORY_PREFIX}/2026-09-25T01-00Z/", f"{INVENTORY_PREFIX}/2026-09-24T01-00Z/"]
            ),
        )
        # 09-25 的 manifest 引用了一个不存在的 part (边生成边交付的典型形态)
        stale = manifest_fixture()
        stale["files"][0]["key"] = f"{INVENTORY_PREFIX}/data/gone.csv.gz"
        routes.add(
            f"/{INVENTORY_PREFIX}/2026-09-25T01-00Z/manifest.json", json.dumps(stale).encode()
        )
        routes.add(PART_B, b"x")
        route_manifest(routes, "2026-09-24T01-00Z")
        day, _ = fetch_latest_manifest(make_client(local_server))
        assert day == "2026-09-24T01-00Z"

    def test_all_days_missing_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """全部候选日期都缺分片时抛错."""
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            list_xml([f"{INVENTORY_PREFIX}/2026-09-25T01-00Z/"]),
        )
        routes.add(
            f"/{INVENTORY_PREFIX}/2026-09-25T01-00Z/manifest.json", read_fixture(MANIFEST_FIXTURE)
        )
        with pytest.raises(PmcS3Error, match="no usable manifest"):
            fetch_latest_manifest(make_client(local_server))

    def test_size_mismatch_is_only_a_warning(
        self, routes: Routes, local_server: LocalServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        """对象的实际大小与 manifest 不符时只告警, 不当成缺失."""
        manifest = manifest_fixture()
        manifest["files"][0]["size"] = 1
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            list_xml([f"{INVENTORY_PREFIX}/2026-09-25T01-00Z/"]),
        )
        routes.add(
            f"/{INVENTORY_PREFIX}/2026-09-25T01-00Z/manifest.json", json.dumps(manifest).encode()
        )
        routes.add(PART_A, read_fixture(INVENTORY_FIXTURE))
        routes.add(PART_B, b"x")
        with caplog.at_level("WARNING"):
            day, _ = fetch_latest_manifest(make_client(local_server))
        assert day == "2026-09-25T01-00Z"
        assert "manifest says" in caplog.text

    def test_no_size_header_is_not_a_mismatch(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """对象不声明 Content-Length 时不去比对大小."""
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            list_xml([f"{INVENTORY_PREFIX}/2026-09-25T01-00Z/"]),
        )
        routes.add(
            f"/{INVENTORY_PREFIX}/2026-09-25T01-00Z/manifest.json",
            read_fixture(MANIFEST_FIXTURE),
        )
        routes.add(PART_A, read_fixture(INVENTORY_FIXTURE)).omit_content_length(PART_A)
        routes.add(PART_B, b"x").omit_content_length(PART_B)
        day, _ = fetch_latest_manifest(make_client(local_server))
        assert day == "2026-09-25T01-00Z"

    def test_pagination_that_never_terminates_raises(
        self, routes: Routes, local_server: LocalServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """源侧永远声明还有下一页时抛错, 不无限翻下去."""
        monkeypatch.setattr("pmhub.services.pmc_s3._MAX_PAGES", 2)
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F",
            list_xml([f"{INVENTORY_PREFIX}/2026-09-25T01-00Z/"], truncated=True),
        )
        routes.add(
            "/?list-type=2&prefix=inventory-reports%2Fpmc-oa-opendata%2Fmetadata%2F&delimiter=%2F"
            f"&continuation-token={NEXT_TOKEN}",
            list_xml([f"{INVENTORY_PREFIX}/2026-09-25T01-00Z/"], truncated=True),
        )
        with pytest.raises(PmcS3Error, match="did not terminate"):
            list_manifest_days(make_client(local_server))


class TestIterInventory:
    """清单流式遍历."""

    @pytest.fixture
    def client(self, routes: Routes, local_server: LocalServer) -> HttpClient:
        """挂好 manifest 与两个 part 的客户端."""
        route_manifest(routes)
        return make_client(local_server)

    def test_yields_all_rows(self, client: HttpClient) -> None:
        """两个 part 的行都产出."""
        manifest = fetch_manifest(client, "2026-09-25T01-00Z")
        rows = list(iter_inventory(client, manifest))
        assert len(rows) == 30
        assert all(isinstance(row, InventoryEntry) for row in rows)

    def test_fields_parsed_from_fixture(self, client: HttpClient) -> None:
        """4 列都按位置解出 (无表头, 全部带引号)."""
        manifest = fetch_manifest(client, "2026-09-25T01-00Z")
        first = next(iter(iter_inventory(client, manifest)))
        assert first.bucket == "pmc-oa-opendata"
        assert first.key.startswith("metadata/PMC")
        assert first.etag
        assert first.last_modified.endswith("Z")

    def test_high_versions_are_not_filtered(self, client: HttpClient) -> None:
        """``.319`` / ``.2530`` / ``.2665`` 行照旧产出 (实测它们可能是真对象)."""
        manifest = fetch_manifest(client, "2026-09-25T01-00Z")
        versions = {row.version for row in iter_inventory(client, manifest)}
        assert 319 in versions
        assert 2530 in versions
        assert 2665 in versions

    def test_empty_object_skipped(self, client: HttpClient) -> None:
        """指向不存在的对象的行不会中断遍历 (key 里含 10686310.319)."""
        manifest = fetch_manifest(client, "2026-09-25T01-00Z")
        keys = [row.key for row in iter_inventory(client, manifest)]
        assert "metadata/PMC10686310.319.json" in keys

    def test_missing_part_is_skipped_with_warning(
        self, routes: Routes, local_server: LocalServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        """一个 part 404 时不中断, 记日志并继续下一个 part."""
        route_manifest(routes)
        routes.bodies.pop(PART_A)  # 删掉第一个 part
        client = make_client(local_server)
        manifest = fetch_manifest(client, "2026-09-25T01-00Z")
        with caplog.at_level("WARNING"):
            rows = list(iter_inventory(client, manifest))
        assert len(rows) == 1
        assert "skipping part" in caplog.text

    def test_malformed_row_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """列数不对的行跳过."""
        body = (
            b'"b","metadata/PMC1.1.json","t","e"\n'
            b'"only","two"\n'
            b'"b","metadata/PMC2.1.json","t","e"\n'
        )
        manifest = InventoryManifest(
            source_bucket="b",
            file_format="CSV",
            file_schema="s",
            files=(InventoryPart("p.csv.gz", len(body), "m"),),
        )
        routes.add("/p.csv.gz", gzip.compress(body, mtime=0))
        rows = list(iter_inventory(make_client(local_server), manifest))
        assert [row.pmcid for row in rows] == ["PMC1", "PMC2"]

    def test_returns_iterator(self, client: HttpClient) -> None:
        """返回惰性迭代器."""
        manifest = fetch_manifest(client, "2026-09-25T01-00Z")
        got = iter(iter_inventory(client, manifest))
        assert not isinstance(got, list)
        assert next(got) is not None


class TestFetchArticleMeta:
    """逐篇元数据."""

    @pytest.fixture
    def client(self, routes: Routes, local_server: LocalServer) -> HttpClient:
        """挂好元数据对象的客户端."""
        route_metadata(routes)
        return make_client(local_server)

    def test_full_record(self, client: HttpClient) -> None:
        """15 个字段都取出, 类型正确."""
        meta = fetch_article_meta(client, "PMC10686310", 1)
        assert meta == ArticleMeta(
            pmcid="PMC10686310",
            version=1,
            pmid=38031574,
            doi="10.31083/j.rcm2305183",
            mid=None,
            title="Review of Lipid-Lowering Therapy in Women from Reproductive to Postmenopausal Years",
            citation="Rev Cardiovasc Med. 2022 May 19;23(5):183. doi: 10.31083/j.rcm2305183",
            is_pmc_openaccess=True,
            is_manuscript=False,
            is_historical_ocr=False,
            is_retracted=False,
            license_code="CC BY",
            pdf_url="s3://pmc-oa-opendata/PMC10686310.1/PMC10686310.1.pdf?md5=a07db49207378a3cc53e84793044abe0",
            xml_url="s3://pmc-oa-opendata/PMC10686310.1/PMC10686310.1.xml?md5=e2db7614977a75684895e33b8281120f",
            text_url="s3://pmc-oa-opendata/PMC10686310.1/PMC10686310.1.txt?md5=dc558270194b954c4eb1214ec81f3035",
            media_urls=(
                "s3://pmc-oa-opendata/PMC10686310.1/2153-8174-23-5-183-g1.jpg?md5=43edd69d70ed1fdc105b6b134d8191ae",
                "s3://pmc-oa-opendata/PMC10686310.1/2153-8174-23-5-183-g2.jpg?md5=167d671ae2214781e617319ae3d4fc19",
            ),
        )

    def test_field_order_does_not_matter(self, client: HttpClient) -> None:
        """字段顺序不同也解得对 (实测 pdf/text/xml 顺序会换位)."""
        meta = fetch_article_meta(client, "PMC10686310", 1)
        assert meta is not None
        assert meta.pdf_url
        assert meta.pdf_url.endswith(".pdf?md5=a07db49207378a3cc53e84793044abe0")
        assert meta.text_url
        assert ".txt" in meta.text_url
        assert meta.xml_url
        assert ".xml" in meta.xml_url

    def test_missing_optional_fields(self, client: HttpClient) -> None:
        """没有 pdf_url / media_urls 的版本正确产出 None / 空元组."""
        meta = fetch_article_meta(client, "PMC1234567", 2)
        assert meta is not None
        assert meta.pdf_url is None
        assert meta.media_urls == ()
        assert meta.has_pdf is False
        assert meta.license_code is None
        assert meta.mid == "NIHMS999999"
        assert meta.is_retracted is True

    def test_null_doi_and_pmid(self, client: HttpClient) -> None:
        """doi / pmid 为 null 时给 None."""
        meta = fetch_article_meta(client, "PMC10000000", 1)
        assert meta is not None
        assert meta.doi is None
        assert meta.pmid == 37471719
        assert meta.license_code == "CC0"
        assert meta.is_historical_ocr is True

    def test_all_media_urls_kept(self, client: HttpClient) -> None:
        """media_urls 全部保留, 不止第一条."""
        meta = fetch_article_meta(client, "PMC10686310", 1)
        assert meta is not None
        assert len(meta.media_urls) == 2

    def test_manuscript_flags(self, client: HttpClient) -> None:
        """手稿的 is_manuscript / license TDM 正确."""
        meta = fetch_article_meta(client, "PMC9701239", 319)
        assert meta is not None
        assert meta.is_manuscript is True
        assert meta.is_pmc_openaccess is False
        assert meta.license_code == "TDM"
        assert meta.mid == "NIHMS1836332"

    def test_nonexistent_object_returns_none(self, client: HttpClient) -> None:
        """对象不存在返回 None (幻影行的权威判据)."""
        assert fetch_article_meta(client, "PMC10686310", 319) is None

    def test_pmcid_is_uppercased(self, client: HttpClient) -> None:
        """传小写 PMCID 也能取到."""
        assert fetch_article_meta(client, "pmc10686310", 1) is not None

    def test_non_object_body_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """对象存在但不是 JSON 对象时抛错, 不当成「不存在」."""
        routes.add("/metadata/PMC1.1.json", b"[1, 2, 3]")
        with pytest.raises(PmcS3Error, match="not an object"):
            fetch_article_meta(make_client(local_server), "PMC1", 1)

    def test_non_integer_version_becomes_zero(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """version 不是整数 (或是布尔) 时给 0, 不抛错也不隐式转换."""
        routes.add("/metadata/PMC1.1.json", b'{"pmcid": "PMC1", "version": true, "title": "t"}')
        meta = fetch_article_meta(make_client(local_server), "PMC1", 1)
        assert meta is not None
        assert meta.version == 0
        assert meta.pmid is None

    def test_pmid_zero_becomes_none(self, routes: Routes, local_server: LocalServer) -> None:
        """pmid 为 0 时归成 None (0 不是合法 PMID)."""
        routes.add("/metadata/PMC1.1.json", b'{"pmcid": "PMC1", "version": 1, "pmid": 0}')
        meta = fetch_article_meta(make_client(local_server), "PMC1", 1)
        assert meta is not None
        assert meta.pmid is None

    def test_media_urls_with_non_string_items(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """media_urls 里的非字符串元素被剔除."""
        routes.add(
            "/metadata/PMC1.1.json",
            b'{"pmcid": "PMC1", "version": 1, "media_urls": ["a.jpg", null, 3, ""]}',
        )
        meta = fetch_article_meta(make_client(local_server), "PMC1", 1)
        assert meta is not None
        assert meta.media_urls == ("a.jpg",)

    def test_wrong_typed_flags_are_false(self, routes: Routes, local_server: LocalServer) -> None:
        """布尔位不是 true 就算 False (源用真 JSON 布尔)."""
        routes.add(
            "/metadata/PMC1.1.json",
            b'{"pmcid": "PMC1", "version": 1, "is_manuscript": "yes", "is_retracted": 1}',
        )
        meta = fetch_article_meta(make_client(local_server), "PMC1", 1)
        assert meta is not None
        assert meta.is_manuscript is False
        assert meta.is_retracted is False

    def test_wrong_typed_strings_fall_back(self, routes: Routes, local_server: LocalServer) -> None:
        """字符串字段类型不对时给空串 / None."""
        routes.add(
            "/metadata/PMC1.1.json",
            b'{"pmcid": 5, "version": 1, "title": null, "doi": 7, "license_code": ""}',
        )
        meta = fetch_article_meta(make_client(local_server), "PMC1", 1)
        assert meta is not None
        assert meta.pmcid == ""
        assert meta.title == ""
        assert meta.doi is None
        assert meta.license_code is None

    def test_server_error_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """500 照旧冒泡, 不降级成 None."""
        routes.add("/metadata/PMC1.1.json", b"x").fail("/metadata/PMC1.1.json", [500])
        with pytest.raises(FetchError):
            fetch_article_meta(make_client(local_server), "PMC1", 1)


class TestListVersions:
    """版本前缀列举."""

    def test_returns_sorted_versions(self, routes: Routes, local_server: LocalServer) -> None:
        """只回真实存在的版本号, 升序."""
        routes.add(
            "/?list-type=2&prefix=PMC10686310.&delimiter=%2F",
            list_xml(["PMC10686310.1/"]),
        )
        assert list_versions(make_client(local_server), "PMC10686310") == (1,)

    def test_phantom_version_absent(self, routes: Routes, local_server: LocalServer) -> None:
        """幻影的 319 不在结果里 (实测 PMC10686310 只有 .1)."""
        routes.add(
            "/?list-type=2&prefix=PMC10686310.&delimiter=%2F",
            list_xml(["PMC10686310.1/"]),
        )
        assert 319 not in list_versions(make_client(local_server), "PMC10686310")

    def test_multiple_versions_sorted(self, routes: Routes, local_server: LocalServer) -> None:
        """多版本按数值升序, 不是字典序."""
        routes.add(
            "/?list-type=2&prefix=PMC1.&delimiter=%2F",
            list_xml(["PMC1.10/", "PMC1.2/", "PMC1.1/"]),
        )
        assert list_versions(make_client(local_server), "PMC1") == (1, 2, 10)

    def test_non_numeric_prefix_ignored(self, routes: Routes, local_server: LocalServer) -> None:
        """前缀里混进非版本号的目录时忽略."""
        routes.add(
            "/?list-type=2&prefix=PMC1.&delimiter=%2F",
            list_xml(["PMC1.backup/", "PMC1.3/"]),
        )
        assert list_versions(make_client(local_server), "PMC1") == (3,)

    def test_unknown_pmcid_is_empty(self, routes: Routes, local_server: LocalServer) -> None:
        """不存在的 PMCID 给空元组."""
        routes.add("/?list-type=2&prefix=PMC999.&delimiter=%2F", list_xml([]))
        assert list_versions(make_client(local_server), "PMC999") == ()

    def test_pmcid_uppercased_in_url(self, routes: Routes, local_server: LocalServer) -> None:
        """URL 里用大写 PMCID."""
        routes.add("/?list-type=2&prefix=PMC5.&delimiter=%2F", list_xml(["PMC5.1/"]))
        assert list_versions(make_client(local_server), "pmc5") == (1,)


class TestObjectUrl:
    """s3:// -> HTTPS."""

    def test_converts_and_keeps_md5(self) -> None:
        """转成 HTTPS 并保留 ?md5=."""
        got = object_url("s3://pmc-oa-opendata/PMC1.1/PMC1.1.pdf?md5=abc")
        assert got == f"{S3_BASE}/PMC1.1/PMC1.1.pdf?md5=abc"

    def test_already_https_passthrough(self) -> None:
        """本来就是 HTTP(S) 时原样返回."""
        url = "https://example.org/x.pdf"
        assert object_url(url) == url

    def test_matches_metadata_field(self) -> None:
        """对真实元数据里的 pdf_url 生效."""
        meta = ArticleMeta(
            pmcid="PMC1",
            version=1,
            pmid=None,
            doi=None,
            mid=None,
            title="t",
            citation="c",
            is_pmc_openaccess=True,
            is_manuscript=False,
            is_historical_ocr=False,
            is_retracted=False,
            license_code=None,
            pdf_url="s3://pmc-oa-opendata/PMC1.1/PMC1.1.pdf?md5=deadbeef",
            xml_url=None,
            text_url=None,
            media_urls=(),
        )
        assert meta.pdf_url is not None
        assert object_url(meta.pdf_url).startswith(f"{S3_BASE}/PMC1.1/")
        assert meta.has_pdf is True
        assert meta.key == "PMC1.1"

    def test_no_query_string(self) -> None:
        """没有 ?md5= 时不补问号."""
        assert object_url("s3://bucket/key.txt") == "https://bucket.s3.amazonaws.com/key.txt"


class TestInventoryFixtureShape:
    """fixture 本身要反映实测形态."""

    def test_fixture_has_no_header_and_four_columns(self) -> None:
        """无表头, 4 列, 全部带双引号."""
        text = gzip.decompress(read_fixture(INVENTORY_FIXTURE)).decode()
        lines = text.strip().splitlines()
        assert all(line.count('"') == 8 for line in lines)
        assert not lines[0].startswith("Bucket")

    def test_fixture_carries_the_documented_versions(self) -> None:
        """fixture 里既有常态版本也有实测到的异常版本."""
        entries = [
            InventoryEntry("b", line.split('","')[1], "t", "e")
            for line in gzip.decompress(read_fixture(INVENTORY_FIXTURE))
            .decode()
            .strip()
            .splitlines()
        ]
        versions = {entry.version for entry in entries}
        assert 1 in versions
        assert 319 in versions
