"""ID 规范化的测试.

参数化的真实值取自实现前的全量实测 (见 ``docs/ids.md`` 与调研结论):
Europe PMC 全量 42,351,674 行 DOI 中 ``https://doi.org/`` 33,606,854 行,
``http://dx.doi.org/`` 1,777 行, 裸 ``10.`` 仅 1 行, 另 32 行是缺前导 ``1`` 的坏死值。
"""

from __future__ import annotations

import pytest

from pmhub.services.ids import Ident, Scheme, candidates, normalize, parse, strip_version

DOI_URL_FORMS = [
    "https://doi.org/10.1038/NATURE12373",
    "http://doi.org/10.1038/nature12373",
    "https://dx.doi.org/10.1038/nature12373",
    "doi:10.1038/nature12373",
    "DOI:10.1038/nature12373",
    "10.1038/nature12373",
    "  10.1038/nature12373  ",
]
DOI_CANONICAL = "10.1038/nature12373"

# 真实 EPMC 值: 括号/冒号/分号/< > 都是 DOI 的合法字符, 不能被清洗掉
DOI_LEGAL_ODDITIES = [
    "10.1002/1097-0142(20001201)89:11<2200::aid-cncr16>3.0.co;2-5",
    "10.1136/ard.39.1.98-a",
    "10.1103/physrevlett.77.3865",
    "10.1212/wnl.0b013e3181a1fd2f",
]

# 实测的坏死值: 缺前导 1 或含空格, 不是合法 DOI
DOI_BROKEN = [
    "0.1007/s004380050950",
    "0.1038/35019592",
    "http://10 1097/aog.0b013e318270444f",
    "10.1038",
    "10.",
    "/10.1038/x",
]


class TestScheme:
    """Scheme 枚举."""

    def test_values_match_schema(self) -> None:
        """取值必须与 id_map.scheme 列的约定一致."""
        assert Scheme.PMID == "pmid"
        assert Scheme.PMCID == "pmcid"
        assert Scheme.DOI == "doi"
        assert Scheme.MID == "mid"
        assert Scheme.ARXIV == "arxiv"
        assert Scheme.OPENALEX == "openalex"
        assert Scheme.S2 == "s2"

    def test_is_str_enum(self) -> None:
        """StrEnum 可直接与字符串比较."""
        assert Scheme.DOI == "doi"


class TestDoi:
    """DOI 归一."""

    @pytest.mark.parametrize("form", DOI_URL_FORMS)
    def test_all_forms_normalize_identically(self, form: str) -> None:
        """所有前缀形态归一结果完全相同."""
        result = normalize(Scheme.DOI, form)
        assert result == Ident(Scheme.DOI, DOI_CANONICAL)

    @pytest.mark.parametrize("value", DOI_LEGAL_ODDITIES)
    def test_legal_odd_characters_are_preserved(self, value: str) -> None:
        """合法的怪异字符只做小写, 不清洗."""
        assert normalize(Scheme.DOI, value) == Ident(Scheme.DOI, value.lower())

    @pytest.mark.parametrize("value", DOI_BROKEN)
    def test_broken_values_are_rejected(self, value: str) -> None:
        """坏死值返回 None, 不猜着修."""
        assert normalize(Scheme.DOI, value) is None

    def test_lowercases(self) -> None:
        """大写归一为小写."""
        assert normalize(Scheme.DOI, "10.1038/NATURE12373") == Ident(
            Scheme.DOI, "10.1038/nature12373"
        )

    def test_case_only_difference_collapses(self) -> None:
        """仅大小写不同的两个值归一后是同一个 key."""
        assert normalize(Scheme.DOI, "10.1/ABC") == normalize(Scheme.DOI, "10.1/abc")

    def test_non_ascii_doi_is_intact(self) -> None:
        """国际化 DOI (含非 ASCII) 不被破坏."""
        value = "10.1002/(sici)1096-8628(19980901)79:2<119::aid-ajmg7>3.0.co;2-ä"
        assert normalize(Scheme.DOI, value) == Ident(Scheme.DOI, value.lower())

    def test_empty_returns_none(self) -> None:
        """空串返回 None."""
        assert normalize(Scheme.DOI, "") is None
        assert normalize(Scheme.DOI, "   ") is None

    def test_doi_prefix_only_is_rejected(self) -> None:
        """只有解析器前缀没有注册号时返回 None."""
        assert normalize(Scheme.DOI, "https://doi.org/") is None


