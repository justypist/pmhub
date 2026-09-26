# OpenAlex

> 对应模块: `services/openalex.py`。**二期**。
> 提供 OpenAlex ID 本身, 并补齐 DOI/PMID 与 OA 全文路由。

## 1. 访问入口

| 入口 | 说明 |
| --- | --- |
| S3 bucket | `s3://openalex` → `https://openalex.s3.amazonaws.com/...` |
| 浏览页 | `https://openalex.s3.amazonaws.com/browse.html` |
| API | `https://api.openalex.org/works/doi:{doi}` |

**免费、匿名可用、无需 AWS 账号、无需 key** (AWS Open Data 承担流量费)。
实测匿名 GET 全 200。

格式两份完整副本: `data/jsonl/` (gzip JSONL, 一行一记录) 与 `data/parquet/` (snappy parquet)。

## 2. 规模 (实测 manifest.json, 发布日 2026-09-23)

| 数据集 | 记录数 | jsonl 大小 |
| --- | --- | --- |
| 总计 | 626,069,032 | **746 GB** (parquet 771 GB) |
| `works` | **476,196,327** | **659.0 GB**, 2040 个文件 |
| `authors` | 132,148,629 | 82 GB |
| `sources` | 256,981 | — |
| `institutions` | 136,136 | — |
| `awards` | 17,139,262 | — |

## 3. 分片与增量

- 按 `updated_date` 分区: `updated_date=YYYY-MM-DD/part_NNNN.gz`
- 单 part **最多 400,000 条** (实测最大恰为 400,000)
- works 共 **458 个不同日期分区**, 范围 2016-06-24 → 2026-09-23
- **同一 work 只在一处分区** (实测 2026-08-13 与 2026-09-22 两分区 id 零重叠;
  2016 与 2026 分区零重叠)
- **增量同步**: 只下 `updated_date > 本地快照日期` 的分区, 按 id upsert。
  **老分区会变空** (与实测零重叠一致)
- 删除日志: `data/jsonl/works/deleted_ids.csv.gz` (168,365,444 B,
  表头 `work_id,deleted_date`)
- `legacy-data/` 保留 2026 前旧布局与 `merged_ids/{works,authors,sources,institutions,publishers}`

**刷新频率**: 文档称每季度 (1/4/7/10 月第二个周三, 下次 2026-10-14);
但 `RELEASE_NOTES.txt` 实录 **55 个 release**, 2026 年实际为**每月级**
(01-15、02-03、02-25、03-30、04-29、05-22、06-25、09-23...)。

## 4. ⚠️ `ids` 字段: 没有 PMCID, 没有 arXiv ID

实测真实 jsonl 中 `ids` 只出现 4~5 个键: **`openalex` `doi` `mag` `pmid`**,
偶见 `openalex_curation`。

### PMCID 不存在 (三重验证)

| 验证 | 结果 |
| --- | --- |
| 扫描 301,250 条 (2026-08-13 分区) | `pmcid` 出现 **0** 次 |
| 扫描 329,032 条 (2026-09-22 分区) | `pmcid` 出现 **0** 次 |
| 扫描 1,578 条 (2016 分区) | `pmcid` 出现 **0** 次 |
| API `filter=has_pmcid:true` | 返回 **0** |
| API `filter=ids.pmcid:PMC4221854` | 返回 0 |

`has_pmcid` / `ids.pmcid` / `pmcid` 三个 filter 字段**存在但恒空**。

### arXiv ID 不存在

`ids` 中无 arXiv, 且 `ids.arxiv` **不是合法 filter** (实测报错)。

### 那 PMCID/arXiv 从哪来

只能从 `locations[].id` 解析:

| ID | 形式 |
| --- | --- |
| PMCID | ⚠️ 实测是 `oai:pubmedcentral.nih.gov:<数值>` (**不带 `pmh:`**; `pmh_id` 字段实测为 `null`) |
| arXiv | `oai:arXiv.org:<id>` `[文档]` |
| arXiv (另一形式) | DOI `10.48550/arxiv.XXXX` (type=preprint) |

实测样例 (2026-09-22 分区):

```json
{"id": "oai:pubmedcentral.nih.gov:4515980", "is_oa": true, "pdf_url": null,
 "license": "cc-by-nc", "version": "submittedVersion",
 "landing_page_url": "https://www.ncbi.nlm.nih.gov/pmc/articles/4515980"}
```

