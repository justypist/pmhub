"""测试共用 fixture 与假实现."""

from __future__ import annotations

import gzip
from typing import TYPE_CHECKING, Any

import pytest

from tests.services._server import LocalServer, Routes, serve

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def routes() -> Routes:
    """空路由表."""
    return Routes()


@pytest.fixture
def local_server(routes: Routes) -> Iterator[LocalServer]:
    """本地 HTTP 服务端 (随机端口)."""
    yield from serve(routes)


def gz_bytes(text: str) -> bytes:
    """把文本压成 gzip 字节 (mtime 固定, 结果可复现)."""
    return gzip.compress(text.encode("utf-8"), mtime=0)


def gunzip(data: bytes) -> str:
    """解压 gzip 字节为文本."""
    return gzip.decompress(data).decode("utf-8")


def bencode(value: Any) -> bytes:
    """把基本类型编码成 bencode (只用于构造测试输入)."""
    if isinstance(value, bool):
        return b"i%de" % int(value)
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, str):
        raw = value.encode()
        return b"%d:%s" % (len(raw), raw)
    if isinstance(value, list):
        return b"l" + b"".join(bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in sorted(value.items())) + b"e"
    msg = f"cannot encode {type(value).__name__}"
    raise TypeError(msg)


def shard_bytes(*, name: str = "00000000", count: int = 3, pieces: bytes = b"\x00" * 20) -> bytes:
    """构造一个 Sci-Hub / Anna's Archive 形态的最小种子 (文件是号段 zip)."""
    files = [
        {
            "length": 1000 + index,
            "path": [f"libgen.scimag{index * 1000:08d}-{index * 1000 + 999:08d}.zip"],
        }
        for index in range(count)
    ]
    return bencode(
        {
            "announce": "http://tracker.invalid/announce",
            "info": {"name": name, "piece length": 16384, "pieces": pieces, "files": files},
        }
    )


def read_fixture(path: str) -> bytes:
    """读取 fixture 的原始字节."""
    with open(path, "rb") as fh:  # noqa: PTH123
        return fh.read()
