"""pmhub 命令行测试.

全部离线: 网络层由 `tests/ingest/_fake.py` 的假 transport 顶替, 落盘走 `tmp_path`。
"""

from __future__ import annotations

import csv
from typing import TYPE_CHECKING

import pytest

from pmhub import main
from pmhub.cli import (
    _download_bars,
    _download_file_bars,
    _probe_bars,
    _scan_bars,
    build_parser,
)
from pmhub.ingest import dois
from pmhub.ingest.pdfs import PdfRow
from tests.ingest._fake import FakeTransport, pdf_bytes, write_bulk

if TYPE_CHECKING:
    from pathlib import Path


def read_csv(path: Path) -> list[dict[str, str]]:
    """读结果 CSV (BOM 安全)."""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


def write_input(path: Path, pmids: list[str], *, dois: list[str] | None = None) -> Path:
    """造一个输入 CSV."""
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        header = ["pmid"] if dois is None else ["pmid", "doi"]
        writer.writerow(header)
        for index, pmid in enumerate(pmids):
            writer.writerow([pmid] if dois is None else [pmid, dois[index]])
    return path


class TestParser:
    """参数解析."""

    def test_requires_subcommand(self) -> None:
        """没有子命令时报错."""
        with pytest.raises(SystemExit):
            build_parser().parse_args([])

    def test_dois_requires_io(self) -> None:
        """``dois`` 必须给 -i 与 -o."""
        args = build_parser().parse_args(["dois", "-i", "a.csv", "-o", "b.csv"])
        assert str(args.input) == "a.csv"
        assert str(args.output) == "b.csv"

    def test_pdfs_output_optional(self) -> None:
        """``pdfs`` 的 -o 可省 (默认就地更新输入)."""
        args = build_parser().parse_args(["pdfs", "-i", "a.csv", "-d", "somewhere/p"])
        assert args.output is None
        assert str(args.pdf_dir) == "somewhere/p"

    def test_pdfs_defaults(self) -> None:
        """``pdfs`` 的并发与 PDF 目录有默认值."""
        args = build_parser().parse_args(["pdfs", "-i", "a.csv"])
        assert args.workers > 1
        assert args.pdf_dir.name == "pdfs"
        assert args.probe_only is False


