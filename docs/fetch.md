# 抓取层: 限流与 HTTP 行为

> 对应模块: `services/net.py`。含各源实测额度、反爬状况、重试与断点要求。

## 1. 限流额度汇总

| 源 | 限额 | 性质 | 依据 |
| --- | --- | --- | --- |
| PMC OAI-PMH | **3 req/s** | 官方明写 | `[文档]` |
| PMC S3 (HTTPS) | 未见限流 | — | 实测 16 并发无异常 |
| Europe PMC REST | **无公开数字**, 突发会 **503** | 实测 | 建议 ≤ 2~3 rps |
| NCBI ID Converter | 无 key 分层, 30 并发实测全 200 | 实测 | 无官方数字 |
| PubMed E-utilities | 无 key 3 req/s `[推测]` | `[文档]` | 未实测 |
| OpenAlex API | **100 req/s** 上限; 匿名日额度 $0.10, 免费 key $1/天 | `[文档]` | ≈ 1 万请求/天 (带 key) |
| Unpaywall API | **100,000 calls/day** | `[文档]` | 需真实邮箱 |
| DOAJ API | **2 req/s** | `[文档]` | 允许突发, 最多 5 个排队 |
| CORE API | **1 batch 或 5 单请求 / 10 秒** | `[文档]` | 免注册可用 |
| Crossref API | 匿名 `5/1s` 并发 1; 带 `mailto=` `10/1s` 并发 3 | 实测响应头 | 池 `public-single` / `polite-single` |
| S2 API | 匿名全局共享 1000 req/s (极拥堵); 免费 key **1 RPS** | `[文档]` | 匿名实测多次 429 |
| arXiv OAI-PMH | 未见明写, 单页 1300 条 | 实测 | — |

**共同做法**: 令牌桶 + 指数退避, 限额写进配置而非硬编码。触发 429/503 时必须退避,
不要重试穿透。

## 2. 反爬与网关状况 (实测)

| 站点 | 状况 | 对策 |
| --- | --- | --- |
| `europepmc.org` (主站) | **Cloudflare 全站 403 + JS challenge** | 打 `ftp.ebi.ac.uk` 与 `www.ebi.ac.uk/europepmc/webservices` |
| `biorxiv.org` (主站) | 429 / 403 (Cloudflare) | 用 `api.biorxiv.org`; TDM 页需经 Wayback |
| `scielo.br` | bunny-shield / Cloudflare, 带 `?format=xml` 也 403 | 元数据走 articlemeta API |
| `jstage.jst.go.jp` | 条款明确禁止机械批量下载 | 只取元数据 |
| `sciencedirect` 类 | — | 不在范围内 |

## 3. PMC S3 的 HTTPS 行为 (实测)

**三个等价入口** (全部实测可用, 匿名无签名):

```
https://pmc-oa-opendata.s3.amazonaws.com/<key>          # 官方 README 用这个
https://pmc-oa-opendata.s3.us-east-1.amazonaws.com/
https://s3.amazonaws.com/pmc-oa-opendata/
```

- 非 requester-pays, 无需 AWS 账号, 无下载费与请求费
  (NLM 参与 AWS Open Data Sponsorship Program)
- `Server: AmazonS3`, 未发现 CloudFront
- **Range 请求支持** (实测 206), 适合断点续传
- ⚠️ **前缀是伪目录**: `PMC12345678.1/` 是 key prefix 不是对象, 直接 GET 返回
  NoSuchKey。列举必须用
  `?list-type=2&prefix=...&delimiter=/`
- 匿名 `?location` 与 `?policy` 返回 `AccessDenied` (正常)

### 吞吐实测

| 并发 | 聚合吞吐 |
| --- | --- |
| 1 流 | 11.3 MB/s |
| 4 流 | ~23 MB/s |
| 16 流 | **25.1 MB/s** |

4 → 16 并发只从 23 涨到 25 MB/s, **瓶颈在本机出口链路, 不在 S3**。
单个小对象 (XML 223 KB) 约 0.81 s (含 TLS 握手)。
提到 100~200 并发 + 更宽带宽可能压到 1~3 天完成全量。

## 4. S3 Inventory 的抓取要求

- 入口: `inventory-reports/pmc-oa-opendata/metadata/<YYYY-MM-DDTHH-MMZ>/manifest.json`
- **part 数会变** (实测 5 个 → 15 个), 必须按 manifest 动态读
- ⚠️ **manifest 里的 part 可能已 404**: 实测 2026-09-22 那份列了
  `data/028c36b5-...csv.gz` (80 MB) 但该对象 NoSuchKey。S3 Inventory 边生成边交付,
  最新一天的 manifest 可能引用未落盘或其后消失的分片
  → **拉清单必须先 HEAD 每个 part, 失败要重试或退回前一天**
- ⚠️ **必须校验行数与 manifest 声明一致**
- 只保留 **30 天** → 需每日落地保存

## 5. 断点续传

四个下载量大的目标 (EPMC 342 MiB / OpenAlex 659 GB / S2 45 GB / PubMed 72 GB)
都必须支持断点。S3 支持 Range, EBI FTP 与 NCBI FTP 支持 Range。

约定: 下载到 `<target>.part`, 完成后原子 rename。重试时用 `Range: bytes=<已下载>-`。
校验用源侧提供的 MD5 (PMC metadata JSON 的 `?md5=`, Inventory 的 ETag, tar manifest 的 md5sum)。

## 6. 请求身份

- Europe PMC / PMC: 需带 `tool` 与 `email` 参数 (缺失仅 warning, 但生产应补)
- Unpaywall: **必须真实邮箱** (假邮箱 → 422 `Please use your own email address`)
- OpenAlex: `mailto=` 进 polite pool
- Crossref: `mailto=` 从 5/s 提到 10/s
- PubMed FTP: README 要求用有效邮箱作 FTP password `[文档]`
- S2: 下载链接需 API key (免费申请)

## 7. 已知服务端不稳定

- `api.biorxiv.org/details/...` 实测多次返回 **HTTP 200 但 body 为空** (medRxiv 正常)。
  需容错: 空 body 视为可重试失败, 不要当成「无数据」
- Europe PMC REST 突发会 503, 之后自行恢复

## 8. Unpaywall 的一个坑

记录里的 `updated` 字段实测是字面值 `"deprecated"` (Crossref/数据源迁移遗留),
**不能用来做变更检测**。
