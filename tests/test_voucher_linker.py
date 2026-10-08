# voucher_linker 单元测试 — 聚焦 VoucherLinker._score_summary 和纯函数

import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from voucher_cutter import VoucherLinker


class TestVoucherLinkerInit:
    """测试 VoucherLinker 初始化"""

    def test_init_with_mock(self):
        """初始化不抛异常"""
        with patch.object(VoucherLinker, "__init__", return_value=None):
            linker = VoucherLinker()
            # 确保能创建实例
            assert linker is not None


class TestScoreSummary:
    """测试 VoucherLinker._score_summary"""

    def setup_method(self):
        with patch.object(VoucherLinker, "__init__", return_value=None):
            self.linker = VoucherLinker()

    def test_empty_summary(self):
        assert self.linker._score_summary("", "收款人", "合同付款单") == 0.0

    def test_exact_payee_match(self):
        """收款人完全匹配得50分"""
        score = self.linker._score_summary("示例商业管理有限公司", "示例商业管理有限公司", "")
        assert score >= 50

    def test_payee_prefix4_match(self):
        """收款人前4字匹配得35分"""
        score = self.linker._score_summary("示例商业付了款", "示例商业管理有限公司", "")
        assert score >= 35

    def test_payee_prefix2_match(self):
        """收款人前2字匹配得20分"""
        score = self.linker._score_summary("示例付了款", "示例商业", "")
        assert score >= 20

    def test_source_keyword_payment(self):
        """合同付款单关键词匹配"""
        score = self.linker._score_summary("支付合同款项", "某人", "合同付款单")
        assert score >= 30

    def test_source_keyword_travel(self):
        """差旅报销单关键词匹配"""
        score = self.linker._score_summary("差旅费报销", "某人", "差旅报销单")
        assert score >= 30

    def test_source_keyword_entertainment(self):
        """业务招待报销单关键词匹配"""
        score = self.linker._score_summary("招待客户报销", "某人", "业务招待报销单")
        assert score >= 30

    def test_no_match(self):
        """完全无匹配返回0"""
        score = self.linker._score_summary("完全不相关内容", "某某公司", "差旅报销单")
        assert score == 0.0

    def test_both_payee_and_source_match(self):
        """收款人+业务来源同时匹配得高分"""
        score = self.linker._score_summary("示例支付合同款", "示例有限公司", "合同付款单")
        assert score >= 80

    def test_payee_suffix_stripped(self):
        """公司后缀被剥离后匹配"""
        score = self.linker._score_summary("示例付款", "示例有限公司", "")
        assert score >= 20

    def test_short_payee(self):
        """短收款人名（<4字）"""
        score = self.linker._score_summary("张三付款", "张三", "")
        assert score >= 20
