# 07 · Sci-Hub

> `services/scihub.py` · 状态 **DONE** · 依赖: [00 net](../phase-1/00-net.md),
> [01 ids](../phase-1/01-ids.md), [06 bencode](00-bencode.md)
> 一期。**只建索引形态的「有无」, 不下载内容。**
>
> ⚠️ **实现后实测推翻了两处前提**, 见 §7 的两条「实现后的实测更正」:
> 清单是 **JSON 不是 HTML**; 种子内部**没有 DOI** (是 Libgen 记录号段)。

## 1. 目标

提供 Sci-Hub 的取数能力: 那份 **876 个按 DOI 号段分片的 torrent 清单**, 以及
从种子文件列表里抽取 DOI 的能力。

## 2. 范围

### 做

- 解析 `https://sci-hub.ru/scimag/` 的 HTML 目录清单 (876 个 `.torrent` 链接)
- 下载 `.torrent` 小文件 (约 20~200 KB)
- 用 [06 bencode](00-bencode.md) 解析出文件列表, 从中抽 DOI
- 域名可用性探测 (6 个已知域名里实测只有 2 个可用)

### 不做

- **不做 P2P 传输** —— 不下载任何论文内容
- **不下载 94 TB 种子集内容**
- 不实现「按 DOI 取 PDF」的抓取 (那需要 DDoS-Guard 会话, 且是二期的另一回事)
- 不用 `/api` 与 `/api.php` (实测返回 200 但 body 为空, 无文档化接口)

## 3. 接口草案

```python
KNOWN_MIRRORS = (
    "https://sci-hub.ee",
    "https://sci-hub.wf",
    "https://sci-hub.ru",
    "https://sci-hub.st",
    "https://sci-hub.hkvisa.net",
    "https://sci-hub.se",
)


@dataclass(frozen=True, slots=True)
class TorrentRef:
    """清单里的一个种子引用。"""

    filename: str  # 'sm_00000000-00099999.torrent'
    mtime: datetime
    size: int
    start: int  # 文件名给出的记录号段起
    end: int  # ... 止 (闭区间)


@dataclass(frozen=True, slots=True)
class Segment:
    """种子内一个 zip 覆盖的记录号段。"""

    path: str  # 'libgen.scimag00000000-00000999.zip'
    start: int
    end: int
    length: int


@dataclass(frozen=True, slots=True)
class Shard:
    """一个分片解析后的结果。

    ⚠️ 叫 `segments` 而不是 `dois` —— 实测种子内是 Libgen 记录号段, 不是 DOI。
    """

    ref: TorrentRef | None
    info_hash: bytes
    segments: tuple[Segment, ...]


def probe_mirrors(
    http: HttpTransport, *, mirrors: Sequence[str] = KNOWN_MIRRORS
) -> tuple[str, ...]:
    """探测可用镜像 —— 判据是「清单能否解析出分片」, 不是 HTTP 200。"""


def list_torrents(http: HttpTransport, *, base: str | None = None) -> tuple[TorrentRef, ...]:
    """解析 /scimag/ 的 JSON 清单。"""


def fetch_torrent(http: HttpTransport, ref: TorrentRef) -> bytes:
    """下载种子原始字节。"""


def parse_shard(torrent_bytes: bytes, *, ref: TorrentRef | None = None) -> Shard:
    """解析种子, 取出号段覆盖。"""


def iter_shards(
    http: HttpTransport, *, refs: Sequence[TorrentRef] | None = None, limit: int | None = None
) -> Iterator[Shard]:
    """遍历分片 (refs 为 None 时先拉清单)。"""
```

## 4. 源的事实

### ⭐ 清单入口

```
https://sci-hub.ru/scimag/
```

实测返回**一个 JSON 数组** (``Content-Type: application/json``), 876 条:

```json
[ { "name":"sm_00000000-00099999.torrent", "type":"file",
    "mtime":"Mon, 23 Mar 2026 21:04:56 GMT", "size":65097 }, ... ]
```

命名规律 (实测确认):

