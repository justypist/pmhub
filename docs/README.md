# pmhub 调研文档

> 采集于 2026-09-26。除标注 `[文档]` 者引自官方文档外, 均为实测结果 (curl / Python 实际执行)。
> 未复核的推断一律标注 `[推测]`。

## 文档 → 模块 映射

> ⚠️ 本目录是**调研文档**, 记录的是写代码之前实测到的事实与当时的设计意图。
> 实际落点与命名以 [../tasks/](../tasks/index.md) 为准。

| 文档 | 对应模块 | 内容 |
| --- | --- | --- |
| [design.md](design.md) | — | 一期设计 (schema / 模块 / 合并语义 / 步骤) |
| [ids.md](ids.md) | `services/ids.py` | ID 体系, 规范化规则, 交叉映射来源对照 |
| [storage.md](storage.md) | `core/db.py` / `core/store.py` | SQLite 实测能力, 性能基线, 存储策略, schema 依据 |
| [fetch.md](fetch.md) | `services/net.py` | 各源限流额度, HTTP 行为, 重试与断点 |
| [sources/](sources/README.md) | `services/*.py` | 逐个数据源的形态, 入口, 抓取方式 |
| [environment.md](environment.md) | — | 本机运行时与工具链核对 |

## 关键结论

1. **PMC OA 的 S3 结构在 2026-08 被彻底重构**。旧的 `oa_package/` `oa_comm/`
   `oa_noncomm/` `author_manuscript/` 前缀、`oa_file_list.csv`、`*.baseline.*.tar.gz`
   打包文件**全部已删除** (实测 KeyCount=0 与 404)。网上绝大多数教程与第三方代码已失效。
   新结构是按文章版本扁平的 `PMC<id>.<version>/` + `metadata/` 前缀, 清单改用 S3 Inventory。
   详见 [sources/pmc-oa.md](sources/pmc-oa.md)。

2. **ID 映射单份性价比最高的是 Europe PMC 的 `PMID_PMCID_DOI.csv.gz`**:
   342 MiB 换 4235 万行, PMID/PMCID/DOI 三列齐全, 匿名可下, 每月更新。
   任何其他单文件都做不到。详见 [sources/epmc.md](sources/epmc.md)。

3. **OpenAlex 的 `ids` 字段里没有 PMCID, 也没有 arXiv ID**。`has_pmcid` 恒为 0,
   `ids.arxiv` 不是合法 filter。这两个 ID 只能从 `locations[].id` 的
   `pmh:oai:pubmedcentral.nih.gov:<n>` / `pmh:oai:arXiv.org:<id>` 形式解析, 覆盖率不保证。
   **PMCID 必须以 Europe PMC 文件为准**, OpenAlex 只作补充。
   详见 [sources/openalex.md](sources/openalex.md)。

4. **Crossref 记录不含 PMID/PMCID**, 对 ID 映射只贡献 DOI ↔ 出版商/类型/ISSN。
   详见 [sources/crossref.md](sources/crossref.md)。

5. **标准库够用, 一期零第三方依赖**。`uuid.uuid7()` 已在 Python 3.14 标准库;
   SQLite 3.53.1 的 WAL / UPSERT / `RETURNING` / json1 / jsonb / `STRICT` /
   `WITHOUT ROWID` / FTS5 / `blobopen` 全部可用。详见 [storage.md](storage.md)。

6. **`/tmp` 是 tmpfs (32G, 占内存)**。大文件绝不能落 `/tmp`。
   项目盘 `/` 剩 808G 只够元数据, TB 级内容要落 `/mnt/asset` (剩 2.1T)。
   详见 [storage.md](storage.md)。

7. **PMC OA 的 S3 上不再只有 CC 内容**。新架构取消了旧的 `oa_other` 隔离,
   实测 `license_code` 分布为 `CC BY` 52.6% / `null` 11.8% / `TDM` 11.0% /
   各 NC 变体 22.9%。逐篇许可必须落库。详见 [sources/pmc-oa.md](sources/pmc-oa.md)。

8. **项目决策: 渠道选择不纳入版权风险考量** (2026-09-26, 用户决定)。
   **影子图书馆类来源 (Anna's Archive / Sci-Hub) 一期接入**, 形态是**只建索引的「有无」**:
   拉 torrent 清单 + 解析种子内的 DOI, 不下载 94 TB 内容。详见
   [sources/shadow.md](sources/shadow.md)。
