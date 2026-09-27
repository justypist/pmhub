"""ingest/pdfs 的测试.

全部离线: 传输层是 `tests/ingest/_fake.py` 的假实现, 落盘走 `tmp_path`。
"""

from __future__ import annotations

import csv
from typing import TYPE_CHECKING

import pytest

from pmhub.ingest import pdfs
from pmhub.ingest.pdfs import PdfRow
from pmhub.services.net import FetchError, HeadInfo
from pmhub.services.scihub_pdf import PdfRef, pdf_url
from tests.ingest._fake import FakeTransport, as_transport, pdf_bytes

if TYPE_CHECKING:
    from pathlib import Path


def make_csv(path: Path, rows: list[tuple[str, str]], *, with_path: bool = False) -> Path:
    """写一个 pmid,doi(,pdf_path) 的 CSV."""
    header = ["pmid", "doi"] if not with_path else ["pmid", "doi", "pdf_path"]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        for pmid, doi in rows:
            writer.writerow([pmid, doi] if not with_path else [pmid, doi, ""])
    return path


def read_csv(path: Path) -> list[dict[str, str]]:
    """读 CSV (BOM 安全)."""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


class TestReadRows:
    """读输入."""

    def test_reads_pmid_and_doi(self, tmp_path: Path) -> None:
        """两列都读到."""
        path = make_csv(tmp_path / "a.csv", [("1", "10.1/a"), ("2", "10.1/b")])
        rows = pdfs.read_rows(path)
        assert [(row.pmid, row.doi) for row in rows] == [("1", "10.1/a"), ("2", "10.1/b")]

    def test_missing_doi_column_is_allowed(self, tmp_path: Path) -> None:
        """只有 pmid 列也能读 —— 那是上一步没跑完, 不是错误."""
        path = tmp_path / "a.csv"
        path.write_text("pmid\n1\n2\n", encoding="utf-8")
        rows = pdfs.read_rows(path)
        assert [row.doi for row in rows] == ["", ""]

    def test_missing_pmid_column_raises(self, tmp_path: Path) -> None:
        """没有 pmid 列则报错 (不能猜)."""
        path = tmp_path / "a.csv"
        path.write_text("doi\n10.1/a\n", encoding="utf-8")
        with pytest.raises(ValueError, match="no 'pmid' column"):
            pdfs.read_rows(path)

    def test_existing_pdf_path_is_read_back(self, tmp_path: Path) -> None:
        """已有的 pdf_path 且文件在 → 读回来 (这样重跑不会丢结果)."""
        target = tmp_path / "x.pdf"
        target.write_bytes(pdf_bytes("10.1/a"))
        path = tmp_path / "a.csv"
        path.write_text(f"pmid,doi,pdf_path\n1,10.1/a,{target}\n", encoding="utf-8")
        rows = pdfs.read_rows(path)
        assert rows[0].path == target

    def test_stale_pdf_path_is_dropped(self, tmp_path: Path) -> None:
        """pdf_path 指向的文件不在了 → 当作没有 (会被重新下载)."""
        path = tmp_path / "a.csv"
        path.write_text(f"pmid,doi,pdf_path\n1,10.1/a,{tmp_path / 'gone.pdf'}\n", encoding="utf-8")
        assert pdfs.read_rows(path)[0].path is None

    def test_skips_blank_pmid(self, tmp_path: Path) -> None:
        """空 pmid 行跳过."""
        path = make_csv(tmp_path / "a.csv", [("1", "10.1/a"), ("", "10.1/b")])
        assert len(pdfs.read_rows(path)) == 1

    def test_tolerates_bom(self, tmp_path: Path) -> None:
        """BOM 安全."""
        path = tmp_path / "a.csv"
        path.write_bytes("﻿pmid,doi\n1,10.1/a\n".encode())
        assert pdfs.read_rows(path)[0].pmid == "1"


