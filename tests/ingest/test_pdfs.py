"""ingest/pdfs 的测试.

全部离线: 传输层是 `tests/ingest/_fake.py` 的假实现 (未登记的 URL 回 404, 与真源
侧一致), 落盘走 `tmp_path`。
"""

from __future__ import annotations

import csv
from typing import TYPE_CHECKING

import pytest

from pmhub.ingest import pdfs
from pmhub.ingest.pdfs import PdfRow
from pmhub.services.net import TransientError
from pmhub.services.scihub_pdf import pdf_url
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

    def test_cached_not_in_scihub_is_read_back(self, tmp_path: Path) -> None:
        """上一轮写的 ``not_in_scihub`` 读回来 —— 这是重跑不重问的依据."""
        path = tmp_path / "a.csv"
        path.write_text("pmid,doi,pdf_path,reason\n1,10.1/a,,not_in_scihub\n", encoding="utf-8")
        row = pdfs.read_rows(path)[0]
        assert row.reason == pdfs.REASON_NOT_IN_SCIHUB
        assert row.settled

    def test_cached_transient_error_is_dropped(self, tmp_path: Path) -> None:
        """``fetch_error`` 不当作缓存 —— 否则一次网络抖动会被永久固化成「没有」."""
        path = tmp_path / "a.csv"
        path.write_text(
            "pmid,doi,pdf_path,reason\n1,10.1/a,,fetch_error: truncated body\n", encoding="utf-8"
        )
        row = pdfs.read_rows(path)[0]
        assert row.reason == ""
        assert not row.settled

    def test_unknown_reason_value_is_dropped(self, tmp_path: Path) -> None:
        """认不出来的取值一律丢弃 (单侧过滤)."""
        path = tmp_path / "a.csv"
        path.write_text("pmid,doi,pdf_path,reason\n1,10.1/a,,who knows\n", encoding="utf-8")
        assert pdfs.read_rows(path)[0].reason == ""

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
    """落盘路径: 按 DOI 平铺, 不带 PMID."""

    def test_flat_by_doi(self, tmp_path: Path) -> None:
        """直接放在根下 —— PMID 与 DOI 的对应关系由输出 CSV 承担."""
        assert pdfs.pdf_dest(tmp_path, "10.1/a") == tmp_path / "10.1%2Fa.pdf"

    def test_escapes_unsafe_characters(self, tmp_path: Path) -> None:
        """括号等按 utf-8 字节转义."""
        got = pdfs.pdf_dest(tmp_path, "10.1016/S0140-6736(20)30183-5")
        assert got.name == "10.1016%2FS0140-6736%2820%2930183-5.pdf"

    def test_inner_slash_does_not_collide(self, tmp_path: Path) -> None:
        """star: DOI 自带 / 的那几条不会与「分隔 prefix 的 /」撞名.

        实测清单里 3 条 DOI 的 suffix 带 / (如 `10.1002/(SICI)1097-0142(19980801)83:3<489::AID-CNCR9>3.0.CO;2-4`),
        压成 _ 的话两者会得到同一个文件名。
        """
        a = pdfs.pdf_dest(tmp_path, "10.1/a/b")
        b = pdfs.pdf_dest(tmp_path, "10.1/a_b")
        assert a != b

    def test_escapes_spaces_and_equals(self, tmp_path: Path) -> None:
        """实测清单里 DOI 含空格与 = (如 `10.3129/can j ophthalmol.06-096`)."""
        got = pdfs.pdf_dest(tmp_path, "10.3129/can j ophthalmol.06-096")
        assert " " not in got.name
        assert got.name.endswith(".pdf")

    def test_slug_is_never_empty(self, tmp_path: Path) -> None:
        """全是非法字符时不会拼出空文件名."""
        assert pdfs.pdf_dest(tmp_path, "///").name

    def test_uppercase_doi_keeps_case(self, tmp_path: Path) -> None:
        """大小写保留 (与存储主机的要求一致)."""
        assert "AAC" in pdfs.pdf_dest(tmp_path, "10.1128/AAC.1").name

    def test_never_escapes_into_a_subdirectory(self, tmp_path: Path) -> None:
        """转义后不会再产生路径分隔符 (否则会写出目录)."""
        got = pdfs.pdf_dest(tmp_path, "10.1002/(SICI)83:3<489>3.0.CO;2-4")
        assert got.parent == tmp_path


