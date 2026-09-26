# 03 · PMC OA (S3)

> `services/pmc_s3.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md)
> 一期主干。提供「许可 + 可用性」的唯一权威来源。

## 1. 目标

提供 PMC OA 公开 bucket 的取数能力: **S3 Inventory 清单**与**逐篇 metadata JSON**。
返回该站的原生记录。

## 2. 范围

### 做

- S3 Inventory manifest 读取与 part 下载
- 逐篇 `metadata/<PMCID>.<version>.json` 取用
- 版本前缀的列举 (`ListObjectsV2`)
- 对象存在性探测 (`HEAD`)

### 不做

- **不下载全文对象** (XML/PDF/TXT/媒体) —— 一期只建索引, 二期再落字节
- 不做 S3 签名 (bucket 匿名可读)
- 不引入 boto3 (纯 HTTPS + `urllib`)

## 3. 接口草案

```python
S3_BASE = "https://pmc-oa-opendata.s3.amazonaws.com"
INVENTORY_PREFIX = "inventory-reports/pmc-oa-opendata/metadata"


@dataclass(frozen=True, slots=True)
class InventoryEntry:
    """S3 Inventory 的一行 (4 列, 无表头)。"""

    bucket: str
    key: str
    last_modified: str
    etag: str


@dataclass(frozen=True, slots=True)
class InventoryManifest:
    source_bucket: str
    file_format: str
    file_schema: str
    files: tuple[InventoryPart, ...]


@dataclass(frozen=True, slots=True)
class InventoryPart:
    key: str
    size: int
    md5: str


@dataclass(frozen=True, slots=True)
class ArticleMeta:
    """metadata/<PMCID>.<version>.json 的原生内容。"""

    pmcid: str
    version: int
    pmid: int | None
    doi: str | None
    mid: str | None
    title: str
    citation: str
    is_pmc_openaccess: bool
    is_manuscript: bool
    is_historical_ocr: bool
    is_retracted: bool
    license_code: str | None
    pdf_url: str | None
    xml_url: str | None
    text_url: str | None
    media_urls: tuple[str, ...]


def list_manifest_days(http: HttpClient, *, limit: int = 10) -> tuple[str, ...]:
    """列出可用的 inventory 日期目录 (保留 30 天)。"""


def fetch_manifest(http: HttpClient, day: str) -> InventoryManifest:
    """取某天的 manifest。"""


def iter_inventory(http: HttpClient, manifest: InventoryManifest) -> Iterator[InventoryEntry]:
    """流式遍历清单。跳过 404 的 part 与幻影行。"""


def fetch_article_meta(http: HttpClient, pmcid: str, version: int) -> ArticleMeta | None:
    """取单篇元数据。对象不存在返回 None。"""


def list_versions(http: HttpClient, pmcid: str) -> tuple[int, ...]:
    """列举某 PMCID 的所有版本号。"""
