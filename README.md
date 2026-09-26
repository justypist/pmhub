[![CI](https://github.com/typist/pmhub/actions/workflows/ci.yml/badge.svg)](https://github.com/typist/pmhub/actions/workflows/ci.yml)

# pmhub

项目管理中枢.

## 环境要求

- Python 3.14+
- [uv](https://docs.astral.sh/uv/) — 依赖与虚拟环境管理

## 快速开始

```bash
uv sync
uv run pmh
```

## 开发

### 工具链

| 工具 | 用途 | 说明 |
| --- | --- | --- |
| [ruff](https://docs.astral.sh/ruff/) | lint + format | Rust 实现, 开启 `ALL` 规则集 |
| [ty](https://docs.astral.sh/ty/) | 类型检查 | Astral 新一代类型检查器 |
| [pytest](https://docs.pytest.org/) | 测试 | 配合 pytest-cov 统计覆盖率 |
| [prek](https://prek.j178.dev/) | Git hooks | Rust 实现的 pre-commit 替代品 |

配置集中在 `pyproject.toml` (`[tool.ruff]` / `[tool.pytest.ini_options]` / `[tool.ty]`) 与 `prek.toml`.

### 常用命令

```bash
uv run ruff format          # 格式化
uv run ruff check --fix     # lint 并自动修复
uv run ty check             # 类型检查
uv run pytest               # 测试 + 覆盖率
uv run prek run --all-files # 在全部文件上运行所有 hook
```

### Git Hooks

`uv run prek install` 已注册 `pre-commit` 与 `pre-push` 两个 hook:

- **pre-commit** — 文件卫生检查, ruff format, ruff check
- **pre-push** — 追加 ty 类型检查与 pytest

> 注意: `no-commit-to-branch` 保护 `main` / `master`, 需在特性分支上提交。
> 紧急情况可 `git commit --no-verify` 绕过.
