# ID 体系与规范化

> 对应模块: `services/ids.py`。规范化为纯函数, 无 IO。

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
| `doi` | 剥掉 `https://doi.org/` 与 `doi:` 前缀; **归一化时小写** |
| `pmcid` | 大写; 剥掉版本后缀 `.N` (版本号另存, 见 `holding`) |
| `pmid` | 纯数字, 去掉前导零 |
| `mid` | 大写 |
| `arxiv` | 小写; 剥掉 `arXiv:` 前缀 |

⚠️ **「DOI 大小写不敏感」只在 ID 图谱的等价判断里成立。** 存储主机
`sci.bban.top` 的 URL **大小写敏感**, 构造路径必须用原始大小写 —— 实测在 747 个
DOI 上, 梯子第 1 级 (全小写) 净赚 51 个、第 2 级再赚 5 个。落到代码里就是:
`ids.normalize(Scheme.DOI, ...)` **不能**用来拼那条 URL (见
`tasks/phase-4/01-scihub-pdf.md`)。同理, `ingest/dois.py` 取 DOI 时也只剥前缀、
**不做大小写归一**。

### DOI 前缀剥离是必须的

实现前对 Europe PMC 的 `PMID_PMCID_DOI.csv.gz` 做过一次**全量重扫**
(42,351,674 行), DOI 形态的准确分布是:

| 形态 | 行数 |
| --- | --- |
| `https://doi.org/10...` | **33,606,854** |
| `http://dx.doi.org/10...` | **1,777** |
| 裸 `10...` | **1** |
| 缺前导 `1` 的坏死值 (`0.1007/...`) 与含空格值 | **32** |

关键结论有三条:

1. **`http://dx.doi.org/` 是第二个必须剥离的前缀** (1,777 行), 遗漏它同样会分裂 key
2. **裸 DOI 只有 1 行, 不是早期估计的 1,810 行** —— 早期那个数字是把
   `http://dx.doi.org/` 形态误算进了裸 DOI
3. 那 32 行坏死值 (`0.1007/s004380050950`、`http://10 1097/aog...`)**不是合法 DOI**,
   归一应当返回 `None` 而不是猜着补一个 `1` —— **修数据是 `ingest/` 的决策**

同一份文件里还有 979,970 行是「有 PMCID 无 PMID」, 无全空行。

### 一条记录内三个 ID 不是一对一

同一份文件有 **283,553 行 PMID 重复** (2,844 个 PMID 重复 ≥3 次),
极端例子是 1 个 PMID 对 **1,331 个 DOI 变体**:

```
33043826,PMC8939488,https://doi.org/10.1177/2050640620927345.1
33043826,PMC8939488,https://doi.org/10.1177/2050640620927345.10
...
```

所以解析器必须**忠实逐行产出**, 不做聚合; 一对多关系由 `ingest/` 处理。

### 字段会被引号包裹, 且可能内嵌换行

两个 CSV 的字段都用 `"` 包裹, **必须用 `csv` 模块解析, 不能用 `split(",")`**。
EPMC 那份还有 **143 行**字段内嵌换行 (引号未闭合导致的粘连行), 例如
`,PMC3827394,"https://doi.org/\n23610016,PMC3826374,https://doi.org/10.1503/cmaj.121307"` ——
`csv.reader` 会把它当成**一条记录**, DOI 字段带一个换行, 归一后自然是 `None`。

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

## 5. 交叉映射来源对照 (实测覆盖数, 2026-09-26; DOI 大小写一列 2026-09-27 补测)

| 来源 | 下载量 | PMID | PMCID | DOI | MID | arXiv | S2 | OpenAlex | DOI 保留大小写 | 频率 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Europe PMC `PMID_PMCID_DOI.csv.gz` | 342 MiB | ✅ 4137万 | ✅ 1208万 | ✅ 3361万 | ✗ | ✗ | ✗ | ✗ | ❌ 4235 万行里仅 **4 行** | 每月 |
| NCBI `PMC-ids.csv.gz` | 243 MiB | ✅ | ✅ | ✅ | ✅ | ✗ | ✗ | ✗ | ✅ 1136 万条里 **131 万条 (11.5%)** | **每日** |
| S2AG `papers` | ~45 GB | ✅ | ✅ | ✅ | ✗ | ✅ | ✅ | ✗ | 未实测 | 每周 |
| OpenAlex works | 659 GB | ✅ 4089万 | ⚠️ 仅 location | ✅ 2.2亿 | ✗ | ⚠️ 仅 location | ✗ | ✅ | ❌ 全小写 | 月/季 |
| PubMed baseline | 72 GB | ✅ | ⚠️ 部分 | ⚠️ 部分 | ✗ | ✗ | ✗ | ✗ | 未实测 | 年度+每日 |
| Crossref dump | 223 GB | ✗ | ✗ | ✅ | ✗ | ✗ | ✗ | ✗ | 未实测 | 年度 |
| arXiv OAI-PMH | ~3 GB | ✗ | ✗ | ⚠️ 部分 | ✗ | ✅ | ✗ | ✗ | 未实测 | 每日 |
| bioRxiv/medRxiv API | 小 | ✗ | ✗ | ✅ | ✗ | ✗ | ✗ | ✗ | 未实测 | 实时 |

`⚠️` = 字段存在但覆盖率不保证。详见各源文档。

⚠️ **DOI 大小写这一列是选来源的硬指标**: 存储主机大小写敏感 (§2), 只有小写形式的
来源会让命中率静默掉几个 pp。所以 `pmh dois` 采用 **NCBI 优先 + EPMC 补洞**:
前者保留大小写但只覆盖 PMC 收录的文章 (清单的 20.0%), 后者覆盖 96.1% 但几乎全小写。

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
