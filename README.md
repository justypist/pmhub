[![CI](https://github.com/typist/pmhub/actions/workflows/ci.yml/badge.svg)](https://github.com/typist/pmhub/actions/workflows/ci.yml)

# pmhub

文献 ID 中枢与全文抓取.

## 环境要求

- Python 3.14+
- [uv](https://docs.astral.sh/uv/) — 依赖与虚拟环境管理

## 快速开始

```bash
uv sync
uv run pmh --help
```

## 用法

输入是一份带 `pmid` 列的 CSV, 输出是同样行数、多出 `doi`、`pdf_path` 与 `reason`
三列的 CSV。

```bash
# 1. 补 DOI (只读 data/ 下两份提前下好的全量文件, 不查 API)
uv run pmh dois -i data/pmids.csv -o data/withdoi.csv

# 2. 按 DOI 下载 Sci-Hub 上的 PDF, 回写 pdf_path (`-o` 可省, 默认 data/result.csv)
uv run pmh pdfs -i data/withdoi.csv -d /mnt/asset/pmhub/pdfs -j 32

# 3. 看汇总
uv run pmh stats -i data/result.csv
```

两条命令都**可反复重跑**, 不会重打已经问过的请求, 中断后直接再跑一遍即可续上:

- **已落盘的 PDF 不重下** —— 按 `pdf_dir` 下的实际文件判断, 输入里有没有
  `pdf_path` 列都一样。
- **已确认「源侧没有」的不重问** —— 结果旁边有一份 `<输出>.journal`, 每定下来一条
  就追加一行。输出 CSV 只在全部跑完时才写, 所以几小时的任务中途 Ctrl-C 也不会丢掉
  已经问出来的结论。`--no-cache` 可以忽略它重新问一遍。

`-o` 指向哪里, 日志就在哪里 (`data/result.csv` → `data/result.csv.journal`), 想
从头再来一遍就删掉那份日志。

也可以用 `--limit N` 分批推进。

| 选项 | 说明 |
| --- | --- |
| `-i` / `--input` | 输入 CSV |
| `-o` / `--output` | 输出 CSV (`pmh pdfs` 可省略, 默认 `data/result.csv`) |
| `-d` / `--pdf-dir` | PDF 落盘根目录 (`pmh pdfs`) |
| `-j` / `--workers` | 并发数 (默认 16; 实测 32 是吞吐拐点) |
| `--limit N` | 只处理 N 条 (跳过已完成的之后) |
| `--no-cache` | `pmh pdfs`: 忽略 `<输出>.journal`, 把已知的 miss 重新问一遍 |
| `--online` | `pmh dois`: 补下缺失的全量文件 (两份共 586 MiB), 默认只读本地 |

`pmh dois` 需要 `data/pmc_ids.csv.gz` 与 `data/epmc_id_mapping.csv.gz`; 缺了会报错
而不是静默给出空结果 —— 加 `--online` 下载。

⚠️ **磁盘**: 全量约 62 万篇 / 0.56 TB, 请落在 `/mnt/asset` (项目盘只剩 807G)。
不要写 `/tmp` —— 它是 tmpfs, 占内存。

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
