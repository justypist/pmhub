# 01 · Sci-Hub PDF 取数

> `services/scihub_pdf.py` + `net.py` 微调 · 状态 **DONE** · 依赖:
> [一-00 net](../phase-1/00-net.md), [一-01 ids](../phase-1/01-ids.md)
> 四期。**这是整条链路的判据层, 风险最高, 优先做。**

## 1. 目标

给定 DOI, 回答「Sci-Hub 的存储主机上有没有这篇的 PDF」, 并把它下到本地文件。

⚠️ 这是前三期完全没覆盖的路线。二期做的是「torrent 分片号段覆盖」那套 ——
**与本案无关**, 不要复用 `services/scihub.py` 的任何逻辑。

## 2. 范围

### 做

- 直接打**存储主机** `https://sci.bban.top/pdf/<path>.pdf`, 不经过镜像页面
- `exists(doi)` —— HEAD 探测, 返回大小
- `fetch(doi, dest)` —— 下载到文件, 带魔数校验
- **大小写变体梯子** —— 大小写敏感, 见 §4
- 镜像发现 (可选): 从 `sci-hub.ren` 文章页抽 `<embed>` 的真实存储主机

### 不做

- **不解析 sci-hub 镜像页面上的文章页作为主路径** —— 它 92% 的时间回验证码页
  (§4), 只在「直接打存储主机失败」时才值得试
- 不做 torrent / 不做 94 TB 种子集 / 不碰二期那套
- 不做验证码求解 (主路径不需要)
- 不落库, 不写 `core/`

## 3. 接口草案

```python
DEFAULT_STORAGE_HOST = "https://sci.bban.top"        # 实测唯一稳定的存储主机
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 ... Chrome/131.0.0.0 Safari/537.36"
STORAGE_ENDPOINT = "scihub-pdf"

@dataclass(frozen=True, slots=True)
class PdfRef:
    """一次命中的结果."""

    doi: str          # 原始大小写, 即实际命中的那一个
    url: str
    size: int         # Content-Length
    variant: int      # 命中的是梯子第几级 (0 = 原样)


def pdf_path(doi: str) -> str:
    """DOI -> 存储主机上的路径 (含双重编码). <prefix>/<double-encoded suffix>"""

def doi_variants(doi: str) -> tuple[str, ...]:
    """大小写梯子: 原样 -> 全小写 -> 全大写, 去重保序."""

def probe(http: HttpTransport, doi: str, *, host: str = DEFAULT_STORAGE_HOST) -> PdfRef | None:
    """HEAD 探测; 不存在返回 None, 存在返回 PdfRef."""

def fetch(
    http: HttpTransport, ref: PdfRef, dest: Path, *, host: str = DEFAULT_STORAGE_HOST
) -> Path:
    """下载到 dest, 校验以 %PDF- 开头; 魔数不对则删除并抛 NotAPdf."""

def fetch_by_doi(
    http: HttpTransport, doi: str, dest: Path, *, host: str = DEFAULT_STORAGE_HOST
) -> PdfRef | None:
    """一遍遍历的入口: GET 试原样那一级, 落空才 HEAD 补另外两级."""
```

⚠️ 原设计还有个 ``iter_probe`` (批量探测) 与两段式流程, **已删除** —— 见
[README](README.md)「偏离 7」: 存储主机对缺失的 DOI 回 404 + 548 字节错误页,
先探一遍省下的带宽只有约 80 MB, 不值得多跑一个阶段。

## 4. 源的事实 (实测 2026-09-27)

### ⭐ 存储主机是判据, 不是镜像页面

```
https://sci.bban.top/pdf/<path>.pdf
```

| 情形 | 响应 |
| --- | --- |
| 有全文 | `200` `application/pdf` + `Content-Length` |
| 无全文 | `404` `text/html` (nginx 页, 548 字节) |

`server: cloudflare` + `etag` + `last-modified`, 但**没有**任何挑战页。

HEAD 与 GET 行为一致, HEAD 更快 (不传 body)。所以 :func:`fetch_by_doi` 只在
**原样那一级用 GET** (命中率 76%, 一次请求直达), 另外两级先用 HEAD 筛。

### ⚠️ 路径 = prefix 原样 + suffix **双重** URL 编码

```
DOI         10.1016/S0140-6736(20)30183-5
path        10.1016/S0140-6736%252820%252930183-5
```

