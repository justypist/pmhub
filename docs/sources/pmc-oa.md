# PMC Open Access (S3 `pmc-oa-opendata`)

> 对应模块: `services/pmc_s3.py`。**一期主干之一**。
> ⚠️ **本数据集在 2026 年 8 月被破坏性重构**, 网上绝大多数教程与第三方代码已失效。

## 1. 最重要的事: 旧结构已全部删除

以下前缀与文件**实测均不存在** (KeyCount=0 或 404), 不要再基于它们设计:

| 已删除 | 实测 |
| --- | --- |
| `oa_package/` 前缀 | KeyCount=0 |
| `oa_comm/` 前缀 | KeyCount=0 |
| `oa_noncomm/` 前缀 | KeyCount=0 |
| `oa_other/` 前缀 | KeyCount=0 |
| `phe_timebound/` 前缀 | KeyCount=0 |
| `author_manuscript/` 前缀 | KeyCount=0 |
| `oa_file_list.csv` | S3 与 NCBI FTP 均 404 |
| `oa_comm_oa_file_list.csv` / `oa_noncomm_oa_file_list.csv` | 404 |
| `*.baseline.*.tar.gz` / `*.incr.*.tar.gz` | 已不存在 |
| `oa.fcgi` (旧 OA Web Service) | 404 |
| `ftp.ncbi.nlm.nih.gov/pub/pmc/oa_bulk/` | 404 |

官方公告: 2026-02-12 宣布迁移, **2026-08-24 那一周删除了 FTP 与旧云服务的全部旧文件**。
官方原文: *"All article data files will be available individually; there will be no
compressed packages or bulk packages."* 与 *"there are no longer baseline bulk file
packages"*、*"there are also no incremental files"*。

`ftp.ncbi.nlm.nih.gov/pub/pmc/` 现仅剩三个文件: `PMC-ids.csv.gz` `_PMC-ids.csv.gz` `readme.txt`。

## 2. 访问方式

| 项 | 值 |
| --- | --- |
| Bucket | `pmc-oa-opendata` |
| ARN | `arn:aws:s3:::pmc-oa-opendata` |
| Region | `us-east-1` |
| 收费 | **免费公开, 非 requester-pays** (无凭证 ListObjectsV2 与 GET 均 200) |
| 匿名列举 | 可以 |
| 匿名 GET | 可以 (实测 Range 请求返回 206) |
| CloudFront | 未发现 (`Server: AmazonS3`) |
| AWS CLI | `aws s3 ls --no-sign-request s3://pmc-oa-opendata/` |

费用: NLM 参与 AWS Open Data Sponsorship Program, **用户侧无下载费、无请求费、无需登录**。
(若从 EC2 拉取, 出口流量仍按自己的 EC2 计费。)

## 3. 目录结构 (2026-09 实测)

```
s3://pmc-oa-opendata/
├── README.txt                       14,524 B, LastModified 2026-09-01
├── PMC<id>.<version>/               ≈ 9,351,598 个版本前缀
│   ├── PMC<id>.<version>.xml        JATS XML (100% 存在)
│   ├── PMC<id>.<version>.txt        纯文本 (100% 存在)
│   ├── PMC<id>.<version>.json       该版本元数据副本 (100% 存在)
│   ├── PMC<id>.<version>.pdf        仅当许可允许 (88.8% 版本有)
│   └── <媒体/补充材料>              jpg/png/docx/xlsx/zip/mp4/tif/ipynb ...
├── metadata/PMC<id>.<version>.json  9,351,598 个扁平对象 (与上面一一对应)
└── inventory-reports/
    └── pmc-oa-opendata/metadata/
        ├── <YYYY-MM-DDTHH-MMZ>/manifest.json    每日一份, 保留 30 天
        ├── data/<uuid>.csv.gz                   S3 Inventory 正文
        └── hive/dt=<YYYY-MM-DD-HH-MM>/symlink.txt
```

真实样例 (`PMC10000338.2/`):

```
    43,335  PMC10000338.2/41390_2023_2527_Fig1_HTML.jpg
    29,236  PMC10000338.2/41390_2023_2527_Fig2_HTML.jpg
   141,916  PMC10000338.2/41390_2023_2527_MOESM1_ESM.pdf   ← 补充材料
     1,096  PMC10000338.2/PMC10000338.2.json
   780,633  PMC10000338.2/PMC10000338.2.pdf
    31,312  PMC10000338.2/PMC10000338.2.txt
    61,737  PMC10000338.2/PMC10000338.2.xml
```

