# 10 · Crossref

> `services/crossref.py` · 状态 **N/A (已评估, 不实施)** · 依赖: [00 net](../phase-1/00-net.md)
> 三期, **不实施**。对 ID 映射的贡献有限。见 §9。

## 1. 目标

提供 Crossref 的取数能力: REST API、OAI-PMH、以及年度全量 dump。
输出 Crossref 原生记录。

## 2. 范围

### 做

- REST API 查询与 cursor 深翻页
- OAI-PMH 的 Identify / ListMetadataFormats / ListSets
- 年度 dump 的 torrent / S3 获取指引

### 不做

- 不做 `ListRecords` (需 Metadata Plus 订阅)
- 不做月度 snapshot (同样需订阅)
- **不期望它提供 PMID / PMCID**

## 3. 接口草案

```python
API_BASE = "https://api.crossref.org"
OAI_BASE = "https://oai.crossref.org/oai"
DUMP_DOI = "https://doi.org/10.13003/nggf-vt1j"


@dataclass(frozen=True, slots=True)
class CrossrefWork:
    doi: str
    type: str | None
    title: tuple[str, ...]
    container_title: tuple[str, ...]
    issn: tuple[str, ...]
    published_year: int | None
    publisher: str | None
    reference_count: int | None
    is_referenced_by_count: int | None


def get_work(http: HttpClient, doi: str, *, mailto: str | None = None) -> CrossrefWork | None:
    """按 DOI 查单条。"""


def iter_works(
    http: HttpClient, query: str = "", *, rows: int = 1000, mailto: str | None = None
) -> Iterator[CrossrefWork]:
    """cursor 深翻页遍历检索结果。"""


def oai_identify(http: HttpClient) -> str:
    """OAI-PMH Identify。"""


def dump_sources() -> tuple[DumpSource, ...]:
    """返回全量 dump 的获取方式 (torrent + S3 reqpays)。"""
```

## 4. ⚠️ 源的事实: 不含 PMID / PMCID

三重验证 (实测):

| 验证方式 | 结果 |
| --- | --- |
| API `select=PMID` | 非法 (`there is no such select for this route`) |
| 抽 4 个记录 (Nature / PLOS / PNAS / Science) | 全无 `pmid` / `pmc` 键 |
| `/transform/.../unixsd+xml` 输出 | `pubmed` / `pmid` 出现 **0** 次 |

→ **Crossref 对 ID 映射只贡献 DOI ↔ 出版商/类型/ISSN/参考文献。**
**不能用于 PMID/PMCID 映射。**

## 5. 规模与访问

| 项 | 值 |
| --- | --- |
| 年度 dump | 223,053,729,528 B (**223 GB**), 单个 `.tar.gz` (内部 JSON-lines) |
| dump 入口 | Academic Torrents (实测 302 解析成功) / S3 **Requester Pays** `api-snapshots-reqpays-crossref` |
| 频率 | 每年一次 (覆盖到当年 3 月) |
| 记录数 `[文档]` | 2026 文件 "208 GB / 约 1.8 亿条" |
| 流量费 `[文档]` | 预估约 $18 |
| API 总记录数 | **186,983,818** |

## 6. 速率 (实测响应头)

| 身份 | 速率 | 并发 | 池 |
| --- | --- | --- | --- |
| 匿名 | `5/1s` | 1 | `public-single` |
| 带 `mailto=` | `10/1s` | 3 | `polite-single` |

`rows` 上限 1000; offset 封顶 (rows=100 时 offset ≥ 9900 → 400);
**cursor 深翻页正常** (实测 11 页 × 1000)。

## 7. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO

## 8. 验收标准

- [ ] `iter_works` 的 cursor 翻页能翻过 offset 封顶 (即不依赖 offset)
- [ ] `CrossrefWork` 里**没有** `pmid` / `pmcid` 字段 (明确不期望)
- [ ] OAI Identify 解析正确
- [ ] 测试用 JSON fixture, 离线

## 9. 风险与未知

### 到底要不要接

**建议: 各期均不接**, 除非出现以下具体需求:

| 需求 | 才需要 Crossref |
| --- | --- |
| 参考文献网络 | ✅ |
| 出版商 / 类型 / 出版日期 | ✅ (但 OpenAlex 也给了) |
| 最全 DOI 清单 | ⚠️ (1.87 亿 vs OpenAlex 2.23 亿, 口径不同) |
| PMID / PMCID 映射 | ❌ 完全没有 |

**223 GB 换这些字段的性价比很低。** 除非本期有明确的引用网络需求,
否则**这个任务实现为 N/A (已评估, 不实施)**。

### S3 镜像需要 AWS 凭证

`api-snapshots-reqpays-crossref` 是 Requester Pays, 匿名 403。
若走这条路, 与「一期不引入 boto3」的约束冲突 —— 但那是本期的事。

torrent 路线不需要凭证, 但需要 BT 客户端 (同样与零依赖冲突)。

**两条路都有摩擦**, 这也是低优先级的原因之一。