class TestSelectAll:
    """挑出要处理的行."""

    def test_skips_rows_without_doi(self, tmp_path: Path) -> None:
        """没有 DOI 的行不处理."""
        rows = [PdfRow("1", ""), PdfRow("2", "10.1/b")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path)] == ["2"]

    def test_skips_rows_already_downloaded(self, tmp_path: Path) -> None:
        """已经有 PDF 的行不再处理 (重跑不重打请求)."""
        target = tmp_path / "x.pdf"
        target.write_bytes(pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a", path=target), PdfRow("2", "10.1/b")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path)] == ["2"]

    def test_limit_applies_after_skipping(self, tmp_path: Path) -> None:
        """`--limit` 是「再处理 N 条」, 不是「只看前 N 条」."""
        done = tmp_path / "done.pdf"
        done.write_bytes(pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a", path=done), PdfRow("2", "10.1/b"), PdfRow("3", "10.1/c")]
        assert [r.pmid for r in pdfs.select_all(rows, 1, tmp_path)] == ["2"]

    def test_same_doi_is_only_selected_once(self, tmp_path: Path) -> None:
        """⭐ 同一个 DOI 只留第一行 —— 两行 PMID 会推出同一个落盘路径.

        实测清单里 185 个 DOI 各出现两次 (PMID 不同), 其中 98 组在两行里相邻, 交给
        线程池就是两个线程同时写同一个 ``.part``。
        """
        rows = [PdfRow("1", "10.1/a"), PdfRow("2", "10.1/A"), PdfRow("3", "10.1/b")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path)] == ["1", "3"]

    def test_dedup_slot_is_not_taken_by_rows_already_on_disk(self, tmp_path: Path) -> None:
        """已在盘上的行不进候选, 也就不占同 DOI 的去重名额 —— 后面那行照样被挑出来."""
        done = tmp_path / "x.pdf"
        done.write_bytes(pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a", path=done), PdfRow("2", "10.1/a")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path)] == ["2"]

    def test_skips_rows_whose_file_is_already_on_disk(self, tmp_path: Path) -> None:
        """⭐ 输入 CSV 没有 pdf_path 列时, 也要靠 ``root`` 认出已经下好的那些.

        这是重跑的常态: 上一轮的 7 万多个文件全在盘上, 而 CSV 只有 pmid/doi 两列。
        不认这一层的话, 进度条的分母里混着几十万条已完成的行, 看起来「一直从零开始」。
        """
        dest = pdfs.pdf_dest(tmp_path, "10.1/a")
        dest.write_bytes(pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a"), PdfRow("2", "10.1/b")]  # 行里没有 path
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path)] == ["2"]

    def test_disk_file_that_is_not_a_pdf_is_not_a_hit(self, tmp_path: Path) -> None:
        """盘上那份不是 PDF 时不算命中 —— 否则坏文件会被永久跳过."""
        pdfs.pdf_dest(tmp_path, "10.1/a").write_bytes(b"<html>junk</html>")
        rows = [PdfRow("1", "10.1/a")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path)] == ["1"]

    def test_empty_file_on_disk_is_not_a_hit(self, tmp_path: Path) -> None:
        """空文件不算命中."""
        pdfs.pdf_dest(tmp_path, "10.1/a").write_bytes(b"")
        rows = [PdfRow("1", "10.1/a")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path)] == ["1"]

    def test_cached_miss_is_skipped(self, tmp_path: Path) -> None:
        """⭐ 上一轮确认「源侧没有」的行不再进候选 —— 这是重跑省下那一大段的依据."""
        rows = [PdfRow("1", "10.1/a", reason=pdfs.REASON_NOT_IN_SCIHUB), PdfRow("2", "10.1/b")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path)] == ["2"]

    def test_cached_error_is_retried(self, tmp_path: Path) -> None:
        """``fetch_error`` 的行必须重问 —— 那是「没问到」不是「没有」."""
        rows = [PdfRow("1", "10.1/a", reason="fetch_error: truncated body")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path)] == ["1"]