⚠️ 注意这种 location 的 `pdf_url` 常常是 `null` (只给 landing page), 所以
「有 PMC location」不等于「有 PMC 直链」。

覆盖率不保证: 实测最近 12 个 `part_0000` 分区 (3,841,377 条) 中 **71,328 条 (1.86%)**
带 pubmedcentral location。注意这是最新变更分区样本, 不代表全库比例。

### 结论

**PMCID 必须以 Europe PMC 文件为准, arXiv ID 必须以 S2 为准。**
设计 schema 时若假设「OpenAlex 给全部 ID」会走错路。

## 5. ID 相关 filter (实测可用)

`ids.openalex` `ids.doi` `ids.mag` `ids.pmid` `ids.pmcid`(空) `has_pmid` `has_doi`
`has_fulltext` `has_orcid` `author.orcid` `authorships.institutions.ror`

## 6. 覆盖数 (实测 2026-09-26)

| 指标 | 数量 |
| --- | --- |
| works 总 | 476M (`is_xpac:false` 327,124,722 + `is_xpac:true` 147,308,969) |
| `has_doi` | **222,753,617** |
| `has_pmid` | **40,886,603** |
| `has_fulltext` | 52,825,825 |
| `is_paratext:false` | 320,783,250 |
| type=preprint (非 xpac) | 7,380,869 |

### OA 状态

| oa_status | 数量 |
| --- | --- |
| closed | 201,219,706 |
| green | 68,859,302 |
| diamond | 17,851,159 |
| gold | 16,356,873 |
| bronze | 13,489,923 |
| hybrid | 9,347,759 |
| `open_access.is_oa:true` | **125,905,016** |
| `primary_location.is_oa:true` | 115,849,272 |

### OA 字段 (已内含, 无需 Unpaywall)

- `open_access.{is_oa, oa_status, oa_url, any_repository_has_fulltext}`
- `best_oa_location.{is_oa, landing_page_url, pdf_url, license, version, is_published}`
- `locations[]` 逐条 `is_oa / pdf_url / license / version`

**`best_oa_location.pdf_url` 确实给 PDF 直链**:

| 实测 DOI | oa_status | pdf_url |
| --- | --- | --- |
| `10.1038/nature12373` | bronze | `https://www.nature.com/articles/nature12373.pdf` |
| `10.1186/s13059-014-0550-8` | gold | `https://genomebiology.biomedcentral.com/counter/pdf/10.1186/s13059-014-0550-8` (license `cc-by`) |

### ⚠️ pdf_url 实得率不高

随机抽 800 条 `open_access.is_oa:true`: **67% 有 `best_oa_location.pdf_url`,
41% 有 license**。

→ **「OA 标记」≠「能拿到直链」, 必须有回退链**:
OpenAlex → Unpaywall → Europe PMC → 机构库 (CORE)。

## 7. API 限额 (实测)

| 项 | 值 |
| --- | --- |
| `per-page` 上限 | **200** (500 → 400) |
| cursor 翻页 | 可用 |
| 匿名 `x-ratelimit-limit` | 1000 (每日 1000 次) |
| `x-ratelimit-cost-usd` | 0.0001/请求 |
| 12 次连发 | 全 200 |
| 超速 | **>100 req/s 返回 429** |
| 响应头 | `X-RateLimit-Limit/Remaining/Credits-Used/Reset` |
| 免费 key | **$1/天** 额度 `[文档]` ≈ 1 万请求/天 |
| 额度查询 | `https://api.openalex.org/rate-limit?api_key=` |

## 8. 许可

`LICENSE.txt` 实测下载确认 = **CC0 1.0**。无任何限制。

## 9. 降本思路 (659 GB 是瓶颈)

`[推测, 需实测]` OpenAlex 有 parquet + jsonl 双份。若只需要
`id` / `ids` / `open_access` / `best_oa_location`, 可用 DuckDB 或 pyarrow 对 parquet
分区做**列裁剪 + S3 range 读** —— parquet 按 column chunk 存储, 支持只读部分列的
range 请求, 实际网络传输可远小于 707 GB。

**建议先单分区验证这个思路**, 再决定是否全量拉。

另一条路: 对「已有的 ID 集合」走 API (`filter=ids.pmid:...`, `per-page=200`),
每条 $0.0001, 免费额度 $1/天 ≈ 1 万请求/天 ≈ 200 万条/天 —— 适合富化, 不适合建表。
