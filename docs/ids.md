# ID 体系与规范化

> 对应模块: `ids.py`。规范化为纯函数, 无 IO。

## 1. ID scheme 清单

| scheme | 形态 | 示例 | 来源 |
| --- | --- | --- | --- |
| `pmid` | 纯数字 | `23903748` | PubMed / Europe PMC / S2 / OpenAlex |
| `pmcid` | `PMC` + 数字, 可带 `.版本号` | `PMC4221854` / `PMC12805672.2` | PMC / Europe PMC / S2 |
| `doi` | 注册号, 大小写不敏感 | `10.1038/nature12373` | 几乎全部来源 |
| `mid` | `NIHMS` + 数字 (作者手稿号) | `NIHMS2177273` | PMC metadata JSON / NCBI `PMC-ids.csv.gz` |
| `arxiv` | `YYMM.NNNNN` (新式) 或 `archive/YYMMNNN` (旧式) | `1304.1068` | S2 / arXiv OAI |
| `openalex` | `W` + 数字 | `W2741809807` | OpenAlex |
| `s2` | S2 corpusId, 纯数字 | `4314121` | Semantic Scholar |

S2 corpusId 只有 Semantic Scholar 提供, 是唯一来源。

## 2. 规范化规则 (实测踩坑得来)

| scheme | 规则 |
| --- | --- |
| `doi` | 小写; **剥掉 `https://doi.org/` 与 `doi:` 前缀** |
| `pmcid` | 大写; 剥掉版本后缀 `.N` (版本号另存, 见 `holding`) |
| `pmid` | 纯数字, 去掉前导零 |
| `mid` | 大写 |
| `arxiv` | 小写; 剥掉 `arXiv:` 前缀 |

### DOI 前缀剥离是必须的

Europe PMC 的 `PMID_PMCID_DOI.csv.gz` 里 33,608,807 行 DOI 中,
**33,606,997 行是 `https://doi.org/...` 全 URL 形式, 仅 1,810 行是裸 DOI**。
不做归一的话同一个 DOI 会以两种字符串存在, 分裂成两个 key, 合并逻辑全部失效。

同一份文件里还有 979,970 行是「有 PMCID 无 PMID」, 无全空行。

## 3. ID 自动识别

`resolve <id>` 需要从字符串判断 scheme。按前缀优先, 再按形态:

1. `PMC` 开头 + 数字 → `pmcid`
2. `NIHMS` 开头 → `mid`
3. `10.` 开头, 或含 `/` 且以 `10.` 开头 → `doi`
4. 纯数字 → 有歧义 (`pmid` 与 `s2` corpusId 都是纯数字)。
   **默认判 `pmid`**; `s2` 需 `--scheme s2` 显式指定或前缀 `S2:`
5. `W` + 数字 → `openalex`
6. `NNNN.NNNNN` 形态 → `arxiv`

歧义处不应静默猜测: 纯数字命中多个 work 时 `resolve` 应列出全部候选。

## 4. Wikipedia / 其他 ID 的取舍

PubMed XML 的 `<ArticleIdList>` 里还实测到 `pii` (959/2万)。`pii` 是出版商内部
ID, 无跨库作用, **不纳入 scheme**。

## 5. 交叉映射来源对照 (实测覆盖数, 2026-09-26)

| 来源 | 下载量 | PMID | PMCID | DOI | MID | arXiv | S2 | OpenAlex | 频率 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Europe PMC `PMID_PMCID_DOI.csv.gz` | 342 MiB | ✅ 4137万 | ✅ 1208万 | ✅ 3361万 | ✗ | ✗ | ✗ | ✗ | 每月 |
| NCBI `PMC-ids.csv.gz` | 243 MiB | ✅ | ✅ | ✅ | ✅ | ✗ | ✗ | ✗ | **每日** |
| S2AG `papers` | ~45 GB | ✅ | ✅ | ✅ | ✗ | ✅ | ✅ | ✗ | 每周 |
| OpenAlex works | 659 GB | ✅ 4089万 | ⚠️ 仅 location | ✅ 2.2亿 | ✗ | ⚠️ 仅 location | ✗ | ✅ | 月/季 |
| PubMed baseline | 72 GB | ✅ | ⚠️ 部分 | ⚠️ 部分 | ✗ | ✗ | ✗ | ✗ | 年度+每日 |
| Crossref dump | 223 GB | ✗ | ✗ | ✅ | ✗ | ✗ | ✗ | ✗ | 年度 |
| arXiv OAI-PMH | ~3 GB | ✗ | ✗ | ⚠️ 部分 | ✗ | ✅ | ✗ | ✗ | 每日 |
| bioRxiv/medRxiv API | 小 | ✗ | ✗ | ✅ | ✗ | ✗ | ✗ | ✗ | 实时 |

`⚠️` = 字段存在但覆盖率不保证。详见各源文档。

## 6. 标识符总量对照 (实测)

| 口径 | 数量 |
| --- | --- |
| PMC 全库文章 (eutils `all[filter]`) | 12,646,068 |
| PMC OA Subset (`open_access[filter]`) | 8,257,893 |
| PMC 作者手稿 (`author_manuscript[filter]`) | 1,085,374 |
| PMC S3 bucket article version 数 | 9,292,738 ~ 9,351,598 (两份快照口径差异) |
| Europe PMC `query=*` 总记录 | 48,938,549 |
| PubMed baseline 记录 | ~4,002 万 |
| OpenAlex works | 327,124,722 (非 xpac) + 147,308,969 (xpac) |
| S2AG papers | 200M |
| Crossref 总记录 | 186,983,818 |
