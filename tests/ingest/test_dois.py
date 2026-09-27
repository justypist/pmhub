"""ingest/dois 的测试.

全部离线: 全量文件由 ``tests/ingest/_fake.py`` 的 :func:`write_bulk` 造成**真 gzip
文件** (真解压真解析), ``--online`` 的下载则由假 transport 顶替。

⚠️ 这里**不再**测 ID Converter / Europe PMC REST —— 它们不在这条路上了。那两条
路线的编排逻辑随实现一起删掉, 不要在测试里给它们留位置。
"""

from __future__ import annotations

import csv
import gzip
from pathlib import Path

import pytest

from pmhub.ingest import dois
from pmhub.services import ids
from tests.ingest._fake import NCBI_BULK_HEADER, FakeTransport, as_transport, write_bulk


def write_csv(path: Path, rows: list[list[str]], *, header: list[str]) -> Path:
    """写一个测试用 CSV."""
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def read_csv(path: Path) -> list[dict[str, str]]:
    """读 CSV (BOM 安全)."""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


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


class TestIterLookups:
    """扫一份全量文件."""

    def test_ncbi_columns_are_read(self, tmp_path: Path) -> None:
        """NCBI 是 12 列, PMID 在第 10 列 —— 列号错位会静默给出满盘错误的结果."""
        path = write_bulk(tmp_path / dois.NCBI_FILE, [("42", "10.1/a")], ncbi=True)
        got = list(dois.iter_lookups(path, dois.SOURCE_NCBI, {"42"}))
        assert [(item.pmid, item.doi, item.source) for item in got] == [
            ("42", "10.1/a", dois.SOURCE_NCBI)
        ]

    def test_epmc_columns_are_read(self, tmp_path: Path) -> None:
        """EPMC 是 3 列."""
        path = write_bulk(tmp_path / dois.EPMC_FILE, [("42", "https://doi.org/10.1/a")], ncbi=False)
        got = list(dois.iter_lookups(path, dois.SOURCE_EPMC, {"42"}))
        assert got[0].doi == "10.1/a"
        assert got[0].source == dois.SOURCE_EPMC

    def test_filters_to_wanted(self, tmp_path: Path) -> None:
        """只要清单里的那些 —— 全量文件有 5480 万行, 不该全装进内存."""
        path = write_bulk(tmp_path / dois.NCBI_FILE, [("1", "10.1/a"), ("2", "10.1/b")])
        got = list(dois.iter_lookups(path, dois.SOURCE_NCBI, {"2"}))
        assert [item.pmid for item in got] == ["2"]

    def test_first_doi_wins_for_duplicate_pmid(self, tmp_path: Path) -> None:
        """同一 PMID 多个 DOI 变体时取第一个 (实测极端例子 1 对 1331)."""
        path = write_bulk(
            tmp_path / dois.NCBI_FILE,
            [("42", "10.1/a.1"), ("42", "10.1/a.2"), ("42", "10.1/a.3")],
        )
        got = list(dois.iter_lookups(path, dois.SOURCE_NCBI, {"42"}))
        assert [item.doi for item in got] == ["10.1/a.1"]

    def test_skips_rows_without_pmid_or_doi(self, tmp_path: Path) -> None:
        """缺 PMID 或缺 DOI 的行整行丢弃, 不产出半个结果."""
        path = write_bulk(tmp_path / dois.NCBI_FILE, [("", "10.1/a"), ("42", ""), ("43", "10.1/b")])
        got = list(dois.iter_lookups(path, dois.SOURCE_NCBI, {"", "42", "43"}))
        assert [item.pmid for item in got] == ["43"]

    def test_skips_rows_with_too_few_fields(self, tmp_path: Path) -> None:
        """字段数不对说明文件换了形态, 整行丢弃而不是猜列号."""
        header = ",".join(NCBI_BULK_HEADER)
        path = tmp_path / dois.NCBI_FILE
        path.write_bytes(gzip.compress(f"{header}\n1,10.1/a\n".encode(), mtime=0))
        got = list(dois.iter_lookups(path, dois.SOURCE_NCBI, {"1"}))
        assert got == []

    def test_reports_progress_while_scanning(self, tmp_path: Path) -> None:
        """边扫边报 (已解压字节数, 总量) —— 70 秒的扫描不能没有任何反馈."""
        path = write_bulk(
            tmp_path / dois.NCBI_FILE, [(str(i), f"10.1/{i}") for i in range(400_000)]
        )
        seen: list[tuple[int, int]] = []
        list(
            dois.iter_lookups(
                path, dois.SOURCE_NCBI, {"1"}, progress=lambda d, t: seen.append((d, t))
            )
        )
        assert seen, "no progress reported"
        done, total = seen[-1]
        assert total > 0, "total should come from the gzip ISIZE trailer"
        assert 0 < done <= total, (done, total)

    def test_no_progress_callback_is_optional(self, tmp_path: Path) -> None:
        """不传 progress 时照常工作."""
        path = write_bulk(tmp_path / dois.NCBI_FILE, [("1", "10.1/a")])
        assert len(list(dois.iter_lookups(path, dois.SOURCE_NCBI, {"1"}))) == 1

    def test_load_index_passes_the_file_name(self, tmp_path: Path) -> None:
        """报告器要知道是哪一份文件 —— 两份的量级不同."""
        write_bulk(tmp_path / dois.NCBI_FILE, [(str(i), f"10.1/{i}") for i in range(400_000)])
        seen: list[str] = []
        dois.load_index(tmp_path, {"1"}, progress=lambda name, _d, _t: seen.append(name))
        assert set(seen) == {dois.NCBI_FILE}

    def test_rejects_wrong_header(self, tmp_path: Path) -> None:
        """表头不对时报错 —— 换了文件却接着跑会静默产出满盘错误的结果."""
        path = write_bulk(tmp_path / dois.NCBI_FILE, [("1", "10.1/a")], ncbi=False)
        with pytest.raises(ValueError, match="unexpected header"):
            list(dois.iter_lookups(path, dois.SOURCE_NCBI, {"1"}))

    def test_rejects_empty_file(self, tmp_path: Path) -> None:
        """空文件报错 (表头都没有)."""
        path = tmp_path / "empty.csv.gz"
        path.write_bytes(b"")
        with pytest.raises(ValueError, match="empty response"):
            list(dois.iter_lookups(path, dois.SOURCE_NCBI, {"1"}))


