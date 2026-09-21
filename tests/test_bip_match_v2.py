# bip_match_v2 单元测试 — 聚焦 BipMatchEngine 纯函数

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from bip_match_v2 import BipMatchEngine


class TestParseAmount:
    """测试 BipMatchEngine.parse_amount"""

    def test_none(self):
        assert BipMatchEngine.parse_amount(None) == 0.0

    def test_integer_string(self):
        assert BipMatchEngine.parse_amount("1000") == 1000.0

    def test_float_string(self):
        assert BipMatchEngine.parse_amount("1,700.50") == 1700.5

    def test_yen_symbol(self):
        assert BipMatchEngine.parse_amount("¥1,700.00") == 1700.0

    def test_empty_string(self):
        assert BipMatchEngine.parse_amount("") == 0.0

    def test_nan_string(self):
        assert BipMatchEngine.parse_amount("nan") == 0.0

    def test_invalid_string(self):
        assert BipMatchEngine.parse_amount("abc") == 0.0

    def test_int_input(self):
        assert BipMatchEngine.parse_amount(500) == 500.0

    def test_float_input(self):
        assert BipMatchEngine.parse_amount(123.45) == 123.45

    def test_with_spaces(self):
        assert BipMatchEngine.parse_amount(" 1,000.00 ") == 1000.0


class TestClassifySummary:
    """测试 BipMatchEngine.classify_summary"""

    def setup_method(self):
        self.engine = BipMatchEngine()

    def test_travel_keywords(self):
        assert self.engine.classify_summary("出差北京") == "出差"
        assert self.engine.classify_summary("差旅费") == "出差"

    def test_entertainment_keywords(self):
        assert self.engine.classify_summary("招待客户") == "接待"

    def test_payment_keywords(self):
        assert self.engine.classify_summary("付款") == "付款"
        assert self.engine.classify_summary("支付货款") == "付款"

    def test_empty_returns_other(self):
        assert self.engine.classify_summary("") == "其他"

    def test_no_match_returns_other(self):
        assert self.engine.classify_summary("不相关内容") == "其他"


class TestAmountMatch:
    """测试 BipMatchEngine.amount_match"""

    def setup_method(self):
        self.engine = BipMatchEngine()

    def test_exact_match(self):
        assert self.engine.amount_match(1000.0, 1000.0) is True

    def test_within_tolerance(self):
        # 2026-09-18 收紧：默认容差与全局口径一致（0.01 元），
        # 差 0.5 元的不同凭证不得判一致
        assert self.engine.amount_match(1000.0, 1000.005) is True
        assert self.engine.amount_match(1000.0, 1000.5) is False

    def test_constructor_tolerance_override(self):
        engine = BipMatchEngine(amount_tolerance=1.0)
        assert engine.amount_match(1000.0, 1000.5) is True

    def test_zero_a_returns_false(self):
        assert self.engine.amount_match(0, 1000.0) is False

    def test_zero_b_returns_false(self):
        assert self.engine.amount_match(1000.0, 0) is False

    def test_custom_tolerance(self):
        assert self.engine.amount_match(1000.0, 1010.0, tolerance=5.0) is False
        assert self.engine.amount_match(1000.0, 1003.0, tolerance=5.0) is True

    def test_large_difference(self):
        assert self.engine.amount_match(1000.0, 2000.0) is False


class TestBipRowAmount:
    """测试 BipMatchEngine.bip_row_amount"""

    def setup_method(self):
        self.engine = BipMatchEngine()

    def test_debit_only(self):
        row = {"借方金额": "1,000.00", "贷方金额": "0"}
        assert self.engine.bip_row_amount(row) == 1000.0

    def test_credit_only(self):
        row = {"借方金额": "0", "贷方金额": "2,000.00"}
        assert self.engine.bip_row_amount(row) == 2000.0

    def test_takes_max(self):
        row = {"借方金额": "3,000.00", "贷方金额": "2,000.00"}
        assert self.engine.bip_row_amount(row) == 3000.0

    def test_both_zero(self):
        row = {"借方金额": "0", "贷方金额": "0"}
        assert self.engine.bip_row_amount(row) == 0.0

    def test_missing_fields(self):
        row = {}
        assert self.engine.bip_row_amount(row) == 0.0


class TestNormalizePayee:
    """测试 BipMatchEngine._normalize_payee"""

    def test_strips_company_suffix(self):
        result = BipMatchEngine._normalize_payee("示例有限公司")
        assert "有限公司" not in result

    def test_strips_multiple_suffixes(self):
        result = BipMatchEngine._normalize_payee("某股份有限公司分公司")
        assert "股份有限公司" not in result

    def test_empty_string(self):
        assert BipMatchEngine._normalize_payee("") == ""


class TestSummarySimilarity:
    """测试 BipMatchEngine._summary_similarity"""

    def setup_method(self):
        self.engine = BipMatchEngine()

    def test_payee_match_high_score(self):
        score = self.engine._summary_similarity("示例付款", "示例有限公司", "付款单")
        assert score >= 50

    def test_source_keyword_match(self):
        score = self.engine._summary_similarity("支付款项", "某人", "合同付款单")
        assert score >= 30

    def test_voucher_summary_match(self):
        score = self.engine._summary_similarity("摘要内容", "收款人", "付款单", "支付款项")
        assert score >= 30

    def test_no_match_zero(self):
        score = self.engine._summary_similarity("完全不相关", "某某公司", "差旅报销单")
        assert score == 0.0

    def test_empty_summary_zero(self):
        score = self.engine._summary_similarity("", "某人", "付款单")
        assert score == 0.0
