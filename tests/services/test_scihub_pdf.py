"""Sci-Hub PDF service 的测试.

离线: 路径/梯子是纯函数直接测; 探测与下载用本地 HTTP 服务端 (`_server.py`) 打真
连接; 错误路径用只实现 ``head`` / ``stream_to`` 的假客户端注入, 因为本地服务端的
``do_HEAD`` 不支持故障注入。
"""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING, cast

import pytest

from pmhub.services.net import (
    ENDPOINTS,
    Endpoint,
    FetchError,
    HeadInfo,
    HttpClient,
    NotFound,
    RateLimited,
    TransientError,
)
from pmhub.services.scihub_pdf import (
    ENDPOINT,
    MAX_PDF_BYTES,
    PdfRef,
    doi_variants,
    fetch,
    fetch_by_doi,
    is_pdf,
    pdf_path,
    pdf_url,
    probe,
    probe_doi,
)

if TYPE_CHECKING:
    from pathlib import Path

    from tests.services._server import LocalServer, Routes

    from pmhub.services.net import HttpTransport

PDF_BYTES = (
    b"%PDF-1.5\r%\xe2\xe3\xcf\xd3\r\n1 0 obj\r\n<< /Type /Catalog >>\r\nendobj\r\ntrailer\r\n"
)
NOT_FOUND_BYTES = b"<html><head><title>404 Not Found</title></head></html>"

NATURE = "10.1038/nature12373"
SLASH = "10.1093/nar/gkaa1234"
PARENS = "10.1016/S0140-6736(20)30183-5"
UPPER = "10.1128/AAC.44.8.2143-2148.2000"


def make_client(server: LocalServer, *, retries: int = 0) -> HttpClient:
    """构造一个指向本地服务端的客户端."""
    return HttpClient(
        {ENDPOINT: Endpoint(ENDPOINT, server.base_url, max_in_flight=2, retries=retries)}
    )


class FakeHttp:
    """假客户端: 按 URL 给预置的 ``HeadInfo``, 记录请求过的 URL."""

    def __init__(self, info: dict[str, HeadInfo | Exception]) -> None:
        """绑定 URL 到响应或异常."""
        self.info = info
        self.urls: list[str] = []
        self.streamed: list[tuple[str, Path, bool]] = []
        self.body = PDF_BYTES

    def head(self, url: str, *, endpoint: str) -> HeadInfo:  # noqa: ARG002
        """返回预置响应; 预置的是异常就抛."""
        self.urls.append(url)
        landed = self.info.get(url, HeadInfo(url=url, exists=False))
        if isinstance(landed, Exception):
            raise landed
        return landed

    def stream_to(self, url: str, dest: Path, *, endpoint: str, resume: bool = True) -> Path:  # noqa: ARG002
        """把预置字节写到 dest, 并记录 resume 取值."""
        self.streamed.append((url, dest, resume))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.body)
        return dest


def as_transport(fake: FakeHttp) -> HttpTransport:
    """把只实现 head / stream_to 的假实现交给 service.

    传输层是结构性接口, 假实现不必满足全部方法 —— 但类型检查器看不出这一点。
    """
    return cast("HttpTransport", fake)


def head_ok(url: str, size: int = len(PDF_BYTES)) -> HeadInfo:
    """一个「存在且是 PDF」的探测结果."""
    return HeadInfo(url=url, exists=True, size=size, content_type="application/pdf")


def not_found(url: str) -> NotFound:
    """404 异常 (存储主机用它表达「没有这篇」)."""
    return NotFound("not found", url=url, status=404)


