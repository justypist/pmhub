# 一期设计: ID 映射核心

> 依据 [调研文档](README.md) 的实测结论。决策时间 2026-09-26。

## 1. 范围

| 决定 | 值 |
| --- | --- |
| 交付 | ID 映射核心 |
| 数据量 | 子集验证 (10 万 ~ 100 万) |
| 形态 | 核心库 + CLI 薄壳 |
| 全文 | 一期不落字节, 但**索引形态的"有无"要建** |
| 影子库 | **接入** (元数据级, 见 §7) |

### 明确不做

- **不写 S3** —— 一期全是读。连 boto3 都不引 (`services/net.py` 走匿名 HTTPS + 标准库)
- **不下载 OpenAlex 的 659 GB** —— 二期再评估列裁剪方案
- **不申请 S2 key** —— 二期
- **不下载影子库的内容** —— 一期只建索引形态的"有无"。下载 94 TB 种子集是另一回事, 见 §7
- **不引入第三方 BT 客户端** —— 一期只下 `.torrent` 小文件并解析, 不做实际 P2P 传输
- **`services/` 保持零第三方依赖** —— 全部标准库: `sqlite3` / `uuid` / `urllib` /
  `gzip` / `csv` / `json` / `bz2` / `concurrent.futures`

这是个值得守的性质: 取数层只依赖标准库, 部署面最小, 也不会有依赖腐烂。

⚠️ **2026-09-27 更正**: 这条约束现在**只约束 `services/`**。`cli.py` 引入了
`tqdm` (进度条) —— 73 万条的扫描与探测不能没有反馈, 而这件事没有标准库解法
(自己写一个 `\r` 刷新器是重复造轮子)。契约测试
(`tests/services/test_contract.py::test_third_party_dependencies_are_empty`) 仍然
逐个 `services/` 模块断言零第三方依赖, 所以这条性质在它管得着的范围内仍是强制
的。`ingest/` 也不 import `tqdm` —— 它只回吐 `progress` 回调, 画成什么样是 CLI 的
事。

## 2. 模块划分

```
src/pmhub/
  cli.py            # argparse 入口 (唯一允许 print 的模块)
  services/         # 业务无关层: 每站一个, 只负责「取数 + 解析成该站的原生记录」
    net.py          # 匿名 HTTP: 流式下载, 重试退避, 令牌桶, .part 断点
    ids.py          # ID scheme 枚举 + 规范化 + 自动识别 (纯函数)
    europepmc.py    # Europe PMC PMID/PMCID/DOI 映射文件 + REST
    ncbi_ftp.py     # NCBI PMC-ids.csv.gz 与配套清单
    bencode.py      # BitTorrent .torrent 解析 (纯函数, 见 §7)
  core/             # 业务层 (二期起建)
    db.py           # 连接 / PRAGMA / schema / 迁移
    store.py        # attach / merge / resolve / stats
  ingest/           # 业务层 (二期起建): 把原生记录映射成 (scheme, value) 交给 core
```

