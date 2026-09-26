# 任务索引

> 每个网站一个**业务无关**的 service, 单独一份任务文档。
> **每个阶段一个目录, 只放当期任务** —— 上期未做的顺延, 已完成的不再保留在此。
> 实现前先读 §3 的服务契约。调研依据见 [../docs/](../docs/README.md), 各任务只引用不重复。

## 1. 分层与目录布局

逻辑分层:

```
services/   业务无关: 每站一个。只负责「取数 + 解析成该站的原生记录」
ingest/     业务层: 每源一个。把原生记录映射成 (scheme, value) 交给 core
core/       ids / db / store: UUIDv7 + SQLite + 合并
cli.py      薄壳
```

物理落点 (包根为 `src/pmhub/`, 由 `uv_build` 的默认约定决定):

```
src/pmhub/
├── __init__.py
├── cli.py                 # 薄壳, 唯一允许 print 的模块
├── services/              # 业务无关层 —— 一/二期只动这里
│   ├── __init__.py
│   ├── net.py             # 一期 00
│   ├── ids.py             # 一期 01
│   ├── europepmc.py       # 一期 02
│   ├── ncbi_ftp.py        # 一期 03
│   ├── bencode.py         # 二期 00
│   ├── scihub.py          # 二期 01
│   ├── annas.py           # 二期 02
│   ├── pmc_s3.py          # 二期 03
│   ├── openalex.py        # 二期 04
│   ├── unpaywall.py       # 二期 05
│   ├── s2.py              # 二期 06
│   └── ...                # 三期逐个添加
├── core/                  # 业务层 —— 三期起建
│   ├── __init__.py
│   ├── db.py
│   └── store.py
└── ingest/                # 业务层 —— 三期起建
    └── __init__.py

tests/
├── services/
│   └── test_*.py
└── fixtures/              # gz / json / jsonl / 种子字节等离线样本
```

`core/` 与 `ingest/` 一/二期不建空目录 (空包会干扰覆盖率统计与 import 扫描)。

一期同步改的两处配置 (已落地):

- **`[tool.coverage.report]`** —— `services/net.py` 里只有真实 socket 出错才会
  走到的分支 (超时 / 连接重置 / 读到一半断流) 无法离线覆盖, 已在 `exclude_also`
  里逐条排除。注意 `exclude_also` 的值是**正则**, 含括号的语句必须转义
  (`except \(OSError, ...\)`), 否则静默不匹配。
- **`[tool.ruff.lint.per-file-ignores]`** —— `"tests/**"` 追加了
  `D403` / `PLR0913` / `PLR2004` (测试里的 docstring 常以被测函数名开头,
  且断言里出现字面量是正常的)。

一期实测覆盖率 **100%** (654 语句 / 166 分支)。

关键在于 `services/` 完全不知道 pmhub 的业务概念 (work / UUID / SQLite / 合并)。
它只回答「这个网站有什么数据, 怎么取, 长什么样」。映射到业务模型是 `ingest/` 的事。

### 路径约定

任务文档写 `services/net.py` 时, **一律指 `src/pmhub/services/net.py`**。
测试对称地指 `tests/services/test_net.py`。

## 2. 当期任务

### 一期 · [phase-1/](phase-1/) — 建立 ID 索引基线

目标: **拿到 PMID ↔ PMCID ↔ DOI 的完整对照表, 能按任意一个反查其余两个。**

| # | 任务 | service | 依赖 | 状态 |
| --- | --- | --- | --- | --- |
| 00 | [共享传输层](phase-1/00-net.md) | `services/net.py` | — | **DONE** |
| 01 | [ID 规范化](phase-1/01-ids.md) | `services/ids.py` | — | **DONE** |
| 02 | [Europe PMC](phase-1/02-europepmc.md) | `services/europepmc.py` | 00, 01 | **DONE** |
| 03 | [PubMed 配套文件](phase-1/03-ncbi-ftp.md) | `services/ncbi_ftp.py` | 00 | **DONE** |

两个 source 都是**单文件下载**, 体积小 (342 MB / 243 MB), 当天可跑通。

### 二期 · [phase-2/](phase-2/) — 可用性、影子库、全文路由

目标: **回答「这篇在哪个公开库里有全文」**, 而不只是「有哪些 ID」。

