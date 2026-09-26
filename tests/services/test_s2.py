"""Semantic Scholar service 的测试.

离线: 免费样本用真实 fixture (100 条, 22 KB), 变体形态 (``externalids`` 为 null、
内层全 null、驼峰键名) 用手工构造的字节补上。

⚠️ **实测更正任务文档**: 那份 fixture 的 100 条样本里 ``externalids`` **全部是对象**
(没有 null 记录), 键名是**驼峰** ``externalids`` 内层用 ``CorpusId``/``PubMedCentral``。
所以「样本里很多记录该字段为 null」这一条在样本上不成立 —— 但**解析必须容忍它**,
因为 papers 全量数据集里确实存在 (200M <> 100 条样本)。
"""

from __future__ import annotations

import gzip
import json
from typing import TYPE_CHECKING, Any

import pytest
from tests.conftest import read_fixture

from pmhub.services.net import ENDPOINTS, Endpoint, FetchError, HttpClient, TransientError
from pmhub.services.s2 import (
    API_ENDPOINT,
    ID_PREFIXES,
    SAMPLE_ENDPOINT,
    ExternalIds,
    InvalidApiKey,
    Paper,
    fetch_release_readme,
    get_paper,
    iter_papers,
    iter_sample_papers,
    list_dataset_files,
    list_releases,
    list_sample_files,
)

if TYPE_CHECKING:
    from tests.services._server import LocalServer, Routes

SAMPLE_FIXTURE = "tests/fixtures/s2_papers_sample.jsonl.gz"
SAMPLE_PATH = "/ai2-s2ag/samples/papers/papers-sample.jsonl.gz"
SHARD_URL = "https://s3-us-west-2.amazonaws.com" + SAMPLE_PATH
SHARD_PATH = SAMPLE_PATH
SAMPLE_MANIFEST_PATH = "/ai2-s2ag/samples/MANIFEST.txt"


