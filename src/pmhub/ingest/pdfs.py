"""ingest/pdfs: 探测 Sci-Hub 命中并下载 PDF, 回写 ``pdf_path``.

流程: ``probe`` (并发 HEAD, 走大小写梯子) → ``download`` (并发 GET, 校验魔数) →
``write_rows`` 落 CSV。三条硬规则 (双重编码 / 大小写敏感 / 不支持 Range) 都封在
:mod:`pmhub.services.scihub_pdf` 里, 本模块只管批量、并发与断点续跑。

⚠️ 断点续跑靠**文件系统**: 目标文件已存在且大小与 ``Content-Length`` 一致就跳过,
不重复下载。所以重跑一遍是安全的, 且不必维护额外的状态库。
"""

from __future__ import annotations

import csv
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pmhub.ingest.dois import DOI_COLUMN, PDF_PATH_COLUMN, PMID_COLUMN
from pmhub.services import scihub_pdf
from pmhub.services.net import FetchError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

DEFAULT_WORKERS = 16

REASON_NOT_IN_SCIHUB = "not_in_scihub"


@dataclass(frozen=True, slots=True)
class PdfRow:
    """一条记录的处理状态 (输入 CSV 的一行 + 探测/下载结果)."""

    pmid: str
    doi: str
    path: Path | None = None
    size: int = 0
    reason: str = ""


@dataclass(frozen=True, slots=True)
class PdfReport:
    """一轮处理的统计."""

    total: int
    with_doi: int
    hit: int
    downloaded: int
    bytes: int
    not_in_scihub: int
    errors: int

    @property
    def hit_rate(self) -> float:
        """有 DOI 的记录里命中 PDF 的比例."""
        return self.hit / self.with_doi if self.with_doi else 0.0

    @property
    def no_pdf(self) -> int:
        """有 DOI 但没有 PDF 的条数.

        从 CSV 读回来时 ``reason`` 已经丢了 (只有 pmid/doi/pdf_path 三列), 所以
        ``not_in_scihub`` 会是 0 —— 想知道缺口就看这个。
        """
        return max(0, self.with_doi - self.hit)


def read_rows(path: Path) -> list[PdfRow]:
    """读输入 CSV.

    ⚠️ 认 ``pmid`` / ``doi`` **两列都要**, 但 ``doi`` 缺失只当作空值 (那时整行会被
    探测跳过)。光有 pmid 没有 doi 的输入是**上一步没跑完**, 不是错误 —— 报告里
    会用 ``with_doi`` 把它显出来。

    ``pdf_path`` 已存在的行会把路径读回来, 这样 ``pmh pdfs`` 可以反复跑在同一个
    文件上而不丢已有结果。
    """
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        names = [name.strip() for name in (reader.fieldnames or [])]
        if PMID_COLUMN not in names:
            msg = f"{path} has no {PMID_COLUMN!r} column (found {names})"
            raise ValueError(msg)
        rows: list[PdfRow] = []
        for raw in reader:
            pmid = _text(raw.get(PMID_COLUMN))
            if pmid:
                rows.append(
                    PdfRow(
                        pmid=pmid,
                        doi=_text(raw.get(DOI_COLUMN)),
                        path=_existing(raw.get(PDF_PATH_COLUMN)),
                    )
                )
    return rows


def _existing(raw: object) -> Path | None:
    """把已有的 ``pdf_path`` 读回来; 空值或文件不在了都算没有."""
    text = _text(raw)
    if not text:
        return None
    path = Path(text)
    return path if path.is_file() else None


@dataclass(frozen=True, slots=True)
class Progress:
    """一轮处理的进度回调. ``None`` 的字段表示不需要这个事件.

    给 CLI 画进度条用 —— 库代码自己不画。⚠️ 回调在**锁内**被调用, 必须轻量。
    """

    hit: Callable[[PdfRow], None] | None = None
    miss: Callable[[PdfRow], None] | None = None
    done: Callable[[PdfRow, int], None] | None = None


def probe_all(
    http: HttpTransport,
    rows: Sequence[PdfRow],
    *,
    workers: int = DEFAULT_WORKERS,
    limit: int | None = None,
    progress: Progress | None = None,
) -> tuple[list[PdfRow], dict[str, scihub_pdf.PdfRef]]:
    """并发探测, 返回 (处理后的行, PMID -> 命中引用).

    ⚠️ 探测失败 (403 / 429 / 5xx) **记成 ``probe_error``**, 不记成「没有」 ——
    把「没问到」混成「没有」会让报告失真, 也掩盖了被限流这件事。
    """
    hooks = progress or Progress()
    todo = _select(rows, limit)
    hits: dict[str, scihub_pdf.PdfRef] = {}
    by_pmid: dict[str, PdfRow] = {row.pmid: row for row in todo}
    lock = threading.Lock()

    def run(row: PdfRow) -> None:
        outcome = _probe_one(http, row)
        with lock:
            by_pmid[row.pmid] = outcome.row
            if outcome.ref is not None:
                hits[row.pmid] = outcome.ref
                if hooks.hit is not None:
                    hooks.hit(outcome.row)
            elif hooks.miss is not None:
                hooks.miss(outcome.row)

    _map(run, todo, workers)
    return [by_pmid.get(row.pmid, row) for row in rows], hits


