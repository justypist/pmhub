# 04 · CORE

> `services/core.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
> 三期。**唯一自己托管 5700 万 PDF 的聚合器** —— 机构库全文的最实用入口。

## 1. 目标

提供 CORE 的取数能力: 检索 API 与全文下载 URL 与正文。

## 2. 范围

### 做

- `/v3/search/works` 检索与分页
- 从记录里取 `downloadUrl` 与 `fullText`
- 按 DOI 查询

### 不做

- 不做 OAI-PMH (CORE 有, 但 API 更直接)
- 不做 CORE 的 data dump (需另外申请)

## 3. 接口草案

```python
API_BASE = "https://api.core.ac.uk/v3"


@dataclass(frozen=True, slots=True)
class CoreWork:
    id: int
    doi: str | None
    title: str | None
    abstract: str | None
    year_published: int | None
    download_url: str | None  # ⭐ 自托管 PDF 直链
    full_text: str | None  # ⭐ 正文
    publisher: str | None
    language: str | None


def search_works(
    http: HttpClient, query: str, *, limit: int = 100, offset: int = 0
) -> tuple[CoreWork, ...]:
    """检索。"""


def get_work(http: HttpClient, core_id: int | str) -> CoreWork | None:
    """按 CORE id 或 DOI 取单条。"""


def iter_search(
    http: HttpClient, query: str, *, page_size: int = 100, limit: int | None = None
) -> Iterator[CoreWork]:
    """分页遍历。"""
```

## 4. 源的事实

| 项 | 值 |
| --- | --- |
| API | `https://api.core.ac.uk/v3/search/works?...` |
| **限额** | **1 batch 或 5 单请求 / 10 秒** |
| 认证 | **免注册即可用**, 注册可提速 (通常付费, 会员免费) |
| 商用 | 允许 (受 T&C 约束) |
| 规模 | 官方: *"490M free to read full text research papers with **57M PDFs hosted directly by CORE**"* |
| 记录字段 | 含 **`downloadUrl`** 与 **`fullText`** |

实测: 查 "machine learning" → totalHits = 7,035,720。

**CORE 的独特价值**: 其他聚合器 (OpenAIRE / BASE) 只给元数据与外部链接,
**只有 CORE 自己托管 PDF**。这使它成为「机构库绿 OA 全文」的实际下载源。

完整事实见 [../docs/sources/fulltext-others.md](../../docs/sources/fulltext-others.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO
- [01 ids](../phase-1/01-ids.md) —— DOI 归一

## 6. ⚠️ 限额的特殊性

**5 次 / 10 秒** 是滑动窗口, 与「每秒 N 次」的令牌桶模型不同。

→ [一期 00](../phase-1/00-net.md#预置端点) 的 `Endpoint` 需要能表达这种形态,
或者 CORE 这个 service
**自带一个滑动窗口限流器**。这是任务 00 实现时要考虑的边界情况。

出处: [../docs/fetch.md §1](../../docs/fetch.md#1-限流额度汇总)

## 7. 验收标准

- [x] 限流遵守 10 次 / 10 分钟 (用假时钟测滑动窗口, 见 `net.py` 的 `_SlidingWindow`)
- [x] `download_url` 与 `full_text` 可能为 `None`, 正确解析
- [x] `get_work` 支持 CORE id 与 DOI 两种入参
- [x] 测试用 JSON fixture, 离线
- [x] 不 import `pmhub.*` 中除 `services.net` / `services.ids` 外的任何模块

**`get_work` 只支持整数 id** —— 实测 `/v3/works/doi:<DOI>` 返回 404
`No route found`, 所以「按 DOI 取单条」只能走 `search_works(q=doi:"...")`,
而且会命中同一 DOI 的多条记录 (不同 provider 各一条)。任务文档要求的
「两种入参」在源侧不成立, 已在 §8 记录。

**实测覆盖率 100%** (134 语句 / 38 分支, 35 个测试)。

## 8. 风险与未知

### 是否需要 API key

实测免注册可用, 但**未实测无限额与有限额的具体差异**。
免费层的速率 (5 次/10 秒) 对全量建表远远不够。

**策略**: CORE 只做**按需富化** (对已知 DOI 查全文 URL), 不做全量遍历。
若要做全量, 需联系 CORE 申请更高额度。

### `fullText` 字段的体积

若记录带完整正文, 单条可能很大。**流式解析时不要一次 build 全部记录**。

**实现后实测**: 匿名用户的 `fullText` **恒为占位串**
`"Not available for public API users."` (实测所有记录都是这一句),
所以本模块没有流式解析的问题 —— 但 ``CoreWork.full_text`` 仍然原样保留它,
因为「源侧说了什么」比「我们猜它有没有正文」更可靠。

### T&C 的商用边界

官方说"允许商用 (受 T&C 约束)", 但**具体条款未细读**。
若项目后续有商用需求, 需重新确认。

### 与 OpenAIRE / BASE 的重叠

三者都覆盖机构库, 重叠度高。**建议优先 CORE** (唯一有全文),
OpenAIRE 与 BASE 只在 CORE 覆盖不足时补充。

### 实现后的实测更正

1. **限额是 `10 次 / 10 分钟`, 不是「5 次 / 10 秒」** —— 实测响应头
   `x-ratelimit-limit: 10` + `x-ratelimit-retry-after: <now+600s>`,
   触发后连 3 秒一次的节奏也继续 429。文档的「5 次 / 10 秒」与实测不符。
   对应 :class:`pmhub.services.net.Endpoint` 的 `window=(10, 600.0)`。
2. **路径必须带尾斜杠** —— `/v3/search/works?q=...` 返回 **301** 跳到
   `/v3/search/works/?q=...`。传输层**不跟随重定向** (只把 3xx 之外的状态
   映射成错误, 实测 301 会走到 `FetchError`), 所以必须自己写对。
3. **`/v3/works/doi:<DOI>` 不存在** —— 404 `No route found for "GET ..."`。
   只有 `/v3/works/<整数 id>` 一条路。
4. **源侧会用 HTTP 200 + `{"message":"Azure search failed ..."}` 表达过载** ——
   这不是 HTTP 层错误, 也不该被当成「0 条命中」。本模块抛
   :class:`pmhub.services.net.TransientError` (可重试的信号), 但**不自动重试**:
   它对应的窗口是 600 秒, 而端点默认退避总共只有十几秒。
5. **`downloadUrl` 常常是空串** —— 实测来自 Crossref provider 的记录没有自托管
   PDF, 只有机构库那些才有。空串归 ``None``, 并用
   :attr:`CoreWork.has_fulltext` 给出明确判据。
6. **`offset` 没有实测到的封顶** (offset=10000 仍正常返回), 与 DOAJ 的
   1000 条硬上限不同。免费层限流才是真正的瓶颈。