**媒体文件命名不规则** (沿用出版社原始文件名, 如 `41390_2023_2527_Fig1_HTML.jpg`),
不能靠命名推断, 必须从 `media_urls` 或 ListObjectsV2 取。

## 4. 元数据 JSON —— 真正的「每篇记录」

`metadata/PMC10000000.1.json` 实测原始内容 (逐字复制):

```json
{"pmcid": "PMC10000000", "version": 1, "pmid": 37471719, "doi": null, "mid": null,
 "title": "Editorial", "citation": "Chic Med Exam. 1867 Jan;8(1):54–64.",
 "is_pmc_openaccess": true, "is_manuscript": false, "is_historical_ocr": true,
 "is_retracted": false, "license_code": "CC0",
 "pdf_url": "s3://pmc-oa-opendata/PMC10000000.1/PMC10000000.1.pdf?md5=197257e1fc902ef0eec8621a209bdf38",
 "xml_url": "s3://pmc-oa-opendata/PMC10000000.1/PMC10000000.1.xml?md5=9bfe78a9077de44074a1e6604db8a57b",
 "text_url": "s3://pmc-oa-opendata/PMC10000000.1/PMC10000000.1.txt?md5=99ba87ee2350250a8795157da53cd7a9",
 "media_urls": ["s3://pmc-oa-opendata/PMC10000000.1/chicmedex138556-0060.jpg?md5=83ffa86a228d7eca6e9e44e6243412ca"]}
```

字段完整清单 (15 个, 全部实测确认):

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `pmcid` | str | `PMC` + 数字, **不带版本号** |
| `version` | int | 文章版本号 |
| `pmid` | int \| null | PubMed ID |
| `doi` | str \| null | DOI |
| `mid` | str \| null | 手稿 ID (`NIHMS...`), 仅作者手稿 |
| `title` | str | 标题 |
| `citation` | str | 期刊引用串 |
| `is_pmc_openaccess` | bool | 是否属 PMC OA Subset |
| `is_manuscript` | bool | 是否作者手稿 |
| `is_historical_ocr` | bool | 是否历史回溯扫描 |
| `is_retracted` | bool | 是否被撤稿 |
| `license_code` | str \| null | 许可证代码, 见 §7 |
| `pdf_url` | str | `s3://...?md5=<对象MD5>` |
| `xml_url` | str | 同上 |
| `text_url` | str | 同上 |
| `media_urls` | list[str] | 图片/补充材料, 同上 |

### 解析要求

- **字段顺序不固定** (不同记录里 `pdf_url`/`text_url`/`xml_url` 顺序会变)
  → 必须按 key 取, 不能按位置
- 有的版本**没有** `pdf_url` 与 `media_urls` → 用 `.get()`
- `?md5=` 是对象 MD5, 可直接做完整性校验, 无需额外请求

## 5. 清单: S3 Inventory (不再是 CSV)

路径: `inventory-reports/pmc-oa-opendata/metadata/<日期目录>/manifest.json`

manifest 实测内容 (2026-09-25T01-00Z):

```json
{"sourceBucket": "pmc-oa-opendata",
 "destinationBucket": "arn:aws:s3:::pmc-oa-opendata",
 "version": "2016-11-30", "fileFormat": "CSV",
 "fileSchema": "Bucket, Key, LastModifiedDate, ETag",
 "files": [{"key": "inventory-reports/pmc-oa-opendata/metadata/data/f4c3448e-408c-4898-943a-dd98db7a04b3.csv.gz",
            "size": 20468078, "MD5checksum": "8cb281fa2ae396516d15eeafe299e538"}]}
```

**只有 4 列, 无表头**, 全部带双引号, 逗号分隔:

```
"pmc-oa-opendata","metadata/PMC10000002.1.json","2026-01-08T11:47:59.000Z","f25d9c5f5b85338f62156faeedfc1e95"
"pmc-oa-opendata","metadata/PMC10000003.1.json","2026-01-08T11:55:14.000Z","a47959089c1fd488b91004eeb06adfa9"
"pmc-oa-opendata","metadata/PMC10000005.1.json","2026-01-08T12:10:34.000Z","22ed20dfdd305479a4ade2d573514b3d"
```

**没有 license 字段, 没有 S3 数据文件路径, 没有 PMID/DOI** —— 要这些必须再读 `metadata/<key>`。

规模: 2026-09-25 快照 = **15 个 part, 共 250,404,899 B (约 250 MB gz)**, 935 万行。
保留 **30 天** (实测存在 32 个日期快照)。

## 6. ⚠️ Inventory 的两个坑 (实测, 必须处理)

### 坑 1: manifest 里的 part 可能已 404

