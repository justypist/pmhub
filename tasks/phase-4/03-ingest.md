# 03 · ingest: PMID → DOI 映射

> `ingest/dois.py` · 状态 **DONE** · 依赖: [三-00 ncbi-api](../phase-3/00-ncbi-eutils.md)
> 四期。
>
> ⚠️ **实现时偏离了本文档两处**, 见 §9「实现后的实测更正」:
> 主来源改用 **ID Converter 而不是 efetch**; 而且实测**兜底才是主力**
> (ID Converter 只覆盖 16.8%, Europe PMC 补到 96%)。
> 不落 `core/` (状态由输出 CSV 承担)。

## 1. 目标

733k 个 PMID → DOI (保留原始大小写) → 落 `core` 的 `id_lookup` + `id_map`。

这是整条链路里**唯一有取巧空间的地方**: 覆盖率直接决定最终能下到多少 PDF。

## 2. 范围

### 做

- `ingest/pubmed.py`: 用 NCBI efetch 批量取 DOI (主来源)
- `ingest/doi.py`: 多来源 fallback (EPMC REST → OpenAlex)
- 把「查过但没有 DOI」也落 `id_lookup` (断点续跑的关键)
- 批量、断点、可重入

### 不做

- 不做 ID 规范化以外的语义解析 (标题 / 摘要 / 作者)
- 不猜 DOI (没有就是没有)
- 不调用 sci-hub (那是 01 + 04)

## 3. 接口草案

```python
@dataclass(frozen=True, slots=True)
class DoiLookup:
    """一条 PMID -> DOI 的结果."""

    pmid: str
    status: str          # 'ok' | 'no_doi' | 'unknown'
    doi: str | None      # 原始大小写
    source: str          # 'pubmed-efetch' | 'epmc' | 'openalex'

def fetch_dois(http: HttpTransport, pmids: Sequence[str], *, caller: Caller) -> tuple[DoiLookup, ...]:
    """PMID -> DOI (efetch, 主来源)."""

def backfill(
    http: HttpTransport, missing: Sequence[str], *, caller: Caller
) -> tuple[DoiLookup, ...]:
    """对 efetch 没给 DOI 的那批走 fallback."""

def ingest_dois(conn, lookups: Iterable[DoiLookup]) -> IngestStats:
    """落 id_lookup + id_map (attach pmid 与 doi 到同一个 work)."""
```

## 4. 源的事实与选择依据 (实测 2026-09-27)

### ⭐ 主来源必须是保留大小写的接口, EPMC 主干 CSV 不行

一期主干选的是 EPMC 的 `PMID_PMCID_DOI.csv.gz` (4235 万行)。对**取全文**这个用途
它是错的来源 —— 实测:

| 来源 | DOI 覆盖 | 大小写 | 可用作主来源 |
| --- | --- | --- | --- |
| NCBI **ID Converter** | PMC 收录的那些 | **保留原始大小写** ✅ | ✅ (实际采用) |
| PubMed efetch (`ArticleId IdType="doi"`) | 93.7% | 保留原始大小写 ✅ | 备选 |
| EPMC 主干 CSV (4235 万行全量) | 95.8% | 全小写 ❌ | 只做兜底 |
| EPMC REST `resultType=lite` | 95.8% | 全小写 ❌ | ✅ (实际用作兜底) |
| OpenAlex `ids.doi` | 95.9% | 全小写 ❌ | 收益实测为 0, 不用 |

⚠️ **实测的命中分工与立项判断相反** (1000 条随机 PMID):

| 来源 | 拿到 DOI |
| --- | --- |
| ID Converter 单独 | **16.8%** (只覆盖 PMC 收录的) |
| + Europe PMC 兜底 | **96.8%** |

所以兜底**不是可选项**, `--no-backfill` 只在排查问题时用。

⚠️ 在 3000 个样本上验证 EPMC 主干 CSV: `has-uppercase=0`, `truly-mixed=0` ——
**它的 DOI 字段被系统性小写化**。而存储主机大小写敏感 (§01), 所以这批 DOI
必须从梯子第 1 级开始试, 白白多一次请求。