class TestJournal:
    """断点续跑用的伴随日志."""

    def test_roundtrip(self, tmp_path: Path) -> None:
        """``not_in_scihub`` 记成 1, 其余记成 0."""
        path = tmp_path / "r.csv.journal"
        pdfs._journal(path, "10.1/A", pdfs.REASON_NOT_IN_SCIHUB)  # noqa: SLF001
        pdfs._journal(path, "10.1/b", "fetch_error: boom")  # noqa: SLF001
        assert pdfs.read_journal(path) == {"10.1/a": 1, "10.1/b": 0}

    def test_last_line_wins(self, tmp_path: Path) -> None:
        """同一 DOI 追加两次时以最后一次为准 (先失败后成功下载的常见序)."""
        path = tmp_path / "r.csv.journal"
        pdfs._journal(path, "10.1/a", "fetch_error: truncated")  # noqa: SLF001
        pdfs._journal(path, "10.1/a", pdfs.REASON_NOT_IN_SCIHUB)  # noqa: SLF001
        assert pdfs.read_journal(path)["10.1/a"] == 1
        pdfs._journal(path, "10.1/a", "")  # noqa: SLF001
        assert pdfs.read_journal(path)["10.1/a"] == 0

    def test_missing_file_is_empty(self, tmp_path: Path) -> None:
        """第一次跑时没有日志."""
        assert pdfs.read_journal(tmp_path / "nope.journal") == {}

    def test_malformed_lines_are_skipped(self, tmp_path: Path) -> None:
        """半截行 (写日志时被 Ctrl-C) 不能让整个日志作废."""
        path = tmp_path / "r.csv.journal"
        path.write_text("10.1/a\tnot_in_scihub\ngarbage\n\t\n10.1/b\t\n", encoding="utf-8")
        assert pdfs.read_journal(path) == {"10.1/a": 1, "10.1/b": 0}

    def test_error_reason_is_retried(self, tmp_path: Path) -> None:
        """``fetch_error`` 不参与跳过 —— 那是「没问到」不是「没有」."""
        path = tmp_path / "r.csv.journal"
        pdfs._journal(path, "10.1/a", "fetch_error: boom")  # noqa: SLF001
        misses = pdfs.read_journal(path)
        rows = [pdfs.PdfRow("1", "10.1/a")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path, misses)] == ["1"]

    def test_known_miss_is_skipped(self, tmp_path: Path) -> None:
        """⭐ 日志里记着「源侧没有」的 DOI 不再进候选 —— 这就是重跑不再白烧的依据."""
        path = tmp_path / "r.csv.journal"
        pdfs._journal(path, "10.1/a", pdfs.REASON_NOT_IN_SCIHUB)  # noqa: SLF001
        misses = pdfs.read_journal(path)
        rows = [pdfs.PdfRow("1", "10.1/a"), PdfRow("2", "10.1/b")]
        assert [r.pmid for r in pdfs.select_all(rows, None, tmp_path, misses)] == ["2"]

    def test_unwritable_journal_does_not_break_the_batch(self, tmp_path: Path) -> None:
        """日志写不进去 (目录不存在) 时只警告, 不抛."""
        pdfs._journal(tmp_path / "no" / "such" / "j.journal", "10.1/a", "")  # noqa: SLF001

    def test_path_is_derived_from_output(self, tmp_path: Path) -> None:
        """日志名派生自输出文件名."""
        assert pdfs.journal_path(tmp_path / "result.csv").name == "result.csv.journal"


