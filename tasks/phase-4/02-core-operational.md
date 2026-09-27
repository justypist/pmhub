# 02 · core 最小可用层

> `core/db.py` + `core/store.py` · 状态 **不做** · 依赖: 无
> 四期。原计划为「断点续跑」建一个状态库; 实测**不需要** —— 探测靠输出 CSV 里
> `pdf_path` 是否为空跳过, 下载靠目标文件的存在性与大小判断
> (``scihub_pdf.fetch`` 里 ``_complete``)。所以 `core/` 没有建。
> 下面保留原设计, 供将来真需要跨进程状态时参考。

## 1. 目标

一个能**断点续跑**的状态库: 记下每个 PMID 走到哪一步 (有没有 DOI / 探测结果 /
下载结果 / 落在哪个文件), 让中断后重跑不必从零开始。

⚠️ 设计文档 [docs/design.md](../../docs/design.md) §3 已经把 schema 想清楚了,
**本任务以那份 schema 为蓝本**, 只在 §7 记录必须偏离的两处 (§3 的 `blob` 表)。

## 2. 范围

### 做

- `core/db.py`: 连接 / PRAGMA / schema / `PRAGMA user_version` 迁移
- `core/store.py`: `attach` / `resolve` / `mark` / `stats`
- `work_alias` 的合并语义 (见 §5) —— **必须做**, 不是可选项
- PDF 落盘的登记表 (路径 + 大小 + sha256)

### 不做

- 不写 CLI 命令 (那是 04)
- 不做全文检索 (FTS5 表留到有正文再说)
- 不下载任何东西 —— `core/` 不认识 HTTP

## 3. 接口草案

```python
# core/db.py
DB_ENV = "PMHUB_DB"
DEFAULT_DB = Path("data/pmhub.db")
SCHEMA_VERSION = 1

def connect(path: Path | None = None) -> sqlite3.Connection:
    """打开连接, 应用 PRAGMA 与迁移."""

def initialize(conn: sqlite3.Connection) -> None:
    """建表到 SCHEMA_VERSION (幂等)."""

# core/store.py
@dataclass(frozen=True, slots=True)
class AttachResult:
    """一次 attach 的结果."""

    work_id: bytes
    created: bool          # 新建了 work
    merged: int            # 因这次 attach 合并掉的 work 数

@dataclass(frozen=True, slots=True)
class Holding:
    work_id: bytes
    channel: str
    status: str            # pending | hit | miss | error
    url: str | None
    updated_at: str

def attach(conn, idents: Sequence[Ident], *, source: str) -> AttachResult: ...
def resolve(conn, ident: Ident) -> bytes | None: ...
def mark(conn, work_id: bytes, *, channel: str, status: str, url: str | None = None) -> None: ...
def record_file(conn, work_id: bytes, *, path: str, size: int, sha256: str) -> None: ...
def stats(conn) -> Stats: ...
```

## 4. Schema

沿用 [design.md §3](../../docs/design.md) 的 `work` / `id_map` / `work_alias` /
`holding` / `ingest_run`, 外加三处四期必需的补充:

```sql
-- 四期新增: PMID -> DOI 的解析结果 (可断点续跑的核心)
CREATE TABLE id_lookup (
  scheme     TEXT NOT NULL,          -- 输入 ID 的 scheme (当前只有 'pmid')
  value      TEXT NOT NULL,
  status     TEXT NOT NULL,          -- 'ok' | 'no_doi' | 'unknown'
  source     TEXT NOT NULL,          -- 'pubmed-efetch' | 'epmc' | 'openalex'
  doi        TEXT,                   -- status='ok' 时的原始大小写 DOI
  tried_at   TEXT NOT NULL,
  PRIMARY KEY (scheme, value)
) STRICT, WITHOUT ROWID;

-- 四期新增: 落盘的 PDF
CREATE TABLE pdf_file (
  work_id    BLOB NOT NULL REFERENCES work(id) ON DELETE CASCADE,
  path       TEXT NOT NULL,          -- 相对 /mnt/asset/pmhub/pdfs 的路径
  size       INTEGER NOT NULL,
  sha256     TEXT NOT NULL,
  variant    INTEGER NOT NULL,       -- 命中的是大小写梯子第几级
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (work_id)
) STRICT, WITHOUT ROWID;
```

`holding` 的 `channel` 新增值 `scihub-pdf` (与二期那个 `scihub` 区分开)。
`status` 用 `pending` / `hit` / `miss` / `error`, 便于区分「没试过」与「试过没有」。

## 5. 合并语义 (必做)

`id_map` 主键是 `(scheme, value)`, 所以同一个 DOI 只会指向一个 `work`。冲突来自:
**同一篇的两个 ID 先后到达, 各自建了 work**。

