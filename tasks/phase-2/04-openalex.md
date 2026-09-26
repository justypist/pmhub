# 09 · OpenAlex

> `services/openalex.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
> 二期。提供 OpenAlex ID 与 **OA 全文路由**。

## 1. 目标

提供 OpenAlex 的取数能力: 免费 CC0 快照 (659 GB) 与 REST API。
输出 OpenAlex 原生记录, 重点在 `ids` 与 OA 字段。

## 2. 范围

### 做

- 快照分区遍历 (`updated_date=YYYY-MM-DD/part_NNNN.gz`)
- 单条 / 批量 API 查询
- 增量同步 (`updated_date > 水位线`)
- 删除日志解析
- **列裁剪读取** (见 §8)

### 不做

- 不下载全部 659 GB (除非列裁剪验证失败)
- 不做作者 / 机构 / 期刊数据集 (只需要 `works`)
- 不做引用网络

## 3. 接口草案

```python
S3_BASE = "https://openalex.s3.amazonaws.com"
API_BASE = "https://api.openalex.org"


@dataclass(frozen=True, slots=True)
class WorkIds:
    """works 记录的 ids 字段。

    ⚠️ 只有这 4 个键。实测没有 pmcid, 也没有 arxiv。
    """
    openalex: str
    doi: str | None
    mag: str | None
    pmid: str | None


@dataclass(frozen=True, slots=True)
class OALocation:
    is_oa: bool
    pdf_url: str | None
    landing_page_url: str | None
    license: str | None
    version: str | None      # submittedVersion / acceptedVersion / publishedVersion
    id: str | None           # 可能是 'pmh:oai:pubmedcentral.nih.gov:<n>'


@dataclass(frozen=True, slots=True)
class Work:
    id: str
    ids: WorkIds
    title: str | None
    publication_year: int | None
    type: str | None
    is_oa: bool
    oa_status: str | None
    best_oa_location: OALocation | None
    locations: tuple[OALocation, ...]


def list_partitions(http: HttpClient) -> tuple[str, ...]:
    """列出 updated_date 分区 (458 个)。"""


def iter_partition(http: HttpClient, partition: str) -> Iterator[Work]:
    """流式遍历一个分区 (单 part 最多 40 万条)。"""


def fetch_deleted_ids(http: HttpClient, dest: Path) -> Path:
    """下载 deleted_ids.csv.gz (168 MB)。"""


def get_work_by_doi(http: HttpClient, doi: str) -> Work | None:
    """按 DOI 查单条。"""


def iter_works_by_ids(
    http: HttpClient, scheme: str, values: Sequence[str]
) -> Iterator[Work]:
    """按 ID 批量查 (filter=ids.pmid:... 等), per-page 上限 200。"""
```

## 4. 源的事实

### ⚠️ `ids` 字段的坑 — 最重要的发现

实测真实 jsonl 中 `ids` **只有 4~5 个键**: `openalex` `doi` `mag` `pmid`,
偶见 `openalex_curation`。

**没有 `pmcid`, 没有 `arxiv`**, 且 `ids.arxiv` 不是合法 filter。

三重验证: 扫描 301,250 + 329,032 + 1,578 条, `pmcid` 出现 **0** 次;
API `filter=has_pmcid:true` 返回 **0**; `filter=ids.pmcid:PMC4221854` 返回 0。

→ PMCID 只能从 `locations[].id` 的 `pmh:oai:pubmedcentral.nih.gov:<n>` 解析,
**覆盖率不保证** (实测最新分区样本中仅 1.86% 带此 location)。

→ **PMCID 必须以 [任务 02](../phase-1/02-europepmc.md) / [04](../phase-1/03-ncbi-ftp.md) 为准。**

### PDF 直链实得率不高

随机抽 800 条 `open_access.is_oa:true`: **67% 有 `best_oa_location.pdf_url`,
41% 有 license**。

→ 「OA 标记」≠「能拿到直链」。**必须有回退链**: OpenAlex → Unpaywall → EPMC → CORE。

### 分片

- `updated_date=YYYY-MM-DD/part_NNNN.gz`, 单 part 最多 **400,000 条**
- works 共 **458 个日期分区**, 范围 2016-06-24 → 2026-09-23
- **同一 work 只在一处分区** (实测两分区 id 零重叠)
- **增量只下 `updated_date > 水位线` 的分区**; 老分区会变空

### 规模

626,069,032 条记录 / 746 GB (jsonl) / 771 GB (parquet)。works 单独 476,196,327 条 / 659 GB / 2040 个文件。

### 覆盖数 (实测)

`has_doi` 222,753,617 / `has_pmid` 40,886,603 / `has_fulltext` 52,825,825 /
`open_access.is_oa:true` 125,905,016。

完整事实见 [../docs/sources/openalex.md](../../docs/sources/openalex.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO
- [01 ids](../phase-1/01-ids.md) —— DOI / PMID 归一 (查 API 时构造 filter)

## 6. 验收标准

- [ ] `iter_partition` 流式解析, **内存不随分区大小增长**
- [ ] `WorkIds` 对缺失键正确产出 `None` (尤其 `doi` / `pmid`)
- [ ] `locations` 里 pubmedcentral 形式的 id 能被正确识别 (但不在此处转成 PMCID)
- [ ] `get_work_by_doi` 对不存在返回 `None`
- [ ] 测试用 jsonl fixture (含 `ids` 只有 4 键的真实形态、`locations` 带 pmh 形式的样本)
- [ ] 不 import `pmhub.*` 中除 `services.net` / `services.ids` 外的任何模块

## 7. 速率与身份

| 项 | 值 |
| --- | --- |
| `per-page` 上限 | **200** |
| 匿名日额度 | 1000 次 (响应头 `x-ratelimit-limit: 1000`) |
| 免费 key | **$1/天** ≈ 1 万请求/天 |
| 超速 | **>100 req/s → 429** |
| `mailto=` | 进 polite pool |

## 8. 风险与未知

### 659 GB 的降本方案未验证

`[推测, 需实测]` OpenAlex 有 parquet 格式。若只需 `id` / `ids` / `open_access` /
`best_oa_location`, 用 DuckDB 或 pyarrow 做 **parquet 列裁剪 + S3 range 读**,
网络传输可远小于 707 GB。

**这是二期第一件要验证的事** —— 先单分区验证, 成功才决定全量拉。
若验证失败, 退路是「对已有 ID 集合走 API 富化」(200 万条/天), 而不是全量建表。

### 快照刷新频率矛盾

文档称每季度 (1/4/7/10 月第二个周三), 但 `RELEASE_NOTES.txt` 实录 55 个 release,
2026 年实际是**每月级**。**实现时以实际分区日期为准**, 不要按文档排程。

### jsonl 解析的内存

gzip JSONL 逐行读, 但单行可能很大 (references 字段)。**建议解析后立即丢弃
不需要的字段** (如 `referenced_works` / `related_works` / `abstract_inverted_index`),
不要先 build 完整 dict 再挑。

### `ids` 键名大小写

S2 那份实测 jsonl 里是**小写** `externalids`, API 返回驼峰 `externalIds`。
OpenAlex 是否也有类似差异? **实现时用真实 jsonl 确认**。