⚠️ 而且**损失不只是「多一次请求」**: 实测在 efetch 拿到的 747 个 DOI 上,
梯子第 1 级 (全小写) 净赚 51 个、第 2 级再赚 5 个 —— 说明**有小写形式命中不了的
DOI 存在**, 只是恰好那批也能被全大写救回一部分。来源若只给小写, 就是有损的。

**结论: efetch 拿 DOI, EPMC / OpenAlex 只做 fallback。**

### efetch 的实测参数

```
https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi
  ?db=pubmed&retmode=xml&id=<逗号分隔, 实测 200 个/次 OK>
```

- **200 个/次**实测稳定 (0.95 MB / 200 篇)
- 无 key 限额 `3 req/s` `[推测]` (见 [fetch.md](../../docs/fetch.md)) → 733k / 200
  ≈ 3.7k 次 ≈ **21 分钟** (3 rps)。不是瓶颈。
- 编号超出现实范围的 PMID 会被**静默丢弃** (不报错, 只是不返回该条记录) ——
  清单里有 **173 条** (> 41.5M) 是这个情形。必须显式区分 `bad_id` 与 `no_doi`。
- ⚠️ **`ELocationID EIdType="doi"` 实测不提供任何 `ArticleId` 之外的额外记录**
  (997 条里 0 条只有 ELocationID)。不必解析, 解析了也不增加覆盖。

### ⚠️ 一份数据质量警告

清单最大 PMID **348,067,851**。实测 efetch 的边界:

| PMID | efetch |
| --- | --- |
| 41,602,587 | 有记录 ✅ |
| 117,154,429 | **0 条** ❌ |
| 348,067,851 | **0 条** ❌ |

上界在 **41.6M – 117M** 之间的某处 (未精确定位)。清单里 **> 41.5M 的只有 173 条**,
最大几条 (1.17 亿 / 3.48 亿) 显然是别的编号体系或脏数据。

→ 这 173 条要在报告里记为 **`bad_id`**, **不要**和 `not_in_scihub` 混在一起。

⚠️ 但**真正拖低覆盖率的是另一档**: `36.3M – 40.6M` (83,429 条, 占 11.4%) 在
存储主机上只有 **16%** 命中, vs 主体那档的 92%。这一档的 PMID 在 PubMed 里
**是有效的**, 但 sci-hub 里没有。**这才是要在报告里单列的那一类。**

### fallback 的实测收益 (值不值得做)

在随机 1000 个 PMID 上:

| 来源 | 拿到 DOI 的累计数 |
| --- | --- |
| efetch | 937 |
| + EPMC REST | 951 (+14) |
| + OpenAlex | 951 (+0) |

- EPMC 补回 **14/36** 个 efetch 漏掉的, 其中 **7 个真的能在存储主机上命中**
  (命中率 50%, 与总体相当)
- OpenAlex 在剩余的 22 个上补回 **0 个** (它的 `ids` 兜底能力实测为 0,
  因为 EPMC 已经覆盖了同一批)

→ **EPMC fallback 值得做** (净赚 0.7pp 覆盖), **OpenAlex fallback 可以不做**。
实现上仍可以两个都留, 但把 OpenAlex 放在 EPMC 之后 (它命中率为 0, 放前面是浪费)。

### EPMC batch 的实测限制

`EXT_ID:a OR EXT_ID:b OR ...` 的**逗号分隔 / OR 形式**在 URL 过长时会 414:

| 批量 | URL 长度 | 结果 |
| --- | --- | --- |
| 50 | 1172 | 200 ✅ |
| 100 | 2322 | 200 ✅ |
| 200 | 4672 | 200 ✅ |
| 400 | 9472 | **414 Request-URI Too Large** ❌ |

→ 取 **100 个/次** (留足余量, 且 URL 长度随 PMID 位数变化, 36M 的 PMID 是 8~9 位)。
⚠️ 响应里会混入 `CBA` / `ETH` / `HIR` / `CIT` 等其他 source 的记录,
且 `hitCount` 大于请求数 (实测 200 个请求回 249 条)。**按 `source == "MED"` 过滤**,
再用返回的 `pmid` 字段 join 回输入。

