"""PubMed 配套文件: ``PMC-ids.csv.gz`` 与两个小清单.

三个文件分处两个 FTP 根, **不要混**:

| 文件 | 实际位置 | 更新 |
| --- | --- | --- |
| ``PMC-ids.csv.gz`` (243 MiB, 1246 万行) | ``ftp.ncbi.nlm.nih.gov/pub/pmc/`` | 每日 |
| ``deleted.pmids.gz`` (3 MB) | ``ftp.ncbi.nlm.nih.gov/pubmed/`` | 每日 |
| ``id_list.txt.gz`` (5.4 MB) | ``ftp.ncbi.nlm.nih.gov/pubmed/`` | 每日 |

⚠️ 实测 ``/pub/pmc/`` 下只剩 ``PMC-ids.csv.gz`` / ``_PMC-ids.csv.gz`` / ``readme.txt``
(旧的 ``id_list.txt.gz`` 等打包文件 2026-08 起已移除)。

本模块**不依赖** :mod:`pmhub.services.ids` —— 返回原生字段, 归一由 ``ingest/`` 负责。
"""

from __future__ import annotations

import csv
import gzip
import io
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from pathlib import Path

    from pmhub.services.net import HttpTransport

from pmhub.services.net import TransientError

logger = logging.getLogger(__name__)

PMC_IDS_PATH = "/pub/pmc/PMC-ids.csv.gz"
DELETED_PMIDS_PATH = "/pubmed/deleted.pmids.gz"
ID_LIST_PATH = "/pubmed/id_list.txt.gz"

# 三个文件同属 ftp.ncbi.nlm.nih.gov, 且都是「下几个大文件」这一种经济性,
# 所以共用一个端点 (命名端点按经济性分, 不按路径分)。
ENDPOINT = "ncbi-bulk"

PMC_IDS_HEADER = (
    "Journal Title",
    "ISSN",
    "eISSN",
    "Year",
    "Volume",
    "Issue",
    "Page",
    "DOI",
    "PMCID",
    "PMID",
    "Manuscript Id",
    "Release Date",
)
_FIELD_COUNT = len(PMC_IDS_HEADER)


@dataclass(frozen=True, slots=True)
class PmcIdRow:
    """``PMC-ids.csv.gz`` 的一行 (12 列).

    与 Europe PMC 那份的分工: 这份**每日更新**且**独有 ``manuscript_id`` 与书目字段**,
    但只有 1246 万行 (纯 PMC 文章); EPMC 那份 4235 万行覆盖更广。
    """

    journal_title: str
    issn: str
    eissn: str
    year: str
    volume: str
    issue: str
    page: str
    doi: str | None
    pmcid: str | None
    pmid: str | None
    manuscript_id: str | None
    release_date: str


def iter_pmc_ids(http: HttpTransport, *, limit: int | None = None) -> Iterator[PmcIdRow]:
    """流式遍历 ``PMC-ids.csv.gz``.

    ``limit`` 行后立即断开 —— 243 MiB 的文件只要前 100 万行时不应下完整个文件。

    Args:
        http: 传输层客户端.
        limit: 最多产出多少行 (不含表头); ``None`` 表示全量.

    Yields:
        每行的 :class:`PmcIdRow`. 空字段产出 ``None``, 整行不丢弃.

    Raises:
        ValueError: ``limit`` 为负.
    """
    if limit is not None and limit < 0:
        msg = f"limit must be >= 0, got {limit}"
        raise ValueError(msg)
    if limit == 0:
        return
    with (
        http.open_stream(PMC_IDS_PATH, endpoint=ENDPOINT) as raw,
        gzip.GzipFile(fileobj=raw) as gz,
    ):
        text = io.TextIOWrapper(gz, encoding="utf-8", errors="replace", newline="")
        reader = csv.reader(text)
        _check_header(next(reader, None))
        for count, row in enumerate(reader, start=1):
            parsed = _pmc_id_row(row)
            if parsed is not None:
                yield parsed
            if limit is not None and count >= limit:
                return


