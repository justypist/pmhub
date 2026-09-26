# Europe PMC

> 对应模块: `services/europepmc.py`。**一期主干**: 单份性价比最高的 ID 映射文件。

## 1. ⭐ 主干文件: `PMID_PMCID_DOI.csv.gz`

```
https://ftp.ebi.ac.uk/pub/databases/pmc/DOI/PMID_PMCID_DOI.csv.gz
```

| 项 | 实测值 |
| --- | --- |
| 大小 | **358,211,399 B (342 MiB)** |
| Last-Modified | 2026-09-01 (**每月 1 日覆盖**, 官方原文 *"overwritten on the first of the month"*) |
| 表头 | `PMID,PMCID,DOI` |
| 数据行 | **42,351,673** |
| 可匿名访问 | 是 (纯 curl 200) |

### 覆盖率 (实测全文件扫描)

| 字段 | 有值行数 |
| --- | --- |
| PMID | 41,371,704 |
| PMCID | 12,077,966 |
| DOI | 33,608,807 |

其中 DOI 的形态 (实现前全量重扫 42,351,674 行):
- **33,606,854 行是 `https://doi.org/...` 形式, 1,777 行是 `http://dx.doi.org/...` 形式**
  → **两个前缀都必须剥离**, 否则同一 DOI 分裂成两个 key
- **裸 DOI 只有 1 行** (早期估计的 1,810 行有误)
- 另有 32 行是缺前导 `1` 的坏死值 → 应判为不可归一的 `None`, 不猜着修
- 979,970 行是「有 PMCID 无 PMID」
- 无全空行
- **283,553 行 PMID 重复** (一条记录内三个 ID 不是一对一, 极端是 1 PMID 对 1,331 DOI)
- 字段用引号包裹, 且 **143 行内嵌换行** → 必须用 `csv` 模块解析

