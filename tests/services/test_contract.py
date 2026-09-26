"""服务契约测试.

架构的关键保障: 靠人自觉不引业务模块是不可靠的, 所以用**自动扫描**强制 ——
`services/` 层完全不知道 pmhub 的业务概念 (work / holding / UUID / SQLite / 合并),
它只回答「这个网站有什么数据, 怎么取, 长什么样」。

服务契约见 ``tasks/index.md`` §3。
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

SERVICES_DIR = Path("src/pmhub/services")
# 允许跨 service 复用的模块。二期起 `annas` 复用 `scihub` 的号段解析
# (两边分片字节完全相同), 所以它必须在这份白名单里 —— 否则上面的
# `from pmhub.services import scihub` 会被拦下。
ALLOWED_PMHUB_MODULES = frozenset(
    {
        "pmhub.services",
        "pmhub.services.net",
        "pmhub.services.ids",
        "pmhub.services.bencode",
        "pmhub.services.scihub",
    }
)
FORBIDDEN_PREFIXES = ("pmhub.core", "pmhub.ingest", "pmhub.cli")
FORBIDDEN_TERMS = ("work", "holding", "uuid", "sqlite", "merge")
BANNED_CALLS = frozenset({"print"})
_BANNED_CALL_NAMES = BANNED_CALLS


def service_modules() -> list[Path]:
    """所有 service 模块的路径."""
    return sorted(SERVICES_DIR.glob("*.py"))


def module_name(path: Path) -> str:
    """模块路径 -> 导入名."""
    return f"pmhub.services.{path.stem}"


def parsed(path: Path) -> ast.Module:
    """解析成 AST (不导入, 不影响环境)."""
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def imported_modules(path: Path) -> set[str]:
    """模块里出现的全部 import 目标 (含 ``from`` 与 ``import`` 两种写法).

    ``from pmhub.services import scihub`` 这种写法只报 ``pmhub.services``,
    白名单检查会被绕过 —— 所以把 ``from pmhub.services import X`` 展开成
    ``pmhub.services.X``, 与 ``from pmhub.services.scihub import Y`` 同等对待。
    """
    found: set[str] = set()
    for node in ast.walk(parsed(path)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            found.add(node.module)
            if node.module == "pmhub.services":
                found.update(f"pmhub.services.{alias.name}" for alias in node.names)
    return found


def test_services_dir_exists_and_has_modules() -> None:
    """service 目录存在且非空 (否则下面的扫描是空转)."""
    modules = service_modules()
    assert modules, f"no service modules found under {SERVICES_DIR}"
    names = {module_name(p) for p in modules}
    assert "pmhub.services.net" in names
    assert "pmhub.services.ids" in names


@pytest.mark.parametrize("path", service_modules(), ids=lambda p: p.name)
def test_no_business_layer_imports(path: Path) -> None:
    """services 层不得 import core / ingest / cli."""
    for name in imported_modules(path):
        assert not name.startswith(FORBIDDEN_PREFIXES), (
            f"{path.name} imports business module {name!r}; "
            "services must not know about pmhub's business concepts"
        )


@pytest.mark.parametrize("path", service_modules(), ids=lambda p: p.name)
def test_only_allowed_pmhub_imports(path: Path) -> None:
    """跨 service 的 import 必须在白名单内."""
    for name in imported_modules(path):
        if not name.startswith("pmhub"):
            continue
        assert name in ALLOWED_PMHUB_MODULES, f"{path.name} imports disallowed module {name!r}"


@pytest.mark.parametrize("path", service_modules(), ids=lambda p: p.name)
def test_third_party_dependencies_are_empty(path: Path) -> None:
    """零第三方依赖: 除自身与标准库外不得有别的 import."""
    for name in imported_modules(path):
        root = name.split(".", 1)[0]
        if root == "pmhub":
            continue
        assert root in sys.stdlib_module_names, (
            f"{path.name} imports non-stdlib module {name!r}; project keeps dependencies = []"
        )


@pytest.mark.parametrize("path", service_modules(), ids=lambda p: p.name)
def test_no_print_calls(path: Path) -> None:
    """库代码禁止 print, 用 logging (ruff 的 T201 只在 cli.py 放行)."""
    for node in ast.walk(parsed(path)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in _BANNED_CALL_NAMES, f"{path.name} calls print()"


@pytest.mark.parametrize("path", service_modules(), ids=lambda p: p.name)
def test_no_business_vocabulary(path: Path) -> None:
    """代码里不出现业务词汇 (work / holding / uuid / sqlite / merge).

    逐个标识符比对**整词**, 不做子串匹配 —— 否则 ``max_workers`` 会被误伤。
    """
    for node in ast.walk(parsed(path)):
        name = _identifier(node)
        if name is None:
            continue
        assert name.lower() not in FORBIDDEN_TERMS, f"{path.name} uses business identifier {name!r}"


def _identifier(node: ast.AST) -> str | None:
    """取出 AST 节点里的标识符, 没有则返回 None."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, ast.arg):
        return node.arg
    if isinstance(node, ast.keyword):
        return node.arg
    return None


@pytest.mark.parametrize("path", service_modules(), ids=lambda p: p.name)
def test_public_api_returns_dataclasses_not_dicts(path: Path) -> None:
    """公开函数不得把裸 dict 作为返回注解 (允许 Mapping 输入)."""
    for node in ast.walk(parsed(path)):
        if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
            continue
        if node.returns is None:
            continue
        annotation = ast.unparse(node.returns)
        assert not annotation.startswith("dict["), (
            f"{path.name}.{node.name} returns a bare dict; "
            "public APIs speak in the module's own frozen dataclasses"
        )


@pytest.mark.parametrize("path", service_modules(), ids=lambda p: p.name)
def test_no_env_reads(path: Path) -> None:
    """service 不读环境变量 (凭据/邮箱等由调用方传入参数)."""
    source = path.read_text(encoding="utf-8")
    assert "os.environ" not in source
    assert "getenv" not in source


def test_net_is_the_only_network_module() -> None:
    """只有 ``net.py`` 允许直接碰网络栈.

    ``urllib.parse`` 只是字符串处理, 不算网络栈。
    """
    network_modules = {"http", "socket", "ssl", "requests", "httpx", "urllib.request"}
    for path in service_modules():
        if path.stem == "net":
            continue
        for name in imported_modules(path):
            assert name not in network_modules, (
                f"{path.name} imports {name!r} directly; all network IO goes through net.py"
            )