2026-09-22 的 manifest 列了 `data/028c36b5-b940-4e6e-9988-9518112ad5b1.csv.gz` (80 MB),
**实测该对象 NoSuchKey**。S3 Inventory 边生成边交付, 最新一天的 manifest 可能引用
未落盘或其后消失的分片。

→ **拉清单前必须 HEAD 每个 part**; 失败则重试或回退到 T-1; 并校验行数与 manifest 声明一致。

### 坑 2: 幻影 row (指向不存在的对象)

存在大量 `metadata/PMC<id>.319.json` 形式的键 (09-25: 32,532 行; 09-22: 32,545 行;
08-25: 798 行), 但 bucket 里**没有任何 `PMC<id>.319/` 前缀**。
实测 `prefix=PMC10686310.319` 返回 0 个 key, 而该文章实际只有 `PMC10686310.1`。

→ 935 万行里约 **3.2 万行指向不存在的对象**。不能盲信 inventory 的 Key,
必须校验 version 号合理性, 或以 `metadata/<key>` 的 GET 404 作权威判据。

## 7. 许可证 (逐篇不同, 必须落库)

`license_code` 实测枚举 (2,800 样本, 按版本计):

| `license_code` | 占比 | 可商用 | 说明 |
| --- | --- | --- | --- |
| `CC BY` | 52.6% | ✅ | 署名即可 |
| `null` | 11.8% | ❓ | **无机器可读 CC 许可**, 但 `is_pmc_openaccess=true` |
| `TDM` | 11.0% | — | 作者手稿专用: 允许文本挖掘 + 美国版权法 fair use |
| `CC BY-NC-ND` | 10.1% | — | 非商业 + 禁演绎 |
| `CC BY-NC` | 9.7% | — | 非商业 |
| `CC BY-NC-SA` | 3.1% | — | 非商业 + 相同方式共享 |
| `CC0` | 1.6% | ✅ | 公共领域 |
| `CC BY-ND` / `CC BY-SA` | 各约 0.04% | ✅ | |

### ⚠️ 语义变化: S3 上不再等于「只有 CC 内容」

