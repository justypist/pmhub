"""PMID -> DOI: 取数并写回 CSV.

来源只有两个, 顺序不能反:

1. **NCBI ID Converter** (主) —— 实测它的 ``doi`` 字段保留原始大小写
   (``10.1128/AAC.05490-11`` 原样带回), 一次 200 个, 无 key。
2. **Europe PMC REST** (兜底) —— 补 ID Converter 没有的。

⚠️ **实测的命中分工与直觉相反**: ID Converter 只在 PMC 有收录时才回 DOI,
对全量清单实测只覆盖 **16.8%** (现代 PMID) / **2.2%** (最老的编号);
Europe PMC 补掉其余绝大部分, 最终 **96%**。所以兜底**不是可选项**,
``--no-backfill`` 只能在排查问题时用。

⚠️ 但 Europe PMC 的 DOI **全小写**, 存储主机大小写敏感 (见
:mod:`pmhub.services.scihub_pdf`), 走兜底救回的那批要多试一级 URL。
ID Converter 保留大小写, 所以它先跑。

⚠️ **不用 PubMed efetch 取 DOI**。efetch 一次 200 个、XML 响应约 1 MB;
ID Converter 的响应小一个量级, 对回请求靠 ``requested-id`` 回显。

⚠️ 全量清单有 73 万条, 所以主流程走 :func:`iter_dois` / :func:`iter_backfill`
的**流式**产出; ``fetch_dois`` / ``backfill`` 是给测试与小批量用的元组版。
"""

from __future__ import annotations

import csv
import logging
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pmhub.services import ncbi_api

if TYPE_CHECKING:
    from collections.abc import Container, Iterable, Iterator, Sequence
    from pathlib import Path

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

__all__ = [
    "DOI_COLUMN",
    "PDF_PATH_COLUMN",
    "PMID_COLUMN",
    "STATUS_ERROR",
    "STATUS_NO_DOI",
    "STATUS_OK",
    "DoiLookup",
    "IdsReport",
    "backfill",
    "build_report",
    "clean_ids",
    "epmc_chunk",
    "fetch_dois",
    "iter_backfill",
    "iter_dois",
    "read_pmids",
    "read_rows",
    "resolve",
    "write_rows",
]

IDCONV_BATCH = ncbi_api.MAX_IDS
EPMC_BATCH = 100
EPMC_MAX_URL = 7000

PMID_COLUMN = "pmid"
DOI_COLUMN = "doi"
PDF_PATH_COLUMN = "pdf_path"

STATUS_OK = "ok"
STATUS_NO_DOI = "no_doi"
STATUS_ERROR = "error"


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
    errors: int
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


def fetch_dois(
    http: HttpTransport,
    pmids: Sequence[str],
    *,
    caller: ncbi_api.Caller | None = None,
    batch: int = IDCONV_BATCH,
) -> tuple[DoiLookup, ...]:
    """用 ID Converter 批量取 DOI. 结果与入参等长且同序.

    源侧对不存在的 PMID 会回一条 ``error`` 记录, 这里转成 ``no_doi`` ——
    「查不到」是正常结果, 不该让整批失败。

    ⚠️ 全量清单 (73 万条) **用 :func:`iter_dois` 而不是这个** —— 它要把整批
    结果装在内存里。
    """
    return tuple(iter_dois(http, pmids, caller=caller, batch=batch))


def iter_dois(
    http: HttpTransport,
    pmids: Sequence[str],
    *,
    caller: ncbi_api.Caller | None = None,
    batch: int = IDCONV_BATCH,
    skip: Container[str] = frozenset(),
) -> Iterator[DoiLookup]:
    """流式取 DOI, 按 ``batch`` 分批产出.

    ``skip`` 里的 PMID 直接不发请求 —— 断点续跑靠它: 调用方把已经拿到结果的
    PMID 传进来, 就不必重跑一遍 ID Converter (每 1000 条约一分钟)。
    """
    for start in range(0, len(pmids), batch):
        chunk = clean_ids(pmids[start : start + batch])
        todo = [pmid for pmid in chunk if pmid not in skip]
        if not todo:
            continue
        yield from _idconv_chunk(http, todo, caller=caller)


def iter_backfill(
    http: HttpTransport,
    pmids: Sequence[str],
    *,
    batch: int = EPMC_BATCH,
) -> Iterator[DoiLookup]:
    """流式兜底: 逐个批次产出结果 (把入参按 :data:`EPMC_BATCH` 切).

    ⚠️ 与 :func:`backfill` 的区别是**逐批产出**, 全量清单下不必把几十万条结果
    全留在内存里。
    """
    for start in range(0, len(pmids), batch):
        chunk = clean_ids(pmids[start : start + batch])
        if not chunk:
            continue
        found = epmc_chunk(http, chunk)
        for pmid in chunk:
            doi = found.get(pmid)
            status = STATUS_OK if doi else STATUS_NO_DOI
            yield DoiLookup(pmid=pmid, status=status, doi=doi, source="europepmc")


