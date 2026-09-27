"""pmhub 命令行测试.

全部离线: 网络层由 `tests/ingest/_fake.py` 的假 transport 顶替, 落盘走 `tmp_path`。
"""

from __future__ import annotations

import csv
from typing import TYPE_CHECKING

import pytest

from pmhub import main
from pmhub.cli import build_parser
from tests.ingest._fake import FakeTransport, default_record, missing_record, pdf_bytes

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
    """``pmh dois``."""

    def test_writes_doi_column(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """补出 doi 列并写回."""
        src = write_input(tmp_path / "in.csv", ["1", "2", "3"])
        dst = tmp_path / "out.csv"
        monkeypatch.setattr(
            "pmhub.ingest.dois.ncbi_api.convert_ids",
            lambda _http, chunk, **_: [default_record(p) for p in chunk],
        )
        monkeypatch.setattr("pmhub.ingest.dois.epmc_chunk", lambda _http, _chunk: {})
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: FakeTransport())
        main(["dois", "-i", str(src), "-o", str(dst)])
        rows = read_csv(dst)
        assert [row["pmid"] for row in rows] == ["1", "2", "3"]
        assert all(row["doi"] for row in rows)
        assert all(row["doi_source"] == "idconv" for row in rows)

    def test_limit(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """``--limit`` 只处理前 N 条."""
        src = write_input(tmp_path / "in.csv", ["1", "2", "3", "4"])
        dst = tmp_path / "out.csv"
        monkeypatch.setattr(
            "pmhub.ingest.dois.ncbi_api.convert_ids",
            lambda _http, chunk, **_: [default_record(p) for p in chunk],
        )
        monkeypatch.setattr("pmhub.ingest.dois.epmc_chunk", lambda _http, _chunk: {})
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: FakeTransport())
        main(["dois", "-i", str(src), "-o", str(dst), "--limit", "2"])
        assert len(read_csv(dst)) == 2

    def test_no_backfill_flag(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """``--no-backfill`` 时完全不碰 Europe PMC."""
        src = write_input(tmp_path / "in.csv", ["1"])
        dst = tmp_path / "out.csv"
        monkeypatch.setattr(
            "pmhub.ingest.dois.ncbi_api.convert_ids",
            lambda _http, chunk, **_: [missing_record(p) for p in chunk],
        )
        monkeypatch.setattr(
            "pmhub.ingest.dois.epmc_chunk", lambda _http, _chunk: pytest.fail("must not query")
        )
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: FakeTransport())
        main(["dois", "-i", str(src), "-o", str(dst), "--no-backfill"])
        assert read_csv(dst)[0]["doi"] == ""

    def test_no_doi_rows_are_kept(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """拿不到 DOI 的行也要保留 (空 doi), 不能丢行."""
        src = write_input(tmp_path / "in.csv", ["1", "2"])
        dst = tmp_path / "out.csv"
        monkeypatch.setattr(
            "pmhub.ingest.dois.ncbi_api.convert_ids",
            lambda _http, chunk, **_: [missing_record(p) for p in chunk],
        )
        monkeypatch.setattr("pmhub.ingest.dois.epmc_chunk", lambda _http, _chunk: {})
        monkeypatch.setattr("pmhub.cli.HttpClient", lambda *_, **__: FakeTransport())
        main(["dois", "-i", str(src), "-o", str(dst)])
        rows = read_csv(dst)
        assert len(rows) == 2
        assert all(row["doi"] == "" for row in rows)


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
