# 00 · 共享传输层

> `services/net.py` · 状态 **DONE** · 依赖: 无
> 这是唯一允许做网络 IO 的模块, 其余 service 全部通过它取数。

## 1. 目标

给所有 service 提供统一的 HTTP 取数能力: **匿名 GET、流式下载、限流、重试退避、
断点续传、错误归一**。

不提供任何站点知识 —— 它不知道 PMC 是什么。

## 2. 范围

### 做

- 匿名 HTTPS GET (无签名、无凭据)
- 流式下载到 `.part` 文件 + 原子 rename
- Range 断点续传
- **并发控制** (`max_in_flight`) —— 批量下载的主控制
- **令牌桶限流** (`rate`) —— 仅对有配额的 API
- **持久化日配额** (`daily_budget`) —— 放 `data/`, 重启不重置
- 指数退避重试
- 统一的错误类型
- 可注入 (测试时替换掉, 不打真网络)

### 不做

- 不做 S3 签名 (PMC 是匿名公开 bucket, 一期不需要)
- 不做 P2P / BitTorrent 传输
- 不做 HTTP 服务端
- 不引入第三方 HTTP 库 (`urllib.request` 够用)

## 3. 接口草案

```python
@dataclass(frozen=True, slots=True)
class Endpoint:
    """一个抓取目标的策略。

    键控单位是**命名端点**而不是 host —— 同一个 host 上不同路径的经济性完全不同
    (ftp.ebi.ac.uk 上一个 1.83 GB 的 tar 要拉满带宽, 而它若还有 API 就要限速),
    用 host 做键无法区分。
    """

    name: str  # 如 'epmc-bulk' / 'pmc-object'
    base_url: str
    max_in_flight: int  # 并发上限 —— 批量/逐篇下载的主控制
    rate: float | None = None  # 每秒请求上限 —— 仅对有限速的 API 设
    burst: int = 1
    daily_budget: int | None = None  # 硬配额, 超了会失败而不只是变慢
    retries: int = 5
    backoff_base: float = 0.5
    timeout: float = 30.0
    headers: Mapping[str, str] = field(default_factory=dict)


class HttpClient:
    """匿名 HTTP 客户端。按命名端点应用对应策略。"""

    def __init__(self, endpoints: Mapping[str, Endpoint]) -> None: ...

    def get_bytes(self, url: str, *, endpoint: str) -> bytes:
        """取小对象到内存。"""

    def get_json(self, url: str, *, endpoint: str) -> Any:
        """取 JSON。"""

    def stream_to(self, url: str, dest: Path, *, endpoint: str, resume: bool = True) -> Path:
        """流式下载到文件。断点续传, 完成后原子 rename。"""

    def stream_lines(self, url: str, *, endpoint: str, limit: int | None = None) -> Iterator[str]:
        """流式按行读 (不落盘)。limit 行后即断开连接。"""

    def head(self, url: str, *, endpoint: str) -> HeadInfo:
        """探测对象是否存在与大小。"""

    def map(self, endpoint: str, fn: Callable[[str], T], urls: Iterable[str]) -> Iterator[T]:
        """按端点的并发上限并行处理一批 URL。"""
```

### 预置端点

一期只需这几个。**注意绝大多数 `rate=None`** —— 理由见下面的分工说明。

```python
FTP_EBI = "https://ftp.ebi.ac.uk"
FTP_NCBI = "https://ftp.ncbi.nlm.nih.gov"
EPMC_REST = "https://www.ebi.ac.uk/europepmc/webservices/rest"

ENDPOINTS: Mapping[str, Endpoint] = {
    # 单文件 / 批量下载: 只受并发与带宽限制
    "epmc-bulk": Endpoint("epmc-bulk", FTP_EBI, max_in_flight=4, timeout=120.0),
    "ncbi-bulk": Endpoint("ncbi-bulk", FTP_NCBI, max_in_flight=4, timeout=120.0),
    # 分页 API: 需要限速
    "epmc-api": Endpoint("epmc-api", EPMC_REST, max_in_flight=2, rate=2.0),
}
```

⚠️ **`epmc-api` 的 host 是 `www.ebi.ac.uk`, 不是 `ftp.ebi.ac.uk`**。
实测 `https://ftp.ebi.ac.uk/europepmc/webservices/rest/search` 返回 **404**,
只有 `www.ebi.ac.uk` 那台提供 REST。两者不可互推。

⚠️ **端点按「经济性」分, 不按 host 或路径分**。NCBI 的三个文件
(`/pub/pmc/PMC-ids.csv.gz` 与 `/pubmed/*.gz`) 都在同一台机器上、都是「下几个大文件」,
所以共用一个 `ncbi-bulk`, 不因为它们路径不同就拆成两个端点。