class TestPdfDest:
    """落盘路径."""

    def test_uses_pmid_directory(self, tmp_path: Path) -> None:
        """按 PMID 分目录, 文件名是 DOI 的 slug."""
        assert pdfs.pdf_dest(tmp_path, "12345", "10.1/a") == tmp_path / "12345" / "10.1_a.pdf"

    def test_slug_escapes_dois(self, tmp_path: Path) -> None:
        """DOI 里的括号百分号都被换成下划线."""
        got = pdfs.pdf_dest(tmp_path, "1", "10.1016/S0140-6736(20)30183-5")
        assert got.name == "10.1016_S0140-6736_20_30183-5.pdf"

    def test_slug_is_never_empty(self, tmp_path: Path) -> None:
        """全是非法字符时退化成 unknown, 不会拼出空文件名."""
        assert pdfs.pdf_dest(tmp_path, "1", "///").name == "unknown.pdf"

    def test_uppercase_doi_keeps_case(self, tmp_path: Path) -> None:
        """大小写保留 (与存储主机的要求一致)."""
        assert "AAC" in pdfs.pdf_dest(tmp_path, "1", "10.1128/AAC.1").name


class TestProbeAll:
    """探测."""

    def test_returns_hits(self) -> None:
        """命中进入 hits."""
        rows = [pdfs.PdfRow("1", "10.1/a"), pdfs.PdfRow("2", "10.1/b")]
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        done, hits = pdfs.probe_all(as_transport(fake), rows)
        assert set(hits) == {"1"}
        assert done[1].reason == pdfs.REASON_NOT_IN_SCIHUB

    def test_skips_rows_without_doi(self) -> None:
        """没有 DOI 的行不探测."""
        rows = [pdfs.PdfRow("1", "")]
        fake = FakeTransport()
        done, hits = pdfs.probe_all(as_transport(fake), rows)
        assert hits == {}
        assert fake.heads == []
        assert done[0].reason == ""

    def test_skips_rows_already_downloaded(self, tmp_path: Path) -> None:
        """已经有 PDF 的行不再探测 (重跑不重打 HEAD)."""
        target = tmp_path / "x.pdf"
        target.write_bytes(pdf_bytes("10.1/a"))
        rows = [pdfs.PdfRow("1", "10.1/a", path=target)]
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        _, hits = pdfs.probe_all(as_transport(fake), rows)
        assert hits == {}
        assert fake.heads == []

    def test_limit_applies_after_skipping(self, tmp_path: Path) -> None:
        """``--limit`` 是「再处理 N 条」, 不是「只看前 N 条」."""
        done_path = tmp_path / "done.pdf"
        done_path.write_bytes(pdf_bytes("10.1/a"))
        rows = [
            pdfs.PdfRow("1", "10.1/a", path=done_path),
            pdfs.PdfRow("2", "10.1/b"),
            pdfs.PdfRow("3", "10.1/c"),
        ]
        fake = FakeTransport()
        fake.add_pdf("10.1/b", pdf_bytes("10.1/b"))
        _, hits = pdfs.probe_all(as_transport(fake), rows, limit=1)
        assert set(hits) == {"2"}

    def test_probe_error_is_not_counted_as_missing(self) -> None:
        """硬错误记成 probe_error, 不混进「没有」."""

        class Boom(FakeTransport):
            def head(self, url: str, *, endpoint: str) -> HeadInfo:  # noqa: ARG002
                msg = "blocked"
                raise FetchError(msg, url=url, status=403)

        done, hits = pdfs.probe_all(as_transport(Boom()), [pdfs.PdfRow("1", "10.1/a")])
        assert hits == {}
        assert done[0].reason.startswith("probe_error")
        assert pdfs.report(done).errors == 1
        assert pdfs.report(done).not_in_scihub == 0


