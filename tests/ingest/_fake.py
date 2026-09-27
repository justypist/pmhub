"""ingest 层测试用的假件: 假 transport 与造记录的辅助函数.

``services/`` 有它自己的 ``tests/services/_server.py``; 那里是**真 HTTP 服务端**,
用来测传输层行为 (并发上限 / 限速 / Range)。ingest 层不关心这些 —— 它只需要一个
按 URL 给固定答案的假 transport, 所以这里是纯打桩, 不打网络。

``pmh dois`` 现在只读本地全量文件, 所以它用的假件是 :func:`write_bulk` 造的
**真 gz 文件** (真解析真解压), 不是打桩。
"""

from __future__ import annotations

import csv
import gzip
import io
from typing import TYPE_CHECKING, Any, cast

from pmhub.services.net import HeadInfo, NotFound
from pmhub.services.scihub_pdf import pdf_url

if TYPE_CHECKING:
    from pathlib import Path

    from pmhub.services.net import HttpTransport

PDF_PREFIX = b"%PDF-1.5\r%\xe2\xe3\xcf\xd3\r\n"

NCBI_BULK_HEADER = (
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
EPMC_BULK_HEADER = ("PMID", "PMCID", "DOI")


class FakeTransport:
    """按 URL 给答案的假传输层.

    只实现 ingest 真正会用到的方法 (``head`` / ``stream_to`` / ``get_json``),
    并记录调用, 供「重跑不重下」这类断言使用。
    """

    def __init__(self) -> None:
        """初始化空的 URL 表."""
        self.pdfs: dict[str, bytes] = {}
        self.heads: list[str] = []
        self.streams: list[str] = []
        self.json: dict[str, Any] = {}
        self.json_default: Any = {}

    def add_pdf(self, doi: str, body: bytes) -> FakeTransport:
        """注册一个命中的 PDF (键是 DOI, 内部转成 URL)."""
        self.pdfs[pdf_url(doi)] = body
        return self

    def head(self, url: str, *, endpoint: str) -> HeadInfo:  # noqa: ARG002
        """命中回 200 + application/pdf, 否则抛 NotFound."""
        self.heads.append(url)
        body = self.pdfs.get(url)
        if body is None:
            msg = "not found"
            raise NotFound(msg, url=url, status=404)
        return HeadInfo(url=url, exists=True, size=len(body), content_type="application/pdf")

    def stream_to(self, url: str, dest: Path, *, endpoint: str, resume: bool = True) -> Path:  # noqa: ARG002
        """把注册的字节写到 dest; 没登记就抛 ``NotFound`` (与真源侧的 404 一致).

        ⚠️ 必须是 ``NotFound`` 而不是 ``KeyError`` —— ``scihub_pdf.fetch_by_doi``
        靠「GET 回 404」判断这篇不存在, 抛别的异常会把整批带崩。
        """
        self.streams.append(url)
        body = self.pdfs.get(url)
        if body is None:
            msg = "not found"
            raise NotFound(msg, url=url, status=404)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        return dest

    def get_json(self, url: str, *, endpoint: str) -> Any:  # noqa: ARG002
        """按 URL 给预置的 JSON; 没登记就回 ``json_default``."""
        return self.json.get(url, self.json_default)


def as_transport(fake: FakeTransport) -> HttpTransport:
    """把假实现交给 service (结构性接口, 类型检查器看不出来)."""
    return cast("HttpTransport", fake)


def write_bulk(path: Path, rows: list[tuple[str, str]], *, ncbi: bool = True) -> Path:
    """写一份全量文件的假件 (真 gzip, 真表头).

    ``rows`` 是 ``(pmid, doi)``; ``ncbi=True`` 造 ``PMC-ids.csv.gz`` 的 12 列形态,
    否则造 Europe PMC 那份的 3 列形态。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    if ncbi:
        writer.writerow(NCBI_BULK_HEADER)
        for pmid, doi in rows:
            writer.writerow(["", "", "", "", "", "", "", doi, "", pmid, "", ""])
    else:
        writer.writerow(EPMC_BULK_HEADER)
        for pmid, doi in rows:
            writer.writerow([pmid, "", doi])
    path.write_bytes(gzip.compress(buffer.getvalue().encode("utf-8"), mtime=0))
    return path


def pdf_bytes(doi: str) -> bytes:
    """一段带魔数的最小 PDF (内容随 DOI 变, 便于区分)."""
    return PDF_PREFIX + f"doi={doi}\n".encode()
