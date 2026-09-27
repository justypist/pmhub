# 00 · NCBI 查询 API

> `services/ncbi_api.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md)
> 按需查询与增量发现。不做全量建表。

## 1. 目标

提供 NCBI 两个查询接口的取数能力:

1. **ID Converter** —— 任意 ID 互转 (PMID / PMCID / DOI / MID), 用于校验与补全
2. **E-utilities esearch** —— 按入库日期发现增量 (PMC 与 PubMed)

## 2. 范围

### 做

- ID Converter 的批量查询 (上限 200 个/次)
- `versions=yes` 拿全部版本
- esearch 的日期区间查询 (增量发现)
- 返回原始响应结构

### 不做

- **不做全量建表** —— 该 API 无批量下载能力, 官方明确指向 `PMC-ids.csv.gz`
  (见[任务 04](../phase-1/03-ncbi-ftp.md))
- 不做 efetch (完整记录下载) —— 需要时走 baseline
- 不支持 arXiv / OpenAlex / S2 ID (实测不支持)

## 3. 接口草案

```python
IDCONV_URL = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"


@dataclass(frozen=True, slots=True)
class IdConvRecord:
    """ID Converter 的一条转换结果。"""

    pmid: str | None
    pmcid: str | None
    doi: str | None
    mid: str | None
    is_live: bool | None
    release_date: str | None
    versions: tuple[IdConvVersion, ...]  # versions=yes 时才有


@dataclass(frozen=True, slots=True)
class IdConvVersion:
    pmcid: str
    mid: str | None
    current: bool


def convert_ids(
    http: HttpClient,
    ids: Sequence[str],
    *,
    idtype: str | None = None,
    versions: bool = False,
    tool: str | None = None,
    email: str | None = None,
) -> tuple[IdConvRecord, ...]:
    """批量转换。ids 必须同类型 (混类型源侧返回 400)。超过 200 个会抛 ValueError。"""


def search_pmc_by_date(
    http: HttpClient, *, start: str, end: str, filters: Sequence[str] = ()
) -> int:
    """按 [pmcrdat] 日期区间查询命中数。"""


def search_pmc_incremental(http: HttpClient, *, start: str, end: str) -> tuple[str, ...]:
    """按 [pmcrdat] 拿增量 ID 列表 (分页拉完)。"""
```

## 4. 源的事实

### ID Converter

| 项 | 值 |
| --- | --- |
| 新端点 | `https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/` |
| 旧端点 | `https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/` **301 重定向**到上面 |
| 支持 ID | PMID / PMCID (含 `.N` 与 aiid) / MID (`NIHMS...`) / DOI |
| **不支持** | arXiv / OpenAlex / MAG / S2 (实测 `arXiv:1304.1068` → 400) |
| **单次上限** | **200 个** (250 → 400 `Your maximum number of identifiers for query param ids is 200`) |
| 混类型 | ❌ 一次请求不能混 (PMID + DOI → 400 `invalid_pmids`) |
| 返回格式 | json / xml / csv |
| csv 表头 | `"PMID","PMCID","DOI","IsLive","ReleaseDate","ErrorMessage"` |
| 无 key 分层 | 实测 `api_key=test` 无任何效果 |
| 缺 `email`/`tool` | 仅 warning 不阻断, 但生产应补 |
| 未找到 | `{"status":"error","errmsg":"Identifier not found in PMC"}` |
| 循环版本 | `versions=yes&showaiid=yes` 返回 `[{pmcid, mid, current}]` |

实测样例: `ids=PMC12805672` → `{"doi":"10.1093/sysbio/syaf054","pmcid":"PMC12805672","pmid":40795361}`

出处: [../docs/sources/pmc-oa.md](../../docs/sources/pmc-oa.md) 与
[../docs/ids.md](../../docs/ids.md)

### E-utilities 增量发现

```
https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pmc
  &term=2026/09/22:2026/09/25[pmcrdat] AND (open_access[Filter] OR author_manuscript[Filter])
  &format=json
