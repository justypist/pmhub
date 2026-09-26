# 08 · Anna's Archive

> `services/annas.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md),
> [06 bencode](00-bencode.md)
> 一期。**只建索引形态的「有无」, 不下载内容。**
>
> ⚠️ **实现后实测推翻了两处前提**, 见 §8:
> 清单实测是 **20 个字段** (不是 12 个); 种子内部**没有 DOI** (是 Libgen 记录号段)。

## 1. 目标

提供 Anna's Archive 的取数能力: **全量种子清单 JSON** (25,497 条) 与其中的
**scihub 组** (909 条 magnet)。

## 2. 范围

### 做

- 解析 `torrents.json` (25,497 条, 含 magnet / btih / 容量 / 做种数)
- 按 `group_name` 过滤 (重点关注 `scihub`, 也保留其他组)
- 提取 infohash 与 magnet URI
- 从 **种子的文件列表** 里抽**号段** (与 [07 scihub](01-scihub.md) 同思路, 共用解析)

### 不做

- **不做 P2P 传输**
- **不下载 1.1 PB 种子集内容**
- 不导入 AA 的 ElasticSearch / MariaDB 形式数据库 (走种子, 体积过大)
- 不抓 `isbn_ranges` (实测三个域名下均 404, 当前不可用)

## 3. 接口草案

```python
LISTING_PATH = "/dyn/torrents.json"
LISTING_ENDPOINT = "annas-list"
TORRENT_ENDPOINT = "annas-torrent"


@dataclass(frozen=True, slots=True)
class TorrentEntry:
    """torrents.json 的一条 (实测 20 个字段, 全部保留)."""

    url: str
    top_level_group_name: str
    group_name: str
    display_name: str
    added_to_torrents_list_at: str
    is_metadata: bool
    btih: str
    magnet_link: str
    torrent_size: int
    num_files: int
    data_size: int
    aa_currently_seeding: bool
    obsolete: bool
    embargo: bool
    seeders: int
    leechers: int
    completed: int
    stats_scraped_at: str
    partially_broken: bool
    random: str


@dataclass(frozen=True, slots=True)
class GroupStats:
    """按 group_name 聚合的统计."""

    group_name: str
    count: int
    total_data_size: int
    total_torrent_size: int
    total_num_files: int
    seeders: int


def fetch_listing(http: HttpTransport) -> bytes:
    """取全量清单 (约 20 MB)."""


def parse_listing(data: bytes) -> tuple[TorrentEntry, ...]:
    """解析清单."""


def group_stats(entries: Sequence[TorrentEntry]) -> tuple[GroupStats, ...]:
    """按组聚合统计 (组名升序, 结果确定)."""


def filter_group(entries: Sequence[TorrentEntry], group: str) -> tuple[TorrentEntry, ...]:
    """按 group_name 过滤."""


def reference_entries(entries: Sequence[TorrentEntry]) -> tuple[TorrentEntry, ...]:
    """一期关注的组 (实测只有 scihub 与文献 ID 图谱对得上)."""


def fetch_torrent(http: HttpTransport, entry: TorrentEntry) -> bytes:
    """下载种子字节 (用清单里的绝对 URL)."""


def parse_torrent_bytes(data: bytes, *, entry: TorrentEntry | None = None) -> scihub.Shard:
    """解析种子号段 —— 与 [07](01-scihub.md) 共用一份实现."""


def iter_group_shards(
    http: HttpTransport, entries: Sequence[TorrentEntry], *, limit: int | None = None
) -> Iterator[tuple[TorrentEntry, scihub.Shard]]:
    """下载种子并解析, 产出 (条目, 分片) 对."""
