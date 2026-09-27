"""pmhub 命令行入口.

三条子命令:

``pmh dois``   读 PMID 清单, 补 ``doi`` 列后写出
``pmh pdfs``   读带 ``doi`` 的清单, 下载 Sci-Hub 上的 PDF, 回写 ``pdf_path``
``pmh stats``  看一眼两阶段的产出

``-i`` 输入 / ``-o`` 输出 / ``-d`` PDF 目录 是两条主命令共用的三个旋钮。
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from pmhub.ingest import dois, pdfs
from pmhub.services import ncbi_api
from pmhub.services.net import ENDPOINTS, HttpClient

logger = logging.getLogger(__name__)

DEFAULT_STATE_DIR = Path("data")
DEFAULT_PDF_ROOT = Path("/mnt/asset/pmhub/pdfs")


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器."""
    parser = argparse.ArgumentParser(prog="pmh", description="pmhub: PMID -> Sci-Hub PDF")
    parser.add_argument("--verbose", action="store_true", help="print debug logs")
    sub = parser.add_subparsers(dest="command", required=True)

    dois_cmd = sub.add_parser("dois", help="resolve PMIDs to DOIs and write them back")
    _add_io(dois_cmd, out_required=True)
    dois_cmd.add_argument("--column", default=dois.PMID_COLUMN, help="input column name")
    dois_cmd.add_argument("--batch", type=int, default=dois.IDCONV_BATCH, help="IDs per request")
    dois_cmd.add_argument("--limit", type=int, default=None, help="process at most N PMIDs")
    dois_cmd.add_argument("--no-backfill", action="store_true", help="skip the Europe PMC fallback")
    dois_cmd.add_argument("--email", default="", help="contact email for the NCBI API")

    pdfs_cmd = sub.add_parser("pdfs", help="probe Sci-Hub and download the PDFs")
    _add_io(pdfs_cmd, out_required=False)
    pdfs_cmd.add_argument("-d", "--pdf-dir", type=Path, default=DEFAULT_PDF_ROOT, help="PDF root")
    pdfs_cmd.add_argument("-j", "--workers", type=int, default=pdfs.DEFAULT_WORKERS)
    pdfs_cmd.add_argument("--limit", type=int, default=None, help="probe at most N rows")
    pdfs_cmd.add_argument("--probe-only", action="store_true", help="do not download")

    stats_cmd = sub.add_parser("stats", help="summarise a result CSV")
    stats_cmd.add_argument("-i", "--input", type=Path, required=True)

    return parser