```
先 attach(pmid=1)        -> work A
再 attach(doi=10.x/y)    -> work B
再 attach(pmid=1, doi=10.x/y) -> 发现 A 与 B 必须合并
```

- 合并时 **规范 ID 取字典序最小者** (即最早创建的 UUIDv7), 保证确定性
- 实现: `UPDATE id_map SET work_id=<winner> WHERE work_id=<loser>`, 再写 `work_alias`
- `resolve` 拿到 UUID 时**先走 alias 追到规范 ID** —— 断点续跑会依赖这一点

⚠️ 合并要在一个事务里, 且 `work_alias.from_id` 主键会防止重复合并。

## 6. 依赖与工具链

- 只用标准库 (`sqlite3` / `uuid` / `hashlib`) —— 但 `core/` 不在
  `tests/services/test_contract.py` 的扫描范围内, 所以**将来要引依赖也可以**
- ⚠️ **Python 3.14 的 `sqlite3` 新语义**: 默认 `autocommit=False` 时,
  **DDL 也会被回滚**。建表必须显式 `conn.commit()`, 见
  [storage.md §3](../../docs/storage.md)
- `PRAGMA foreign_keys=ON` / `journal_mode=WAL` / `synchronous=NORMAL`
- 时间一律 `datetime.now(UTC)` 且落 ISO 字符串

## 7. 与 design.md 的偏离 (必须记录)

### 偏离 1: `blob` 表装不下 PDF

[design.md §3](../../docs/design.md) 的 `blob` 是
`name/source/content BLOB` —— 它设计给**几十 KB 的 .torrent**。实测单篇 PDF 中位
0.59 MB、p95 11.8 MB、最大 **51 MB**; 58 万篇合计 **0.56 TB**。

→ 把 0.56 TB 塞进 SQLite 的 BLOB 列是错的 (备份、VACUUM、单行读放大都受不了)。
**PDF 落文件系统, 库里只存路径 + sha256 + size** (`pdf_file` 表)。
`blob` 表**保持原样**, 继续只服务小对象。

### 偏离 2: 新增 `id_lookup`

`id_map` 只记「已知的 ID 关系」, 记不下「这个 PMID **查过了, 但 PubMed 说它没有
DOI**」。而没有这一层, 每次重跑都要把 733k 个 PMID 重新 efetch 一遍。

→ 新增 `id_lookup`, 把「查过且查不到」也持久化。这一条对断点续跑是**必需**的。

### 偏离 3: `holding.status`

design.md 的 `holding` 只有 `has_pdf INTEGER`, 表达不了「还没探测」与
「探测失败」。四期需要区分 `pending` / `hit` / `miss` / `error` 三态以上。

## 8. 验收标准

- [ ] `:memory:` 库上建表到 `SCHEMA_VERSION`, 重复 `initialize` 幂等
- [ ] `attach` 三次 (pmid → doi → 两者) 触发一次合并, `work_alias` 有记录
- [ ] `resolve` 对已合并的旧 UUID **追链到规范 ID**
- [ ] 规范 ID 取字典序最小者, 且**顺序无关** (打乱 attach 顺序结果一致)
- [ ] `attach` 幂等: 同一组 ID 重复 attach 不新建 work
- [ ] `id_lookup` 对「查过但没有 DOI」的记录能读回来 (`status='no_doi'`)
- [ ] `mark` / `record_file` 可重复调用 (upsert)
- [ ] `stats` 输出各 status 计数
- [ ] `PRAGMA foreign_keys=ON` 生效 (删 work 级联删 id_map / holding / pdf_file)
- [ ] 全部离线, `:memory:` 或 `tmp_path`
- [ ] ruff / ty / pytest 全绿, 覆盖率 100%

## 9. 风险与未知

### 迁移机制先建立, 但只到 v1

`PRAGMA user_version` 的迁移框架这期就搭好 (空迁移列表 + 版本号), 但**只有 v1**。
四期的 schema 大概率会在实测后改 (比如 `holding` 要不要拆字段), 有框架就不用重建库。

### 库文件位置

`./data/pmhub.db` (design.md §10), 用 `PMHUB_DB` 覆盖。⚠️ **PDF 不在这** ——
PDF 落 `/mnt/asset/pmhub/pdfs` (项目盘只剩 807G, 而 PDF 要 0.56 TB 起, 还要留余量)。

### 单写者

SQLite 的 WAL 允许多读单写。四期的下载是并发的, 但**写库必须串行** ——
要么单线程写, 要么 `check_same_thread=False` + 一把锁。不要在多线程里各开连接写。
