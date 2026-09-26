# 一期 · PubMed 配套文件

> `services/ncbi_ftp.py` · 状态 **DONE** · 依赖: [00 net](00-net.md)
> 每日更新的 PMC-ids.csv.gz 与删除记录。体积小, 适合做增量维护。

## 1. 目标

提供 NCBI FTP 上两个小文件的取数能力 —— **不含 PubMed baseline** (在三期):

1. `PMC-ids.csv.gz` (243 MiB) —— PMCID ↔ PMID ↔ DOI + **MID** + 书目字段, 每日更新
2. `deleted.pmids.gz` (3 MB) / `id_list.txt.gz` (5.4 MB) —— PMID 清单与删除记录

## 2. 范围

### 做

- `PMC-ids.csv.gz` 流式解析 (12 列)
- `deleted.pmids.gz` / `id_list.txt.gz` 解析
- 下载地址与更新判断 (与前一天对比)

### 不做

- **不做 PubMed baseline / updatefiles** —— 见
  [三期 01](../phase-3/01-pubmed-baseline.md), 72 GB 且 ID 覆盖已被 EPMC 覆盖
- 不做完整 PubMed XML 建模 (摘要 / MeSH / 作者)
- 不应用更新 (那是 `ingest/` 的职责) —— 这里只负责取到与解析

## 3. 接口草案

```python
FTP_PMC = "https://ftp.ncbi.nlm.nih.gov/pub/pmc"


@dataclass(frozen=True, slots=True)
class PmcIdRow:
    """PMC-ids.csv.gz 的一行 (12 列)。"""

    journal_title: str
    issn: str
    eissn: str
    year: str
    volume: str
    issue: str
    page: str
    doi: str | None
    pmcid: str | None
    pmid: str | None
    manuscript_id: str | None
    release_date: str  # 实测取值含 'live', 不是 ISO 日期


def iter_pmc_ids(http: HttpClient, *, limit: int | None = None) -> Iterator[PmcIdRow]:
    """流式遍历 PMC-ids.csv.gz。"""


def fetch_deleted_pmids(http: HttpClient) -> frozenset[str]:
    """取已删除的 PMID 集合 (3 MB)。"""


def fetch_id_list(http: HttpClient, *, limit: int | None = None) -> Iterator[str]:
    """取全 PMID 清单 (5.4 MB)。"""


def last_modified(http: HttpClient, path: str) -> datetime:
    """读 Last-Modified, 用于判断是否需要重下。"""
```

## 4. 源的事实

### `PMC-ids.csv.gz`

| 项 | 值 |
| --- | --- |
| URL | `FTP_PMC/PMC-ids.csv.gz` |
| 大小 | 255,054,255 B (243 MiB) |
| 行数 | 12,466,341 |
| 更新 | **每日** (另有 `_PMC-ids.csv.gz` 是前一天) |
| 表头 | `Journal Title,ISSN,eISSN,Year,Volume,Issue,Page,DOI,PMCID,PMID,Manuscript Id,Release Date` |

样例行:

```
Breast Cancer Res,1465-5411,1465-542X,2000,3,1,55,10.1186/bcr271,PMC13900,11250746,,live
```

**与 Europe PMC 那份的分工**:

| | EPMC `PMID_PMCID_DOI.csv.gz` | 这份 `PMC-ids.csv.gz` |
| --- | --- | --- |
| 行数 | **4235 万** (含非 PMC 的 MED 记录) | 1246 万 (纯 PMC 文章) |
| 更新 | 每月 1 日覆盖 | **每日** |
| MID | ❌ | ✅ |
| 书目字段 (卷/期/页/ISSN) | ❌ | ✅ |

两份都拉, 互补。

**⚠️ `Release Date` 列实测取值是 `live` 而不是日期** ——
不要按日期强转, 先枚举取值。

出处: [../../docs/sources/pmcid-csv.md](../../docs/sources/pmcid-csv.md)

