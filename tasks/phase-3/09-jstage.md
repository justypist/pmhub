# 09 · J-STAGE

> `services/jstage.py` · 状态 **N/A (已评估, 不实施)** · 依赖: [00 net](../phase-1/00-net.md)
> 三期, **不实施**。仅元数据, 且条款明确禁止批量下载全文。见 §7。

## 1. 目标

提供 J-STAGE (日本科学技术信息集成系统) 的 WebAPI 取数能力: 仅元数据。

## 2. 范围

### 做

- WebAPI 的三种 service 查询
- Atom XML 响应解析
- 单篇元数据查询

### 不做

- ⚠️ **绝不做全量爬取** —— 条款明确禁止
- **不批量下载全文 PDF** —— 同上
- 不做单篇之外的任何抓取

## 3. 接口草案

```python
API_BASE = "https://api.jstage.jst.go.jp/searchapi/do"


@dataclass(frozen=True, slots=True)
class JStageArticle:
    article_id: str
    title: str | None
    authors: tuple[str, ...]
    journal_title: str | None
    volume: str | None
    number: str | None
    page: str | None
    publication_date: str | None
    doi: str | None
    language: str | None


def search(
    http: HttpClient, *, service: int, material: int, query: Mapping[str, str]
) -> tuple[JStageArticle, ...]:
    """WebAPI 查询。service 1/2/3, material 1..5。"""


def count(http: HttpClient, *, material: int) -> int:
    """返回 totalResults。"""
```

## 4. 源的事实

### WebAPI

`https://api.jstage.jst.go.jp/searchapi/do?service={1|2|3}&material={1..5}`

实测可用, **仅元数据 (Atom XML)**。

### 规模 (实测 totalResults)

| material | 数量 |
| --- | --- |
| 1 | 9,712 |
| 2 | 26,853 |
| 3 | 7,678 |
| 4 | 359 |
| 5 | 71 |

总计约 **44,673** —— 规模很小。

### ⚠️ 条款明确禁止批量下载

Browsing Policy Article 3 原文, 属禁止行为:

> Acts of downloading a **large amount of the Registered Data using mechanical or
> equivalent means**

单篇 PDF 直链**可用** (实测
`https://www.jstage.jst.go.jp/article/jjspe/90/1/90_1/_pdf` → 200)。
但**不得机械化批量下载**。

### material 编号的含义未确认

实测统计了 5 个 material 的数字, 但**它们各自对应什么内容类型未知**
(可能是 论文 / 综述 / 资料 / 快报 等)。文档页需进一步确认。

完整事实见 [../docs/sources/fulltext-others.md](../../docs/sources/fulltext-others.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO

**不依赖 [01 ids](../phase-1/01-ids.md)**: 返回原生 `doi` 字段。

## 6. 验收标准

- [ ] Atom XML 用 `xml.etree.ElementTree` 解析, 命名空间正确
- [ ] `count` 返回整数
- [ ] 分页参数正确 (WebAPI 的分页机制需从文档确认)
- [ ] 测试用 Atom XML fixture, 离线

## 7. 风险与未知

### 规模小 + 无全文 + 有条款限制 = 极低优先级

四个因素叠加:

| 因素 | 说明 |
| --- | --- |
| 规模 | 约 4.5 万篇, 相比 PMC 的 1200 万可忽略 |
| 元数据 | 只能拿元数据, 全文抓不了 |
| 条款 | **明确禁止批量下载**, 机械抓取属违规行为 |
| 语言 | 多数为日文文献, 与主流的英文语料重合度低 |

**建议: 这一项可以不实施。** 保留任务文档是为了记录「已评估且为何不做」,
而非待办。若将来有日本文献的明确需求再启动。

### 分页机制未确认

WebAPI 的分页参数 (`start` / `count`?) 与上限**未实测**。
文档页需进一步确认。

### 单篇按需抓取是允许的

条款禁止的是「大规模机械化下载」。**单篇用户主动触发的抓取不在禁止范围**。
若本期有「按需取全文」的功能, J-STAGE 可以作为其中一个来源接入 ——
但必须是用户驱动的单次请求, 不能是后台批量任务。

这条边界要写进实现注释。
