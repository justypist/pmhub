# 预印本: arXiv / bioRxiv / medRxiv

> 对应模块: `services/arxiv.py` / `services/biorxiv.py`。**二期**。

## 1. arXiv OAI-PMH (元数据, 免费匿名)

| 项 | 实测值 |
| --- | --- |
| baseURL | `https://oaipmh.arxiv.org/oai` (旧 `http://export.arxiv.org/oai2` 301 到此) |
| protocolVersion | 2.0 |
| earliestDatestamp | 2005-09-16 |
| granularity | `YYYY-MM-DD` |
| deletedRecord | `persistent` |
| 单页 | **1300 条** + resumptionToken (形式 `skip=N`, 带 expirationDate) |
| ListSets | 可用 (physics / math / cs / q-bio / q-fin / stat / eess 及子类) |
| 更新 | 每日 |

### metadataPrefix (实测)

| prefix | 内容 |
| --- | --- |
| `oai_dc` | Dublin Core |
| `arXiv` | 含 `<id>` (= arXiv ID)、`<doi>`、`<journal-ref>` |
| `arXivOld` | 旧格式 |
| `arXivRaw` | 含版本、size |

实测 cs 集里确有 `<doi>10.1016/j.newast.2005.04.002</doi>` 与 `<journal-ref>`,
**但这是作者自行登记才有的, 覆盖率不保证**。

### 规模 (实测 stats 页, 2026-09-26)

| 指标 | 值 |
| --- | --- |
| 累计投稿 | **3,182,778** |
| 可获取文章 | 3,185,209 |
| 月投稿 | 约 3 万 (2026-09: 30,268) |

全量 harvest 约 2500 次请求, 约 3 GB, **成本极低** —— 是获取 arXiv ID 最省的途径。

官方文档称 OAI-PMH 是 *"bulk-download 或保持 arXiv metadata 最新的首选方式"*。

## 2. arXiv 全文 S3

| 项 | 值 |
| --- | --- |
| bucket | `arxiv`, us-east-1, **Requester Pays** |
| 匿名访问 | ❌ `Anonymous users cannot invoke requests against Requester Pays buckets` |
| PDF | `pdf/arXiv_pdf_{yymm}_{seq}.tar`, 每包约 **500 MB** |
| PDF 全量 | 约 **2.7 TB** (截至 2023-03), 月增约 100 GB |
| 源码 | `src/arXiv_src_{yymm}_{seq}.tar`, 每包约 500 MB |
| 源码全量 | 约 2.9 TB (截至 2023-03) |
| 总计 `[文档]` | *"The complete set of files as of April 2025 is about 9.2 TB"*, 月增约 100 GB |
| manifest | `pdf/arXiv_pdf_manifest.xml` / `src/arXiv_src_manifest.xml` |
| manifest 字段 | `content_md5sum, filename, first_item, last_item, md5sum, num_items, seq_num, size, timestamp, yymm` |
| 更新 | *"approximately monthly"* |

**需要自有 AWS 账号 + 在命令里开启 requester-pays** (`--request-payer requester`)。

### 许可 (官方 OAI Identify 原文)

```
dataPolicy: "Full-content harvesting not permitted (except by special arrangement)"
```

站点说明: 多数文章用 arXiv 默认许可 = 授予 arXiv 永久非独占分发权,
**但不等于授予你再分发权**; *"If you build indexes or tools based on the full-text,
you must link back to arXiv for downloads"*。只有少部分文章是 CC 许可。

另有 Kaggle 数据集 `Cornell-University/arxiv` 约 **1.1 TB** (官方文档列为全文获取途径之一)。

## 3. bioRxiv / medRxiv

### S3 (全文)

| 项 | 值 |
| --- | --- |
| bucket | `s3://biorxiv-src-monthly` (bioRxiv) / `s3://medrxiv-src-monthly` (medRxiv) |
| 区域 | us-east-1, **Requester Pays**, 匿名 403 |
| 结构 | `Back_Content/Batch_[nn]` + `Current Content/<月份名>` (如 `July_2019`) |
| 文件形态 | 每篇一个 `.meca` (zip), 内含 `manifest.xml` + `content/` (PDF + 全文 XML + 图片 + 补充材料) |
| 更新 | *"deposited each month, delivery completing typically a few days into the new month"* |

### API (元数据, 免费匿名)

| 端点 | 每页 | 内容 |
| --- | --- | --- |
| `/details/{server}/{interval}/{cursor}` | 30 | `doi, title, authors, author_corresponding, date, version, type, license, category, jatsxml, abstract` |
| `/pubs/{server}/{interval}/{cursor}` | 100 | **预印本 DOI ↔ 正式发表 DOI 映射** |
| `/details/{server}/{DOI}/na/{format}` | 1 | json / html / **xml (OAI-PMH 输出)** |

`/pubs/` 实测样例:

```json
{"preprint_doi":"10.1101/2022.09.11.507474",
 "published_doi":"10.1038/s41564-023-01548-y",
 "published_journal":"Nature Microbiology", ...}
```

**DOI ↔ DOI 映射很有价值** —— 把预印本与正式发表版连起来。

`messages` 字段给 `{status, interval, cursor, count, count_new_papers, total}`。

⚠️ **这些 API 返回不含 PMID/PMCID**。

### ⚠️ 实测服务端不稳定

`api.biorxiv.org/details/...` 在本环境**多次返回 HTTP 200 但 body 为空**
(medRxiv 完全正常)。视为本环境问题, 不代表服务不可用, 但**实现必须容错**:
空 body 视为可重试失败, 不要当成「无数据」。

### 规模 (官方 reporting 页实测, 截至 2026-08)

| 服务器 | 累计投稿 | 新稿 | 修订 |
| --- | --- | --- | --- |
| bioRxiv | **478,490** | 347,720 | 130,770 |
| medRxiv | **110,094** | 88,163 | 21,963 |

### TDM 条款 (原文)

> Bulk access to the full text ... for the purposes of text and data mining (TDM) is
> available via a dedicated Amazon S3 resource. This is intended for bulk TDM,
> **which authors explicitly consent to during submission** ... and is consistent with
> **fair use** doctrine applied to US copyright law.

> The TDM repository is **not** intended as a source for further redistribution of
> articles ... nor does it grant others permission to re-host content.

运营方: 现为 **openRxiv** (非营利), 2013 年由 CSHL 创立。

## 4. 反爬状况

| 站点 | 状况 |
| --- | --- |
| `biorxiv.org` 主站 | 429 / 403 (Cloudflare); TDM 页需经 Wayback |
| `arxiv.org` | OAI-PMH 与 S3 正常 |

## 5. 接入建议

- **元数据**: arXiv OAI-PMH (约 3 GB, 匿名, 每日) + bioRxiv/medRxiv API —— 成本可忽略, 二期可做
- **全文**: 需要 AWS requester-pays 账号; arXiv 约 9.2 TB, bioRxiv/medRxiv 体量官方未给
- **优先级低于 PMC 与机构库** —— 预印本多数最终会正式发表并进入 PMC/OA 体系
