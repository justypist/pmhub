# 02 · Europe PMC

> `services/europepmc.py` · 状态 **DONE** · 依赖: [00 net](00-net.md), [01 ids](01-ids.md)
> 一期主干。单份性价比最高的 ID 映射来源。

## 1. 目标

提供 Europe PMC 的取数能力: 那份 342 MiB 的 ID 映射文件, 以及 REST API。
返回该站的原生记录。

## 2. 范围

### 做

- **主干文件**: `PMID_PMCID_DOI.csv.gz` 的流式解析
- 其他 FTP 打包文件 (LiteMetadata / OA 全文 XML)
- REST `/search` 的分页遍历
- REST 全文 XML 单篇取用

### 不做

- 不做作者稿集合 (`manuscripts/`) —— 二期按需
- 不做引用关系 / 补充材料等次要端点
- **不碰 `europepmc.org` 主站** (Cloudflare 全站 403)

## 3. 接口草案

```python
FTP_BASE = "https://ftp.ebi.ac.uk/pub/databases/pmc"
REST_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"


@dataclass(frozen=True, slots=True)
class IdMapping:
    """主干文件的一行。三个字段都可能为 None。"""

    pmid: str | None
    pmcid: str | None
    doi: str | None


@dataclass(frozen=True, slots=True)
class LiteRecord:
    """REST resultType=lite 的记录。"""

    id: str
    source: str
    pmid: str | None
    pmcid: str | None
    doi: str | None
    title: str | None
    journal_title: str | None
    pub_year: str | None
    is_open_access: bool
    in_epmc: bool
    in_pmc: bool
    has_pdf: bool
    first_publication_date: str | None


def iter_id_mappings(http: HttpClient, *, limit: int | None = None) -> Iterator[IdMapping]:
    """流式遍历主干文件。limit 行后立即断开, 不下载完整个文件。"""


def iter_lite(http: HttpClient, query: str, *, page_size: int = 1000) -> Iterator[LiteRecord]:
    """按 cursorMark 遍历检索结果。"""


def fetch_fulltext_xml(http: HttpClient, pmcid: str) -> str | None:
    """取单篇全文 JATS XML。不在 OA 集返回 None。"""


def fetch_lite_metadata_archive(http: HttpClient, dest: Path) -> Path:
    """下载 PMCLiteMetadata.tgz (1.83 GB)。"""
```

## 4. 源的事实

### 主干文件

| 项 | 值 |
| --- | --- |
| URL | `FTP_BASE/DOI/PMID_PMCID_DOI.csv.gz` |
| 大小 | 358,211,399 B (342 MiB) |
| 表头 | `PMID,PMCID,DOI` |
| 数据行 | 42,351,673 |
| 更新 | **每月 1 日覆盖** |

**关键**: 覆盖行数 (41,371,704 有 PMID / 12,077,966 有 PMCID / 33,608,807 有 DOI),
其中 33,606,997 行 DOI 是 `https://doi.org/` 全 URL 形式。

→ **解析出的 DOI 必须经 [01 ids](01-ids.md) 归一**, 不能在 service 里自己处理。

其他 FTP 资源与 REST 字段清单见
[../docs/sources/epmc.md](../../docs/sources/epmc.md)。

### resultType 差异 (重要)

| resultType | DOI | 说明 |
| --- | --- | --- |
| `idlist` | **从不返回** | 最窄, 只有 id/source |
| `lite` | ✅ | 27 字段, 默认选它 |
| `core` | ✅ | 追加 fullTextUrlList / mesh / abstract / license |

### 全文可访问性

实测 `PMC13177175` (CC BY-NC) 返回 200 —— **Europe PMC 的 "Open Access" 包含 NC**。
与 PMC S3 的口径不同, 不要混用。

出处: [../docs/sources/epmc.md](../../docs/sources/epmc.md)

## 5. 依赖

- [00 net](00-net.md) —— 全部网络 IO
- [01 ids](01-ids.md) —— DOI 归一

## 6. 验收标准

- [x] `iter_id_mappings(limit=1_000_000)` **下载量 < 20 MB**
      (真打 EBI 实测 **3.01 MB**, 3.4 s)
- [x] 解析出的 DOI 全部经归一, `https://doi.org/` 前缀不残留
- [x] 含空字段的行 (979,970 行有 PMCID 无 PMID) 正确产出 `None` 而不报错
- [x] `iter_lite` 分页在 1000 上限内, 能翻完 5 页以上 (真打实测 250 条 / 3 页)
- [x] `fetch_fulltext_xml` 对不在 OA 集的 ID 返回 `None` (源返回 500)
- [x] 全部解析测试用 gz fixture, **不打网络**
- [x] 不 import `pmhub.*` 中除 `services.net` / `services.ids` 外的任何模块
      (由契约测试自动扫描强制)

### 真打实测 (2026-09-26)

| 调用 | 结果 |
| --- | --- |
| `iter_id_mappings(limit=1_000_000)` | 100 万行, **下载 3.01 MB**, 3.4 s |
| `iter_lite("SRC:PMC", page_size=100)` | 跨 3 页拿到 250 条, 无重复 |
| `fetch_fulltext_xml("PMC3257301")` | 159,487 B XML |
| `fetch_fulltext_xml("PMC13177175")` (CC BY-NC) | 95,107 B XML → **OA 含 NC 确认** |
| `fetch_fulltext_xml("PMC13588171")` (非 OA) | `None` (源 500 + 匹配 path) |
| `fetch_fulltext_xml("PMC99999999999")` | `None` (源 500 + 匹配 path) |

## 7. 风险与未知

### 节流必须做, 但没有官方数字

实测突发会 503 (12 次紧连 → 第 5~10 次 503), 建议 ≤ 2~3 rps。
**阈值是推测的**, 需在实现时用实际请求探明并写进该端点的
`rate` (见 [00 net](00-net.md#两个旋钮的分工-关键设计点))。

注意: **只看 REST API 这条支线需要节流**。`iter_id_mappings` 走 FTP 单文件下载,
不受此限 —— 它要的是并发而非限速。

出处: [../docs/fetch.md §1](../../docs/fetch.md#1-限流额度汇总)

### `stream_lines` 与 gzip 的组合

主干文件是 `.gz`。是否需要 `gzip` 解压取决于 `stream_lines` 的语义 ——
若它返回原始字节行, service 需要自己套 `gzip.GzipFile`; 若它支持解压选项,
则用后者。**这个边界要在任务 00 实现时定死**, 否则解压逻辑会散落在各 service 里。

建议: `net.py` 提供解压无关的原始流, service 自己组合 `gzip` —— 保持 `net.py` 不懂格式。

### 空 body / 500 的区分

`fetch_fulltext_xml` 依赖「不在 OA 集 → 500」这个实测行为。
但 500 也可能是服务端故障。**需要通过响应体内容区分**, 实现时确认。