class LadderHttp(FakeHttp):
    """``stream_to`` 只对指定 URL 回 404, 其余照常写盘 (模拟大小写梯子)."""

    def __init__(self, info: dict[str, HeadInfo | Exception], missing: set[str]) -> None:
        """``missing`` 里的 URL GET 回 404, 其余写下 ``body``."""
        super().__init__(info)
        self.missing = missing
        self.soft = False

    def stream_to(self, url: str, dest: Path, *, endpoint: str, resume: bool = True) -> Path:
        """``missing`` 里的 URL 404; ``soft`` 为真时回 501 (源侧的固定答复)."""
        if url in self.missing:
            self.streamed.append((url, dest, resume))
            if self.soft:
                msg = "fixed server answer"
                raise FetchError(msg, url=url, status=501)
            raise not_found(url)
        return super().stream_to(url, dest, endpoint=endpoint, resume=resume)


def encoded(doi: str) -> str:
    """测试里独立复现一遍编码规则, 不复用被测函数."""
    prefix, _, suffix = doi.partition("/")
    return f"{prefix}/{urllib.parse.quote(urllib.parse.quote(suffix, safe=''), safe='')}"


class TestPdfPath:
    """路径编码 —— 大小写敏感与双重编码是实测出来的硬规则."""

    @pytest.mark.parametrize(
        ("doi", "expected"),
        [
            (NATURE, "10.1038/nature12373"),
            (SLASH, "10.1093/nar%252Fgkaa1234"),
            (PARENS, "10.1016/S0140-6736%252820%252930183-5"),
            (UPPER, "10.1128/AAC.44.8.2143-2148.2000"),
        ],
    )
    def test_matches_real_server_paths(self, doi: str, expected: str) -> None:
        """四个形态都对上实测的存储主机路径."""
        assert pdf_path(doi) == expected

    def test_prefix_keeps_case_and_is_not_encoded(self) -> None:
        """prefix 原样保留: 不改大小写, 也不编码."""
        assert pdf_path("10.1016/x").startswith("10.1016/")

    def test_path_is_not_quoted_twice(self) -> None:
        """拼好的路径里不能再出现 %25 之外的二次转义."""
        path = pdf_path(PARENS)
        assert "%2525" not in path
        assert "%25" in path

    def test_strips_whitespace(self) -> None:
        """前后空白先剥掉."""
        assert pdf_path(f"  {NATURE}  ") == "10.1038/nature12373"

    def test_without_slash_encodes_whole(self) -> None:
        """没有斜杠的畸形输入走整体编码, 不抛异常."""
        assert pdf_path("10.1038") == "10.1038"

    def test_url_appends_suffix(self) -> None:
        """默认是**路径**形态 —— origin 由端点提供, 写成绝对 URL 会绕过端点策略."""
        assert pdf_url(NATURE) == "/pdf/10.1038/nature12373.pdf"

    def test_url_with_explicit_host(self) -> None:
        """显式给 host 时才出绝对 URL."""
        assert (
            pdf_url(NATURE, host="https://x.test") == "https://x.test/pdf/10.1038/nature12373.pdf"
        )

    def test_path_is_not_double_encoded_by_url(self) -> None:
        """经 pdf_url 之后百分号没有再次翻倍."""
        assert "%252525" not in pdf_url(PARENS)


class TestDoiVariants:
    """大小写梯子: 原样 -> 全小写 -> 全大写, 去重保序.

    去重意味着**含大写的 DOI 通常只有两级** (``upper()`` 就是它自己), 全小写的
    DOI 通常也有两级 (``upper()`` 与它不同)。实测平均 1.23 次请求 / DOI。
    """

    def test_mixed_case_doi_yields_verbatim_then_lower(self) -> None:
        """含大写的 DOI: 原样 + 全小写 (第三级与第一级重复被去掉)."""
        assert doi_variants(UPPER) == (UPPER, UPPER.lower())

    def test_lowercase_doi_yields_verbatim_then_upper(self) -> None:
        """全小写的 DOI: 原样 + 全大写."""
        assert doi_variants(SLASH) == (SLASH, SLASH.upper())

    def test_case_free_doi_collapses_to_one(self) -> None:
        """完全没有字母的 DOI 只产出一个, 不会多打请求."""
        assert doi_variants("10.1234/5678") == ("10.1234/5678",)

    def test_dedupes_and_keeps_order(self) -> None:
        """去重且保序, 原样永远是第一级."""
        assert doi_variants(NATURE)[0] == NATURE

    def test_covering_both_extremes(self) -> None:
        """梯子必须同时覆盖全小写与全大写 (实测两级各能救回一批)."""
        variants = doi_variants(UPPER)
        assert UPPER.lower() in variants
        assert UPPER.upper() in variants

    def test_strips_whitespace(self) -> None:
        """前后空白先剥掉."""
        assert doi_variants(f" {SLASH} ")[0] == SLASH


