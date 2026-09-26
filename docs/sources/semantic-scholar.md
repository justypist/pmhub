# Semantic Scholar (S2AG)

> 对应模块: `services/s2.py`。**二期**。
> **唯一能一次给全五种外部 ID 的来源**, 且是 S2 corpusId 的唯一提供方。

## 1. 访问入口

| 端点 | 匿名 | 说明 |
| --- | --- | --- |
| `https://api.semanticscholar.org/datasets/v1/release/` | ✅ | 版本列表 |
| `.../release/latest` | ✅ | 元数据 (README 描述各数据集) |
| `.../release/latest/dataset/{name}` | ❌ | 下载链接 **需 API key** |

实测无 key 请求下载链接 → `{"error":"A valid API key is required"}`。

**key**: 免费申请 (`semanticscholar.org/product/api#api-key-form` 的 Partner Form)。
入门额度 **1 RPS**。

匿名 API 是**全局共享 1000 req/s**, 实测极拥堵 —— 多次 429 `Too Many Requests`。

## 2. 版本节奏 (实测)

最新 `2026-09-22`。近 12 个版本为**每周一次** (2026-07-07 → 2026-09-22)。
历史共 **198 个版本**。

## 3. 数据集与规模 (实测 `/release/latest` 的 README)

| 数据集 | 记录数 | 分片 | 大小 |
| --- | --- | --- | --- |
| `papers` | **200M** | 30 × 1.5 GB | **~45 GB** |
| `paper-ids` | 450M | 30 × 500 MB | ~15 GB |
| `abstracts` | 100M | 30 × 1.8 GB | ~54 GB |
| `authors` | 75M | — | — |
| `s2orc` | 10M | 30 × 4 GB | ~120 GB |
| `s2orc_v2` | 16M | 30 × 6 GB | ~180 GB |
| `tldrs` | 58M | 30 × 200 MB | ~6 GB |
| `embeddings-specter_v2` | 120M | 30 × 28 GB | ~840 GB |
| `citations` / `publication-venues` | — | — | — |

`paper-ids` 表结构: `{sha, corpusid, primary}`。

## 4. ⭐ ID 覆盖: 六个来源里最全

`papers.externalIds` 含 **`MAG` / `CorpusId` / `ACL` / `PubMed` / `PubMedCentral` /
`DOI` / `DBLP` / `ArXiv`**。

实测 API 一例:

```
GET /graph/v1/paper/DOI:10.1038/nature12373?fields=externalIds
→ {"MAG":"2159974629", "ArXiv":"1304.1068", "PubMedCentral":"4221854",
   "DOI":"10.1038/nature12373", "CorpusId":4314121, "PubMed":"23903748"}
```

**单条记录同时给出 PMID + PMCID + DOI + arXiv ID + S2 corpusId** —— 这是其他任何
单一来源都做不到的。

### 解析注意

- 实测 jsonl 样本中键名为**小写 `externalids`** (API 返回的是驼峰 `externalIds`)
- 样本中很多记录该字段为 `null` (即无任何 ID)
- JSONL 里 `externalids` 是**字符串化的 JSON**? 需在实现时确认 (样本中该字段形态与 API 不同)

### ID 前缀查询的坑 (实测)

| 查询 | 结果 |
| --- | --- |
| `PMC:4221854` | ❌ `Paper with id PMC:4221854 not found` |
| `PMID:32699413` | ✅ 成功 |

→ **建议用 DOI / PMID / arXiv 前缀, 不要用 PMC 前缀**。

## 5. 免费样本 (无需 key)

```
https://s3-us-west-2.amazonaws.com/ai2-s2ag/samples/MANIFEST.txt
```

实测可用。适合二期先验证解析逻辑, 不用等 key。

## 6. 许可

**ODC-BY**。使用时需引 Kinney et al. 2023。
