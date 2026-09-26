# 10 · Unpaywall

> `services/unpaywall.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md)
> 二期。OA 全文路由的补充, 与 [OpenAlex](04-openalex.md) 互补。

## 1. 目标

按 DOI 查 OA 状态与全文位置。**只做 REST API, 不做快照**。

## 2. 范围

### 做

- 单 DOI 查询
- 从响应中提取全部 OA location (含仓储版)

### 不做

- ⚠️ **不做 snapshot 摄取** —— 官方已停止生成半年度快照, 明确指向 OpenAlex
- 不做 Data Feed (付费产品)
- 不做 Simple Query Tool 的批量粘贴 (是给人用的界面)

## 3. 接口草案

```python
API_BASE = "https://api.unpaywall.org/v2"


@dataclass(frozen=True, slots=True)
class OaLocation:
    url: str | None
    url_for_pdf: str | None
    url_for_landing_page: str | None
    host_type: str | None  # 'repository' | 'publisher'
    version: str | None
    license: str | None
    evidence: str | None


@dataclass(frozen=True, slots=True)
class UnpaywallRecord:
    doi: str
    is_oa: bool
    oa_status: str | None  # gold / hybrid / bronze / green / closed
    best_oa_location: OaLocation | None
    oa_locations: tuple[OaLocation, ...]
    first_oa_location: OaLocation | None
    has_repository_copy: bool
    journal_is_in_doaj: bool
    data_standard: int | None


def get_by_doi(http: HttpClient, doi: str, *, email: str) -> UnpaywallRecord | None:
    """按 DOI 查。不存在返回 None。email 必填 (源侧校验真实性)。"""
```

## 4. 源的事实

| 项 | 值 |
| --- | --- |
| URL | `https://api.unpaywall.org/v2/{doi}?email=...` |
| **限额** | **100,000 calls/day** |
| 认证 | 免费, 无需 key, **必须带真实 email** |
| 假邮箱 | 422 `Please use your own email address` |
| 覆盖 | **仅 Crossref DOI**, DataCite DOI 不含 |

实测 `10.1038/nature12373` → `best_oa_location.url_for_pdf` =
`https://www.nature.com/articles/nature12373.pdf`, 同时 `oa_locations` 里有 arXiv 版
`https://arxiv.org/pdf/1304.1068`。

**`oa_locations` 的价值**: 能给出「另一个可下载副本」(实测能从 arXiv 兜到绿 OA)。
这是 OpenAlex 单一 `best_oa_location` 给不了的。

### ⚠️ `updated` 字段是坑

实测该字段是字面值 **`"deprecated"`** (Crossref/数据源迁移遗留)。
**不能用来做变更检测。**

### snapshot 已停止

官方原文: *"We're no longer creating semi-annual Unpaywall snapshots... you can get
all of the data that is in Unpaywall (and much more) by downloading the latest
snapshot from OpenAlex."*

**唯一剩下的批量产品是付费 Data Feed。**

完整事实见 [../docs/sources/fulltext-others.md](../../docs/sources/fulltext-others.md)
与 [../docs/sources/openalex.md](../../docs/sources/openalex.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO

⚠️ **不依赖 [01 ids](../phase-1/01-ids.md)** —— URL 里的 DOI 由调用方保证已归一
(`10.1038/nature12373` 这种裸形态), service 只做 URL 拼装。
按 URL 里的值原样发出 (`GET /v2/{doi}?email=...`)。

## 6. 验收标准

- [x] `email` 是**必填参数**, 缺失或形态不对时抛 `ValueError` (不发出无 email 的请求)
- [x] 422 (假邮箱) 冒泡为 `InvalidEmail`, **不被当成「未找到」**
- [x] 解析出 `oa_locations` 全部条目, 不止 best
- [x] `updated` 字段**不被使用** (dataclass 里直接省略)
- [x] 测试用 JSON fixture (三份真实响应), 离线
- [x] ruff / ty / pytest 全绿, 覆盖率 100%

## 7. 风险与未知

### 100k/day 额度与「全量」的矛盾

若目标是「把 OpenAlex 的 2.2 亿 DOI 全部路由一遍」, 10 万/天需要 2200 天。
→ **Unpaywall 只能做增量富化, 不能做全量建表**。全量路由必须走 OpenAlex 快照。

配额已按天记账: 端点配了 `daily_budget=100_000`, 计数器落
`<state_dir>/quota/unpaywall-api.json`, **进程重启不重置**, 用尽时抛
`QuotaExceeded` (硬失败, 不是静默变慢)。

### 与 OpenAlex 的关系

同一团队 (OurResearch), 2025 年末合并到同一数据库。
**两者数据应高度一致**, 但 Unpaywall 的 `oa_locations` 更完整。

**建议**: 全量走 OpenAlex, 对「OpenAlex 说有 OA 但没 pdf_url」的那 33% 用 Unpaywall 补。
这样能把 10 万/天的额度用在刀刃上。service 为此提供了 `repository_pdf_urls`
(去重、保持源顺序的仓储版直链), 实测能从 Nature 那篇兜到 arXiv 版。

### 邮箱的处理

服务契约要求 **不读环境变量** (见 [契约 §3.3](../index.md#33-状态与副作用))。
email 必须由调用方传入。**CLI 层从配置读取**, service 不管来源。

## 8. 实现后的实测更正

### ⚠️ 源侧 404 回的是 HTML 页, 不是 JSON

`GET /v2/10.9999/does-not-exist-xyz?email=...` → **404 + `<html>...Not Found</html>`**
(Flask 的默认错误页)。所以「不存在」的判据**只能是状态码 404**,
不能像 OpenAlex 那样去看响应体里的 `error` 字段。实现按状态码判断。

### ⚠️ `updated` 字段: 顶层是时间戳, location 上是 `"deprecated"`

原文档笼统说「`updated` 是字面值 `deprecated`」—— 实测**两层不一样**:

| 位置 | 实测值 |
| --- | --- |
| 记录顶层 `updated` | `"2026-08-26T18:58:27Z"` (正常时间戳) |
| `best_oa_location.updated` | **`"deprecated"`** |
| `oa_locations[].updated` | **`"deprecated"`** |

两层含义不同、极易用错, 所以实现里**两个都不收进 dataclass**, 变更检测一律走
OpenAlex 的水位线。原文档的结论 (「不能用来做变更检测」) 成立, 但成因要写对。

### 邮箱校验: `@` 就够

实测 `typist@gmail.com` / `someone@somewhere.edu` 都返回 200 (源侧只判「像不像
真实邮箱」, 不查域名是否存在), 而 `fake@fake.fake` 会 422。
实现只做最低限度检查 (`@` 存在且非空), 把源侧 422 作为权威判据冒泡成
`InvalidEmail`。

### 422 的响应体是 JSON, 可用作诊断

```json
{"HTTP_status_code": 422, "error": true, "message": "Please use your own email address..."}
```

`InvalidEmail.body` 里带着它, 便于调用方定位配置问题。
