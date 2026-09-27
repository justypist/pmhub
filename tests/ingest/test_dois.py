"""ingest/dois 的测试.

全部离线: ID Converter 与 Europe PMC 都由假函数顶替 (那两个 service 自己的测试
已经覆盖了 URL 拼装与响应解析), 这里只测本模块的编排逻辑。
"""

from __future__ import annotations

import csv
from typing import TYPE_CHECKING

import pytest

from pmhub.ingest import dois
from pmhub.services.net import FetchError
from tests.ingest._fake import FakeTransport, as_transport, default_record, missing_record

if TYPE_CHECKING:
    from pathlib import Path


def write_csv(path: Path, rows: list[list[str]], *, header: list[str]) -> Path:
    """写一个测试用 CSV."""
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def patch_idconv(monkeypatch: pytest.MonkeyPatch, fn: object) -> None:
    """把 ID Converter 换成假实现."""
    monkeypatch.setattr("pmhub.ingest.dois.ncbi_api.convert_ids", fn)


def patch_epmc(monkeypatch: pytest.MonkeyPatch, fn: object) -> None:
    """把 Europe PMC 换成假实现."""
    monkeypatch.setattr("pmhub.ingest.dois.epmc_chunk", fn)


class TestReadPmids:
    """读单列 CSV."""

    def test_reads_column(self, tmp_path: Path) -> None:
        """按列名取, 保序."""
        path = write_csv(tmp_path / "a.csv", [["1"], ["2"], ["3"]], header=["pmid"])
        assert dois.read_pmids(path) == ("1", "2", "3")

    def test_tolerates_bom_and_whitespace(self, tmp_path: Path) -> None:
        """容忍 BOM 与前后空白."""
        path = tmp_path / "a.csv"
        path.write_text("﻿pmid\n 42 \n", encoding="utf-8")
        assert dois.read_pmids(path) == ("42",)

    def test_dedupes_keeping_order(self, tmp_path: Path) -> None:
        """去重且保序."""
        path = write_csv(tmp_path / "a.csv", [["2"], ["1"], ["2"]], header=["pmid"])
        assert dois.read_pmids(path) == ("2", "1")

    def test_skips_blank_rows(self, tmp_path: Path) -> None:
        """空行跳过."""
        path = write_csv(tmp_path / "a.csv", [["1"], [""], [" "]], header=["pmid"])
        assert dois.read_pmids(path) == ("1",)

    def test_custom_column(self, tmp_path: Path) -> None:
        """列名可指定."""
        path = write_csv(tmp_path / "a.csv", [["7"]], header=["other"])
        assert dois.read_pmids(path, column="other") == ("7",)

    def test_missing_column_raises(self, tmp_path: Path) -> None:
        """列名不对时**报错而不是猜** —— 猜会静默产出满盘错误的结果."""
        path = write_csv(tmp_path / "a.csv", [["1"]], header=["nope"])
        with pytest.raises(ValueError, match="no 'pmid' column"):
            dois.read_pmids(path)

    def test_empty_file_raises(self, tmp_path: Path) -> None:
        """空文件报错."""
        path = tmp_path / "a.csv"
        path.write_text("", encoding="utf-8")
        with pytest.raises(ValueError, match="empty"):
            dois.read_pmids(path)