```

## 4. 源的事实

### ⚠️ 结构在 2026-08 被彻底重构

旧的 `oa_package/` `oa_comm/` `oa_noncomm/` `author_manuscript/` 前缀、
`oa_file_list.csv`、`*.baseline.*.tar.gz` **全部已删除**。
**不要基于旧结构设计**。

完整对照表与新的目录树见
[../docs/sources/pmc-oa.md §1-3](../../docs/sources/pmc-oa.md#1-最重要的事-旧结构已全部删除)。

### 元数据 JSON 是核心

`metadata/<PMCID>.<version>.json` **一次 GET 拿到全部 ID + license + 可用性**,
不需要自己从 XML 抽。15 个字段清单见
[../docs/sources/pmc-oa.md §4](../../docs/sources/pmc-oa.md) §4。

**解析要求**:

- **字段顺序不固定** (`pdf_url`/`text_url`/`xml_url` 会换位) → 按 key 取, 不能按位置
- 有的版本**没有** `pdf_url` 与 `media_urls` → 用 `.get()`
- `?md5=` 是对象 MD5, 可做完整性校验

### Inventory 的 4 列

```
"pmc-oa-opendata","metadata/PMC10000002.1.json","2026-01-08T11:47:59.000Z","f25d9c5f5b85338f62156faeedfc1e95"
```

**无表头**, 全部带双引号。**没有 license / PMID / DOI** —— 要这些必须再读 metadata JSON。

出处: [../docs/sources/pmc-oa.md §5](../../docs/sources/pmc-oa.md#5-清单-s3-inventory-不再是-csv)

## 5. ⚠️ 两个必须处理的坑

### 坑 1: manifest 里的 part 可能已 404

实测 2026-09-22 的 manifest 列了 `data/028c36b5-...csv.gz` (80 MB) 但对象 NoSuchKey。

→ **拉清单前 HEAD 每个 part**; 失败重试或回退 T-1; 校验行数与 manifest 声明一致。

### 坑 2: 指向不存在对象的行 (原文档称之为「幻影行」)

约 **3.2 万行/天**指向 bucket 里没有的 `metadata/PMC<id>.<version>.json`。

→ 不能盲信 inventory 的 Key, **以 GET 404 作权威判据**。

⚠️ 但原文档的修正是「校验版本号合理性 (过滤 `.319`)」—— **实测证明这是错的**:
`.319` 常常是真实版本, 而 `.1` 反而可能不存在。详见 §8 的实测更正。
实现因此**不做版本号过滤**, 只用 `fetch_article_meta` 的 404 说话。

出处: [../docs/sources/pmc-oa.md §6](../../docs/sources/pmc-oa.md) §6

## 6. 依赖

- [00 net](../phase-1/00-net.md) —— 全部网络 IO

**不依赖 [01 ids](../phase-1/01-ids.md)**: 该 service 返回原生 `pmcid` / `pmid` / `doi` 字段,
归一由 `ingest/` 负责 (见[服务契约](../index.md#32-接口形态))。

## 7. 验收标准

- [x] `iter_inventory` 遇到 404 part 时不中断, 记录并跳过 (用 fixture + 本地服务端)
- [x] **幻影行不做版本号过滤** —— 见 §8 的实测更正; 权威判据是对象是否存在
- [x] `fetch_article_meta` 对不存在对象返回 `None`
- [x] `ArticleMeta` 解析对**字段顺序变化**与**缺失字段**都正确
- [x] `list_versions` 实测 `PMC10686310` 只返回 `(1,)`, 不含 `319`
- [x] 全部测试离线, 用 JSON/gz fixture
- [x] 不 import `pmhub.*` 中除 `services.net` 外的任何模块
- [x] ruff / ty / pytest 全绿, 覆盖率 100%

## 8. 风险与未知

### 是不是应该走 boto3

一期选纯 HTTPS, 够用: inventory 15 个 part、每个约 20 MB。
**二期若要并发拉全文对象 (8400 万个), 需要重新评估** —— 届时可能值得引入
`boto3` 或异步客户端。端点已按「高并发、不限速」配置 (`max_in_flight=100`)。

### manifest 的日期发现 — **已实测确认**

列举接口回 **XML** 而不是 JSON (`ListBucketResult` 带
`http://s3.amazonaws.com/doc/2006-03-01/` 命名空间), 所以实现走
`get_bytes` + `ElementTree.fromstring`, **不能走 `get_json`**。
实测 `delimiter=/` 返回 34 个 `CommonPrefixes`: 32 个日期目录 + `data/` + `hive/`
(日期要按正则过滤, 否则会把 `data/` 当成日期)。

`IsTruncated` + `NextContinuationToken` 已做分页处理。

### ⚠️ 版本号合理范围 — **实测推翻了「幻影行」的整条假设**

原文档说 `.319` 是「指向不存在对象的幻影行」。实测**这个结论是错的, 方向反了**:

| 观测 | 结果 |
| --- | --- |
| `PMC9701239` 的版本前缀 | **只有 `.319`**, 没有 `.1` |
| `metadata/PMC9701239.319.json` | 200, 内容完整 (`mid` / `license` / `txt` / `xml`) |
| `metadata/PMC9701239.1.json` | **404** |
| `metadata/PMC10686310.1.json` | 200 |
| `metadata/PMC10686310.319.json` | **404** |

即: **`.319` 常常是真实存在的版本号**, 而同一个 PMCID 的 `.1` 可能根本不存在。
真实分布 (单个 part, 276,581 行) 是:

```
.1 -> 267,234    .2 -> 8,856    .3 -> 155    .4 -> 35    .5 -> 9    .6 -> 2
.319 -> 278      .358 -> 2      .2530 -> 7   .2665 -> 3
```

**版本号不单调、不能靠阈值过滤** —— 抽样的 12 个 `.319` 对象**全部 200**。
所以实现里 `iter_inventory` **不过滤任何版本号**, 只如实产出;
「这个版本到底存不存在」的判据只有一个: `fetch_article_meta` 的 GET 是否 404。
这也让 `list_versions` (ListObjectsV2) 成为更可靠的发现路径。

⚠️ **这条更正对 ingest 设计影响很大**: 原设计「过滤 `version > 阈值`」会**丢掉
真实的元数据**。正确的增量做法是 inventory diff (Key + ETag + LastModifiedDate),
而不是按版本号筛。

### 作者手稿的区分

`author_manuscript/` 目录已取消, 靠 JSON 里的 `is_manuscript` 布尔位区分。
该布尔位与 `is_pmc_openaccess` 有 0.8% 重叠, **语义未明**, 按两个独立布尔位处理即可。

### 实现后的其他实测补充

- **inventory 没有表头, 4 列全是带引号的字符串** —— 用 `csv.reader` 即可,
  实测 276,581 行零列数偏差。
- `object_url` 把 `s3://pmc-oa-opendata/<key>?md5=...` 转成
  `https://pmc-oa-opendata.s3.amazonaws.com/<key>?md5=...`, **保留 `?md5=`**
  (可直接做完整性校验, 无需额外请求)。
- 元数据 JSON 里 `pmid` 是 **int**, `doi` / `mid` / `license_code` 可为 `null`;
  `pdf_url` / `media_urls` 可能整个缺失 —— 全部按 key 取。
