"""pmhub 命令行测试.

全部离线: 网络层由 `tests/ingest/_fake.py` 的假 transport 顶替, 落盘走 `tmp_path`。
"""

from __future__ import annotations

import csv
from typing import TYPE_CHECKING

import pytest

from pmhub import main
from pmhub.cli import (
    DEFAULT_PDF_OUTPUT,
    _download_file_bars,
    _fetch_bars,
    _scan_bars,
    build_parser,
)
from pmhub.ingest import dois
from pmhub.ingest import pdfs as pm_pdfs
from pmhub.ingest.pdfs import PdfRow
from tests.ingest._fake import FakeTransport, pdf_bytes, write_bulk

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _isolated_default_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """把默认输出钉在 tmp_path 下.

    ``pdfs`` 省掉 ``-o`` 时会写 :data:`pmhub.cli.DEFAULT_PDF_OUTPUT`, 不隔离的话测试
    会往仓库里的 ``data/result.csv`` 写东西 (那是**下一轮的缓存**, 被测试污染了会
    真的影响重跑)。
    """
    monkeypatch.setattr("pmhub.cli.DEFAULT_PDF_OUTPUT", tmp_path / "default-result.csv")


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

    def test_pdfs_output_defaults_to_result_csv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``pdfs`` 的 -o 可省, 默认落在 ``data/result.csv`` —— 那份同时是下一轮的缓存."""
        monkeypatch.undo()  # 撤掉隔离用的 fixture, 看真实的默认值
        args = build_parser().parse_args(["pdfs", "-i", "a.csv", "-d", "somewhere/p"])
        assert args.output == DEFAULT_PDF_OUTPUT
        assert args.output.name == "result.csv"
        assert str(args.pdf_dir) == "somewhere/p"

    def test_pdfs_defaults(self) -> None:
        """``pdfs`` 的并发与 PDF 目录有默认值."""
        args = build_parser().parse_args(["pdfs", "-i", "a.csv"])
        assert args.workers > 1
        assert args.pdf_dir.name == "pdfs"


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

    def test_fetch_bars_advance(self) -> None:
        """命中 / 未命中 / 失败三个回调都推同一根条; 命中的字节计入第二根."""
        with _fetch_bars(3) as progress:
            assert progress.hit is not None
            assert progress.miss is not None
            assert progress.failed is not None
            progress.hit(PdfRow(pmid="1", doi="10.1/a", size=1024))
            progress.miss(PdfRow(pmid="2", doi="10.1/b"))
            progress.failed(PdfRow(pmid="3", doi="10.1/c"))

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
        assert (tmp_path / "pdfs" / "10.1%2Fa.pdf").exists()

    def test_missing_doi_is_left_empty(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """没有 DOI 的行不处理, 也不报错."""
        src = tmp_path / "in.csv"
        src.write_text("pmid,doi\n1,\n", encoding="utf-8")
        dst = tmp_path / "out.csv"
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: FakeTransport())
        main(["pdfs", "-i", str(src), "-o", str(dst), "-d", str(tmp_path / "pdfs")])
        assert read_csv(dst)[0]["pdf_path"] == ""

    def test_output_defaults_to_result_csv(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """省掉 -o 时写到 ``data/result.csv`` (输入不被就地改写)."""
        src = write_input(tmp_path / "in.csv", ["1"], dois=["10.1/a"])
        out = tmp_path / "result.csv"
        fake = FakeTransport()
        fake.add_pdf("10.1/a", pdf_bytes("10.1/a"))
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)
        monkeypatch.setattr("pmhub.cli.DEFAULT_PDF_OUTPUT", out)
        main(["pdfs", "-i", str(src), "-d", str(tmp_path / "pdfs")])
        assert read_csv(out)[0]["pdf_path"]
        assert "pdf_path" not in read_csv(src)[0]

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

    def test_known_miss_is_not_requeried(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """⭐ 上一轮确认「源侧没有」的行, 重跑不再问一遍.

        这是 ``<输出>.journal`` 的全部意义: 实测跑过 9.8 万行后重跑, 队首 8,900 条
        全是上轮确认没有的, 不记下来的话每次都要白啃十几分钟。
        """
        src = write_input(tmp_path / "in.csv", ["1", "2"], dois=["10.1/a", "10.1/b"])
        root = tmp_path / "pdfs"
        out = tmp_path / "out.csv"
        fake = FakeTransport()  # 两个都没有
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)
        main(["pdfs", "-i", str(src), "-o", str(out), "-d", str(root)])
        assert len(fake.streams) == 2
        main(["pdfs", "-i", str(src), "-o", str(out), "-d", str(root)])
        assert len(fake.streams) == 2  # 一条都没多

    def test_previous_miss_is_requeried_without_journal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """输出指向别处、那儿没有日志时无从跳过 —— 照旧全问一遍."""
        src = write_input(tmp_path / "in.csv", ["1"], dois=["10.1/a"])
        root = tmp_path / "pdfs"
        fake = FakeTransport()
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)
        main(["pdfs", "-i", str(src), "-o", str(tmp_path / "a.csv"), "-d", str(root)])
        main(["pdfs", "-i", str(src), "-o", str(tmp_path / "b.csv"), "-d", str(root)])
        assert len(fake.streams) == 2

    def test_interrupted_run_keeps_its_conclusions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """⭐ 跑到一半中断, 已经问出来的结论不丢 —— 这就是日志相对于输出 CSV 的意义.

        输出 CSV 只在全部跑完时才写, 70 万条要几小时, 中途 Ctrl-C 会把它整批的结论
        丢掉。日志是追加写的, 所以下一轮只补没问过的那部分。
        """
        src = write_input(tmp_path / "in.csv", ["1", "2"], dois=["10.1/a", "10.1/b"])
        root = tmp_path / "pdfs"
        out = tmp_path / "out.csv"
        # 第一轮: 第一条问完了 (记进日志), 第二条之前被中断
        journal = pm_pdfs.journal_path(out)
        pdfs_dir = journal.parent
        pdfs_dir.mkdir(parents=True, exist_ok=True)
        pm_pdfs._journal(journal, "10.1/a", pm_pdfs.REASON_NOT_IN_SCIHUB)  # noqa: SLF001
        assert not out.exists()  # 输出还没写, 就像被中断那样

        fake = FakeTransport()
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)
        main(["pdfs", "-i", str(src), "-o", str(out), "-d", str(root)])
        assert fake.streams == [pm_pdfs.scihub_pdf.pdf_url("10.1/b")]  # 只补了没问过的

    def test_no_cache_disables_the_cache(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--no-cache`` 时已知的 miss 也要重问."""
        src = write_input(tmp_path / "in.csv", ["1"], dois=["10.1/a"])
        root = tmp_path / "pdfs"
        out = tmp_path / "out.csv"
        fake = FakeTransport()
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: fake)
        main(["pdfs", "-i", str(src), "-o", str(out), "-d", str(root)])
        main(["pdfs", "-i", str(src), "-o", str(out), "-d", str(root), "--no-cache"])
        assert len(fake.streams) == 2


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