class TestIsPdf:
    """魔数判定."""

    @pytest.mark.parametrize("version", [b"%PDF-1.3", b"%PDF-1.4", b"%PDF-1.5", b"%PDF-2.0"])
    def test_accepts_real_versions(self, version: bytes) -> None:
        """实测出现的版本号都认."""
        assert is_pdf(version + b"\r\n...")

    def test_rejects_html(self) -> None:
        """404 页不是 PDF."""
        assert not is_pdf(b"<html>")

    def test_rejects_empty(self) -> None:
        """空 body 不是 PDF."""
        assert not is_pdf(b"")


class TestProbeOffline:
    """探测的错误路径 —— 用假客户端, 因为本地服务端的 HEAD 不支持故障注入."""

    def test_hit_returns_ref(self) -> None:
        """200 + application/pdf 返回 PdfRef."""
        fake = FakeHttp({pdf_url(NATURE): head_ok(pdf_url(NATURE), 1234)})
        ref = probe(as_transport(fake), NATURE)
        assert ref == PdfRef(doi=NATURE, url=pdf_url(NATURE), size=1234, variant=0)

    def test_missing_returns_none(self) -> None:
        """404 返回 None."""
        fake = FakeHttp({pdf_url(NATURE): not_found(pdf_url(NATURE))})
        assert probe(as_transport(fake), NATURE) is None

    def test_exists_false_returns_none(self) -> None:
        """服务端说 exists=False 也返回 None."""
        fake = FakeHttp({pdf_url(NATURE): HeadInfo(url=pdf_url(NATURE), exists=False)})
        assert probe(as_transport(fake), NATURE) is None

    def test_html_content_type_is_treated_as_absent(self) -> None:
        """200 但回 HTML 不算命中 (CDN 中间层会回错的类型)."""
        fake = FakeHttp(
            {
                pdf_url(NATURE): HeadInfo(
                    url=pdf_url(NATURE), exists=True, size=548, content_type="text/html"
                )
            }
        )
        assert probe(as_transport(fake), NATURE) is None

    def test_missing_content_type_is_accepted(self) -> None:
        """没有 Content-Type 时不因此判负 (魔数才是硬证据)."""
        fake = FakeHttp({pdf_url(NATURE): HeadInfo(url=pdf_url(NATURE), exists=True, size=10)})
        assert probe(as_transport(fake), NATURE) is not None

    @pytest.mark.parametrize("status", [500, 501, 505, 507])
    def test_fixed_server_answers_mean_absent(self, status: int) -> None:
        """源侧的固定答复 (实测经 Cloudflare 会变成这几个) 等同于「没有」."""
        fake = FakeHttp({pdf_url(NATURE): FetchError("fixed", url=pdf_url(NATURE), status=status)})
        assert probe(as_transport(fake), NATURE) is None

    @pytest.mark.parametrize("error", [403, 429, 502, 504])
    def test_hard_errors_are_not_swallowed(self, error: int) -> None:
        """403 / 429 / 502 是「没问到」而不是「没有」, 必须抛."""
        exc = (
            RateLimited("slow down", url=pdf_url(NATURE), status=error)
            if error == 429
            else FetchError("nope", url=pdf_url(NATURE), status=error)
        )
        with pytest.raises(FetchError):
            probe(as_transport(FakeHttp({pdf_url(NATURE): exc})), NATURE)

    def test_network_error_is_not_swallowed(self) -> None:
        """连接失败也必须抛."""
        exc = TransientError("connection failed", url=pdf_url(NATURE))
        with pytest.raises(TransientError):
            probe(as_transport(FakeHttp({pdf_url(NATURE): exc})), NATURE)

    def test_error_without_status_is_not_swallowed(self) -> None:
        """没有 status 的错误按硬错误处理."""
        exc = FetchError("no status", url=pdf_url(NATURE))
        with pytest.raises(FetchError):
            probe(as_transport(FakeHttp({pdf_url(NATURE): exc})), NATURE)