def main(argv: list[str] | None = None) -> None:
    """命令行入口."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    if args.command == "dois":
        run_dois(args)
    elif args.command == "pdfs":
        run_pdfs(args)
    else:
        run_stats(args)


def run_dois(args: argparse.Namespace) -> None:
    """``pmh dois``."""
    _, coverage = resolve_dois(args)
    print(f"{args.output}: {coverage}")


def resolve_dois(args: argparse.Namespace) -> tuple[int, str]:
    """解析 DOI 并写回, 返回 (条数, 一行摘要).

    分出来是为了让 CLI 测试能直接驱动解析逻辑 —— 它只需要一个假 transport,
    不必真的起进程。

    ⚠️ 实测的命中分工与直觉相反: ID Converter 只在 PMC 有收录时才回 DOI
    (全量清单上只覆盖 16.8%), **Europe PMC 兜底才是主力** (补到 96%)。
    所以 ``--no-backfill`` 只在排查问题时用。

    内存: 主来源的结果留在内存里 (73 万条量级, 几百 MB), 兜底按批流式产出 ——
    兜底要等第一轮跑完才知道该问哪些, 两轮请求换掉一次全量驻留。
    """
    http = HttpClient(ENDPOINTS, state_dir=DEFAULT_STATE_DIR)
    pmids = dois.read_pmids(args.input, column=args.column)
    if args.limit is not None:
        pmids = pmids[: args.limit]
    logger.info("read %d PMIDs from %s", len(pmids), args.input)
    caller = ncbi_api.Caller(tool="pmhub", email=args.email) if args.email else None
    primary = list(dois.iter_dois(http, pmids, caller=caller, batch=args.batch))
    hits = sum(1 for item in primary if item.resolved)
    logger.info("ID Converter resolved %d/%d", hits, len(pmids))
    missing = [item.pmid for item in primary if not item.resolved]
    recovered: dict[str, dois.DoiLookup] = {}
    if missing and not args.no_backfill:
        recovered = {item.pmid: item for item in dois.iter_backfill(http, missing)}
        logger.info(
            "Europe PMC backfilled %d more", sum(1 for i in recovered.values() if i.resolved)
        )
    rows = [_row(item if item.resolved else recovered.get(item.pmid, item)) for item in primary]
    dois.write_rows(args.output, rows, columns=[dois.PMID_COLUMN, dois.DOI_COLUMN, "doi_source"])
    resolved = sum(1 for row in rows if row[dois.DOI_COLUMN])
    share = resolved / len(rows) if rows else 0.0
    return len(rows), f"{resolved}/{len(rows)} rows have a DOI ({share:.1%})"


def _row(item: dois.DoiLookup) -> dict[str, str]:
    """一条查找结果 -> CSV 的一行."""
    return {
        dois.PMID_COLUMN: item.pmid,
        dois.DOI_COLUMN: item.doi or "",
        "doi_source": item.source if item.doi else "",
    }


def run_pdfs(args: argparse.Namespace) -> None:
    """``pmh pdfs``."""
    print(fetch_pdfs(args)[1])


def fetch_pdfs(args: argparse.Namespace) -> tuple[int, str]:
    """探测 + 下载 + 回写, 返回 (条数, 一行摘要).

    分出来是为了让 CLI 测试能直接驱动整条流水线 —— 输入一个假 transport 即可,
    不必真的起进程。
    """
    http = HttpClient(ENDPOINTS, state_dir=DEFAULT_STATE_DIR)
    rows = pdfs.read_rows(args.input)
    logger.info("read %d rows from %s", len(rows), args.input)
    rows, hits = pdfs.probe_all(http, rows, workers=args.workers, limit=args.limit)
    logger.info(
        "probed %d, hit %d", len(hits) + sum(1 for r in rows if r.doi and not r.path), len(hits)
    )
    newly = 0
    total_bytes = 0
    if not args.probe_only:
        rows, total_bytes = pdfs.download_all(http, args.pdf_dir, rows, hits, workers=args.workers)
        newly = sum(1 for row in rows if row.pmid in hits and row.path is not None)
    summary = pdfs.report(rows, downloaded=newly)
    out = args.output or args.input
    pdfs.write_rows(out, rows)
    text = (
        f"{out}: {summary.hit}/{summary.with_doi} have a PDF ({summary.hit_rate:.1%}), "
        f"{summary.downloaded} new, {total_bytes / 1e9:.2f} GB, {summary.errors} errors"
    )
    return len(rows), text


def run_stats(args: argparse.Namespace) -> None:
    """``pmh stats``."""
    rows = pdfs.read_rows(args.input)
    summary = pdfs.report(rows)
    print(f"total        {summary.total}")
    print(f"with doi     {summary.with_doi}")
    print(f"pdf present  {summary.downloaded} ({summary.hit_rate:.1%} of with-doi)")
    print(f"bytes        {summary.bytes / 1e9:.2f} GB")
    print(f"no pdf       {summary.no_pdf}")
    print(f"errors       {summary.errors}")


def _add_io(parser: argparse.ArgumentParser, *, out_required: bool) -> None:
    parser.add_argument("-i", "--input", type=Path, required=True, help="input CSV")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        required=out_required,
        help="output CSV" + ("" if out_required else " (defaults to --input)"),
    )
