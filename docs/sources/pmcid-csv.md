# NCBI PMC ID 映射表

> 对应模块: `sources/pmcid_csv.py`。**一期建议纳入** (每日更新, 独有 MID)。

## 1. 文件

```
https://ftp.ncbi.nlm.nih.gov/pub/pmc/PMC-ids.csv.gz
```

| 项 | 实测值 |
| --- | --- |
| 大小 | **255,054,255 B (243 MiB)** |
| Last-Modified | **2026-09-26 (每日更新)** |
| 数据行 | **12,466,341** (含表头共 12,466,342 行) |
| 文件数 | 另有 `_PMC-ids.csv.gz` 是前一天版本 |

## 2. 表头 (实测逐字)

```
Journal Title,ISSN,eISSN,Year,Volume,Issue,Page,DOI,PMCID,PMID,Manuscript Id,Release Date
```

12 列。真实样例行:

```
Breast Cancer Res,1465-5411,1465-542X,2000,3,1,55,10.1186/bcr271,PMC13900,11250746,,live
```

## 3. 与 Europe PMC 那份的分工

| | NCBI `PMC-ids.csv.gz` | EPMC `PMID_PMCID_DOI.csv.gz` |
| --- | --- | --- |
| 大小 | 243 MiB | 342 MiB |
| 行数 | **12,466,341** | **42,351,673** |
| 更新 | **每日** | 每月 1 日 |
| PMID | ✅ | ✅ |
| PMCID | ✅ | ✅ |
| DOI | ✅ | ✅ |
| **MID** | ✅ **独有** | ✗ |
| 卷期页 / ISSN | ✅ **独有** | ✗ |
| 覆盖范围 | 仅 PMC 内文章 | 更广 (含非 PMC 的 MED 记录) |

**两份都要**:
- EPMC 那份覆盖 4235 万行, 是 id 主干 (覆盖远超 PMC 范围)
- NCBI 这份只有 1246 万行, 但**每日更新**且**独有 MID 与书目字段**

一期只用 EPMC 那份就够跑通; `PMC-ids.csv.gz` 的价值在于 (a) 每日增量, (b) MID 映射。
`Manuscript Id` 列是 `mid` scheme 的主要来源之一 (另一个是 PMC S3 的 metadata JSON)。

## 4. `Release Date` 列的特殊值

实测样例最后一列是 `live` (不是日期)。**该列不是 ISO 日期, 解析时不要按日期强转**,
需先枚举取值。

## 5. 抓取要求

- HTTP 支持 Range, 断点续传
- 每日更新 → 适合做成高频轻量任务 (243 MiB 只要几分钟)
- 流式 gzip 解压边读边写
- 与上一份 diff 可做增量 (但整份只有 243 MiB, 直接全量覆盖更简单)
