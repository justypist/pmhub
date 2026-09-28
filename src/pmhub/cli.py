"""pmhub 命令行入口.

三条子命令:

``pmh dois``   读 PMID 清单, 补 ``doi`` 列后写出 —— **只读本地全量文件, 不查 API**
``pmh pdfs``   读带 ``doi`` 的清单, 下载 Sci-Hub 上的 PDF, 回写 ``pdf_path``
``pmh stats``  看一眼两阶段的产出

``-i`` 输入 / ``-o`` 输出 / ``-d`` PDF 目录 是两条主命令共用的三个旋钮。

⚠️ 进度条 (tqdm) 全在这里, **不进 ``ingest/``** —— 库代码不该往 stdout 画东西。
`ingest` 只暴露 ``progress`` 回调, 画成什么样是 CLI 的事。
"""

from __future__ import annotations

import argparse
import logging
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from tqdm import tqdm

from pmhub.ingest import dois, pdfs
from pmhub.services.net import ENDPOINTS, HttpClient

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from contextlib import AbstractContextManager

logger = logging.getLogger(__name__)

DEFAULT_STATE_DIR = Path("data")
DEFAULT_PDF_ROOT = Path("/mnt/asset/pmhub/pdfs")
# 输出 CSV 的位置固定下来, 免得每次都要靠 ``-o`` 记着上一轮写哪儿了。它的伴随日志
# ``<输出>.journal`` 是断点续跑的依据 (见 pmhub.ingest.pdfs.read_journal)。
DEFAULT_PDF_OUTPUT = Path("data/result.csv")


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器."""
    parser = argparse.ArgumentParser(prog="pmh", description="pmhub: PMID -> Sci-Hub PDF")
    parser.add_argument("--verbose", action="store_true", help="print debug logs")
    sub = parser.add_subparsers(dest="command", required=True)

    dois_cmd = sub.add_parser("dois", help="resolve PMIDs to DOIs and write them back")
    _add_io(dois_cmd, out_required=True)
    dois_cmd.add_argument("--column", default=dois.PMID_COLUMN, help="input column name")
    dois_cmd.add_argument("--limit", type=int, default=None, help="process at most N PMIDs")
    dois_cmd.add_argument(
        "--online",
        action="store_true",
        help="download the missing ID files instead of failing",
    )

    pdfs_cmd = sub.add_parser("pdfs", help="fetch the PDFs by DOI")
    _add_io(pdfs_cmd, out_required=False, default_output=DEFAULT_PDF_OUTPUT)
    pdfs_cmd.add_argument("-d", "--pdf-dir", type=Path, default=DEFAULT_PDF_ROOT, help="PDF root")
    pdfs_cmd.add_argument("-j", "--workers", type=int, default=pdfs.DEFAULT_WORKERS)
    pdfs_cmd.add_argument("--limit", type=int, default=None, help="fetch at most N rows")
    pdfs_cmd.add_argument(
        "--no-cache",
        action="store_true",
        help="ignore the previous run's result CSV and re-query everything",
    )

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

    ⚠️ **不查实时 API**: DOI 从两份提前下好的全量文件里查 (见
    :mod:`pmhub.ingest.dois`)。被取代的路线 (ID Converter + Europe PMC REST)
    实测要 4.3 小时、9789 次请求, 而读本地文件 58 秒、零请求, 覆盖率同为 96.1%。

    内存: 索引只装清单里出现过的 PMID (73 万条量级, 几十 MB), 不是两份文件的
    5480 万行 —— 过滤在扫描时做, 见 :func:`pmhub.ingest.dois.load_index`。
    """
    cache_dir = DEFAULT_STATE_DIR
    if args.online:
        http = HttpClient(ENDPOINTS, state_dir=DEFAULT_STATE_DIR)
        with _download_file_bars() as start:
            dois.fetch_missing(http, cache_dir, progress=start)
    pmids = dois.read_pmids(args.input, column=args.column)
    if args.limit is not None:
        pmids = pmids[: args.limit]
    logger.info("read %d PMIDs from %s", len(pmids), args.input)
    with _scan_bars(dois.FILES) as update:
        index = dois.load_index(cache_dir, set(pmids), progress=update)
    logger.info("indexed %d DOI mappings from %s", len(index), cache_dir)
    report = dois.resolve(pmids, index)
    logger.info(
        "resolved %d/%d (%s)",
        report.ok,
        report.total,
        ", ".join(f"{source}={count}" for source, count in sorted(report.by_source.items())),
    )
    rows = [_row(pmid, index.get(pmid)) for pmid in pmids]
    dois.write_rows(args.output, rows, columns=[dois.PMID_COLUMN, dois.DOI_COLUMN, "doi_source"])
    resolved = sum(1 for row in rows if row[dois.DOI_COLUMN])
    share = resolved / len(rows) if rows else 0.0
    return len(rows), f"{resolved}/{len(rows)} rows have a DOI ({share:.1%})"


