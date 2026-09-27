"""PMID -> DOI: 只读本地全量文件, 不查实时 API.

来源两个, 顺序是 **NCBI 优先, Europe PMC 补洞**:

1. **NCBI** ``PMC-ids.csv.gz`` (243 MiB, 1246 万行, 每日更新) —— DOI **原样保留
   大小写**, 实测 1136 万条里 131 万条 (11.5%) 带大写字母。存储主机大小写敏感
   (见 :mod:`pmhub.services.scihub_pdf`), 所以保留大小写的那份必须先问。
2. **Europe PMC** ``PMID_PMCID_DOI.csv.gz`` (342 MiB, 4235 万行, 每月更新) ——
   覆盖更广, 但 DOI **被系统性小写化** (实测 4235 万行里只有 4 行带大写), 只能
   补 NCBI 没有的那些。

⚠️ **实测 (2026-09-27, 733061 条清单)**:

| 路线 | 覆盖率 | 耗时 | 网络请求 |
| --- | --- | --- | --- |
| ID Converter + Europe PMC REST (被本模块取代的路线) | 96.1% | 4.3 小时 | 9789 次 |
| 两份全量文件 (本模块) | 96.1% | 58 秒 | 0 (文件已缓存) |

同一批首发 2000 条上两条路都是 82.8%, 所以这不是拿质量换速度。NCBI 单独只覆盖
20.0% (它只收 PMC 文章), EPMC 单独 96.1%, 合并仍是 96.1% —— NCBI 的价值不在
多覆盖, 而在**它给的那 20% 保留了大小写**。

⚠️ 缺的 28742 条**不在任何一份文件里**; 其中 6088 条落在 ``<5M`` 那一档 (该档
30496 条缺 20.0%), 而这一档本来在 PubMed 里就有一批拿不到 DOI。

⚠️ **不做大小写归一**: 走 :mod:`pmhub.services.ids` 会小写化 DOI, 而存储主机的 URL
大小写敏感 —— 那等于白丢命中。两份文件的 DOI 都按**原始大小写**存下来, 下游按
``doi_source`` 决定用哪一级探测 (见 :func:`pmhub.services.scihub_pdf.probe_doi`)。

⚠️ 只在 ``--online`` 时碰网络, 且只补缺的那份; 文件不在时**报错而不是静默降级**
到空结果 —— 否则「文件忘了下」会伪装成「这批 PMID 都没有 DOI」。
"""

from __future__ import annotations

import csv
import gzip
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from pmhub.services import europepmc, ids, ncbi_ftp

if TYPE_CHECKING:
    from collections.abc import Callable, Container, Iterator, Sequence
    from gzip import GzipFile
    from typing import ClassVar

    from pmhub.services.net import HttpTransport

    ProgressReporter = Callable[[int, int], None]

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_CACHE_DIR",
    "DOI_COLUMN",
    "EPMC_FILE",
    "FILES",
    "NCBI_FILE",
    "PDF_PATH_COLUMN",
    "PMID_COLUMN",
    "SOURCE_EPMC",
    "SOURCE_NCBI",
    "STATUS_NO_DOI",
    "STATUS_OK",
    "DoiLookup",
    "IdsReport",
    "build_report",
    "cache_file",
    "fetch_missing",
    "iter_lookups",
    "load_index",
    "read_pmids",
    "read_rows",
    "resolve",
    "write_rows",
]

DEFAULT_CACHE_DIR = Path("data")

NCBI_FILE = "pmc_ids.csv.gz"
EPMC_FILE = "epmc_id_mapping.csv.gz"

# 两份全量文件, 按优先级排序 (NCBI 在前)
FILES = (NCBI_FILE, EPMC_FILE)

PMID_COLUMN = "pmid"
DOI_COLUMN = "doi"
PDF_PATH_COLUMN = "pdf_path"

STATUS_OK = "ok"
STATUS_NO_DOI = "no_doi"

SOURCE_NCBI = "ncbi-pmc-ids"
SOURCE_EPMC = "europepmc"

# 每扫多少行报一次进度 —— 两份文件合计 5480 万行, 每行都报会把 tqdm 淹掉
_PROGRESS_EVERY = 200_000

# DOI 解析器前缀, 按长度倒序剥 (实测 EPMC 那份 4235 万行里 3360 万行带它)。
# ⚠️ 不用 ids.normalize —— 它会连大小写一起归一。
_RESOLVER_PREFIXES = ("https://dx.doi.org/", "http://dx.doi.org/", "https://doi.org/", "doi:")

# NCBI 是 12 列, PMID 在第 10 列、DOI 在第 8 列; EPMC 是 3 列 PMID/PMCID/DOI
_SOURCES: dict[str, tuple[str, tuple[str, ...], int, int]] = {
    SOURCE_NCBI: (NCBI_FILE, ncbi_ftp.PMC_IDS_HEADER, 9, 7),
    SOURCE_EPMC: (EPMC_FILE, ("PMID", "PMCID", "DOI"), 0, 2),
}
# 先问的在前 —— dict 的插入序就是优先级, load_index 靠 setdefault 实现「先到先得」
_PRIORITY = (SOURCE_NCBI, SOURCE_EPMC)