def download_all(  # noqa: PLR0913 (http/root/rows/hits 是平级的输入, 不合并成对象)
    http: HttpTransport,
    root: Path,
    rows: Sequence[PdfRow],
    hits: dict[str, scihub_pdf.PdfRef],
    *,
    workers: int = DEFAULT_WORKERS,
    progress: Progress | None = None,
) -> tuple[list[PdfRow], int]:
    """并发下载命中的记录; 返回 (处理后的行, 落盘总字节数).

    ``hits`` 里没有的 PMID 原样带过 (没命中或没探测过)。
    """
    done = (progress or Progress()).done
    todo = [row for row in rows if row.pmid in hits and row.path is None]
    by_pmid: dict[str, PdfRow] = {row.pmid: row for row in rows}
    lock = threading.Lock()
    state = {"bytes": 0}

    def run(row: PdfRow) -> None:
        ref = hits[row.pmid]
        dest = pdf_dest(root, row.pmid, row.doi)
        try:
            scihub_pdf.fetch(http, ref, dest)
        except FetchError as exc:
            logger.warning("%s: %s", row.pmid, exc)
            with lock:
                by_pmid[row.pmid] = _replace(row, reason=f"download_error: {exc}")
                if done is not None:
                    done(row, 0)
            return
        size = dest.stat().st_size
        with lock:
            by_pmid[row.pmid] = _replace(row, path=dest, size=size)
            state["bytes"] += size
            if done is not None:
                done(row, size)

    _map(run, todo, workers)
    return [by_pmid[row.pmid] for row in rows], state["bytes"]


def pdf_dest(root: Path, pmid: str, doi: str) -> Path:
    """落盘路径: ``<root>/<pmid>/<doi slug>.pdf``.

    用 PMID 分目录而不是用 DOI: DOI 里有 ``/`` ``(`` ``)`` ``%``, 当路径要转义,
    而且大小写敏感会让同一篇出现两个文件名。
    """
    return root / _slug(pmid) / f"{_slug(doi)}{scihub_pdf.DOWNLOAD_SUFFIX}"


def write_rows(path: Path, rows: Sequence[PdfRow]) -> Path:
    """写输出 CSV (utf-8-sig, Excel 直接打开不乱码)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([PMID_COLUMN, DOI_COLUMN, PDF_PATH_COLUMN])
        for row in rows:
            writer.writerow([row.pmid, row.doi, str(row.path) if row.path else ""])
    return path


def report(
    rows: Sequence[PdfRow], *, total: int | None = None, downloaded: int | None = None
) -> PdfReport:
    """统计一轮处理的结果.

    ``hit`` 是**已经有 PDF** 的条数 (含上一轮就下好的), ``downloaded`` 由调用方
    从本轮的实际动作给出 —— 读回来的行无法自证是本轮下的还是上轮留下的, 所以这里
    不猜。不传 ``downloaded`` 时等于 ``hit`` (单轮场景)。

    ``bytes`` 从**文件系统**统计而不是从 ``size`` 字段累加 —— 否则重跑一轮之后
    从 CSV 读回来的行 ``size`` 是 0, 体积会凭空缩水。
    """
    with_pdf = [row for row in rows if row.path is not None]
    return PdfReport(
        total=total if total is not None else len(rows),
        with_doi=sum(1 for row in rows if row.doi),
        hit=len(with_pdf),
        downloaded=len(with_pdf) if downloaded is None else downloaded,
        bytes=sum(_size_of(path) for path in (row.path for row in with_pdf) if path),
        not_in_scihub=sum(1 for row in rows if row.reason == REASON_NOT_IN_SCIHUB),
        errors=sum(1 for row in rows if row.reason.startswith(("probe_error", "download_error"))),
    )


def _size_of(path: Path) -> int:
    """文件体积; 文件不在了当 0 (被外部删掉时不该让统计炸掉)."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


@dataclass(frozen=True, slots=True)
class _Outcome:
    """一次探测的结果."""

    row: PdfRow
    ref: scihub_pdf.PdfRef | None


def _probe_one(http: HttpTransport, row: PdfRow) -> _Outcome:
    try:
        ref = scihub_pdf.probe_doi(http, row.doi)
    except FetchError as exc:
        return _Outcome(row=_replace(row, reason=f"probe_error: {exc}"), ref=None)
    if ref is None:
        return _Outcome(row=_replace(row, reason=REASON_NOT_IN_SCIHUB), ref=None)
    return _Outcome(row=row, ref=ref)


def _select(rows: Sequence[PdfRow], limit: int | None) -> list[PdfRow]:
    """要探测的行: 有 DOI 且**还没有落盘文件**.

    已经有文件的跳过探测 —— 否则重跑一轮会白白重打一遍 HEAD。``limit`` 作用在
    跳过的筛选**之后**, 所以 ``--limit 100`` 是「再处理 100 条」而不是「只看前
    100 条」, 这正是分批推进时想要的行为。
    """
    todo = [row for row in rows if row.doi and row.path is None]
    return todo if limit is None else todo[:limit]


def _map(run: Callable[[PdfRow], None], rows: Sequence[PdfRow], workers: int) -> None:
    """按 ``workers`` 并发跑, 吞掉返回值."""
    if not rows:
        return
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for _ in pool.map(run, rows):
            pass


def _replace(row: PdfRow, *, path: Path | None = None, size: int = 0, reason: str = "") -> PdfRow:
    return PdfRow(
        pmid=row.pmid,
        doi=row.doi,
        path=path if path is not None else row.path,
        size=size or row.size,
        reason=reason or row.reason,
    )


def _slug(text: str) -> str:
    keep = [ch if (ch.isalnum() or ch in "._-") else "_" for ch in text.strip()]
    return "".join(keep).strip("._") or "unknown"


def _text(raw: object) -> str:
    return raw.strip() if isinstance(raw, str) else ""
