# 07 · DOAJ

> `services/doaj.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md)
> 三期。期刊层面的 OA 判定 + 文章落地页链接。

## 1. 目标

提供 DOAJ (Directory of Open Access Journals) 的取数能力: 文章/期刊检索 API、
OAI-PMH、以及期刊 CSV。

## 2. 范围

### 做

- 文章与期刊的检索 API
- OAI-PMH (`oai_dc` 与 `oai_doaj` 两种 prefix)
- 期刊 CSV 直接下载 (25.6 MB)

### 不做

- **不期望它提供全文** —— DOAJ 只给 `link[].type=="fulltext"` 的入口链接
- 不做 data dump (需邮件申请, 各期均不申请)

## 3. 接口草案

```python
API_BASE = "https://doaj.org/api/search"
OAI_BASE = "https://doaj.org/oai"
CSV_URL = "https://doaj.org/csv"


@dataclass(frozen=True, slots=True)
class DoajArticle:
    doi: str | None
    title: str | None
    journal_issn: tuple[str, ...]
    publication_date: str | None
    fulltext_links: tuple[str, ...]  # link[].type == "fulltext"


@dataclass(frozen=True, slots=True)
class DoajJournal:
    issn: str | None
    eissn: str | None
    title: str | None
    publisher: str | None
    oa_start_year: int | None
    license: tuple[str, ...]


def search_articles(
    http: HttpClient, query: str, *, page: int = 1, page_size: int = 100
) -> tuple[DoajArticle, ...]:
    """检索文章。page_size 实测封顶 100。"""


def search_journals(
    http: HttpClient, query: str, *, page: int = 1, page_size: int = 100
) -> tuple[DoajJournal, ...]: ...


def fetch_journal_csv(http: HttpClient, dest: Path) -> Path:
    """下载期刊 CSV (25.6 MB), 含 23,544 种期刊。"""


def oai_iter_records(http: HttpClient, *, prefix: str = "oai_doaj") -> Iterator[DoajArticle]:
    """OAI harvest。ListRecords 每页 300 条。"""
```

## 4. 源的事实

### 规模 (实测)

| 指标 | 值 |
| --- | --- |
| 文章 | **13,697,335** |
| 期刊 | **23,544** 种 |
| OAI `completeListSize` | 16,201,483 (按更新时间口径, 与 API 不同) |

**API `pageSize` 实测封顶 100** (请求 100/500/1000 都只回 100)。

### ⚠️ DOAJ 不提供自己的全文

能拿到的只是**元数据 + 一个 `link[].type=="fulltext"` 字段**。

实测 `10.1371/journal.pone.0000217` 的 link 指向
`http://europepmc.org/articles/PMC1790863?pdf=render` ——
即它是一个**全文入口链接**, 不是稳定直链, 且**经常指向别处**。

记录含 DOI + 期刊 ISSN, **无 PMID**。

### OAI-PMH

| 入口 | 内容 |
| --- | --- |
| `https://doaj.org/oai.article` | 文章 |
| `https://doaj.org/oai` | 期刊 |

`metadataPrefix`: `oai_dc` 与 `oai_doaj` (后者字段更细:
language / publisher / journalTitle / eissn / publicationDate 等)。
ListRecords 每页 **300 条**。

### 限额

**2 req/s**, 允许突发 (最多 5 个排队)。