详见 [../ids.md §2](../ids.md#doi-前缀剥离是必须的)。

### 为什么是它

342 MiB 换 4235 万行、三种 ID 齐全 —— **任何其他单文件都做不到**。
它是「下载量最小 × 覆盖面最大」的最优点, 一期主干首选。

局限: 只含这三个 ID, 拿不到 OpenAlex ID / S2 corpusId / arXiv ID / MID, 需与别的源组合。

## 2. 其他 FTP 资源 (实测, 同一 EBI 镜像)

> ⚠️ **`europepmc.org` 主站被 Cloudflare 全站拦截** (403 + JS challenge),
> 脚本化请直接打 `ftp.ebi.ac.uk` 与 `www.ebi.ac.uk/europepmc/webservices`。

| 路径 | 大小 | 更新 | 说明 |
| --- | --- | --- | --- |
| `.../pmc/DOI/PMID_PMCID_DOI.csv.gz` | 342 MiB | 每月 | ⭐ 主干 |
| `.../pmc/PMCLiteMetadata/PMCLiteMetadata.tgz` | **1,834,488,965 B (1.83 GB)** | 周更 | lite 元数据全量 |
| `.../pmc/PMCOALiteMetadata/PMCOALiteMetadata.tgz` | 606,058,307 B | 周更 | 仅 OA 部分 |
| `.../pmc/oa/` | 1,274 个块, 共 **165.7 GB** | 周更 | 全量 OA 全文 XML (见 §4) |
| `.../pmc/manuscripts/` | 444 个 tar.gz, 单包最大 ~4 GB | — | 作者稿 (见 §5) |
| `.../pmc/journals/journals.csv` | — | — | 期刊表 |
| `.../pmc/TextMinedTerms/*.csv` | — | — | 文本挖掘术语 |
| `.../pmc/preprint_abstracts/` | — | — | 预印本摘要 (3 个 XML, 142–189 MB) |
| `.../pmc/micropubs/` | — | — | — |

`PMCLiteMetadata.tgz` 内部结构实测: `out/PMC.1.xml`, 形如
`<PMCSet><PMC_ARTICLE><id><source><pmid><pmcid><DOI><title>...`。
实测约 **1,481 B/条** (解压后), 全量约 12M 条 `[推测]`。

## 3. REST API (实测可用)

| 端点 | 说明 |
| --- | --- |
| `/search` | 检索, `format=json`, `resultType=lite\|core` |
| `/{id}/fullTextXML` | 全文 JATS XML |
| `/{id}/supplementaryFiles` | 补充材料 zip |
| `/{id}/bookXML` | 图书 XML |
| `/{id}/citations` `/references` `/databaseLinks` | 引用关系 |
| `/fields` | 可用字段 |

Base: `https://www.ebi.ac.uk/europepmc/webservices/rest`
OpenAPI 规范: `https://www.ebi.ac.uk/europepmc/webservices/rest/v3/api-docs` (OpenAPI 3.0.1, 19 个 path)

### 全文实测

| 输入 | 结果 |
| --- | --- |
| `PMC3257301` | 200, 159,879 B JATS XML |
| `PMC13177175` (CC BY-NC) | 200, 95,620 B → **Europe PMC 的 "Open Access" 包含 NC** |
| 不在 OA 子集的 ID | 500 |

### 分页与字段

- **无 bulk 端点**。`resultType` 官方只有 `lite` / `core`, 但 `idlist` 被静默接受
- `cursorMark=*` 起始, 用响应里的 `nextCursorMark` 继续; **`pageSize` 上限 1000**
  (1001 → 400 `Valid size is between 1 and 1000`)
- 各 resultType 实测字段:
  - `idlist`: 极窄。MED → `{id, source, pmid}`; PMC → `{id, source, pmcid, fullTextIdList}`。
    **idlist 从不返回 DOI**
  - `lite`: 27 字段, 含 `doi` (实测 100/100 条 MED 记录都有) `pmcid` `title`
    `journalTitle` `pubYear` `isOpenAccess` `inEPMC` `inPMC` `hasPDF` `citedByCount`
    `firstPublicationDate`
  - `core`: 追加 `fullTextUrlList` (含 PDF/HTML URL 与 availability 码) `journalInfo`
    `meshHeadingList` `abstractText` `license` `authorList` `grantsList` `fullTextIdList`

### 单页体积与全量估算

| resultType | 1000 条体积 | 全量 (48.94M) `[推测]` |
| --- | --- | --- |
| idlist | ≈ 70 KB | 3.4 GB |
| lite | ≈ 768 KB | 37.6 GB |
| core | ≈ 5.99 MB | 293 GB |

### 速率 (实测)

- 单 worker lite ≈ **217 记录/s**
- 按年分区 6 并发 → **1054 记录/s**; 10 并发全部 200
- 全量 lite 抓取 `[推测]`: 单 worker ≈ 62 小时, 6 worker ≈ 10 小时
- ⚠️ **无官方公布限流数字**, 但实测**突发会 503** (12 次紧连 → 第 5~10 次 503;
  20 次紧连 → 全 200; 加间隔 → 全 200)
- **客户端必须节流, 建议 ≤ 2~3 rps `[推测: 阈值在个位数 rps]`**

## 4. 全量 OA 全文 XML (`oa/` 目录)

```
https://ftp.ebi.ac.uk/pub/databases/pmc/oa/
```

| 项 | 实测 |
| --- | --- |
| 形态 | `PMC{起}_PMC{止}.xml.gz`, 按 PMCID 区间切块 |
| 块数 | **1,274 个** |
| 总量 | **约 165.7 GB** |
| 单块大小 | 近期普遍 150~280 MB, 最大 276 MB |
| 区间 | `PMC13900_PMC17829` 到 `PMC13570001_PMC13577812` |
| 更新 | 目录 `readme.txt` 写 "updated weekly" (文档本身 2010 年); 文件 mtime 实测 2026-09-19 → **周更可信** |
| 附带 | `pmcid.txt.gz` (19.6 MB)、`pmcid_pubdates.txt.gz` (105 MB) |

**内容实测**: 下载 `PMC45583_PMC48155.xml.gz` 用 gzip + 正则核验, 是标准 PMC JATS XML
(含 `<copyright-statement>`)。该块首个文章的声明为 *"verbatim copying... for any
non-commercial purpose... For commercial use, contact info@biomedcentral.com"*。

⚠️ **该 FTP 目录混装商用与非商用内容, 无 license 字段可区分** —— 需要许可信息时必须
用 PMCID 回查 (`metadata/*.json` 或 EPMC REST)。

## 5. 作者稿集合 (`manuscripts/`)

```
https://ftp.ebi.ac.uk/pub/databases/pmc/manuscripts/
```

- 形态: `author_manuscript_xml.PMC0NNxxxxxx.baseline.2025-12-16.tar.gz` +
  对应 `_txt` 版本, **各 222 个, 共 444 个 tar.gz**, 单包最大 ~4 GB
- 官方原文: *"available for text mining. They may also be used consistent with the
  principles of applicable copyright law"* → **非 CC, 仅 TDM/合理使用**
- 价值: PMC OA Subset 之外的重要增量 (100 万+ 篇, 与 OA Subset 有重叠但不相同)

## 6. 计数 (实测 2026-09-26)

| 查询 | 计数 |
| --- | --- |
| `query=*` (总记录) | **48,938,549** |
| `HAS_FT:Y` | 12,362,159 |
| `OPEN_ACCESS:Y AND HAS_FT:Y` | 8,273,097 |
| `SRC:PPR` (预印本) | 1,247,001 |

分源: MED 41,124,565 / PMC 985,609 / PPR 1,247,001 / AGR 1,025,500 / PAT 4,229,296

## 7. OAI-PMH

Base: `https://europepmc.org/oai.cgi`, OAI-PMH 2.0。
`metadataPrefix=pmc` 取全文, `set=pmc-open` 取 OA 集。
⚠️ 本次直连被 Cloudflare 403, **未能实测**。

## 8. 抓取要求

- 走 `ftp.ebi.ac.uk`, **不要走 `europepmc.org`** (Cloudflare)
- 节流 ≤ 2~3 rps; 遇 503 退避
- 带 `tool` 与 `email` 参数
- 三大文件 (342 MiB / 1.83 GB / 606 MB) 需支持 Range 断点续传
- 342 MiB 那份用**流式 gzip 解压**边读边写, 支持 `--limit N` 读够即断开
  (实测下 1M 行只需下载约 8 MB)
