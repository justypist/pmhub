"""BitTorrent 种子解析: bencode 解码 + 从 ``info`` 段取文件列表与 infohash.

纯函数模块, 无 IO, 无状态, 不 import ``pmhub.*`` 的任何模块。

**不做 P2P 传输** —— 本模块只把 ``.torrent`` 字节解成结构化数据 (文件路径、长度、
infohash、magnet URI)。下载内容需要 BT 客户端, 与项目的零依赖约束冲突。

bencode 只有四种类型::

    i42e            整数
    4:spam          字节串
    l4:spami42ee    列表
    d3:bar4:spame   字典

字典的键必须是字节串且按字典序排序 —— 规范如此, 但**解析时不依赖键序**,
因为影子库的种子来源杂, 有非标准实现。解析也**不保留 pieces 字段**:
大型种子里它几十 MB, 而取文件列表用不到。

``info_hash`` = SHA-1(``info`` 段在原始字节里的**完整编码**)。必须用原始切片,
重新编码可能改变键序或长度前缀的写法而得到不同的哈希。
"""

from __future__ import annotations

import hashlib
import logging
import urllib.parse
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "Torrent",
    "TorrentError",
    "TorrentFile",
    "decode",
    "is_bencode_prefix",
    "parse_torrent",
]

# 递归深度上限: 恶意/损坏的输入 (llll… 或 dddd…) 不该把解释器栈打爆
_MAX_DEPTH = 32
# pieces 在大型种子里可达几十 MB, 解析后丢弃
_SKIP_KEYS = frozenset({b"pieces"})


class TorrentError(Exception):
    """种子字节畸形, 无法解析."""


@dataclass(frozen=True, slots=True)
class TorrentFile:
    """种子内的一个文件."""

    path: tuple[str, ...]
    length: int

    @property
    def name(self) -> str:
        """完整路径字符串 (分量用 ``/`` 连接)."""
        return "/".join(self.path)


@dataclass(frozen=True, slots=True)
class Torrent:
    """解析后的种子元数据."""

    name: str
    info_hash: bytes
    files: tuple[TorrentFile, ...]
    total_size: int

    @property
    def btih(self) -> str:
        """40 字符小写十六进制 infohash."""
        return self.info_hash.hex()

    @property
    def magnet(self) -> str:
        """构造 magnet URI.

        tracker 不在 ``info`` 段里 (在顶层 ``announce``), 所以这里不带 ``tr``。
        """
        return f"magnet:?xt=urn:btih:{self.btih}&dn={urllib.parse.quote(self.name)}"


def decode(data: bytes) -> Any:
    """Bencode 解码.

    Args:
        data: 完整的 bencode 字节流.

    Returns:
        基本类型: ``bytes`` / ``int`` / ``list`` / ``dict[bytes, ...]``。
        字典里的 ``pieces`` 已被丢弃 (见模块 docstring)。

    Raises:
        TorrentError: 字节流畸形 (截断、非法前缀、非法整数、深度超限、尾部有多余字节).
    """
    value, offset = _decode(data, 0, 0)
    if offset != len(data):
        msg = f"trailing {len(data) - offset} bytes after top-level value"
        raise TorrentError(msg)
    return value


def is_bencode_prefix(data: bytes) -> bool:
    """快速判断字节流是否像 bencode (用于探测).

    bencode 的首字节只能是 ``i`` / ``l`` / ``d`` 或数字 (字节串的长度前缀)。
    """
    head = data[0:1]
    return head.isdigit() or head in {b"i", b"l", b"d"}


