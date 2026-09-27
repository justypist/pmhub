# 03 · ingest: PMID → DOI 映射

> `ingest/dois.py` · 状态 **DONE (已改为离线)** · 四期。
>
> ⚠️ **本文档的实现偏离过两次, 见 §9**:
> 第一版把主来源从 efetch 换成 **ID Converter**、Europe PMC 兜底 (而实测兜底才是
> 主力); 之后整个改成**只读两份提前下好的全量文件**, 两个 API 都不用了。
> 覆盖率不变 (96.1%), 耗时从 4.3 小时降到 80 秒。
> 不落 `core/` (状态由输出 CSV 承担)。

## 1. 目标

733k 个 PMID → DOI (**原始大小写**), 写成 `data/withdoi.csv` 的 `doi` 列。

这是整条链路里**唯一有取巧空间的地方**: 覆盖率直接决定最终能下到多少 PDF。
⚠️ 但取巧的边界是**覆盖率不能降** —— 实测两条路线给的都是 96.1%, 所以选了快的
那条 (80 秒 vs 4.3 小时)。

## 2. 范围

### 做 (实际)

- `ingest/dois.py`: 读 `data/pmc_ids.csv.gz` 与 `data/epmc_id_mapping.csv.gz`,
  建 PMID → DOI 索引 (NCBI 优先), 补出 `doi` + `doi_source` 两列
- `pmh dois --online`: 文件缺失时按需下载 (走 `services/` 的断点续传)
- 文件缺失**报错而不是静默降级** —— 否则「忘了下」会伪装成「这批都没有 DOI」

### 不做

- 不做 ID 规范化以外的语义解析 (标题 / 摘要 / 作者)
- 不猜 DOI (没有就是没有)
- **不查实时 API** —— 原路线 (ID Converter + EPMC REST) 已删除, 见 §9
- 不调用 sci-hub (那是 01 + 04)

## 3. 接口 (实际实现)

```python
@dataclass(frozen=True, slots=True)
class DoiLookup:
    """一条 PMID -> DOI 的结果."""

    pmid: str
    status: str          # 'ok' | 'no_doi'
    doi: str | None      # 原始大小写 (不过 ids.normalize, 见 §7)
    source: str          # 'ncbi-pmc-ids' | 'europepmc'

def load_index(cache_dir: Path, wanted: Container[str]) -> dict[str, DoiLookup]:
    """扫两份全量文件, 只保留 wanted 里的 PMID (NCBI 优先, setdefault 让先到的胜出)."""

def iter_lookups(path: Path, source: str, wanted: Container[str]) -> Iterator[DoiLookup]:
    """扫一份 gz 文件; 表头不对就抛 ValueError."""

def fetch_missing(http: HttpTransport, cache_dir: Path) -> tuple[Path, ...]:
    """下载缺失的那份 (都在时一个请求都不发)."""

def resolve(pmids: Sequence[str], index: dict[str, DoiLookup]) -> IdsReport:
    """纯计算, 无 IO."""
```

## 4. 源的事实与选择依据 (实测 2026-09-27)

### ⭐ 大小写是选来源的唯一硬约束

存储主机 `sci.bban.top` 的 URL **大小写敏感** (§01)。实测大小写梯子: 第 1 级
(全小写) 净赚 51 个、第 2 级 (全大写) 再赚 5 个 —— 说明**有小写形式命中不了的
DOI 存在**。来源若只给小写, 就是有损的。所以来源的第一道筛子是大小写。

| 来源 | 覆盖 (733061 条清单) | 大小写 | 结论 |
| --- | --- | --- | --- |
| **NCBI `PMC-ids.csv.gz`** | 146747 (**20.0%**) | **保留** (1136 万条里 131 万条带大写) | ✅ **合并时的主来源** |
| **EPMC `PMID_PMCID_DOI.csv.gz`** | 704318 (**96.1%**) | 全小写 (4235 万行里只有 **4 行**带大写) | ✅ 补洞 |
| 两者合并 | **704319 (96.1%)** | 20% 那批保留 | ✅ **实际采用** |
| ID Converter (被取代) | 146752 (20.0%) | 保留 | 已不用 |
| EPMC REST (被取代) | — | 全小写 | 已不用 |
| OpenAlex `ids.doi` | — | 全小写 | 收益实测为 0, 不用 |

