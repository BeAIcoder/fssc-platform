"""utils/text_utils.py 测试 — 公司名称标准化工具。"""

import pytest
from utils.text_utils import normalize_company_name


class TestNormalizeCompanyName:
    """normalize_company_name 测试"""

    def test_empty(self):
        assert normalize_company_name("") == ""

    def test_none(self):
        assert normalize_company_name(None) == ""

    def test_plain_name(self):
        assert normalize_company_name("示例") == "示例"

    def test_strip_whitespace(self):
        assert normalize_company_name("  示例  ") == "示例"

    def test_remove_limited_company(self):
        """有限公司后缀"""
        assert normalize_company_name("示例商业管理有限公司") == "示例商业管理"

    def test_remove_stock_company(self):
        """股份有限公司后缀"""
        assert normalize_company_name("中国银行股份有限公司") == "中国银行"

    def test_remove_llc(self):
        """有限责任公司后缀"""
        assert normalize_company_name("XX有限责任公司") == "XX"

    def test_remove_branch(self):
        """分公司后缀"""
        assert normalize_company_name("中国银行分公司") == "中国银行"

    def test_remove_full_bracket(self):
        """全角括号"""
        assert normalize_company_name("XX公司（分公司）") == "XX公司"

    def test_remove_half_bracket(self):
        """半角括号"""
        assert normalize_company_name("XX公司(分公司)") == "XX公司"

    def test_long_suffix_priority(self):
        """长后缀优先匹配（股份有限公司 vs 有限公司）"""
        assert normalize_company_name("XX股份有限公司") == "XX"

    def test_no_suffix_at_start(self):
        """后缀在开头不截断（idx=0 不截断）"""
        # "有限公司" 在开头，idx=0，不截断
        assert normalize_company_name("有限公司") == "有限公司"

    def test_numeric_name(self):
        assert normalize_company_name("12345") == "12345"

    def test_non_string_input(self):
        """非字符串输入转为字符串"""
        assert normalize_company_name(12345) == "12345"

    def test_real_case_yunnan_yuntai(self):
        """实际业务场景：示例商业管理有限公司"""
        result = normalize_company_name("示例商业管理有限公司")
        assert result == "示例商业管理"

    def test_real_case_bank_branch(self):
        """实际业务场景：银行带括号的分行"""
        result = normalize_company_name("中国建设银行股份有限公司（昆明分行）")
        assert result == "中国建设银行"

    def test_bracket_before_suffix(self):
        """括号在前，后缀在后"""
        result = normalize_company_name("XX（云南）有限公司")
        assert result == "XX"