- 第一个 `/` 之前 (`prefix`)**不编码** (`.` 与大小写都保留)
- `suffix` 做**两次** `quote(safe="")`
- 已验证: `/` → `%252F`, `(` → `%2528`, `)` → `%2529`

⚠️ 拼出来的 path **不要再 `quote` 一次** —— 那会把 `%` 变成 `%25`, 全部 404。

⚠️ **大小写敏感**。同一个 DOI 的小写形式会 404:

```
10.1128/AAC.44.8.2143-2148.2000   -> 200 (101 KB)
10.1128/aac.44.8.2143-2148.2000   -> 404
```

**梯子 (实测在 747 个可映射 DOI 上):**

| 级 | 形态 | 命中 | 累计 |
| --- | --- | --- | --- |
| 0 | 原样 (PubMed efetch 的大小写) | 568 | 76.0% |
| 1 | prefix + suffix 全小写 | +51 | **82.9%** |
| 2 | prefix + suffix 全大写 | +5 | **83.5%** |
| — | 全不中 | 123 | — |

平均 **1.23 次请求 / DOI**。

⚠️ 因为 PMID → DOI 的来源不同, 梯子价值不同: PubMed efetch 保留大小写 (第 0 级
76%), EPMC / OpenAlex 给的 DOI 全小写 (要从第 1 级开始)。

### ⚠️ 必须带浏览器 UA

| User-Agent | 结果 |
| --- | --- |
| urllib 默认 | **403** |
| 空 UA | **403** |
| `curl/8.14.1` | **403** |
| Chrome UA | 200 |

端点 `headers` 里**必须**有浏览器 UA。否则全盘 403。

### ⚠️ 断点续传不成立

`Range: bytes=100-199` 实测返回 `200` + 完整 body, **无 `Content-Range`**
(尽管响应头声明 `accept-ranges: bytes`)。

→ `fetch_pdf` **必须 `resume=False`**。否则 `net.stream_to` 会:
1. 用 `Range` 请求, 拿到 200 全量
2. `_download_once` 里 `resp.status != 206` 会把 `start` 归零 ✅ (这条逻辑是对的)
3. 但重试时又会重放一次全量 —— 大文件 (最大 51 MB) 白费流量

「重试」在这里的语义应该是**整个文件重头下**, 由「已存在且校验通过就跳过」兜底。

### 速率 (无需节流, 只有并发控制)

| 操作 | 并发 | 实测 |
| --- | --- | --- |
| HEAD 探测 | 24 | **23.2 req/s** 持续 500 次无异常 |
| GET 下载 | 16 | 8.9 MB/s |
| GET 下载 | 32 | **17.0 MB/s** |
| GET 下载 | 64 | 14.1 MB/s (开始退化) |

**32 并发是拐点。** 无 429 / 无 503 被观察到。与二期的 `scihub` 端点
(`max_in_flight=1, rate=0.5`, 因为 DDoS-Guard) **完全是两回事** —— 存储主机
不需要低速。

推算 (用 §5 的实测分档): 704k 个有 DOI 的 PMID, 按 GET-then-HEAD 的梯子,
命中在原样级的那 76% 只发 1 个 GET, 其余最多再发 2 个 HEAD —— 合计约
**77 万次请求** (62 万 GET + 15 万 HEAD), 按 23 req/s ≈ **9 小时**;
**62.5 万篇**下载, **0.56 TB**, 按 17 MB/s ≈ **9 小时** (两个瓶颈大致重叠)。

### 魔数校验

`%PDF-1.3` / `%PDF-1.4` / `%PDF-1.5` 实测都有。前 5 字节 `%PDF-` 即可判定。
⚠️ 不要用 `Content-Type` 单独判定 —— 404 页也是 `text/html`, 已在设计里规避,
但 CDN 中间层偶尔会回错误的类型, 魔数才是硬证据。

### 体积分档 (决定要不要设上限)

| 档 | 命中 PDF 平均 | 中位 | p95 | 最大 |
| --- | --- | --- | --- | --- |
| 5–15M (老) | 0.36 MB | 0.22 MB | 1.08 MB | 5.0 MB |
| 20–30M (中) | 1.06 MB | 0.59 MB | 3.32 MB | 8.5 MB |
| 31–36M (新) | 2.61 MB | 0.99 MB | 11.83 MB | **51.0 MB** |

⚠️ 单篇最大实测 **51 MB**, p95 到 12 MB。**不要设「10 MB 就跳过」这类上限** ——
p95 已到 12 MB, 那会砍掉正常文章。要防异常值就设 **200 MB** 这种级别。

