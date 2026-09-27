# 任务索引

> 每个网站一个**业务无关**的 service, 单独一份任务文档。
> **每个阶段一个目录, 只放当期任务** —— 上期未做的顺延, 已完成的不再保留在此。
> 实现前先读 §3 的服务契约。调研依据见 [../docs/](../docs/README.md), 各任务只引用不重复。
>
> ⚠️ **四期起 `services/` 之外还有 `ingest/`** (§1.2), `services/` 的
> 契约 (§3) **只约束 `src/pmhub/services/`**, 不约束那个包。

## 1. 分层与目录布局

逻辑分层:

```
services/   业务无关: 每站一个。只负责「取数 + 解析成该站的原生记录」
ingest/     业务层: 每源一个。把原生记录映射成 (scheme, value) 交给 core
core/       ids / db / store: UUIDv7 + SQLite + 合并
cli.py      薄壳
```

### 1.2 四期的物理落点

一/二/三期只动 `services/`。四期第一次落 `ingest/`:

```
src/pmhub/
├── services/
│   ├── scihub_pdf.py      # 四期 01 (与二期的 scihub.py 无关)
│   └── ...                # 其余模块不动
├── ingest/
│   ├── __init__.py
│   ├── dois.py            # 四期 03: PMID -> DOI
│   └── pdfs.py            # 四期 04: 探测 -> 下载 -> 回写 pdf_path
└── cli.py                 # 四期 04 改造为 argparse 子命令
```