**分层原则**: `services/*.py` 只负责「这个网站有什么数据, 怎么取, 长什么样」,
**不自己做业务映射** (不碰 work / UUID / SQLite / 合并)。这样解析逻辑可以完全
离线测试 (CI 无网络也能过, 见 [environment.md](environment.md#7-ci-环境))。

⚠️ 本节描述的是**目标形态**, 具体落点与命名以 [../tasks/index.md](../tasks/index.md)
为准 —— 那份文档随实现演进, 这里是设计意图。

## 3. Schema

```sql
CREATE TABLE work (
  id         BLOB PRIMARY KEY,        -- UUIDv7 的 16 字节网络序
  title      TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE id_map (
  scheme     TEXT NOT NULL,           -- pmid | pmcid | doi | mid | arxiv | openalex | s2
  value      TEXT NOT NULL,           -- 规范化后的值
  work_id    BLOB NOT NULL REFERENCES work(id) ON DELETE CASCADE,
  source     TEXT NOT NULL,           -- 哪个摄取器加的 (溯源)
  updated_at TEXT NOT NULL,
  PRIMARY KEY (scheme, value)
) STRICT, WITHOUT ROWID;              -- 主键即查询索引

CREATE INDEX id_map_work ON id_map(work_id);   -- 合并时用

CREATE TABLE work_alias (             -- 合并后旧 UUID 的重定向
  from_id BLOB PRIMARY KEY REFERENCES work(id),
  to_id   BLOB NOT NULL REFERENCES work(id)
) STRICT, WITHOUT ROWID;

CREATE TABLE holding (                -- 可用性: 某渠道是否有全文
  work_id      BLOB NOT NULL REFERENCES work(id) ON DELETE CASCADE,
  channel      TEXT NOT NULL,         -- 一期只有 'pmc'
  license_code TEXT,                  -- 'CC BY' / null / 'TDM' ...
  is_oa        INTEGER NOT NULL DEFAULT 0,
  has_pdf      INTEGER NOT NULL DEFAULT 0,
  has_xml      INTEGER NOT NULL DEFAULT 0,
  has_txt      INTEGER NOT NULL DEFAULT 0,
  landing_url  TEXT,
  updated_at   TEXT NOT NULL,
  PRIMARY KEY (work_id, channel)
) STRICT, WITHOUT ROWID;

CREATE TABLE ingest_run (             -- 水位线与可观测性
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  status TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  watermark TEXT,
  rows_seen INTEGER NOT NULL DEFAULT 0,
  rows_new INTEGER NOT NULL DEFAULT 0,
  rows_linked INTEGER NOT NULL DEFAULT 0,
  merges INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE TABLE blob (                   -- 下载的种子/清单等原始二进制
  name        TEXT PRIMARY KEY,       -- 如 'sm_04220000-04229999.torrent'
  source      TEXT NOT NULL,          -- 'scihub' | 'annas'
  content     BLOB NOT NULL,          -- 小文件直接内联 (种子约 20~200 KB)
  md5         TEXT,
  fetched_at  TEXT NOT NULL
) STRICT, WITHOUT ROWID;
```

### 影子库的落库方式 (§7)

影子库**不建新表**, 复用 `holding`:

```
channel='scihub'  landing_url = magnet URI (或 torrent 文件 URL)
has_pdf=1         license_code 留 NULL (无逐篇许可字段)
```

依据: 「某渠道是否有全文」本来就是 `holding` 的语义, 影子库只是多一个 channel。
DOI 是唯一能连到现有 ID 图谱的键 —— 所以影子库的覆盖**只能在已有 DOI 的 work 上体现**,
这也正是「反查时区分公开库有/公开库无」需要的信息。

种子的原始字节放 `blob` 表 —— 种子文件小 (约 20~200 KB), 876 个 scihub 种子全存进去
也只有几十 MB, 不必落磁盘文件。

### 依据

- **UUID 存 BLOB(16) 而非 TEXT(36)**: `uuid.bytes` 是大端网络序, SQLite 的 memcmp
  排序恰好等于时间排序, 主键仍对 B-tree 友好, 但每行省 20 字节。
  到亿级行是几十 GB 的差别。详见 [storage.md](storage.md#6-schema-依据)
- **`id_map` 用 `WITHOUT ROWID`**: 主键 `(scheme, value)` 即查询索引,
  正是 `resolve` 的第一次查表路径
- **`holding` 独立成表**: 一对多关系; 二期加渠道时只加行不加列
- **`license_code` 必须落库**: PMC S3 上不再只有 CC 内容 (11.8% 是 `null`),
  详见 [sources/pmc-oa.md](sources/pmc-oa.md#7-许可证-逐篇不同-必须落库)

## 4. ID 规范化

| scheme | 规则 |
| --- | --- |
| `doi` | 小写; **剥掉 `https://doi.org/` 与 `doi:` 前缀** |
| `pmcid` | 大写; 剥掉版本后缀 `.N` (版本号进 `holding`) |
| `pmid` | 纯数字 |
| `mid` | 大写 |
| `arxiv` | 小写; 剥掉 `arXiv:` 前缀 |

DOI 前缀剥离是**必须的**: EPMC 文件里 33,608,664 行 DOI 中有 **33,606,854 行是
`https://doi.org/` 形式, 另有 1,777 行是 `http://dx.doi.org/` 形式** —— 两个前缀都要剥。
详见 [ids.md](ids.md#doi-前缀剥离是必须的)。

自动识别有歧义处 (纯数字可能是 `pmid` 也可能是 `s2` corpusId) **不应静默猜测**,
`resolve` 应列出全部候选。详见 [ids.md](ids.md#3-id-自动识别)。

## 5. 合并语义

一次摄取的行可能带来新 ID, 从而把两个已有 work 连起来。经典场景:

```
先有 {A,B}, 再有 {C,D}, 然后出现 (A,C)  → 两份 work 必须合并
```

- 查到多个 work → 合并, **规范 ID 取字典序最小者** (即最早创建的 UUIDv7), 保证确定性
- 实现: `UPDATE id_map SET work_id=<winner> WHERE work_id=<loser>`
  (索引在, 每个 work 只有 2~4 行, 很快), 再写 `work_alias`
- **`resolve` 拿到 UUID 时先走 alias 追到规范 ID** —— 外部缓存的旧 UUID 不会失效

## 6. 摄取器

### `ingest epmc` (一期主干)

源: `https://ftp.ebi.ac.uk/pub/databases/pmc/DOI/PMID_PMCID_DOI.csv.gz`
(342 MiB, 4235 万行)。详见 [sources/epmc.md](sources/epmc.md)。

- 流式 gzip 解压边读边写
- `--limit N` 读够即断开 (实测下 1M 行只需下载约 8 MB)
- 一期必做

### `ingest pmc` (垂直切片)

源: PMC S3 inventory → 逐篇 `metadata/<PMCID>.<ver>.json`。
详见 [sources/pmc-oa.md](sources/pmc-oa.md)。

- 一次拿到 pmid / doi / mid / **license_code** / PDF 是否存在
- 落进 `work` + `id_map` + `holding`
- 是唯一能验证「可下载性」的垂直切片
- 也是唯一能验证 inventory 那些坑的地方 (part 可能 404 → 回退 T-1;
  幻影 `.319` 行 → 必须过滤)

### `ingest shadow` (影子库索引)

源: 见 [sources/shadow.md](sources/shadow.md)。一期**只建索引形态的"有无"**。

两个入口:

| 来源 | 入口 | 形态 |
| --- | --- | --- |
| Sci-Hub | `https://sci-hub.ru/scimag/` | **876 个 `.torrent`** (JSON 清单, 每片 10 万个记录号) |
| Anna's Archive | `https://annas-archive.gd/dyn/torrents.json` | JSON, 25,497 条 (含 `scihub` 组 909 条) |

流程:

1. 拉清单 (两个入口都回 JSON, 不需 HTML 解析)
2. 下载 `.torrent` 小文件 → 存进 `blob` 表 (种子约 20~290 KB, 不落磁盘)
3. **bencode 解析** (`bencode.py`, 纯函数) → 取出种子内的文件列表
4. ⚠️ **种子内部没有 DOI** (实测推翻, 见 [sources/shadow.md](sources/shadow.md)) ——
   取到的是 `libgen.scimag<start>-<end>.zip` 这类 **Libgen 记录号段**。
   所以这一步只能建「号段覆盖」, 落 `holding` (`channel='scihub'`,
   `landing_url` = magnet URI); **DOI ↔ 记录号的映射要另找来源**
5. `torrents.json` 里的 `scihub` 组 (909 条) 提供 magnet link 与容量,
   无需下载种子即可拿到 infohash

### ⚠️ 已验证 (2026-09-26): 种子内部不是 DOI

原计划「先跑 `probe` 探形态」已执行, 结论是**最坏的那种**: 种子内是 Libgen 的
记录号段而非 DOI (证据见 [sources/shadow.md](sources/shadow.md))。

因此 §6 第 4 步的「抽出 DOI」不成立, 一期的价值调整为「号段覆盖 + infohash +
做种元信息」。补 DOI 映射需要 AA 的 `scihub___dois-2022-02-12.7z` (需 7z, 三期再评估)。

### ⚠️ 7z 的工具链缺口

Sci-Hub 另有 `/datasets/dois-2022-02-12.7z` (纯 DOI 列表)。**本机无 7z 解压能力**:
系统无 `7z` / `7za` / `7zr`, Python 无 `py7zr` / `libarchive` / `rarfile`
(标准库 `lzma` 只能解 raw LZMA 流, **不能解完整 7z 容器**)。

三个选择: 装 `py7zr` (破坏零依赖)、调系统 `apt install p7zip-full`、或**跳过这个文件**
(种子文件列表里已有 DOI, 这份列表是冗余的)。**建议跳过**。

### 边界

- 一期**不做 P2P 传输** —— 只下 `.torrent` (几十 KB 级), 不下 94 TB 内容
- 不做 `ingest shadow --download`: 那需要 BT 客户端, 与「零依赖」冲突
- 影子库无逐篇许可 → `license_code` 留 NULL

## 7. CLI

英文字面 (按 CLAUDE.md, UI 文案用英文):

```
pmh resolve <id>        # 任意 ID -> 内部 UUID + 全部已知 ID + 各渠道可用性
                        #   --json  机器可读输出
pmh stats               # work 数 / 各 scheme 覆盖数 / 各 channel 覆盖数 / 合并数
pmh ingest epmc [--limit N]
pmh ingest pmc --from PMCx --to PMCy
pmh ingest shadow [--source scihub|annas] [--probe]   # --probe 只探形态不落库
pmh db init
```

## 8. 测试

全部离线, CI 无网络也能过:

| 目标 | 内容 |
| --- | --- |
| `services/ids.py` | 规范化纯函数, 重点覆盖 DOI URL 剥离 |
| `bencode.py` | 纯函数, 用**手工构造的最小种子字节**测 (不下载真种子) |
| `store.py` | `:memory:` 库, 重点覆盖**三方合并**与 alias 追链 |
| inventory 解析 | fixture, 含幻影 `.319` 行与 404 part |
| 摄取 | 几行的 gz fixture 跑通, 不碰网络 |
| shadow 解析 | torrents.json 与种子文件列表的 fixture |

### 工具链约束

`select = ["ALL"]` / `DTZ` / `S608` / `T201` / `filterwarnings = ["error"]` ——
详见 [environment.md](environment.md#4-工具链)。

## 9. 待决策点

1. **PMC 摄取器要不要留在一期** —— 砍掉后「可下载性」无法验证
2. **UUID 存 BLOB 还是 TEXT** —— 建议 BLOB (理由见 §3)
3. **7z DOI 列表跳不跳过** —— 建议跳过 (理由见 §6)

## 10. 其他约定

- **DB 位置**: **`./data/pmhub.db`** (项目内), 用 `PMHUB_DB` 覆盖。
  `data/` 已在 `.gitignore` 中 —— DB 不是项目产物, 不入库
- **不使用 `.env` 里的 S3 配置**: 一期不写 S3, 那套变量留到二期
- **迁移**: 用 `PRAGMA user_version` 做版本号。注意 Python 3.14 的
  `autocommit=False` 会连 DDL 一起回滚 (见 [storage.md](storage.md#3-python-314-的-sqlite3-新语义-实测))
- **磁盘余量**: 一期索引 (千万行级) 只有 GB 量级, 放 `./data/` 无压力。
  二期落全文才需要 `/mnt/asset` (见 [storage.md](storage.md#5-磁盘布局))

## 11. 实施步骤

> ⚠️ 这是**设计时的原计划**。实际按 [../tasks/](../tasks/index.md) 的阶段划分推进:
> 一期只做 `services/` 层的四个模块 (已全部落地, 见 phase-1 文档的验收标准),
> `core/` 与 `ingest/` 从二期起建。下面的 1/2/8 步属于二期。

```
1. core/db.py + schema (含迁移)              ← 无依赖, 可先做
2. core/store.py + 合并语义测试               ← 架构风险集中在这两步
3. services/net.py (HTTP 重试/节流/断点)      ← 一期 00, 已完成
4. services/europepmc.py + CLI, 拿 100 万行实跑  ← 一期 02, 已完成
5. services/pmc_s3.py + inventory 容错        ← 二期 03
6. services/bencode.py + 种子解析 (纯函数, 用手工构造的字节测)  ← 二期 00
7. ingest/shadow --probe                     ← 先探 DOI 形态, 再写解析 (二期)
8. resolve / stats + README (含 NLM 署名要求) ← 二期
```