def sample_records() -> list[dict[str, Any]]:
    """fixture 里的原始记录."""
    with gzip.open(SAMPLE_FIXTURE, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def jsonl_bytes(records: list[Any]) -> bytes:
    """把记录压成 gzip JSONL."""
    body = "\n".join(json.dumps(item) for item in records) + "\n"
    return gzip.compress(body.encode(), mtime=0)


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """构造一个指向本地服务端的客户端."""
    return HttpClient(
        {
            API_ENDPOINT: Endpoint(API_ENDPOINT, server.base_url, max_in_flight=1, retries=retries),
            SAMPLE_ENDPOINT: Endpoint(
                SAMPLE_ENDPOINT, server.base_url, max_in_flight=4, retries=retries
            ),
        }
    )


class TestEndpoints:
    """端点常量."""

    def test_registered(self) -> None:
        """两个端点都在预置表里, 且 API 是 1 RPS 的低速."""
        assert ENDPOINTS[API_ENDPOINT].base_url.endswith("api.semanticscholar.org")
        assert ENDPOINTS[API_ENDPOINT].rate == 1.0
        assert ENDPOINTS[SAMPLE_ENDPOINT].rate is None

    def test_pmc_prefix_is_not_supported(self) -> None:
        """``PMC`` 不在支持的前缀里 (实测查不到)."""
        assert "PMC" not in ID_PREFIXES
        assert "DOI" in ID_PREFIXES
        assert "PMID" in ID_PREFIXES
        assert "ARXIV" in ID_PREFIXES


class TestIterSamplePapers:
    """免费样本遍历."""

    def test_all_records(self, routes: Routes, local_server: LocalServer) -> None:
        """100 条样本全部产出."""
        routes.add(SAMPLE_PATH, read_fixture(SAMPLE_FIXTURE))
        got = list(iter_sample_papers(make_client(local_server)))
        assert len(got) == len(sample_records())
        assert all(isinstance(paper, Paper) for paper in got)

    def test_pubmed_central_is_bare_digits(self, routes: Routes, local_server: LocalServer) -> None:
        """``PubMedCentral`` 是裸数字, **不含 PMC 前缀** (补前缀交给 ingest)."""
        routes.add(SAMPLE_PATH, read_fixture(SAMPLE_FIXTURE))
        with_pmc = [
            paper
            for paper in iter_sample_papers(make_client(local_server))
            if paper.external_ids and paper.external_ids.pubmed_central
        ]
        assert with_pmc
        for paper in with_pmc:
            assert paper.external_ids is not None
            assert paper.external_ids.pubmed_central is not None
            assert paper.external_ids.pubmed_central.isdigit()
            assert not paper.external_ids.pubmed_central.startswith("PMC")

    def test_five_ids_on_one_record(self, routes: Routes, local_server: LocalServer) -> None:
        """实测存在一条记录同时给出五种 ID 的例子 (样本里有 3 条带 PMC)."""
        routes.add(SAMPLE_PATH, read_fixture(SAMPLE_FIXTURE))
        papers = [
            paper
            for paper in iter_sample_papers(make_client(local_server))
            if paper.external_ids and paper.external_ids.pubmed_central and paper.external_ids.doi
        ]
        assert papers
        first = papers[0]
        assert first.external_ids is not None
        assert first.external_ids.corpus_id
        assert first.external_ids.pubmed
        assert first.external_ids.pubmed_central
        assert first.external_ids.doi
        # 五种 ID 齐全的那条 (实测样本里第 2 条: MAG + CorpusId + PubMed + DOI + PMC)
        full = next(
            paper
            for paper in papers
            if paper.external_ids and paper.external_ids.mag and paper.external_ids.arxiv is None
        )
        assert full.external_ids is not None
        assert full.external_ids.mag

    def test_ids_none_values_kept_as_none(self, routes: Routes, local_server: LocalServer) -> None:
        """内层为 null 的 ID 产出 None, 不变成空串."""
        record = {
            "corpusid": 1,
            "externalids": {
                "MAG": None,
                "CorpusId": "1",
                "ACL": None,
                "PubMed": None,
                "DOI": None,
                "PubMedCentral": None,
                "DBLP": None,
                "ArXiv": None,
            },
        }
        routes.add(SAMPLE_PATH, jsonl_bytes([record]))
        paper = next(iter_sample_papers(make_client(local_server)))
        assert paper.external_ids is not None
        assert paper.external_ids.doi is None
        assert paper.external_ids.pubmed is None
        assert paper.external_ids.pubmed_central is None
        assert paper.external_ids.has_any_external is False

    def test_externalids_null_gives_none(self, routes: Routes, local_server: LocalServer) -> None:
        """``externalids`` 为 null 时产出 ``None`` 而不是报错."""
        routes.add(SAMPLE_PATH, jsonl_bytes([{"corpusid": 7, "externalids": None, "title": "t"}]))
        paper = next(iter_sample_papers(make_client(local_server)))
        assert paper.external_ids is None
        assert paper.corpus_id == 7

    def test_camel_case_key_accepted(self, routes: Routes, local_server: LocalServer) -> None:
        """API 返回的驼峰 ``externalIds`` 也认."""
        record = {"corpusId": 9, "externalIds": {"DOI": "10.1/a", "PubMedCentral": "123"}}
        routes.add(SAMPLE_PATH, jsonl_bytes([record]))
        paper = next(iter_sample_papers(make_client(local_server)))
        assert paper.external_ids is not None
        assert paper.external_ids.doi == "10.1/a"
        assert paper.external_ids.pubmed_central == "123"

    def test_absent_key_gives_none(self, routes: Routes, local_server: LocalServer) -> None:
        """两个键名都没有时给 None."""
        routes.add(SAMPLE_PATH, jsonl_bytes([{"corpusid": 1, "title": "t"}]))
        assert next(iter_sample_papers(make_client(local_server))).external_ids is None

    def test_non_dict_external_ids_gives_none(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """``externalids`` 是字符串等非对象时给 None (形态未完全确认, 不能崩)."""
        routes.add(SAMPLE_PATH, jsonl_bytes([{"corpusid": 1, "externalids": '{"DOI": "x"}'}]))
        assert next(iter_sample_papers(make_client(local_server))).external_ids is None

    def test_corpus_id_from_string(self, routes: Routes, local_server: LocalServer) -> None:
        """内层的 ``CorpusId`` 是字符串时转成整数."""
        routes.add(
            SAMPLE_PATH, jsonl_bytes([{"corpusid": 1, "externalids": {"CorpusId": "4314121"}}])
        )
        paper = next(iter_sample_papers(make_client(local_server)))
        assert paper.external_ids is not None
        assert paper.external_ids.corpus_id == 4314121

    def test_malformed_line_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """坏行跳过, 不让整条流断掉."""
        body = b'{"corpusid": 1, "title": "ok"}\n{not json\n'
        routes.add(SAMPLE_PATH, gzip.compress(body, mtime=0))
        assert len(list(iter_sample_papers(make_client(local_server)))) == 1

    def test_empty_stream_is_transient(self, routes: Routes, local_server: LocalServer) -> None:
        """解压后没有行时抛 TransientError."""
        routes.add(SAMPLE_PATH, gzip.compress(b"", mtime=0))
        with pytest.raises(TransientError, match="empty jsonl"):
            list(iter_sample_papers(make_client(local_server)))

    def test_blank_lines_do_not_count_as_content(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """只有空行的流仍算空 (不能把空行当成「有数据」)."""
        routes.add(SAMPLE_PATH, gzip.compress(b"\n\n\n", mtime=0))
        with pytest.raises(TransientError, match="empty jsonl"):
            list(iter_sample_papers(make_client(local_server)))

    def test_limit(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 生效."""
        routes.add(SAMPLE_PATH, read_fixture(SAMPLE_FIXTURE))
        assert len(list(iter_sample_papers(make_client(local_server), limit=5))) == 5

    def test_limit_zero_reads_nothing(self, local_server: LocalServer) -> None:
        """limit=0 时不发请求."""
        assert list(iter_sample_papers(make_client(local_server), limit=0)) == []
        assert local_server.tracker.count() == 0

    def test_non_dict_record_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """记录不是对象时抛 FetchError."""
        routes.add(SAMPLE_PATH, jsonl_bytes([[1, 2, 3]]))
        with pytest.raises(FetchError, match="not an object"):
            list(iter_sample_papers(make_client(local_server)))

    def test_bool_fields_rejected(self, routes: Routes, local_server: LocalServer) -> None:
        """布尔不是合法的 year / corpusid (布尔是 int 的子类)."""
        routes.add(SAMPLE_PATH, jsonl_bytes([{"corpusid": True, "year": True}]))
        paper = next(iter_sample_papers(make_client(local_server)))
        assert paper.corpus_id == 0
        assert paper.year is None

    def test_venue_and_title(self, routes: Routes, local_server: LocalServer) -> None:
        """title / venue 取出, 空串归 None."""
        routes.add(SAMPLE_PATH, jsonl_bytes([{"corpusid": 1, "title": "", "venue": "Nature"}]))
        paper = next(iter_sample_papers(make_client(local_server)))
        assert paper.title is None
        assert paper.venue == "Nature"

    def test_returns_iterator(self, routes: Routes, local_server: LocalServer) -> None:
        """返回惰性迭代器."""
        routes.add(SAMPLE_PATH, read_fixture(SAMPLE_FIXTURE))
        got = iter(iter_sample_papers(make_client(local_server)))
        assert not isinstance(got, list)
        assert next(got) is not None


class TestIterPapers:
    """数据集分片遍历."""

    def test_absolute_url_becomes_relative(self, routes: Routes, local_server: LocalServer) -> None:
        """绝对 S3 链接转成相对路径 —— 这样测试注入的本地服务端才拦得住."""
        routes.add(SHARD_PATH, read_fixture(SAMPLE_FIXTURE))
        got = list(iter_papers(make_client(local_server), [SHARD_URL], limit=3))
        assert len(got) == 3
        assert local_server.tracker.count(SHARD_PATH) == 1

    def test_multiple_shards(self, routes: Routes, local_server: LocalServer) -> None:
        """多个分片按顺序遍历."""
        routes.add(SHARD_PATH, jsonl_bytes([{"corpusid": 1}]))
        routes.add("/ai2-s2ag/samples/papers/part_1.gz", jsonl_bytes([{"corpusid": 2}]))
        got = list(
            iter_papers(
                make_client(local_server),
                [SHARD_URL, "https://s3-us-west-2.amazonaws.com/ai2-s2ag/samples/papers/part_1.gz"],
            )
        )
        assert [paper.corpus_id for paper in got] == [1, 2]

    def test_limit_stops_across_shards(self, routes: Routes, local_server: LocalServer) -> None:
        """limit 跨分片生效, 不把后面的分片也下了."""
        routes.add(SHARD_PATH, jsonl_bytes([{"corpusid": 1}]))
        routes.add("/ai2-s2ag/samples/papers/part_1.gz", jsonl_bytes([{"corpusid": 2}]))
        got = list(
            iter_papers(
                make_client(local_server),
                [SHARD_URL, "https://s3-us-west-2.amazonaws.com/ai2-s2ag/samples/papers/part_1.gz"],
                limit=1,
            )
        )
        assert len(got) == 1
        assert local_server.tracker.count() == 1

    def test_limit_zero(self, local_server: LocalServer) -> None:
        """limit=0 时不发请求."""
        assert list(iter_papers(make_client(local_server), [SHARD_URL], limit=0)) == []
        assert local_server.tracker.count() == 0

    def test_relative_url_passthrough(self, routes: Routes, local_server: LocalServer) -> None:
        """本来就是相对路径时原样使用."""
        routes.add(SHARD_PATH, jsonl_bytes([{"corpusid": 1}]))
        assert len(list(iter_papers(make_client(local_server), [SHARD_PATH]))) == 1

    def test_other_absolute_host(self, routes: Routes, local_server: LocalServer) -> None:
        """别的 host 的绝对链接也剥成路径 (由端点补 origin)."""
        routes.add("/ai2-s2ag/samples/x.gz", jsonl_bytes([{"corpusid": 1}]))
        got = list(
            iter_papers(
                make_client(local_server), ["https://other.example.com/ai2-s2ag/samples/x.gz"]
            )
        )
        assert len(got) == 1
        assert local_server.tracker.count("/ai2-s2ag/samples/x.gz") == 1


class TestGetPaper:
    """Graph API 单条查询."""

    def test_by_doi(self, routes: Routes, local_server: LocalServer) -> None:
        """按 DOI 查 (实测可用)."""
        payload = {
            "paperId": "a5de",
            "externalIds": {
                "MAG": "2159974629",
                "ArXiv": "1304.1068",
                "PubMedCentral": "4221854",
                "DOI": "10.1038/nature12373",
                "CorpusId": 4314121,
                "PubMed": "23903748",
            },
            "title": "Nanometer scale thermometry in a living cell",
            "year": 2013,
            "venue": "Nature",
        }
        routes.add(
            "/graph/v1/paper/DOI:10.1038/nature12373?fields=externalIds",
            json.dumps(payload).encode(),
        )
        paper = get_paper(make_client(local_server), "DOI", "10.1038/nature12373")
        assert paper is not None
        assert paper.external_ids is not None
        assert paper.external_ids.pubmed_central == "4221854"
        assert paper.external_ids.arxiv == "1304.1068"
        assert paper.external_ids.corpus_id == 4314121

    def test_pmc_prefix_is_rejected_before_request(self, local_server: LocalServer) -> None:
        """``PMC:`` 前缀在发请求前就被拒 (实测源侧查不到)."""
        with pytest.raises(ValueError, match="not a supported id prefix"):
            get_paper(make_client(local_server), "PMC", "4221854")
        assert local_server.tracker.count() == 0

    def test_prefix_is_case_insensitive(self, routes: Routes, local_server: LocalServer) -> None:
        """前缀大小写不敏感."""
        routes.add(
            "/graph/v1/paper/PMID:32699413?fields=externalIds",
            json.dumps({"externalIds": {"PubMed": "32699413"}}).encode(),
        )
        paper = get_paper(make_client(local_server), "pmid", "32699413")
        assert paper is not None

    def test_custom_fields(self, routes: Routes, local_server: LocalServer) -> None:
        """fields 参数进 URL."""
        routes.add(
            "/graph/v1/paper/arXiv:1304.1068?fields=externalIds,title",
            json.dumps({"title": "t"}).encode(),
        )
        get_paper(make_client(local_server), "arXiv", "1304.1068", fields=("externalIds", "title"))
        assert local_server.tracker.count() == 1

    def test_not_found_returns_none(self, routes: Routes, local_server: LocalServer) -> None:
        """404 归为 None."""
        body = b'{"error": "Paper with id PMC:4221854 not found"}'
        routes.add("/graph/v1/paper/DOI:10.9/nope?fields=externalIds", body).fail(
            "/graph/v1/paper/DOI:10.9/nope?fields=externalIds", [404], body=body
        )
        assert get_paper(make_client(local_server), "DOI", "10.9/nope") is None

    def test_429_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """429 (匿名 API 实测极拥堵) 照旧冒泡, 不降级成 None."""
        routes.add("/graph/v1/paper/DOI:10.1/a?fields=externalIds", b"{}").fail(
            "/graph/v1/paper/DOI:10.1/a?fields=externalIds", [429]
        )
        with pytest.raises(FetchError):
            get_paper(make_client(local_server), "DOI", "10.1/a")

    def test_non_dict_record_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """响应不是对象时抛错."""
        routes.add("/graph/v1/paper/DOI:10.1/b?fields=externalIds", b"[1]")
        with pytest.raises(FetchError, match="not an object"):
            get_paper(make_client(local_server), "DOI", "10.1/b")

    def test_missing_external_ids(self, routes: Routes, local_server: LocalServer) -> None:
        """响应里没有 externalIds 时给 None."""
        routes.add("/graph/v1/paper/DOI:10.1/c?fields=externalIds", b'{"paperId": "x"}')
        paper = get_paper(make_client(local_server), "DOI", "10.1/c")
        assert paper is not None
        assert paper.external_ids is None


class TestReleases:
    """版本列表与 README."""

    def test_list_releases(self, routes: Routes, local_server: LocalServer) -> None:
        """版本号按源顺序返回."""
        routes.add("/datasets/v1/release/", b'["2026-09-15", "2026-09-22"]')
        assert list_releases(make_client(local_server)) == ("2026-09-15", "2026-09-22")

    def test_list_releases_rejects_non_strings(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """数组里混进非字符串时抛错."""
        routes.add("/datasets/v1/release/", b'["2026-09-15", 3]')
        with pytest.raises(FetchError, match="array of strings"):
            list_releases(make_client(local_server))

    def test_list_releases_rejects_object(self, routes: Routes, local_server: LocalServer) -> None:
        """响应不是数组时抛错."""
        routes.add("/datasets/v1/release/", b'{"a": 1}')
        with pytest.raises(FetchError, match="array of strings"):
            list_releases(make_client(local_server))

    def test_readme(self, routes: Routes, local_server: LocalServer) -> None:
        """README 文本取出 (含各数据集规模描述)."""
        routes.add("/datasets/v1/release/latest", b'{"README": "papers: 200M records"}')
        assert fetch_release_readme(make_client(local_server)) == "papers: 200M records"

    def test_readme_for_specific_release(self, routes: Routes, local_server: LocalServer) -> None:
        """指定版本时 URL 用该版本号."""
        routes.add("/datasets/v1/release/2026-09-22", b'{"README": "x"}')
        assert fetch_release_readme(make_client(local_server), "2026-09-22") == "x"

    def test_missing_readme_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """没有 README 字段时抛错."""
        routes.add("/datasets/v1/release/latest", b'{"release_id": "2026-09-22"}')
        with pytest.raises(FetchError, match="no README"):
            fetch_release_readme(make_client(local_server))

    def test_non_object_metadata_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """版本元数据不是对象时抛错."""
        routes.add("/datasets/v1/release/latest", b"[]")
        with pytest.raises(FetchError, match="not an object"):
            fetch_release_readme(make_client(local_server))


class TestListDatasetFiles:
    """数据集下载链接 (需 key)."""

    def test_requires_key(self, local_server: LocalServer) -> None:
        """空 key 抛 ValueError, 不发请求."""
        with pytest.raises(ValueError, match="API key is required"):
            list_dataset_files(make_client(local_server), "papers", api_key="")
        assert local_server.tracker.count() == 0

    def test_files_returned(self, routes: Routes, local_server: LocalServer) -> None:
        """链接列表取出."""
        payload = {"files": ["https://s3/a.gz", "https://s3/b.gz"]}
        routes.add(
            "/datasets/v1/release/latest/dataset/papers?api_key=k", json.dumps(payload).encode()
        )
        assert list_dataset_files(make_client(local_server), "papers", api_key="k") == (
            "https://s3/a.gz",
            "https://s3/b.gz",
        )

    def test_non_string_files_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """files 里混进非字符串元素时跳过."""
        routes.add(
            "/datasets/v1/release/latest/dataset/papers?api_key=k",
            b'{"files": ["a.gz", 3, null]}',
        )
        assert list_dataset_files(make_client(local_server), "papers", api_key="k") == ("a.gz",)

    def test_missing_key_is_a_distinct_error(
        self, routes: Routes, local_server: LocalServer
    ) -> None:
        """401 (key 无效) 冒泡为 InvalidApiKey, 不被当成「没有文件」."""
        body = json.dumps({"error": "A valid API key is required"}).encode()
        routes.add("/datasets/v1/release/latest/dataset/papers?api_key=bad", body).fail(
            "/datasets/v1/release/latest/dataset/papers?api_key=bad", [401], body=body
        )
        with pytest.raises(InvalidApiKey):
            list_dataset_files(make_client(local_server), "papers", api_key="bad")

    def test_401_without_key_shape_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """401 但不是「key 无效」的形状时抛普通 FetchError."""
        body = b"<html>Unauthorized</html>"
        routes.add("/datasets/v1/release/latest/dataset/papers?api_key=bad", body).fail(
            "/datasets/v1/release/latest/dataset/papers?api_key=bad", [401], body=body
        )
        with pytest.raises(FetchError) as exc:
            list_dataset_files(make_client(local_server), "papers", api_key="bad")
        assert not isinstance(exc.value, InvalidApiKey)

    def test_401_with_empty_body_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """401 而体为空时抛普通 FetchError."""
        routes.add("/datasets/v1/release/latest/dataset/papers?api_key=bad", b"{}").fail(
            "/datasets/v1/release/latest/dataset/papers?api_key=bad", [401], body=b""
        )
        with pytest.raises(FetchError) as exc:
            list_dataset_files(make_client(local_server), "papers", api_key="bad")
        assert not isinstance(exc.value, InvalidApiKey)

    def test_missing_files_array_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """缺 files 数组时抛错."""
        routes.add("/datasets/v1/release/latest/dataset/papers?api_key=k", b'{"id": "x"}')
        with pytest.raises(FetchError, match="no files array"):
            list_dataset_files(make_client(local_server), "papers", api_key="k")

    def test_non_object_metadata_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """数据集元数据不是对象时抛错."""
        routes.add("/datasets/v1/release/latest/dataset/papers?api_key=k", b"[]")
        with pytest.raises(FetchError, match="not an object"):
            list_dataset_files(make_client(local_server), "papers", api_key="k")

    def test_other_status_bubbles(self, routes: Routes, local_server: LocalServer) -> None:
        """500 照旧冒泡."""
        routes.add("/datasets/v1/release/latest/dataset/papers?api_key=k", b"{}").fail(
            "/datasets/v1/release/latest/dataset/papers?api_key=k", [500]
        )
        with pytest.raises(FetchError):
            list_dataset_files(make_client(local_server), "papers", api_key="k")


class TestFixtureShape:
    """fixture 反映实测形态."""

    def test_fixture_has_all_eight_external_keys(self) -> None:
        """内层有 8 个键 (含 MAG / ACL / DBLP)."""
        keys = sorted(sample_records()[0]["externalids"])
        assert keys == ["ACL", "ArXiv", "CorpusId", "DBLP", "DOI", "MAG", "PubMed", "PubMedCentral"]

    def test_fixture_key_case(self) -> None:
        """外层键名是驼峰 ``externalids``? —— 实测是**全小写**."""
        assert "externalids" in sample_records()[0]
        assert "externalIds" not in sample_records()[0]

    def test_fixture_corpusid_is_int_at_top_level(self) -> None:
        """顶层 ``corpusid`` 是整数, 内层 ``CorpusId`` 是字符串."""
        record = sample_records()[0]
        assert isinstance(record["corpusid"], int)
        assert isinstance(record["externalids"]["CorpusId"], str)

    def test_external_ids_is_frozen(self) -> None:
        """结果 dataclass 是 frozen."""
        ids = ExternalIds(
            corpus_id=1,
            doi=None,
            pubmed=None,
            pubmed_central=None,
            arxiv=None,
            mag=None,
            acl=None,
            dblp=None,
        )
        with pytest.raises(AttributeError):
            ids.__setattr__("doi", "x")
        assert ids.has_any_external is False


class TestListSampleFiles:
    """免费样本清单 (无需 key)."""

    def test_lines_returned(self, routes: Routes, local_server: LocalServer) -> None:
        """一行一个相对路径."""
        manifest = b"samples/README.txt\nsamples/papers/papers-sample.jsonl.gz\n"
        routes.add(SAMPLE_MANIFEST_PATH, manifest)
        assert list_sample_files(make_client(local_server)) == (
            "samples/README.txt",
            "samples/papers/papers-sample.jsonl.gz",
        )

    def test_blank_lines_skipped(self, routes: Routes, local_server: LocalServer) -> None:
        """空行剔除."""
        routes.add(SAMPLE_MANIFEST_PATH, b"\na\n\nb\n")
        assert list_sample_files(make_client(local_server)) == ("a", "b")

    def test_empty_manifest_raises(self, routes: Routes, local_server: LocalServer) -> None:
        """清单为空时抛错, 不返回空元组."""
        routes.add(SAMPLE_MANIFEST_PATH, b"\n\n")
        with pytest.raises(FetchError, match="empty"):
            list_sample_files(make_client(local_server))

    def test_missing_manifest_bubbles(self, local_server: LocalServer) -> None:
        """清单不在时冒泡."""
        with pytest.raises(FetchError):
            list_sample_files(make_client(local_server))