class TestProbeLadder:
    """大小写梯子.

    实测: 747 个 DOI 上第 1 级净赚 51 个。所以「全小写能下、原样不能」是真实情形,
    不是边角情况。
    """

    def test_falls_to_lower_when_verbatim_misses(self) -> None:
        """原样 404 时试全小写."""
        lower = pdf_url(UPPER.lower())
        fake = FakeHttp({pdf_url(UPPER): not_found(pdf_url(UPPER)), lower: head_ok(lower)})
        ref = probe_doi(as_transport(fake), UPPER)
        assert ref is not None
        assert ref.variant == 1
        assert ref.doi == UPPER
        assert fake.urls == [pdf_url(UPPER), lower]

    def test_falls_to_upper_as_last_rung(self) -> None:
        """前两级都 404 时才试全大写."""
        doi = "10.1128/aac.Mixed"
        upper = pdf_url(doi.upper())
        fake = FakeHttp(
            {
                pdf_url(doi): not_found(pdf_url(doi)),
                pdf_url(doi.lower()): not_found(pdf_url(doi.lower())),
                upper: head_ok(upper),
            }
        )
        ref = probe_doi(as_transport(fake), doi)
        assert ref is not None
        assert ref.variant == 2

    def test_single_rung_doi_makes_one_request(self) -> None:
        """大小写不敏感的 DOI 只打一次请求 (梯子退化成一级)."""
        doi = "10.1234/5678"
        fake = FakeHttp({pdf_url(doi): not_found(pdf_url(doi))})
        assert probe_doi(as_transport(fake), doi) is None
        assert len(fake.urls) == 1

    def test_hard_error_stops_the_ladder(self) -> None:
        """硬错误立刻停, 不继续试下一级 (换个大小写也一样被挡)."""
        fake = FakeHttp({pdf_url(UPPER): FetchError("blocked", url=pdf_url(UPPER), status=403)})
        with pytest.raises(FetchError):
            probe_doi(as_transport(fake), UPPER)
        assert len(fake.urls) == 1

    def test_all_rungs_miss_returns_none(self) -> None:
        """梯子逐级试遍后返回 None."""
        variants = doi_variants(UPPER)
        fake = FakeHttp({pdf_url(c): not_found(pdf_url(c)) for c in variants})
        assert probe_doi(as_transport(fake), UPPER) is None
        assert len(fake.urls) == len(variants)


class TestProbeLive:
    """打真连接的探测 (本地服务端)."""

    def test_hit(self, routes: Routes, local_server: LocalServer) -> None:
        """命中时拿到正确的大小与路径 (origin 由端点补, 所以是相对路径)."""
        routes.add(f"/pdf/{encoded(NATURE)}.pdf", PDF_BYTES)
        ref = probe(make_client(local_server), NATURE)
        assert ref is not None
        assert ref.url == f"/pdf/{encoded(NATURE)}.pdf"
        assert ref.size == len(PDF_BYTES)
        assert ref.variant == 0

    def test_miss(self, local_server: LocalServer) -> None:
        """未命中返回 None."""
        assert probe(make_client(local_server), NATURE) is None

    def test_encoded_path_reaches_server(self, routes: Routes, local_server: LocalServer) -> None:
        """含括号与大写的 DOI 用双重编码后的路径真的打到了服务端."""
        path = f"/pdf/{encoded(PARENS)}.pdf"
        routes.add(path, PDF_BYTES)
        ref = probe(make_client(local_server), PARENS)
        assert ref is not None
        assert local_server.tracker.count(path) == 1

    def test_endpoint_carries_browser_ua(self) -> None:
        """端点必须带浏览器 UA (没有它存储主机一律 403)."""
        endpoint = ENDPOINTS[ENDPOINT]
        assert endpoint.headers.get("User-Agent", "").startswith("Mozilla/")
        assert endpoint.rate is None
        assert endpoint.max_in_flight == 32