def parse_torrent(data: bytes) -> Torrent:
    """解析 ``.torrent`` 种子.

    单文件模式 (``info.length``) 与多文件模式 (``info.files``) 都支持。
    缺 ``name`` 用空串, 路径分量解码失败用 ``errors="replace"`` (影子库的路径可能
    含非 UTF-8 字节)。

    Args:
        data: 种子原始字节.

    Returns:
        解析后的 :class:`Torrent`, ``files`` 至少一项。

    Raises:
        TorrentError: 不是合法 bencode; 缺 ``info`` 段; 或 ``info`` 里既没有
            ``files`` 也没有 ``length``.
    """
    root = decode(data)
    if not isinstance(root, dict):
        msg = "top-level value is not a dictionary"
        raise TorrentError(msg)
    info = root.get(b"info")
    if not isinstance(info, dict):
        msg = "no info dictionary"
        raise TorrentError(msg)
    files = _files_of(info)
    if not files:
        msg = "info has neither files nor length"
        raise TorrentError(msg)
    # decode 已经证明整份字节合法, 所以 _info_span 必然找得到 info —— 走到下面
    # 那一行只可能是两个遍历器对同一份字节的理解不一致, 属于实现 bug
    span = _info_span(data)
    if span is None:  # pragma: no cover
        msg = "info span not found after a successful decode"
        raise TorrentError(msg)
    start, end = span
    return Torrent(
        name=_name_of(info),
        info_hash=hashlib.sha1(data[start:end]).digest(),  # noqa: S324  (BT 协议规定 SHA-1)
        files=files,
        total_size=sum(entry.length for entry in files),
    )


def _name_of(info: dict[bytes, Any]) -> str:
    """取种子名; 有 ``name.utf-8`` 时优先 (它是 name 的 UTF-8 版本)."""
    return _text(info.get(b"name.utf-8")) or _text(info.get(b"name"))


def _files_of(info: dict[bytes, Any]) -> tuple[TorrentFile, ...]:
    """单文件与多文件两种模式的统一提取."""
    entries = info.get(b"files")
    if isinstance(entries, list):
        found: list[TorrentFile] = []
        for entry in entries:
            if not isinstance(entry, dict):
                logger.debug("skipping non-dict file entry")
                continue
            path = _path_of(entry)
            if not path:
                logger.debug("skipping file entry without path")
                continue
            found.append(TorrentFile(path=path, length=_int(entry.get(b"length"))))
        return tuple(found)
    length = info.get(b"length")
    if isinstance(length, int):
        return (TorrentFile(path=(_name_of(info),), length=length),)
    return ()


def _path_of(entry: dict[bytes, Any]) -> tuple[str, ...]:
    """取文件路径; 优先 UTF-8 分量 (``path.utf-8``), 回退到 ``path``."""
    raw = entry.get(b"path.utf-8") or entry.get(b"path")
    if not isinstance(raw, list):
        return ()
    return tuple(_text(part) for part in raw if isinstance(part, bytes))


def _text(raw: object) -> str:
    """字节串按 UTF-8 解码; 非字节串给空串."""
    if not isinstance(raw, bytes):
        return ""
    return raw.decode("utf-8", errors="replace")


def _int(raw: object) -> int:
    return raw if isinstance(raw, int) else 0


def _info_span(data: bytes) -> tuple[int, int] | None:
    """定位 ``info`` 值在原始字节里的 ``[start, end)``.

    只做结构扫描, 不走 :func:`_decode` —— 要的是**原始切片**, 重新编码 ``info``
    时键序与长度前缀的写法都可能与源不同, infohash 就算错了。

    Args:
        data: 种子原始字节.

    Returns:
        ``info`` 值的起止下标; 找不到或结构不合法返回 ``None``.
    """
    if data[0:1] != b"d":
        return None
    cursor = 1
    while data[cursor : cursor + 1] != b"e":
        key, key_end = _read_string(data, cursor)
        if key is None:
            return None
        value_end = _skip_value(data, key_end, 0)
        if value_end < 0:
            return None
        if key == b"info":
            return (key_end, value_end)
        cursor = value_end
    return None


def _read_string(data: bytes, offset: int) -> tuple[bytes | None, int]:
    """读一个字节串, 返回 (内容, 结束位置); 非法返回 ``(None, -1)``."""
    colon = data.find(b":", offset)
    if colon < 0:
        return (None, -1)
    digits = data[offset:colon]
    if not digits.isdigit():
        return (None, -1)
    end = colon + 1 + int(digits)
    if end > len(data):
        return (None, -1)
    return (data[colon + 1 : end], end)


