# 00 · 读 xlsx 的 PMID 列

> `ingest/xlsx.py` · 状态 **不做** (用户已提供 `data/pmids.csv`) · 依赖: 无
> 四期。原计划把那份 248 MB 的 .xlsx 里的 PMID 清单读出来; 用户随后自己把它换成了
> 单列 CSV, 所以本任务不做, `openpyxl` 依赖也没加 (`dependencies` 仍是 `[]`)。
> 读 CSV 的逻辑落在 `ingest/dois.py::read_pmids` 与 `ingest/pdfs.py::read_rows`。
> 下面保留原设计的实测数据, 供将来真要读 xlsx 时参考。

## 1. 目标

从 `data/drug_mappingpapers_landscape_fulltext_mapped_1.xlsx` 里按
**sheet 名 + 列名**定位, 取出 PMID, 归一成 `tuple[str, ...]` 交给下游。

两个真实入口 (实测的 sheet 与列):

| sheet | 列 | 形态 | 数量 |
| --- | --- | --- | --- |
| `无全文PMID List` | `A` (`pmid`) | 每行一个整数 | **733,061** |
| `管线-文献map 汇总` | `M` (`pmid`) | Python 列表字面量的字符串 | 93,519 行, 去重后 780,537 |
| `MetaStar已覆盖全文-来源类型统计` | `A`/`C` | `pmid` / `pmcid` | 104,146 |

## 2. 范围

### 做

- 按 **sheet 名**与**表头名**定位, 不硬编码列字母 (表头在第 1 行, 实测如此)
- 两种形态都要吃: 单值单元格 (`int`) 与列表字面量 (`"[1, 2, 3]"`)
- 归一: 去掉空白, 只保留纯数字串; 去重且**保序** (输入顺序即输出顺序)
- 大文件必须走 `read_only=True` (实测打开耗时 2.3 s)

### 不做

- 不解析这个文件里的其他 18 列 (药物 / 靶点 / 适应症 / 公司等) —— 与取全文无关
- 不写回 xlsx
- 不把结果落库 (那是 02 / 03 的事)

## 3. 接口草案

```python
@dataclass(frozen=True, slots=True)
class SheetRef:
    """一个 sheet 里的一列."""

    sheet: str
    column: str


def read_column(path: Path, ref: SheetRef) -> tuple[str, ...]:
    """按表头名取一列, 归一成 PMID 字符串, 保序去重."""


def parse_pmid_cell(raw: object) -> tuple[str, ...]:
    """一个单元格 -> 0..n 个 PMID. 支持 int 与列表字面量字符串."""
```

`parse_pmid_cell` 是纯函数, 边界测试全部打在它上面。

## 4. 源的事实 (实测 2026-09-27)

### 表结构

```
sheet1  管线-文献map 汇总              A1:S93520   (19 列, pmid 在 M)
sheet2  管线-文献map汇总 字段说明       A1:B20      (字段名/含义对照)
sheet3  无全文PMID List                A1:A733062  (合计 733061 个 pmid)
sheet4  MetaStar已覆盖全文-来源类型统计  A1:C104147  (pmid, source_kind, pmcid)
```

`sheet3` 的 `A1` 是表头字符串 `pmid`, 数据从 `A2` 起, 到 `A733062` (348,067,851)。

### 列表字面量的坑

`sheet1` 的 `M` 列, 93,519 行里有 **44 行** 的单元格值被 Excel 截断在 32767 字符
(单元格上限), 末尾没有 `]`, `ast.literal_eval` 会失败。样本:

```
'[2644532, 2900647, 3328986, 6130291, 6394068, 7397308, 7965720, 8943670, 9226561'
```

**处理方式: 解析失败时退回正则扫数字**, 而不是丢掉整行 —— 丢掉会让下游少 44 个
药物的文献。但要在返回值里让调用方能知道「这行是截断的」, 或者至少在日志里 warn。

⚠️ **不要用 `ast.literal_eval` 直接吃这个文件里的字符串** —— 它就是 Python 字面量,
用 `literal_eval` 是对的 (`eval` 不安全), 但要 catch `SyntaxError` / `ValueError`。

### 不要用 pandas

`data/` 是 248 MB 的 xlsx, pandas 读它要把它整个展开成 DataFrame (内存数 GB),
而这里只需要一列。`openpyxl` 的 `read_only=True` 是流式的, 实测 2.3 s 打开。

### 与 02 的关系

`sheet4` 的 `source_kind` / `pmcid` 是**别人已经做过的覆盖统计** (source_kind
实测为 `pmc`), 可以用来交叉验证四期的产出: 我们下到的 PMC 类文章应该与它高度重合。
**只做核对, 不作为数据源。**

## 5. 依赖

- `openpyxl` (新增到 `[project].dependencies`)
- ⚠️ 这是 `ingest/` 层, **不受** `services/` 的零依赖契约约束
  (`tests/services/test_contract.py` 只扫 `src/pmhub/services/`)

## 6. 验收标准

- [ ] `无全文PMID List` 读出 **733,061** 个 PMID, 首尾与实测一致 (`1` / `348067851`)
- [ ] `管线-文献map 汇总` 的 `M` 列读出 **780,537** 个去重 PMID
- [ ] 44 行截断单元格**不丢数据** (退回正则后仍能取出其中完整的 PMID)
- [ ] `parse_pmid_cell` 纯函数, 覆盖: `int` / `str` / 列表字面量 / 截断字面量 /
      空串 / `None` / 浮点 (`3.0` 与 `3` 要得到同一个结果) / 带 ="'123'" 前缀的字符串
- [ ] 保序去重: 同一输入两次调用结果一致
- [ ] 不落库, 不 print, 用 `logging`
- [ ] ruff / ty / pytest 全绿

## 7. 风险与未知

### 文件不在 git 里

`data/` 在 `.gitignore` 里。测试**不能依赖那个 248 MB 文件** —— 必须用手工构造的
小 xlsx fixture (openpyxl 可以直接写出来)。真实文件只用于一次性核对。

### 单元格类型不固定

实测 `pmid` 列是数字单元格 (`<c r="A2"><v>1</v></c>`), 但 `n_pmid` 等列有字符串。
**不要假设类型**, 统一走 `parse_pmid_cell`。

### 表头可能不在第 1 行

实测在第 1 行, 但如果换了一份导出, 表头可能带前置空行。**按内容找表头行**
(第一行包含目标列名的那行) 比按 `A1` 硬编码稳。
