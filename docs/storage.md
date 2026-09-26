# SQLite 与存储策略

> 对应模块: `core/db.py` / `core/store.py`。除标注外均为本机实测数字。
> 环境: Debian 13, Intel i3-12100 (8 线程), 62 GiB 内存, ext4 on NVMe。

## 1. UUIDv7: 标准库原生, 不需第三方库

Python **3.14.5** 的 `uuid` 模块已含 `uuid7()` / `uuid6()` / `uuid8()`
(实测 `hasattr` 全 True, `_uuid7_get_counter_and_tail` 也在)。

单调性实测:

| 测试 | 结果 |
| --- | --- |
| 连续 20000 次生成, 对象比较严格递增 | True |
| 转字符串后严格递增 (字符串排序 == 时间排序) | True |
| 5000 次密集快速生成, `int` 严格递增 | True |

样例: `01a0dcc4-9de5-710e-b44c-e1363577c926` → `...e137027ad54f` → `...e1387833f31a`

结论: 可直接作主键。时间单调, 对 B-tree 插入友好, 无随机化写放大。

## 2. SQLite 版本与特性实测

`sqlite3.sqlite_version` = **3.53.1**; `sqlite3.threadsafety` = **3** (serialized)。

> ⚠️ **`sqlite3.version` 在 Python 3.14 中已被移除** (`AttributeError`)。
> 版本判断只能用 `sqlite3.sqlite_version` / `sqlite_version_info`。

逐项实际执行结果:

| 特性 | 结果 |
| --- | --- |
| `PRAGMA journal_mode=WAL` | OK, 返回 `wal` |
| `PRAGMA synchronous` | OK, 默认 `2` (FULL), 可置 `NORMAL` (1) |
| UPSERT `ON CONFLICT DO UPDATE` | OK, 覆盖写生效 |
| `RETURNING` (INSERT / DELETE) | OK, 均返回行 |
| json1 (`json_extract` / `json_group_array`) | OK |
| jsonb (`jsonb()`) | OK, 返回二进制 |
| `STRICT` 表 | OK, 类型不符报 `IntegrityError: datatype mismatch` |
| `WITHOUT ROWID` | OK |
| FTS5 (建表 / 插入 / MATCH / highlight) | OK |
| 生成列 `GENERATED ALWAYS AS ... VIRTUAL` | OK |
| `journal_size_limit` / `cache_size` / `mmap_size` / `busy_timeout` / `temp_store` | 全部可写可读 |
| 默认 `page_size` / `auto_vacuum` | 4096 / 0 (NONE) |

编译选项 (46 项, 关键): `ENABLE_FTS5` `ENABLE_FTS3/FTS4` `ENABLE_RTREE`
`ENABLE_MATH_FUNCTIONS` `ENABLE_DBSTAT_VTAB` `ENABLE_GEOPOLY` `ENABLE_PERCENTILE`
`THREADSAFE=1` `MAX_VARIABLE_NUMBER=32766` `MAX_ATTACHED=10`
`DEFAULT_WAL_SYNCHRONOUS=2` `DEFAULT_WAL_AUTOCHECKPOINT=1000`
`MAX_PAGE_SIZE=65536` `MAX_LENGTH=1000000000` `COMPILER=clang-22.1.3` `SYSTEM_MALLOC`

**缺失**: `ENABLE_SESSION` `ENABLE_PREUPDATE_HOOK` `ENABLE_COLUMN_METADATA`
`ENABLE_LOAD_EXTENSION` `ENABLE_STAT4`。无 `ENABLE_SESSION` 只在需要变更集/复制时才有影响。

`MAX_VARIABLE_NUMBER=32766` 的影响: `executemany` 单行绑定不受限; 但手工拼多值
`VALUES (?,?),(?,?)...` 时每行 2 参数, 单条语句上限约 16000 行。

## 3. Python 3.14 的 sqlite3 新语义 (实测)

- **`Connection.autocommit` 存在**, 默认 `-1` 即 `sqlite3.LEGACY_TRANSACTION_CONTROL`。
  - `autocommit=True`: 执行 INSERT 后 `in_transaction` 为 False (无隐式事务)
  - `autocommit=False`: `rollback()` **会连 DDL 一起回滚** —— 实测 rollback 后
    `sqlite_master` 里建的表不存在。**迁移脚本要注意这个新语义**
- `isolation_level` 赋值实测**不触发 DeprecationWarning** (在 `filterwarnings=["error"]` 下安全)
- **`blobopen` 可用**: open / write / read / `len()` / `seek` / `tell` 全正常。
  适合二期大 BLOB (PDF) 的增量流式读写