⚠️ 注意上表是**旧的分位分档** (样本里含大量失效 PMID 所以均值偏低); 按 PMID 数值
分档后的均值是 0.88 / 0.89 / 1.05 / 1.83 MB, 做容量规划用后者。

### 镜像现状 (2026-09-27)
| 镜像 | 状态 |
| --- | --- |
| `sci-hub.ren` | 文章页可用 ✅ → `sci.bban.top` |
| `sci-hub.usualwant.com` | 文章页可用 ✅ → `sci.bban.top` |
| `sci-hub.ee` | 文章页可用 ✅ → `sci.bban.top` |
| `sci-hub.ru` | **Altcha proof-of-work 挑战页** ❌ |
| `sci-hub.st` / `sci-hub.box` | DDoS-Guard 403 ❌ |
| `sci-hub.su` | 「are you a robot?」❌ |
| `sci-hub.se` | DNS 不解析 ❌ |
| `sci-hub.red` | 502 ❌ |
| `sci-hub.wf` | 「Checking your browser…」❌ |

⚠️ 镜像**全部指向同一个存储主机** `sci.bban.top`。所以镜像只用来**发现主机**,
不用来判据 —— 直接打存储主机少一跳, 而且绕开了所有挑战页。

### ⚠️ 镜像上有两级「没有」

实测抽查 30 个存储主机 404 的 DOI, 镜像页面回的是:

| 镜像返回 | 数量 |
| --- | --- |
| `Verification - Sci-Hub` 挑战页 | 24 |
| `Sci-Hub \| <标题>` + `iframe` 指向存储主机 | 6 |

那 6 个的 `iframe` 指向的 URL **在存储主机上是 404**。也就是说**镜像页面会显示
一个指向不存在文件的链接** —— 页面有 `<iframe>` **不等于**能下到。

→ **绝对不要把「镜像页面有 iframe」当判据**。只认存储主机的 HTTP 状态码。

### 命中率按 PMID 分档 (决定要不要分批/分优先级)