```
sm_00000000-00099999.torrent
sm_00100000-00199999.torrent
...
sm_87500000-87599999.torrent
```

每个分片覆盖 **10 万个记录号** (实测: `.name` 是 `00000000`, 100 个 zip 各覆盖
1000 个号): 876 个分片 × 10 万 = **8760 万**个记录号位, 末片到 87599999 ——
与「876 个分片」自洽。

⚠️ 原文档首行写成 `sm_00000000-00009999`(少一个 9), 实测是 `sm_00000000-00099999`。

AA 的 scihub 组有 **909** 条 = 这 876 条 (号段 0~87599999) **加 33 条 embargo**
(号段 `sm_87600000-…` 到 `sm_90800000-…`)。**embargo 正好把 Sci-Hub 冻结后
新增的那一段圈出来了** —— 见 [08 §4](02-annas-archive.md)。

大部分文件 mtime 为 2026-03-23。

### 域名状况 (实测 2026-09-26)

| 域名 | 状态 |
| --- | --- |
| `sci-hub.ru` | **JSON 清单** ✅ |
| `sci-hub.st` | **JSON 清单** ✅ |
| `sci-hub.ee` | 200 但是「如何找 DOI」的 HTML 说明页 ❌ |
| `sci-hub.wf` | 200 但是 HTML 说明页 ❌ |
| `sci-hub.hkvisa.net` | 403 |
| `sci-hub.se` | 0 (连接失败) |

⚠️ **HTTP 200 不代表镜像可用** —— 两个域名回的是说明页。所以
`probe_mirrors` 的判据是「**清单能否解析出分片**」, 不是状态码。

镜像索引: `open-slum.org`

### 覆盖现状

AA 的记录: *"自 2021 年以来 Sci-Hub 已停止获取新文件"*。AA 侧 scihub 组 909 个种子,
合计 **约 94.1 TB**。

### 另有 7z DOI 列表

`/datasets/dois-2022-02-12.7z` (500 MB, AA 侧也有同名的
`scihub___dois-2022-02-12.7z.torrent`)。**本机无 7z 解压能力** (无 `7z`/`7za`/`7zr`,
无 `py7zr`/`libarchive`/`rarfile`, 标准库 `lzma` 解不了完整 7z 容器)。

