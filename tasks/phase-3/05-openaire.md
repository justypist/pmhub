# 05 · OpenAIRE

> `services/openaire.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
> 三期。**CC BY 4.0 全量 dump** —— 许可最干净的聚合器。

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


def search(http: HttpClient, query: str, *, page_size: int = 100) -> tuple[ResearchProduct, ...]:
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

- [x] tar 内的 gz 流式解压, **不把整个 tar 展开到磁盘**
- [x] 逐行解析 JSONL, 内存不随文件增长
- [x] `fulltext_urls` 解析出多个 URL
- [x] 全量 dump 的总容量**实测确认** (文档未给精确数字)
- [x] 测试用 JSONL fixture (打包成小 tar), 离线

**实测覆盖率 100%** (219 语句 / 64 分支, 49 个测试)。

## 7. 风险与未知

### 全量容量未实测

文档只给了「分文件 ≤10 GB」, **没有给总计**。
→ 实现前先探测 Zenodo 上的文件列表与总大小, 再决定是否全量拉。

**实现后实测**: `https://zenodo.org/api/records/3516917` 现在 302 到
记录 id **20428976** (版本 11.1.1), files API 给出 **67 个文件**;
`publication_1..9.tar` 每个约 10.7 GB, 前 20 个大文件合计已 155 GB,
**全量约 1.1 TB**。许可仍是 CC BY 4.0。按 `/` 盘剩 808G 算,
**全量拉不下**, 只能挑 `publication_*.tar` 的子集。

### dump 与 API 的字段差异

Zenodo dump 的 JSON 结构可能与 Graph API 的响应结构**不同**
(类似 OpenAlex 的 jsonl vs API)。
→ 实现时分别确认, 不要假设一致。

**实现后实测**: **两边结构一致** —— 取 dump 的 `publication_3.tar` 第 512 字节
起的第一个成员解压后, 顶层的 key 集合与 Graph API 响应完全相同
(`authors` / `bestAccessRight` / `container` / `instances` / `pids` /
`originalIds` / `lastUpdateTimeStamp` ...)。所以本模块两边共用一个
:func:`parse_research_product`。

### 与 CORE / BASE 的重叠

三者都覆盖机构库。**OpenAIRE 的优势是许可最干净 (CC BY 4.0)**,
CORE 的优势是自托管 5700 万 PDF, BASE 的优势是覆盖最广 (4 亿+) 但需 key。

**建议**: OpenAIRE 拿来做本地镜像索引 (许可无虞), 全文实际获取优先走 CORE。

### dump 的更新频率与增量

Zenodo 数据集是**版本化发布**。是否有增量机制 (类似 OpenAlex 的 `updated_date` 分区)?
**未确认**。若只有全量快照, 每次更新都要重下, 成本较高。

**实现后实测**: **没有增量分区**, 只有版本化全量快照。记录里有
`lastUpdateTimeStamp` 与 `dateOfCollection` (可作本地水位线), 但每次仍要重下
1.1 TB。所以它只适合一次性建库。

### 实现后的实测更正

1. **Graph API 的参数是 `pid`, 不是 `doi`** —— 传 `?doi=...` 会得到
   HTTP 400 `{"message":"Unknown parameter: doi; valid parameters are: [...]"}`。
   `?pid=doi:10.1038/nature12373` 精确命中 1 条。分页参数是 `page` /
   `pageSize` (不是任务文档草案里的 `size`)。
2. **老 REST 接口 (`/search/publications`) 在本环境超时** —— 超 30 秒零字节。
   所以**不实现** (草案里的 `get_by_doi` 改走 Graph API 的 `pid`)。
3. **没命中时是 `numFound: 0` + 空数组 + HTTP 200**, 不是 404。
4. **每个 dump 文件是未压缩的 tar**, 实测 `Content-Type: application/x-tar`;
   内部的 `publication/part-*.json.gz` 才压缩。所以读法是
   `tarfile.open(mode="r|")` 流式遍历, **不能 `r:gz`**。
5. **`pids` 与 `instances[].pids` 会重复** —— `10.1038/nature12373` 顶层
   `pids` 已有 doi/pmid/pmc, 三条 instance 的 `pids` 又各给一遍。
   本模块合并后去重。
6. **`openAccessColor` 可能为 `null`** —— 实测 `bestAccessRight` 为 `EMBARGO`
   的记录没有 OA 颜色。这两者是独立字段, 不要互相推导。
7. **`isGreen` 为 true 不等于「有可下副本」** —— 实测该记录 `isGreen: true`
   且有一条 Harvard DASH 的 PDF 链接, 但这只是本样本的巧合;
   `fulltext_urls` 才是权威。