### 配套文件

| 文件 | 大小 | 说明 |
| --- | --- | --- |
| `id_list.txt.gz` | 5,392,431 B | 全 PMID 清单 (2026-09-25 更新) |
| `deleted.pmids.gz` | 3,016,106 B | 删除的 PMID |
| `J_Medline.txt` / `jourcache.xml` | — | 期刊表 (含 NLM ID / ISSN) |

## 5. 依赖

- [00 net](00-net.md) —— 全部网络 IO

**不依赖 [01 ids](01-ids.md)**: 返回原生字段, 归一由 `ingest/` 负责。

## 6. 验收标准

- [x] `iter_pmc_ids(limit=1_000_000)` **下载量 < 25 MB**
      (真打实测 **12.98 MB**, 4.6 s)
- [x] `manuscript_id` 为空的行 (多数) 正确产出 `None`
- [x] `release_date` 保留原始字符串 (`live` 不被转成日期)
- [x] `fetch_deleted_pmids` 返回 `frozenset[str]`, 实测 **1,255,585** 条 (1.6 s)
- [x] 全部测试离线, 用 gz fixture

### 实现前全量复核修正的事实 (重要)

**两个小清单的 URL 在原任务文档里是错的**。实测:

| 文件 | 原文档写的 | 实测 |
| --- | --- | --- |
| `PMC-ids.csv.gz` | `/pub/pmc/PMC-ids.csv.gz` | ✅ 正确 |
| `deleted.pmids.gz` | `/pub/pmc/deleted.pmids.gz` | ❌ **404**, 实际在 `/pubmed/deleted.pmids.gz` |
| `id_list.txt.gz` | `/pub/pmc/id_list.txt.gz` | ❌ **404**, 实际在 `/pubmed/id_list.txt.gz` |

`/pub/pmc/` 目录实测只剩 `PMC-ids.csv.gz` / `_PMC-ids.csv.gz` / `readme.txt`
(readme 说明旧的打包文件 2026-08 起全部移除, 转到 PMC Cloud Service)。

**`id_list.txt.gz` 不是「全 PMID 清单」**, 实测 1,971,826 行里有四种形态:
纯数字 1,630,721 / `数字+R` 316,145 / `数字+A` 24,960 / 16~17 位数字 378,563。
且**不是 4000 万条的 PMID 全集** (新 PMID 不在其中; PMC13900 的 PMID `11250746`
实测也不在)。它只覆盖旧记录 —— **「用它与 EPMC diff 求增量」这个用法不成立**,
增量策略要在 `ingest/` 重新设计。service 只做 IO 与切行, 形态判断交给上层。

**`deleted.pmids.gz`** 实测 1,255,585 行全部为纯数字 (2893 ~ 42,762,072)。

## 7. 风险与未知

### `Release Date` 的取值集合未枚举

实测只看到 `live`。**其他取值形态未知** —— 可能是日期、可能是别的状态词。
实现前先跑一遍全量统计该列的去重值。

### 每日更新要不要跟

这份文件每日更新 (243 MiB)。但**一期只需要建一次基线**, 每日跟新的价值取决于
`ingest/` 是否实现了增量水位线。

**建议**: 一期只建基线; 每日跟新等 `ingest/` 的增量机制就绪后再开。
跟新的成本是每天 243 MiB 下载 + 1246 万行 UPSERT (实测 UPSERT 约 140 万行/秒,
即约 9 秒 —— **写不是瓶颈, 下载是**)。

### 与 EPMC 的冲突处理

两份文件对同一个 PMCID 可能给出不同的 PMID 或 DOI (上游数据不同步)。
**冲突时以哪份为准, 需在 `ingest/` 定规则** —— 这属于业务决策, 不在本 service 范围。

建议: 以 EPMC 为主 (行数多、覆盖面广), 这份只用于补 MID 与每日增量。
