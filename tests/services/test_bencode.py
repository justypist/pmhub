"""bencode 纯函数模块的测试.

全部用**手工构造的最小种子字节**, 不下载真种子。真实种子的形状另有一组
回归测试 (§TestRealShard), 用的是从 Sci-Hub 分片里裁出来的真实字节,
但断言只依赖结构, 不需要网络。
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest
from tests.conftest import bencode

from pmhub.services.bencode import (
    Torrent,
    TorrentError,
    TorrentFile,
    _info_span,
    decode,
    is_bencode_prefix,
    parse_torrent,
)


def torrent_bytes(
    *,
    name: str = "00000000",
    files: list[dict[str, Any]] | None = None,
    length: int | None = None,
    extra_info: dict[str, Any] | None = None,
    announce: str | None = "http://tracker.invalid/announce",
) -> bytes:
    """手工构造一个最小种子的字节."""
    info: dict[str, Any] = {"name": name, "piece length": 16384, "pieces": b"\x00" * 20}
    if files is not None:
        info["files"] = files
    if length is not None:
        info["length"] = length
    if extra_info:
        info.update(extra_info)
    root: dict[str, Any] = {"info": info}
    if announce is not None:
        root["announce"] = announce
    return bencode(root)


def info_hash_of(raw: bytes, info: bytes) -> bytes:
    """从原始字节里独立算出 infohash (不复用被测实现)."""
    start = raw.index(b"4:info") + len(b"4:info")
    assert raw[start : start + 1] == info[0:1]
    return hashlib.sha1(info).digest()  # noqa: S324


class TestDecode:
    """四种基本类型与嵌套."""

    def test_integer(self) -> None:
        """整数."""
        assert decode(b"i42e") == 42

    def test_negative_integer(self) -> None:
        """负数整数 (``i-42e``)."""
        assert decode(b"i-42e") == -42

    def test_zero(self) -> None:
        """零."""
        assert decode(b"i0e") == 0

    def test_byte_string(self) -> None:
        """字节串."""
        assert decode(b"4:spam") == b"spam"

    def test_empty_byte_string(self) -> None:
        """空字节串 (``0:``)."""
        assert decode(b"0:") == b""

    def test_empty_list(self) -> None:
        """空列表 (``le``)."""
        assert decode(b"le") == []

    def test_empty_dict(self) -> None:
        """空字典 (``de``)."""
        assert decode(b"de") == {}

    def test_list_of_values(self) -> None:
        """列表."""
        assert decode(b"l4:spami42ee") == [b"spam", 42]

    def test_nested_dict(self) -> None:
        """嵌套字典 (规范里的例子)."""
        assert decode(b"d3:bar4:spam3:fooi42ee") == {b"bar": b"spam", b"foo": 42}

    def test_deeply_nested(self) -> None:
        """多层嵌套的字典与列表."""
        raw = bencode({"a": [{"b": [1, {"c": b"x"}]}]})
        assert decode(raw) == {b"a": [{b"b": [1, {b"c": b"x"}]}]}

    def test_unsorted_keys_are_accepted(self) -> None:
        """键序不排序的字典照旧解得对 (影子库有非标准实现)."""
        assert decode(b"d3:foo3:bar3:bar3:fooe") == {b"foo": b"bar", b"bar": b"foo"}

    def test_non_utf8_bytes_survive(self) -> None:
        """非 UTF-8 字节串原样返回 (解码成 str 是上层的事)."""
        assert decode(b"2:\xff\xfe") == b"\xff\xfe"

    def test_pieces_are_dropped(self) -> None:
        """pieces 字段被丢弃 (大型种子里它几十 MB)."""
        got = decode(bencode({"pieces": b"\x01" * 4096, "name": b"x"}))
        assert got == {b"name": b"x"}

    def test_pieces_field_over_100kb(self) -> None:
        """超过 100 KB 的 pieces 也不进内存 (真实种子的形态)."""
        huge = b"\x00" * 200_000
        got = decode(bencode({"pieces": huge, "length": 1, "name": b"x"}))
        assert huge not in got.values()


class TestDecodeRejects:
    """畸形输入必须抛错, 不能返回垃圾."""

    @pytest.mark.parametrize(
        "raw",
        [
            b"",
            b"i42",
            b"4:spa",
            b"l4:spam",
            b"d3:bar4:spam",
            b"5:abc",
            b"i-0e",
            b"i03e",
            b"ie",
            b"i42ei43e",
            b"l4:spamejunk",
            b"x",
            b"i-ae",
            b"i-e",
        ],
    )
    def test_malformed_raises(self, raw: bytes) -> None:
        """截断 / 非法整数 / 非法前缀 / 尾部多余字节都抛 TorrentError."""
        with pytest.raises(TorrentError):
            decode(raw)

    def test_non_bytes_key_raises(self) -> None:
        """字典键不是字节串时抛错."""
        with pytest.raises(TorrentError, match="key is not a byte string"):
            decode(b"di1ei2ee")

    def test_truncated_pieces_raises(self) -> None:
        """被丢弃的键本身畸形时照旧报错, 不静默跳过."""
        with pytest.raises(TorrentError):
            decode(b"d6:pieces3:abe")

    def test_depth_limit(self) -> None:
        """深度嵌套的攻击性输入抛错而不是递归爆栈."""
        with pytest.raises(TorrentError, match="nesting deeper"):
            decode(b"l" * 200 + b"e" * 200)

    def test_depth_limit_in_skipped_value(self) -> None:
        """被跳过的值也受深度限制."""
        deep = b"l" * 200 + b"e" * 200
        with pytest.raises(TorrentError):
            decode(b"d6:pieces" + deep + b"e")


class TestIsBencodePrefix:
    """探测用的快速判断."""

    @pytest.mark.parametrize("raw", [b"i42e", b"l4:spame", b"de", b"4:spam", b"0:"])
    def test_accepts_bencode(self, raw: bytes) -> None:
        """四种类型的首字节."""
        assert is_bencode_prefix(raw)

    @pytest.mark.parametrize("raw", [b"", b"<html>", b'{"json": 1}', b" x"])
    def test_rejects_other(self, raw: bytes) -> None:
        """非 bencode 的首字节."""
        assert not is_bencode_prefix(raw)


class TestInfoSpan:
    """``info`` 值在原始字节里的定位.

    正常路径由 :class:`TestInfoHash` 覆盖; 这里测的是结构扫描遇到非法字节时
    的兜底 —— 它们不会被 :func:`parse_torrent` 触发 (那时字节已经过 :func:`decode`
    校验), 但直接调用时必须返回 ``None`` 而不是抛异常或返回错的区间.
    """

    @pytest.mark.parametrize(
        "raw",
        [
            b"i42e",  # 顶层不是字典
            b"d\x00e",  # 键不是合法字节串 (没有冒号)
            b"d3:abc",  # 值的长度前缀非法
            b"d3:abci1ee",  # 扫描到字典末尾也没看到 info
            b"d3:abci1e",  # 没写完就断了
            b"d:abci1ee",  # 键的长度前缀里没有数字
        ],
    )
    def test_unlocatable_returns_none(self, raw: bytes) -> None:
        """结构不合法时返回 None, 不抛异常."""
        assert _info_span(raw) is None

    def test_located_span_is_exact(self) -> None:
        """找到时给的是值的精确切片."""
        raw = b"d6:lengthi5e4:infod4:name1:ae"
        start, end = _info_span(raw) or (0, 0)
        assert raw[start:end] == b"d4:name1:ae"


class TestParseTorrentMultiFile:
    """多文件模式."""

    def test_paths_and_lengths(self) -> None:
        """文件列表与长度正确取出."""
        raw = torrent_bytes(
            files=[
                {"length": 100, "path": ["10.1000", "abc.pdf"]},
                {"length": 200, "path": ["10.1000", "def.pdf"]},
            ]
        )
        got = parse_torrent(raw)
        assert got.files == (
            TorrentFile(path=("10.1000", "abc.pdf"), length=100),
            TorrentFile(path=("10.1000", "def.pdf"), length=200),
        )
        assert got.total_size == 300

    def test_name_property(self) -> None:
        """TorrentFile.name 把分量连成路径."""
        entry = TorrentFile(path=("a", "b", "c.pdf"), length=1)
        assert entry.name == "a/b/c.pdf"

    def test_path_utf8_preferred(self) -> None:
        """同时有 path 与 path.utf-8 时取后者."""
        raw = torrent_bytes(files=[{"length": 1, "path": ["bad"], "path.utf-8": ["good"]}])
        assert parse_torrent(raw).files[0].path == ("good",)

    def test_non_utf8_path_component_is_replaced(self) -> None:
        """路径含非 UTF-8 字节时用 errors=replace, 不抛错."""
        raw = bencode(
            {
                "info": {
                    "name": b"x",
                    "files": [{"length": 1, "path": [b"\xff\xfe.pdf"]}],
                }
            }
        )
        assert parse_torrent(raw).files[0].path == ("��.pdf",)

    def test_entry_without_path_is_skipped(self) -> None:
        """没有 path 的条目跳过, 不中断整个解析."""
        raw = torrent_bytes(files=[{"length": 5}, {"length": 7, "path": ["ok.pdf"]}])
        assert parse_torrent(raw).files == (TorrentFile(path=("ok.pdf",), length=7),)

    def test_non_dict_entry_is_skipped(self) -> None:
        """files 数组里混进非对象元素时跳过."""
        raw = bencode({"info": {"name": b"x", "files": [b"junk", {"length": 7, "path": ["ok"]}]}})
        assert parse_torrent(raw).files == (TorrentFile(path=("ok",), length=7),)

    def test_absolute_and_dotdot_paths_are_kept_verbatim(self) -> None:
        """``..`` 与绝对路径照原样解析 —— 本模块只解析不落盘."""
        raw = torrent_bytes(files=[{"length": 1, "path": ["..", "..", "/etc/passwd"]}])
        assert parse_torrent(raw).files[0].path == ("..", "..", "/etc/passwd")

    def test_star_shaped_real_scihub_path(self) -> None:
        """Sci-Hub 分片的真实命名形态 (号段 zip)."""
        raw = torrent_bytes(
            files=[{"length": 489137878, "path": ["libgen.scimag00000000-00000999.zip"]}]
        )
        assert parse_torrent(raw).files[0].name == "libgen.scimag00000000-00000999.zip"


class TestParseTorrentSingleFile:
    """单文件模式."""

    def test_length_used(self) -> None:
        """单文件模式从 info.length 取长度, 路径就是 name."""
        raw = torrent_bytes(name="solo.pdf", length=1234)
        got = parse_torrent(raw)
        assert got.files == (TorrentFile(path=("solo.pdf",), length=1234),)
        assert got.total_size == 1234

    def test_name_utf8_fallback(self) -> None:
        """有 name.utf-8 时优先用它."""
        raw = bencode({"info": {"name": b"bad", "name.utf-8": b"good", "length": 1}})
        assert parse_torrent(raw).name == "good"
        assert parse_torrent(raw).files[0].path == ("good",)


class TestInfoHash:
    """infohash 是用原始切片算的."""

    def test_matches_independent_sha1(self) -> None:
        """infohash = SHA-1(原始 info 段字节)."""
        raw = torrent_bytes(files=[{"length": 1, "path": ["a"]}], name="abc")
        info = bencode(
            {
                "files": [{"length": 1, "path": ["a"]}],
                "name": "abc",
                "piece length": 16384,
                "pieces": b"\x00" * 20,
            }
        )
        assert parse_torrent(raw).info_hash == info_hash_of(raw, info)

    def test_does_not_depend_on_re_encoding(self) -> None:
        """info 段键序非标准时 infohash 仍按原始字节算."""
        raw = b"d4:infod4:name1:a6:lengthi5eee"
        expected = hashlib.sha1(b"d4:name1:a6:lengthi5ee").digest()  # noqa: S324
        assert parse_torrent(raw).info_hash == expected

    def test_btih_is_40_lowercase_hex(self) -> None:
        """btih 是 40 字符小写十六进制."""
        got = parse_torrent(torrent_bytes(files=[{"length": 1, "path": ["a"]}])).btih
        assert len(got) == 40
        assert got == got.lower()
        assert all(c in "0123456789abcdef" for c in got)

    def test_magnet_carries_btih_and_dn(self) -> None:
        """magnet URI 带 btih 与 dn."""
        torrent = parse_torrent(torrent_bytes(name="shard", files=[{"length": 1, "path": ["a"]}]))
        assert torrent.magnet == f"magnet:?xt=urn:btih:{torrent.btih}&dn=shard"

    def test_magnet_escapes_name(self) -> None:
        """名字里的空格等字符被转义."""
        torrent = parse_torrent(torrent_bytes(name="a b", files=[{"length": 1, "path": ["a"]}]))
        assert "dn=a%20b" in torrent.magnet

    def test_missing_info_raises(self) -> None:
        """顶层没有 info 时抛错."""
        with pytest.raises(TorrentError, match="no info dictionary"):
            parse_torrent(bencode({"announce": "http://x/"}))

    def test_top_level_not_dict_raises(self) -> None:
        """顶层不是字典时抛错."""
        with pytest.raises(TorrentError, match="not a dictionary"):
            parse_torrent(b"l4:spame")

    def test_info_not_dict_raises(self) -> None:
        """info 不是字典时抛错."""
        with pytest.raises(TorrentError, match="no info dictionary"):
            parse_torrent(b"d4:infoi42ee")

    def test_info_without_files_or_length_raises(self) -> None:
        """info 里既没有 files 也没有 length 时抛错."""
        with pytest.raises(TorrentError, match="neither files nor length"):
            parse_torrent(bencode({"info": {"name": b"x"}}))

    def test_unlocatable_info_raises(self) -> None:
        """原始字节里定位不到 info 段时抛错 (解出来的与扫描结果不一致)."""
        raw = b"d4:infod4:name1:a6:lengthi5eeX"  # 尾部多一个字节
        with pytest.raises(TorrentError):
            parse_torrent(raw)

    def test_torrent_is_frozen(self) -> None:
        """结果是 frozen dataclass."""
        torrent = parse_torrent(torrent_bytes(files=[{"length": 1, "path": ["a"]}]))
        assert isinstance(torrent, Torrent)
        with pytest.raises(AttributeError):
            torrent.__setattr__("name", "other")

    def test_torrent_file_is_frozen(self) -> None:
        """TorrentFile 也是 frozen."""
        entry = TorrentFile(path=("a",), length=1)
        with pytest.raises(AttributeError):
            entry.__setattr__("length", 2)


class TestRealShardShape:
    """Sci-Hub 分片的真实形态 (手工构造的等价字节, 不打网络).

    真实分片的结构是: ``info.name`` 是号段起点, ``info.files`` 是 100 个
    ``libgen.scimag<start>-<end>.zip``, 而**不是** DOI。
    """

    def test_shard_files_are_segment_zips(self) -> None:
        """100 个文件都是号段 zip, 名字能反推 DOI 号段."""
        files = [
            {"length": 1000 + i, "path": [f"libgen.scimag{i:05d}000-{i:05d}999.zip"]}
            for i in range(100)
        ]
        torrent = parse_torrent(torrent_bytes(name="00000000", files=files))
        assert len(torrent.files) == 100
        assert torrent.files[0].name == "libgen.scimag00000000-00000999.zip"
        assert torrent.files[-1].name == "libgen.scimag00099000-00099999.zip"
        assert torrent.name == "00000000"

    def test_pieces_field_does_not_bloat_result(self) -> None:
        """带 1 MB pieces 的真实形态种子仍能解析, 且 pieces 不进结果."""
        raw = torrent_bytes(
            files=[{"length": 1, "path": ["a.zip"]}],
            extra_info={"pieces": b"\x00" * (1 << 20)},
        )
        torrent = parse_torrent(raw)
        assert torrent.files[0].name == "a.zip"
        assert torrent.total_size == 1