⚠️ **原文档写「种子文件列表里已有 DOI, 这份冗余」是错的** —— 实测种子内部没有 DOI
(见 §7)。这份 7z **恰恰是唯一能把记录号映射回 DOI 的东西**。
但它需要先解决解压能力 (见 [调研文档 §5](../../docs/sources/shadow.md#5--7z-的工具链缺口)),
**二期暂不接入**。

出处: [../docs/sources/shadow.md](../../docs/sources/shadow.md)

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO, 域名探测
- [06 bencode](00-bencode.md) —— 种子解析

⚠️ **不依赖 [01 ids](../phase-1/01-ids.md)** —— 原文档预期「在 service 内归一号段」,
但实测号段是 Libgen 记录号而非 DOI, 没有可归一的 `Ident`。模块因此不 import `ids`。

### 归一放在哪一层

原设计是「`parse_shard` 抽原始 DOI, 归一到 `Ident` 放在 `ingest/`」。
实测后问题消失: **service 产出的是号段 (:class:`Segment`), 号段到 DOI 的映射
要么靠 Libgen scimag 元数据, 要么靠 AA 的 7z —— 两者都不在二期范围内**。
所以这一层留给 `ingest/`, 一期只交付号段覆盖。

## 6. 验收标准

- [x] `list_torrents` 从 **JSON** fixture 解析出全部条目, 文件名规律正确
- [x] `probe_mirrors` 对不可用域名不抛异常, 返回**清单可解析**的可用列表
- [x] `parse_shard` 从手工构造的种子 fixture 里正确抽出**号段**
- [x] **下载的种子只存内存, 不落磁盘文件** (本模块只返回 `bytes`)
- [x] 全部测试离线: JSON fixture + 手工构造的种子字节
- [x] 不 import `pmhub.*` 中除 `services.net` / `services.bencode` 外的任何模块
- [x] ruff / ty / pytest 全绿, 覆盖率 100%

## 7. 风险与未知

### ⚠️ 实现后的实测更正 1: 清单是 JSON, 不是 HTML

原文档说 `/scimag/` 是「可读的目录清单」并要求用 `html.parser` 解析。
实测 `Content-Type: application/json`, 体是 876 条 `{name, type, mtime, size}` ——
**`json.loads` 就够, 不需要 HTML 解析器**。用 `html.parser` 反而会解析失败。

顺带修正: 原文档首行的分片名少写一个 9 (`sm_00000000-00009999`),
实测是 `sm_00000000-00099999` —— 每个分片 10 万个记录号。

### ⚠️ 实现后的实测更正 2: 种子内部**没有 DOI**

见 [06 bencode §7](00-bencode.md) 的同名小节。三处分片实测形态一致:
100 个文件全是 `libgen.scimag<start>-<end>.zip`, 号是 **Libgen scimag 记录号**。

**后果**: 任务文档 §3 里的 `DoiShard.dois` / `iter_doi_shards` /
`TorrentRef.doi_range` 这三个命名**名不副实**, 已改名:

| 原设计 | 实现 | 理由 |
| --- | --- | --- |
| `DoiShard.dois: tuple[str, ...]` | `Shard.segments: tuple[Segment, ...]` | 产出的是号段不是 DOI |
| `TorrentRef.doi_range` | `TorrentRef.index_range` | 同上 |
| `iter_doi_shards` | `iter_shards` | 同上 |

**`--probe` 这一步已在实现前跑完, 结论是猜测 C**, 所以解析逻辑按「只取号段」
写, 不再有 DOI 抽取。DOI ↔ 记录号的映射是 `ingest/` 的待决问题。

### ⚠️ 抓到一个真 bug: 单文件模式的 name 也是 `name.utf-8`

用真实种子核对 infohash 时发现: 同一份种子在 `bencode.parse_torrent` 里
`info.name` 与 `info.name.utf-8` 都存在且不同 (`'bad'` / `'good'` 的合成样本),
而单文件模式的路径取的是 `name` —— **多文件模式优先 `path.utf-8`, 单文件模式
却只看 `name`, 两者不一致**。已统一走 `_name_of()`, 优先 `name.utf-8`。

### DDoS-Guard 的会话要求

实测 `sci-hub.ru` 先 200 后 403 —— **同 IP 高频会触发封禁**。
下载 876 个种子时如果并发过高会踩到。**必须低速 + 长退避**。
已落进端点策略: `max_in_flight=1` + `rate=0.5` (理由写在 `net.py`:
**低速是反爬, 不是配额**)。「被封了如何恢复」的策略是 `probe_mirrors` +
可配置的域名列表。

### HTML 解析无标准库支持 (风险已消除)

原担心需要 HTML 解析器且不能引 `beautifulsoup4`。实测清单是 JSON, **该风险不存在**。

### 域名硬编码的时效性

6 个域名里实测只有 2 个回 JSON 清单 (`.ru` / `.st`), 另两个回 HTML 说明页,
还有两个连不上 / 403。**域名列表要可配置** (`probe_mirrors(mirrors=...)`),
并把 `open-slum.org` 的镜像索引作为发现渠道。

### ⚠️ 号段命名与真实 DOI 的对应关系 — **已实测, 结论是「无对应」**

原问题: 「`sm_00000000-00099999` 对应什么 DOI 号段?」
实测答案: **文件名里的号段是 Libgen scimag 的记录号, 与 DOI 没有任何算术关系**;
种子内部的文件名用同一套号 (每 999 一条的记录号区间)。

→ 用号段做粗粒度推断这条路**不成立**。要拿到 DOI 必须引入 Libgen/AA 侧的
scimag 元数据 (`dois-2022-02-12.7z`, 500 MB, 需 7z)。
**二期的价值定位因此调整为**: 提供「某号段在哪个种子里、种子多大、有多少做种者」
这一层可用性信息, 以及 infohash (可用于去重与后续 P2P 取数)。
