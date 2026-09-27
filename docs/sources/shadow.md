# 影子图书馆类来源

> 对应模块: 待定。**二期**。
> 项目决策: **渠道选择不纳入版权风险考量** (2026-09-26, 用户决定)。
> 本文按技术参数记录, 供接入与覆盖率评估参考。

## 0. 范围

| 来源 | 性质 |
| --- | --- |
| Anna's Archive | 影子图书馆 / 元集合 (meta-collection), 聚合 Libgen、Sci-Hub、Z-Library、IA、读秀等 |
| Sci-Hub | 论文影子图书馆 |
| Libgen | 图书/论文影子图书馆 |

## 1. Anna's Archive `/datasets` 页面

### 页面提供什么

该页**不直接提供数据文件**, 而是两张清单表 + 交付方式说明。

### 表 A: 文件来源总览 (实测提取, 2026-09-26)

| 来源 | 规模 | AA 镜像/种子覆盖 | 最近更新 |
| --- | --- | --- | --- |
| Sci-Hub [scihub] (经 Libgen.li "scimag") | 239,544,849 文件 / **244.5 TB** | 98.345% / 97.016% | 自 2021 冻结 |
| Libgen.rs [lgrs] | 7,625,988 文件 / 87.5 TB | 99.998% / 99.964% | 2025-06-24 |
| Libgen.li [lgli] (排除 scimag) | 26,518,429 文件 / 384.2 TB | 95.279% / 90.196% | 2026-07-26 |
| Z-Library [zlib] | 30,823,081 文件 / 292.6 TB | 99.511% / 98.467% | 2026-08-21 |
| Z-Library 中文 [zlibzh] | 3,899,726 文件 / 174.0 TB | 89.448% | 2026-08-21 |
| IA 受控数字借阅 [ia] | 13,421,584 文件 / 482.2 TB | 75.515% | 2024-11-05 |
| 读秀/超星 [duxiu] | 6,064,080 文件 / 272.3 TB | 99.832% | 2025-01-27 |
| 上传到 AA [upload] | 20,420,871 文件 / 395.5 TB | 99.819% | 2026-08-27 |
| MagzDB [magzdb] | 649,486 文件 / 17.1 TB | 98.181% | 2024-07-29 |
| Nexus/STC [nexusstc] | 4,805,545 文件 / 76.1 TB | 98.461% | 2024-05-16 |
| HathiTrust [hathi] | 19,336,896 文件 / 8.0 TB | 44.494% | 2025-06-10 |
| **总计 (去重)** | **321,292,607 文件** | 93.945% / 92.535% | — |

主页侧栏镜像容量: AA 直传 374 TB / IA 304 TB / 读秀 314 TB / Libgen.li 214 TB /
Z-Lib 99 TB / Sci-Hub 94 TB / Libgen.rs 88 TB / Hathi 9 TB。

### 表 B: 仅元数据来源 (无全文)

OpenLibrary [ol] (每月 dump)、OCLC/WorldCat (无法批量, AA 自建元数据集)、
Google Books (同上)、"Other metadata scrapes"、"ISBN country information"。

⚠️ 页面侧栏链接 `/datasets/isbn_ranges` 在 `.gd` / `.gl` / `.pk` 三个域名下
**均返回 404**, 该子页当前不可用。

### 统一数据库

**不直接提供**。但因其开源, 可用 `data-imports` 脚本自行生成, 或下载为
ElasticSearch / MariaDB 形式 (走种子 `#aa_derived_mirror_metadata`, 实测 28 个种子)。

### ⭐ 全量种子清单 JSON (最有用的技术入口)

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

分组计数 (实测): `libgen_rs_non_fic` 4533、`libgen_rs_fic` 3146、`r_collection` 2948、
`libgen_li_comics` 2784、`libgen_li_magazines` 1963、`academia_edu` 1889、
`libgen_li_fic` 1399、`libgen_li_non_fic` 1048、`duxiu` 1027、`libgen_li_standarts` 999、
**`scihub` 909**、`ia` 759、`zlib` 536、`upload` 532、`wikilib` 371、`hathitrust` 292、
`aa_magazines` 185、`nexusstc` 77、`other_metadata` 30、`aa_derived_mirror_metadata` 28、
`magzdb` 25、`aa_misc_data` 11、`worldcat` 3、`gbooks` 1

