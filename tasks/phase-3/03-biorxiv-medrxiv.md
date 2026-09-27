# 03 · bioRxiv / medRxiv

> `services/biorxiv.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md), [01 ids](../phase-1/01-ids.md)
> 三期。**`/pubs/` 端点提供预印本 ↔ 正式发表的 DOI 映射, 价值高。**

## 1. 目标

提供两个预印本服务器的取数能力: 元数据 API 与 S3 全文分片。

## 2. 范围

### 做

- `/details/` 与 `/pubs/` 分页遍历
- 单篇查询 (含 XML 输出)
- S3 `.meca` 包结构的解析 (**不下内容**, 只在需要时列分片)

### 不做

- **不下载 S3 全文** (需 AWS requester-pays)
- 不抓主站 (Cloudflare 429/403)

## 3. 接口草案

```python
API_BASES = {
    "biorxiv": "https://api.biorxiv.org",
    "medrxiv": "https://api.medrxiv.org",
}
S3_BUCKETS = {
    "biorxiv": "biorxiv-src-monthly",
    "medrxiv": "medrxiv-src-monthly",
}


@dataclass(frozen=True, slots=True)
class PreprintDetail:
    doi: str
    title: str | None
    authors: str | None
    author_corresponding: str | None
    date: str | None
    version: str | None
    type: str | None
    license: str | None
    category: str | None
    jatsxml: str | None
    abstract: str | None


@dataclass(frozen=True, slots=True)
class PublishedMapping:
    """预印本 DOI ↔ 正式发表 DOI。"""

    preprint_doi: str
    published_doi: str
    published_journal: str | None
    published_date: str | None


def iter_details(
    http: HttpClient, server: str, interval: str, *, limit: int | None = None
) -> Iterator[PreprintDetail]:
    """按区间遍历, 每页 30 条。"""


def iter_published(
    http: HttpClient, server: str, interval: str, *, limit: int | None = None
) -> Iterator[PublishedMapping]:
    """遍历预印本→发表映射, 每页 100 条。"""


def get_detail(http: HttpClient, server: str, doi: str) -> PreprintDetail | None:
    """单篇查询。"""
```

## 4. 源的事实

### 分页

| 端点 | 每页 | 内容 |
| --- | --- | --- |
| `/details/{server}/{interval}/{cursor}` | **30** | 完整元数据 |
| `/pubs/{server}/{interval}/{cursor}` | **100** | **预印本 DOI ↔ 发表 DOI** |
| `/details/{server}/{DOI}/na/{format}` | 1 | json / html / **xml (OAI-PMH 输出)** |

`messages` 字段给 `{status, interval, cursor, count, count_new_papers, total}`。

### ⭐ `/pubs/` 实测样例

```json
{"preprint_doi":"10.1101/2022.09.11.507474",
 "published_doi":"10.1038/s41564-023-01548-y",
 "published_journal":"Nature Microbiology", ...}