def download_pmc_ids(http: HttpTransport, dest: Path) -> Path:
    """把 ``PMC-ids.csv.gz`` (243 MiB) 下到 ``dest``.

    支持断点续传 (落 ``<dest>.part``, 完成后原子改名); 解压与解析不在本模块职责内。
    在线取数与离线解析分家的落点 —— :mod:`pmhub.ingest.dois` 平时只读本地文件,
    只在文件缺失时才调这里。
    """
    return http.stream_to(PMC_IDS_PATH, dest, endpoint=ENDPOINT)


def fetch_deleted_pmids(http: HttpTransport) -> frozenset[str]:
    """取已删除的 PMID 集合 (3 MB).

    实测全量 1,255,585 行, **全部为纯数字** (2893 ~ 42,762,072), 无前导零与后缀。
    """
    with (
        http.open_stream(DELETED_PMIDS_PATH, endpoint=ENDPOINT) as raw,
        gzip.GzipFile(fileobj=raw) as gz,
    ):
        text = io.TextIOWrapper(gz, encoding="utf-8", errors="replace")
        return frozenset(line.strip() for line in text if line.strip())


def fetch_id_list(http: HttpTransport, *, limit: int | None = None) -> Iterator[str]:
    """取全 PMID 清单 (5.4 MB), 按原样产出.

    ⚠️ 实测这个清单**不是纯 PMID**, 四种形态混在一起 (见实测复核文档):

    - 纯数字 1,630,721 条 —— 部分带前导零 (``0000214`` 即 PMID 214)
    - ``数字+R`` 316,145 条 (``1550590R``)
    - ``数字+A`` 24,960 条 (``7601095A``)
    - 16~17 位数字 378,563 条 (``9918284269506676``, eutils 查不到)

    共 1,971,826 行, 且**不是 4000 万条的 PMID 全集** (新 PMID 不在其中)。
    本函数只做 IO 与切行, **不做任何形态判断** —— 那是 ``ingest/`` 的决策。
    """
    if limit is not None and limit <= 0:
        return
    with (
        http.open_stream(ID_LIST_PATH, endpoint=ENDPOINT) as raw,
        gzip.GzipFile(fileobj=raw) as gz,
    ):
        text = io.TextIOWrapper(gz, encoding="utf-8", errors="replace")
        for count, line in enumerate(text, start=1):
            value = line.strip()
            if value:
                yield value
            if limit is not None and count >= limit:
                return


def last_modified(http: HttpTransport, path: str, *, endpoint: str) -> datetime:
    """读 ``Last-Modified``, 用于判断是否需要重下.

    Args:
        http: 传输层客户端.
        path: 端点上的路径 (以 ``/`` 开头).
        endpoint: 端点名.

    Returns:
        源侧给出的最后修改时间 (带时区).

    Raises:
        ValueError: 响应里没有可解析的 ``Last-Modified``.
    """
    info = http.head(path, endpoint=endpoint)
    if info.last_modified is None:
        msg = f"no Last-Modified header for {path}"
        raise ValueError(msg)
    return info.last_modified


def _check_header(header: list[str] | None) -> None:
    """校验表头; 表头缺失说明响应体是空的, 归为 ``TransientError`` 而不是「无数据」."""
    if header is None:
        msg = "empty response: no CSV header"
        raise TransientError(msg, url=PMC_IDS_PATH)
    found = tuple(cell.strip() for cell in header)
    if found != PMC_IDS_HEADER:
        logger.warning("unexpected header %r, expected %r", found, PMC_IDS_HEADER)


def _pmc_id_row(row: list[str]) -> PmcIdRow | None:
    if len(row) != _FIELD_COUNT:
        logger.debug("skipping malformed row with %d fields", len(row))
        return None
    return PmcIdRow(
        journal_title=row[0],
        issn=row[1],
        eissn=row[2],
        year=row[3],
        volume=row[4],
        issue=row[5],
        page=row[6],
        doi=_optional(row[7]),
        pmcid=_optional(row[8]),
        pmid=_optional(row[9]),
        manuscript_id=_optional(row[10]),
        release_date=row[11],
    )


def _optional(value: str) -> str | None:
    return value or None
