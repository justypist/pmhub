# 06 · BitTorrent 种子解析

> `services/bencode.py` · 状态 **TODO** · 依赖: 无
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
    path: tuple[str, ...]     # 路径分量, 如 ('10.1000', 'abc.pdf')
    length: int

    @property
    def name(self) -> str:
        """完整路径字符串。"""


@dataclass(frozen=True, slots=True)
class Torrent:
    """解析后的种子。"""
    name: str
    info_hash: bytes              # 20 字节 SHA-1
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

- [ ] 四种类型都能解码; 嵌套字典/列表正确
- [ ] **负数**整数正确 (`i-42e`)
- [ ] 空字节串 (`0:`) 与空列表 (`le`) 与空字典 (`de`) 正确
- [ ] 截断的输入抛 `TorrentError` 而不是返回垃圾
- [ ] 深度嵌套的攻击性输入不导致递归爆栈 (设深度上限)
- [ ] 单文件模式与多文件模式都正确处理
- [ ] `info_hash` 用手工构造的种子验证 (预期 SHA-1 可离线算出)
- [ ] `magnet` 输出的 btih 是 40 字符小写十六进制
- [ ] 用**手工构造的最小种子字节**测, **不下载真种子**
- [ ] 无任何 import 来自 `pmhub.*`

## 7. 风险与未知

### DOI 在种子内部的确切形态 — 未知, 且是关键

**这是整个影子库接入的前提**。已知 Sci-Hub 的种子**按 DOI 号段命名**
(`sm_00000000-00009999`), 但种子**内部**的文件路径如何编码 DOI **尚未实测**。

可能是:

| 猜测 | 形态 |
| --- | --- |
| A | `path` 里有 DOI 字符串, 如 `('10.1000', '1.2.pdf')` |
| B | 用 DOI 的数字部分分目录, 如 `('10.1000', '1234', 'abc.pdf')` |
| C | 是哈希/内部 ID, **无法直接得到 DOI** |

**若是 C, 整个方案要改** —— 只能靠号段推断, 精度会大幅下降。

→ 任务 07 的第 8 步就是先跑 `--probe` 探明这一点, **再**写解析逻辑。
本模块只需保证能忠实地把 `path` 取出来, 不预设形态。

### 分片哈希的内存占用

`pieces` 字段在大型种子里可能几十 MB。解析后**只保留 metadata, 丢弃 pieces**,
不要留在内存里。

### 畸形种子的鲁棒性

影子库的种子来源杂, **可能有非标准实现** (键序不排序、缺 `encoding` 字段、
路径含非 UTF-8 字节)。解析要宽容: 缺字段用默认值, 路径解码失败用 `errors="replace"`。

### 路径安全的边界

`path` 分量里可能含 `..` 或绝对路径。本模块**只解析不落盘**, 所以不构成漏洞,
但要在文档里明确: **若二期做实际下载, 必须在写文件前做路径校验**。
