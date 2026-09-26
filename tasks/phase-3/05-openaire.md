# 16 · OpenAIRE

> `services/openaire.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
> 二期。**CC BY 4.0 全量 dump** —— 许可最干净的聚合器。

## 1. 目标

提供 OpenAIRE Graph 的取数能力: 免费 CC BY 4.0 全量 dump 与 Graph API。

## 2. 范围

### 做

- 全量 dump 的下载与解析 (Zenodo 上的 tar, 内含 gz JSONL)
- Graph API 的 `researchProducts` 查询
- 老 REST 接口 (`/search/publications`) 作为回退

### 不做

- 不做 OpenAIRE 的组织 / 项目 / 资助数据集 (与文献 ID 无关)

## 3. 接口草案

```python
GRAPH_API = "https://api.openaire.eu/graph/v1/researchProducts"
LEGACY_API = "https://api.openaire.eu/search/publications"
DUMP_DOI = "https://doi.org/10.5281/zenodo.3516917"
SCHEMA_DOI = "https://doi.org/10.5281/zenodo.4238938"


@dataclass(frozen=True, slots=True)
class ResearchProduct:
    id: str
    doi: str | None
    title: str | None
    publication_date: str | None
    publisher: str | None
    type: str | None
    open_access: bool
    best_access_right: str | None
    fulltext_urls: tuple[str, ...]


def iter_dump(http: HttpClient, *, limit: int | None = None) -> Iterator[ResearchProduct]:
    """遍历 dump。分文件 ≤10 GB 的 tar, 内含 gz, 每行一条 JSON。"""


def search(
    http: HttpClient, query: str, *, page_size: int = 100
) -> tuple[ResearchProduct, ...]:
    """Graph API 检索。"""


def get_by_doi(http: HttpClient, doi: str) -> ResearchProduct | None:
    """按 DOI 查。老接口实测可用。"""
```

## 4. 源的事实

| 项 | 值 |
| --- | --- |
| 全量 dump | Zenodo 数据集 DOI `10.5281/zenodo.3516917` |
| schema | `10.5281/zenodo.4238938` |
| **许可** | **CC BY 4.0** |
| 形态 | 分文件 **≤10 GB** 的 tar (内含 gz, 每行一条 JSON) |
| Graph API | `https://api.openaire.eu/graph/v1/researchProducts` |
| 老接口 (实测可用) | `https://api.openaire.eu/search/publications?doi=...&format=json` |

**CC BY 4.0 是最干净的许可** —— 无任何使用限制, 只需署名。
这使 OpenAIRE 成为「可放心全量本地化」的少数来源之一。

完整事实见 [../docs/sources/fulltext-others.md](../../docs/sources/fulltext-others.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO
- [01 ids](../phase-1/01-ids.md) —— DOI 归一

## 6. 验收标准

- [ ] tar 内的 gz 流式解压, **不把整个 tar 展开到磁盘**
- [ ] 逐行解析 JSONL, 内存不随文件增长
- [ ] `fulltext_urls` 解析出多个 URL
- [ ] 全量 dump 的总容量**实测确认** (文档未给精确数字)
- [ ] 测试用 JSONL fixture (打包成小 tar.gz), 离线

## 7. 风险与未知

### 全量容量未实测

文档只给了「分文件 ≤10 GB」, **没有给总计**。
→ 实现前先探测 Zenodo 上的文件列表与总大小, 再决定是否全量拉。

### dump 与 API 的字段差异

Zenodo dump 的 JSON 结构可能与 Graph API 的响应结构**不同**
(类似 OpenAlex 的 jsonl vs API)。
→ 实现时分别确认, 不要假设一致。

### 与 CORE / BASE 的重叠

三者都覆盖机构库。**OpenAIRE 的优势是许可最干净 (CC BY 4.0)**,
CORE 的优势是自托管 5700 万 PDF, BASE 的优势是覆盖最广 (4 亿+) 但需 key。

**建议**: OpenAIRE 拿来做本地镜像索引 (许可无虞), 全文实际获取优先走 CORE。

### dump 的更新频率与增量

Zenodo 数据集是**版本化发布**。是否有增量机制 (类似 OpenAlex 的 `updated_date` 分区)?
**未确认**。若只有全量快照, 每次更新都要重下, 成本较高。