class TestMergeCached:
    """把上一轮输出 CSV 当缓存并进来."""

    def test_fills_path_and_reason_from_cache(self, tmp_path: Path) -> None:
        """缓存里的 pdf_path 与 not_in_scihub 都并进来."""
        root = tmp_path / "pdfs"
        root.mkdir()
        (root / "10.1%2Fa.pdf").write_bytes(pdf_bytes("10.1/a"))
        out = tmp_path / "out.csv"
        out.write_text(
            "pmid,doi,pdf_path,reason\n"
            f"1,10.1/a,{root / '10.1%2Fa.pdf'},\n"
            "2,10.1/b,,not_in_scihub\n",
            encoding="utf-8",
        )
        rows = [PdfRow("1", "10.1/a"), PdfRow("2", "10.1/b"), PdfRow("3", "10.1/c")]
        merged = pdfs.merge_cached(rows, out, root)
        assert merged[0].path == root / "10.1%2Fa.pdf"
        assert merged[1].reason == pdfs.REASON_NOT_IN_SCIHUB
        assert merged[2].path is None
        assert merged[2].reason == ""

    def test_input_wins_over_cache(self, tmp_path: Path) -> None:
        """输入自带取值时不拿缓存覆盖 —— 缓存是补给品, 不是权威.

        而且有文件的和「源侧没有」互斥: 输入带了 ``pdf_path`` 时不该再带 reason。
        """
        root = tmp_path / "pdfs"
        root.mkdir()
        out = tmp_path / "out.csv"
        out.write_text("pmid,doi,pdf_path,reason\n1,10.1/a,,not_in_scihub\n", encoding="utf-8")
        rows = [PdfRow("1", "10.1/a", path=tmp_path / "from-input.pdf")]
        merged = pdfs.merge_cached(rows, out, root)
        assert merged[0].path == tmp_path / "from-input.pdf"
        assert merged[0].reason == ""

    def test_mismatched_input_is_ignored(self, tmp_path: Path) -> None:
        """输入清单换了 (pmid 对不上) 时不吃缓存."""
        out = tmp_path / "out.csv"
        out.write_text("pmid,doi,pdf_path,reason\n999,10.1/z,,not_in_scihub\n", encoding="utf-8")
        rows = [PdfRow("1", "10.1/a")]
        assert pdfs.merge_cached(rows, out, tmp_path)[0].reason == ""

    def test_missing_cache_is_a_noop(self, tmp_path: Path) -> None:
        """第一次跑时没有缓存文件, 原样返回."""
        rows = [PdfRow("1", "10.1/a")]
        assert pdfs.merge_cached(rows, tmp_path / "nope.csv", tmp_path) == rows

    def test_path_is_recovered_from_disk(self, tmp_path: Path) -> None:
        """缓存里 pdf_path 那格是空的, 但文件在盘上 → 靠 ``root`` 认出来."""
        root = tmp_path / "pdfs"
        root.mkdir()
        (root / "10.1%2Fa.pdf").write_bytes(pdf_bytes("10.1/a"))
        out = tmp_path / "out.csv"
        out.write_text("pmid,doi,pdf_path,reason\n1,10.1/a,,\n", encoding="utf-8")
        merged = pdfs.merge_cached([PdfRow("1", "10.1/a")], out, root)
        assert merged[0].path == root / "10.1%2Fa.pdf"