class TestDownloadAll:
    """下载."""

    def test_writes_files(self, tmp_path: Path) -> None:
        """命中就落盘."""
        rows = [pdfs.PdfRow("1", "10.1/a")]
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        done, total = pdfs.download_all(
            as_transport(fake), tmp_path, rows, {"1": _ref(fake, "10.1/a")}
        )
        assert done[0].path == tmp_path / "1" / "10.1_a.pdf"
        assert done[0].path.read_bytes() == pdf_bytes("10.1/a")
        assert total == len(pdf_bytes("10.1/a"))

    def test_rows_without_hits_pass_through(self, tmp_path: Path) -> None:
        """没命中的行原样带过."""
        rows = [pdfs.PdfRow("1", "10.1/a"), pdfs.PdfRow("2", "10.1/b")]
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        done, _ = pdfs.download_all(as_transport(fake), tmp_path, rows, {"1": _ref(fake, "10.1/a")})
        assert done[1].path is None

    def test_already_downloaded_is_skipped(self, tmp_path: Path) -> None:
        """已经有文件的行不再下载."""
        target = tmp_path / "1" / "10.1_a.pdf"
        target.parent.mkdir(parents=True)
        target.write_bytes(pdf_bytes("10.1/a"))
        rows = [pdfs.PdfRow("1", "10.1/a", path=target)]
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        pdfs.download_all(as_transport(fake), tmp_path, rows, {"1": _ref(fake, "10.1/a")})
        assert fake.streams == []

    def test_download_error_is_recorded(self, tmp_path: Path) -> None:
        """下载失败记成 download_error 并保留原因."""

        class Boom(FakeTransport):
            def stream_to(
                self,
                url: str,
                dest: Path,  # noqa: ARG002
                *,
                endpoint: str,  # noqa: ARG002
                resume: bool = True,  # noqa: ARG002
            ) -> Path:
                msg = "truncated body"
                raise FetchError(msg, url=url)

        fake = Boom().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [pdfs.PdfRow("1", "10.1/a")]
        done, total = pdfs.download_all(
            as_transport(fake), tmp_path, rows, {"1": _ref(fake, "10.1/a")}
        )
        assert done[0].path is None
        assert done[0].reason.startswith("download_error")
        assert total == 0

    def test_non_pdf_body_is_rejected(self, tmp_path: Path) -> None:
        """回落成 HTML 的文件被删掉 (魔数是硬证据)."""
        fake = FakeTransport()
        url = "10.1/a"
        fake.pdfs[pdf_url(url)] = b"<html>not a pdf</html>"
        rows = [pdfs.PdfRow("1", url)]
        done, _ = pdfs.download_all(as_transport(fake), tmp_path, rows, {"1": _ref(fake, url)})
        assert done[0].path is None
        assert not (tmp_path / "1" / "10.1_a.pdf").exists()


class TestReport:
    """统计."""

    def test_reads_bytes_from_filesystem(self, tmp_path: Path) -> None:
        """体积从文件系统算 —— 从 CSV 读回来的行没有 size 字段."""
        target = tmp_path / "x.pdf"
        target.write_bytes(b"%PDF-1.5" + b"x" * 92)
        rows = [pdfs.PdfRow("1", "10.1/a", path=target)]
        assert pdfs.report(rows).bytes == 100

    def test_missing_file_counts_zero(self, tmp_path: Path) -> None:
        """文件被外部删掉时不炸, 记 0."""
        rows = [pdfs.PdfRow("1", "10.1/a", path=tmp_path / "gone.pdf")]
        assert pdfs.report(rows).bytes == 0

    def test_no_path_counts_zero(self) -> None:
        """没有路径的行 (没命中) 也算 0."""
        assert pdfs.report([pdfs.PdfRow("1", "10.1/a")]).bytes == 0

    def test_downloaded_can_be_pinned(self, tmp_path: Path) -> None:
        """``downloaded`` 由调用方给 (读回来的行无法自证是本轮下的)."""
        target = tmp_path / "x.pdf"
        target.write_bytes(pdf_bytes("10.1/a"))
        rows = [pdfs.PdfRow("1", "10.1/a", path=target)]
        assert pdfs.report(rows, downloaded=0).downloaded == 0
        assert pdfs.report(rows, downloaded=7).downloaded == 7

    def test_hit_rate_and_no_pdf(self) -> None:
        """命中率与缺口."""
        rows = [pdfs.PdfRow("1", "10.1/a", path=None), pdfs.PdfRow("2", "")]
        summary = pdfs.report(rows)
        assert summary.with_doi == 1
        assert summary.hit_rate == 0.0
        assert summary.no_pdf == 1

    def test_empty_input(self) -> None:
        """空输入不除零."""
        summary = pdfs.report([])
        assert summary.hit_rate == 0.0
        assert summary.no_pdf == 0

    def test_counts_reasons(self) -> None:
        """not_in_scihub 与 errors 分开计."""
        rows = [
            pdfs.PdfRow("1", "10.1/a", reason=pdfs.REASON_NOT_IN_SCIHUB),
            pdfs.PdfRow("2", "10.1/b", reason="probe_error: x"),
            pdfs.PdfRow("3", "10.1/c", reason="download_error: y"),
        ]
        summary = pdfs.report(rows)
        assert summary.not_in_scihub == 1
        assert summary.errors == 2


