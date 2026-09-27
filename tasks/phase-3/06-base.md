# 06 · BASE

> `services/base.py` · 状态 **N/A (已评估, 不实施)** · 依赖: [00 net](../phase-1/00-net.md)
> 三期, **不实施**。覆盖最广但需申请 API key, 且只有元数据。见 §7。

## 1. 目标

提供 BASE 的取数能力: OAI-PMH (免费) 与 HTTP 接口 (需 key)。

## 2. 范围

### 做

- OAI-PMH 的 Identify / ListRecords (免费)
- HTTP 接口 (需 key) 的封装

### 不做

- 不追全文 (BASE 只给元数据与外部链接)
- 不做机构的独立接口 (BASE 是聚合层)

## 3. 接口草案

```python
OAI_BASE = "https://api.base-search.net/cgi-bin/BaseHttpSearchInterface.fcgi"
HTTP_BASE = "https://api.base-search.net"


@dataclass(frozen=True, slots=True)
class BaseRecord:
    """BASE 的 Dublin Core + 扩展记录。"""

    identifier: str
    title: tuple[str, ...]
    creator: tuple[str, ...]
    doi: str | None
    publication_date: str | None
    source: str | None  # 内容提供方
    language: tuple[str, ...]
    url: tuple[str, ...]


def oai_identify(http: HttpClient) -> str: ...


def oai_iter_records(
    http: HttpClient, *, set_spec: str | None = None, from_date: str | None = None
) -> Iterator[BaseRecord]:
    """OAI harvest (免费)。"""


def http_search(
    http: HttpClient, query: str, *, api_key: str, page_size: int = 100
) -> tuple[BaseRecord, ...]:
    """HTTP 接口检索。**需 API key。**"""
```

## 4. 源的事实

| 项 | 值 |
| --- | --- |
| 覆盖 | **>12,000 个内容提供方, >400,000,000 文档** |
| 接口 | OAI-PMH (免费) + HTTP 接口 (**需申请 API key**) |
| 申请 | 官网表单, 说明用例, 数日内邮件下发 |
| 内容 | **仅元数据** (Dublin Core + 扩展) |

官方 API 指南 PDF 在 `https://api.base-search.net/`。

完整事实见 [../docs/sources/fulltext-others.md](../../docs/sources/fulltext-others.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO

## 6. 验收标准

- [ ] `oai_iter_records` 用 resumptionToken 续页
- [ ] `http_search` 的 `api_key` 是显式参数, 不读环境变量
- [ ] Dublin Core 的重复元素 (`title` / `creator` / `url` 都可能多值) 正确解析为 tuple
- [ ] 测试用 OAI XML fixture, 离线

## 7. 风险与未知

### 为什么优先级低

BASE 的三个劣势叠加:

| 劣势 | 说明 |
| --- | --- |
| **需申请 key** | 有等待周期, 阻塞开工 |
| **只有元数据** | 全文还要回源抓, 而源站多数有防护 |
| **与 CORE / OpenAIRE 重叠** | 覆盖的机构库高度重合 |

**建议**: 在 CORE (有全文) 与 OpenAIRE (许可干净) 都不足时再考虑。
**这个任务实现为 N/A (已评估, 不实施), 不保留待办状态。**

### OAI-PMH 与 HTTP 接口的能力差异

文档提到 OAI-PMH 免费但**能力受限** (可能是速率或字段)。
**具体限制未读官方 PDF 确认**。实现前需确认免费层能拿到什么。

### 400M 文档里有大量非文献内容

BASE 覆盖机构的各类产出 (数据集、学位论文、报告等), 不全是期刊论文。
**过滤策略需要设计** —— 但这属于 ingest 层的问题。
