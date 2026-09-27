# 四期 · PMID 批量取全文

> **状态: 已实现并实跑通** (2026-09-27)。需求来源: `data/pmids.csv` 的 `pmid` 列
> (733,061 条, 从原来那份 xlsx 的 `无全文PMID List` sheet 单独抽出来的)。
> 目标: 补出 `doi` 列, 把能下的 PDF 下下来, 回写 `pdf_path`。
>
> 一期到三期只交付了 `services/` 取数层, 从未跑通一条端到端链路。
> 四期是**第一条打通的纵向切片**, 也是唯一有真实产出物的阶段。

## 交付物

| 落点 | 内容 |
| --- | --- |
| `services/scihub_pdf.py` | 按 DOI 探测 / 下载 PDF (纯取数, 无业务概念) |
| `services/net.py` | 新增 `scihub-pdf` 端点与 `HTTP_UA` (存储主机认浏览器 UA) |
| `ingest/dois.py` | PMID → DOI (ID Converter 主 + Europe PMC 兜底) |
| `ingest/pdfs.py` | 探测 → 下载 → 回写 `pdf_path` |
| `cli.py` | `pmh dois` / `pmh pdfs` / `pmh stats` |

```
pmh dois -i data/pmids.csv -o data/withdoi.csv --email you@example.org
pmh pdfs -i data/withdoi.csv -o data/result.csv -d /mnt/asset/pmhub/pdfs -j 32
pmh stats -i data/result.csv
```

产出 CSV 三列: `pmid,doi,pdf_path` (`pmh dois` 会多一列 `doi_source`)。
`pdf_path` 为空 = 没下到。两轮命令都可**反复重跑**: 已有文件的记录跳过探测与下载。

⚠️ 本次**没有**实现 02 (`core/` 状态库) 与 03 的 efetch 路线 —— 断点续跑改由
文件系统 + 输出 CSV 承担 (见「偏离 2」), 这比原计划少一个包,
且实测够用。

## 与其他期的关系

前三个 phase 建的是「业务无关的取数能力」, `ingest/` 一直是空的。
四期第一次落这个包, 并且**所有新代码都建在实测之上** —— 与前三期一样,
与本文档冲突时以本文档为准, 并把更正写回 §7。

| 期 | 交付 | 状态 |
| --- | --- | --- |
| 一期 | ID 索引基线 (`services/` 4 模块) | DONE |
| 二期 | 可用性 / 影子库 / 全文路由 (`services/` 7 模块) | DONE |
| 三期 | 扩展覆盖与增量 (`services/` 7 模块) | DONE |
| **四期** | **PMID → PDF 落盘的完整链路 (`services/` + `ingest/` + `cli`)** | **DONE** |

## 立项时先做实测 (2026-09-27), 结论推翻了几个自然假设

全部为实测, 原始命令与输出见各任务文档的 §4。

### 1. 「解析 sci-hub 镜像页面」这条自然路线, 不是可用的判据

`sci-hub.ru` 现在是 Altcha proof-of-work 挑战页; `.st` / `.box` 是 DDoS-Guard 403;
`.se` / `.ee` / `.wf` / `.su` 已死或回静态说明页。只有 `sci-hub.ren` 与
`sci-hub.usualwant.com` 还能稳定回文章页, 而它们页面里的 `<embed>` **指向同一个存储
主机** `sci.bban.top`。

### 2. ⭐ 真正的判据是**直接打存储主机**, 它就是个安静的静态服务

```
https://sci.bban.top/pdf/<encoded DOI>.pdf
```

| 情形 | 实测 |
| --- | --- |
| 有全文 | `200` `application/pdf` + `Content-Length` |
| 无全文 | `404` `text/html`, nginx 错误页, 548 字节 |
| 速率 | HEAD 24 并发 **23.2 req/s** 持续 500 次无异常; 下载 8.9 MB/s @16 并发, 17 MB/s @32 |

