# 01 · ID 规范化

> `services/ids.py` · 状态 **DONE** · 依赖: 无
> 纯函数模块, 无 IO, 无网络。被多个 service 与 `ingest/` 共用。

## 1. 目标

把各站返回的 ID 字符串**归一成唯一的规范形式**, 使得同一个标识符在任何来源出现时
都是同一个字符串。这是整个 ID 图谱能合并的前提。

## 2. 范围

### 做

- ID scheme 枚举
- 各 scheme 的规范化规则
- 从任意字符串**自动识别** scheme
- 版本后缀的剥离 (PMCID `.N`)

### 不做

- 不做网络校验 (不调 ID Converter 验证存在性) —— 那是 [任务 05](../phase-3/00-ncbi-eutils.md)
- 不做业务合并 (不碰 work / UUID) —— 那是 `core/store.py`
- 不维护「已知 ID」的集合

## 3. 接口草案

```python
class Scheme(StrEnum):
    PMID = "pmid"
    PMCID = "pmcid"
    DOI = "doi"
    MID = "mid"
    ARXIV = "arxiv"
    OPENALEX = "openalex"
    S2 = "s2"


@dataclass(frozen=True, slots=True)
class Ident:
    """规范化后的标识符。"""

    scheme: Scheme
    value: str


def normalize(scheme: Scheme, raw: str) -> Ident | None:
    """按 scheme 归一。无法归一返回 None (不抛异常)。"""


def parse(raw: str, *, default: Scheme = Scheme.PMID) -> Ident | None:
    """从任意字符串识别 scheme 并归一。"""


def candidates(raw: str) -> tuple[Ident, ...]:
    """返回所有可能解释 (纯数字可能既是 pmid 也是 s2)。"""


def strip_version(pmcid: str) -> tuple[str, int | None]:
    """拆出 PMCID 与版本号: 'PMC12805672.2' -> ('PMC12805672', 2)。"""
```

`candidates` 的存在是刻意的: 纯数字有歧义, **不应静默猜测**。
`resolve` 遇到歧义时应列出全部候选让调用方决定。

## 4. 规范化规则

| scheme | 规则 |
| --- | --- |
| `doi` | 小写; **剥掉 `https://doi.org/` 与 `doi:` 前缀** |
| `pmcid` | 大写; 剥掉版本后缀 `.N` |
| `pmid` | 纯数字, 去前导零 |
| `mid` | 大写 |
| `arxiv` | 小写; 剥掉 `arXiv:` 前缀 |
| `openalex` | 大写 (已是 `W` + 数字) |
| `s2` | 纯数字 |

### DOI 前缀剥离是必须的, 不是可选优化

实测 Europe PMC 那份文件里 33,608,807 行 DOI 中, **33,606,997 行是
`https://doi.org/...` 全 URL 形式, 仅 1,810 行是裸 DOI**。

不剥离的话同一个 DOI 会以两种字符串存在, **分裂成两个 key, 合并逻辑全部失效**。

出处: [../docs/ids.md §2](../../docs/ids.md#doi-前缀剥离是必须的)

## 5. 自动识别顺序

```
1. PMC 开头 + 数字          -> pmcid
2. NIHMS 开头               -> mid
3. 10. 开头                 -> doi
4. W 开头 + 数字            -> openalex
5. 纯数字                   -> 歧义 (pmid / s2), 由 default 参数决定
6. NNNN.NNNNN 形态          -> arxiv
```

出处: [../docs/ids.md §3](../../docs/ids.md#3-id-自动识别)

## 6. 验收标准

- [x] `https://doi.org/10.1038/NATURE12373` / `doi:10.1038/nature12373` /
      `10.1038/nature12373` 三者归一结果**完全相同**
- [x] `PMC12805672.2` 归一为 `PMC12805672`, 版本号 `2` 单独返回
- [x] `PMID` 前导零被去掉
- [x] `arXiv:1304.1068` 与 `1304.1068` 归一相同
- [x] 纯数字输入, `candidates()` 返回 pmid 与 s2 两个候选
- [x] 国际化 DOI (含非 ASCII 字符) 不被破坏
- [x] 空串 / 非法输入返回 `None` 而不抛异常
- [x] 用 EPMC fixture 里的真实值做参数化测试 (含裸 DOI 与坏死值形态)
- [x] 无任何 import 来自 `pmhub.*` (纯标准库)

### 实现前全量复核修正的事实

- 裸 DOI **不是 1,810 行, 而是 1 行**; `http://dx.doi.org/` 形态有 **1,777 行**
  需要一并剥离。另有 **32 行**是缺前导 `1` 的坏死值 (如 `0.1007/s004380050950`) ——
  归一为 `None`, **不猜着修** (修数据是 `ingest/` 的决策)。
  详见任务实现前的实测复核记录。

## 7. 风险与未知

### DOI 的边界字符

DOI 允许的字符集很宽 (`/`, `(`, `)`, `:`, `;`, `<`, `>`, 甚至空格在旧记录里出现过)。
**过度的清洗会破坏合法 DOI**。原则是**只做前缀剥离 + 小写, 不做字符清洗**。

若实测发现 EPMC 数据里有需要清洗的异常值, 再单独处理, 不要预先做激进清洗。

### arXiv 旧式 ID

旧式形如 `math.GT/0309136` (含分类前缀与 `/`)。实测 S2 的 `ArXiv` 字段给的是
新式 `1304.1068`。**旧式是否需要支持, 实现时用真实数据确认**。

**实现结论**: 一期**不支持**旧式, 返回 `None` 而不是猜。理由是它只在极老的
S2 记录里出现, 而新式覆盖了 2015 年后的全部 arXiv 记录; 猜错会造出错误的 key。
需要时再单独加规则。

### `pii` 不纳入

PubMed XML 的 `<ArticleIdList>` 里还实测到 `pii` (959/2万)。`pii` 是出版商内部 ID,
无跨库作用, **不纳入 scheme**。

出处: [../docs/ids.md §4](../../docs/ids.md) §4