```

实测: 2026-09-01~09-25 共 78,653 条 (≈3,146/天, 与 inventory diff 净增吻合)。

⚠️ **`[pmcrdat]` 是入库日期不是版本重写日期** —— 捕捉不到存量重写
(实测 3 天窗口内有 11.5 万次重写)。

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 全部网络 IO

## 6. 验收标准

- [x] 传超过 200 个 ID 时**客户端就抛 `ValueError`**, 不发请求
- [x] 传来的 ID 混合类型时能被检测 (客户端按 `ids.Scheme` 判类型; 源侧另有 400 兜底, 两条路都有测试)
- [x] 未找到的 ID 不抛异常, 返回带 `error` 的记录
- [x] `versions=True` 时解析出多版本, `current` 标志正确
- [x] `search_pmc_by_date` 返回整数命中数 (实现为 `search_count`)
- [x] 全部测试离线, 用 JSON fixture

**实测覆盖率 100%** (183 语句 / 58 分支, 51 个测试)。

## 7. 风险与未知

### 速率限制未实测

官方未给数字。实测 8 次连续请求全 200 (每次约 1.26 s), 30 并发同时请求全部 200,
未见 429。**但这是本次实测的偶然结果, 不能推断为无限额**。

经验值 (未验证) 无 API key 约 3 req/s。**实现时保守设 3 rps**, 并留可配置项。

### 端点迁移风险

旧端点 301 到新端点说明 NCBI 在改 URL 结构。与 PMC OA 那次重构是同一波。
**实现时应以新端点为默认, 并把旧端点作为回退**。

实测旧端点 `www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/` 仍会 301 到新端点,
但**传输层 `net.py` 不跟随重定向** (它只处理 HTTP 状态到错误类型的映射),
所以走旧端点会拿到 301 而不是数据。实现**只用新端点** (已实测可用),
回退逻辑不写 —— 留一个永远走不到的分支不如留一份文档。

### `release_date` 的形态

csv 表头有 `ReleaseDate`, 但**实测未记录其取值形态** (是 ISO 日期还是 `live`?)。
参考任务 04 里 `PMC-ids.csv.gz` 的同名列实测是 `live`。实现时确认。

**实现后实测**: 三个 PMID (含两个已删除的) 的 `ReleaseDate` **全为空串**,
`IsLive` 分别为 1 / 0。这两个字段**只在 `format=csv` 里有**, JSON 形态没有。
本模块只走 JSON (它独有 `versions` 与 `requested-id`), 所以
`:class:`IdConvRecord`` 里既没有 `is_live` 也没有 `release_date`, 改用源侧在
JSON 里给的 `{"status":"error","errmsg":...}` -> `error` 字段。

### 实现后的实测更正

1. **「未找到」在 JSON 里是每条记录自己的 `errmsg`, 不是顶层 `status`** ——
   顶层 `status` 在有未命中记录时仍是 `"ok"`。`convert_ids` 因此产出一条
   `found=False` 的记录而不是抛异常 (验收标准第 3 条)。
2. **`idtype` 不用传** —— 源侧自己识别 (DOI 与 MID 都识别得出, 实测
   `idtype` 回显 `doi` / `mid`)。只有混类型才报 400 `invalid_pmids`,
   本模块在客户端就拦下 (按 :mod:`pmhub.services.ids` 的规则判类型)。
3. **esearch 的错误是 HTTP 200 + `esearchresult.ERROR`** —— 实测两种:
   `retstart > 9998` 与非法 db 名。不识别它就会把错误当「0 条结果」。
   本模块把它抛成 :class:`NcbiApiError`。
4. **`retstart` 的硬上限是 9998** (不是 9999) —— 实测 9999 就报
   `'retstart' cannot be larger than 9998`。所以 `iter_ids` 在命中数超过 9999 时
   **产出能拿到的部分并记 warning**, 不假装能取完。
5. **`pmid` 在 JSON 里是数字** (不是字符串) —— 本模块统一成字符串,
   归一交给 ``ingest/`` (与 ``ncbi_ftp.py`` 的口径一致)。
