# 04 · 命令行与产出物

> `cli.py` · 状态 **DONE** · 依赖: [01](01-scihub-pdf.md), [03](03-ingest.md)
> 四期。把前三步串成可反复重跑、有产出的命令。
>
> ⚠️ **实现与原设计有四处不同**, 见 §9: 命令拆成 ``pmh dois`` + ``pmh pdfs``;
> 产出只有一份三列 CSV (没有 report.json / missing.csv); — 没有 ``--stage``,
> 改成两条命令; 不建 ``core/`` 所以没有 ``pmh db init``。

## 1. 目标

```
pmh fetch-pdfs --input data/xxx.xlsx --sheet "无全文PMID List" --column pmid
```

跑完得到: 一个装满 PDF 的目录 + 一份统计报告 + 一份「哪些没下到、为什么」的清单。

## 2. 范围

### 做

- 子命令 `pmh db init` / `pmh resolve <id>` / `pmh stats`
- 子命令 `pmh fetch-pdfs` (主命令)
- 阶段化执行: `pmh dois` / `pmh pdfs` 两条命令, 各自可反复重跑
- 断点续跑: 默认跳过已完成项, `--force` 才重来
- 产出: PDF 目录 + `report.json` + `missing.csv`
- **Dry-run**: `--dry-run` 只探测不下载

### 不做

- 不做并行多机 / 不排队 / 不做 web UI
- 不自动重试失败项 (要重试就再跑一次, 靠 `id_lookup` / `holding` 的状态区分)
- 不删已有的 PDF

## 3. 接口草案

```python
# ingest/pipeline.py
@dataclass(frozen=True, slots=True)
class PipelineOptions:
    db: Path
    pdf_root: Path                # /mnt/asset/pmhub/pdfs
    stage: Stage                  # IDS | PROBE | DOWNLOAD | ALL
    force: bool
    dry_run: bool
    max_workers: int
    limit: int | None
    suspect_above: int            # 超过这个 PMID 值标记为 suspect, 默认 40_600_000

@dataclass(frozen=True, slots=True)
class PipelineReport:
    pmids_in: int
    doi_found: int
    no_doi: int
    suspect: int
    fetched: int
    hits: int
    downloaded: int
    bytes: int
    errors: int
    elapsed: float

def run(options: PipelineOptions, *, http: HttpTransport, conn: sqlite3.Connection) -> PipelineReport: ...
```

## 4. CLI 设计

英文字面 (CLAUDE.md: UI 文案用英文)。

```
pmh db init
pmh resolve <id> [--json]
pmh stats

pmh fetch-pdfs --input <xlsx> [--sheet NAME] [--column NAME]
               [--limit N] [-j N]
               [--db PATH] [--pdf-root DIR]
               [--workers N] [--limit N] [--dry-run] [--force]
```

⚠️ 现状: `src/pmhub/cli.py` 只有一个打印问候语的 `main`。
**必须改成 argparse 子命令**, 并保留 `main()` 作为入口
(`pyproject.toml` 里的 `pmh = "pmhub.cli:main"` 与
`src/pmhub/__init__.py` 的 `from pmhub.cli import main` 都依赖这个名字)。

⚠️ `tests/test_cli.py` 现在只断言「输出里有 pmhub」—— 改造后**要更新它**,
否则改造完测试仍绿, 但测的是不存在的行为。

## 5. 执行流程

```
stage ids       读 PMID 清单 -> 解析 DOI (只读 data/ 下的两份全量文件, 不查 API)
                    -> 写 pmid,doi,doi_source 三列
stage fetch     doi 非空的 -> GET 原样那一级, 落空才 HEAD 补小写/大写两级
                    -> 命中落盘并回写 pdf_path, 未命中留空
stage download  holding 里 status='hit' 且未下载的 -> GET 落盘
                    -> 校验 %PDF- 魔数 -> 写 pdf_file (path/size/sha256)
                    -> 失败写 status='error' 并保留原因
```

三段串起来跑, 各自独立可重入。**`--stage all` 就是顺序跑三遍。**

⚠️ 实际实现**没有 `--stage`** —— 是 `pmh dois` / `pmh pdfs` 两条独立命令,
断点续跑靠 PDF 文件是否已在磁盘上 (见 [README](README.md)「偏离 2」)。

### 落盘布局

```
/mnt/asset/pmhub/pdfs/<doi-slug>.pdf
```

⚠️ **按 DOI 平铺** (2026-09-27 改; 原设计是 `<pmid>/<doi-slug>.pdf`)。PMID 不再
进路径 —— 它在输出 CSV 的 `pmid` 列里, 与 `doi` 列一一对应, 路径里再重复一遍只
让文件名变长 (实测 slug 最长 105 字符)。