二期/三期按需在各自的 service 里追加, 或集中到这里 (取决于是否跨 service 共用):

| 端点 | 参数要点 | 出处 |
| --- | --- | --- |
| `pmc-object` | `max_in_flight=100`, `rate=None` —— 935 万个对象靠并发 | [二期 03](../phase-2/03-pmc-s3.md) |
| `pmc-inventory` | `max_in_flight=4`, `rate=None` | [二期 03](../phase-2/03-pmc-s3.md) |
| `scihub` | `max_in_flight=1`, `rate=0.5` —— **反爬, 不是配额** | [二期 01](../phase-2/01-scihub.md) |
| `annas-list` | `max_in_flight=2`, `rate=None` | [二期 02](../phase-2/02-annas-archive.md) |
| `openalex-api` | `rate=100.0`, `daily_budget=10_000` | [二期 04](../phase-2/04-openalex.md) |
| `unpaywall-api` | `rate=5.0`, `daily_budget=100_000` | [二期 05](../phase-2/05-unpaywall.md) |
| `ncbi-api` | `rate=3.0` | [三期 00](../phase-3/00-ncbi-eutils.md) |
| `doaj` | `rate=2.0` | [三期 07](../phase-3/07-doaj.md) |
| `core` | ⚠️ **5 次/10 秒是滑动窗口**, 令牌桶表达不了, 需加窗口参数 | [三期 04](../phase-3/04-core.md) |

### 两个旋钮的分工 (关键设计点)

这是本模块**唯一容易设计错的地方**。

| 场景 | 主控制 | `rate` |
| --- | --- | --- |
| 下几个大文件 (EPMC 342 MB / NCBI 243 MB) | `max_in_flight` | `None` |
| 1274 个 XML 块 / 1334 个 baseline 分片 | `max_in_flight` | `None` |
| **935 万个 metadata JSON** | `max_in_flight` (=100) | `None` |
| 876 个种子文件 | `max_in_flight` | ⚠️ 有 (反爬) |
| 分页 API (EPMC REST / OpenAlex / Unpaywall) | `rate` | ✅ |
| 硬配额 API (Unpaywall 10 万/日) | `daily_budget` | ✅ |

**绝大多数源是「下几个大文件」, 限速完全无关。** 只有分页 API 才需要 `rate`。

⚠️ **PMC S3 的逐篇路径要的是高并发, 不是限速**: 实测单个小对象约 0.81 秒
(含 TLS 握手), 935 万个对象在单并发下需 **87 天**, 100 并发约 21 小时。
一个 3 rps 的策略会让它跑 108 天 —— **限速器在这里是错的工具**。

⚠️ **`daily_budget` 是硬配额而非礼貌措施**: 超了会**直接失败**而不是变慢。
所以它必须是**持久化的日计数器** (放 `data/`, 一个小文件即可), 进程重启不能重置。

⚠️ **限速只在少数 API 上是硬约束**, 且超了会直接失败:

| API | 配额 | 性质 |
| --- | --- | --- |
| Unpaywall | 100,000/天 | 硬配额 |
| OpenAlex | 匿名 $0.10/天, key $1/天 | 硬预算 |
| CORE | 5 次/10 秒 | **滑动窗口** (令牌桶表达不了) |
| DOAJ | 2 rps | 硬限流 |
| S2 | 1 rps (带 key) | 硬限流 |
| Europe PMC REST | 突发 503 | 软限流, 需退避 |

⚠️ **Sci-Hub 的低速是反爬, 不是配额**: 实测 `sci-hub.ru` 同 IP 频次触发后
先 200 后 403 (DDoS-Guard)。限速在这里的目的是**不被封**。

### 500 的处理 (实测补充)

