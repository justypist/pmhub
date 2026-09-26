"""pmhub 命令行测试."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pmhub import main

if TYPE_CHECKING:
    import pytest


def test_main_prints_greeting(capsys: pytest.CaptureFixture[str]) -> None:
    """验证 main 输出问候语."""
    main()
    assert "pmhub" in capsys.readouterr().out