class TestPmid:
    """PMID 归一."""

    @pytest.mark.parametrize(
        ("raw", "want"), [("23903748", "23903748"), ("0000214", "214"), ("0", "0")]
    )
    def test_strips_leading_zeros(self, raw: str, want: str) -> None:
        """前导零被去掉."""
        assert normalize(Scheme.PMID, raw) == Ident(Scheme.PMID, want)

    @pytest.mark.parametrize("raw", ["PMC123", "abc", "12a", ""])
    def test_rejects_non_numeric(self, raw: str) -> None:
        """非纯数字返回 None."""
        assert normalize(Scheme.PMID, raw) is None


class TestPmcid:
    """PMCID 归一."""

    def test_version_suffix_is_stripped(self) -> None:
        """版本后缀不进规范值."""
        assert normalize(Scheme.PMCID, "PMC12805672.2") == Ident(Scheme.PMCID, "PMC12805672")

    def test_uppercases(self) -> None:
        """小写归一为大写."""
        assert normalize(Scheme.PMCID, "pmc4221854") == Ident(Scheme.PMCID, "PMC4221854")

    def test_strips_leading_zeros(self) -> None:
        """正文数字的前导零被去掉."""
        assert normalize(Scheme.PMCID, "PMC002214") == Ident(Scheme.PMCID, "PMC2214")

    @pytest.mark.parametrize("raw", ["1234567", "PMC", "PMID123", ""])
    def test_rejects_non_pmcid(self, raw: str) -> None:
        """非 PMCID 返回 None."""
        assert normalize(Scheme.PMCID, raw) is None


class TestMid:
    """MID 归一."""

    def test_uppercases(self) -> None:
        """小写归一为大写."""
        assert normalize(Scheme.MID, "nihms2177273") == Ident(Scheme.MID, "NIHMS2177273")

    def test_strips_leading_zeros(self) -> None:
        """序号前导零被去掉."""
        assert normalize(Scheme.MID, "NIHMS000123") == Ident(Scheme.MID, "NIHMS123")

    def test_rejects_non_mid(self) -> None:
        """非 MID 返回 None."""
        assert normalize(Scheme.MID, "PMC123") is None


class TestArxiv:
    """arXiv 归一."""

    @pytest.mark.parametrize(
        "raw", ["1304.1068", "arXiv:1304.1068", "ARXIV:1304.1068", "1304.1068v2"]
    )
    def test_forms_normalize_identically(self, raw: str) -> None:
        """前缀与版本后缀都不进规范值."""
        assert normalize(Scheme.ARXIV, raw) == Ident(Scheme.ARXIV, "1304.1068")

    def test_five_digit_suffix(self) -> None:
        """新式 ID 的序号可以是 5 位."""
        assert normalize(Scheme.ARXIV, "2401.12345") == Ident(Scheme.ARXIV, "2401.12345")

    def test_old_style_is_not_supported(self) -> None:
        """旧式 (含分类前缀与 /) 不支持, 返回 None 而不是猜."""
        assert normalize(Scheme.ARXIV, "math.GT/0309136") is None

    @pytest.mark.parametrize("raw", ["1304", "1304.106", "1304.106890", ""])
    def test_rejects_wrong_shape(self, raw: str) -> None:
        """位数不符返回 None."""
        assert normalize(Scheme.ARXIV, raw) is None


class TestOpenAlex:
    """OpenAlex ID 归一."""

    def test_uppercases(self) -> None:
        """小写归一为大写."""
        assert normalize(Scheme.OPENALEX, "w2741809807") == Ident(Scheme.OPENALEX, "W2741809807")

    def test_strips_leading_zeros(self) -> None:
        """前导零被去掉."""
        assert normalize(Scheme.OPENALEX, "W000123") == Ident(Scheme.OPENALEX, "W123")

    def test_rejects_non_openalex(self) -> None:
        """非 OpenAlex ID 返回 None."""
        assert normalize(Scheme.OPENALEX, "2741809807") is None


class TestS2:
    """S2 corpusId 归一."""

    def test_plain_digits(self) -> None:
        """纯数字."""
        assert normalize(Scheme.S2, "4314121") == Ident(Scheme.S2, "4314121")

    def test_prefixed(self) -> None:
        """S2: 前缀被剥掉."""
        assert normalize(Scheme.S2, "S2:4314121") == Ident(Scheme.S2, "4314121")

    def test_rejects_non_numeric(self) -> None:
        """非纯数字返回 None."""
        assert normalize(Scheme.S2, "W123") is None


