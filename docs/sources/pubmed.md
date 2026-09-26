# PubMed baseline 与 daily update

> 对应模块: `sources/pubmed.py`。**二期, 优先级低** —— ID 覆盖已被 Europe PMC 覆盖。

## 1. 入口

| 内容 | URL |
| --- | --- |
| 年度 baseline | `https://ftp.ncbi.nlm.nih.gov/pubmed/baseline/` |
| 每日增量 | `https://ftp.ncbi.nlm.nih.gov/pubmed/updatefiles/` |

README 要求 **用有效邮箱作为 FTP password** `[文档]`。

## 2. 规模 (实测解析目录 listing)

| 项 | 值 |
| --- | --- |
| 2026 版 baseline | `pubmed26n0001.xml.gz` … `pubmed26n1334.xml.gz` |
| 文件数 | **1334 个 `.xml.gz` + 1334 个 `.md5`** |
| 全量大小 | **54.29 GB** (gzip 后) |
| 单文件 | 10.5 MB – 89 MB, 中位 **40.9 MB** |
| 样例 | `pubmed26n0001.xml.gz` = 19,683,003 B; `pubmed26n0500` = 29.8 MB |
| 记录数 | 单文件恰好 **30,000 条** `<PubmedArticle>` |
| 总计 `[推测]` | 1334 × 30,000 ≈ **4,002 万条** (与 README "4000 万+" 吻合) |

## 3. daily update (实测)

- baseline 之后每天增量, 编号续接 `pubmed26n1335.xml` 起
- 含**新增 / 修订 / 删除**, **必须按序应用**
- 实测当前 updatefiles **304 个 `pubmed26nXXXX.xml.gz` (1335–1638) 共 18.08 GB**
- 最早 2026-01-30, 最新 2026-09-25
- 通常每天 1–3 个文件 (实测某天最多 15 个)

baseline (54.29 GB) + 至今 updatefiles (18.08 GB) ≈ **72 GB**。

## 4. XML 里的 ID (实测)

`<ArticleIdList><ArticleId IdType="...">`, 实测 IdType 分布 (约 2 万条样本):

| IdType | 出现次数 |
| --- | --- |
| `pubmed` | 15,639 |
| `doi` | 3,026 |
| `pii` | 959 |
| **`pmc`** | **377** |

即 **PMID 全覆盖, DOI 部分覆盖, PMCID 仅对有 PMC 版本的部分**。

`pii` 是出版商内部 ID, 无跨库作用, **不纳入 scheme**。

## 5. 配套文件 (实测 HTTP 头)

| 文件 | 大小 | 更新 |
| --- | --- | --- |
| `id_list.txt.gz` | 5,392,431 B | 2026-09-25, 全 PMID 清单 |
| `deleted.pmids.gz` | 3,016,106 B | 删除的 PMID |
| `J_Medline.txt` / `jourcache.xml` | — | 期刊表 (含 NLM ID / ISSN) |
| `xmlprovidernames.txt` | — | — |

## 6. 为什么优先级低

`pubmed` 的 PMID / DOI / 部分 PMCID **全部已被 Europe PMC 的
`PMID_PMCID_DOI.csv.gz` (342 MiB) 覆盖**, 而后者体积只有 1/200。

只有以下需求才值得拉这 72 GB:
- 需要摘要 / MeSH 主题词 / 作者单位等**书目字段** (EPMC 的 `PMCLiteMetadata.tgz`
  1.83 GB 也能给, 更省)
- 需要 PMID 的**精确删除记录** (`deleted.pmids.gz`, 3 MB 单下即可)
- 需要「按 PubMed 口径」核验数量

**建议**: 若只要 ID 映射, 跳过 baseline; 若要摘要, 优先用 EPMC 的
`PMCLiteMetadata.tgz`。
