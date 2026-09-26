# 数据源文档

> 对应模块: `services/*.py`。每个文档对应一个待实现的 service。
> 除标注 `[文档]` 者外均为实测。实测时间 2026-09-26。

## 索引

| 文档 | 摄取器 | 优先级 | 下载量 | 一期 |
| --- | --- | --- | --- | --- |
| [epmc.md](epmc.md) | `services/europepmc.py` | 1 | 342 MiB | ✅ 主干 |
| [pmc-oa.md](pmc-oa.md) | `services/pmc_s3.py` | 1 | 按需 (逐篇) | ✅ 垂直切片 |
| [shadow.md](shadow.md) | `services/*` + `ingest/shadow` | 1 | 种子约几十 MB | ✅ 索引 |
| [pmcid-csv.md](pmcid-csv.md) | `sources/pmcid_csv.py` | 2 | 243 MiB | 建议 |
| [openalex.md](openalex.md) | `sources/openalex.py` | 3 | 659 GB | 二期 |
| [semantic-scholar.md](semantic-scholar.md) | `sources/s2.py` | 3 | ~45 GB | 二期 |
| [pubmed.md](pubmed.md) | `sources/pubmed.py` | 4 | 72 GB | 二期 |
| [crossref.md](crossref.md) | `sources/crossref.py` | — | 223 GB | 不推荐 |
| [arxiv-biorxiv.md](arxiv-biorxiv.md) | `sources/preprints.py` | 二期 | 3 GB + 按需 | 二期 |
| [fulltext-others.md](fulltext-others.md) | 多个 | 二期 | — | 二期 |

## 一期摄取顺序

```
1. epmc        PMID ↔ PMCID ↔ DOI 主干 (4235 万行)
2. pmc         S3 inventory + 逐篇 metadata JSON (补 MID / license / 可用性)
3. shadow      影子库 torrent 清单 -> DOI 索引 (只建有无, 不下内容)
4. pmcid_csv   补每日增量与 MID
```

`shadow` 与 `epmc` 都依赖 DOI 归一 (`ids.py`), 但彼此独立。`shadow` 内部有顺序要求:
**先 `--probe` 探 DOI 形态, 再写解析** (见 [shadow.md](shadow.md#-实现前必须验证-doi-在种子内部的确切形态))。

## 二期扩展顺序

```
4. openalex    OpenAlex ID + OA 全文路由 (列裁剪降本)
5. s2          S2 corpusId + arXiv ID (需免费 key)
6. preprints   arXiv OAI + bioRxiv/medRxiv
7. 其他        DOAJ / CORE / OpenAIRE / SciELO
```

## 命名注意

`fetch.py` 是 HTTP 层, `sources/` 下每个模块只负责「解析某源的格式 → 产出统一的
ID 三元组/多元组」, 不自己做 HTTP。这样解析逻辑可以完全离线测试。