class TestStripVersion:
    """PMCID 版本拆分."""

    def test_with_version(self) -> None:
        """带版本号时拆出整数版本."""
        assert strip_version("PMC12805672.2") == ("PMC12805672", 2)

    def test_without_version(self) -> None:
        """不带版本号时版本为 None."""
        assert strip_version("PMC12805672") == ("PMC12805672", None)

    def test_two_digit_version(self) -> None:
        """版本号可以是多位数."""
        assert strip_version("PMC123.42") == ("PMC123", 42)

    def test_non_pmcid_passes_through(self) -> None:
        """非 PMCID 原样返回, 不抛异常."""
        assert strip_version("junk") == ("junk", None)
        assert strip_version("") == ("", None)

    def test_lowercase_input(self) -> None:
        """大小写不影响结构拆分."""
        assert strip_version("pmc123.4") == ("PMC123", 4)


class TestParse:
    """从任意字符串识别 scheme."""

    @pytest.mark.parametrize(
        ("raw", "scheme", "value"),
        [
            ("PMC12805672.2", Scheme.PMCID, "PMC12805672"),
            ("pmc12805672", Scheme.PMCID, "PMC12805672"),
            ("NIHMS2177273", Scheme.MID, "NIHMS2177273"),
            ("nihms2177273", Scheme.MID, "NIHMS2177273"),
            ("10.1038/nature12373", Scheme.DOI, "10.1038/nature12373"),
            ("https://doi.org/10.1038/NATURE12373", Scheme.DOI, "10.1038/nature12373"),
            ("W2741809807", Scheme.OPENALEX, "W2741809807"),
            ("w2741809807", Scheme.OPENALEX, "W2741809807"),
            ("S2:4314121", Scheme.S2, "4314121"),
            ("1304.1068", Scheme.ARXIV, "1304.1068"),
            ("23903748", Scheme.PMID, "23903748"),
        ],
    )
    def test_recognizes_each_scheme(self, raw: str, scheme: Scheme, value: str) -> None:
        """各 scheme 的典型输入都能识别."""
        assert parse(raw) == Ident(scheme, value)

    def test_numeric_defaults_to_pmid(self) -> None:
        """纯数字默认判 pmid."""
        assert parse("4314121") == Ident(Scheme.PMID, "4314121")

    def test_numeric_default_can_be_s2(self) -> None:
        """default=s2 时纯数字判 s2."""
        assert parse("4314121", default=Scheme.S2) == Ident(Scheme.S2, "4314121")

    def test_rejects_invalid_default(self) -> None:
        """default 只允许数字型 scheme."""
        with pytest.raises(ValueError, match="default must be pmid or s2"):
            parse("1", default=Scheme.DOI)

    @pytest.mark.parametrize("raw", ["", "   ", "!!!", "not-an-id", "PMID:123"])
    def test_returns_none_for_junk(self, raw: str) -> None:
        """空串与非法输入返回 None 而不抛异常."""
        assert parse(raw) is None

    def test_whitespace_is_trimmed(self) -> None:
        """两侧空白被容忍."""
        assert parse("  PMC123  ") == Ident(Scheme.PMCID, "PMC123")


class TestCandidates:
    """歧义候选."""

    def test_numeric_yields_two_candidates(self) -> None:
        """纯数字返回 pmid 与 s2 两个候选."""
        got = candidates("4314121")
        assert got == (Ident(Scheme.PMID, "4314121"), Ident(Scheme.S2, "4314121"))

    def test_unambiguous_yields_one(self) -> None:
        """无歧义的输入只有一个候选."""
        assert candidates("PMC123") == (Ident(Scheme.PMCID, "PMC123"),)

    def test_empty_yields_nothing(self) -> None:
        """空串没有候选."""
        assert candidates("") == ()

    def test_junk_yields_nothing(self) -> None:
        """非法输入没有候选."""
        assert candidates("!!!") == ()


class TestNormalizeContract:
    """normalize 的通用约定."""

    def test_returns_ident_dataclass(self) -> None:
        """返回值是 frozen dataclass, 不是裸元组."""
        result = normalize(Scheme.PMID, "1")
        assert isinstance(result, Ident)
        with pytest.raises(AttributeError):
            result.__setattr__("value", "2")

    @pytest.mark.parametrize("scheme", list(Scheme))
    def test_never_raises(self, scheme: Scheme) -> None:
        """任何输入都不抛异常, 只返回 Ident 或 None."""
        for raw in ["", "  ", "!!!", "0", "999999999999999999999", "https://x/", "10.", "PMC"]:
            assert normalize(scheme, raw) is None or isinstance(normalize(scheme, raw), Ident)

    def test_idempotent(self) -> None:
        """归一后的值再归一结果不变."""
        for raw, scheme in [
            ("https://doi.org/10.1038/NATURE12373", Scheme.DOI),
            ("PMC12805672.2", Scheme.PMCID),
            ("0000214", Scheme.PMID),
        ]:
            once = normalize(scheme, raw)
            assert once is not None
            assert normalize(scheme, once.value) == once