class TestFetchByDoi:
    """一遍遍历的入口: GET 试原样那一级, 落空才 HEAD 补另外两级."""

    def test_first_rung_hits_with_one_get(self, tmp_path: Path) -> None:
        """⭐ 原样那一级命中时**一个请求就够** —— 没有多余的 HEAD."""
        fake = FakeHttp({})
        ref = fetch_by_doi(as_transport(fake), NATURE, tmp_path / "x.pdf")
        assert ref is not None
        assert ref.variant == 0
        assert len(fake.streamed) == 1
        assert fake.urls == []

    def test_missing_returns_none(self, tmp_path: Path) -> None:
        """源侧没有这篇时返回 None."""
        fake = LadderHttp({}, {pdf_url(NATURE), pdf_url(NATURE.lower())})
        assert fetch_by_doi(as_transport(fake), NATURE, tmp_path / "x.pdf") is None

    def test_non_pdf_body_is_treated_as_absent(self, tmp_path: Path) -> None:
        """200 但 body 是 HTML → 当「没有」, 不是硬错误 (与 probe 判据一致)."""
        fake = LadderHttp({}, {pdf_url(NATURE)})
        fake.body = b"<html>not a pdf</html>"
        assert fetch_by_doi(as_transport(fake), NATURE, tmp_path / "x.pdf") is None

    def test_non_pdf_on_a_head_confirmed_rung_is_treated_as_absent(self, tmp_path: Path) -> None:
        """⭐ HEAD 说「有 PDF」的那一级, GET 回来是 HTML 也只当「没有」.

        实测有些 DOI 在某个大小写变体上就是这样的两面派: HEAD 回 200 +
        ``application/pdf``, GET 却回落成 HTML 错误页。这一级若不复核, ``NotAPdf``
        会冒到 ``fetch_all``, 单篇的脏答复把整批 70 万条带崩。
        """
        lower = pdf_url(UPPER.lower())
        fake = LadderHttp({lower: head_ok(lower)}, {pdf_url(UPPER)})
        fake.body = b"<html>not a pdf</html>"
        assert fetch_by_doi(as_transport(fake), UPPER, tmp_path / "x.pdf") is None

    def test_falls_back_to_head_for_other_casing(self, tmp_path: Path) -> None:
        """原样级 GET 落空后, 用 HEAD 试小写那一级, 命中再 GET.

        ⭐ 这一级**只 GET 一次** (原样级), 另外两级都是 HEAD —— 三级都 GET 的话
        落空的那批要下 1.41 个完整 PDF。
        """
        lower = pdf_url(UPPER.lower())
        fake = LadderHttp({lower: head_ok(lower)}, {pdf_url(UPPER)})
        ref = fetch_by_doi(as_transport(fake), UPPER, tmp_path / "x.pdf")
        assert ref is not None
        assert ref.variant == 1
        assert fake.urls == [lower]
        assert [url for url, _dest, _resume in fake.streamed] == [pdf_url(UPPER), lower]

    def test_all_rungs_miss_returns_none(self, tmp_path: Path) -> None:
        """梯子全落空 → None; 只 GET 一次 (原样级), 其余是 HEAD.

        ``UPPER`` 已经全大写, 所以梯子只有两级 (原样 / 小写), 第三级去重掉了。
        """
        fake = LadderHttp({}, {pdf_url(UPPER)})
        assert fetch_by_doi(as_transport(fake), UPPER, tmp_path / "x.pdf") is None
        assert fake.urls == [pdf_url(UPPER.lower())]
        assert len(fake.streamed) == 1

    def test_single_rung_makes_one_get_only(self, tmp_path: Path) -> None:
        """大小写无变化的 DOI 只有一级, 落空就结束 (一次 GET, 零 HEAD)."""
        doi = "10.1234/5678"
        fake = LadderHttp({}, {pdf_url(doi)})
        assert fetch_by_doi(as_transport(fake), doi, tmp_path / "x.pdf") is None
        assert fake.urls == []
        assert len(fake.streamed) == 1

    def test_soft_server_error_is_treated_as_absent(self, tmp_path: Path) -> None:
        """源侧用 501 这类固定答复表达「没有」时, 不抛异常 (与 probe 同一判据)."""
        fake = LadderHttp({}, {pdf_url(NATURE)})
        fake.soft = True
        assert fetch_by_doi(as_transport(fake), NATURE, tmp_path / "x.pdf") is None

    def test_hard_error_stops_the_ladder(self, tmp_path: Path) -> None:
        """硬错误立刻停, 不继续试下一级 (换个大小写也一样被挡)."""

        class Blocked(FakeHttp):
            def stream_to(
                self,
                url: str,
                dest: Path,
                *,
                endpoint: str,  # noqa: ARG002
                resume: bool = True,
            ) -> Path:
                self.streamed.append((url, dest, resume))
                msg = "blocked"
                raise FetchError(msg, url=url, status=403)

        fake = Blocked({})
        with pytest.raises(FetchError):
            fetch_by_doi(as_transport(fake), UPPER, tmp_path / "x.pdf")
        assert len(fake.streamed) == 1

    def test_stale_non_pdf_at_dest_is_rejected(self, tmp_path: Path) -> None:
        """目标位置已有非 PDF 文件时不能当成功 —— 否则脏文件会被永久认成命中."""
        dest = tmp_path / "x.pdf"
        dest.write_bytes(b"<html>stale junk</html>")
        fake = LadderHttp({}, {pdf_url(NATURE), pdf_url(NATURE.lower())})
        assert fetch_by_doi(as_transport(fake), NATURE, dest) is None