**没有验证码、没有 DDoS-Guard、没有 Cloudflare 挑战。** 876 个种子、94 TB、
infohash、7z 那一整套二期结论在这条路线上全部不需要。

### 3. ⚠️ 路径编码有硬规则, 且 **DOI 大小写敏感**

```
路径 = <prefix>/<double-URL-encoded suffix>
```

- `prefix` (第一个 `/` 之前)**原样保留, 保留大小写**, 不编码
- `suffix` 做**两次** `quote`
- 已验证 `/` → `%252F`、`(` → `%2528`、`)` → `%2529`、大写字母保持大写

⚠️ `ids.normalize(Scheme.DOI, ...)` **会小写化** (一期设计如此), 所以它**不能**
用来构造这条 URL —— 必须用原始大小写。

大小写影响很大: 在 747 个可映射 DOI 上, 梯子的第 1 级 (全小写) 净赚 **51 个**,
第 2 级 (全大写) 再赚 5 个 —— 把命中率从 76.0% 抬到 **83.5%**。

### 4. ⚠️ 存储主机**认 User-Agent**

| UA | 结果 |
| --- | --- |
| urllib 默认 | **403** |
| 空 UA | **403** |
| `curl/8.14.1` | **403** |
| 浏览器 UA | 200 ✅ |

端点**必须**带浏览器 UA, 否则 100% 失败。

### 5. ⚠️ 覆盖率按 PMID 分档**双峰**, 不能用一个平均数对外承诺

按 **PMID 数值**分档 (不是按分位数), 每档随机 250 个, 实测:

| PMID 档 | 条数 | 占比 | 有 DOI | 其中命中 | **占全档** | 平均体积 |
| --- | --- | --- | --- | --- | --- | --- |
| `< 5M` | 30,496 | 4.2% | 71.2% | 97.2% | 69.2% | 0.88 MB |
| `5M – 36.3M` | 610,927 | **83.3%** | 96.8% | 95.0% | **92.0%** | 0.89 MB |
| `36.3M – 40.6M` | 83,429 | 11.4% | 98.4% | **16.3%** | **16.0%** | 1.05 MB |
| `> 40.6M` | 8,209 | 1.1% | 100% | 17.6% | 17.6% | 1.83 MB |

**合计 ≈ 62.5 万篇 PDF (85.3%), 约 0.56 TB。**

⚠️ **不是「越新越少」的单调曲线**: `36.3M–40.6M` 这一档断崖式跌到 16%,
而被它夹在中间的 `> 40.6M` 反而有 17.6%; 最老的 `< 5M` 档只有 69% (因为 28.8%
的 PMID 在 PubMed 里拿不到 DOI)。

⚠️ **分档必须按 PMID 数值, 不能按分位数**。早先按分位数分 8 档, 得出「36.3M 以上
只有 19.5%」—— 那只覆盖了 12.5% 的条目, 漏掉了 `36.3M–40.6M` 这 11.4% 的主体,
把它的 16% 错误地混进了「剩下 1.1% 的 >40.6M」。**主体是 11.4% 那一档, 不是 1.1%**。

### 6. ⚠️ 编号体系的上界: 少数条目 PubMed 根本没有

实测 efetch 的边界:

| 请求的 PMID | efetch 返回 |
| --- | --- |
| 40,000,014 / 41,001,687 / 41,500,198 / 41,602,587 | **有记录** ✅ |
| 117,154,429 | **0 条** ❌ |
| 348,067,851 (清单最大值) | **0 条** ❌ |

即 PubMed 的 UID 在 41.6M 之后仍有效 (上界在 41.6M–117M 之间的某处, 未精确定位),
但清单里 **只有 173 条** (> 41.5M) 属于「PubMed 查不到」。最大那几条 (1.17 亿、
3.48 亿) 显然是别的编号体系或脏数据。