```

**DOI ↔ DOI 映射** —— 把预印本与正式发表版连起来。
这是本任务最有价值的输出, 能让预印本记录合并到已发表的 work 上。

### 规模 (官方 reporting 页, 截至 2026-08)

| 服务器 | 累计投稿 | 新稿 | 修订 |
| --- | --- | --- | --- |
| bioRxiv | **478,490** | 347,720 | 130,770 |
| medRxiv | **110,094** | 88,163 | 21,963 |

### S3 全文

| 项 | 值 |
| --- | --- |
| bucket | `biorxiv-src-monthly` / `medrxiv-src-monthly`, us-east-1, **Requester Pays** |
| 结构 | `Back_Content/Batch_[nn]` + `Current Content/<月份名>` |
| 文件形态 | 每篇一个 `.meca` (zip), 内含 `manifest.xml` + `content/` (PDF + XML + 图 + 补充材料) |
| 更新 | *"deposited each month"* |

### TDM 条款 (原文)

> Bulk access to the full text ... for the purposes of text and data mining (TDM) is
> available via a dedicated Amazon S3 resource. This is intended for bulk TDM,
> **which authors explicitly consent to during submission** ... and is consistent with
> **fair use** doctrine applied to US copyright law.

> The TDM repository is **not** intended as a source for further redistribution of
> articles ... nor does it grant others permission to re-host content.

完整事实见 [../docs/sources/arxiv-biorxiv.md](../../docs/sources/arxiv-biorxiv.md)。

## 5. ⚠️ 服务端不稳定 (实测)

`api.biorxiv.org/details/...` 在本环境**多次返回 HTTP 200 但 body 为空**
(medRxiv 完全正常)。

→ **必须容错**: 空 body 视为 `TransientError` **而不是「无数据」**。
错误类型定义见 [00 net §4](../phase-1/00-net.md#4-错误类型)。

## 6. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO
- [01 ids](../phase-1/01-ids.md) —— DOI 归一

## 7. 验收标准

- [x] **空 body 被识别为可重试错误**, 有专门测试用例
- [x] 分页 cursor 正确推进, 能翻过多页
- [x] `iter_published` 解析出 preprint_doi 与 published_doi 两个字段
- [x] `get_detail` 的 xml 格式能解析
- [x] API 返回**不含 PMID/PMCID** → dataclass 里不该有这两个字段
- [x] 测试用 JSON fixture, 离线

**实测覆盖率 100%** (197 语句 / 58 分支, 45 个测试)。

## 8. 风险与未知

### bioRxiv 端点的空 body 是本环境问题还是服务问题

实测多次空 body, 但 medRxiv 正常。**无法判断是地区拦截还是服务端问题**。
→ 实现要容错, 并在监控里区分「持续失败」与「偶发空 body」。

**实现后实测**: 本环境里 `api.biorxiv.org/details/...` 是**持续**零长度 body
(连试 3 次全空), 而 `api.medrxiv.org` 与 `api.biorxiv.org/pubs/...` 完全正常。
所以「bioRxiv 主机的 `/details/` 路由」这一个入口不可用, 其余入口可用。
传输层已把空 body 归为 :class:`TransientError`, service 侧不需要额外代码 ——
但**绝不能**把它降级成「无数据」。

### 预印本与正式发表版的合并策略

`/pubs/` 给的映射, 落库时是把预印本合并到已发表 work, 还是作为独立 work 加一条 alias?

**建议**: 合并 (两者是同一篇文献的不同版本), 用 `work_alias` 保留预印本的 ID。
但这属于 `ingest/` 的决策, service 只负责取到映射。

### S3 体量未知

官方**没有给** bioRxiv/medRxiv S3 的总容量 (需 AWS 账号才能列举)。
→ 若本期要下全文, **先探测再评估**。

### `.meca` 的解压

`.meca` 是 zip。标准库 `zipfile` 可解。但**各期均不做** (不下内容),
所以此处只需记录形态。

### 实现后的实测更正

1. **`/pubs/` 只在 `api.biorxiv.org` 上有** —— `api.medrxiv.org/pubs/...` 返回
   404 `File not found.`, 而 `api.biorxiv.org/pubs/medrxiv/...` 正常返回 medRxiv
   的数据。所以 :data:`PUBLISHED_BASE` 是**固定**的, 与 `server` 无关。
2. **单篇 `/details/{server}/{DOI}/na/{format}` 只接受 `10.1101/` 前缀** ——
   实测规律是 DOI 前缀必须**恰好 `10.1101`**: `10.11011/...` 与 `10.11019/...`
   会被容错解析成 `10.1101/...` 并返回数据, 而 `10.110/...` / `10.64898/...` /
   `xyz/...` 都落进区间路由报 `Both dates must be in yyyy-mm-dd format`; 整体
   percent-encode 则 404。**2026 年 medRxiv 新登记的 `10.64898/...` 就属于后者**,
   只能走 :func:`iter_details` 区间遍历。本模块因此在客户端就拒掉非 `10.1101/`
   的 DOI, 并把源侧的结构性 status 抛成 ``FetchError`` 而不是降级成 ``None``。
3. **dataclass 里没有 PMID / PMCID** —— 源侧不返回这两个字段 (验收标准).
4. **`published` 字段在本环境样本里恒为 `"NA"`** —— 正式发表版的 DOI 要从
   `/pubs/` 拿, 不能指望 `/details/` 的 `published`。
5. **xml 形态的文件名不是 `oai_dc`** —— 单篇 xml 返回的是
   `<medRxivRaw>` / `<bioRxivRaw>` 块, 名字空间分别是
   `https://api.bioriv.org/OAI/medRxivRaw/` (源侧把 biorxiv 拼成了 bioriv)
   与 `https://api.biorxiv.org/OAI/bioRxivRaw/`。**没有这篇时 `<record>` 仍在但
   `<id>` 为空**, 所以判据是 `id` 有没有值而不是 `record` 在不在。
6. **`messages[0].count` 在 `total` 之外还有 `count_new_papers`** ——
   实测 `{"status":"ok","interval":...,"cursor":30,"count":30,
   "count_new_papers":96,"total":157}`。``cursor`` 就是 offset, 每页前进
   ``count`` 条。
