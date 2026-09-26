# 06 · BitTorrent 种子解析

> `services/bencode.py` · 状态 **DONE** · 依赖: 无
> 纯函数模块, 无 IO。任务 07 与 08 共用。

## 1. 目标

解析 BitTorrent 种子文件 (bencode 格式), 取出**文件列表**, 供上层从中抽取 DOI。

## 2. 范围

### 做

- bencode 解码 (整数 / 字节串 / 列表 / 字典)
- 从 `.torrent` 的 `info.files` 或 `info.name` 取出文件路径列表
- 计算 info 段的 SHA-1 (得到 infohash, 即 magnet 的 btih)

### 不做

- **不做 P2P 传输** —— 不实现 peer 协议、不做 DHT、不下载内容
- 不写磁盘
- 不依赖第三方 BT 库 (`libtorrent` 等)

## 3. 接口草案

```python
@dataclass(frozen=True, slots=True)
class TorrentFile:
    """种子内的一个文件。"""

    path: tuple[str, ...]  # 路径分量, 如 ('10.1000', 'abc.pdf')
    length: int

    @property
    def name(self) -> str:
        """完整路径字符串。"""


@dataclass(frozen=True, slots=True)
class Torrent:
    """解析后的种子。"""

    name: str
    info_hash: bytes  # 20 字节 SHA-1
    files: tuple[TorrentFile, ...]
    total_size: int

    @property
    def magnet(self) -> str:
        """构造 magnet URI。"""

    @property
    def btih(self) -> str:
        """40 字符十六进制 infohash。"""


def decode(data: bytes) -> BencodeValue:
    """bencode 解码, 返回基本类型 (bytes / int / list / dict)。"""


def parse_torrent(data: bytes) -> Torrent:
    """解析种子。畸形数据抛 TorrentError。"""


def is_bencode_prefix(data: bytes) -> bool:
    """快速判断字节流是否像 bencode (用于探测)。"""
```

### 关于 `decode` 的返回类型

标准库无 bencode 类型。返回 `bytes | int | list | dict` 的联合类型,
但**对外只暴露 `parse_torrent`** —— 原始解码结果不外泄, 避免类型模糊。

## 4. 格式说明

bencode 只有四种类型:

```
整数    i42e
字节串  4:spam
列表    l4:spami42ee
字典    d3:bar4:spam3:fooi42ee
```

字典的键必须是字节串且**按字典序排序** (规范要求, 但解析时不应依赖)。

种子的关键结构:

```
info
├── name          单文件时的文件名, 或多文件时的目录名
├── length        单文件模式: 文件大小
├── files         多文件模式: [{length, path: [...]}, ...]
├── piece length
└── pieces        分片哈希 (可能很大, 解析后可丢弃)
```

`info_hash` = SHA-1(原始 `info` 字典的 bencode 字节, 含键与值的完整编码)。
**必须保留 info 段的原始字节**才能算对, 不能重新编码 (那可能改变键序)。

## 5. 依赖

无。**纯标准库** (`hashlib` / `urllib.parse` 用于 magnet 构造)。

## 6. 验收标准

- [x] 四种类型都能解码; 嵌套字典/列表正确
- [x] **负数**整数正确 (`i-42e`)
- [x] 空字节串 (`0:`) 与空列表 (`le`) 与空字典 (`de`) 正确
- [x] 截断的输入抛 `TorrentError` 而不是返回垃圾
- [x] 深度嵌套的攻击性输入不导致递归爆栈 (设深度上限)
- [x] 单文件模式与多文件模式都正确处理
- [x] `info_hash` 用手工构造的种子验证 (预期 SHA-1 可离线算出)
- [x] `magnet` 输出的 btih 是 40 字符小写十六进制
- [x] 用**手工构造的最小种子字节**测, **不下载真种子**
- [x] 无任何 import 来自 `pmhub.*`

## 7. 风险与未知

### ⚠️ DOI 在种子内部的确切形态 — **已实测, 是 C**

**实测 2026-09-26**, 三处分片 (`sm_00000000-00099999` /
`sm_40000000-40099999` / `sm_87500000-87599999`) 的内部形态完全一致:

```
info.name  = '00000000'
info.files = 100 条, 形如 libgen.scimag00000000-00000999.zip
```

即**分片内的 100 个文件是 Libgen scimag 的「记录号段」压缩包**, 号是 Libgen 的
内部记录号, **不是 DOI 的数字部分** —— 命中 §7 表格里的猜测 **C**。

**后果** (已写进 [任务 07](01-scihub.md) 与 [08](02-annas-archive.md)):

- 「从种子文件列表抽 DOI」**不成立**, 只能给出**号段覆盖**
- DOI ↔ 记录号的映射需要 Libgen 侧的 scimag 元数据; AA 有
  `scihub___dois-2022-02-12.7z` (500 MB), 但**本机无 7z 解压能力** (见
  [调研文档 §5](../../docs/sources/shadow.md))
- infohash 是本模块唯一能离线验证的产物 —— 已用真实种子确认
  `sm_00000000-00099999.torrent` 的 btih = `99663320037082381eab3876cd981c6941c2a656`,
  与 AA 清单里的 `btih` 一致

本模块因此只保证「忠实地把 `path` 取出来」, **不预设形态、不做号段解释**
(解释在 [任务 07](01-scihub.md) 的 `_segment`)。手工构造的字节覆盖四种类型,
真实种子的形态只用于回归断言 (不需要网络)。

### 分片哈希的内存占用

`pieces` 字段在大型种子里可能几十 MB。解析后**只保留 metadata, 丢弃 pieces**,
不要留在内存里。→ **已实现**: `_SKIP_KEYS` 让解码器跳过 `pieces` 的值,
实测 1 MB 的 `pieces` 不进结果集 (有测试覆盖)。

### 畸形种子的鲁棒性

影子库的种子来源杂, **可能有非标准实现** (键序不排序、缺 `encoding` 字段、
路径含非 UTF-8 字节)。解析要宽容: 缺字段用默认值, 路径解码失败用 `errors="replace"`。
→ **已实现**: 键序非标准可解 (真实种子的 `announce` 排在 `info` 前, 而规范要求
排序); `path.utf-8` 优先于 `path`; 非 UTF-8 字节用 `errors="replace"`。

### 路径安全的边界

`path` 分量里可能含 `..` 或绝对路径。本模块**只解析不落盘**, 所以不构成漏洞,
但要在文档里明确: **若二期做实际下载, 必须在写文件前做路径校验**。
→ 有测试固定这个行为 (`..` 与 `/etc/passwd` 照原样保留, 不做净化)。

### 实现后的实测补充

- **infohash 必须用原始切片算**: 真实种子的 `info` 段里键序与规范不同, 重新编码
  会得到不同的哈希。实现走 `_info_span` 做一次纯结构扫描取 `[start, end)`,
  最后以 `decode` 校验过的同一份字节为准。
- `bencode.decode` 只暴露基本类型; **`parse_torrent` 是对外唯一入口**
  (任务文档 §3 的「原始解码结果不外泄」)。