| # | 任务 | service | 依赖 | 状态 |
| --- | --- | --- | --- | --- |
| 00 | [BitTorrent 种子解析](phase-2/00-bencode.md) | `services/bencode.py` | — | **DONE** |
| 01 | [Sci-Hub](phase-2/01-scihub.md) | `services/scihub.py` | 00, 二-02 | **DONE** |
| 02 | [Anna's Archive](phase-2/02-annas-archive.md) | `services/annas.py` | 00 | **DONE** |
| 03 | [PMC OA (S3)](phase-2/03-pmc-s3.md) | `services/pmc_s3.py` | 00 | **DONE** |
| 04 | [OpenAlex](phase-2/04-openalex.md) | `services/openalex.py` | 00 | **DONE** |
| 05 | [Unpaywall](phase-2/05-unpaywall.md) | `services/unpaywall.py` | 00 | **DONE** |
| 06 | [Semantic Scholar](phase-2/06-semantic-scholar.md) | `services/s2.py` | 00 | **DONE** |

⚠️ 一期/二期编号不对应: 一期 00/01 是编号, 二期 00 与一期 01/02 无关系。
跨期依赖写全路径 (如「二-02」指 `phase-2/02-annas-archive.md`)。

**二期实现前的实测推翻了若干任务文档里的事实**, 逐条记在各任务的
「实现后的实测更正」小节里, 其中影响方案的几条:

- **影子库的种子内部没有 DOI** —— Sci-Hub 分片的 100 个文件是
  `libgen.scimag<start>-<end>.zip` 这类 **Libgen scimag 记录号段**, 不是 DOI。
  「从种子抽 DOI」不成立, 只能给号段覆盖; DOI 到记录号的映射要 Libgen 侧的
  scimag 元数据 (AA 的 `scihub___dois-2022-02-12.7z`, 本机无 7z 解压能力)。
  已实测三处分片 (0 / 4000 万 / 8750 万) 确认是同一形态。
- **PMC S3 的「幻影行」不是「版本号异常」** —— 实测 `.319` 这个版本**真实存在**
  (`PMC9701239.319` 有 metadata、有前缀), 而 `.1` 反而不存在;
  `PMC10686310` 则是 `.1` 存在、`.319` 不存在。**版本号不单调, 不能靠阈值过滤**,
  权威判据只有「对象是否存在」(GET 的 404)。
- **AA 的 `scihub` 组 909 条 = Sci-Hub 的 876 条 + 33 条 embargo** —— 号段
  `sm_87600000-…` 起是 Sci-Hub 冻结后新增的那一段, 所以 `embargo` 是「只在 AA 上」
  的标记, 不是「种子不可用」。
- **PMC S3 的清单回 XML 而不是 JSON** —— `ListObjectsV2` 的响应要走
  `ElementTree`, 不能走 `get_json`。

**二期实测覆盖率 100%** (1784 语句 / 470 分支, 669 个测试)。

### 三期 · [phase-3/](phase-3/) — 扩展覆盖与增量

| # | 任务 | service | 依赖 | 状态 |
| --- | --- | --- | --- | --- |
| 00 | [NCBI 查询 API](phase-3/00-ncbi-eutils.md) | `services/ncbi_api.py` | 一-00 | TODO |
| 01 | [PubMed baseline](phase-3/01-pubmed-baseline.md) | `services/pubmed.py` | 一-00 | TODO |
| 02 | [arXiv](phase-3/02-arxiv.md) | `services/arxiv.py` | 一-00, 一-01 | TODO |
| 03 | [bioRxiv / medRxiv](phase-3/03-biorxiv-medrxiv.md) | `services/biorxiv.py` | 一-00, 一-01 | TODO |
| 04 | [CORE](phase-3/04-core.md) | `services/core.py` | 一-00, 一-01 | TODO |
| 05 | [OpenAIRE](phase-3/05-openaire.md) | `services/openaire.py` | 一-00, 一-01 | TODO |
| 06 | [BASE](phase-3/06-base.md) | `services/base.py` | 一-00 | TODO |
| 07 | [DOAJ](phase-3/07-doaj.md) | `services/doaj.py` | 一-00 | TODO |
| 08 | [SciELO](phase-3/08-scielo.md) | `services/scielo.py` | 一-00, 一-01 | TODO |
| 09 | [J-STAGE](phase-3/09-jstage.md) | `services/jstage.py` | 一-00 | TODO |
| 10 | [Crossref](phase-3/10-crossref.md) | `services/crossref.py` | 一-00 | TODO |

### 未建任务

| 来源 | 原因 |
| --- | --- |
| CNKI / 万方 | 商业付费墙, 无开放 API, 无可接入条件 |
| OpenLibrary / HathiTrust / Google Books | 书目级 (ISBN), 与文献 ID 图谱关联弱 |
| Kaggle arXiv 镜像 | 是 arXiv 的转载, 已在三期 02 内评估 |

## 3. 服务契约

每个 `services/*.py` 必须满足:

### 3.1 依赖约束

**允许**:

- 标准库
- `services/net.py` (一期 00)
- `services/ids.py` (一期 01)
- `services/bencode.py` (二期 00, 仅种子相关服务)
- `services/scihub.py` (二期 01, 仅 `annas.py` 复用号段解析)

⚠️ 这份白名单在测试里是 `ALLOWED_PMHUB_MODULES`。`from pmhub.services import X`
这种写法会被展开成 `pmhub.services.X` 再比对 —— 否则换一种 import 写法就能绕过。

**禁止**:

- `pmhub.core.*` / `pmhub.ingest.*` / `pmhub.cli`
- 任何提及 `work` / `holding` / UUID / SQLite 的代码
- 任何第三方库 (项目保持 `dependencies = []`)

这条约束由测试强制: 见 §5 的契约测试。

### 3.2 接口形态

- 公开 API 只收发 **模块自己的 frozen dataclass** 与基本类型
- **不返回裸 `dict`**、不返回 `sqlite3.Row`
- **不返回统一的「ID 多元组」** —— 返回该站的原生记录 (忠实反映源的结构)。
  映射到业务模型是 `ingest/` 的职责, 不是 service 的
- 命名与源保持一致 (源的字段叫 `pmcid` 就叫 `pmcid`, 不要改名成 `pmc_id`)
- ⚠️ **`work` 是禁用标识符** (契约 §3.1 用整词匹配强制)。OpenAlex 的实体本身就叫
  `works`, 但类名用 `OAWork` / `OAIds` 绕开 —— 保留源语义的同时不引入业务词汇

### 3.3 状态与副作用

- service **本身无状态**, 可安全并发调用
- **不写文件**, 唯一例外是 `net.py` 的 `.part` 断点文件与 `data/` 下的配额计数器
- **不读环境变量** (凭据/邮箱等由调用方传入参数)
- 不 `print`, 用 `logging`

### 3.4 错误

- 统一抛 `services.net` 定义的错误类型 (见 [一期 00](phase-1/00-net.md#4-错误类型))
- 不吞异常, 不返回 `None` 表示失败

### 3.5 时间

- 一律 `datetime.now(UTC)`, 不用 naive datetime
  (ruff `DTZ` 规则 + `filterwarnings = ["error"]`)

## 4. 每个任务的文档结构

```
1. 目标        这个 service 提供什么
2. 范围        做什么 / 不做什么
3. 接口草案    dataclass 与函数签名 (设计, 非实现)
4. 源的事实    引用 docs/sources/*.md, 不重复
5. 依赖        依赖哪些任务 (跨期写全路径)
6. 验收标准    可验证的完成条件 (复选框)
7. 风险与未知  可能推翻方案的点
```

⚠️ **§3 是设计草案, 不是最终接口** —— 实测结论与草案冲突时以实测为准,
但**必须把冲突写进 §7** (原文档错在哪、实测是什么、代码为什么长这样)。
二期的七个模块全部有这类小节, 这是「文档随实现演进」的落点。

## 5. 测试要求

| 层级 | 要求 |
| --- | --- |
| 解析逻辑 | **全部离线**, 用 fixture 字节, 不碰网络。CI 无网络必须能过 |
| 纯函数 | `ids.py` / `bencode.py` 逐个边界 |
| 契约测试 | **自动扫描 `src/pmhub/services/`**: import 黑名单 / 白名单, 零第三方依赖, 不 print, 不读环境变量, 无业务词汇, 只有 `net.py` 能碰网络栈 |
| 网络调用 | 不打网络; 传输层是**结构性接口** (`net.HttpTransport`), service 可以收到一个只实现所需方法的假实现 |

契约测试是这套架构的关键保障 —— 靠人自觉不引业务模块是不可靠的。
它同时**防住了「测试打真网络」**: 只要某个 service 绕过 `net.py` 自己 import
`urllib.request`, 契约测试立刻失败。

⚠️ **service 收的是路径而不是绝对 URL** (如 `/pub/pmc/PMC-ids.csv.gz`) ——
origin 由端点提供。写成绝对 URL 会绕过端点策略, 且测试注入的本地服务端拦不住它。
契约测试因此把 `urllib.request` 也列进了黑名单 (`urllib.parse` 只是字符串处理,
不在其列)。

## 6. 通用事实 (所有任务共用)

以下结论来自 [../docs/](../docs/README.md), 各任务不再重复:

- **限流额度** 见 [../docs/fetch.md](../docs/fetch.md#1-限流额度汇总)
  —— 但注意: 批量下载**不需要限速**, 主控制是并发。见
  [一期 00 §3](phase-1/00-net.md#两个旋钮的分工-关键设计点)
- **反爬与网关状况** 见 [../docs/fetch.md](../docs/fetch.md#2-反爬与网关状况-实测)
- **断点续传约定** 见 [../docs/fetch.md](../docs/fetch.md#5-断点续传)
- **请求身份要求** 见 [../docs/fetch.md](../docs/fetch.md#6-请求身份)
- **工具链约束** (`ALL` / `DTZ` / `S608` / `T201`) 见
  [../docs/environment.md](../docs/environment.md#4-工具链)
- **磁盘布局** (`/tmp` 是 tmpfs) 见
  [../docs/storage.md](../docs/storage.md#5-磁盘布局)