⭐ **合并顺序不能反: NCBI 先, EPMC 补。** 反过来的话 NCBI 那 25250 条带大写的
DOI 会被 EPMC 的小写版本盖掉 —— 覆盖率数字一模一样, 但命中率会静默下滑。

⚠️ NCBI 那份只覆盖 PMC 收录的文章, 所以单独只有 20%; 它的价值**不在多覆盖**,
而在**它给的那 20% 保留了大小写**。EPMC 那份覆盖 96.1% 但几乎全小写, 只能补洞。

⚠️ 实测 EPMC 那份的 DOI 形态 (全量重扫 42,351,674 行): `https://doi.org/`
33,606,854 行、`http://dx.doi.org/` 1,777 行、裸 DOI 1 行、坏死值 32 行 —— 所以
**剥前缀是必须的** (不剥会分裂 key), 但**归一大小写是禁止的**。

### 两条路线的实测对比 (733061 条全量)

| 路线 | 覆盖率 | 耗时 | 网络请求 |
| --- | --- | --- | --- |
| ID Converter + Europe PMC REST | 96.1% | **4.3 小时** | 9789 次 |
| 两份全量文件 | 96.1% | **80 秒** | 0 (文件已缓存) |

同一批 2000 条首发 PMID 上两条路都是 82.8% —— 不是拿质量换速度。

ID Converter 实测 0.7 s/次、200 个/请求、端点 `rate=3.0`; EPMC REST 实测
1.5 s/次、100 个/请求 (`EPMC_BATCH`, 400 个会 414)。瓶颈是请求数 × 延迟, 合计
9789 次请求 / 近 4 小时。**这就是改成读文件的原因** —— 覆盖率一分不差, 时间差 200 倍。

### 缺的 28742 条在哪

两份文件都没有它们, 且缺口集中在最老那一档:

| PMID 档 | 条数 | 缺 | 占该档 |
| --- | --- | --- | --- |
| `< 5M` | 30496 | 6088 | **20.0%** |
| `5M – 36.3M` | 610363 | 22258 | 3.6% |
| `36.3M – 40.6M` | 83993 | 376 | 0.4% |
| `> 40.6M` | 8209 | 20 | 0.2% |

`<5M` 那档本来在 PubMed 里就有一批拿不到 DOI (四期 README §5 记的 28.8%), 所以
这不是「文件不全」而是「这批文献本来就没有 DOI 记录」。**不要为了补这 6 千条去
重开 API 路线** —— 收益是 0.8pp, 代价是 4 小时。

### 大小写梯子的实测代价 (下游要用)

在 747 个可映射 DOI 上: 第 1 级 (原样) 命中 76%, 第 2 级 (全小写) 净赚 51 个,
第 3 级 (全大写) 再赚 5 个, 合计约 **1.41 次 HEAD / 每个有 DOI 的 PMID**。

现在 DOI 按来源分流, 这个平均值还能再降: `ncbi-pmc-ids` 那 20% 已经是原始大小写,
一级就够; 只有 `europepmc` 那 80% 需要走梯子。⚠️ 但 `ingest/pdfs.py` 目前对两批
**都**用 `probe_doi` (见 §7「下游用它做什么」)。

### ⚠️ 清单里 >41.5M 的 173 条

这批 PMID 在 PubMed 里查不到 (实测 efetch 边界在 41.6M – 117M 之间)。现在这条
路线上它们只是「两份文件里都没有」, 与 `no_doi` 混在一起 —— 没有单独的 `bad_id`
状态了。清单里只有 173 条 (0.02%), 不值得为它单独加一个状态。