class TestFetchAll:
    """一遍遍历: 边下边落盘."""

    def test_downloads_hits(self, tmp_path: Path) -> None:
        """命中就落盘, 路径写回行里."""
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a")]
        done, stats = pdfs.fetch_all(as_transport(fake), tmp_path, rows)
        assert done[0].path == tmp_path / "10.1%2Fa.pdf"
        assert done[0].path.read_bytes() == pdf_bytes("10.1/a")
        assert stats.bytes == len(pdf_bytes("10.1/a"))
        assert stats.new == 1

    def test_missing_marked_not_in_scihub(self, tmp_path: Path) -> None:
        """源侧没有这篇 → not_in_scihub, 不抛异常."""
        fake = FakeTransport()
        rows = [PdfRow("1", "10.1/a")]
        done, stats = pdfs.fetch_all(as_transport(fake), tmp_path, rows)
        assert done[0].path is None
        assert done[0].reason == pdfs.REASON_NOT_IN_SCIHUB
        assert stats.bytes == 0
        assert stats.new == 0

    def test_one_pass_no_separate_probe(self, tmp_path: Path) -> None:
        """⭐ 一次遍历: 命中的 DOI 只发一个请求 (GET), 没有额外的 HEAD."""
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        pdfs.fetch_all(as_transport(fake), tmp_path, [PdfRow("1", "10.1/a")])
        assert len(fake.streams) == 1
        assert fake.heads == []

    def test_ladder_falls_back_to_head(self, tmp_path: Path) -> None:
        """原样那一级 GET 落空后, 才用 HEAD 试另外两级."""
        fake = FakeTransport().add_pdf("10.1128/AAC.1", pdf_bytes("upper"))
        rows = [PdfRow("1", "10.1128/aac.1")]  # 全小写 → 要走梯子
        done, _ = pdfs.fetch_all(as_transport(fake), tmp_path, rows)
        assert done[0].path is not None
        assert len(fake.heads) >= 1

    def test_rows_without_doi_pass_through(self, tmp_path: Path) -> None:
        """没有 DOI 的行原样带过."""
        rows = [PdfRow("1", "")]
        done, _ = pdfs.fetch_all(as_transport(FakeTransport()), tmp_path, rows)
        assert done[0].path is None
        assert done[0].reason == ""

    def test_already_downloaded_is_skipped(self, tmp_path: Path) -> None:
        """已经有文件的行不再发请求."""
        target = tmp_path / "10.1%2Fa.pdf"
        target.write_bytes(pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a", path=target)]
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        pdfs.fetch_all(as_transport(fake), tmp_path, rows)
        assert fake.streams == []

    def test_existing_file_on_disk_is_not_counted_as_new(self, tmp_path: Path) -> None:
        """⭐ 文件本来就在磁盘上时不算「本轮新下」—— 输入 CSV 可能没有 pdf_path 列.

        这一层现在由 ``select_all`` (看 ``root`` 下的真实文件) 挡下, 所以 ``run``
        根本不会被调用; 体现在结果上是 ``new`` 为 0、行里的 ``path`` 仍被填对。
        """
        dest = pdfs.pdf_dest(tmp_path, "10.1/a")
        dest.write_bytes(pdf_bytes("10.1/a"))
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a")]  # 行里没有 path
        done, stats = pdfs.fetch_all(as_transport(fake), tmp_path, rows)
        assert done[0].path == dest
        assert done[0].size == len(pdf_bytes("10.1/a"))
        assert stats.new == 0
        assert fake.streams == []

    def test_transient_error_is_recorded(self, tmp_path: Path) -> None:
        """硬错误 (网络抖动) 记成 fetch_error 并保留原因, 不让整批停."""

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
                raise TransientError(msg, url=url)

        fake = Boom().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        done, stats = pdfs.fetch_all(as_transport(fake), tmp_path, [PdfRow("1", "10.1/a")])
        assert done[0].path is None
        assert done[0].reason.startswith("fetch_error")
        assert stats.new == 0

    def test_non_pdf_body_is_rejected(self, tmp_path: Path) -> None:
        """回落成 HTML 的文件被删掉 (魔数是硬证据), 判为「没有」."""
        fake = FakeTransport()
        fake.pdfs[pdf_url("10.1/a")] = b"<html>not a pdf</html>"
        rows = [PdfRow("1", "10.1/a")]
        done, _ = pdfs.fetch_all(as_transport(fake), tmp_path, rows)
        assert done[0].path is None
        assert not (tmp_path / "10.1%2Fa.pdf").exists()

    def test_duplicate_doi_rows_share_one_path(self, tmp_path: Path) -> None:
        """⭐ 同一个 DOI 的两行都要拿到同一个 path, 且只发一次请求.

        只处理第一行的话, 第二行在输出 CSV 里会变成空白 —— 而它本来就是同一篇文献。
        """
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a"), PdfRow("2", "10.1/A")]
        done, stats = pdfs.fetch_all(as_transport(fake), tmp_path, rows)
        assert [row.path for row in done] == [tmp_path / "10.1%2Fa.pdf"] * 2
        assert [row.pmid for row in done] == ["1", "2"]
        assert len(fake.streams) == 1
        assert stats.new == 1

    def test_duplicate_doi_shares_a_miss_too(self, tmp_path: Path) -> None:
        """未命中也要摊到兄弟行 —— 否则第二行看起来像「没跑过」."""
        rows = [PdfRow("1", "10.1/a"), PdfRow("2", "10.1/a")]
        done, _ = pdfs.fetch_all(as_transport(FakeTransport()), tmp_path, rows)
        assert [row.reason for row in done] == [pdfs.REASON_NOT_IN_SCIHUB] * 2

    def test_twin_of_a_row_on_disk_is_not_refetched(self, tmp_path: Path) -> None:
        """⭐ 盘上已有文件时两行都不重新下, 也都不算「本轮新下」."""
        dest = pdfs.pdf_dest(tmp_path, "10.1/a")
        dest.write_bytes(pdf_bytes("10.1/a"))
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a"), PdfRow("2", "10.1/a")]
        done, stats = pdfs.fetch_all(as_transport(fake), tmp_path, rows)
        assert [row.path for row in done] == [dest, dest]
        assert fake.streams == []
        assert stats.new == 0


class TestProgressHooks:
    """进度回调 —— CLI 靠它画进度条."""

    def test_reports_each_category(self, tmp_path: Path) -> None:
        """命中 / 未命中 / 失败 各报一次."""
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a"), PdfRow("2", "10.1/b")]
        hit: list[str] = []
        miss: list[str] = []
        pdfs.fetch_all(
            as_transport(fake),
            tmp_path,
            rows,
            progress=pdfs.Progress(
                hit=lambda r: hit.append(r.pmid),
                miss=lambda r: miss.append(r.pmid),
                failed=lambda _row: pytest.fail("no failure expected"),
            ),
        )
        assert hit == ["1"]
        assert miss == ["2"]

    def test_failed_hook_sees_transient(self, tmp_path: Path) -> None:
        """网络失败走 failed, 不走 miss —— 否则「没问到」会被当成「没有」."""

        class Boom(FakeTransport):
            def stream_to(
                self,
                url: str,
                dest: Path,  # noqa: ARG002
                *,
                endpoint: str,  # noqa: ARG002
                resume: bool = True,  # noqa: ARG002
            ) -> Path:
                msg = "network down"
                raise TransientError(msg, url=url)

        rows = [PdfRow("1", "10.1/a")]
        seen: list[str] = []
        pdfs.fetch_all(
            as_transport(Boom()),
            tmp_path,
            rows,
            progress=pdfs.Progress(failed=lambda r: seen.append(r.pmid)),
        )
        assert seen == ["1"]

    def test_progress_is_optional(self, tmp_path: Path) -> None:
        """不传 progress 时照常工作."""
        fake = FakeTransport().add_pdf("10.1/a", pdf_bytes("10.1/a"))
        got, _ = pdfs.fetch_all(as_transport(fake), tmp_path, [PdfRow("1", "10.1/a")])
        assert got[0].pmid == "1"


class TestReport:
    """统计."""

    def test_reads_bytes_from_filesystem(self, tmp_path: Path) -> None:
        """体积从文件系统算 —— 从 CSV 读回来的行没有 size 字段."""
        target = tmp_path / "x.pdf"
        target.write_bytes(b"%PDF-1.5" + b"x" * 92)
        rows = [PdfRow("1", "10.1/a", path=target)]
        assert pdfs.report(rows).bytes == 100

    def test_missing_file_counts_zero(self, tmp_path: Path) -> None:
        """文件被外部删掉时不炸, 记 0."""
        rows = [PdfRow("1", "10.1/a", path=tmp_path / "gone.pdf")]
        assert pdfs.report(rows).bytes == 0

    def test_no_path_counts_zero(self) -> None:
        """没有路径的行 (没命中) 也算 0."""
        assert pdfs.report([PdfRow("1", "10.1/a")]).bytes == 0

    def test_downloaded_can_be_pinned(self, tmp_path: Path) -> None:
        """`downloaded` 由调用方给 (读回来的行无法自证是本轮下的)."""
        target = tmp_path / "x.pdf"
        target.write_bytes(pdf_bytes("10.1/a"))
        rows = [PdfRow("1", "10.1/a", path=target)]
        assert pdfs.report(rows, downloaded=0).downloaded == 0
        assert pdfs.report(rows, downloaded=7).downloaded == 7

    def test_hit_rate_and_no_pdf(self) -> None:
        """命中率与缺口."""
        rows = [PdfRow("1", "10.1/a", path=None), PdfRow("2", "")]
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
            PdfRow("1", "10.1/a", reason=pdfs.REASON_NOT_IN_SCIHUB),
            PdfRow("2", "10.1/b", reason="fetch_error: x"),
        ]
        summary = pdfs.report(rows)
        assert summary.not_in_scihub == 1
        assert summary.errors == 1


class TestWriteRows:
    """写结果."""

    def test_writes_pmid_doi_path_reason(self, tmp_path: Path) -> None:
        """列是 pmid,doi,pdf_path,reason —— ``reason`` 是下一轮的缓存, 必须在."""
        dest = tmp_path / "out.csv"
        pdfs.write_rows(dest, [pdfs.PdfRow("1", "10.1/a", path=tmp_path / "x.pdf")])
        rows = read_csv(dest)
        assert list(rows[0]) == ["pmid", "doi", "pdf_path", "reason"]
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


class TestExistingFile:
    """按磁盘上有没有文件判断是否已完成."""

    def test_finds_existing(self, tmp_path: Path) -> None:
        """文件在就返回路径."""
        dest = pdfs.pdf_dest(tmp_path, "10.1/a")
        dest.write_bytes(b"%PDF-1.5")
        assert pdfs.existing_file(tmp_path, "10.1/a") == dest

    def test_none_when_absent(self, tmp_path: Path) -> None:
        """没有就返回 None."""
        assert pdfs.existing_file(tmp_path, "10.1/a") is None