- `serialize` / `deserialize` / `create_window_function` 均存在

## 4. 性能基线 (实测)

配置: WAL + `synchronous=NORMAL` + `temp_store=MEMORY` + `cache_size=-200MB`,
单条 `executemany` + 单事务提交。

| 场景 | 耗时 | 吞吐 |
| --- | --- | --- |
| 1M 行 INSERT (`id` PK + `k` UNIQUE + `v` TEXT) | 0.73 s | 1,375,151 rows/s |
| 1M 行 `INSERT OR REPLACE` | 1.02 s | 981,657 rows/s |
| 1M 行 UPSERT `ON CONFLICT DO UPDATE` | 0.72 s | 1,396,184 rows/s |
| 1M 行 INSERT 仅 `id` PK, 无 UNIQUE 索引 | 0.40 s | 2,486,325 rows/s |
| 10000 次索引点查 (`WHERE k=?`) | 0.03 s | **3.3 us/query** |
| 20000 次索引点查 (warm) | 0.065 s | 3.25 us/query |
| 10000 次**无索引**点查 (全表扫描) | 243.97 s | **24.4 ms/query** |
| `PRAGMA wal_checkpoint(TRUNCATE)` (1M 行后) | 0.00 s | — |
| `VACUUM` 1M 行 | 0.10 s | — |

同步模式对比 (500k 行): `NORMAL` 0.386 s vs `FULL` 0.370 s —— 本机 NVMe 上几乎无差别,
瓶颈不在 fsync。NORMAL 仍是 WAL 下的合理默认。

存储体积: 1M 行 (`id` PK + `k` 8 字节 + `v` 40 字符) 落盘 **56.8 MiB, 约 59.5 字节/行**,
VACUUM 后不变。

### 结论

- 批量写入**必须显式单事务**; 百万级写入亚秒级, TB 级数据的瓶颈在网络与解析, 不在 SQLite
- 点查 ~3 us vs 无索引 24 ms, **差约 7000 倍** → ID 列必须建索引
- `INSERT OR REPLACE` 比 UPSERT 慢约 40% (`OR REPLACE` 是 DELETE+INSERT, 会级联删子行、
  触发触发器)。需要保留行内其他列时**优先 `ON CONFLICT DO UPDATE`**

## 5. 磁盘布局

| 挂载点 | 设备 | 容量 | 已用 | 可用 | 用途 |
| --- | --- | --- | --- | --- | --- |
| `/` | nvme1n1p2 | 889G | 36G (5%) | **808G** | 项目 + 元数据库 |
| `/mnt/asset` | sdb1 | 3.6T | 1.4T (40%) | **2.1T** | TB 级内容缓存首选 |
| `/mnt/backup` | sda1 | 3.6T | 1.6T (45%) | **1.9T** | 备份盘, 不宜放工作数据 |
| `/tmp` | tmpfs | 32G | — | — | ⚠️ **RAM 盘** |

### 两个陷阱

1. **`/tmp` 是 tmpfs, 占内存**。实测 32G 容量, 曾因调研临时文件涨到 4.0G (即 4G 内存)。
   大文件与临时数据库绝不能放 `/tmp`
2. 项目盘 808G 只适合元数据; **TB 级内容缓存必须落 `/mnt/asset`**。
   `/mnt/backup` 是备份盘, 优先用 `/mnt/asset`

## 6. Schema 依据

### UUID 存 BLOB(16) 而非 TEXT(36)

`uuid.bytes` 是大端网络序, 因此 SQLite 的 memcmp 排序**恰好等于时间排序**,
主键仍对 B-tree 友好, 但每行省 20 字节。到亿级行时是几十 GB 的差别。
读写各需一行 `UUID(bytes=...)` 转换。

### `id_map` 用 `WITHOUT ROWID`

主键 `(scheme, value)` 即查询索引, 无需额外 rowid 表。这是最热的查询路径
(`resolve` 的第一次查表)。

### `holding` 独立成表

「某渠道是否有全文」是一对多关系。二期加 arXiv / bioRxiv / 机构库时只加行不加列。

### 合并的性能模型

合并 = `UPDATE id_map SET work_id=<winner> WHERE work_id=<loser>`。
`id_map_work` 索引在, 每个 work 只有 2~4 行, 单次合并极快。
合并次数相对于总行数是小量 (同一文献的多个 ID 通常在同一次摄取里一起到达)。

### 迁移

用 `PRAGMA user_version` 做版本号。注意 §3 的 `autocommit=False` 会回滚 DDL。