⚠️ **别把这两类混为一谈**: `36.3M – 40.6M` 那 11.4% 的 PMID 在 PubMed 里是
**有效**的 (DOI 覆盖 98.4%), 只是 sci-hub 上只有 16% 有全文 —— 那是 PDF 阶段的
问题, 不是 DOI 阶段的。

## 5. 依赖

初始草案里的依赖 (§2 的 efetch / fallback / `core/store`) **一条都没落地**。实际
用到的:

- `services/ncbi_ftp.py` (一期 03) 的 `PMC_IDS_HEADER` 与新增的 `download_pmc_ids`
- `services/europepmc.py` (一期 02) 的新增 `download_id_mappings`
- `services/ids.py` (一期 01) 的 `normalize` —— ⚠️ **只用于 PMID**, DOI 不能过它
  (它会小写化, 见 §7)
- `services/net.py` 的 `stream_to` (断点续传), 只在 `--online` 时用到

## 6. 验收标准 (按实际实现改写)

- [x] 两份全量文件的列号正确: NCBI 是 12 列 (PMID 在第 10、DOI 在第 8),
      EPMC 是 3 列 —— 列号错位会静默产出满盘错误的结果
- [x] **大小写断言**: NCBI 那份带大写的 DOI 原样带出 (实测 131 万条 → 清单上
      146747 条里 25250 条), 输出 CSV 里确实有 25250 条带大写
- [x] 表头不对时**报错而不是猜**
- [x] 同一 PMID 多个 DOI 变体时取第一个 (实测极端例子 1 对 1331)
- [x] 两份文件都不在时报错, 不静默降级到空结果
- [x] `--online` 只补缺的那份; 不给 `--online` 时一次 HTTP 都不发
- [x] 索引只装清单里的 PMID (不是两份文件的 5480 万行)
- [x] 全部测试离线: 假件是 tmp_path 下的**真 gzip 文件**
- [x] ruff / ty / pytest 全绿, 覆盖率 100%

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

⚠️ 这是个**必须绕开**的陷阱, 实现时踩过一次: 第一版拿它归一 DOI, 结果输出 CSV 里
**25250 条大写 DOI 全被小写化** (从 0 条带大写这个数字上发现的)。现在的做法是
DOI 只剥解析器前缀 (`https://doi.org/` 等), **不碰大小写**; PMID 仍然过它。

理由: `ids.normalize(Scheme.DOI, ...)` 的小写化对 **ID 图谱的等价判断**是对的
(`id_map` 的 key 该用小写), 但对**构造存储主机 URL**是错的 (那台机器大小写敏感)。
将来若落 `core/`, 两个地方都要存, 不要试图统一。

### 全量文件的时效

两份文件都不支持增量, 重下就是 586 MiB:

| 文件 | 更新频率 | 体积 |
| --- | --- | --- |
| `data/pmc_ids.csv.gz` (NCBI) | 每日 | 243 MiB |
| `data/epmc_id_mapping.csv.gz` (EPMC) | 每月 1 日覆盖 | 342 MiB |

清单里的 PMID 都是已发表的存量, 所以月级延迟基本无影响; 真正新增的文献要靠
`--online` 重下或手动替换。

### 下游用它做什么

产出的 DOI 交给 01 的 `probe` / `fetch_pdf`。**不要在这里顺手调 sci-hub** ——
分层和断点续跑都要求探测独立进行 (探测结果按 work 记在 `holding`)。

⚠️ 下游按 `doi_source` 决定探测策略: `ncbi-pmc-ids` 那批保留了原始大小写, 一级
探测就够; `europepmc` 那批全小写, 要走 `probe_doi` 的梯子。**目前 `ingest/pdfs.py`
对两批都用 `probe_doi`** (更稳, 但两批都多花请求) —— 想省请求可以按 `doi_source`
分流, 那需要 `PdfRow` 多带一个字段。
