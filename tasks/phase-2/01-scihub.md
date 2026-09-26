# 07 · Sci-Hub

> `services/scihub.py` · 状态 **TODO** · 依赖: [00 net](../phase-1/00-net.md),
> [01 ids](../phase-1/01-ids.md), [06 bencode](00-bencode.md)
> 一期。**只建索引形态的「有无」, 不下载内容。**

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
    filename: str              # 'sm_00000000-00009999.torrent'
    url: str
    doi_range: tuple[str, str]  # 从文件名解析出的 DOI 号段


@dataclass(frozen=True, slots=True)
class DoiShard:
    """一个分片解析后的结果。"""
    ref: TorrentRef
    info_hash: bytes
    dois: tuple[str, ...]      # 抽取出的 DOI (原始形态, 未归一)


def probe_mirrors(http: HttpClient) -> tuple[str, ...]:
    """探测可用镜像, 返回可用的 base URL。"""


def list_torrents(http: HttpClient, base: str) -> tuple[TorrentRef, ...]:
    """解析 /scimag/ 目录清单。"""


def fetch_torrent(http: HttpClient, ref: TorrentRef) -> bytes:
    """下载种子原始字节。"""


def parse_shard(torrent_bytes: bytes) -> DoiShard:
    """解析种子, 抽取 DOI。"""


def iter_doi_shards(
    http: HttpClient, base: str, *, limit: int | None = None
) -> Iterator[DoiShard]:
    """遍历全部分片。"""
```

## 4. 源的事实

### ⭐ 清单入口

```
https://sci-hub.ru/scimag/
```

实测是一个**可读的目录清单**, 列出 **876 个 torrent 文件**, 命名规律:

```
sm_00000000-00009999.torrent
sm_00010000-00019999.torrent
...
sm_87500000-87599999.torrent
```

即**按 DOI 号段每 10 万一个分片**。大部分文件 mtime 为 2026-03-23。

### 域名状况 (实测 2026-09-26)

| 域名 | 状态 |
| --- | --- |
| `sci-hub.ee` | 200 ✅ |
| `sci-hub.wf` | 200 ✅ |
| `sci-hub.ru` | 先 200 后 403 (DDoS-Guard, 同 IP 频次触发) |
| `sci-hub.st` | 403 |
| `sci-hub.hkvisa.net` | 403 |
| `sci-hub.se` | 0 (连接失败) |

镜像索引: `open-slum.org`

### 覆盖现状

AA 的记录: *"自 2021 年以来 Sci-Hub 已停止获取新文件"*。AA 侧 scihub 组 909 个种子,
合计 **约 94.1 TB**。

### 另有 7z DOI 列表

`/datasets/dois-2022-02-12.7z`。**本机无 7z 解压能力** (无 `7z`/`7za`/`7zr`,
无 `py7zr`/`libarchive`/`rarfile`, 标准库 `lzma` 解不了完整 7z 容器)。
**建议跳过** —— 种子文件列表里已有 DOI, 这份冗余。

出处: [../docs/sources/shadow.md](../../docs/sources/shadow.md)

## 5. 依赖

- [00 net](../phase-1/00-net.md) —— 网络 IO, 域名探测
- [01 ids](../phase-1/01-ids.md) —— DOI 归一 (在 `ingest/` 侧调用亦可, 见下)
- [06 bencode](00-bencode.md) —— 种子解析

### 归一放在哪一层

`parse_shard` 抽出的是**原始 DOI 字符串**。归一到 `Ident` 可以放在:

| 方案 | 优点 |
| --- | --- |
| service 内归一 | 调用方简单 |
| `ingest/` 侧归一 | service 更纯粹, 与[契约](../index.md#32-接口形态)一致 |

**推荐后者** —— 与任务 03/04 保持一致 (返回原生字段, 归一交给 ingest)。
但 `doi_range` 的解析需要归一才能正确比较号段, 这一处例外。

## 6. 验收标准

- [ ] `list_torrents` 从 HTML fixture 解析出 876 条, 文件名规律正确
- [ ] `probe_mirrors` 对不可用域名不抛异常, 返回可用列表
- [ ] `parse_shard` 从手工构造的种子 fixture 里正确抽出 DOI
- [ ] **下载的种子只存进内存或 `blob` 表, 不落磁盘文件**
- [ ] 全部测试离线: HTML fixture + 手工构造的种子字节
- [ ] 不 import `pmhub.*` 中除 `services.net` / `services.ids` / `services.bencode`
      外的任何模块

## 7. 风险与未知

### ⚠️ DOI 在种子内部的确切形态 — 未实测, 决定方案成立与否

见 [06 bencode §7](00-bencode.md) 的「DOI 在种子内部的确切形态」。
若种子内部用的是内部 ID 而非 DOI, **本方案作废**, 只能靠号段推断。

→ **实施顺序: 先跑 `probe` 确认, 再写 `parse_shard`**。

### DDoS-Guard 的会话要求

实测 `sci-hub.ru` 先 200 后 403 —— **同 IP 高频会触发封禁**。
下载 876 个种子时如果并发过高会踩到。**必须低速 + 长退避**, 且要有
「被封了如何恢复」的策略 (换域名 / 等冷却)。

### HTML 解析无标准库支持

标准库无 HTML 解析器 (`html.parser` 是低层但可用)。876 个链接的目录页
**用正则或 `html.parser` 子类**都可以, 但**不能引入 `beautifulsoup4`** (零依赖约束)。

建议用 `html.parser.HTMLParser` 子类 —— 比正则稳, 且是标准库。

### 域名硬编码的时效性

6 个域名里实测只有 2 个可用, 且 `sci-hub.ru` 出现了「先 200 后 403」的时变行为。
**域名列表要可配置**, 并把 `open-slum.org` 的镜像索引作为发现渠道。

### 号段命名与真实 DOI 的对应关系

`sm_00000000-00009999` 对应的 DOI 号段究竟是什么形态?
是 DOI 的 `10.xxxx/yyyy` 全部数字位, 还是只取某一段? **需用真实种子验证**。
这决定 `doi_range` 的实现, 也决定能否用号段做粗粒度推断。