def _row(pmid: str, lookup: dois.DoiLookup | None) -> dict[str, str]:
    """一条查找结果 -> CSV 的一行 (没查到就是空 DOI)."""
    if lookup is None:
        return {dois.PMID_COLUMN: pmid, dois.DOI_COLUMN: "", "doi_source": ""}
    return {
        dois.PMID_COLUMN: pmid,
        dois.DOI_COLUMN: lookup.doi or "",
        "doi_source": lookup.source if lookup.doi else "",
    }


@contextmanager
def _scan_bars(names: Sequence[str]) -> Iterator[Callable[[str, int, int], None]]:
    """两根 bar: 总进度条 (扫完几份) + 当前文件的字节进度条.

    ⚠️ 库代码不许往 stdout 画东西 (ruff `T201` 只在这里放行), 所以画 bar 全在
    CLI —— ``ingest`` 只回吐 ``(name, done, total)``。

    ⚠️ 必须包在 ``with`` 里调用: tqdm 默认输出到 stderr, 但不 close 会把末行留在
    终端上。
    """
    overall = tqdm(total=len(names), desc="scan files", leave=True)
    current = tqdm(total=1, unit="B", unit_scale=True, desc=names[0], leave=True)
    seen = ""

    def update(name: str, done: int, total: int) -> None:
        nonlocal seen
        if name != seen:
            seen = name
            current.reset(total=total)
            current.desc = name
            overall.update(1)
        current.n = min(done, total)
        current.refresh()

    try:
        yield update
    finally:
        current.close()
        overall.close()


@contextmanager
def _download_file_bars() -> Iterator[Callable[[str, Path], None]]:
    """补下全量文件时的进度条: 总量要等服务端给 ``Content-Length``, 换文件时重置."""

    def start(name: str, dest: Path) -> None:  # noqa: ARG001
        bar.reset(total=1)
        bar.desc = f"download {name}"

    bar = tqdm(unit="B", unit_scale=True, desc="download", leave=True)
    try:
        yield start
    finally:
        bar.close()


def _fetch_bars(total: int) -> AbstractContextManager[pdfs.Progress]:
    """一根条 + 后缀看分布, 另加一根累计字节 (存储主机不给总量, 只能看增量).

    ⚠️ **不要给命中与未命中各开一根**, 那会得到两个假 ETA: 两根的分母都是「本轮
    要处理的总数」, 但只有分类之和才到得了那个数, 于是单看一根永远到不了终点,
    tqdm 就外推出一个夸张的剩余时间 (实测 miss 那根显示过 150 小时, 真实约 7 小时)。
    """
    bar = tqdm(total=total, unit=" item", desc="fetch", leave=True)
    size = tqdm(unit="B", unit_scale=True, desc="bytes", leave=True)
    state = {"hit": 0, "miss": 0, "failed": 0}

    def _advance(counted: str) -> None:
        state[counted] += 1
        bar.set_postfix(**state, refresh=False)
        bar.update(1)

    def on_hit(row: pdfs.PdfRow) -> None:
        size.update(row.size)
        _advance("hit")

    return _closing(
        pdfs.Progress(
            hit=on_hit,
            miss=lambda _row: _advance("miss"),
            failed=lambda _row: _advance("failed"),
        ),
        bar,
        size,
    )