class TestProgressHooks:
    """进度回调 —— CLI 靠它画进度条."""

    def test_probe_reports_hits_and_misses(self) -> None:
        """命中走 hit, 未命中走 miss, 各报一次."""
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [PdfRow(pmid="1", doi="10.1/a"), PdfRow(pmid="2", doi="10.1/b")]
        hits: list[str] = []
        misses: list[str] = []
        pdfs.probe_all(
            as_transport(fake),
            rows,
            progress=pdfs.Progress(
                hit=lambda r: hits.append(r.pmid), miss=lambda r: misses.append(r.pmid)
            ),
        )
        assert hits == ["1"]
        assert misses == ["2"]

    def test_probe_progress_is_optional(self) -> None:
        """不传 progress 时照常工作."""
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [PdfRow(pmid="1", doi="10.1/a")]
        got, hits = pdfs.probe_all(as_transport(fake), rows)
        assert len(hits) == 1
        assert got[0].pmid == "1"

    def test_download_reports_bytes(self, tmp_path: Path) -> None:
        """每下完一条报一次 (行, 字节数); 失败报 0."""
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [PdfRow(pmid="1", doi="10.1/a"), PdfRow(pmid="2", doi="10.1/b")]
        _, hits = pdfs.probe_all(as_transport(fake), rows)
        seen: list[tuple[str, int]] = []
        pdfs.download_all(
            as_transport(fake),
            tmp_path,
            rows,
            hits,
            progress=pdfs.Progress(done=lambda r, n: seen.append((r.pmid, n))),
        )
        assert seen == [("1", len(pdf_bytes("10.1/a")))]

    def test_download_reports_zero_on_error(self, tmp_path: Path) -> None:
        """下载失败也回调, 字节数为 0 —— 否则进度条永远到不了终点."""

        class Boom(FakeTransport):
            def stream_to(
                self,
                url: str,
                dest: Path,  # noqa: ARG002
                *,
                endpoint: str,  # noqa: ARG002
                resume: bool = True,  # noqa: ARG002
            ) -> Path:
                msg = "download failed"
                raise FetchError(msg, url=url)

        fake = Boom().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [PdfRow(pmid="1", doi="10.1/a")]
        _, hits = pdfs.probe_all(as_transport(fake), rows)
        seen: list[tuple[str, int]] = []
        pdfs.download_all(
            as_transport(fake),
            tmp_path,
            rows,
            hits,
            progress=pdfs.Progress(done=lambda r, n: seen.append((r.pmid, n))),
        )
        assert seen == [("1", 0)]


class TestWriteRows:
    """写结果."""

    def test_writes_three_columns(self, tmp_path: Path) -> None:
        """列是 pmid,doi,pdf_path."""
        dest = tmp_path / "out.csv"
        pdfs.write_rows(dest, [pdfs.PdfRow("1", "10.1/a", path=tmp_path / "x.pdf")])
        rows = read_csv(dest)
        assert list(rows[0]) == ["pmid", "doi", "pdf_path"]
        assert rows[0]["pdf_path"].endswith("x.pdf")

    def test_empty_path_for_missing(self, tmp_path: Path) -> None:
        """没有下载到时空着."""
        dest = tmp_path / "out.csv"
        pdfs.write_rows(dest, [pdfs.PdfRow("1", "10.1/a")])
        assert read_csv(dest)[0]["pdf_path"] == ""

    def test_writes_bom(self, tmp_path: Path) -> None:
        """utf-8-sig, Excel 直接打开不乱码."""
        dest = tmp_path / "out.csv"
        pdfs.write_rows(dest, [pdfs.PdfRow("1", "")])
        assert dest.read_bytes().startswith(b"\xef\xbb\xbf")

    def test_roundtrip_keeps_paths(self, tmp_path: Path) -> None:
        """写进去读回来路径还在 (断点续跑的前提)."""
        target = tmp_path / "x.pdf"
        target.write_bytes(pdf_bytes("10.1/a"))
        dest = tmp_path / "out.csv"
        pdfs.write_rows(dest, [pdfs.PdfRow("1", "10.1/a", path=target)])
        assert pdfs.read_rows(dest)[0].path == target


def _ref(fake: FakeTransport, doi: str) -> PdfRef:
    """从假 transport 的登记里造一个 PdfRef."""
    body = fake.pdfs[pdf_url(doi)]
    return PdfRef(doi=doi, url=pdf_url(doi), size=len(body), variant=0)
