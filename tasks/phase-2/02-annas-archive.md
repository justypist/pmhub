# 08 · Anna's Archive

> `services/annas.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md),
> [01 ids](../phase-1/01-ids.md), [06 bencode](00-bencode.md)
> 一期。**只建索引形态的「有无」, 不下载内容。**

## 1. 目标

提供 Anna's Archive 的取数能力: **全量种子清单 JSON** (25,497 条) 与其中的
**scihub 组** (909 条 magnet)。

## 2. 范围

### 做

- 解析 `torrents.json` (25,497 条, 含 magnet / btih / 容量 / 做种数)
- 按 `group_name` 过滤 (重点关注 `scihub`, 也保留其他组)
- 构造 magnet URI, 提取 infohash
- 从 **种子的文件列表** 里抽 DOI (与 [07 scihub](01-scihub.md) 同思路)

### 不做

- **不做 P2P 传输**
- **不下载 1.1 PB 种子集内容**
- 不导入 AA 的 ElasticSearch / MariaDB 形式数据库 (走种子, 体积过大)
- 不抓 `isbn_ranges` (实测三个域名下均 404, 当前不可用)

## 3. 接口草案

```python
TORRENTS_JSON = "https://annas-archive.gd/dyn/torrents.json"


@dataclass(frozen=True, slots=True)
class TorrentEntry:
    """torrents.json 的一条。"""
    url: str
    group_name: str
    btih: str
    magnet_link: str
    torrent_size: int
    num_files: int
    data_size: int
    seeders: int
    leechers: int
    aa_currently_seeding: bool
    obsolete: bool
    embargo: bool


@dataclass(frozen=True, slots=True)
class GroupStats:
    """按 group_name 聚合的统计。"""
    group_name: str
    count: int
    total_data_size: int
    total_torrent_size: int


def fetch_torrents_json(http: HttpClient) -> bytes:
    """取全量清单 (25,497 条)。"""


def parse_torrents(data: bytes) -> tuple[TorrentEntry, ...]:
    """解析清单。"""


def group_stats(entries: Sequence[TorrentEntry]) -> tuple[GroupStats, ...]:
    """按组聚合统计。"""


def filter_group(
    entries: Sequence[TorrentEntry], group: str
) -> tuple[TorrentEntry, ...]:
    """按 group_name 过滤。"""


def iter_group_dois(
    http: HttpClient, entries: Sequence[TorrentEntry], *, limit: int | None = None
) -> Iterator[tuple[TorrentEntry, str]]:
    """下载种子并抽取 DOI。产出 (条目, 原始 DOI) 对。"""
```

## 4. 源的事实

### ⭐ 清单入口

```
https://annas-archive.gd/dyn/torrents.json
```

实测可下载, **25,497 条**, 每条含:

```json
{"url": "...", "group_name": "...", "btih": "...", "magnet_link": "...",
 "torrent_size": ..., "num_files": ..., "data_size": ...,
 "seeders": ..., "leechers": ..., "aa_currently_seeding": ...,
 "obsolete": ..., "embargo": ...}
```

### 分组计数 (实测)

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
| `gbooks` | 1 |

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
| 入口 | `sci-hub.ru/scimag/` HTML 目录 | `annas-archive.gd/dyn/torrents.json` |
| 清单 | 876 个 `.torrent` 链接 | 25,497 条 (含 magnet, 无需下种子即可拿到 infohash) |
| 覆盖 | Sci-Hub 自身 | Sci-Hub + Libgen + Z-Library + 读秀 + IA 等 |
| 更新 | 冻结 (2021 后无新增) | scihub 组同样冻结; 其他组较新 |

**AA 的 scihub 组 (909 条) 是 Sci-Hub 的超集视角** —— 含 magnet link, 无需下载种子
就能拿到 infohash。但 **DOI 仍需从种子文件列表里抽**, 所以仍需下载种子。

建议: 两者**各自独立实现**, 在 `ingest/` 层去重 (同一个 infohash 只落一次)。

## 6. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO
- [01 ids](../phase-1/01-ids.md) —— DOI 归一 (`doi_range` 与号段比较时需要)
- [06 bencode](00-bencode.md) —— 种子解析

## 7. 验收标准

- [ ] `parse_torrents` 从 JSON fixture 解析出全部字段, 类型正确
- [ ] `group_stats` 的分组计数与实测数字吻合 (24 个组, 合计 25,497)
- [ ] `filter_group(entries, "scihub")` 返回 909 条
- [ ] `iter_group_dois` 从种子 fixture 正确抽 DOI
- [ ] 无网络测试, 用 JSON fixture + 手工构造的种子字节
- [ ] 不 import `pmhub.*` 中除 `services.net` / `services.ids` / `services.bencode`
      外的任何模块

## 8. 风险与未知

### ⚠️ DOI 在种子内部的确切形态 — 未实测

与 [任务 07](01-scihub.md) 的同名小节 同一问题,
同一前提。先探明再写。

### 域名时效性

实测用的 `.gd` 域名。文档提到 `.gl` / `.pk` 也存在。
**URL 要可配置**, 并做可用性探测。

### 是否值得接非 scihub 组

`scihub` 组外的 24,588 条是图书 / 漫画 / 杂志为主, 与「文献 ID 图谱」关系弱
(多数没有 DOI)。

**建议一期只接 `scihub` 组**, 其余组**只统计不解析** (统计信息对覆盖率分析有用,
但下载 2 万多个种子、解析 384 TB 图书的文件列表, 性价比极低)。

这个是**设计建议, 需确认**。

### `obsolete` 与 `embargo` 标志

清单里有这两个布尔位。语义未明 (是否表示种子已废弃 / 有访问限制?)。
**实现时先统计取值分布**, 再决定是否过滤。

### 元数据种子的价值

`aa_derived_mirror_metadata` (28 条) 是**纯元数据**, 体积远小于全文集。
它可能提供书目级的 ID 映射 (ISBN 为主, 可能含 DOI)。
**值得单独评估** —— 但要先看内容形态, 且需要 BT 客户端才能下载, 与零依赖冲突。
