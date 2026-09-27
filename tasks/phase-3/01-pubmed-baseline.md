# 01 · PubMed baseline 与 updatefiles

> `services/pubmed.py` · 状态 **N/A (已评估, 不实施)** · 依赖: [00 net](../phase-1/00-net.md)
> 三期, **不实施**。72 GB 换 ID 映射, 而 EPMC 那份 342 MB 已覆盖。见 §7。

## 1. 目标

提供 PubMed baseline (`pubmed26nNNNN.xml.gz`) 与 updatefiles 的取数能力,
抽取每条记录的 `<ArticleIdList>`。

## 2. 范围

### 做

- baseline 目录列举 (1334 个文件 + `.md5`)
- updatefiles 目录列举 (增量)
- **轻量** XML 抽取: 只取 `<ArticleIdList>`, 不做完整建模
- `id_list.txt.gz` / `deleted.pmids.gz` 的取数

### 不做

- **不做完整 PubMed XML 建模** (摘要 / MeSH / 作者 / 期刊) —— 若真要摘要,
  优先用 EPMC 的 `PMCLiteMetadata.tgz` (**1.83 GB** vs 本文的 **72 GB**)
- 不应用更新 (按序 apply 是 `ingest/` 的职责)
- 不解析 `pii` 为独立 scheme (`pii` 是出版商内部 ID, 无跨库作用)

## 3. 接口草案

```python
FTP_PUBMED = "https://ftp.ncbi.nlm.nih.gov/pubmed"


@dataclass(frozen=True, slots=True)
class PubmedIds:
    """一条 PubMed 记录里的全部 ArticleId。"""

    pmid: str
    doi: str | None
    pmc: str | None
    pii: str | None


def list_baseline(http: HttpClient) -> tuple[str, ...]:
    """列举年度 baseline 文件名 (实测 1334 个)。"""


def list_updatefiles(http: HttpClient) -> tuple[str, ...]:
    """列举增量文件名 (实测 304 个)。"""


def iter_article_ids(
    http: HttpClient, filename: str, *, limit: int | None = None
) -> Iterator[PubmedIds]:
    """从单个 XML.gz 流式抽取 ArticleIdList。"""


def fetch_id_list(http: HttpClient, *, limit: int | None = None) -> Iterator[str]:
    """全 PMID 清单 (5.4 MB)。"""


def fetch_deleted_pmids(http: HttpClient) -> frozenset[str]:
    """已删除的 PMID 集合 (3 MB)。"""
```

## 4. 源的事实

### baseline

| 项 | 值 |
| --- | --- |
| URL | `FTP_PUBMED/baseline/` |
| 文件 | `pubmed26n0001.xml.gz` … `pubmed26n1334.xml.gz`, 1334 个 + 1334 个 `.md5` |
| 总大小 | **54.29 GB** (gzip 后; 单文件 10.5–89 MB, 中位 40.9 MB) |
| 单文件记录数 | 恰好 **30,000** 条 `<PubmedArticle>` |
| 发布 | 每年 12 月 |

### updatefiles

| 项 | 值 |
| --- | --- |
| URL | `FTP_PUBMED/updatefiles/` |
| 编号 | 续接 baseline, `pubmed26n1335.xml` 起 |
| 实测 | 304 个文件共 **18.08 GB**, 最早 2026-01-30, 最新 2026-09-25 |
| 频率 | 通常每天 1–3 个文件 (实测某天最多 15 个) |

### 配套文件

| 文件 | 大小 | 说明 |
| --- | --- | --- |
| `id_list.txt.gz` | 5,392,431 B | 全 PMID 清单 (2026-09-25 更新) |
| `deleted.pmids.gz` | 3,016,106 B | 删除的 PMID |
| `J_Medline.txt` / `jourcache.xml` | — | 期刊表 (含 NLM ID / ISSN) |

### XML 里的 ID 分布 (实测约 2 万条样本)

| IdType | 次数 |
| --- | --- |
| `pubmed` | 15,639 |
| `doi` | 3,026 |
| `pii` | 959 |
| `pmc` | 377 |

**PMID 全覆盖, DOI 部分覆盖, PMCID 仅对有 PMC 版本的部分。**

完整事实见 [../../docs/sources/pubmed.md](../../docs/sources/pubmed.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO

**不依赖 [01 ids](../phase-1/01-ids.md)**: 返回原生字段, 归一由 `ingest/` 负责。

## 6. 验收标准

- [ ] `iter_article_ids` 对**非 `<PubmedArticle>` 元素** (如 `<PubmedBookArticle>`)
      不报错, 跳过即可
- [ ] 未带 `pmc` 的记录的 `pmc` 字段为 `None`
- [ ] `.md5` 文件可用于校验下载
- [ ] 解析用 `xml.etree.ElementTree` 的 `iterparse` 增量模式, **不整文件载入内存**
- [ ] 全部测试离线, 用 gz fixture

## 7. 风险与未知

### 72 GB 换来的东西已被覆盖

一份对比:

| 来源 | 体积 | 给什么 | 频率 |
| --- | --- | --- | --- |
| baseline + updatefiles | **72 GB** | PMID / 部分 DOI / 部分 PMCID | 年度 + 每日 |
| EPMC `PMID_PMCID_DOI.csv.gz` | **342 MB** | PMID / PMCID / DOI (**4235 万行**) | 每月 |
| NCBI `PMC-ids.csv.gz` | **243 MB** | 同上 + MID + 书目 | **每日** |

体积比 **1/200**, 而 ID 覆盖是**超集**。

**唯一独有的东西**: `<PubmedBookArticle>` (书籍章节)、MeSH、摘要、作者、资助信息。

→ **除非明确需要这些字段, 否则不实施。** 保留任务文档是为了记录「已评估且为何不做」。

### `pmc` IdType 的取值形态未确认

是 `PMC4221854` 还是裸数字 `4221854`? **实测样本只统计了出现次数。**
实现前需取一个真实 XML 确认 —— 这决定 `ingest/` 是否需要补 `PMC` 前缀。

### updatefiles 的应用顺序

官方明确 **必须按序 apply** (含新增 / 修订 / 删除)。而 `deleted.pmids.gz` 已单独提供
删除列表。**两者是否需要都处理** 需在 `ingest/` 设计时定。

### FTP vs HTTPS

实测 HTTPS 可用。README 要求「用有效邮箱作 FTP password」是 FTP 协议惯例,
HTTPS 下应改为 User-Agent 里带邮箱。**实现时确认 NCBI 对 HTTPS 是否也做此要求。**