@dataclass(frozen=True, slots=True)
class DoiLookup:
    """一条 PMID -> DOI 的结果."""

    pmid: str
    status: str
    doi: str | None = None
    source: str = ""

    @property
    def resolved(self) -> bool:
        """这一条是否拿到了 DOI."""
        return self.status == STATUS_OK and self.doi is not None


@dataclass(frozen=True, slots=True)
class IdsReport:
    """一次 DOI 解析的统计."""

    total: int
    ok: int
    no_doi: int
    by_source: dict[str, int]

    @property
    def coverage(self) -> float:
        """拿到 DOI 的比例."""
        return self.ok / self.total if self.total else 0.0


def read_pmids(path: Path, *, column: str = PMID_COLUMN) -> tuple[str, ...]:
    """读单列 CSV.

    容忍 BOM、前后空白、重复 (保序去重)。列名不对时**报错而不是猜** ——
    静默取第一列会在换了文件之后产出满盘错误的 DOI。
    """
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            msg = f"{path} is empty"
            raise ValueError(msg)
        names = [name.strip() for name in reader.fieldnames]
        if column not in names:
            msg = f"{path} has no {column!r} column (found {names})"
            raise ValueError(msg)
        return _dedupe(row.get(column) for row in reader)


def cache_file(cache_dir: Path, name: str) -> Path:
    """缓存文件的落点."""
    return cache_dir / name


def load_index(
    cache_dir: Path,
    wanted: Container[str],
    *,
    progress: Callable[[str, int, int], None] | None = None,
) -> dict[str, DoiLookup]:
    """从两份全量文件建 PMID -> DOI 索引.

    只保留 ``wanted`` 里的 PMID —— 两份文件合计 5480 万行, 全量建成 dict 要十几 GB
    内存, 而清单只有 73 万条。过滤在扫描时做, 不先建大表再筛。

    先扫 NCBI 再扫 EPMC, 用 ``setdefault`` 让先到的那条胜出 —— 于是「NCBI 优先」
    落在插入序上, 不需要额外的优先级比较。

    Raises:
        FileNotFoundError: 两份文件都不在 ``cache_dir`` 下。
    """
    index: dict[str, DoiLookup] = {}
    found: list[str] = []
    for source in _PRIORITY:
        path = cache_file(cache_dir, _SOURCES[source][0])
        if not path.exists():
            logger.warning("%s is missing, skipping", path)
            continue
        found.append(source)
        report = _source_reporter(progress, _SOURCES[source][0])
        for lookup in iter_lookups(path, source, wanted, progress=report):
            index.setdefault(lookup.pmid, lookup)
    if not found:
        expected = " or ".join(_SOURCES[source][0] for source in _PRIORITY)
        msg = f"no cached ID files under {cache_dir} (expected {expected}); re-run with --online"
        raise FileNotFoundError(msg)
    return index


def _source_reporter(
    progress: Callable[[str, int, int], None] | None, name: str
) -> Callable[[int, int], None] | None:
    """把一个 (name, done, total) 报告器收窄成单文件的 (done, total)."""
    if progress is None:
        return None
    return lambda done, total: progress(name, done, total)


