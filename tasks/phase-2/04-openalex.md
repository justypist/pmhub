# 09 · OpenAlex

> `services/openalex.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md)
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
    version: str | None  # submittedVersion / acceptedVersion / publishedVersion
    id: str | None  # 可能是 'pmh:oai:pubmedcentral.nih.gov:<n>'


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


def iter_works_by_ids(http: HttpClient, scheme: str, values: Sequence[str]) -> Iterator[Work]:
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

⚠️ **不依赖 [01 ids](../phase-1/01-ids.md)** —— 原设计想「在 service 内归一来构造
filter」, 但实测 filter 用的就是源侧的原始形态 (`ids.pmid:<数字>`,
`ids.doi:<DOI>`), 归一反而会破坏形态 (归一后的 DOI 是小写的, 而 filter 里的
值是不透明的字符串)。归一交给 `ingest/`。

## 6. 验收标准

- [x] `iter_partition` 流式解析, **内存不随分区大小增长**
- [x] `OAIds` 对缺失键正确产出 `None` (尤其 `doi` / `pmid`)
- [x] `locations` 里 pubmedcentral 形式的 id 能被正确识别 (但不在此处转成 PMCID)
- [x] `get_work_by_doi` 对不存在返回 `None`
- [x] 测试用 jsonl fixture (含 `ids` 只有 4 键的真实形态、`locations` 带 pmh 形式的样本)
- [x] 不 import `pmhub.*` 中除 `services.net` 外的任何模块
- [x] ruff / ty / pytest 全绿, 覆盖率 100%

⚠️ **类名不叫 `Work` 而叫 `OAWork`** (配套 `OAIds`): 源的实体确实叫 `works`,
但 `work` 是 `services/` 层的**禁用标识符** (契约 §3.1 用整词匹配强制),
以免与业务模型里的 work 混为一谈。实测时契约测试确实拦住了原名。

## 7. 速率与身份

| 项 | 值 |
| --- | --- |
| `per-page` 上限 | **200** |
| 匿名日额度 | 1000 次 (响应头 `x-ratelimit-limit: 1000`) |
| 免费 key | **$1/天** ≈ 1 万请求/天 |
| 超速 | **>100 req/s → 429** |
| `mailto=` | 进 polite pool |

端点按**免费 key** 的额度配 (`rate=100.0` + `daily_budget=10_000`) ——
匿名只有 1000 次, 差一个量级, 不适合建表。

## 8. 风险与未知

### 659 GB 的降本方案 — 仍未验证

`[推测, 需实测]` OpenAlex 有 parquet 格式。若只需 `id` / `ids` / `open_access` /
`best_oa_location`, 用 DuckDB 或 pyarrow 做 **parquet 列裁剪 + S3 range 读**,
网络传输可远小于 659 GB。

**仍未验证** —— 需要 DuckDB 或 pyarrow, 与「零依赖」冲突, 所以二期只交付
jsonl 路径 (实测单分区 770 MB / 329,032 条)。退路是「对已有 ID 集合走 API 富化」
(1 万请求/天 × 200 条 ≈ 200 万条/天), 而不是全量建表。

### 快照刷新频率矛盾

文档称每季度 (1/4/7/10 月第二个周三), 但 `RELEASE_NOTES.txt` 实录 55 个 release,
2026 年实际是**每月级** (实测最新发布日 `2026-09-23`)。
**实现时以实际分区日期为准**, 不要按文档排程。

### jsonl 解析的内存 — 已处理

gzip JSONL 逐行读、逐行产出, 一次只持有一行; `parse_oa_work` 只挑 8 个键,
`referenced_works` / `abstract_inverted_index` 这类大字段**从不进入结果**。
分区清单从 manifest 取 (实测 2040 个 part / 659 GB), 不靠列举。

### `ids` 键名大小写 — 已实测

**全小写**: 真实 jsonl 里是 `ids.openalex` / `ids.doi` / `ids.mag` / `ids.pmid`
(实测 329,032 条里另有 3 条 `openalex_curation`)。没有驼峰变体,
与 S2 那边「jsonl 小写 / API 驼峰」的情况不同。

### 实现后的其他实测补充

- **`ids.pmid` 存在**: 实测最新分区 329,032 条里 90,307 条有 `ids.pmid`
  (27%), 与文档的 `has_pmid` 40,886,603 / 476M ≈ 8.6% 不矛盾 (变更分区偏新)。
- **`oai:pubmedcentral.nih.gov:<n>` 的前缀实测不带 `pmh:`** —— 原文档写
  `pmh:oai:...`, 真实 jsonl 里是 `oai:pubmedcentral.nih.gov:4515980`
  (location 里另有 `pmh_id` 字段, 但实测为 `null`)。实现按 `oai:` 前缀判断,
  并留了 `is_pubmedcentral` 属性。
- `deleted_ids.csv.gz` 实测 770 MB 级的 part 之外还有这份 168 MB 的删除表,
  增量同步必须处理它 (OpenAlex 会合并重复记录并删掉旧 work_id)。

### `ids` 键名大小写

S2 那份实测 jsonl 里是**小写** `externalids`, API 返回驼峰 `externalIds`。
→ **OpenAlex 没有这个差异**: 实测 jsonl 与 API 都是小写 (`ids.openalex` 等)。