def _skip_value(data: bytes, offset: int, depth: int) -> int:
    """跳过一段 bencode 值, 返回其结束位置 (深度或长度非法返回 -1)."""
    if depth > _MAX_DEPTH or offset >= len(data):
        return -1
    head = data[offset : offset + 1]
    if head == b"i":
        end = data.find(b"e", offset)
        return end + 1 if end > 0 else -1
    if head in {b"l", b"d"}:
        return _skip_container(data, offset, depth, pairs=head == b"d")
    _, end = _read_string(data, offset)
    return end


def _skip_container(data: bytes, offset: int, depth: int, *, pairs: bool) -> int:
    """跳过列表 (每项一段) 或字典 (每项键值两段)."""
    cursor = offset + 1
    while data[cursor : cursor + 1] != b"e":
        for _ in range(2 if pairs else 1):
            cursor = _skip_value(data, cursor, depth + 1)
            if cursor < 0:
                return -1
    return cursor + 1


def _decode(data: bytes, offset: int, depth: int) -> tuple[Any, int]:
    """解一段值, 返回 (值, 结束位置)."""
    if depth > _MAX_DEPTH:
        msg = f"nesting deeper than {_MAX_DEPTH}"
        raise TorrentError(msg)
    if offset >= len(data):
        msg = "unexpected end of data"
        raise TorrentError(msg)
    head = data[offset : offset + 1]
    if head == b"i":
        return _decode_int(data, offset)
    if head == b"l":
        return _decode_list(data, offset, depth)
    if head == b"d":
        return _decode_dict(data, offset, depth)
    return _decode_string(data, offset)


def _decode_int(data: bytes, offset: int) -> tuple[int, int]:
    end = data.find(b"e", offset)
    if end < 0:
        msg = "unterminated integer"
        raise TorrentError(msg)
    digits = data[offset + 1 : end]
    if not _valid_int(digits):
        msg = f"malformed integer {digits!r}"
        raise TorrentError(msg)
    return (int(digits), end + 1)


def _valid_int(digits: bytes) -> bool:
    """允许负数, 但禁止 ``-0`` / 前导零 / 空串 (规范要求)."""
    if not digits:
        return False
    negative = digits.startswith(b"-")
    body = digits[1:] if negative else digits
    if not body.isdigit():
        return False
    return not body.startswith(b"0") or (body == b"0" and not negative)


def _decode_string(data: bytes, offset: int) -> tuple[bytes, int]:
    value, end = _read_string(data, offset)
    if value is None:
        msg = "malformed string length"
        raise TorrentError(msg)
    return (value, end)


def _decode_list(data: bytes, offset: int, depth: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    cursor = offset + 1
    while data[cursor : cursor + 1] != b"e":
        if cursor >= len(data):
            msg = "unterminated list"
            raise TorrentError(msg)
        value, cursor = _decode(data, cursor, depth + 1)
        items.append(value)
    return (items, cursor + 1)


def _decode_dict(data: bytes, offset: int, depth: int) -> tuple[dict[bytes, Any], int]:
    out: dict[bytes, Any] = {}
    cursor = offset + 1
    while data[cursor : cursor + 1] != b"e":
        if cursor >= len(data):
            msg = "unterminated dictionary"
            raise TorrentError(msg)
        key, cursor = _decode(data, cursor, depth + 1)
        if not isinstance(key, bytes):
            msg = f"dictionary key is not a byte string: {type(key).__name__}"
            raise TorrentError(msg)
        if key in _SKIP_KEYS:
            cursor = _skip_value(data, cursor, depth + 1)
            if cursor < 0:
                msg = f"malformed value for skipped key {key!r}"
                raise TorrentError(msg)
            continue
        out[key], cursor = _decode(data, cursor, depth + 1)
    return (out, cursor + 1)
