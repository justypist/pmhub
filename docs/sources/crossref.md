# Crossref

> 对应模块: `sources/crossref.py`。**不推荐纳入 ID 映射**。

## 1. ⚠️ 结论先行: Crossref 记录不含 PMID/PMCID

三重验证 (实测):

| 验证方式 | 结果 |
| --- | --- |
| API `select=PMID` | 非法 (`there is no such select for this route`) |
| 抽 4 个记录 (Nature / PLOS / PNAS / Science) | 全无 `pmid` / `pmc` 键 |
| `/transform/application/vnd.crossref.unixsd+xml` 输出 | `pubmed` / `pmid` 字符串出现 **0** 次 |

→ Crossref 对 ID 映射**只贡献 DOI ↔ 出版商/类型/ISSN/参考文献**,
**不能用于 PMID/PMCID 映射**。

## 2. 全量 dump

| 项 | 值 |
| --- | --- |
| 入口 | Academic Torrents, DOI `https://doi.org/10.13003/nggf-vt1j` |
| 解析 | → `academictorrents.com/details/b5ee0e102689b3e67023dd024694c0f5f124646f` (实测 302 成功) |
| S3 镜像 | bucket `api-snapshots-reqpays-crossref`, **Requester Pays** (需 AWS 凭证, 匿名 403) |
| 格式 | 单个 `.tar.gz`, 内部 JSON-lines |
| 频率 | 每年一次, 覆盖到当年 3 月左右 |
| 规模 | 实测 torrent 页 contentSize **223,053,729,528 B (223.05 GB)** |
| 记录数 `[文档]` | 2026 文件 "208 GB / 约 1.8 亿条"; 2025 文件约 200 GB |
| 流量费 `[文档]` | 预估约 $18 |

月度 snapshot (JSON+XML, >200 GB) **仅 Metadata Plus 订阅者**可得。

## 3. API (实测)

| 项 | 匿名 | 带 `mailto=` |
| --- | --- | --- |
| 速率 | `5/1s` | `10/1s` |
| 并发 | 1 | 3 |
| 池 | `public-single` | `polite-single` |

- `rows` 上限 1000
- offset 封顶 (rows=100 时 offset ≥ 9900 → 400)
- **cursor 深翻页正常** (实测 11 页 × 1000)
- 总记录数: **186,983,818**

## 4. OAI-PMH (实测匿名可用)

`https://oai.crossref.org/oai`

- Identify / ListMetadataFormats / ListSets 匿名可用
- 格式: `cr_unixml` / `cr_unixsd` / `cr_citedby`
- ⚠️ `ListRecords` **需 Metadata Plus**

## 5. 何时才值得用

- 需要**参考文献网络** (谁引了谁)
- 需要**出版商 / 类型 / ISSN / 出版日期**等书目字段
- 需要**最全的 DOI 清单** (1.87 亿, 比 OpenAlex 的 2.23 亿 DOI 口径不同)

**也不需要 Unpaywall snapshot** —— 它已停止生成, 官方明确指向 OpenAlex
(详见 [openalex.md](openalex.md#oa-字段-已内含-无需-unpaywall))。