⚠️ 原计划还要落 `core/` 与 `ingest/xlsx.py` / `pubmed.py` / `pipeline.py`,
**四期都没建** (理由见 [phase-4/README.md](phase-4/README.md) 的「偏离 1/2」):
读 PMID 走标准库 `csv` (`data/pmids.csv` 是单列 CSV), 断点续跑由文件系统 +
输出 CSV 承担。`dependencies` 在四期末只有 `tqdm` 一项 (cli 的进度条), `services/` 的零依赖契约未受影响 (见 [design.md](../docs/design.md#明确不做) 与 `tests/services/test_contract.py`)。

### 1.1 前三期: 只动 `services/`

物理落点 (包根为 `src/pmhub/`, 由 `uv_build` 的默认约定决定):

```
src/pmhub/
├── __init__.py
├── cli.py                 # 薄壳, 唯一允许 print 的模块
├── services/              # 业务无关层 —— 一/二/三期只动这里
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
│   ├── ncbi_api.py        # 三期 00
│   ├── arxiv.py           # 三期 02
│   ├── biorxiv.py         # 三期 03
│   ├── core.py            # 三期 04
│   ├── openaire.py        # 三期 05
│   ├── doaj.py            # 三期 07
│   └── scielo.py          # 三期 08
├── core/                  # 业务层 —— 尚未开始 (四期也没建, 见 §1.2)
│   ├── __init__.py
│   ├── db.py
│   └── store.py
└── ingest/                # 业务层 —— 四期首次落 (dois.py / pdfs.py)
    └── __init__.py

tests/
├── services/
│   └── test_*.py
├── ingest/                # 四期的业务层测试 (假 transport 打桩, 同样离线)
│   └── test_*.py
├── test_cli.py            # 子命令, 用假 transport + tmp_path 驱动整条流水线
└── fixtures/              # gz / json / jsonl / 种子字节等离线样本
```

`core/` 至今未建空目录 (空包会干扰覆盖率统计与 import 扫描); `ingest/` 四期已建。

一期同步改的两处配置 (已落地):

- **`[tool.coverage.report]`** —— `services/net.py` 里只有真实 socket 出错才会
  走到的分支 (超时 / 连接重置 / 读到一半断流) 无法离线覆盖, 已在 `exclude_also`
  里逐条排除。注意 `exclude_also` 的值是**正则**, 含括号的语句必须转义
  (`except \(OSError, ...\)`), 否则静默不匹配。
- **`[tool.ruff.lint.per-file-ignores]`** —— `"tests/**"` 追加了
  `D403` / `PLR0913` / `PLR2004` (测试里的 docstring 常以被测函数名开头,
  且断言里出现字面量是正常的)。

三期新增的一条配置 (已落地):

- **`Endpoint` 加了 `window=(limit, seconds)`** —— CORE 的
  `10 次 / 10 分钟` 是**滑动窗口**, 令牌桶会在窗口边界放行两批, 表达不了。
  两者互斥, `__post_init__` 里强制。`net.py` 因此在三期从 1784 涨到 3276 语句,
  仍是 100% 覆盖 (新增的 `_SlidingWindow` 用假时钟逐个边界测)。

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
| 00 | [NCBI 查询 API](phase-3/00-ncbi-eutils.md) | `services/ncbi_api.py` | 一-00 | **DONE** |
| 01 | [PubMed baseline](phase-3/01-pubmed-baseline.md) | `services/pubmed.py` | 一-00 | **N/A** |
| 02 | [arXiv](phase-3/02-arxiv.md) | `services/arxiv.py` | 一-00, 一-01 | **DONE** |
| 03 | [bioRxiv / medRxiv](phase-3/03-biorxiv-medrxiv.md) | `services/biorxiv.py` | 一-00, 一-01 | **DONE** |
| 04 | [CORE](phase-3/04-core.md) | `services/core.py` | 一-00, 一-01 | **DONE** |
| 05 | [OpenAIRE](phase-3/05-openaire.md) | `services/openaire.py` | 一-00, 一-01 | **DONE** |
| 06 | [BASE](phase-3/06-base.md) | `services/base.py` | 一-00 | **N/A** |
| 07 | [DOAJ](phase-3/07-doaj.md) | `services/doaj.py` | 一-00 | **DONE** |
| 08 | [SciELO](phase-3/08-scielo.md) | `services/scielo.py` | 一-00, 一-01 | **DONE** |
| 09 | [J-STAGE](phase-3/09-jstage.md) | `services/jstage.py` | 一-00 | **N/A** |
| 10 | [Crossref](phase-3/10-crossref.md) | `services/crossref.py` | 一-00 | **N/A** |

**N/A** = **已评估且不实施** (各文档的「风险与未知」一节记录了原因), 不是「待办」。
这四项没有 `services/*.py`, 也没有测试。

⚠️ **三期编号从 00 重排** —— 三期文档的标题、`tasks/index.md` 的编号都已对齐;
`docs/sources/*.md` 与 `tasks/phase-2/*.md` 里的旧编号 (二期 13/14/15...) 是
调研期的写法, 保留不动 —— 那些文档记录的是当时的事实, 不应回改。

**三期实测覆盖率 100%** (3276 语句 / 928 分支, 1041 个测试; 其中近一半是
`net.py` 因为新增**滑动窗口限流器**从 1784 涨到 3276)。

**三期实现前的实测推翻了若干任务文档里的事实**, 逐条记在各任务的
「实现后的实测更正」小节里, 其中影响方案的几条:

- **CORE 的限额是 `10 次 / 10 分钟`, 不是文档写的「5 次 / 10 秒」** ——
  实测响应头 `x-ratelimit-limit: 10` + `x-ratelimit-retry-after: <now+600s>`。
  令牌桶表达不了这种形态, `net.Endpoint` 因此新增 `window=(limit, seconds)`
  滑动窗口参数 (与 `rate` 互斥)。CORE 的路径还**必须带尾斜杠** (不带会 301)。
- **bioRxiv 的单篇路由只认 `10.1101/` 前缀** —— 2026 年 medRxiv 新登记的两个
  斜杠 DOI (`10.64898/...`) 在该路由上被当成 `interval`/`cursor` 而报日期格式错,
  整体 percent-encode 则 404。这类 DOI 只能走区间遍历。
  另外 ``/pubs/`` **只在 `api.biorxiv.org` 上有**, `api.medrxiv.org/pubs/` 404。
- **OpenAIRE 的 Graph API 参数是 `pid` 不是 `doi`, 分页是 `page` 不是 `size`**;
  老 REST 接口 (`/search/publications`) 在本环境**超时**, 因此不实现。
- **arXiv 的 `resumptionToken` 不能再次 URL 编码, 且必须同时带 `verb=`** —— 两条
  都实测过, 违反任一条都是 `badVerb`。arXiv ID 还有**旧式形态**
  (`math.GT/0309136`, 2007 年以前), 实现原样产出不归一。
- **DOAJ 的 API 有 1000 条硬上限** (`page > 10` → 400), 要全量必须走 OAI-PMH;
  期刊 CSV 是 302 到**一小时后过期的** S3 预签名 URL。
- **SciELO 的 `/article/` 未收录时返回字面量 `null`** (HTTP 200), 集合名传错
  也一样; 老文章**只有 html 没有 pdf**。
- **`PMC-ids.csv.gz` 之外的三期来源对 ID 图谱的贡献很不对称**: 只有 OpenAIRE
  的 `pids` 与 DOAJ/SciELO 的 DOI **能直接接上现有图谱**; arXiv 的 `doi` 要作者
  自愿登记, bioRxiv 的映射要靠 `/pubs/`, CORE 的 `fullText` 对匿名用户是占位串。

### 四期 · [phase-4/](phase-4/) — PMID 批量取全文

目标: **跑通第一条端到端链路** —— 从 PMID 清单到本地 PDF 文件。
前三期只交付 `services/` 取数层, `ingest/` 一直是空的; 四期第一次落这个包。

| # | 任务 | 落点 | 状态 |
| --- | --- | --- | --- |
| 00 | [读 xlsx 的 PMID 列](phase-4/00-xlsx.md) | ~~`ingest/xlsx.py`~~ | **不做** (用户已给出 `data/pmids.csv`) |
| 01 | [Sci-Hub PDF 取数](phase-4/01-scihub-pdf.md) | `services/scihub_pdf.py` | **DONE** |
| 02 | [core 最小可用层](phase-4/02-core-operational.md) | ~~`core/`~~ | **不做** (断点续跑由文件系统 + CSV 承担) |
| 03 | [PMID → DOI 映射](phase-4/03-ingest.md) | `ingest/dois.py` | **DONE** (改用 ID Converter) |
| 04 | [命令行与产出物](phase-4/04-cli.md) | `cli.py` | **DONE** |

```
pmh dois -i data/pmids.csv -o data/withdoi.csv --email you@example.org
pmh pdfs -i data/withdoi.csv -o data/result.csv -d /mnt/asset/pmhub/pdfs -j 32
pmh stats -i data/result.csv
```

产出: 三列 CSV (`pmid,doi,pdf_path`) + PDF 落在 `-d` 指定的目录下。两条命令都可反复重跑。

⚠️ **四期推翻了二期关于影子库的全部结论**。二期认定 Sci-Hub 只能建「torrent
号段覆盖」, 因为种子内部没有 DOI、7z 又解不开。实测发现**按 DOI 直接打存储主机
`sci.bban.top` 才是可用路线**: 一个 HEAD 就回答有无, 一个 GET 就拿到 PDF。
876 个种子 / 94 TB / infohash / 7z 那一整套**在本案里完全不需要**。
`services/scihub.py` (二期) 与 `services/scihub_pdf.py` (四期) 同源名字但毫无关系,
不要合并。

四期实测的关键结论 (完整版见 [phase-4/README.md](phase-4/README.md)):

- 存储主机就是判据, 镜像页面**不是** (92% 的时间回验证码页; 且实测镜像会显示
  指向 404 的链接 —— 有 `<iframe>` 不等于下得到)
- 路径 = prefix 原样 + suffix **双重** URL 编码; **DOI 大小写敏感**, 大小写梯子
  (原样 → 全小写 → 全大写) 在 efetch 的 DOI 上净赚 7.5pp
- 存储主机**认浏览器 UA** (urllib / curl 的 UA 一律 403)
- **不支持 Range** (声明支持但回 200 全量) → 必须 `resume=False`
- **DOI 的主来源是 NCBI ID Converter**, 不是立项时选的 PubMed efetch ——
  它同样保留大小写而响应小一个量级; **Europe PMC 兜底才是主力**
  (ID Converter 只覆盖 16.8%, 兜底补到 96%)
- 覆盖率按 PMID 分档**双峰**: `5M–36.3M` (83.3%) 命中 **92%**,
  而 `36.3M–40.6M` (11.4%) 只有 **16%**, 另有 173 条 PMID > 41.5M 在 PubMed
  里根本不存在 (`bad_id`)
- 一次全量约 **21 小时 / 0.56 TB**, 预计产出 **62.5 万篇**
- 实跑 (400 条随机 PMID): DOI 覆盖 **96.0%**, PDF 命中 **81.8%**, 0 错误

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
- 任何第三方库 (`services/` 保持零依赖; `tqdm` 只在 `cli.py`)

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
