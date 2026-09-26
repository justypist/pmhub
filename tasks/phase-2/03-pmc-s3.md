# 03 · PMC OA (S3)

> `services/pmc_s3.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md)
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


def iter_inventory(
    http: HttpClient, manifest: InventoryManifest
) -> Iterator[InventoryEntry]:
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

### 坑 2: 幻影行

约 **3.2 万行/天**指向不存在的 `PMC<id>.319` 版本 (实际只有 `.1`)。

→ 不能盲信 inventory 的 Key, 必须校验版本号合理性, 或以 GET 404 作权威判据。

出处: [../docs/sources/pmc-oa.md §6](../../docs/sources/pmc-oa.md) §6

## 6. 依赖

- [00 net](../phase-1/00-net.md) —— 全部网络 IO

**不依赖 [01 ids](../phase-1/01-ids.md)**: 该 service 返回原生 `pmcid` / `pmid` / `doi` 字段,
归一由 `ingest/` 负责 (见[服务契约](../index.md#32-接口形态))。

## 7. 验收标准

- [ ] `iter_inventory` 遇到 404 part 时不中断, 记录并跳过 (用 fixture + 假 HttpClient)
- [ ] 幻影 `.319` 行被过滤 (版本号超出合理范围)
- [ ] `fetch_article_meta` 对不存在对象返回 `None`
- [ ] `ArticleMeta` 解析对**字段顺序变化**与**缺失字段**都正确
- [ ] `list_versions` 实测 `PMC10686310` 只返回 `(1,)`, 不含幻影 `319`
- [ ] 全部测试离线, 用 JSON fixture
- [ ] 不 import `pmhub.*` 中除 `services.net` 外的任何模块

## 8. 风险与未知

### 是不是应该走 boto3

一期选纯 HTTPS。但 S3 Inventory 有 15 个 part、每个 20 MB、最多 250 MB,
纯 HTTPS 完全够用。**二期若要并发拉全文对象 (8400 万个), 需要重新评估** ——
届时可能值得引入 `boto3` 或异步客户端。

### manifest 的日期发现

没有官方 API 列出可用日期目录。需要**列举 `INVENTORY_PREFIX/` 前缀**拿目录列表
(用 `delimiter=/`)。这依赖 ListObjectsV2 的行为, 需实测确认返回的 `CommonPrefixes` 格式。

### 版本号合理范围

幻影行是 `.319`。但**合法的版本号上限是多少**不明 —— 实测平均 1.017 版本/PMCID。
需要从数据里统计出真实分布再定阈值, 不要拍脑袋。

### 作者手稿的区分

`author_manuscript/` 目录已取消, 靠 JSON 里的 `is_manuscript` 布尔位区分。
该布尔位与 `is_pmc_openaccess` 有 0.8% 重叠, **语义未明**, 按两个独立布尔位处理即可。