⚠️ **别把这 173 条和 `36.3M–40.6M` 那 83,429 条混在一起** —— 前者是「ID 无效」,
后者是「ID 有效但 sci-hub 没有」。两者的处置完全不同。

**建议**: 报告里分三个 reason: `bad_id` (> 41.5M, 173 条) /
`no_doi` / `not_in_scihub`, 并对 `36.3M–41.5M` 这一档**单独出一行统计**,
因为它占了 11.4% 却只有 16% 命中, 是拖低总体的主因。

### 7. ⚠️ 用 Europe PMC 取 DOI 会**系统性丢 6.5pp**

一期选定的 `PMID_PMCID_DOI.csv.gz` (4235 万行) 与 EPMC REST 的 DOI 字段
**全部是小写**。实测 3000 个样本: `has-uppercase=0`, `truly-mixed=0`。

在已经有 DOI、却在存储主机上 404 的那批里, 打一遍大小写变体能救回一部分 ——
实测在 747 个 efetch 拿到的 DOI 上, 梯子第 1 级 (全小写) 净赚 **51 个 (6.8pp)**,
第 2 级再赚 5 个。反过来说, **只有小写形式的来源本身就是有损的**。

**结论: DOI 必须走 PubMed efetch** (`ArticleId IdType="doi"`), 它保留原始大小写。
`ELocationID EIdType="doi"` 实测**不提供任何 ArticleId 之外的额外记录** (0/997),
不必解析。

efetch 的 DOI 覆盖 (随机 1000 个): **93.7%**; 最老那一档 (PMID `< 5M`) 只有 **71.2%**。

### 8. 体积与容量

| 档 | 命中 PDF 平均 | 中位 | p95 | 最大 |
| --- | --- | --- | --- | --- |
| 老 (5–15M) | 0.36 MB | 0.22 MB | 1.08 MB | 5.0 MB |
| 中 (20–30M) | 1.06 MB | 0.59 MB | 3.32 MB | 8.5 MB |
| 新 (31–36M) | 2.61 MB | 0.99 MB | 11.83 MB | 51.0 MB |

⚠️ 单篇最大实测 **51 MB**, p95 到 12 MB。**任何「单篇上限 10 MB」的设计都会截断
正常文章**。上面 §5 的分档外推给出 **≈ 62.5 万篇 / 0.56 TB**。
落 `/mnt/asset` (剩 2.1T), 规划按 **1 TB** 留余量。

### 9. ⚠️ 断点续传在这台存储主机上**不成立**

带 `Range: bytes=100-199` 请求, 实测返回 **200 + 完整 body**, 无 `Content-Range`。
虽然响应头写了 `accept-ranges: bytes`, 实际不实现。所以 `net.stream_to` 的
`.part` 续传路径会**每次都从头重下**, 且 `resume=True` 下断流重试会重复写。

→ 本路线**必须 `resume=False`**。文件级重试靠「存在且校验通过就跳过」。

## 四期任务 (实现结果)

| # | 任务 | 落点 | 状态 |
| --- | --- | --- | --- |
| 00 | [读 xlsx 的 PMID 列](00-xlsx.md) | ~~`ingest/xlsx.py`~~ | **不做** (见下) |
| 01 | [Sci-Hub PDF 取数](01-scihub-pdf.md) | `services/scihub_pdf.py` + `net.py` | **DONE** |
| 02 | [core 最小可用层](02-core-operational.md) | ~~`core/`~~ | **不做** (见下) |
| 03 | [ingest: PMID → DOI 映射](03-ingest.md) | `ingest/dois.py` | **DONE** (改用 ID Converter, 不是 efetch) |
| 04 | [命令行与产出物](04-cli.md) | `cli.py` | **DONE** (命令名与产出与文档不同) |

### 偏离 1: 不做 00 —— 用户已经自己把 PMID 列抽出来了