### 交付方式 = BitTorrent (magnet)

torrents 页原文:

> These torrents are **not meant for downloading individual books**.
> They are meant for long-term preservation.

总量 **1.1 PB**, 68% 已至少 4 处副本, 仅 8% 超过 10 处。

### SciDB

`https://annas-archive.gd/scidb` —— AA 自称是 "Sci-Hub 的延续",
提供类 Sci-Hub 界面按 DOI 直接看 PDF。

## 2. Sci-Hub

### API

**无官方公开 API**。站上存在 `/api` 与 `/api.php` 路径 (返回 200 但 body 为空,
受 DDoS-Guard 会话限制)。历史用法是按 DOI 拼 URL 抓页面。

### 域名状况 (实测 2026-09-26)

| 域名 | 状态 |
| --- | --- |
| `sci-hub.ee` | 200 |
| `sci-hub.wf` | 200 |
| `sci-hub.ru` | 先 200 后 403 (DDoS-Guard, 同 IP 频次触发) |
| `sci-hub.st` | 403 |
| `sci-hub.hkvisa.net` | 403 |
| `sci-hub.se` | 0 (连接失败) |

镜像索引: `open-slum.org`

### ⭐ 公开的 ID 列表 torrent

```
https://sci-hub.ru/scimag/
```

实测是一个可读的目录清单, 列出 **876 个 torrent 文件**, 命名规律:

```
sm_00000000-00099999.torrent
sm_00010000-00019999.torrent
...
sm_87500000-87599999.torrent
```

即**按 DOI 号段每 10 万一个分片**。大部分文件 mtime 为 2026-03-23。

另有 DOI 列表数据集 `/datasets/dois-2022-02-12.7z`。

### 覆盖现状

AA 的记录: *"自 2021 年以来 Sci-Hub 已停止获取新文件"*。新增文件散落在
Libgen.li 的 "scimag", 量不足以生成新种子。AA 侧 scihub 组 909 个种子,
合计 **约 94.1 TB**。

## 3. 技术特征对照

| 项 | Anna's Archive | Sci-Hub |
| --- | --- | --- |
| 交付形态 | BitTorrent (magnet), 1.1 PB | BitTorrent (876 个分片) |
| 是否适合按需取单篇 | ❌ torrents 页明说不适合 | ⚠️ 分片按 DOI 号段, 仍需整片下载 |
| 元数据与全文是否分离 | ✅ 分离 (表 A vs 表 B) | ❌ 无独立元数据 |
| 逐篇许可字段 | ❌ 无 | ❌ 无 |
| 公开 API | ❌ | ❌ |
| 机器可读的清单 | ✅ `torrents.json` (25,497 条) | ✅ `/scimag/` 目录清单 (876 条) |
| ID 类型 | 书目级 (ISBN / DOI) | DOI |

## 4. 接入形态 (一期决定: 只建索引)

**交付形态与「按需取单篇」错配**: 两个来源都是「为长期保存设计的 PB 级种子集」,
不是按需取文接口。

### 一期的做法

**只建索引形态的「有无」, 不下载内容**:

1. 拉清单 (`torrents.json` 直接解析; `/scimag/` 目录页解析 HTML 列表)
2. 下载 `.torrent` 小文件 (约 20~200 KB) → 存进 `blob` 表
3. **bencode 解析** → 取出种子内文件列表
4. 从文件路径抽出 DOI → 规范化 → `attach` 到已有 work + 写 `holding`

复用 `holding`, 不建新表:

```
channel='scihub'  landing_url = magnet URI (或 torrent 文件 URL)
has_pdf=1         license_code = NULL (无逐篇许可字段)
```