完整事实见 [../docs/sources/fulltext-others.md](../../docs/sources/fulltext-others.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO

**不依赖 [01 ids](../phase-1/01-ids.md)**: 返回原生 `doi` 字段, 归一交给 ingest。

## 6. 验收标准

- [x] `page_size > 100` 时被钳制到 100 (或抛 `ValueError`), 不发无效请求
- [x] `fulltext_links` 只取 `type == "fulltext"` 的 link
- [x] `search_journals` 的 ISSN 字段正确解析 (含连字符形态)
- [x] `fetch_journal_csv` 支持断点续传
- [x] OAI 每页 300 条, resumptionToken 续页
- [x] 测试用 JSON fixture + OAI XML fixture, 离线

**实测覆盖率 100%** (284 语句 / 94 分支, 56 个测试)。

## 7. 风险与未知

### "全文入口链接" 的可靠性

实测它指向 `europepmc.org` —— 而 `europepmc.org` 主站被 Cloudflare 全站拦截
(见 [fetch.md §2](../../docs/fetch.md#2-反爬与网关状况-实测))。

→ **DOAJ 给的 fulltext link 可能不可用**。它的价值主要在**期刊层面**:
判定「某期刊是否纯 OA」以及拿到 ISSN → 期刊元数据。

### 期刊 CSV 是即时可用的小文件

`https://doaj.org/csv` 实测 25.6 MB 可直接下载, **无需申请**。
这是 DOAJ 最省力的一项 —— 23,544 种期刊的完整元数据。

**建议**: 这个 CSV 优先做, 文章 API 次之。

### data dump 需申请

官方: *"access to the dumps is granted on a case-by-case basis"*,
需邮件说明身份/机构/用途。premium 用户每日生成, 普通用户每月。

**各期均不申请** —— API + OAI + CSV 已够用。

### `oai_dc` vs `oai_doaj` 的字段差异

`oai_doaj` 字段更细但**需确认其 coverage 是否完整** (是否所有记录都用这个 prefix 提供)。
实现时用真实响应确认。

**实现后实测**: 两者都能用。`oai_dc` 外面还套一层
`oai_dc:dc` (命名空间是 `http://www.openarchives.org/OAI/2.0/oai_dc/`,
**不是** `purl.org` 那套 DC 命名空间) —— 只按 DC 的 `purl.org` 找会全部落空。
真正的字段 (`dc:title` 等) 才在 `http://purl.org/dc/elements/1.1/` 下。
`oai_doaj` 没有这层包装。

### 与 PMC / EPMC 的重叠

DOAJ 收录的期刊多数也在 PMC。**价值在于补充「不在 PMC 的纯 OA 期刊」**。

### 实现后的实测更正

1. **API 有 1000 条的硬上限** —— `page=11&pageSize=100` 与 `page=100`
   都返回 HTTP 400 `You cannot access results beyond 1000 records via this API.`。
   所以 `search_articles` / `search_journals` **翻不到全量**; 要全量文章元数据
   必须走 OAI-PMH (`completeListSize` 实测 16,204,946)。
   本模块的 `iter_*` 到 `page > 10` 就停, 不发注定 400 的请求。
2. **`pageSize` 是静默钳制** —— 请求 100/500/1000 都只回 100 条且不报错。
   `page_size > 100` 时本模块自己钳制, 不抛错 (与验收标准的第一条一致)。
3. **期刊 CSV 是 302 到 S3 预签名 URL**, 实测
   `X-Amz-Expires=3600` —— **一小时后过期**。断点续传仍可用, 但每次重试会拿到
   新 URL。它没有 1000 条上限, 是拿全量期刊 (23,544 种) 的**唯一**途径。
4. **`/search/articles` 与 `/search/journals` 的字段布局不同** ——
   期刊把 ISSN 放在 `bibjson.pissn` / `bibjson.eissn`, 文章放在
   `bibjson.identifier[]` (`type` 为 `pissn` / `eissn` / `doi`)。
5. **文章没有完整日期** —— 源侧只给 `year` / `month` 两个字符串字段,
   本模块拼成 `YYYY-MM`; 缺 month 时只给 year。
6. **`fulltext_links` 实测可能是 https 的出版商链接** (本样本里那条 OAI 记录
   指向 `https://www.jmir.org/...`, 不是文档里那个 europepmc 例子), 但仍然
   只是**入口链接** —— 不要当稳定直链。
7. **`abstract` 里带 HTML 标签** (`<p>` 等), 本模块剥掉。
