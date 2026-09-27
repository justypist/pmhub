"""ingest 层测试用的假件: 假 transport 与造记录的辅助函数.

``services/`` 有它自己的 ``tests/services/_server.py``; 那里是**真 HTTP 服务端**,
用来测传输层行为 (并发上限 / 限速 / Range)。ingest 层不关心这些 —— 它只需要一个
按 URL 给固定答案的假 transport, 所以这里是纯打桩, 不打网络。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from pmhub.services.ncbi_api import IdConvRecord
from pmhub.services.net import HeadInfo, NotFound
from pmhub.services.scihub_pdf import pdf_url

if TYPE_CHECKING:
    from pathlib import Path

    from pmhub.services.net import HttpTransport

PDF_PREFIX = b"%PDF-1.5\r%\xe2\xe3\xcf\xd3\r\n"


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
        """把注册的字节写到 dest."""
        self.streams.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.pdfs[url])
        return dest

    def get_json(self, url: str, *, endpoint: str) -> Any:  # noqa: ARG002
        """按 URL 给预置的 JSON; 没登记就回 ``json_default``."""
        return self.json.get(url, self.json_default)


def as_transport(fake: FakeTransport) -> HttpTransport:
    """把假实现交给 service (结构性接口, 类型检查器看不出来)."""
    return cast("HttpTransport", fake)


def conv_record(pmid: str, *, doi: str | None = None) -> IdConvRecord:
    """造一条 ``IdConvRecord``.

    ``doi=None`` 就是「源侧说这条没有 DOI」—— 与「找不到这条记录」不同,
    后者要造 ``error`` 非空的记录。
    """
    return IdConvRecord(
        requested_id=pmid,
        pmid=pmid,
        pmcid=None,
        doi=doi,
        mid=None,
        versions=(),
        error=None,
    )


def missing_record(pmid: str) -> IdConvRecord:
    """造一条「源侧找不到这个 ID」的记录."""
    return IdConvRecord(
        requested_id=pmid,
        pmid=pmid,
        pmcid=None,
        doi=None,
        mid=None,
        versions=(),
        error="Identifier not found in PMC",
    )


def default_record(pmid: str) -> IdConvRecord:
    """造一条「有 DOI」的记录 (DOI 由 PMID 推出, 便于断言)."""
    return conv_record(pmid, doi=f"10.5555/{pmid}")


def pdf_bytes(doi: str) -> bytes:
    """一段带魔数的最小 PDF (内容随 DOI 变, 便于区分)."""
    return PDF_PREFIX + f"doi={doi}\n".encode()