slug 的转义规则是**非 `[A-Za-z0-9._-]` 一律按 utf-8 字节 `%XX`**, 其中:

- `/` -> `%2F` **而不是 `_`**: 实测清单里有 3 条 DOI 的 suffix 自带 `/`
  (如 `10.1002/(SICI)1097-0142(19980801)83:3<489::AID-CNCR9>3.0.CO;2-4`),
  压成 `_` 会与「分隔 prefix 与 suffix 的那个 `/`」撞名
- `%` 自然变成 `%25` (它不在安全集里), 不需要特判
- 空格与 `=` 也实测出现过 (`10.3129/can j ophthalmol.06-096`)

大小写**原样保留** —— 与存储主机的要求一致 (见 [01](01-scihub-pdf.md))。

### 并发

| 阶段 | 并发 | 依据 |
| --- | --- | --- |
| ids | 0 (不联网) | 只读本地全量文件, 见 [03](03-ingest.md) |
| fetch | **32** | 实测拐点, 23 req/s 探测 / 17 MB/s 下载 (64 反而退化) |

⚠️ **下载路径必须 `resume=False`** —— 存储主机不实现 Range (见 01 §4), 续传模式会
让大文件在每次重试时重下全量。唯一的例外是 ``fetch_by_doi`` 的试错路径 (那里的
大小与存在性都还不知道), 它传 ``resume=True`` 让 ``stream_to`` 自己兜。

### 写库串行

所有 `core/store` 的写入走**单线程** (下载线程只把结果丢进队列, 由写线程落库)。
SQLite 的 WAL 是「多读单写」。

## 6. 产出物

### `report.json`

```json
{
  "input": {"file": "...", "sheet": "...", "column": "..."},
  "pmids": {"total": 733061, "doi_found": 704311, "no_doi": 28750},
  "fetch": {"tried": 704000, "hit": 625283, "miss": 78717, "new": 625283,
            "bytes": 560000000000, "errors": 12},
  "by_source": {"ncbi-pmc-ids": 146747, "europepmc": 557564},
  "by_pmid_bucket": {
    "lt5M":      {"count": 30496,  "doi": 21713,  "hit": 21105},
    "5M-36.3M":  {"count": 610927, "doi": 591377, "hit": 561808},
    "36.3M-40.6M": {"count": 83429, "doi": 82094, "hit": 13382},
    "gt40.6M":   {"count": 8209,   "doi": 8209,   "hit": 1445}
  },
  "elapsed_sec": 80,
  "generated_at": "2026-09-28T00:00:00+00:00"
}
```

⚠️ **`by_pmid_bucket` 是必需的, 不是装饰**。实测各档命中率天差地别
(`5M–36.3M` 92%, `36.3M–40.6M` **16%**, `>40.6M` 17.6%)。只有一个总数会让人
以为「覆盖率不行」, 其实是其中 11.4% 那一档拖的。

⚠️ **`bad_id` 与 `not_in_scihub` 必须分开** —— 前者是 PMID 在 PubMed 里就不存在
(> 41.5M, 实测 173 条), 后者是 PMID 有效但 sci-hub 没有。处置完全不同。

### `missing.csv`

```
pmid,reason,detail
348067851,bad_id,no pubmed record
12345678,no_doi,
23456789,not_in_scihub,pmid_bucket=36.3M-40.6M
34567890,download_error,truncated body
```

`reason` 的取值固定为 `bad_id` / `no_doi` / `not_in_scihub` / `download_error`。
**这份文件是「哪些没下到」的交付物**, 不要只打日志。

## 7. 依赖与工具链

- `argparse` (标准库) —— 目前项目零 CLI 依赖, 保持
- `pypdf` (可选, 建议加): 落盘后校验 PDF 真的能解析。有损坏的 PDF 在
  sci-hub 上是存在的 (实测 404 之外没抓到, 但 200 的坏文件无法用魔数识别)。
  加不加以「实测是否遇到坏 PDF」为准 —— **先不加**, 遇到再补。
- `tests/test_cli.py` 要用 `capsys` + `tmp_path` 测子命令, 不打网络

## 8. 验收标准

