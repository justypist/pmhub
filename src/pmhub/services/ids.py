"""ID 规范化: 把各站返回的 ID 字符串归一成唯一的规范形式.

纯函数模块, 无 IO, 无网络, 不 import ``pmhub.*`` 的任何模块。

归一的意义在于**同一个标识符在任何来源出现时都是同一个字符串** —— 这是 ID 图谱
能合并的前提。实测 Europe PMC 的 3360 万行 DOI 里绝大多数是
``https://doi.org/...`` 全 URL 形式, 不剥离前缀的话同一个 DOI 会分裂成两个 key。

原则: **只做前缀剥离与大小写归一, 不做字符清洗**。DOI 允许的字符集很宽
(``/`` ``(`` ``)`` ``:`` ``;`` ``<`` ``>``), 激进清洗会破坏合法值。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["Ident", "Scheme", "candidates", "normalize", "parse", "strip_version"]

_DIGITS = re.compile(r"[0-9]+")
_PMCID = re.compile(r"PMC\.?0*([0-9]+)(?:\.([0-9]+))?", re.IGNORECASE)
_MID = re.compile(r"NIHMS0*([0-9]+)", re.IGNORECASE)
_OPENALEX = re.compile(r"W0*([0-9]+)", re.IGNORECASE)
_S2_PREFIX = re.compile(r"S2:", re.IGNORECASE)
_ARXIV_PREFIX = re.compile(r"ARXIV:", re.IGNORECASE)
_ARXIV = re.compile(r"([0-9]{4})\.([0-9]{4,5})(?:[vV][0-9]+)?")
_DOI_RESOLVER = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", re.IGNORECASE)

_ARXIV_SUFFIX_LEN = frozenset({4, 5})


class Scheme(StrEnum):
    """标识符体系. 取值与 ``id_map.scheme`` 列一致."""

    PMID = "pmid"
    PMCID = "pmcid"
    DOI = "doi"
    MID = "mid"
    ARXIV = "arxiv"
    OPENALEX = "openalex"
    S2 = "s2"


@dataclass(frozen=True, slots=True)
class Ident:
    """规范化后的标识符."""

    scheme: Scheme
    value: str


def normalize(scheme: Scheme, raw: str) -> Ident | None:
    """按 scheme 归一 ``raw``. 无法归一返回 ``None``, 不抛异常.

    Args:
        scheme: 目标体系.
        raw: 原始字符串, 可带该体系常见的前缀与大小写变形.

    Returns:
        归一后的 :class:`Ident`, 或 ``None`` 表示 ``raw`` 不是该体系下的合法值.
    """
    text = raw.strip()
    if not text:
        return None
    value = _NORMALIZERS[scheme](text)
    if value is None:
        return None
    return Ident(scheme, value)


def parse(raw: str, *, default: Scheme = Scheme.PMID) -> Ident | None:
    """从任意字符串识别 scheme 并归一.

    识别顺序: ``PMC`` + 数字 -> pmcid, ``NIHMS`` + 数字 -> mid,
    ``10.`` 开头 (或带 doi 解析器前缀) -> doi, ``W`` + 数字 -> openalex,
    ``S2:`` 前缀或纯数字 -> 按 ``default`` 决定, ``NNNN.NNNN[N]`` -> arxiv.
    纯数字有歧义 (``pmid`` 与 S2 corpusId 都是纯数字), 由 ``default`` 决定;
    需要看到全部候选时用 :func:`candidates`.

    Args:
        raw: 原始字符串.
        default: 纯数字输入的归属, 只允许 ``Scheme.PMID`` 或 ``Scheme.S2``.

    Returns:
        归一后的 :class:`Ident`, 无法识别时返回 ``None``.

    Raises:
        ValueError: ``default`` 不是数字型 scheme (调用方的编程错误).
    """
    if default not in _DIGIT_SCHEMES:
        msg = f"default must be pmid or s2, got {default!r}"
        raise ValueError(msg)
    text = raw.strip()
    if not text:
        return None
    if _DIGITS.fullmatch(text):
        return normalize(default, text)
    scheme = _detect(text)
    if scheme is None:
        return None
    return normalize(scheme, text)


def candidates(raw: str) -> tuple[Ident, ...]:
    """返回 ``raw`` 的所有可能解释.

    纯数字既可能是 ``pmid`` 也可能是 S2 corpusId, **不应静默猜测** ——
    有歧义时调用方应当看到全部候选再决定。
    """
    text = raw.strip()
    if not text:
        return ()
    if _DIGITS.fullmatch(text):
        value = text.lstrip("0") or "0"
        return (Ident(Scheme.PMID, value), Ident(Scheme.S2, value))
    recognized = parse(text)
    if recognized is None:
        return ()
    return (recognized,)


def strip_version(pmcid: str) -> tuple[str, int | None]:
    """拆出 PMCID 与版本号: ``'PMC12805672.2'`` -> ``('PMC12805672', 2)``.

    只做结构拆分, 不改大小写 (归一交给 :func:`normalize`).
    """
    text = pmcid.strip()
    match = _PMCID.fullmatch(text)
    if match is None:
        return (text, None)
    version = match.group(2)
    return (f"PMC{match.group(1)}", int(version) if version is not None else None)


def _digits(text: str) -> str | None:
    if not _DIGITS.fullmatch(text):
        return None
    return text.lstrip("0") or "0"


def _pmcid(text: str) -> str | None:
    match = _PMCID.fullmatch(text)
    return None if match is None else f"PMC{match.group(1)}"


def _mid(text: str) -> str | None:
    match = _MID.fullmatch(text)
    return None if match is None else f"NIHMS{match.group(1)}"


def _openalex(text: str) -> str | None:
    match = _OPENALEX.fullmatch(text)
    return None if match is None else f"W{match.group(1)}"


def _arxiv(text: str) -> str | None:
    """新式 arXiv ID: ``YYMM.NNNN[N]``, 可带 ``vN`` 版本后缀 (版本不进规范值)."""
    match = _ARXIV.fullmatch(_ARXIV_PREFIX.sub("", text))
    if match is None or len(match.group(2)) not in _ARXIV_SUFFIX_LEN:
        return None
    return f"{match.group(1)}.{match.group(2)}"


def _doi(text: str) -> str | None:
    """剥掉解析器前缀后小写.

    实现前实测 Europe PMC 全量文件: ``https://doi.org/`` 33,606,854 行,
    ``http://dx.doi.org/`` 1,777 行, 裸 ``10.`` 仅 **1 行**, 另有 32 行是缺前导
    ``1`` 的坏死值 (``0.1007/s004380050950``). 后者不是 DOI, 归一为 ``None``
    而不是猜着修 —— 修数据是 ``ingest/`` 的决策, 不是这里。
    """
    value = _DOI_RESOLVER.sub("", text)
    prefix, sep, suffix = value.partition("/")
    if not sep or not suffix or not prefix.startswith("10."):
        return None
    return f"{prefix}/{suffix}".lower()


_NORMALIZERS: dict[Scheme, Callable[[str], str | None]] = {
    Scheme.PMID: _digits,
    Scheme.PMCID: _pmcid,
    Scheme.DOI: _doi,
    Scheme.MID: _mid,
    Scheme.ARXIV: _arxiv,
    Scheme.OPENALEX: _openalex,
    Scheme.S2: lambda text: _digits(_S2_PREFIX.sub("", text)),
}

_DIGIT_SCHEMES = frozenset({Scheme.PMID, Scheme.S2})


def _detect(text: str) -> Scheme | None:
    """按前缀与形态识别 scheme. 纯数字由调用方按 ``default`` 处理."""
    checks: tuple[tuple[bool, Scheme], ...] = (
        (_PMCID.fullmatch(text) is not None, Scheme.PMCID),
        (_MID.fullmatch(text) is not None, Scheme.MID),
        (_DOI_RESOLVER.match(text) is not None or text.startswith("10."), Scheme.DOI),
        (_OPENALEX.fullmatch(text) is not None, Scheme.OPENALEX),
        (_S2_PREFIX.match(text) is not None, Scheme.S2),
        (_ARXIV.fullmatch(_ARXIV_PREFIX.sub("", text)) is not None, Scheme.ARXIV),
    )
    for matched, scheme in checks:
        if matched:
            return scheme
    return None
