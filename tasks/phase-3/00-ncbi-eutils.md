# 05 · NCBI 查询 API

> `services/ncbi_api.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md)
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
    versions: tuple[IdConvVersion, ...]   # versions=yes 时才有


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


def search_pmc_incremental(
    http: HttpClient, *, start: str, end: str
) -> tuple[str, ...]:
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

- [ ] 传超过 200 个 ID 时**客户端就抛 `ValueError`**, 不发请求
- [ ] 传来的 ID 混合类型时能被检测 (或明确交给源侧报错, 但行为要有测试固化)
- [ ] 未找到的 ID 不抛异常, 返回带 `error` 的记录
- [ ] `versions=True` 时解析出多版本, `current` 标志正确
- [ ] `search_pmc_by_date` 返回整数命中数
- [ ] 全部测试离线, 用 JSON fixture

## 7. 风险与未知

### 速率限制未实测

官方未给数字。实测 8 次连续请求全 200 (每次约 1.26 s), 30 并发同时请求全部 200,
未见 429。**但这是本次实测的偶然结果, 不能推断为无限额**。

经验值 (未验证) 无 API key 约 3 req/s。**实现时保守设 3 rps**, 并留可配置项。

### 端点迁移风险

旧端点 301 到新端点说明 NCBI 在改 URL 结构。与 PMC OA 那次重构是同一波。
**实现时应以新端点为默认, 并把旧端点作为回退**。

### `release_date` 的形态

csv 表头有 `ReleaseDate`, 但**实测未记录其取值形态** (是 ISO 日期还是 `live`?)。
参考任务 04 里 `PMC-ids.csv.gz` 的同名列实测是 `live`。实现时确认。