### ⚠️ 实测结论: 种子内部**没有 DOI** (2026-09-26 补)

上面这段的猜测**已被实测推翻**。三处分片 (`sm_00000000-00099999` /
`sm_40000000-40099999` / `sm_87500000-87599999`) 的内部形态完全一致:

```
info.name  = '00000000'
info.files = 100 条, 形如 libgen.scimag00000000-00000999.zip
```

即**分片内的 100 个文件是 Libgen scimag 的「记录号段」压缩包**, 号是 Libgen 的
内部记录号, **与 DOI 没有算术关系**。

后果: 「从种子文件列表抽 DOI」**不成立**, 只能给出号段覆盖。要拿到 DOI 必须引入
Libgen/AA 侧的 scimag 元数据 (`scihub___dois-2022-02-12.7z`, 500 MB, 需 7z)。
详尽的实测记录见 [../../tasks/phase-2/01-scihub.md](../../tasks/phase-2/01-scihub.md) §7
与 [00-bencode.md](../../tasks/phase-2/00-bencode.md) §7。

另: 分片名实测是 `sm_00000000-00099999` (每个分片 10 万个记录号),
`/scimag/` 回的是 **JSON 清单**而不是 HTML 目录页。

### 与既有 schema 的关系

- 无逐篇许可字段 → `holding.license_code` 留 `NULL`
- `channel` 新增值 `scihub` (Anna's Archive 的 scihub 组同源, 可共用)
- **DOI 是唯一能连到现有 ID 图谱的键** → 影子库的覆盖只能在已有 DOI 的 work 上体现

### 二期可扩展

- AA 的 `aa_derived_mirror_metadata` (28 个种子) 是纯元数据, 体积远小于全文集
- 完整下载种子集 (scihub 组约 94.1 TB) 后本地按 DOI 查
- 这两项都需要 BT 客户端, 与「零依赖」冲突, 留到二期再定

## 5. ⚠️ 7z 的工具链缺口 — **只对 torrent 路线成立**

> ⚠️ **2026-09-27 补**: 本节的前提已被推翻。按 DOI 取单篇**不必走 torrent** ——
> 直接打存储主机 `https://sci.bban.top/pdf/<encoded DOI>.pdf` 即可 (一个 HEAD
> 判断有无)。7z 只是「把 Libgen 记录号映射回 DOI」的手段, 而 torrent 路线既然
> 不需要, 7z 也就不需要。**本节保留作为 torrent 路线的记录**, 不要再据此认为
> 「DOI 拿不到」。详见
> [../../tasks/phase-4/01-scihub-pdf.md](../../tasks/phase-4/01-scihub-pdf.md)。

Sci-Hub 另有 `/datasets/dois-2022-02-12.7z` (纯 DOI 列表)。

**本机实测无解压能力**: 系统无 `7z` / `7za` / `7zr`, Python 无 `py7zr` /
`libarchive` / `rarfile`; 标准库 `lzma` 只能解 raw LZMA 流, **不能解完整 7z 容器**。

三个选择:

| 选择 | 代价 |
| --- | --- |
| 装 `py7zr` | 破坏零依赖 |
| `apt install p7zip-full` | 改系统环境 |
| **跳过这个文件** | 种子文件列表里已有 DOI, 这份列表冗余 |

**建议跳过**。它提供的 DOI 列表与 876 个种子分片的号段信息重叠, 不是独有数据。

## 6. 边界

- 上述页面事实均为**只读观察**所得
- ISBN ranges 等子页 404 是实测结果, 不代表资源永久不可用
- **网站域名与可用性变动频繁** (实测 6 个 Sci-Hub 域名里 2 个可用、3 个 403、
  1 个连不上) → 实现时需做**可用性探测**, 而不是硬编码域名
- 一期**不做 P2P 传输**: 只下 `.torrent` (几十 KB 级), 不下 94 TB 内容
- 不做 `ingest shadow --download`: 那需要 BT 客户端, 与零依赖冲突
