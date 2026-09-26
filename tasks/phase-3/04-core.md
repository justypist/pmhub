# 15 · CORE

> `services/core.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
> 二期。**唯一自己托管 5700 万 PDF 的聚合器** —— 机构库全文的最实用入口。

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
    download_url: str | None      # ⭐ 自托管 PDF 直链
    full_text: str | None         # ⭐ 正文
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

- [ ] 限流遵守 5 次/10 秒 (可用假时钟测试)
- [ ] `download_url` 与 `full_text` 可能为 `None`, 正确解析
- [ ] `get_work` 支持 CORE id 与 DOI 两种入参
- [ ] 测试用 JSON fixture, 离线
- [ ] 不 import `pmhub.*` 中除 `services.net` / `services.ids` 外的任何模块

## 8. 风险与未知

### 是否需要 API key

实测免注册可用, 但**未实测无限额与有限额的具体差异**。
免费层的速率 (5 次/10 秒) 对全量建表远远不够。

**策略**: CORE 只做**按需富化** (对已知 DOI 查全文 URL), 不做全量遍历。
若要做全量, 需联系 CORE 申请更高额度。

### `fullText` 字段的体积

若记录带完整正文, 单条可能很大。**流式解析时不要一次 build 全部记录**。

### T&C 的商用边界

官方说"允许商用 (受 T&C 约束)", 但**具体条款未细读**。
若项目后续有商用需求, 需重新确认。

### 与 OpenAIRE / BASE 的重叠

三者都覆盖机构库, 重叠度高。**建议优先 CORE** (唯一有全文),
OpenAIRE 与 BASE 只在 CORE 覆盖不足时补充。