def fetch_missing(
    http: HttpTransport,
    cache_dir: Path,
    *,
    progress: Callable[[str, Path], None] | None = None,
) -> tuple[Path, ...]:
    """下载缺失的全量文件 (都在时直接返回, 不发请求).

    ⚠️ 两份合计约 586 MiB。只补缺的那份 —— 已经下过的不重下 (``stream_to`` 走
    断点续传, 下到一半的 ``.part`` 会接着下)。

    ``progress`` 在每份文件**开始下载前**收到 (name, dest) —— 总量要等服务端给
    ``Content-Length`` 才知道, 由调用方自己开 bar。
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    dests: list[Path] = []
    for source in _PRIORITY:
        dest = cache_file(cache_dir, _SOURCES[source][0])
        if dest.exists():
            continue
        logger.info("downloading %s", dest)
        if progress is not None:
            progress(source, dest)
        if source == SOURCE_NCBI:
            ncbi_ftp.download_pmc_ids(http, dest)
        else:
            europepmc.download_id_mappings(http, dest)
        dests.append(dest)
    return tuple(dests)


def iter_lookups(
    path: Path, source: str, wanted: Container[str], *, progress: ProgressReporter | None = None
) -> Iterator[DoiLookup]:
    """扫一份全量文件, 产出 ``wanted`` 里那些 PMID 的结果.

    ``progress`` 收到的是**已解压字节数** —— 边读边报, 扫描本身就是进度。用
    ``GzipFile.tell()`` 作来源 (实测它给的是解压后的偏移), 总量取 gzip 尾部
    ``ISIZE`` 字段 (两份文件都 <4 GiB, 不会溢出)。

    ⚠️ 同一份文件里一个 PMID 可以对应多个 DOI (实测 EPMC 那份有 283,553 行 PMID
    重复, 极端例子 1 个 PMID 对 1331 个 DOI 变体), 这里**取第一个** —— 重复行之间
    没有先后信息, 而下游只需要一个可用的 DOI。

    Raises:
        ValueError: 表头不对 —— 换了一份文件却接着跑, 会静默产出满盘错误的结果。
    """
    _, header, pmid_index, doi_index = _SOURCES[source]
    total = _ByteTotal.of(path) if progress is not None else 0
    with gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        _check_header(next(reader, None), header, path)
        zipped = cast("GzipFile", fh.buffer)
        seen: set[str] = set()
        for count, row in enumerate(reader, start=1):
            parsed = _raw(row, source, pmid_index, doi_index)
            if parsed is not None and parsed[0] not in seen and parsed[0] in wanted:
                seen.add(parsed[0])
                yield DoiLookup(pmid=parsed[0], status=STATUS_OK, doi=parsed[1], source=source)
            if progress is not None and count % _PROGRESS_EVERY == 0:
                progress(zipped.tell(), total)


def _uncompressed_size(path: Path) -> int:
    """Gzip 尾部 4 字节的小端 ``ISIZE`` —— 即解压后的总字节数.

    ⚠️ 它是 **mod 2^32** 的; 这两份文件都在 2 GB 上下, 不会溢出。要用于更大的文件
    得先确认 (gzip 规范里没有别的地方能拿到准确总量)。
    """
    with path.open("rb") as raw:
        raw.seek(-4, 2)
        return int.from_bytes(raw.read(4), "little")


class _ByteTotal:
    """按路径缓存 ISIZE, **每份文件只读一次盘**."""

    _cache: ClassVar[dict[Path, int]] = {}

    @classmethod
    def of(cls, path: Path) -> int:
        """取该文件的解压总字节数 (缓存命中就不读盘)."""
        if path not in cls._cache:
            cls._cache[path] = _uncompressed_size(path)
        return cls._cache[path]


def resolve(pmids: Sequence[str], index: dict[str, DoiLookup]) -> IdsReport:
    """按索引解析一批 PMID (纯计算, 无 IO)."""
    lookups = [index[pmid] for pmid in pmids if pmid in index]
    return build_report(pmids, lookups)


def build_report(pmids: Sequence[str], lookups: Sequence[DoiLookup]) -> IdsReport:
    """按来源统计一轮解析结果 (没拿到 DOI 的条目不算命中)."""
    by_source: dict[str, int] = {}
    ok = 0
    for item in lookups:
        if not item.resolved:
            continue
        ok += 1
        by_source[item.source] = by_source.get(item.source, 0) + 1
    return IdsReport(
        total=len(pmids),
        ok=ok,
        no_doi=len(pmids) - ok,
        by_source=by_source,
    )


def write_rows(path: Path, rows: Sequence[dict[str, str]], *, columns: Sequence[str]) -> Path:
    """写 CSV (utf-8-sig, Excel 直接打开不乱码)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def read_rows(path: Path) -> list[dict[str, str]]:
    """读回 CSV (BOM 安全)."""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


def _check_header(header: list[str] | None, expected: tuple[str, ...], path: Path) -> None:
    if header is None:
        msg = f"{path}: empty response, no CSV header"
        raise ValueError(msg)
    found = tuple(cell.strip() for cell in header)
    if found[: len(expected)] != expected:
        msg = f"{path} has unexpected header {found[: len(expected)]!r}, expected {expected!r}"
        raise ValueError(msg)


def _raw(row: list[str], source: str, pmid_index: int, doi_index: int) -> tuple[str, str] | None:
    """取一条记录的 (pmid, doi).

    ⚠️ 这里 **DOI 不过** :func:`pmhub.services.ids.normalize` —— 那个函数会小写化,
    而存储主机的 URL 大小写敏感。NCBI 那份保留大小写 (实测 11.5% 的行带大写),
    归一掉就是白丢命中; EPMC 那份本来全小写, 不归一也不会有损失。

    ⚠️ 缺列的行**整行丢弃**: 实测 NCBI 那份 1246 万行全是 12 列、EPMC 那份 4235 万行
    全是 3 列, 字段数不对说明文件换了形态 —— 与其猜列号, 不如让这一行落空。
    """
    if len(row) <= max(pmid_index, doi_index):
        logger.debug("skipping malformed %s row with %d fields", source, len(row))
        return None
    pmid = ids.normalize(ids.Scheme.PMID, row[pmid_index])
    doi = _strip_resolver(row[doi_index])
    if pmid is None or not doi:
        return None
    return pmid.value, doi


def _strip_resolver(raw: str) -> str:
    """剥掉 DOI 解析器前缀, **保留大小写** (实测 EPMC 那份全 URL 形式占 79%)."""
    text = raw.strip()
    folded = text.casefold()
    for prefix in _RESOLVER_PREFIXES:
        if folded.startswith(prefix):
            return text[len(prefix) :]
    return text


def _dedupe(values: Iterator[object]) -> tuple[str, ...]:
    out: dict[str, None] = {}
    for raw in values:
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            out.setdefault(text, None)
    return tuple(out)