- [ ] `pmh db init` 幂等, 重复执行不报错
- [ ] `pmh fetch-pdfs --dry-run` 只探测不下载 (断言目录里没有文件)
- [ ] `--stage ids` 单独跑完后, 再跑 `--stage ids` **不发任何请求** (断点续跑)
- [ ] `--limit N` 只处理前 N 个
- [ ] 中断 (KeyboardInterrupt) 后重跑, 已完成的不重做
- [ ] `report.json` 里 `bad_id` / `no_doi` 不重叠, 且 `by_pmid_bucket` 四档之和等于总数
- [ ] `missing.csv` 的 `reason` 取值在允许集合内, 且每个未命中都有行
- [ ] 落盘文件 `%PDF-` 开头, `pdf_file.sha256` 与实际文件一致
- [ ] `--force` 重跑会覆盖
- [ ] 全部测试离线; CLI 测试用本地服务端 + `tmp_path` 的 xlsx fixture
- [ ] ruff / ty / pytest 全绿

## 9. 实现与原设计的差异 (2026-09-27)

### 差异 1: 拆成两条命令, 而不是一条带 `--stage`

实际就是两条: ``pmh dois`` 与 ``pmh pdfs``。理由:

- 两条的**输入输出契约不同** (前者只补 doi, 后者补 pdf_path), 合成一条会让
  ``--stage`` 的每个取值都有不同的必需参数组合
- ``pmh dois`` 跑一次就够了, ``pmh pdfs`` 可能要跑好几轮 (分批、补跑)
- 各自的 CLI 测试能直接驱动整条流水线, 不必真的起进程

⚠️ ``--probe-only`` 已随「一遍遍历」的改造**去掉** —— 没有独立的探测阶段了
(见 [README](README.md)「偏离 7」)。要只探不下, 用 ``--limit 0``。

### 差异 2: 产出只有一份三列 CSV

``report.json`` / ``missing.csv`` 都没做。产出是 ``pmid,doi,pdf_path`` 三列 ——
这正是需求方要的形态。「哪些没下到」= ``pdf_path`` 为空; 「为什么」= 日志里的
``reason`` (``not_in_scihub`` / ``fetch_error``)。
``pmh stats`` 补上汇总 (总数 / 有 DOI / 有 PDF / 体积 / 缺口 / 错误)。

### 差异 3: 不做 `pmh db init` / `pmh resolve`

那两个依赖 ``core/``, 而 ``core/`` 没有建 (见 [02](02-core-operational.md) 的
状态说明)。断点续跑由文件系统与输出 CSV 承担。

### 差异 4: `--limit` 的语义是「再处理 N 条」

因为已有 ``pdf_path`` 的行在探测**之前**就被筛掉了, ``--limit`` 作用在筛选之后。
所以 ``pmh pdfs --limit 1000`` 在同一个文件上反复跑, 就是**分批推进**:
每轮处理 1000 条新的。这比「只看前 1000 条」有用得多。

## 10. 风险与未知

### 一次全量跑的时间与容量

| 阶段 | 量 | 速率 | 估算 |
| --- | --- | --- | --- |
| ids | 扫两份 gz | — | **80 s** (实测) |
| fetch | 约 77 万次请求 (GET + HEAD) | ~23 req/s | **~9 h** |
| 其中下载 | 62.5 万篇 / 0.56 TB | 17 MB/s | **~9 h** |

合计约 **9 小时** (请求速率与带宽两个瓶颈大致重叠, 取大的那个)。建议**先
`--limit 5000` 跑通全流程再全量**。

⚠️ 这套估算是「两段式」被推翻后重算的: 旧版合计 ~21 小时 (ids 21 min + probe
10.5 h + download 10.2 h), 且磁盘要等到第 11 小时才开始涨。

⚠️ 磁盘: 0.56 TB 落在 `/mnt/asset` (剩 2.1T)。**规划按 1 TB 留余量**,
并在启动时检查剩余空间 (不够就拒绝启动而不是下到一半爆盘)。

### 存储主机是单点

见 [01 §7](01-scihub-pdf.md)。CLI 要能容忍它整体不可用:
连续 N 次 (建议 50) 探测都是**网络错误而非 404** 时就中止, 而不是把 58 万篇
全标成 `not_in_scihub`。**404 与网络错误必须分开计数** —— 这是最容易犯的错。

### 后台跑的方式

`tmux` (环境里有)。不建议 `nohup`, 因为 `/tmp` 是 tmpfs, 日志别写那儿。
建议日志落 `data/logs/fetch-pdfs.<timestamp>.log`。

### 与二期 `services/scihub.py` 无关

⚠️ 再强调一次: 二期的 torrent / 号段 / infohash 那套**在本任务里一点用都没有**。
`cli` 里不要出现 `pmh ingest shadow` 之类的命令 —— 那是二期的另一件事,
四期不做。