class TestLoadIndex:
    """两份文件合并."""

    def test_ncbi_wins_over_epmc(self, tmp_path: Path) -> None:
        """同一个 PMID 两份都有时取 **NCBI** —— 只有它保留 DOI 原始大小写."""
        write_bulk(tmp_path / dois.NCBI_FILE, [("42", "10.1128/AAC.05490-11")])
        write_bulk(tmp_path / dois.EPMC_FILE, [("42", "10.1128/aac.05490-11")], ncbi=False)
        index = dois.load_index(tmp_path, {"42"})
        assert index["42"].source == dois.SOURCE_NCBI
        assert index["42"].doi == "10.1128/AAC.05490-11"

    def test_epmc_fills_the_gaps(self, tmp_path: Path) -> None:
        """NCBI 没有的由 EPMC 补 —— 合并覆盖率与只跑 API 相同 (96.1%)."""
        write_bulk(tmp_path / dois.NCBI_FILE, [("1", "10.1/a")])
        write_bulk(tmp_path / dois.EPMC_FILE, [("1", "10.1/a"), ("2", "10.1/b")], ncbi=False)
        index = dois.load_index(tmp_path, {"1", "2"})
        assert index["1"].source == dois.SOURCE_NCBI
        assert index["2"].source == dois.SOURCE_EPMC

    def test_single_file_is_enough(self, tmp_path: Path) -> None:
        """只有一份也照跑 (缺的那份记 warning)."""
        write_bulk(tmp_path / dois.EPMC_FILE, [("1", "10.1/a")], ncbi=False)
        assert dois.load_index(tmp_path, {"1"})["1"].source == dois.SOURCE_EPMC

    def test_missing_files_raise(self, tmp_path: Path) -> None:
        """两份都不在时报错, **不静默降级到空结果** —— 否则「忘了下」会伪装成「都没有 DOI」."""
        with pytest.raises(FileNotFoundError, match="no cached ID files"):
            dois.load_index(tmp_path, {"1"})


