"""ingest/pdfs: 遍历 PMID 清单, 按 DOI 直接下载 Sci-Hub 上的 PDF, 回写 ``pdf_path``.

⚠️ **一遍遍历, 不再「先探测再下载」** (2026-09-27 改)。原来的两段式来自一个已经
不成立的假设 —— 以为要先用 HEAD 筛一遍才能省下未命中那批的带宽。实测不是:
存储主机对缺失的 DOI 回 **404 + 548 字节 nginx 错误页**, 不是完整 PDF。所以
「直接 GET, 失败就跳过」的代价是每篇约 1 KB, 全量约 80 MB; 而为省这 80 MB 要多跑
一整个阶段 (7 小时 + 34 万次额外请求)。

真正的取舍在**大小写梯子**: 三级都 GET 的话, 落空的那批要下 1.41 个完整 PDF。所以
:func:`pmhub.services.scihub_pdf.fetch_by_doi` 用 **GET 试原样那一级 → 落空才
HEAD 补另外两级** —— 命中在原样级的 76% 一次请求直达, 其余才多花 HEAD。

⚠️ **断点续跑靠两样东西**: 磁盘上的 PDF 文件 (目标存在且非空 + 魔数对就跳过), 以及
``<输出>.journal`` 这份伴随日志 (每定下来一条就追加一行, 中断也不丢)。只看文件系统
的话, 每轮都要把已知的 miss 重新啃一遍 —— 实测那份清单跑过 9.8 万行后重跑, 队首
8,900 条全是上轮确认没有的, 按 16 item/s 白烧十几分钟。

⚠️ **为什么不把结论写进输出 CSV**: 那份只在全部跑完时才写。70 万条要跑几小时,
中途按一次 Ctrl-C 就整批的结论全丢 —— 追加日志没有这个问题, 而且它不碰输入文件。
"""

from __future__ import annotations

import csv
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pmhub.ingest.dois import DOI_COLUMN, PDF_PATH_COLUMN, PMID_COLUMN
from pmhub.services import scihub_pdf
from pmhub.services.net import TransientError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

DEFAULT_WORKERS = 16

REASON_NOT_IN_SCIHUB = "not_in_scihub"

# 输出 CSV 里的失败原因列. 只有 ``not_in_scihub`` 与 ``fetch_error: ...`` 两种取值,
# 且**不参与下一轮的跳过判断** —— 那件事交给 journal。留着是为了让结果文件自己可读
# (哪条没有、哪条没问到, 不用去翻日志)。
REASON_COLUMN = "reason"

# DOI 里出现、但文件名里不能留的字符 (实测清单里出现过空格与 `=`):
#   /  -> %2F   否则被当成路径分隔符 —— 实测 3 条 DOI 的 suffix 自带 /, 压成 _
#               会与「分隔 prefix 与 suffix 的那个 /」撞名
#   其余非 [A-Za-z0-9._-] 一律按 utf-8 字节 %XX (`%` 也在内, 自然变成 %25)
_UNSAFE = r"[^A-Za-z0-9._-]"


@dataclass(frozen=True, slots=True)
class PdfRow:
    """一条记录的处理状态 (输入 CSV 的一行 + 下载结果)."""

    pmid: str
    doi: str
    path: Path | None = None
    size: int = 0
    reason: str = ""

    @property
    def settled(self) -> bool:
        """这一行是不是**已经有确定答案**: 要么盘上有 PDF, 要么源侧确认没有.

        ``fetch_error`` 不算 —— 那是「没问到」, 下一轮必须重问。
        """
        return self.path is not None or self.reason == REASON_NOT_IN_SCIHUB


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
        """有 DOI 但没有 PDF 的条数."""
        return max(0, self.with_doi - self.hit)


@dataclass(frozen=True, slots=True)
class FetchStats:
    """一轮抓取的产出: 落盘总字节数与**本轮新下**的篇数.

    这两个都要在抓取**过程中**数 —— 调用方在抓完后从 CSV 数不出来: 输入 CSV 可能
    根本没有 ``pdf_path`` 列, 于是「本来就有文件」的那些也会被算成新下的。
    """

    bytes: int
    new: int