```

## 4. 源的事实

### ⭐ 清单入口

```
https://annas-archive.gd/dyn/torrents.json
```

实测可下载 (20.5 MB, 25,497 条), 每条实测有 **20 个字段**:

```json
{"url": "https://annas-archive.gd/dyn/small_file/torrents/external/scihub/sm_00000000-00099999.torrent",
 "top_level_group_name": "external", "group_name": "scihub",
 "display_name": "sm_00000000-00099999.torrent", "added_to_torrents_list_at": "2023-12-21",
 "is_metadata": false, "btih": "99663320037082381eab3876cd981c6941c2a656",
 "magnet_link": "magnet:?xt=urn:btih:...&dn=sm_00000000-00099999.torrent&tr=udp://...",
 "torrent_size": 65097, "num_files": 100, "data_size": 42781286875,
 "aa_currently_seeding": false, "obsolete": false, "embargo": false,
 "seeders": 21, "leechers": 1, "completed": 48,
 "stats_scraped_at": "2026-09-26T13:26:53", "partially_broken": false, "random": "..."}
```

⚠️ 原文档只列了 12 个**必填**字段; 实测还有 `top_level_group_name` /
`display_name` / `added_to_torrents_list_at` / `is_metadata` / `completed` /
`stats_scraped_at` / `partially_broken` / `random` 八个。

### 分组计数 (实测)

实测 **25 个组** (原文档 24 个, 漏了 `libgen_li_fiction_rus` 2 条):

| group_name | 条数 |
| --- | --- |
| `libgen_rs_non_fic` | 4,533 |
| `libgen_rs_fic` | 3,146 |
| `r_collection` | 2,948 |
| `libgen_li_comics` | 2,784 |
| `libgen_li_magazines` | 1,963 |
| `academia_edu` | 1,889 |
| `libgen_li_fic` | 1,399 |
| `libgen_li_non_fic` | 1,048 |
| `duxiu` | 1,027 |
| `libgen_li_standarts` | 999 |
| **`scihub`** | **909** ⭐ |
| `ia` | 759 |
| `zlib` | 536 |
| `upload` | 532 |
| `wikilib` | 371 |
| `hathitrust` | 292 |
| `aa_magazines` | 185 |
| `nexusstc` | 77 |
| `other_metadata` | 30 |
| `aa_derived_mirror_metadata` | 28 |
| `magzdb` | 25 |
| `aa_misc_data` | 11 |
| `worldcat` | 3 |
| `libgen_li_fiction_rus` | 2 |
| `gbooks` | 1 |

`scihub` 组的 909 条里: `obsolete` 全为 `false`, `embargo` **33 条为 `true`**,
`partially_broken` 1 条为 `true`, `top_level_group_name` 全为 `external`。

⚠️ **更正**: 33 条 embargo 的号段是 `sm_87600000-…` ~ `sm_90800000-…`,
而 Sci-Hub 自己的清单 (876 条) 只到 `sm_87500000-87599999` —— 也就是说
**embargo 标记的正好是 AA 比 Sci-Hub 多出来的那一段** (Sci-Hub 冻结后新增)。
它**不是「种子不可用」**, 而是「这部分只在 AA 上有」。一期**不过滤**, 只如实记录。

### 文件来源总览 (scihub 组)

| 来源 | 规模 | 最近更新 |
| --- | --- | --- |
| Sci-Hub [scihub] | 239,544,849 文件 / **244.5 TB** | 自 2021 冻结 |
| 总计 (去重) | 321,292,607 文件 | — |

### 交付方式

torrents 页原文:

> These torrents are **not meant for downloading individual books**.
> They are meant for long-term preservation.

总量 **1.1 PB**, 68% 已至少 4 处副本, 仅 8% 超过 10 处。

完整事实见 [../docs/sources/shadow.md](../../docs/sources/shadow.md)。

## 5. 与任务 07 的关系

两个 service **同源不同入口**:

| | [07 scihub](01-scihub.md) | 08 annas |
| --- | --- | --- |
| 入口 | `sci-hub.ru/scimag/` **JSON 清单** | `annas-archive.gd/dyn/torrents.json` |
| 清单 | 876 个 `.torrent` 文件名 + mtime + size | 25,497 条 (含 magnet, 无需下种子即可拿到 infohash) |
| 覆盖 | Sci-Hub 自身 (号段 0 ~ 8759 万) | Sci-Hub + Libgen + Z-Library + 读秀 + IA 等 |
| 更新 | 冻结 (2021 后无新增) | scihub 组同样冻结; 其他组较新 |

**AA 的 scihub 组 (909 条) 是 Sci-Hub 的超集视角** —— 含 magnet link, 无需下载种子
就能拿到 infohash; 范围也更宽 (到 90899999, 多出的 33 条正是 embargo 那些)。
但**种子内部仍是 Libgen 记录号段, 没有 DOI**, 所以仍需下载种子才能拿到号段。

实测同一分片在两边**字节完全相同** (`sm_00000000-00099999.torrent` 的 btih
在两边都是 `99663320037082381eab3876cd981c6941c2a656`, 都是 65097 字节) ——
所以 `annas.py` 直接复用了 `scihub.parse_shard`, 不重复实现解析。

建议: 两者**各自独立实现**, 在 `ingest/` 层去重 (同一个 infohash 只落一次)。

## 6. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO
- [06 bencode](00-bencode.md) —— 种子解析
- [07 scihub](01-scihub.md) —— **复用 `parse_shard`** (契约允许的白名单内)

⚠️ **不依赖 [01 ids](../phase-1/01-ids.md)** —— 与 [07](01-scihub.md) 同理:
产出是号段, 不是可归一的 DOI。

## 7. 验收标准

- [x] `parse_listing` 从 JSON fixture 解析出全部字段, 类型正确
- [x] `group_stats` 的分组计数与实测数字吻合 (组数 / 合计与 fixture 一致)
- [x] `filter_group(entries, "scihub")` 只留 scihub 组
- [x] `iter_group_shards` 从种子 fixture 正确取号段
- [x] 无网络测试, 用 JSON fixture + 手工构造的种子字节
- [x] 不 import `pmhub.*` 中除 `services.net` / `services.bencode` /
      `services.scihub` 外的任何模块
- [x] ruff / ty / pytest 全绿, 覆盖率 100%

## 8. 风险与未知

### ⚠️ 实现后的实测更正 1: 字段是 20 个, 不是 12 个

见 §4 的 JSON 样例。`display_name` 比 `url` 更好用作「种子的名字」;
`completed` / `stats_scraped_at` 让可用性判断多两个维度。

### ⚠️ 实现后的实测更正 2: 种子内部**没有 DOI**

与 [07 scihub §7](01-scihub.md) 同一个实测结论 (两边字节相同, 已逐字比对)。
所以原 §3 里的 `iter_group_dois` 改名 `iter_group_shards`, 产出
`(TorrentEntry, scihub.Shard)`。**DOI ↔ 记录号的映射不存在于种子里**,
需要 AA 的 `scihub___dois-2022-02-12.7z` (500 MB, 需 7z, 本机无解压能力)。

### 域名时效性

实测用的 `.gd` 域名 (25,497 条一次拉全, 20.5 MB), 文档提到 `.gl` / `.pk` 也存在。
**URL 走端点 base**, 所以换域名只改 `net.py` 里的 `ANNAS` 常量。

### 是否值得接非 scihub 组 — **已定: 不接**

`scihub` 组外的 24,588 条是图书 / 漫画 / 杂志为主, 与「文献 ID 图谱」关系弱。
`reference_entries()` 只放行 `scihub`, 其余组**只统计不解析**
(统计信息对覆盖率分析有用, 但下载 2 万多个种子、解析 384 TB 图书的文件列表,
性价比极低)。

### `obsolete` 与 `embargo` 标志 — **已定: 不过滤**

实测 scihub 组: `obsolete` 全 false; `embargo` **33 条 true**;
`partially_broken` 1 条 true。

**语义已基本明确**: 33 条 embargo **只对应 AA 独有、Sci-Hub 清单里没有的号段**
(`sm_87600000-…` 起) —— 它是「这一段只在 AA 上」的标记, 不是「种子坏了」。
→ **一期不过滤**, 如实记录; 是否优先走 AA 还是 Sci-Hub 由 `ingest/` 决定。

### 元数据种子的价值

`aa_derived_mirror_metadata` (28 条) 是纯元数据, 体积远小于全文集。
`other_metadata` 组里实测有一条 **`scihub___dois-2022-02-12.7z.torrent`** ——
这正是能补上「记录号 → DOI」映射的那份东西 (500 MB), 但需要 7z 解压能力。
**这是三期值得单独评估的一项**, 与零依赖冲突, 二期不做。