实测每档 250 个 (完整表见 [README §5](README.md#5-️-覆盖率按-pmid-分档双峰-不能用一个平均数对外承诺)):

| PMID 档 | 占比 | **命中率** |
| --- | --- | --- |
| `< 5M` | 4.2% | 69.2% |
| `5M – 36.3M` | 83.3% | **92.0%** |
| `36.3M – 40.6M` | 11.4% | **16.0%** |
| `> 40.6M` | 1.1% | 17.6% |

⚠️ 断崖在 **36.3M**, 不是 40.6M。`36.3M–40.6M` 这一档 11.4% 却只有 16% 命中,
是拖低总体的主因 —— **它值得单独统计**, 否则报告数字会让人误判。

⚠️ 另: 清单里有 173 条 PMID > 41.5M, efetch **根本查不到** (实测 117,154,429 与
348,067,851 都返回 0 条记录)。这类是 `bad_id`, 不是 `not_in_scihub`, 要分开。

## 5. 依赖

- [一-00 net](../phase-1/00-net.md) —— `HttpClient` / `HttpTransport` / `FetchError`
- [一-01 ids](../phase-1/01-ids.md) —— 只用于**校验** DOI 形状
  ⚠️ **不能用 `ids.normalize` 构造 URL** —— 它会小写化 (§4)

### `net.py` 需要的改动 (最小)

1. **新增端点** (storage host + 浏览器 UA):
   ```python
   SCIHUB_PDF = "https://sci.bban.top"
   "scihub-pdf": Endpoint("scihub-pdf", SCIHUB_PDF, max_in_flight=32,
                          timeout=60.0, retries=3, headers={"User-Agent": BROWSER_UA}),
   ```
2. ⚠️ **`stream_to` 需要 `resume=False`** —— 现有签名已有这个参数, **不必改代码**,
   调用方传 `False` 即可。但要在 `stream_to` 的 docstring 里补一句:
   源不支持 Range 时传 `False`。

不需要其他改动。`head` / `stream_to` / 重试 / 并发都现成可用 (已实测跑通)。

## 6. 验收标准

- [ ] `pdf_path` 对实测样本逐条对齐 (含 `/`、`(`、`)`、大写字母四种情形)
- [ ] `pdf_path` 拼出的路径**不再被二次编码** (断言输出里没有 `%25`)
- [ ] `doi_variants` 去重保序, 大小写不敏感的 DOI 只产出 1 个变体
- [ ] `probe` 对 200/`application/pdf` 返回 `PdfRef`, 对 404 返回 `None`
- [ ] `probe` 能识别出非 404 的非预期状态 (403/429) 并**抛错而不是当成「无全文」**
- [ ] `fetch_pdf` 落盘且 `%PDF-` 开头; 魔数不对时**删除文件**并抛 `FetchError`
- [ ] `fetch_pdf` 用 `resume=False` (测试断言没有发出 `Range` 头)
- [ ] 端点 headers 里有浏览器 UA (契约测试可断言)
- [ ] 全部测试离线: 用 `tests/services/_server.py` 的本地服务端,
      路由表里放 `%PDF-...` 字节与 404 页
- [ ] 契约测试通过: 不 import 业务模块, 零第三方依赖, 不 print, 不读环境变量,
      网络只走 `net.py`
- [ ] ruff / ty / pytest 全绿, 覆盖率 100%

## 7. 风险与未知

### ⚠️ 实现后的实测更正 (2026-09-27)

**更正 1: ``pdf_url`` 默认返回相对路径.** 原草案让它返回绝对 URL
(``DEFAULT_HOST + path``)。实现时改成**默认返回以 ``/`` 开头的路径**, origin 由
``Endpoint`` 提供 —— 与其余 18 个 service 一致, 且测试注入的本地服务端才拦得住。
要绝对 URL 时显式传 ``host=``。

**更正 2: 梯子含 `upper()` 之后, 含大写的 DOI 只有两级.** 原以为「原样 → 小写 →
大写」是三级; 实测 ``UPPER.upper() == UPPER``, 去重后剩两级。而全小写的 DOI
也有两级 (``upper()`` 与之不同)。所以平均请求数不是 3 也不是 1, 而是 **1.23**。

**更正 3: 500/501/505/507 视为「源侧说没有」, 其余 5xx 照抛.** 存储主机经 CDN 时
可能对不存在的 DOI 回这几个固定状态之一 (而不是 404)。把 5xx 一律当错误抛出会让
整批数据在 CDN 抖动时全失败; 一律当「没有」又会掩盖真的服务端故障。
所以只放行 :data:`pmhub.services.net.UNRETRYABLE_SERVER_STATUS` 这一组
(它们本来就是「重试无意义」的确定性答复)。403 / 429 / 502 仍然抛出 ——
那是「被挡了」或「暂时挂了」, 记成「没有」会让报告静默失真。

**更正 4: 已落盘且大小一致的文件直接跳过.** ``fetch`` 开头调 ``_complete``,
命中就不再发请求。这是断点续跑的全部机制 —— 实测重跑一遍 314 篇, 0 次新下载。

### 单点依赖

`sci.bban.top` 是**唯一**实测可用的存储主机。三个可用镜像的 `iframe` 全部指向它。
**如果它倒了, 这条路就断了** —— 没有已知的备份主机 (试过 `zero.sci-hub.se` /
`moscow.sci-hub.se`, DNS 都不解析)。

→ 设计上把 host 做成参数 (`host: str = DEFAULT_STORAGE_HOST`), 并把
「镜像页面抽 `iframe` 主机」做成一个**发现函数**, 将来换主机时不必改判据逻辑。

### 剩余 16.5% 的 miss 可能要镜像页面才能拿到

实测剩下 30 个 miss 全部撞上镜像的验证码页, 无法判断是「真的没有」还是
「镜像有但存储主机没有」。**这一块留作已知缺口**, 不要为了它去解验证码。

### 存储主机的服务条款 / 法律风险

用户已在 `docs/README.md` 第 8 条决定「渠道选择不纳入版权风险考量」。
本任务沿用该决定, 但**要在 CLI 的输出与 README 里如实标注来源**。

### 与 `services/scihub.py` 的关系

两者**同源名字但完全不同的东西**:

| 模块 | 对象 | 用途 |
| --- | --- | --- |
| `services/scihub.py` (二期) | `/scimag/` 的 876 个 `.torrent` | 号段覆盖 / infohash |
| `services/scihub_pdf.py` (四期) | `sci.bban.top` 的 PDF | 按 DOI 取全文 |

⚠️ **不要合并, 不要复用, 不要试图统一命名**。二期那套在本案里一点用都没有。
如果将来确认二期那套永久不需要, 另一个任务再来删 —— 四期不动它。