@dataclass(frozen=True, slots=True)
class Progress:
    """一轮处理的进度回调. ``None`` 的字段表示不需要这个事件.

    给 CLI 画进度条用 —— 库代码自己不画. ⚠️ 回调在**锁内**被调用, 必须轻量。
    """

    hit: Callable[[PdfRow], None] | None = None
    miss: Callable[[PdfRow], None] | None = None
    failed: Callable[[PdfRow], None] | None = None


def read_rows(path: Path) -> list[PdfRow]:
    """读输入 CSV.

    ⚠️ 认 ``pmid`` / ``doi`` **两列都要**, 但 ``doi`` 缺失只当作空值 (那时整行会被
    跳过)。光有 pmid 没有 doi 的输入是**上一步没跑完**, 不是错误 —— 报告里会用
    ``with_doi`` 把它显出来。

    ``pdf_path`` / ``reason`` 已经写过的行会把它们读回来, 这样 ``pmh pdfs`` 可以
    反复跑在同一个文件上: 上一轮下好的不必重下, 上一轮确认「源侧没有」的不必重问。
    两个都是**缓存**, 文件不在了就作废 (``pdf_path`` 指向的文件被删掉时会重新下)。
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
                        reason=_cached_reason(raw.get(REASON_COLUMN)),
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


def _cached_reason(raw: object) -> str:
    """把上一轮输出 CSV 里 ``reason`` 列的值读回来, 但只认「源侧确认没有」那一种.

    ``fetch_error`` 一律丢掉 —— 那是「没问到」, 拿它当缓存会把一次网络抖动永久
    固化成「这篇不存在」。这是个**单侧过滤**: 认不出来的值都当没有原因。

    正常流程里这个列是空白的 (结论都在日志里), 但直接拿上一轮的输出当输入时它还在。
    """
    return REASON_NOT_IN_SCIHUB if _text(raw) == REASON_NOT_IN_SCIHUB else ""


def journal_path(path: Path) -> Path:
    """结果文件的伴随日志名: ``data/result.csv`` -> ``data/result.csv.journal``."""
    return path.with_name(path.name + ".journal")


def read_journal(path: Path) -> dict[str, int]:
    r"""读进度日志, 返回 ``{doi 小写: 最后一次记的条数}``.

    格式是每行 ``doi\treason``, 追加写: 同一 DOI 可能先记 ``fetch_error`` 后记
    ``not_in_scihub``, 以**最后一次**为准 (取 ``not_in_scihub`` 记 1, 其余记 0)。
    文件不存在时给空表 —— 那是第一次跑。

    没有时间戳是故意的: 唯一的消费者是 :func:`select_all` 的「跳过已知 miss」, 它
    只关心「这条已经问过」。要重问一遍有 ``--no-cache``。
    """
    if not path.is_file():
        return {}
    seen: dict[str, int] = {}
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            doi, sep, reason = line.rstrip("\n").partition("\t")
            if not sep or not doi:
                continue
            seen[doi] = 1 if reason == REASON_NOT_IN_SCIHUB else 0
    return seen


def _journal(path: Path | None, doi: str, reason: str) -> None:
    """追加一行「这条定下来了」. 拿不到文件就静默跳过 —— 日志丢了不该让整批失败."""
    if path is None or not doi:
        return
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{doi.strip().lower()}\t{reason}\n")
    except OSError as exc:
        logger.warning("%s: cannot append to journal: %s", path, exc)


def select_all(
    rows: Sequence[PdfRow],
    limit: int | None,
    root: Path,
    misses: Mapping[str, int] | None = None,
) -> list[PdfRow]:
    """要处理的行: 有 DOI 且**还没有确定答案** —— 给 CLI 预告总数画进度条用.

    「有确定答案」= 盘上有一份能用的 PDF, 或者 ``misses`` (:func:`read_journal` 的
    结果) 里记着这个 DOI 已经问过、源侧确认没有。

    **没有 ``misses`` 这一层的话, 队列的队首永远是上一轮真的没下到的那一段** (实测
    跑过前 9.8 万行后重跑, 是 8,900 条), 而那段注定再 miss 一次, 按 16 item/s 白烧
    十几分钟。想重新问一遍就用 ``--no-cache``。

    ⚠️ **要传 ``root``**: 输入 CSV 里可能根本没有 ``pdf_path`` 列 (实测那份
    ``withdoi.csv`` 就只有 pmid/doi/doi_source), 只看 ``row.path`` 会把上一轮下好的
    几十万条全当成待办 —— 进度条的分母因此虚高, 重跑时看起来「一直在从零开始」。
    这里按 ``root`` 下的实际文件判, 与 :func:`fetch_all` 用同一把尺子。

    ⚠️ **同一个 DOI 只留第一行**. 清单里 DOI 不是主键 (实测 185 个 DOI 各出现两次,
    两行 PMID 不同)。两行会推出同一个落盘路径, 交给线程池就是两个线程抢同一个
    ``.part``; 更糟的是 98/185 组在清单里**前后相邻**, 于是必然并发。这里去重后
    两行仍都写回 CSV, 只是第二行不再重新取 —— 它本来就是同一篇文献的另一个 ID。
    """
    seen: set[str] = set()
    todo: list[PdfRow] = []
    for row in rows:
        if not row.doi or row.settled:
            continue
        key = row.doi.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        if _disk_hit(pdf_dest(root, row.doi)) is not None:
            continue
        if misses and misses.get(key):
            continue
        todo.append(row)
    return todo if limit is None else todo[:limit]


def fetch_all(  # noqa: PLR0913 (入口: 参数平级, 不合并成对象)
    http: HttpTransport,
    root: Path,
    rows: Sequence[PdfRow],
    *,
    workers: int = DEFAULT_WORKERS,
    limit: int | None = None,
    misses: Mapping[str, int] | None = None,
    journal: Path | None = None,
    progress: Progress | None = None,
) -> tuple[list[PdfRow], FetchStats]:
    """遍历一遍: 边下边落盘, 返回 (处理后的行, 本轮产出统计).

    单条失败 (网络抖动、被限流、下到的不是 PDF) 只标 ``reason``, 不让整批停 —— 但
    **不吞原因**: 日志里有完整上下文, 报告里也把 errors 单独计数。

    ⚠️ 硬错误**不写文件**: 下到一半断掉的 ``.part`` 留在原地由 ``stream_to`` 续传,
    而校验失败 (魔数不对 / 超限) 的成品会被 :func:`pmhub.services.scihub_pdf.fetch`
    删掉, 于是重跑时它会被重新尝试, 而不是被当成「已完成」永久跳过。

    ⚠️ **只处理 :func:`select_all` 挑出的行, 但每一行都要写回结果** —— 去重丢掉
    的那半边 (同一个 DOI 的第二个 PMID) 从来没进过 ``todo``, 它的 ``path`` 得在
    收尾时由同 DOI 的兄弟行补上, 否则输出 CSV 里会凭空少一半结果。

    ⚠️ **每定下来一条就往 ``journal`` 追加一行**, 所以中断也不丢进度 —— 输出 CSV
    只在全部跑完时才写, 单靠它的话中断一次就把整批的结论全丢了。
    """
    hooks = progress or Progress()
    todo = select_all(rows, limit, root, misses)
    by_pmid: dict[str, PdfRow] = {row.pmid: row for row in todo}
    lock = threading.Lock()
    state = {"bytes": 0, "new": 0}

    def settle(row: PdfRow, replacement: PdfRow, hook: Callable[[PdfRow], None] | None) -> None:
        with lock:
            by_pmid[row.pmid] = replacement
            _note(hook, replacement)
            _journal(journal, row.doi, replacement.reason)

    def run(row: PdfRow) -> None:
        dest = pdf_dest(root, row.doi)
        try:
            ref = scihub_pdf.fetch_by_doi(http, row.doi, dest)
        except TransientError as exc:
            logger.warning("%s: %s", row.pmid, exc)
            settle(row, _replace(row, reason=f"fetch_error: {exc}"), hooks.failed)
            return
        if ref is None:
            settle(row, _replace(row, reason=REASON_NOT_IN_SCIHUB), hooks.miss)
            return
        size = dest.stat().st_size
        with lock:
            by_pmid[row.pmid] = _replace(row, path=dest, size=size)
            state["bytes"] += size
            state["new"] += 1
            _note(hooks.hit, by_pmid[row.pmid])
            _journal(journal, row.doi, "")

    _map(run, todo, workers)
    return _apply_doi_twins(rows, by_pmid, root), FetchStats(bytes=state["bytes"], new=state["new"])


def _apply_doi_twins(rows: Sequence[PdfRow], done: dict[str, PdfRow], root: Path) -> list[PdfRow]:
    """把结果摊回**每一行**, 包括同 DOI 的兄弟行与 :func:`select_all` 直接跳过的那些.

    ``path`` / ``size`` / ``reason`` 取同 DOI 兄弟行的结果, 行自己的 ``pmid`` 与
    ``doi`` 原样保留 —— 输出 CSV 是 pmid 到 pdf_path 的映射, 两行本来就该指向同一个
    文件。兄弟行也没跑过时 (盘上已有一份能用的 PDF) 就按盘上的文件填, 与
    :func:`select_all` 同一把尺子。
    """
    by_doi = {row.doi.strip().lower(): row for row in done.values()}
    result: list[PdfRow] = []
    for row in rows:
        source = None if row.path is not None else done.get(row.pmid)
        if source is None and row.doi:
            source = by_doi.get(row.doi.strip().lower()) or _on_disk_row(row, root)
        if source is None:
            result.append(row)
            continue
        result.append(_replace(row, path=source.path, size=source.size, reason=source.reason))
    return result


def _on_disk_row(row: PdfRow, root: Path) -> PdfRow | None:
    """这一行的 PDF 已经在盘上了吗 —— 是就把 path / size 拼出来."""
    dest = pdf_dest(root, row.doi)
    size = _disk_hit(dest)
    return None if size is None else _replace(row, path=dest, size=size)


def _disk_hit(dest: Path) -> int | None:
    """盘上这份文件能不能直接当命中: 能就给它的字节数, 不能给 ``None``.

    判据与 :func:`pmhub.services.scihub_pdf._valid` 对齐 —— 非空 + PDF 魔数。两边
    不一致的话, 这个短路会把坏文件永久认成命中。不合格的文件**不在这里删**: 它
    不是本轮下的, 且随后的 ``fetch_by_doi`` 会自己把它清掉、重新下一遍。
    """
    try:
        size = dest.stat().st_size
        if size == 0:
            return None
        with dest.open("rb") as fh:
            head = fh.read(len(scihub_pdf.PDF_MAGIC))
    except FileNotFoundError:
        return None
    return size if scihub_pdf.is_pdf(head) else None


def _note(hook: Callable[[PdfRow], None] | None, row: PdfRow) -> None:
    """回调是可选的三件套, 统一在这里挡一下 None."""
    if hook is not None:
        hook(row)


def pdf_dest(root: Path, doi: str) -> Path:
    """落盘路径: ``<root>/<doi slug>.pdf``.

    ⚠️ **按 DOI 平铺, 不建 PMID 目录, 也不把 PMID 放进文件名**。DOI 已经在输出
    CSV 的 ``doi`` 列里、PMID 在 ``pmid`` 列里, 两者一一对应; 路径再重复一遍只
    会让文件名变长 (实测 DOI 最长 75 字符, slug 最长 105), 且同一篇的路径会被 DOI
    的大小写差异拆成两个。

    ⚠️ slug 里的 ``/`` 转成 ``%2F`` 而不是 ``_``: 实测清单里有 3 条 DOI 的 suffix
    自带 ``/`` (如 ``10.1002/(SICI)1097-0142(19980801)83:3<489::AID-CNCR9>3.0.CO;2-4``),
    若与「分隔 prefix 与 suffix 的那个 ``/``」都压成 ``_``, 两者会撞名。
    """
    return root / f"{_slug(doi)}{scihub_pdf.DOWNLOAD_SUFFIX}"


def existing_file(root: Path, doi: str) -> Path | None:
    """已有结果里有没有这篇 (按磁盘上的实际文件判断, 不信任输入 CSV 的路径列)."""
    dest = pdf_dest(root, doi)
    return dest if dest.is_file() else None


def merge_cached(rows: Sequence[PdfRow], path: Path, root: Path) -> list[PdfRow]:
    """把上一轮输出 CSV 里的结果并进 ``rows``.

    ⚠️ **只在输入本身没有这些信息时才用缓存**: 按 ``pmid`` 定位上一轮的行, 只覆盖
    那些还空着的字段。输入若自带 ``pdf_path`` / ``reason`` (比如直接拿上一轮的输出
    当输入), 以输入为准 —— 缓存是补给品, 不是权威。

    ``reason`` 只认 ``not_in_scihub`` 那一种 (见 :func:`_cached_reason`), 所以一次
    网络抖动不会被固化成「这篇不存在」。文件已经被删掉的行不吃缓存, 会重新下。

    文件不存在 (第一次跑) 时原样返回。

    Args:
        rows: 从输入 CSV 读来的行.
        path: 上一轮的输出 CSV.
        root: PDF 根目录 —— 输出里没有 ``pdf_path`` 时靠它认出已下好的.

    Returns:
        合并后的行, 顺序与 ``rows`` 一致.
    """
    cached = read_rows(path) if path.is_file() else []
    if not cached:
        return list(rows)
    merged = list(rows)
    for index, cached_row in enumerate(cached):
        if index >= len(merged):
            break
        row = merged[index]
        if row.pmid != cached_row.pmid:  # 换了输入清单, 缓存对不上号
            continue
        path_now = row.path or cached_row.path
        if path_now is None and row.doi:
            dest = pdf_dest(root, row.doi)
            if _disk_hit(dest) is not None:
                path_now = dest
        # 有文件就不该再带着「源侧没有」——那两者互斥, 留着会让下游把命中算成缺口
        reason_now = "" if path_now is not None else (row.reason or cached_row.reason)
        merged[index] = PdfRow(
            pmid=row.pmid,
            doi=row.doi,
            path=path_now,
            size=row.size or cached_row.size,
            reason=reason_now,
        )
    return merged


def write_rows(path: Path, rows: Sequence[PdfRow]) -> Path:
    """写输出 CSV (utf-8-sig, Excel 直接打开不乱码)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([PMID_COLUMN, DOI_COLUMN, PDF_PATH_COLUMN, REASON_COLUMN])
        for row in rows:
            writer.writerow([row.pmid, row.doi, str(row.path) if row.path else "", row.reason])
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
        errors=sum(1 for row in rows if row.reason.startswith("fetch_error")),
    )


def _size_of(path: Path) -> int:
    """文件体积; 文件不在了当 0 (被外部删掉时不该让统计炸掉)."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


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
    """DOI -> 文件名安全的 slug (保留大小写, 见 :func:`pdf_dest`).

    一遍扫描, 不做事后替换 —— ``%`` 本来就不在安全集里, 会被自然转成 ``%25``;
    只有 ``/`` 需要特判成 ``%2F`` (它不能压成 ``_``, 见 :func:`pdf_dest`)。
    """
    return re.sub(_UNSAFE, _escape_char, text.strip())


def _escape_char(match: re.Match[str]) -> str:
    char = match.group()
    if char == "/":
        return "%2F"
    return "".join(f"%{byte:02X}" for byte in char.encode())


def _text(raw: object) -> str:
    return raw.strip() if isinstance(raw, str) else ""
