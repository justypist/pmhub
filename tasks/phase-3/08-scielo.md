# 08 · SciELO

> `services/scielo.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
> 三期。拉美/伊比利亚的区域覆盖。

## 1. 目标

提供 SciELO ArticleMeta API 的取数能力: 各集合的文章元数据与全文位置。

## 2. 范围

### 做

- `/article/identifiers/` 列举文章 ID
- `/article/` 取单篇完整元数据 (含 `fulltexts` 字段)
- `/journal/identifiers/` 与 `/collection/identifiers/`

### 不做

- **不抓 `scielo.br` 的全文** —— 该站有 bunny-shield / Cloudflare 防护, 实测 403
- 不做全量爬取

## 3. 接口草案

```python
API_BASE = "https://articlemeta.scielo.org/api/v1"
COLLECTIONS = (
    "scl",
    "mex",
    "arg",
    "chl",
    "col",
    "esp",
    "cri",
    "cub",
    "ury",
    "ven",
    "bol",
    "per",
    "ecu",
    "par",
)


@dataclass(frozen=True, slots=True)
class ScieloArticle:
    code: str  # 如 'S0034-89102020000100100'
    collection: str
    doi: str | None
    title: str | None
    journal_title: str | None
    publication_date: str | None
    fulltexts: Mapping[str, Mapping[str, str]]  # {'pdf': {'pt': url}, 'html': {...}}


def iter_identifiers(
    http: HttpClient, collection: str, *, limit: int | None = None
) -> Iterator[str]:
    """列举某集合的文章 code (用 limit/offset 分页)。"""


def get_article(http: HttpClient, code: str, collection: str) -> ScieloArticle | None:
    """取单篇完整元数据。"""


def iter_journals(http: HttpClient, collection: str) -> Iterator[str]: ...
```

## 4. 源的事实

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

### `/article/` 的 `fulltexts` 字段

实测 2026 年新文章:

```json
{"pdf": {"pt": "http://www.scielo.br/pdf/..."}, "html": {"pt": "..."}}
```

**老文章只有 html** —— 「有无 PDF」在时间维度上不一致, 解析要能处理。

### ⚠️ 无官方 bulk 全文下载

全文 PDF/XML 需回 `scielo.br` 抓, 而该站有 **bunny-shield / Cloudflare 防护**,
实测带 `?format=xml` 与脚本抓取均 **403**。

→ **元数据可批量, 全文抓取需按站点条款限速, 不保证。**

### 文档

`scielo.readthedocs.io` 只有 API 文档。

完整事实见 [../docs/sources/fulltext-others.md](../../docs/sources/fulltext-others.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO
- [01 ids](../phase-1/01-ids.md) —— DOI 归一

## 6. 验收标准

- [x] `iter_identifiers` 用 limit/offset 正确分页, 不重复不遗漏
- [x] `fulltexts` 字段的嵌套结构 (语言 → URL) 正确解析
- [x] **只有 html 没有 pdf 的老文章**正确解析 (不假设 pdf 必存在)
- [x] 未收录的 code 返回 `None`
- [x] 测试用 JSON fixture, 离线

**实测覆盖率 100%** (228 语句 / 88 分支, 43 个测试)。

## 7. 风险与未知

### 全文抓取可能做不了

实测 `scielo.br` 对脚本抓取返回 403。**这意味着本任务的全文能力可能为零**,
只能提供元数据 + 全文链接 (链接本身可用, 但程序抓不了)。

→ **定位为「元数据源 + 链接提供者」**, 实际下载交给用户或本期再攻防护。

### 集合列表的完整性

代码里列的 14 个集合是从文档推断的。**实测只验证了 6 个 (scl/mex/arg/chl/col/esp)**。
其余集合的实际文章数为 `0` 或不存在。

→ 实现时先跑 `/collection/identifiers/` **拿到真实集合列表**, 不要硬编码。

**实现后实测**: `/collection/identifiers/` 返回 36 条, 每条带 `is_active` /
`journal_count`。本模块因此**不硬编码集合常量**, 只提供 :func:`list_collections`
让调用方先取真实列表。

### `code` 与 DOI 的对应

SciELO 的 `code` (如 `S0034-89102020000100100`) 是它自己的 ID。
**与 DOI 的对应需要从 `/article/` 响应里取**, 不是所有文章都有 DOI。

→ 没有 DOI 的文章**无法连到现有 ID 图谱** (除非有 PMID)。
这批记录的覆盖率贡献有限。

**实现后实测**: 老记录 (1998 年那批) 确实没有 DOI —— 顶层没有 `doi`,
`article.v337` 也没有。新记录 (2026 年那批) 两者都有, 且 `identifier` 列表
(`/article/identifiers/`) 里也已经带 `doi` 字段。所以**新记录能接上图谱,
老记录接不上**。

### 是否有 OAI-PMH

文档提到 SciELO 有 OAI 接口, **本次未实测**。若有, 可能比 REST 更适合全量 harvest。

**本次也未实测**, 仍按 REST 实现。

### 实现后的实测更正

1. **`/article/` 未收录时返回字面量 `null`** (HTTP 200), 不是 404。
   **传错 `collection` 也一样返回 `null`** —— 两者本模块都归一成 `None`,
   所以「集合名打错」在单篇查询里是不可见的 (先跑 :func:`list_collections` 确认)。
2. **`limit` 实测封顶 1000** (请求 10000 只回 1000), 静默钳制。
3. **`fulltexts` 是 `{format: {language: url}}`** —— 两层嵌套, 本模块摊平成
   :class:`ScieloFulltext` 元组。实测 1998 年的记录**只有 html 没有 pdf**,
   2026 年两种都有; 「有没有 pdf」是数据问题而不是结构问题。
4. **字段布局有两代** —— 新记录顶层有 `doi` / `publication_date` /
   `publication_year` / `document_type`, 老记录没有, 信息全在 `article.vNNN`
   里。本模块**两条路都走**, 顶层优先。几个可靠的字段号:
   `v880` (code) / `v12` (多语言标题) / `v977` (老记录的单语言标题) /
   `v337` (DOI, 带语言) / `v30` (期刊简称) / `v31`/`v32` (卷/期) /
   `v83`/`v978` (摘要) / `v85` (关键词) / `v10` (作者, `n` 名 + `s` 姓) /
   `v35` (ISSN, 老记录只有一个)。
5. **`title` 块是期刊元数据而不是标题** —— 顶层 `title` 是个对象
   (`{code, issns, v100, ...}`), 文章标题在 `article.v12`。命名容易误解。
6. **`journal.issns` 与 `article.v35` 可能重复** —— 本模块去重。