原计划用 `openpyxl` 读那份 248 MB 的 xlsx。用户随后把它换成了
`data/pmids.csv` (单列 `pmid`, 733,061 条), **依赖因此一个都没加** ——
`dependencies` 仍然是 `[]`。

`ingest/xlsx.py` 不建; 读 CSV 的逻辑在 `ingest/dois.py::read_pmids` 与
`ingest/pdfs.py::read_rows` 里 (各十行, 走标准库 `csv`)。两处都按**列名**取,
列名不对直接报错而不是猜 —— 猜会静默产出满盘错误的结果。

### 偏离 2: 不做 02 —— 状态由文件系统 + 输出 CSV 承担

原计划的 `core/` 状态库是为了「断点续跑」。实测发现**不需要**:

- 探测: 输出 CSV 里 `pdf_path` 非空的行直接跳过 (不重打 HEAD)
- 下载: 目标文件已存在且大小与 `Content-Length` 一致就跳过 (`scihub_pdf.fetch`)
- `--limit N` 作用在「跳过之后」, 所以是「**再**处理 N 条」, 天然支持分批推进

所以 `core/` 不建, `dependencies` 保持 `[]`, schema 那一套留到真需要跨进程
状态时再说。

### 偏离 3: 命令名与产出

| 文档原设计 | 实际 | 理由 |
| --- | --- | --- |
| `pmh fetch-pdfs --input ... --pdf-root ...` | `pmh dois` + `pmh pdfs` | 两阶段各自可重跑, 也各自可单独观察 |
| `pmh pdfs -d` | `-d` 是 PDF 根目录 | 与用户要求一致 |
| `report.json` / `missing.csv` | 只有一份三列 CSV | 缺口看 `pdf_path` 是否为空; `pmh stats` 出汇总 |
| `--stage ids\|probe\|download\|all` | 两条命令 + `--probe-only` | 等价但更少的状态组合 |

「未命中」的具体原因 (probe_error / download_error / not_in_scihub) **只在日志里**,
不落 CSV —— 三列的产出是用户明确要的形态。

### 偏离 4: 03 改用 ID Converter, 不是 PubMed efetch

原计划用 efetch 的 `ArticleId IdType="doi"`, 理由是「它保留原始大小写」。
实测 **NCBI ID Converter 同样保留大小写** (`10.1128/AAC.05490-11` 原样返回),
而响应体小一个量级、对回请求靠 `requested-id` 回显。所以主来源是 ID Converter。

⚠️ 但实测的**命中分工与立项时的判断相反**: ID Converter 只在 PMC 有收录时回 DOI,
全量清单上只覆盖 **16.8%**; **Europe PMC 兜底补到 96%**。兜底不是可选项。

## 实跑验证 (2026-09-27)

400 条随机 PMID:

| 阶段 | 结果 |
| --- | --- |
| `pmh dois` | 384/400 拿到 DOI (**96.0%**) — ID Converter 64, Europe PMC 补 320 |
| `pmh pdfs` | 314/384 命中 (**81.8%**), 314 个文件 / 0.27 GB, **0 错误** |
| 抽查 | 全部 `%PDF-` 开头且有 `%%EOF`; 重跑一遍 0 新增下载 |

⚠️ 81.8% 比立项时估的 92% 低, 因为**小样本里最老那一批占比偏高**
(见 §5 的分档; 老 PMID 有 28.8% 拿不到 DOI)。全量的 62.5 万篇 / 0.56 TB
是按分档加权算的, 以小样本的单点值判断覆盖率会低估。

## 通用事实

- 反爬 / 限流 / 磁盘布局见 [../../docs/](../../docs/README.md); 磁盘结论见
  [../../docs/storage.md](../../docs/storage.md#5-磁盘布局), 内容是**落 `/mnt/asset`**
- 服务契约见 [../tasks/index.md](../index.md) §3
- 时间一律 `datetime.now(UTC)` (ruff `DTZ`)