class TestFetch:
    """下载落盘与校验."""

    def test_streams_with_resume_disabled(
        self, routes: Routes, local_server: LocalServer, tmp_path: Path
    ) -> None:
        """必须 resume=False —— 存储主机声明支持 Range 但实际回 200 全量."""
        path = f"/pdf/{encoded(NATURE)}.pdf"
        routes.add(path, PDF_BYTES)
        client = make_client(local_server)
        ref = probe(client, NATURE)
        assert ref is not None
        dest = tmp_path / "x.pdf"
        fetch(client, ref, dest)
        assert dest.read_bytes() == PDF_BYTES
        gets = [e for e in local_server.tracker.entries if e.path == path and e.method == "GET"]
        assert gets
        assert all(entry.range_header is None for entry in gets)

    def test_rejects_non_pdf_and_deletes(self, tmp_path: Path) -> None:
        """回落的是 HTML 页时删掉文件并抛错 (魔数是硬证据)."""
        fake = FakeHttp({pdf_url(NATURE): head_ok(pdf_url(NATURE))})
        fake.body = NOT_FOUND_BYTES
        ref = probe(as_transport(fake), NATURE)
        assert ref is not None
        dest = tmp_path / "x.pdf"
        with pytest.raises(FetchError, match="not a PDF"):
            fetch(as_transport(fake), ref, dest)
        assert not dest.exists()

    def test_rejects_oversized(self, tmp_path: Path) -> None:
        """超过上限的文件删掉并抛错."""
        fake = FakeHttp({pdf_url(NATURE): head_ok(pdf_url(NATURE), 5)})
        fake.body = b"%PDF-1.5" + b"x" * 100
        ref = probe(as_transport(fake), NATURE)
        assert ref is not None
        dest = tmp_path / "x.pdf"
        with pytest.raises(FetchError):
            fetch(as_transport(fake), ref, dest, max_bytes=10)
        assert not dest.exists()

    def test_rejects_empty_file(self, tmp_path: Path) -> None:
        """空文件不算下载成功."""
        fake = FakeHttp({pdf_url(NATURE): head_ok(pdf_url(NATURE), 0)})
        fake.body = b""
        ref = probe(as_transport(fake), NATURE)
        assert ref is not None
        dest = tmp_path / "x.pdf"
        with pytest.raises(FetchError):
            fetch(as_transport(fake), ref, dest)
        assert not dest.exists()

    def test_existing_complete_file_is_skipped(self, tmp_path: Path) -> None:
        """已存在且大小一致时直接返回, 不再打请求 (断点续跑的常态)."""
        fake = FakeHttp({pdf_url(NATURE): head_ok(pdf_url(NATURE), len(PDF_BYTES))})
        ref = probe(as_transport(fake), NATURE)
        assert ref is not None
        dest = tmp_path / "x.pdf"
        dest.write_bytes(PDF_BYTES)
        fetch(as_transport(fake), ref, dest)
        assert fake.streamed == []

    def test_existing_truncated_file_is_redownloaded(self, tmp_path: Path) -> None:
        """大小不一致时重下."""
        fake = FakeHttp({pdf_url(NATURE): head_ok(pdf_url(NATURE), len(PDF_BYTES))})
        ref = probe(as_transport(fake), NATURE)
        assert ref is not None
        dest = tmp_path / "x.pdf"
        dest.write_bytes(b"%PDF")
        fetch(as_transport(fake), ref, dest)
        assert len(fake.streamed) == 1
        assert dest.read_bytes() == PDF_BYTES

    def test_existing_empty_file_is_redownloaded(self, tmp_path: Path) -> None:
        """0 字节的残留文件重下."""
        fake = FakeHttp({pdf_url(NATURE): head_ok(pdf_url(NATURE), len(PDF_BYTES))})
        ref = probe(as_transport(fake), NATURE)
        assert ref is not None
        dest = tmp_path / "x.pdf"
        dest.write_bytes(b"")
        fetch(as_transport(fake), ref, dest)
        assert dest.read_bytes() == PDF_BYTES

    def test_unknown_size_accepts_any_nonempty(self, tmp_path: Path) -> None:
        """源侧没给 Content-Length 时, 非空即算完整."""
        fake = FakeHttp({pdf_url(NATURE): HeadInfo(url=pdf_url(NATURE), exists=True, size=None)})
        ref = probe(as_transport(fake), NATURE)
        assert ref is not None
        dest = tmp_path / "x.pdf"
        dest.write_bytes(PDF_BYTES)
        fetch(as_transport(fake), ref, dest)
        assert fake.streamed == []

    def test_creates_parent_dirs(self, tmp_path: Path) -> None:
        """父目录不存在时建出来."""
        fake = FakeHttp({pdf_url(NATURE): head_ok(pdf_url(NATURE))})
        ref = probe(as_transport(fake), NATURE)
        assert ref is not None
        dest = tmp_path / "a" / "b" / "x.pdf"
        fetch(as_transport(fake), ref, dest)
        assert dest.exists()
        assert fake.streamed[0][2] is False

    def test_size_mb(self) -> None:
        """体积换算 (源侧没给时为 0)."""
        assert PdfRef(doi=NATURE, url="u", size=2_000_000, variant=0).size_mb == 2.0
        assert PdfRef(doi=NATURE, url="u", size=None, variant=0).size_mb == 0.0

    def test_max_pdf_bytes_is_generous(self) -> None:
        """上限必须远大于 p95 (实测 12 MB) 与最大值 (51 MB), 否则会砍正常文章."""
        assert MAX_PDF_BYTES >= 51 * 1024 * 1024