def backfill(http: HttpTransport, missing: Sequence[DoiLookup]) -> tuple[DoiLookup, ...]:
    """对没有 DOI 的那些走 Europe PMC 兜底.

    ⚠️ Europe PMC 的 DOI 是小写的, 与存储主机的大小写敏感规则天生不合; 它救回的
    那批要走 :func:`pmhub.services.scihub_pdf.probe_doi` 的梯子。这是兜底的代价,
    不是可以省掉的一步。
    """
    wanted = [item.pmid for item in missing if item.status != STATUS_OK]
    if not wanted:
        return ()
    by_pmid = {item.pmid: item for item in iter_backfill(http, wanted)}
    return tuple(by_pmid.get(pmid) or DoiLookup(pmid=pmid, status=STATUS_NO_DOI) for pmid in wanted)


def resolve(
    http: HttpTransport, pmids: Sequence[str], *, caller: ncbi_api.Caller | None = None
) -> IdsReport:
    """只解析不落盘 (给单测与预检用)."""
    lookups = fetch_dois(http, pmids, caller=caller)
    return build_report(pmids, lookups)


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


def _idconv_chunk(
    http: HttpTransport, chunk: Sequence[str], *, caller: ncbi_api.Caller | None
) -> list[DoiLookup]:
    records = ncbi_api.convert_ids(http, chunk, caller=caller)
    by_request: dict[str, ncbi_api.IdConvRecord] = {r.requested_id: r for r in records}
    out: list[DoiLookup] = []
    for pmid in chunk:
        record = by_request.get(pmid)
        if record is None:
            out.append(DoiLookup(pmid=pmid, status=STATUS_ERROR, source="idconv"))
            continue
        out.append(_from_idconv(pmid, record))
    return out


def _from_idconv(pmid: str, record: ncbi_api.IdConvRecord) -> DoiLookup:
    """把一条 ID Converter 记录转成查找结果.

    ``record.doi`` 直接取用 —— **不做任何大小写归一**, 存储主机的大小写敏感规则
    (见 :mod:`pmhub.services.scihub_pdf`) 依赖它原样带过来。
    """
    status = STATUS_OK if record.doi else STATUS_NO_DOI
    return DoiLookup(pmid=pmid, status=status, doi=record.doi, source="idconv")


def epmc_chunk(http: HttpTransport, chunk: Sequence[str]) -> dict[str, str]:
    """查一批 PMID 的 DOI (Europe PMC 兜底).

    ⚠️ 源侧的 DOI **是小写的**, 与存储主机的大小写敏感规则天生不合; 它救回的
    那批要走 :func:`pmhub.services.scihub_pdf.probe_doi` 的梯子。

    URL 过长时对半切 —— 实测 400 个 ID 会 414 (``Request-URI Too Large``)。
    """
    query = " OR ".join(f"EXT_ID:{pmid}" for pmid in chunk)
    url = "/search?" + urllib.parse.urlencode(
        {"query": query, "format": "json", "resultType": "lite", "pageSize": str(len(chunk) * 2)}
    )
    # 只剩 1 个 ID 时不能再切了 —— ``half`` 会是 1, 右半边是空列表, 递归下去没完。
    # 所以这一条无论如何都直接发出去 (超长就超长, 源侧会以 414 拒绝)。
    if len(chunk) > 1 and len(url) > EPMC_MAX_URL:
        logger.warning("EPMC query URL is %d chars, splitting", len(url))
        half = max(1, len(chunk) // 2)
        merged = epmc_chunk(http, chunk[:half])
        merged.update(epmc_chunk(http, chunk[half:]))
        return merged
    payload = http.get_json(url, endpoint="epmc-api")
    results = payload.get("resultList", {}).get("result", []) if isinstance(payload, dict) else []
    wanted = set(chunk)
    out: dict[str, str] = {}
    for item in results:
        if not isinstance(item, dict) or item.get("source") != "MED":
            continue
        pmid = item.get("pmid")
        doi = item.get("doi")
        if isinstance(pmid, str) and pmid in wanted and isinstance(doi, str) and doi:
            out[pmid] = doi
    return out


def clean_ids(pmids: Iterable[str]) -> list[str]:
    """去掉空白项并 strip."""
    return [pmid.strip() for pmid in pmids if pmid and pmid.strip()]


def _dedupe(values: Iterable[object]) -> tuple[str, ...]:
    out: dict[str, None] = {}
    for raw in values:
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            out.setdefault(text, None)
    return tuple(out)


def build_report(pmids: Sequence[str], lookups: Sequence[DoiLookup]) -> IdsReport:
    """按来源与状态统计一轮解析结果."""
    by_source: dict[str, int] = {}
    for item in lookups:
        if item.status == STATUS_OK:
            by_source[item.source] = by_source.get(item.source, 0) + 1
    return IdsReport(
        total=len(pmids),
        ok=sum(1 for item in lookups if item.status == STATUS_OK),
        no_doi=sum(1 for item in lookups if item.status == STATUS_NO_DOI),
        errors=sum(1 for item in lookups if item.status == STATUS_ERROR),
        by_source=by_source,
    )
