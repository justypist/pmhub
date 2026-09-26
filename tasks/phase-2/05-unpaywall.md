# 10 · Unpaywall

> `services/unpaywall.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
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
    host_type: str | None       # 'repository' | 'publisher'
    version: str | None
    license: str | None
    evidence: str | None


@dataclass(frozen=True, slots=True)
class UnpaywallRecord:
    doi: str
    is_oa: bool
    oa_status: str | None       # gold / hybrid / bronze / green / closed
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
- [01 ids](../phase-1/01-ids.md) —— DOI 归一 (URL 里的 DOI 必须已归一)

## 6. 验收标准

- [ ] `email` 是**必填参数**, 缺失时抛 `ValueError` (不发出无 email 的请求)
- [ ] 422 (假邮箱) 能正确冒泡为可诊断的错误, 不被当成「未找到」
- [ ] 解析出 `oa_locations` 全部条目, 不止 best
- [ ] `updated` 字段**不被使用** (可在 dataclass 里直接省略)
- [ ] 测试用 JSON fixture, 离线

## 7. 风险与未知

### 100k/day 额度与「全量」的矛盾

若目标是「把 OpenAlex 的 2.2 亿 DOI 全部路由一遍」, 10 万/天需要 2200 天。
→ **Unpaywall 只能做增量富化, 不能做全量建表**。全量路由必须走 OpenAlex 快照。

一期/二期都要注意: 配额要按天记账, 否则容易被限。

### 与 OpenAlex 的关系

同一团队 (OurResearch), 2025 年末合并到同一数据库。
**两者数据应高度一致**, 但 Unpaywall 的 `oa_locations` 更完整。

**建议**: 全量走 OpenAlex, 对「OpenAlex 说有 OA 但没 pdf_url」的那 33% 用 Unpaywall 补。
这样能把 10 万/天的额度用在刀刃上。

### 邮箱的处理

服务契约要求 **不读环境变量** (见 [契约 §3.3](../index.md#33-状态与副作用))。
email 必须由调用方传入。**CLI 层从配置读取**, service 不管来源。