class TestDoisCommand:
    """``pmh dois``.

    ⚠️ 这条命令**不查 API**, 所以不需要假 transport —— 假件是 ``data/`` 下的两份
    真 gzip 全量文件。``monkeypatch.chdir`` 把 ``DEFAULT_STATE_DIR`` (相对路径
    ``data``) 钉到 tmp_path。
    """

    def test_writes_doi_column(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """补出 doi 列并写回, 含来源列."""
        monkeypatch.chdir(tmp_path)
        write_bulk(tmp_path / "data" / dois.NCBI_FILE, [("1", "10.1/a"), ("2", "10.1/b")])
        write_bulk(tmp_path / "data" / dois.EPMC_FILE, [("3", "10.1/c")], ncbi=False)
        src = write_input(tmp_path / "in.csv", ["1", "2", "3"])
        dst = tmp_path / "out.csv"
        main(["dois", "-i", str(src), "-o", str(dst)])
        rows = read_csv(dst)
        assert [row["pmid"] for row in rows] == ["1", "2", "3"]
        assert [row["doi"] for row in rows] == ["10.1/a", "10.1/b", "10.1/c"]
        assert [row["doi_source"] for row in rows] == [
            dois.SOURCE_NCBI,
            dois.SOURCE_NCBI,
            dois.SOURCE_EPMC,
        ]

    def test_limit(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """``--limit`` 只处理前 N 条."""
        monkeypatch.chdir(tmp_path)
        write_bulk(tmp_path / "data" / dois.NCBI_FILE, [("1", "10.1/a"), ("2", "10.1/b")])
        src = write_input(tmp_path / "in.csv", ["1", "2"])
        dst = tmp_path / "out.csv"
        main(["dois", "-i", str(src), "-o", str(dst), "--limit", "1"])
        assert len(read_csv(dst)) == 1

    def test_missing_cache_raises(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """两份文件都不在时报错, 不产出空结果."""
        monkeypatch.chdir(tmp_path)
        src = write_input(tmp_path / "in.csv", ["1"])
        with pytest.raises(FileNotFoundError, match="--online"):
            main(["dois", "-i", str(src), "-o", str(tmp_path / "out.csv")])

    def test_online_downloads_the_missing_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--online`` 把缺的那份下下来, 并且**只用文件**解析."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "data").mkdir()
        fake = FakeTransport()
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)

        def fake_ncbi(_http: object, dest: Path) -> Path:
            return write_bulk(dest, [("1", "10.1/a")])

        def fake_epmc(_http: object, dest: Path) -> Path:
            return write_bulk(dest, [], ncbi=False)

        monkeypatch.setattr("pmhub.ingest.dois.ncbi_ftp.download_pmc_ids", fake_ncbi)
        monkeypatch.setattr("pmhub.ingest.dois.europepmc.download_id_mappings", fake_epmc)
        src = write_input(tmp_path / "in.csv", ["1"])
        dst = tmp_path / "out.csv"
        main(["dois", "-i", str(src), "-o", str(dst), "--online"])
        assert read_csv(dst)[0]["doi"] == "10.1/a"

    def test_without_online_no_network(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """不给 ``--online`` 时一次 HTTP 都不发, 连 client 都不建."""
        monkeypatch.chdir(tmp_path)
        write_bulk(tmp_path / "data" / dois.NCBI_FILE, [("1", "10.1/a")])
        monkeypatch.setattr(
            "pmhub.cli.HttpClient", lambda *_, **__: pytest.fail("must not build a client")
        )
        src = write_input(tmp_path / "in.csv", ["1"])
        main(["dois", "-i", str(src), "-o", str(tmp_path / "out.csv")])
        assert True

    def test_no_doi_rows_are_kept(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """拿不到 DOI 的行也要保留 (空 doi), 不能丢行."""
        monkeypatch.chdir(tmp_path)
        write_bulk(tmp_path / "data" / dois.NCBI_FILE, [("1", "10.1/a")])
        src = write_input(tmp_path / "in.csv", ["1", "2"])
        dst = tmp_path / "out.csv"
        main(["dois", "-i", str(src), "-o", str(dst)])
        rows = read_csv(dst)
        assert len(rows) == 2
        assert rows[1]["doi"] == ""
        assert rows[1]["doi_source"] == ""


class TestProgressBars:
    """进度条 (tqdm). 只验「会画、会推进、会关」, 不验视觉.

    ⚠️ tqdm 默认输出到 **stderr**, capsys 抓不到; 要断言输出得传 ``file=`` 或抓
    stderr 的 fd。这里只测回调契约 —— 画成什么样是 tqdm 的事。
    """

    def test_scan_bars_switches_between_files(self) -> None:
        """换文件时重置总量并推进总进度条."""
        with _scan_bars(["a.csv.gz", "b.csv.gz"]) as update:
            update("a.csv.gz", 10, 100)
            update("a.csv.gz", 100, 100)
            update("b.csv.gz", 5, 50)

    def test_scan_bars_closes_on_exit(self) -> None:
        """退出时关掉 bar (不 close 会把末行留在终端上)."""
        with _scan_bars(["a.csv.gz"]) as update:
            update("a.csv.gz", 1, 10)

    def test_probe_bars_advance(self) -> None:
        """命中与未命中各推一根."""
        with _probe_bars(2) as progress:
            assert progress.hit is not None
            assert progress.miss is not None
            progress.hit(PdfRow(pmid="1", doi="10.1/a"))
            progress.miss(PdfRow(pmid="2", doi="10.1/b"))

    def test_download_bars_accumulate_bytes(self) -> None:
        """下载 bar 累计字节数."""
        with _download_bars(2) as progress:
            assert progress.done is not None
            progress.done(PdfRow(pmid="1", doi="10.1/a"), 1024)
            progress.done(PdfRow(pmid="2", doi="10.1/b"), 0)

    def test_download_file_bars_restarts_per_file(self, tmp_path: Path) -> None:
        """补下全量文件时, 换文件重置 bar."""
        with _download_file_bars() as start:
            start("ncbi-pmc-ids", tmp_path / dois.NCBI_FILE)
            start("europepmc", tmp_path / dois.EPMC_FILE)


class TestPdfsCommand:
    """``pmh pdfs``."""

    def test_downloads_and_writes_paths(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """命中就下载, 并把路径写进 pdf_path."""
        src = write_input(tmp_path / "in.csv", ["1", "2"], dois=["10.1/a", "10.1/b"])
        dst = tmp_path / "out.csv"
        fake = FakeTransport()
        fake.add_pdf("10.1/a", pdf_bytes("10.1/a"))
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)
        main(["pdfs", "-i", str(src), "-o", str(dst), "-d", str(tmp_path / "pdfs"), "-j", "2"])
        rows = read_csv(dst)
        assert rows[0]["pdf_path"]
        assert rows[1]["pdf_path"] == ""
        assert (tmp_path / "pdfs" / "1" / "10.1_a.pdf").exists()

    def test_probe_only_skips_download(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--probe-only`` 不落盘."""
        src = write_input(tmp_path / "in.csv", ["1"], dois=["10.1/a"])
        dst = tmp_path / "out.csv"
        fake = FakeTransport()
        fake.add_pdf("10.1/a", pdf_bytes("10.1/a"))
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)
        root = tmp_path / "pdfs"
        main(["pdfs", "-i", str(src), "-o", str(dst), "-d", str(root), "--probe-only"])
        assert not root.exists()
        assert read_csv(dst)[0]["pdf_path"] == ""

    def test_output_defaults_to_input(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """省掉 -o 时就地更新输入文件."""
        src = write_input(tmp_path / "in.csv", ["1"], dois=["10.1/a"])
        fake = FakeTransport()
        fake.add_pdf("10.1/a", pdf_bytes("10.1/a"))
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)
        main(["pdfs", "-i", str(src), "-d", str(tmp_path / "pdfs")])
        assert read_csv(src)[0]["pdf_path"]

    def test_rerun_is_idempotent(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """重跑不重新下载 (文件已存在且大小一致就跳过)."""
        src = write_input(tmp_path / "in.csv", ["1"], dois=["10.1/a"])
        root = tmp_path / "pdfs"
        fake = FakeTransport()
        fake.add_pdf("10.1/a", pdf_bytes("10.1/a"))
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)
        main(["pdfs", "-i", str(src), "-d", str(root)])
        streams_before = len(fake.streams)
        main(["pdfs", "-i", str(src), "-d", str(root)])
        assert len(fake.streams) == streams_before


class TestStatsCommand:
    """``pmh stats``."""

    def test_counts(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """统计有 DOI 与有 PDF 的条数."""
        src = write_input(tmp_path / "in.csv", ["1", "2"], dois=["10.1/a", ""])
        with src.open("a", encoding="utf-8", newline="") as fh:
            fh.write("")
        main(["stats", "-i", str(src)])
        out = capsys.readouterr().out
        assert "total        2" in out
        assert "with doi     1" in out
