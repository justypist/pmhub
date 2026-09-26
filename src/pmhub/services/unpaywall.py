"""Unpaywall: 按 DOI 查 OA 状态与全文位置.

**只做 REST API, 不做快照** —— 官方已停止生成半年度快照, 明确指向 OpenAlex
("you can get all of the data that is in Unpaywall (and much more) by downloading
the latest snapshot from OpenAlex")。剩下的批量产品是付费 Data Feed。

额度实测: **100,000 calls/day**, 免费无 key, 但**必须带真实邮箱**
(假邮箱 → 422 ``Please use your own email address``)。

⚠️ **location 上的 ``updated`` 字段实测是字面值 ``"deprecated"``**
(Crossref / 数据源迁移遗留), **不能用来做变更检测** —— 所以 :class:`OaLocation`
里干脆没有这个字段。记录顶层的 ``updated`` 是正常时间戳, 但两份时间戳含义不同、
容易用错, 一并丢掉: 变更检测走 OpenAlex 的水位线。

⚠️ **只能做增量富化, 不能做全量建表**: 把 OpenAlex 的 2.2 亿 DOI 全路由一遍,
在 10 万/天下要 2200 天。全量路由走 OpenAlex 快照。

⚠️ ``oa_locations`` 比 OpenAlex 的单一 ``best_oa_location`` 值钱 —— 实测能从
arXiv 兜到绿 OA 副本, 所以全部条目都保留。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pmhub.services.net import FetchError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pmhub.services.net import HttpTransport

logger = logging.getLogger(__name__)

API_BASE = "https://api.unpaywall.org/v2"
ENDPOINT = "unpaywall-api"

_NOT_FOUND_STATUS = 404
_INVALID_EMAIL_STATUS = 422
DAILY_QUOTA = 100_000

__all__ = ["InvalidEmail", "OaLocation", "UnpaywallRecord", "get_by_doi"]


class InvalidEmail(FetchError):  # noqa: N818  (名字表达的是语义而不是异常惯例)
    """源侧判定邮箱不是真实邮箱 (422). 这是配置错误, 不是「没找到」."""


@dataclass(frozen=True, slots=True)
class OaLocation:
    """``oa_locations[]`` 的一条.

    没有 ``updated`` —— 实测该字段**恒为字面值 ``"deprecated"``**, 用不了。
    """

    url_for_pdf: str | None
    url_for_landing_page: str | None
    host_type: str | None
    version: str | None
    license: str | None
    evidence: str | None

    @property
    def is_repository(self) -> bool:
        """是不是机构库 / 仓储版本 (绿 OA 的常见来源)."""
        return self.host_type == "repository"


@dataclass(frozen=True, slots=True)
class UnpaywallRecord:
    """一条 Unpaywall 记录 (只取与全文路由相关的字段)."""

    doi: str
    is_oa: bool
    oa_status: str | None
    best_oa_location: OaLocation | None
    oa_locations: tuple[OaLocation, ...]
    first_oa_location: OaLocation | None
    has_repository_copy: bool
    journal_is_in_doaj: bool
    journal_is_oa: bool
    data_standard: int | None

    @property
    def pdf_url(self) -> str | None:
        """``best_oa_location`` 的 PDF 直链 (可能为 ``None``)."""
        return self.best_oa_location.url_for_pdf if self.best_oa_location else None

    @property
    def repository_pdf_urls(self) -> tuple[str, ...]:
        """全部仓储版 PDF 链接 (去重, 保持源顺序).

        这是 Unpaywall 相对 OpenAlex 的独有价值 —— 出版商直链拿不到时,
        这一串里往往有 arXiv / 机构库的副本。
        """
        seen: dict[str, None] = {}
        for location in self.oa_locations:
            if location.is_repository and location.url_for_pdf:
                seen.setdefault(location.url_for_pdf, None)
        return tuple(seen)


def get_by_doi(
    http: HttpTransport,
    doi: str,
    *,
    email: str,
    endpoint: str = ENDPOINT,
) -> UnpaywallRecord | None:
    """按 DOI 查 OA 记录. 不存在返回 ``None``.

    源侧用 404 表达「这个 DOI 没有记录」, 用 422 表达「邮箱不合格」。
    两者必须区分: 前者是正常结果, 后者是调用方的配置错误。

    Args:
        http: 传输层客户端.
        doi: 已归一的 DOI (不带 ``https://doi.org/`` 前缀).
        email: **真实邮箱**, 源侧会校验. 必填 —— 缺失时抛 ``ValueError``,
            不会发出无邮箱的请求.
        endpoint: 端点名.

    Returns:
        :class:`UnpaywallRecord`, 或 ``None`` 表示该 DOI 无记录.

    Raises:
        ValueError: ``email`` 为空.
        InvalidEmail: 源侧拒绝该邮箱 (422).
        FetchError: 其余网络或服务端错误.
    """
    if not email or "@" not in email:
        msg = "a real email address is required by the Unpaywall API"
        raise ValueError(msg)
    url = f"/{doi}?email={email}"
    try:
        payload = http.get_json(url, endpoint=endpoint)
    except FetchError as exc:
        if exc.status == _NOT_FOUND_STATUS:
            logger.debug("%s: no Unpaywall record", doi)
            return None
        if exc.status == _INVALID_EMAIL_STATUS:
            msg = "Unpaywall rejected the email address (it validates that it is real)"
            raise InvalidEmail(msg, url=url, status=exc.status, body=exc.body) from exc
        raise
    if not isinstance(payload, dict):
        msg = "unpaywall response is not an object"
        raise FetchError(msg, url=url, body=repr(payload)[:256].encode())
    return _record(payload)


def _record(payload: Mapping[str, object]) -> UnpaywallRecord:
    standard = payload.get("data_standard")
    return UnpaywallRecord(
        doi=_text(payload.get("doi")),
        is_oa=payload.get("is_oa") is True,
        oa_status=_text(payload.get("oa_status")) or None,
        best_oa_location=_location(payload.get("best_oa_location")),
        oa_locations=tuple(
            location
            for item in _as_list(payload.get("oa_locations"))
            if (location := _location(item)) is not None
        ),
        first_oa_location=_location(payload.get("first_oa_location")),
        has_repository_copy=payload.get("has_repository_copy") is True,
        journal_is_in_doaj=payload.get("journal_is_in_doaj") is True,
        journal_is_oa=payload.get("journal_is_oa") is True,
        data_standard=standard
        if isinstance(standard, int) and not isinstance(standard, bool)
        else None,
    )


def _location(raw: object) -> OaLocation | None:
    if not isinstance(raw, dict):
        return None
    return OaLocation(
        url_for_pdf=_text(raw.get("url_for_pdf")) or None,
        url_for_landing_page=_text(raw.get("url_for_landing_page")) or None,
        host_type=_text(raw.get("host_type")) or None,
        version=_text(raw.get("version")) or None,
        license=_text(raw.get("license")) or None,
        evidence=_text(raw.get("evidence")) or None,
    )


def _as_list(raw: object) -> list[object]:
    return raw if isinstance(raw, list) else []


def _text(raw: object) -> str:
    return raw if isinstance(raw, str) else ""