@contextmanager
def _closing(progress: pdfs.Progress, *bars: tqdm) -> Iterator[pdfs.Progress]:
    """交出 ``progress``, 退出时关掉它用到的所有 bar."""
    try:
        yield progress
    finally:
        for bar in bars:
            bar.close()


def run_pdfs(args: argparse.Namespace) -> None:
    """``pmh pdfs``."""
    print(fetch_pdfs(args)[1])


def fetch_pdfs(args: argparse.Namespace) -> tuple[int, str]:
    """遍历一遍: 按 DOI 直接下载, 回写 ``pdf_path``. 返回 (条数, 一行摘要).

    分出来是为了让 CLI 测试能直接驱动整条流水线 —— 输入一个假 transport 即可,
    不必真的起进程。

    ⚠️ **没有「先探测再下载」两段式了** (2026-09-27 改)。存储主机对缺失的 DOI 回
    404 + 548 字节错误页, 不是完整 PDF, 所以「直接 GET, 失败就跳过」的代价只有
    约 1 KB/篇 —— 为省这点带宽多跑一整个阶段 (7 小时 + 34 万次请求) 不划算。
    大小写梯子由 :func:`pmhub.services.scihub_pdf.fetch_by_doi` 内部处理:
    GET 试原样那一级, 落空才 HEAD 补另外两级。

    ⚠️ **断点续跑靠磁盘上的 PDF 与输出旁边的 ``<输出>.journal``**。日志每定下来一条
    就追加一行, 所以中断重跑时已知的 miss 不再重问; 输出 CSV 只在全部跑完时才写,
    这也保证了输入文件 (没有 ``-o`` 时它就是输出) 不会在跑到一半时被覆盖。
    要重新问一遍就加 ``--no-cache``。
    """
    http = HttpClient(ENDPOINTS, state_dir=DEFAULT_STATE_DIR)
    out = args.output or args.input
    rows = pdfs.read_rows(args.input)
    logger.info("read %d rows from %s", len(rows), args.input)
    journal = None if args.no_cache else pdfs.journal_path(out)
    misses = {} if journal is None else pdfs.read_journal(journal)
    todo = pdfs.select_all(rows, args.limit, args.pdf_dir, misses)
    logger.info(
        "%d rows to fetch (%d skipped: on disk or already answered)",
        len(todo),
        len(rows) - len(todo),
    )
    with _fetch_bars(len(todo)) as progress:
        rows, stats = pdfs.fetch_all(
            http,
            args.pdf_dir,
            rows,
            workers=args.workers,
            limit=args.limit,
            misses=misses,
            journal=journal,
            progress=progress,
        )
    summary = pdfs.report(rows, downloaded=stats.new)
    pdfs.write_rows(out, rows)
    # ⚠️ 报的是**整盘**总体积 (summary.bytes 自己 stat 了一遍文件系统), 不是本轮新下的
    # —— ``fetch_all`` 那个累计值在重跑时是 0, 拿它当总量会显示成 0.00 GB。
    text = (
        f"{out}: {summary.hit}/{summary.with_doi} have a PDF ({summary.hit_rate:.1%}), "
        f"{summary.downloaded} new, {summary.bytes / 1e9:.2f} GB, {summary.errors} errors"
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


def _add_io(
    parser: argparse.ArgumentParser,
    *,
    out_required: bool,
    default_output: Path | None = None,
) -> None:
    parser.add_argument("-i", "--input", type=Path, required=True, help="input CSV")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        required=out_required,
        default=default_output,
        help="output CSV" + ("" if out_required else " (defaults to --input)"),
    )