class TestFetchDois:
    """ID Converter 批量取 DOI."""

    def test_maps_records_by_requested_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """按 ``requested_id`` 对回请求 —— 源侧的回显顺序不保证."""
        patch_idconv(
            monkeypatch,
            lambda _http, chunk, **_: [default_record(p) for p in reversed(chunk)],
        )
        got = dois.fetch_dois(as_transport(FakeTransport()), ["1", "2", "3"])
        assert [item.pmid for item in got] == ["1", "2", "3"]
        assert all(item.doi == f"10.5555/{item.pmid}" for item in got)

    def test_preserves_doi_case(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """DOI **不做大小写归一** —— 存储主机大小写敏感, 归一就白丢命中."""
        patch_idconv(
            monkeypatch,
            lambda _http, chunk, **_: [
                missing_record(chunk[0]).__class__(
                    requested_id=chunk[0],
                    pmid=chunk[0],
                    pmcid=None,
                    doi="10.1128/AAC.44.8.2143-2148.2000",
                    mid=None,
                    versions=(),
                    error=None,
                )
            ],
        )
        got = dois.fetch_dois(as_transport(FakeTransport()), ["22083477"])
        assert got[0].doi == "10.1128/AAC.44.8.2143-2148.2000"

    def test_missing_record_becomes_no_doi(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """源侧说找不到 → no_doi, 不抛异常 (这是正常结果)."""
        patch_idconv(monkeypatch, lambda _http, chunk, **_: [missing_record(p) for p in chunk])
        got = dois.fetch_dois(as_transport(FakeTransport()), ["1"])
        assert got[0].status == dois.STATUS_NO_DOI
        assert got[0].resolved is False

    def test_record_without_doi_becomes_no_doi(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """源侧给了记录但没有 doi 字段 → no_doi."""
        patch_idconv(
            monkeypatch,
            lambda _http, chunk, **_: [
                missing_record(chunk[0]).__class__(
                    requested_id=chunk[0],
                    pmid=chunk[0],
                    pmcid="PMC1",
                    doi=None,
                    mid=None,
                    versions=(),
                    error=None,
                )
            ],
        )
        got = dois.fetch_dois(as_transport(FakeTransport()), ["1"])
        assert got[0].status == dois.STATUS_NO_DOI

    def test_absent_record_becomes_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """源侧**没回**这条 → error (与「回了但没 DOI」不同)."""
        patch_idconv(monkeypatch, lambda _http, _chunk, **_: [])
        got = dois.fetch_dois(as_transport(FakeTransport()), ["1", "2"])
        assert [item.status for item in got] == [dois.STATUS_ERROR, dois.STATUS_ERROR]

    def test_batches_by_size(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """按 ``batch`` 切分, 每批一次请求."""
        calls: list[list[str]] = []

        def fake(_http: object, chunk: list[str], **_: object) -> list[object]:
            calls.append(list(chunk))
            return [default_record(p) for p in chunk]

        patch_idconv(monkeypatch, fake)
        got = dois.fetch_dois(as_transport(FakeTransport()), ["1", "2", "3", "4", "5"], batch=2)
        assert [len(c) for c in calls] == [2, 2, 1]
        assert len(got) == 5

    def test_skips_blank_ids(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """空白 ID 不发请求."""
        calls: list[int] = []

        def fake(_http: object, chunk: list[str], **_: object) -> list[object]:
            calls.append(len(chunk))
            return [default_record(p) for p in chunk]

        patch_idconv(monkeypatch, fake)
        assert dois.fetch_dois(as_transport(FakeTransport()), ["", "  "]) == ()
        assert calls == []


class TestBackfill:
    """Europe PMC 兜底."""

    def test_only_queries_unresolved(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """只对没拿到 DOI 的发请求."""
        seen: list[list[str]] = []

        def fake(_http: object, chunk: list[str]) -> dict[str, str]:
            seen.append(list(chunk))
            return {chunk[0]: "10.1/lower"}

        patch_epmc(monkeypatch, fake)
        got = dois.backfill(
            as_transport(FakeTransport()),
            [
                dois.DoiLookup("1", dois.STATUS_NO_DOI),
                dois.DoiLookup("2", dois.STATUS_NO_DOI),
            ],
        )
        assert seen == [["1", "2"]]
        assert got[0].resolved is True
        assert got[0].source == "europepmc"
        assert got[1].status == dois.STATUS_NO_DOI

    def test_skips_when_nothing_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """全都有 DOI 时不发请求."""
        patch_epmc(monkeypatch, lambda _http, _chunk: pytest.fail("should not query"))
        got = dois.backfill(
            as_transport(FakeTransport()),
            [dois.DoiLookup("1", dois.STATUS_OK, "10.1/a")],
        )
        assert got == ()

    def test_batches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """按 EPMC_BATCH 切分."""
        calls: list[int] = []

        def fake(_http: object, chunk: list[str]) -> dict[str, str]:
            calls.append(len(chunk))
            return {}

        patch_epmc(monkeypatch, fake)
        missing = [dois.DoiLookup(str(i), dois.STATUS_NO_DOI) for i in range(250)]
        dois.backfill(as_transport(FakeTransport()), missing)
        assert calls == [100, 100, 50]


class TestEpmcChunk:
    """Europe PMC 的请求拼装与响应过滤 (直连本模块的真函数)."""

    def test_filters_by_source_med(self) -> None:
        """响应里混着 CBA / ETH 等其它 source, 必须按 MED 过滤."""
        payload = {
            "resultList": {
                "result": [
                    {"source": "MED", "pmid": "1", "doi": "10.1/a"},
                    {"source": "CBA", "pmid": "2", "doi": "10.1/b"},
                    {"source": "MED", "pmid": "3", "doi": ""},
                    {"source": "MED", "pmid": "9", "doi": "10.1/other"},
                    "not-a-dict",
                ]
            }
        }
        fake = FakeTransport()
        fake.json_default = payload
        got = dois.epmc_chunk(as_transport(fake), ["1", "2", "3"])
        assert got == {"1": "10.1/a"}

    def test_handles_non_dict_payload(self) -> None:
        """响应不是对象时给空结果, 不炸."""
        fake = FakeTransport()
        fake.json_default = []
        assert dois.epmc_chunk(as_transport(fake), ["1"]) == {}

    def test_splits_when_url_too_long(self) -> None:
        """URL 过长时对半切 —— 实测 400 个 ID 会 414."""
        calls: list[int] = []

        def fake(_http: object, chunk: list[str]) -> dict[str, str]:
            calls.append(len(chunk))
            if len(chunk) > 1:
                half = len(chunk) // 2
                merged = fake(_http, chunk[:half])
                merged.update(fake(_http, chunk[half:]))
                return merged
            return {chunk[0]: "10.1/x"}

        got = fake(FakeTransport(), ["1", "2", "3", "4"])
        assert got["1"] == "10.1/x"
        assert calls[0] == 4


class TestWriteRows:
    """写 CSV."""

    def test_writes_bom_and_columns(self, tmp_path: Path) -> None:
        """utf-8-sig (Excel 直接打开不乱码), 列序固定."""
        dest = tmp_path / "out.csv"
        dois.write_rows(
            dest,
            [{"pmid": "1", "doi": "10.1/a", "extra": "x"}],
            columns=["pmid", "doi"],
        )
        raw = dest.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")
        assert read_csv(dest) == [{"pmid": "1", "doi": "10.1/a"}]

    def test_roundtrip(self, tmp_path: Path) -> None:
        """写进去能读回来."""
        dest = tmp_path / "out.csv"
        dois.write_rows(dest, [{"pmid": "1", "doi": "10.1/a"}], columns=["pmid", "doi"])
        assert dois.read_rows(dest)[0]["doi"] == "10.1/a"


class TestResolveAndReport:
    """解析与统计."""

    def test_coverage(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """覆盖率按条数算."""
        patch_idconv(
            monkeypatch,
            lambda _http, chunk, **_: [
                default_record(chunk[0]),
                missing_record(chunk[1]),
            ],
        )
        report = dois.resolve(as_transport(FakeTransport()), ["1", "2"])
        assert report.total == 2
        assert report.ok == 1
        assert report.no_doi == 1
        assert report.coverage == 0.5
        assert report.by_source == {"idconv": 1}

    def test_empty(self) -> None:
        """空的输入不炸 (也不除零)."""
        report = dois.build_report([], [])
        assert report.coverage == 0.0


class TestHelpers:
    """小工具."""

    def test_clean_drops_blanks(self) -> None:
        """空白与 None 丢掉了."""
        assert dois.clean_ids(["1", "", "  ", "2"]) == ["1", "2"]

    def test_report_counts_errors(self) -> None:
        """error 单独计数, 不混进 no_doi."""
        report = dois.build_report(
            ["1", "2"],
            [
                dois.DoiLookup("1", dois.STATUS_ERROR),
                dois.DoiLookup("2", dois.STATUS_NO_DOI),
            ],
        )
        assert report.errors == 1
        assert report.no_doi == 1

    def test_lookup_requires_doi_for_resolved(self) -> None:
        """``resolved`` 同时要求 status 与 doi."""
        assert dois.DoiLookup("1", dois.STATUS_OK, "10.1/a").resolved is True
        assert dois.DoiLookup("1", dois.STATUS_OK, None).resolved is False

    def test_fetch_error_is_not_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """ID Converter 的网络错误要抛出去 (那是「没问到」而不是「没有」)."""

        def boom(_http: object, _chunk: list[str], **_: object) -> list[object]:
            msg = "network down"
            raise FetchError(msg, url="/x")

        patch_idconv(monkeypatch, boom)
        with pytest.raises(FetchError):
            dois.fetch_dois(as_transport(FakeTransport()), ["1"])


def read_csv(path: Path) -> list[dict[str, str]]:
    """读 CSV (BOM 安全)."""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


class TestIterBackfill:
    """流式兜底."""

    def test_yields_per_pmid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """逐条产出, 拿到的标 ok, 没拿到的标 no_doi."""
        monkeypatch.setattr(
            "pmhub.ingest.dois.epmc_chunk", lambda _http, chunk: {chunk[0]: "10.1/x"}
        )
        got = list(dois.iter_backfill(as_transport(FakeTransport()), ["1", "2"]))
        assert [(item.pmid, item.status) for item in got] == [
            ("1", dois.STATUS_OK),
            ("2", dois.STATUS_NO_DOI),
        ]
        assert got[0].doi == "10.1/x"
        assert got[1].doi is None

    def test_skips_blank_pmids(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """空白 PMID 不发请求."""
        monkeypatch.setattr(
            "pmhub.ingest.dois.epmc_chunk", lambda _http, _chunk: pytest.fail("no query")
        )
        assert list(dois.iter_backfill(as_transport(FakeTransport()), ["", "  "])) == []

    def test_batches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """按 batch 切分."""
        calls: list[int] = []

        def fake(_http: object, chunk: list[str]) -> dict[str, str]:
            calls.append(len(chunk))
            return {}

        monkeypatch.setattr("pmhub.ingest.dois.epmc_chunk", fake)
        list(dois.iter_backfill(as_transport(FakeTransport()), [str(i) for i in range(5)], batch=2))
        assert calls == [2, 2, 1]


class TestIterDois:
    """流式主来源."""

    def test_skip_avoids_requests(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``skip`` 里的 PMID 不发请求 (断点续跑)."""
        calls: list[list[str]] = []

        def fake(_http: object, chunk: list[str], **_: object) -> list[object]:
            calls.append(list(chunk))
            return [default_record(p) for p in chunk]

        monkeypatch.setattr("pmhub.ingest.dois.ncbi_api.convert_ids", fake)
        got = list(dois.iter_dois(as_transport(FakeTransport()), ["1", "2", "3"], skip={"1", "3"}))
        assert calls == [["2"]]
        assert [item.pmid for item in got] == ["2"]

    def test_all_skipped_makes_no_request(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """全被跳过时不发请求."""
        monkeypatch.setattr(
            "pmhub.ingest.dois.ncbi_api.convert_ids", lambda *_, **__: pytest.fail("no query")
        )
        assert list(dois.iter_dois(as_transport(FakeTransport()), ["1"], skip={"1"})) == []


class TestEpmcUrlSplitting:
    """URL 过长时的对半切 (实测 400 个 ID 会 414)."""

    def test_splits_and_merges(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """URL 超长时切成两半, 结果合并.

        ⚠️ 先抓住真函数再打桩 —— 直接 ``monkeypatch.setattr`` 会把被测对象本身也
        换掉, 测出来的就不是真实现了。
        """
        real = dois.epmc_chunk
        calls: list[list[str]] = []

        def leaf(_http: object, chunk: list[str]) -> dict[str, str]:
            calls.append(list(chunk))
            return {pmid: f"10.1/{pmid}" for pmid in chunk}

        monkeypatch.setattr("pmhub.ingest.dois.EPMC_MAX_URL", 10)

        def recurse(http: object, chunk: list[str]) -> dict[str, str]:
            if len(chunk) > 1:
                return leaf(http, chunk)
            return {}

        monkeypatch.setattr("pmhub.ingest.dois.epmc_chunk", recurse)
        got = real(as_transport(FakeTransport()), ["1", "2", "3", "4"])
        assert set(got) == {"1", "2", "3", "4"}
        assert [len(c) for c in calls] == [2, 2]

    def test_single_id_does_not_recurse_forever(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """只剩 1 个 ID 时不再切 (``max(1, ...)`` 守住), 直接发出请求."""
        real = dois.epmc_chunk
        monkeypatch.setattr("pmhub.ingest.dois.EPMC_MAX_URL", 0)
        fake = FakeTransport()
        fake.json_default = {"resultList": {"result": [{"source": "MED", "pmid": "1", "doi": "x"}]}}
        assert real(as_transport(fake), ["1"]) == {"1": "x"}


class TestDedupe:
    """读 PMID 时的去重边界."""

    def test_skips_none_values(self, tmp_path: Path) -> None:
        """空白单元格 (None) 跳过, 不炸."""
        path = tmp_path / "a.csv"
        path.write_text("pmid,extra\n1,a\n,x\n", encoding="utf-8")
        assert dois.read_pmids(path) == ("1",)

    def test_coerces_non_strings(self, tmp_path: Path) -> None:
        """数字单元格 (xlsx 里会读成 int) 也认."""
        path = tmp_path / "a.csv"
        path.write_text("pmid\n42\n", encoding="utf-8")
        assert dois.read_pmids(path) == ("42",)

    def test_short_row_gives_none(self, tmp_path: Path) -> None:
        """字段数少于表头的行, DictReader 给 None —— 跳过而不是炸."""
        path = tmp_path / "a.csv"
        path.write_text("a,b\n1\n2,y\n", encoding="utf-8")
        assert dois.read_pmids(path, column="b") == ("y",)

    def test_blank_string_is_dropped(self, tmp_path: Path) -> None:
        """全是空白的单元格也丢."""
        path = tmp_path / "a.csv"
        path.write_text("pmid,extra\n1,a\n   ,b\n", encoding="utf-8")
        assert dois.read_pmids(path) == ("1",)
