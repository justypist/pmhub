"""测试共用 fixture 与假实现."""

from __future__ import annotations

import gzip
from typing import TYPE_CHECKING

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