2025 年的旧架构里, 无机器可读 CC 许可的文章放在**仅 FTP 提供的 `oa_other`** 目录,
不在 AWS 上 (旧文档原文: *"we are limiting distribution of open access articles to those
that have a machine-readable Creative Commons license"*)。

**2026 年新架构取消了这个隔离** —— 实测 S3 上有大量 `license_code: null` 且
`is_pmc_openaccess: true` 的文章 (例: `PMC549177.1`, DOI `10.1186/bcr916`, 有 PDF/XML/TXT)。

NLM 对 OA Subset 的官方定义仍是 *"made available under Creative Commons or similar
licenses that allow more liberal redistribution and reuse than a traditionally
copyrighted work"*。

## 8. 规模 (精确, 来自 2026-09-25 S3 Inventory)

| 指标 | 数值 |
| --- | --- |
| 文章版本总数 | **9,351,598** |
| 唯一 PMCID 数 | **9,194,906** |
| 平均版本/PMCID | 1.017 |
| `is_pmc_openaccess=true` | 89.3% → 约 8,349,641 版本 |
| `is_manuscript=true` | 11.5% → 约 1,072,094 版本 |
| 仅 OA (非手稿) | 88.5% → 约 8,279,504 |
| 仅手稿 (非 OA) | 10.7% → 约 1,001,957 |
| 两者皆是 | 0.8% → 约 70,137 |
| `is_historical_ocr=true` | 约 450,000 `[推测, 134/2800 样本]` |
| `is_retracted=true` | 约 0.04% `[推测, 1/2800 样本]` |

交叉校验 (E-utilities 实测 count): `open_access[filter]` = 8,257,893;
`author_manuscript[filter]` = 1,085,374; 两者并集 = **9,279,910** (与本数据集完整文章数吻合)。

### 数据量 `[推测, 非官方]`

官方任何页面都没给总量。方法: 全量 inventory 按 PMCID 百万位分 14 层,
每层随机抽 200 个版本 (共 2,800), 对每个版本真实调用 ListObjectsV2 累加对象大小。

| 指标 | 值 |
| --- | --- |
| 每版本总字节 | 均值 **4,566,204 B** / 中位数 **1,388,318 B** |
| 分位数 | p10 = 163 KB, p90 = 8.8 MB, max = 569 MB |
| 分层外推 | 均值法 **49.2 TB** / 中位数法 16.9 TB |
| Bootstrap 90% CI | **43.4 – 55.3 TB** |
| 仅 XML + TXT | **约 1.40 TB** |
| 仅 PDF | 约 20.4 TB |

**偏向性提示**: 分布极度长尾 —— 前 1% 的版本占 27.9% 的字节, 前 0.1% 占 6.3%。
抽样抓到了单个 51 MB 的 `.htm` 与 188 MB 的 `.mp4`, 尾部远超样本覆盖能力,
**均值法 49 TB 很可能仍低估**。中位数法 16.9 TB 是下限。
**合理区间: 30~60 TB 量级**, 不给更精确数字。

### 单文件平均大小 (2,800 样本)

| 类型 | 存在比例 | 均值 | 中位数 | 全库外推 |
| --- | --- | --- | --- | --- |
| XML | 100% | 98,870 B | 89,410 B | — |
| TXT | 100% | 44,153 B | 41,552 B | — |
| JSON | 100% | 约 1,250 B | — | 约 11.7 GB |
| PDF | **88.8%** | 2,139,696 B | 941,379 B | 约 20 TB |
| 媒体/补充 | 100% (含 0 字节) | 2,068,844 B | 252,652 B | (差值) |
| 每版本文件数 | — | **9.07 个** | — | 约 8,400 万对象 |

### 年代差异明显

| PMCID 段 | 每版本均值 | 文件/版本 |
| --- | --- | --- |
| PMC2xxxxxx | 1.88 MB | 6.8 |
| PMC5xxxxxx | 4.19 MB | 6.7 |
| PMC9xxxxxx | 4.53 MB | 9.0 |
| PMC11xxxxxx | 8.66 MB | 7.8 |
| PMC12xxxxxx | 10.51 MB | 9.2 |
| PMC13xxxxxx | 7.95 MB | 20.0 |

## 9. 增量更新 (对 ingest 设计最关键)

**官方机制**: 文章版本持续更新 (实测 README.txt: *"Article versions are updated
continuously"*), 三种变化: 新增版本、已有版本的部分或全部对象被重写、极少数情况下整个
版本被移除。**没有 baseline/incremental 之分**, 也**没有删除通知**。

### 实测增量速率

| 快照对 | 新增版本 | 删除版本 | 净增 |
| --- | --- | --- | --- |
| 08-25 → 09-01 | +4,024,084 | −43 | 含 8 月迁移补齐, 非正常速率 |
| 09-08 → 09-15 | +23,939 | −8,728 | +15,211 |
| 09-15 → 09-22 | +21,835 | −1,099 | +20,736 |
| 09-22 → 09-25 (3 天) | +8,561 | −324 | +8,237 |

剔除 8 月迁移效应后, 常态净增约 **2,700 ~ 3,400 篇/天**。

### 存量重写的量级 (同样重要)

09-22→09-25 这 3 天窗口内: 129,334 行的 `LastModifiedDate` 落在 09-22 及以后,
其中 **115,013 个已存在版本的 ETag 发生了变化** (对象内容被重写, 主要是 XML/PDF 被上游
重新发布), 加上 8,561 新增 + 324 删除。

→ **日常变更量约 4 万条 metadata 记录/天** (新增 2,800 + 重写 3.8 万 + 删除 300),
比「只拉增量」的直觉大一个量级。

### 只拉增量的正确做法

1. 每天拉最新 `<日期>/manifest.json`, 按其 `files[].key` 下载 `data/*.csv.gz`
2. 与上一份快照 diff: `Key` 集合差 = 新增/删除; 同 Key 的 `ETag` 变化 = 需重拉元数据
3. ⚠️ 用 **T-1 的快照**, 或拉完 part 后 HEAD 校验存在性, 缺则回退一天
4. ⚠️ 过滤幻影 `.319` 键 (约 3.2 万行/天)
5. 补充手段 (官方 README 也推荐): E-utilities 按入库日期查增量
   ```
   https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pmc
     &term=2026/09/22:2026/09/25[pmcrdat] AND (open_access[Filter] OR author_manuscript[Filter])
     &format=json
   ```
   实测: 2026-09-01~09-25 共 78,653 条 (≈3,146/天, 与 inventory diff 净增吻合);
   2026 全年 797,421 条; 2025 年 977,676 条。
   (`[pmcrdat]` 是入库日期不是版本重写日期, **捕捉不到那 11.5 万次重写**。)

## 10. 下载成本估算

基于实测 25 MB/s 单机聚合 (2.16 TB/天):

| 目标 | 数据量 | 单机 25 MB/s |
| --- | --- | --- |
| 仅 XML + TXT + JSON | **1.4 TB** | 约 15.5 小时 |
| 加 PDF | 约 21 TB | 约 9.7 天 |
| 全量 (含媒体/补充) | 30~60 TB | **约 14~28 天** |
| 每日增量 (元数据侧) | 约 250 MB/天 | 秒级 |
| 每日增量 (正文侧) | 约 4 万条变动/天, 全重拉约 180 GB/天 | 约 2 小时 |

并发提到 100~200 且带宽更宽时, 全量可能压到 1~3 天。

## 11. 使用条款与合规入口

**实测 README.txt 原文要求**:

- 必须以明确显著方式注明 NLM 为数据来源
- 不得使用 "PubMed Central" 文字商标或 PMC logo
- 不得暗示 NLM/NIH/HHS 背书
- 再分发时只能分发许可允许再分发的数据, 必须保持数据最新或明确告知用户可能不是最新
- NLM 不提供任何担保
- 官方明确 *"Systematic retrieval (or bulk retrieval) of articles through any other
  automated process is prohibited"* → **Cloud Service (本 S3 bucket)、OAI-PMH、
  E-utilities、BioC API 是唯一被授权的自动化批量获取渠道**, 直接从
  `pmc.ncbi.nlm.nih.gov` 爬 HTML 违规

**其他合规入口 (实测存活)**:

| 入口 | URL | 状态 |
| --- | --- | --- |
| OAI-PMH | `https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh/?verb=Identify` | 200 (旧 `www.ncbi.nlm.nih.gov/pmc/oai/oai.cgi` 301 到此) |
| BioC | `https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/PMC12000001/unicode` | 200 |
| 旧 OA Web Service | `oa.fcgi` | 404, 已下线 |

## 12. HTTP 请求示例

```bash
# 列举某 PMCID 的版本前缀
curl "https://pmc-oa-opendata.s3.amazonaws.com/?list-type=2&prefix=PMC12000001.&delimiter=/"

# 取版本元数据
curl "https://pmc-oa-opendata.s3.amazonaws.com/metadata/PMC12000001.1.json"

# 取全文
curl "https://pmc-oa-opendata.s3.amazonaws.com/PMC12000001.1/PMC12000001.1.xml"
```

⚠️ 前缀是伪目录, 直接 GET `PMC12000001.1/` 返回 NoSuchKey, 必须用 ListObjectsV2。

## 13. 关键 URL 汇总

| 用途 | URL |
| --- | --- |
| Bucket HTTPS 入口 | `https://pmc-oa-opendata.s3.amazonaws.com/` |
| 官方 README (必读) | `https://pmc-oa-opendata.s3.amazonaws.com/README.txt` |
| 最新清单 manifest | `.../inventory-reports/pmc-oa-opendata/metadata/<YYYY-MM-DD>T01-00Z/manifest.json` |
| AWS Open Data 页面 | `https://registry.opendata.aws/ncbi-pmc/` |
| 云服务文档 | `https://pmc.ncbi.nlm.nih.gov/tools/cloud/` |
| AWS 访问文档 | `https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/` |
| OA Subset 说明 | `https://pmc.ncbi.nlm.nih.gov/tools/openftlist/` |
| 迁移公告 (2026-02-12) | `https://ncbiinsights.ncbi.nlm.nih.gov/2026/02/12/pmc-article-dataset-distribution-services/` |
| 旧 FTP 文档 (存档) | `http://web.archive.org/web/20250330003833/https://pmc.ncbi.nlm.nih.gov/tools/ftp/` |

## 14. ingest 设计要求汇总

1. **发现层用 S3 Inventory, 不要列举 bucket** —— 列举 935 万前缀需约 935 万次调用
2. **清单解析必须容错**: part 可能 404 (退回 T-1)、可能含幻影 `.319` 键、part 数会变
3. 索引键用 `<PMCID>.<version>`, 对外主键建议用 PMCID
4. **每版元数据直接从 `metadata/<PMCID>.<version>.json` 取**, 一次 GET 拿到全部 ID
   与 `license_code`, 不要自己从 XML 抽 ID
5. **许可证必须落库** (`license_code` 9 种取值含 `null`), 同时存 4 个布尔位
6. **完整性校验用 md5** (JSON 里的 `?md5=` 与 inventory 的 ETag)
7. **增量用 inventory diff** (Key + ETag + LastModifiedDate); 若只关心新文章,
   可用 E-utilities `[pmcrdat]` 替代, 但会漏掉存量重写
8. HTTP 层走 `https://pmc-oa-opendata.s3.amazonaws.com/<key>`, 纯 HTTPS 无需签名,
   天然适合异步并发
9. **不要依赖 `oa_package`/`oa_comm`/`oa_noncomm`/`author_manuscript`/`oa_file_list.csv`/`*.tar.gz`**
