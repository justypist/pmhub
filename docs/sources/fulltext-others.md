# 其他全文渠道 (区域库与聚合器)

> 对应模块: 多个 `services/*.py`。**二期及以后**。

## 1. DOAJ —— 期刊目录, 非全文库

| 项 | 值 |
| --- | --- |
| API | `https://doaj.org/api/search/articles/{query}` / `/api/search/journals/{query}` |
| OAI-PMH | `https://doaj.org/oai` (期刊) / `https://doaj.org/oai.article` (文章) |
| 期刊 CSV | `https://doaj.org/csv` (实测 25.6 MB, 可直接下载) |
| 限额 | **2 req/s** `[文档]`, 允许突发 (最多 5 个排队) |

### 规模 (实测)

| 指标 | 值 |
| --- | --- |
| 文章 | **13,697,335** |
| 期刊 | **23,544** 种 |
| OAI `completeListSize` | 16,201,483 (按更新时间口径, 与 API 不同) |

**API `pageSize` 实测封顶 100** (请求 100/500/1000 都只回 100)。

### ⚠️ DOAJ 不提供自己的全文

能拿到的只是**元数据 + 一个 `link[].type=="fulltext"` 字段**。实测
`10.1371/journal.pone.0000217` 的 link 指向
`http://europepmc.org/articles/PMC1790863?pdf=render` ——
即它是一个**全文入口链接**, 不是稳定直链, 且经常指向别处。

记录含 DOI + 期刊 ISSN, **无 PMID**。

### 全量 dump

**需邮件申请** (说明身份/机构/用途)。premium 用户每日生成, 普通用户每月生成。
journal metadata 有可直接下载的 CSV。

## 2. SciELO (拉美/伊比利亚)

ArticleMeta REST API: `https://articlemeta.scielo.org/api/v1/`

| 端点 | 说明 |
| --- | --- |
| `/article/identifiers/?collection={scl\|mex\|arg\|chl\|col\|esp}&limit&offset` | 文章 ID 列表 |
| `/journal/identifiers/` | 期刊 ID |
| `/collection/identifiers/` | 集合 ID |
| `/article/?code={S...}&collection={...}` | 完整元数据, 含 `fulltexts` |

### 规模 (实测)

| 集合 | 文章数 |
| --- | --- |
| scl (巴西) | **564,934** |
| mex (墨西哥) | 120,398 |
| col (哥伦比亚) | 116,519 |
| chl (智利) | 101,833 |
| arg (阿根廷) | 68,988 |
| esp (西班牙) | 53,102 |
| scl 期刊 | 427 种 |

实测 2026 年新文章返回 `{"pdf": {"pt": "http://www.scielo.br/pdf/..."}, "html": {...}}`;
**老文章只有 html**。

### ⚠️ 无官方 bulk 全文下载

全文 PDF/XML 需回 `scielo.br` 抓, 而该站有 bunny-shield / Cloudflare 防护,
实测带 `?format=xml` 与脚本抓取均 **403**。

→ **元数据可批量, 全文抓取需按站点条款限速, 不保证**。

## 3. J-STAGE (日本)

WebAPI: `https://api.jstage.jst.go.jp/searchapi/do?service={1|2|3}&material={1..5}`

实测可用, **仅元数据 (Atom XML)**。

### 规模 (实测 totalResults)

| material | 数量 |
| --- | --- |
| 1 | 9,712 |
| 2 | 26,853 |
| 3 | 7,678 |
| 4 | 359 |
| 5 | 71 |

### ⚠️ 条款明确禁止批量下载

Browsing Policy Article 3 原文, 属禁止行为:

> Acts of downloading a large amount of the Registered Data using mechanical or
> equivalent means

单篇 PDF 直链可用 (实测 `https://www.jstage.jst.go.jp/article/jjspe/90/1/90_1/_pdf` → 200)。

→ **可作为元数据源 + 单篇按需抓取, 不可做全量爬取**。

## 4. CNKI / 万方 (中国)

均为**商业付费墙**, 无开放 API, 无 OA 全文批量入口。`oversea.cnki.net` 需机构订阅。
两家 `/api/` 路径实测 404。

→ **不具备接入条件**。

## 5. 机构库聚合入口 —— 绿 OA 的主要发现渠道

### CORE ⭐ 最实用

| 项 | 值 |
| --- | --- |
| API | `https://api.core.ac.uk/v3/search/works?...` |
| 限额 | **1 batch 或 5 单请求 / 10 秒** `[文档]`, 免注册即可用 |
| 记录字段 | 含 **`downloadUrl`** 与 **`fullText`** |
| 规模 | 官方宣称 "490M free to read full text research papers with **57M PDFs hosted directly by CORE**" |
| 实测 | 查 "machine learning" → totalHits = 7,035,720 |
| 注册 | 可提速 (通常付费, 会员免费); 允许商用 (受 T&C 约束) |

**唯一自己托管 5700 万 PDF 的聚合器** —— 可作为机构库全文的实际下载源。

### OpenAIRE Graph

| 项 | 值 |
| --- | --- |
| 全量 dump | Zenodo 数据集 `https://doi.org/10.5281/zenodo.3516917` (schema `10.5281/zenodo.4238938`) |
| 许可 | **CC BY 4.0** |
| 形态 | 分文件 ≤10 GB 的 tar (内含 gz, 每行一条 JSON) |
| API | `https://api.openaire.eu/graph/v1/researchProducts` |
| 老接口 (实测可用) | `https://api.openaire.eu/search/publications?doi=...&format=json` |

可直接下载 CC BY 4.0 全量, 适合做本地仓库镜像索引。

### BASE

| 项 | 值 |
| --- | --- |
| 覆盖 | **>12,000 个内容提供方, >400,000,000 文档** |
| 接口 | OAI-PMH (免费) + HTTP 接口 (**需申请 API key**) |
| 申请 | 官网表单, 说明用例, 数日内邮件下发 |
| 内容 | 仅元数据 (Dublin Core + 扩展) |

覆盖最广, 但需申请 key, 且只有元数据。

## 6. 汇总对照

| 渠道 | 类型 | 规模 | 全文 | 额度 | 匿名 |
| --- | --- | --- | --- | --- | --- |
| CORE | 聚合 (含托管) | 5700 万 PDF | ✅ 自托管 | 5 次/10 秒 | ✅ |
| OpenAIRE | 聚合 dump | — | ❌ 仅元数据 | — | ✅ |
| BASE | 聚合 | 4 亿+ | ❌ 仅元数据 | 需申请 key | ❌ |
| DOAJ | 期刊目录 | 1369 万文章 | ❌ 仅入口链接 | 2 req/s | ✅ |
| SciELO | 区域库 | 约 100 万 | ⚠️ 需回源抓 | — | ✅ (元数据) |
| J-STAGE | 区域库 | 约 4.5 万 | ❌ 禁止批量 | — | ✅ (元数据) |
| CNKI / 万方 | 商业 | — | ❌ 付费墙 | — | ❌ |

## 7. 接入优先级 (二期)

```
1. CORE         机构库全文最实用, 免注册
2. OpenAIRE     CC BY 4.0 全量, 本地镜像索引
3. DOAJ         判定「是否纯 OA 期刊」+ 拿落地页链接
4. BASE         需申请 key, 最后考虑
5. SciELO       区域覆盖, 只做元数据
6. J-STAGE      只做元数据, 严禁批量下载全文
```