`500` 归入**不可重试**的错误, 且**响应体随异常带出**。理由是实测发现
Europe PMC 用 500 表达「该篇不在 OA 集」这一**确定性**结果 —— 重试 5 次只是白等
十几秒。语义判断交给 service (见 [02 europepmc](02-europepmc.md#7-风险与未知))。

`502 / 504` 等网关抖动仍是 `TransientError`, 照常退避重试。

### `stream_lines` 是关键

EPMC 那份 342 MiB 文件, 只要前 100 万行时**不应该下完整个文件**。
实测下 1M 行只需下载约 8 MB。这个语义必须做对, 否则 100 万行的子集验证
会变成下载全量。

## 4. 错误类型

```python
class FetchError(Exception): ...


class NotFound(FetchError): ...  # 404 / NoSuchKey


class RateLimited(FetchError): ...  # 429 / 503


class TransientError(FetchError): ...  # 超时 / 连接重置 / 空 body


class QuotaExceeded(FetchError): ...  # daily_budget 用尽, 硬失败
```

`TransientError` 单独列出是必要的 —— 见 §7 的已知服务端不稳定。

调用方 (service) 决定哪些错误可以忽略、哪些必须冒泡。
**service 不吞异常, 也不返回 `None` 表示失败** (见[服务契约](../index.md#34-错误))。

## 5. 事实依据

### 限速的真实定位

限速只服务**分页 API 这条支线**, 不服务**批量下索引这条主线**。
主线要的是并发与带宽。详见 §3 的两旋钮分工。

| 需求 | 实测事实 | 出处 |
| --- | --- | --- |
| 限流额度 | 各站差异大: PMC OAI 3 rps, DOAJ 2 rps, CORE 5 次/10 秒, OpenAlex 100 rps, Europe PMC 突发 503 | [fetch.md §1](../../docs/fetch.md#1-限流额度汇总) |
| 断点续传 | S3 支持 Range (实测 206); EBI/NCBI FTP 支持 Range | [fetch.md §5](../../docs/fetch.md#5-断点续传) |
| 请求身份 | Europe PMC 需 `tool` + `email`; Unpaywall 必须真实邮箱; Crossref `mailto=` 提速; OpenAlex `mailto=` 进 polite pool | [fetch.md §6](../../docs/fetch.md#6-请求身份) |
| 反爬 | `europepmc.org` 全站 Cloudflare 403, 必须走 `ftp.ebi.ac.uk` | [fetch.md §2](../../docs/fetch.md#2-反爬与网关状况-实测) |

## 6. 验收标准

- [x] `max_in_flight` 并发上限生效 (本地 socket 服务端记录同时在飞数)
- [x] `rate` 令牌桶实测不超速 (可用本地 socket 服务端计数验证)
- [x] `daily_budget` **跨进程重启不重置** (写 `data/` 计数器后新建客户端验证)
- [x] `daily_budget` 超限时抛 `QuotaExceeded`, **不是静默变慢**
- [x] `stream_to` 中断后重跑能续上, 且最终文件 MD5 与源一致
- [x] `stream_lines(limit=N)` 在读到 N 行后**立即**断开, 不读余下内容
      (用本地服务端记录已发送字节数验证)
- [x] 429 / 503 触发退避, 退避次数与间隔符合策略
- [x] `HttpClient` 可被替换成假实现, 上层 service 的测试不打网络
- [x] ruff / ty / pytest 全绿

### 实现后的实测补充

- 实测 `stream_lines` 提前断开的**下载量收益** (真打 EBI):
  `iter_id_mappings(limit=1_000_000)` 只下载 **3.01 MB** 就产出 100 万行
  (任务文档原估 8 MB, 实测更小), 耗时 3.4 s。
- `stream_lines` 返回的是**未解压的原始字节按行切分** —— `net.py` 保持不懂格式,
  需要 gzip 的 service 自己套 `gzip.GzipFile` (见
  [02 europepmc](02-europepmc.md) 的实现)。§7 的悬而未决项就此关闭。
- `open_stream` 是给 service 组合 `gzip` / `csv` 用的原始字节流入口。

## 7. 风险与未知

### `stream_lines` 提前断开的行为

HTTP/1.1 下提前关闭连接, 服务端可能记日志或返回异常。需实测确认
EBI FTP 与 NCBI FTP 对提前断开的容忍度。若不容忍, 退路是拉取 Range 的前 N 字节
再本地解压 —— 但 gzip 流式解压到一半停止是合法的, 所以这条退路可行。

**实现后实测**: 两家都容忍。EPMC 主干文件 100 万行只下 3.01 MB, PMC-ids
100 万行只下 12.98 MB, 均无异常; 服务端 socket 层照常关闭。**此风险已关闭**。

### 空 body 的处理

`api.biorxiv.org/details/...` 实测**多次返回 HTTP 200 但 body 为空**
(medRxiv 正常)。这是任务 14 的专属问题, 但错误类型要在这里定义好:
**空 body 必须归为 `TransientError` 而不是「无数据」**。

出处: [fetch.md §7](../../docs/fetch.md#7-已知服务端不稳定)

**实现后的补充**: 除 HTTP 层的空 body 外, **gzip 流提前结束**也算空 body ——
空响应体经 `gzip.GzipFile` 解压后 `csv.reader` 直接返回 `None` 表头,
不报错。两个 CSV service 因此在读到 `None` 表头时显式抛 `TransientError`,
而不是静默产出 0 行。

### HTTP/2 vs HTTP/1.1

实测 S3 与 EBI 都通 HTTP/2。`urllib.request` 只支持 HTTP/1.1。
一期不追求极致吞吐 (16 并发实测已撞本机出口瓶颈 25 MB/s), 所以
**HTTP/1.1 够用**, 但要在文档里记下这个上限。

出处: [fetch.md §3](../../docs/fetch.md#吞吐实测)
