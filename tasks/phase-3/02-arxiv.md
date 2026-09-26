# 13 · arXiv

> `services/arxiv.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
> 二期。元数据侧成本极低 (约 3 GB), 全文侧需 AWS requester-pays。

## 1. 目标

提供 arXiv 的取数能力: OAI-PMH 元数据 harvest 与 S3 全文分片。

## 2. 范围

### 做

- OAI-PMH 的 ListRecords 全量 harvest
- `arXiv` 与 `arXivRaw` 两种 metadataPrefix
- S3 bulk 的 manifest 解析

### 不做

- **不下载全文** (除非二期明确要; 需 AWS requester-pays 账号)
- 不做单篇 API 查询 (`export.arxiv.org/api/query`) —— OAI harvest 已覆盖且更完整

## 3. 接口草案

```python
OAI_BASE = "https://oaipmh.arxiv.org/oai"
S3_BUCKET = "arxiv"


@dataclass(frozen=True, slots=True)
class ArxivRecord:
    arxiv_id: str               # 如 '1304.1068'
    datestamp: str              # YYYY-MM-DD
    sets: tuple[str, ...]
    doi: str | None             # 作者自行登记才有
    journal_ref: str | None
    title: str | None
    deleted: bool


@dataclass(frozen=True, slots=True)
class BulkFile:
    filename: str               # 'arXiv_pdf_2301_001.tar'
    yymm: str
    seq_num: int
    num_items: int
    size: int
    md5sum: str
    content_md5sum: str
    first_item: str
    last_item: str
    timestamp: str


def oai_identify(http: HttpClient) -> str: ...


def oai_list_sets(http: HttpClient) -> tuple[str, ...]: ...


def iter_records(
    http: HttpClient,
    *,
    prefix: str = "arXiv",
    set_spec: str | None = None,
    from_date: str | None = None,
) -> Iterator[ArxivRecord]:
    """harvest。单页 1300 条, 用 resumptionToken 续。"""


def fetch_pdf_manifest(http: HttpClient) -> tuple[BulkFile, ...]: ...
def fetch_src_manifest(http: HttpClient) -> tuple[BulkFile, ...]: ...
```

## 4. 源的事实

### OAI-PMH

| 项 | 值 |
| --- | --- |
| baseURL | `https://oaipmh.arxiv.org/oai` (旧 `export.arxiv.org/oai2` 301 到此) |
| earliestDatestamp | 2005-09-16 |
| granularity | `YYYY-MM-DD` |
| deletedRecord | `persistent` |
| 单页 | **1300 条** + resumptionToken (`skip=N` 形式) |
| 每日新增 | 一个分页即 1300 条 |

metadataPrefix: `oai_dc` / `arXiv` / `arXivOld` / `arXivRaw`。

`arXiv` 含 `<id>` (= arXiv ID)、`<doi>`、`<journal-ref>` ——
**但这是作者自行登记才有的, 覆盖率不保证**。

### 规模

| 指标 | 值 |
| --- | --- |
| 累计投稿 | **3,182,778** |
| 可获取文章 | 3,185,209 |
| 月投稿 | 约 3 万 (2026-09: 30,268) |

全量 harvest 约 2500 次请求, 约 3 GB —— **成本极低**, 是获取 arXiv ID 最省的途径。

### S3 全文 (requester-pays)

| 项 | 值 |
| --- | --- |
| bucket | `arxiv`, us-east-1, **Requester Pays** |
| 匿名 | ❌ `Anonymous users cannot invoke requests against Requester Pays buckets` |
| PDF | `pdf/arXiv_pdf_{yymm}_{seq}.tar`, 每包约 500 MB, 全量约 2.7 TB (2023-03) |
| 源码 | `src/arXiv_src_{yymm}_{seq}.tar`, 每包约 500 MB, 约 2.9 TB |
| 总计 `[文档]` | "The complete set of files as of April 2025 is about **9.2 TB**", 月增约 100 GB |
| 更新 | *"approximately monthly"* |

### ⚠️ 许可 (官方 OAI Identify 原文)

```
dataPolicy: "Full-content harvesting not permitted (except by special arrangement)"
```

站点说明: 多数文章用 arXiv 默认许可 = 授予 arXiv 永久非独占分发权,
**但不等于授予你再分发权**; *"If you build indexes or tools based on the full-text,
you must link back to arXiv for downloads"*。只有少部分文章是 CC 许可。

完整事实见 [../docs/sources/arxiv-biorxiv.md](../../docs/sources/arxiv-biorxiv.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO
- [01 ids](../phase-1/01-ids.md) —— arXiv ID 归一

## 6. 验收标准

- [ ] `iter_records` 用 resumptionToken 续页, 能跨多页
- [ ] `deleted=True` 的记录被正确标记 (deletedRecord=persistent)
- [ ] OAI XML 解析用标准库 (`xml.etree.ElementTree`), 注意命名空间
- [ ] `BulkFile` 解析 manifest XML, sha1/md5 字段正确
- [ ] 测试用 OAI XML fixture 与 manifest fixture, 离线

## 7. 风险与未知

### OAI 的 XML 命名空间

OAI-PMH 响应的命名空间有两层 (OAI 信封 + arXiv 元数据)。
`arXivRaw` 的字段名与 `arXiv` 不同。**需真实响应确认**, 不要照文档猜。

### 全文要不要下

9.2 TB + requester-pays 流量费 + 许可限制 (不得再分发)。
**建议二期不下全文**, 只建元数据索引 + 保留 arXiv 回链。
若真要下, 需要单独立项并确认流量成本。

### Kaggle 镜像

官方文档把 `Cornell-University/arxiv` (约 1.1 TB) 列为全文获取途径之一。
**可作为 requester-pays 的替代**, 但需确认其更新频率与完整性。

### 旧式 arXiv ID

旧式形如 `math.GT/0309136`。**实现时用真实数据确认是否需要支持。**
