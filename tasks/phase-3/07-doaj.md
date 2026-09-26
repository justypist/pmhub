# 18 · DOAJ

> `services/doaj.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md)
> 二期。期刊层面的 OA 判定 + 文章落地页链接。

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
- 不做 data dump (需邮件申请, 一期二期都不申请)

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
    fulltext_links: tuple[str, ...]   # link[].type == "fulltext"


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


def oai_iter_records(
    http: HttpClient, *, prefix: str = "oai_doaj"
) -> Iterator[DoajArticle]:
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

- [ ] `page_size > 100` 时被钳制到 100 (或抛 `ValueError`), 不发无效请求
- [ ] `fulltext_links` 只取 `type == "fulltext"` 的 link
- [ ] `search_journals` 的 ISSN 字段正确解析 (含连字符形态)
- [ ] `fetch_journal_csv` 支持断点续传
- [ ] OAI 每页 300 条, resumptionToken 续页
- [ ] 测试用 JSON fixture + OAI XML fixture, 离线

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

**一期二期都不申请** —— API + OAI + CSV 已够用。

### `oai_dc` vs `oai_doaj` 的字段差异

`oai_doaj` 字段更细但**需确认其 coverage 是否完整** (是否所有记录都用这个 prefix 提供)。
实现时用真实响应确认。

### 与 PMC / EPMC 的重叠

DOAJ 收录的期刊多数也在 PMC。**价值在于补充「不在 PMC 的纯 OA 期刊」**。
