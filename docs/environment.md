# 本机环境核对

> 采集于 2026-09-26。全部为实测结果。项目目录 `/home/typist/.workspace/pmhub`。

## 1. 运行时

| 项 | 值 |
| --- | --- |
| Python (`.venv`) | **3.14.5** |
| `requires-python` | `>=3.14` |
| uv | 0.12.10 |
| SQLite | **3.53.1** |
| `sqlite3.threadsafety` | **3** (serialized) |

## 2. 硬件与系统

| 项 | 值 |
| --- | --- |
| 系统 | Debian GNU/Linux 13 (trixie), kernel 6.12.107+deb13-amd64 |
| CPU | Intel Core i3-12100 (4 核 8 线程) |
| 内存 | 62 GiB |
| 外网 | 通 (实测 Europe PMC API 1.38 s 响应) |

## 3. 依赖现状

`[project].dependencies` 只有一项: **`tqdm>=4.70.1`** (进度条, 2026-09-27 加)。
⚠️ 它只被 `cli.py` 用; `services/` 仍然零第三方依赖, 由
`tests/services/test_contract.py` 逐模块强制。其余是 dev 依赖组:

```
pmhub        0.1.0   (editable)
tqdm         4.70.1
coverage     7.16.1
iniconfig    2.3.0
packaging    26.3
pluggy       1.6.0
prek         0.5.3
pygments     2.21.0
pytest       9.1.1
pytest-cov   7.1.0
ruff         0.16.9
ty           0.0.84
```

**没有任何 S3 客户端** (无 boto3 / botocore / s3fs / fsspec / minio / aioboto3 / obstore)。

### 结论

一期全部走**匿名 HTTPS + 标准库** (`urllib` / `gzip` / `csv` / `json`),
不需要 boto3。PMC S3 是匿名可读的公开 bucket, S3 客户端不是必需。

## 4. 工具链

| 工具 | 用途 | 配置位置 |
| --- | --- | --- |
| ruff | lint + format, 开启 `ALL` | `pyproject.toml` `[tool.ruff]` |
| ty | 类型检查, `error-on-warning = true` | `[tool.ty]` |
| pytest | 测试 + 覆盖率 | `[tool.pytest.ini_options]` |
| prek | Git hooks | `prek.toml` |

### 对实现的约束

- `select = ["ALL"]` → 每个模块需 google 风格 docstring + 完整类型注解
- `DTZ` 规则 → 时间一律 `datetime.now(UTC)`, 不能用 naive datetime
- `S608` → SQL 必须参数化, 不能拼字符串
- `T201` 只在 `cli.py` 放行 → **库代码禁止 `print`, 用 `logging`**
- `filterwarnings = ["error"]` → 任何 DeprecationWarning 都会导致测试失败
- `--cov=pmhub` → 覆盖率统计默认开启
- prek 的 `check-added-large-files --maxkb=512` → **不能提交大文件**

## 5. 存储

| 挂载点 | 设备 | 容量 | 可用 | 说明 |
| --- | --- | --- | --- | --- |
| `/` | nvme1n1p2 | 889G | **808G** | 项目盘, 元数据库 |
| `/mnt/asset` | sdb1 | 3.6T | **2.1T** | 内容缓存首选 |
| `/mnt/backup` | sda1 | 3.6T | **1.9T** | 备份盘 |
| `/tmp` | tmpfs | 32G | — | ⚠️ **RAM 盘** |

⚠️ **`/tmp` 是 tmpfs, 占内存** —— 大文件与临时数据库绝不能放 `/tmp`。
详见 [storage.md](storage.md#5-磁盘布局)。

## 6. 自托管服务

`~/.compose/` 下有: caddy, komari, postgres, qwen, redis, rustfs, samba, searxng, tgdl。

**rustfs** 即 `.env` 中 `PMHUB_S3_ENDPOINT_URL` 指向的 S3 兼容服务。
`postgres` 与 `redis` 已部署但本项目选型为 SQLite, 一期不涉及。

## 7. CI 环境

`.github/workflows/ci.yml`: 三个 job (`lint` / `typecheck` / `test`), 跑在
`ubuntu-latest`, 用 `astral-sh/setup-uv@v10` + `uv sync --locked`。

**含义**: 测试必须能在无网络、无本地磁盘残留的 CI 环境通过 →
摄取器的解析逻辑必须与 HTTP 层解耦, 用 fixture 测试。
