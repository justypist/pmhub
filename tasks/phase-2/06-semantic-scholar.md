# 11 · Semantic Scholar

> `services/s2.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
> 二期。**唯一能一次给全五种外部 ID 的来源。**

## 1. 目标

提供 S2AG (Semantic Scholar Academic Graph) 的取数能力, 重点在 `papers` 数据集的
`externalIds` —— **同时含 PMID + PMCID + DOI + arXiv ID + S2 corpusId**。

## 2. 范围

### 做

- 免费样本 (`ai2-s2ag/samples`) 的解析
- `papers` 数据集 (需 API key) 的下载与解析
- `paper-ids` 数据集 (`sha ↔ corpusId`)
- Graph API 单条查询

### 不做

- 不做 `s2orc` / `embeddings-specter` (体积大, 与 ID 图谱无关)
- 不做引用网络 (`citations`)

## 3. 接口草案

```python
API_BASE = "https://api.semanticscholar.org"
DATASETS_BASE = f"{API_BASE}/datasets/v1/release"
SAMPLE_MANIFEST = "https://s3-us-west-2.amazonaws.com/ai2-s2ag/samples/MANIFEST.txt"


@dataclass(frozen=True, slots=True)
class ExternalIds:
    """papers 数据集的 externalIds 字段。

    ⚠️ jsonl 里键名实测是小写 'externalids', API 返回驼峰 'externalIds'。
    """
    corpus_id: int | None
    doi: str | None
    pubmed: str | None           # PMID
    pubmed_central: str | None   # PMCID (裸数字, 无 PMC 前缀)
    arxiv: str | None
    mag: str | None
    acl: str | None
    dblp: str | None


@dataclass(frozen=True, slots=True)
class Paper:
    corpus_id: int
    external_ids: ExternalIds | None
    title: str | None
    year: int | None
    venue: str | None


def list_releases(http: HttpClient) -> tuple[str, ...]:
    """列出版本 (历史 198 个, 现每周一次)。"""


def fetch_release_readme(http: HttpClient, release: str = "latest") -> str:
    """取版本 README (含各数据集的规模描述)。"""


def list_dataset_files(
    http: HttpClient, name: str, *, api_key: str, release: str = "latest"
) -> tuple[str, ...]:
    """列出某数据集的下载链接。**需 API key。**"""


def iter_sample_papers(http: HttpClient) -> Iterator[Paper]:
    """遍历免费样本 (无需 key)。"""


def iter_papers(http: HttpClient, *, api_key: str) -> Iterator[Paper]:
    """遍历 papers 数据集 (30 × 1.5 GB)。"""


def get_paper(
    http: HttpClient, id_prefix: str, value: str, *, fields: Sequence[str] = ()
) -> Paper | None:
    """按前缀查单条。推荐 DOI: / PMID: / arXiv:, 不要用 PMC:。"""
```

## 4. 源的事实

### ⭐ 实测的黄金样例

```
GET /graph/v1/paper/DOI:10.1038/nature12373?fields=externalIds
→ {"MAG":"2159974629", "ArXiv":"1304.1068", "PubMedCentral":"4221854",
   "DOI":"10.1038/nature12373", "CorpusId":4314121, "PubMed":"23903748"}
```

**单条记录同时给出五种 ID。** 这是其他任何单一来源都做不到的。

`pubmed_central` 是**裸数字** `4221854`, 不是 `PMC4221854`。
→ 归一需补 `PMC` 前缀, 由 [01 ids](../phase-1/01-ids.md) 处理或 ingest 层处理。

### 数据集

| 数据集 | 记录数 | 分片 | 大小 |
| --- | --- | --- | --- |
| **`papers`** | **200M** | 30 × 1.5 GB | **~45 GB** |
| `paper-ids` | 450M | 30 × 500 MB | ~15 GB |
| `abstracts` | 100M | 30 × 1.8 GB | ~54 GB |
| `authors` | 75M | — | — |
| `tldrs` | 58M | 30 × 200 MB | ~6 GB |
| `s2orc_v2` | 16M | 30 × 6 GB | ~180 GB |
| `embeddings-specter_v2` | 120M | 30 × 28 GB | ~840 GB |

### ID 前缀查询的坑 (实测)

| 查询 | 结果 |
| --- | --- |
| `PMC:4221854` | ❌ `Paper with id PMC:4221854 not found` |
| `PMID:32699413` | ✅ 成功 |

→ **用 DOI: / PMID: / arXiv: 前缀, 不要用 PMC:。**

### 版本节奏

最新 `2026-09-22`。近 12 个版本为**每周一次**。历史共 198 个版本。

### 许可

**ODC-BY**。需引 Kinney et al. 2023。

完整事实见 [../docs/sources/semantic-scholar.md](../../docs/sources/semantic-scholar.md)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO
- [01 ids](../phase-1/01-ids.md) —— ID 归一 (PMC 前缀补全)

## 6. 速率

| 项 | 值 |
| --- | --- |
| 匿名 API | **全局共享 1000 req/s**, 实测极拥堵, 多次 429 |
| 免费 key | **1 RPS** |
| 下载链接 | **需 API key** (无 key → `{"error":"A valid API key is required"}`) |
| 免费样本 | 无需 key |

## 7. 验收标准

- [ ] `iter_sample_papers` 无需 key 即可跑通 (用 fixture, 不打网络)
- [ ] `ExternalIds` 解析时**同时容忍 `externalids` 与 `externalIds` 两种键名**
      (jsonl 与 API 的差异, 实测确认过键名大小写不同)
- [ ] `externalids` 为 `null` 的记录 (样本里很多) 正确产出 `None` 而不报错
- [ ] `pubmed_central` 裸数字被正确保留 (不含 `PMC` 前缀), 补前缀交给 ingest
- [ ] `api_key` 是显式参数, 不读环境变量
- [ ] 不 import `pmhub.*` 中除 `services.net` / `services.ids` 外的任何模块

## 8. 风险与未知

### 需要 API key — 二期要先申请

`papers` 数据集下载必须 key。**需要在二期开工前申请** (Partner Form, 免费),
否则任务阻塞。

免费样本可以先做, 用样本验证解析逻辑, 不依赖 key。

### `externalids` 的确切形态未完全确认

实测说「jsonl 样本中键名为小写 `externalids`; 样本中很多记录该字段为 `null`」,
但**没有记录该字段是嵌套对象还是字符串化的 JSON**。

→ **实现时先取一个真实样本确认**。这决定解析代码的写法。

### 1 RPS 的额度与 45 GB 的矛盾

45 GB / 30 个分片 = 每个 1.5 GB。**下载是走 S3 直链而非 API**,
所以 1 RPS 只限制「列链接」的次数 (几次), 不限制下载吞吐。
但要确认下载链接的有效期与是否可并发。

### corpusId 的稳定性

S2 的 corpusId 是它自己的内部 ID, 与其他库无对应关系。
纳入 `Scheme.S2` 的价值在于: 若将来要用 S2 的引用网络或 embeddings, 需要一个入键。