⚠️ 一期已有 `services/europepmc.py` 的 `iter_lite(query)`, 但它按 `query` 走
游标分页, **不是按 ID 批量查**。四期的批量查要新写一个函数 (可以复用
`europepmc.API_ENDPOINT` 与 URL 风格)。

## 5. 依赖

- `services/ncbi_api` (三期 00) 已有 `IDCONV_BASE` 与 `ncbi-eutils` 端点;
  ⚠️ 但它**没实现 efetch** (§2 明确写了「不做 efetch」)。四期要新增
  `services/ncbi_api.py::fetch_pubmed_ids` 或在 `ingest/` 里直接拼 URL。
  **建议加进 `services/ncbi_api.py`** —— 它属于「NCBI 的取数」, 放业务层不合适,
  而且这样能被契约测试保护。
- `services/europepmc.py` (一期 02) 的端点常量
- `core/store` (四期 02) 的 `attach` / `id_lookup`
- `openpyxl` 读到的 PMID 清单 (四期 00)

## 6. 验收标准

- [ ] efetch 批量解析: 从 fixture XML 里取出 `ArticleId IdType="doi"`, **保留大小写**
- [ ] 大小写断言: 输入里含 `10.1128/AAC.44.8.2143-2148.2000` 的记录,
      输出必须原样保留大写
- [ ] 编号不存在时 (efetch 静默丢记录) 产出 `status='no_doi'` 而**不是异常**
- [ ] `backfill` 只对 efetch 没拿到的 PMID 发请求 (断言请求数)
- [ ] EPMC 响应按 `source == "MED"` 过滤, 其他 source 的记录被丢弃
- [ ] 批量 >200 时自动切分; EPMC >100 时切分 (实测 400 会 414)
- [ ] 重入: 已落 `id_lookup` 的 PMID **不再发请求** (断点续跑)
- [ ] 全部测试离线: fixture XML / JSON, 用本地服务端验证 URL 拼装
- [ ] ruff / ty / pytest 全绿, 覆盖率 100%

## 7. 风险与未知

### efetch 的速率未实测

`3 req/s` 是 `[推测]` (见 [fetch.md](../../docs/fetch.md))。立项时实测的是
**单次 200 篇** (约 3 s 往返), 没测持续速率。第一次跑全量时要**观察是否 429**,
被限就降速。端点已配 `rate=3.0` (三期加的 `ncbi-eutils`)。

### 编号超范围的 PMID 无法解析

173 条 > 41.5M 的 PMID 在 PubMed 里查不到 (§4)。任务范围内只能做到「标出来」,
不能做到「解析」。→ 记为 `bad_id` 交回给用户判断。

⚠️ **但它不是覆盖率低的原因**。清单里 `36.3M–40.6M` 那 11.4% 才是 —— 它们的
PMID 在 PubMed 里**有效** (efetch 正常返回, DOI 覆盖 98.4%), 只是 sci-hub 上
只有 16% 有全文。别把这两类混为一谈。

### 一期的 `ids.normalize` 会小写化 DOI

⚠️ 这是个**必须绕开**的陷阱: `core/store.attach` 收的是 `Ident`, 而
`ids.normalize(Scheme.DOI, ...)` **会小写化**。所以:

- `id_map` 里存的 DOI 是**小写规范化形式** (这是对的, 用于 ID 图谱的等价判断)
- `id_lookup.doi` 存的是**原始大小写** (这是对的, 用于构造存储主机 URL)
- **两个地方都要存**, 不要试图统一

→ 在 02 的 `id_lookup.doi` 字段注释里写清这一点, 否则后来者一定会「顺手」把它
也规范化掉, 然后覆盖率静默掉 7pp。

### 下游用它做什么

产出的 DOI 交给 01 的 `probe` / `fetch_pdf`。**不要在这里顺手调 sci-hub** ——
分层和断点续跑都要求探测独立进行 (探测结果按 work 记在 `holding`)。