class TestFetchMissing:
    """``--online`` 时补下缺的那份."""

    def test_downloads_when_nothing_is_cached(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """两份都不在时全下."""
        written: list[str] = []

        def fake_ncbi(_http: object, dest: Path) -> Path:
            written.append(dois.NCBI_FILE)
            return write_bulk(dest, [("1", "10.1/a")])

        def fake_epmc(_http: object, dest: Path) -> Path:
            written.append(dois.EPMC_FILE)
            return write_bulk(dest, [], ncbi=False)

        monkeypatch.setattr("pmhub.ingest.dois.ncbi_ftp.download_pmc_ids", fake_ncbi)
        monkeypatch.setattr("pmhub.ingest.dois.europepmc.download_id_mappings", fake_epmc)
        assert len(dois.fetch_missing(as_transport(FakeTransport()), tmp_path)) == 2
        assert written == [dois.NCBI_FILE, dois.EPMC_FILE]

    def test_only_downloads_the_missing_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """已有的那份不重下 (NCBI 在, 只补 EPMC)."""
        write_bulk(tmp_path / dois.NCBI_FILE, [("1", "10.1/a")])
        monkeypatch.setattr(
            "pmhub.ingest.dois.ncbi_ftp.download_pmc_ids",
            lambda *_, **__: pytest.fail("must not re-download NCBI"),
        )
        fake = FakeTransport()

        def fake_epmc(_http: object, dest: Path) -> Path:
            return write_bulk(dest, [], ncbi=False)

        monkeypatch.setattr("pmhub.ingest.dois.europepmc.download_id_mappings", fake_epmc)
        assert dois.fetch_missing(as_transport(fake), tmp_path) == (tmp_path / dois.EPMC_FILE,)

    def test_no_requests_when_both_cached(self, tmp_path: Path) -> None:
        """两份都在时一个请求都不发."""
        write_bulk(tmp_path / dois.NCBI_FILE, [("1", "10.1/a")])
        write_bulk(tmp_path / dois.EPMC_FILE, [("1", "10.1/a")], ncbi=False)
        fake = FakeTransport()
        assert dois.fetch_missing(as_transport(fake), tmp_path) == ()
        assert fake.streams == []

    def test_creates_the_cache_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """缓存目录不存在时建出来."""
        target = tmp_path / "nested" / "data"
        monkeypatch.setattr(
            "pmhub.ingest.dois.ncbi_ftp.download_pmc_ids",
            lambda _http, dest: write_bulk(dest, []),
        )
        monkeypatch.setattr(
            "pmhub.ingest.dois.europepmc.download_id_mappings",
            lambda _http, dest: write_bulk(dest, [], ncbi=False),
        )
        dois.fetch_missing(as_transport(FakeTransport()), target)
        assert target.is_dir()


class TestResolveAndReport:
    """解析与统计."""

    def test_coverage_and_sources(self, tmp_path: Path) -> None:
        """按来源统计, 缺的算 no_doi."""
        write_bulk(tmp_path / dois.NCBI_FILE, [("1", "10.1/a")])
        write_bulk(tmp_path / dois.EPMC_FILE, [("2", "10.1/b")], ncbi=False)
        index = dois.load_index(tmp_path, {"1", "2", "3"})
        report = dois.resolve(["1", "2", "3"], index)
        assert report.total == 3
        assert report.ok == 2
        assert report.no_doi == 1
        assert report.by_source == {dois.SOURCE_NCBI: 1, dois.SOURCE_EPMC: 1}

    def test_coverage_ratio(self, tmp_path: Path) -> None:
        """覆盖率按条数算."""
        write_bulk(tmp_path / dois.NCBI_FILE, [("1", "10.1/a")])
        report = dois.resolve(["1", "2"], dois.load_index(tmp_path, {"1", "2"}))
        assert report.coverage == 0.5

    def test_empty(self) -> None:
        """空的输入不炸 (也不除零)."""
        assert dois.build_report([], []).coverage == 0.0

    def test_lookup_requires_doi_for_resolved(self) -> None:
        """``resolved`` 同时要求 status 与 doi."""
        assert dois.DoiLookup("1", dois.STATUS_OK, "10.1/a").resolved is True
        assert dois.DoiLookup("1", dois.STATUS_OK, None).resolved is False

    def test_unresolved_lookups_are_not_counted(self) -> None:
        """status 是 ok 但没有 doi 的条目不算命中 (也不进 by_source)."""
        report = dois.build_report(
            ["1"], [dois.DoiLookup("1", dois.STATUS_OK, None, dois.SOURCE_NCBI)]
        )
        assert report.ok == 0
        assert report.by_source == {}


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


class TestCacheFile:
    """缓存文件落点."""

    def test_joins_the_dir(self, tmp_path: Path) -> None:
        """落在 cache_dir 下, 文件名固定."""
        assert dois.cache_file(tmp_path, dois.NCBI_FILE) == tmp_path / dois.NCBI_FILE

    def test_default_dir_is_data(self) -> None:
        """默认缓存目录是 ./data/."""
        assert Path("data") == dois.DEFAULT_CACHE_DIR


class TestNormalizeContract:
    """``pmhub.services.ids`` 的契约 —— 钉住「为什么 DOI 不走它」."""

    def test_strips_the_resolver_prefix(self) -> None:
        """实测 EPMC 那份 4235 万行里 3360 万行是全 URL 形式."""
        ident = ids.normalize(ids.Scheme.DOI, "https://doi.org/10.1038/nature12373")
        assert ident is not None
        assert ident.value == "10.1038/nature12373"

    def test_lowercases_the_doi(self) -> None:
        """⚠️ 它**会**小写化 —— 所以 :func:`pmhub.ingest.dois._raw` 故意不用它.

        存储主机大小写敏感, 而归一掉的正是 NCBI 那份独有的价值 (实测 11.5% 的
        行带大写)。
        """
        ident = ids.normalize(ids.Scheme.DOI, "10.1128/AAC.05490-11")
        assert ident is not None
        assert ident.value == "10.1128/aac.05490-11"

    def test_epmc_url_form_is_stripped_without_touching_case(self, tmp_path: Path) -> None:
        """EPMC 那份 79% 的行带 ``https://doi.org/`` 前缀 —— 剥前缀但**不**动大小写."""
        path = write_bulk(tmp_path / dois.EPMC_FILE, [("42", "https://doi.org/10.1/A")], ncbi=False)
        got = list(dois.iter_lookups(path, dois.SOURCE_EPMC, {"42"}))
        assert got[0].doi == "10.1/A"

    def test_keeps_the_doi_case(self, tmp_path: Path) -> None:
        """⭐ NCBI 那份独有的大写必须原样带出来 —— 归一掉就是白丢命中."""
        path = write_bulk(tmp_path / dois.NCBI_FILE, [("42", "10.1128/AAC.05490-11")])
        got = list(dois.iter_lookups(path, dois.SOURCE_NCBI, {"42"}))
        assert got[0].doi == "10.1128/AAC.05490-11"
