# voucher_cutter + voucher_linker 单元测试

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from voucher_cutter import VoucherPage, VoucherCutter, VoucherLinker, BOOK_FULL_TO_SHORT


class TestVoucherPage:
    """测试 VoucherPage 数据结构"""

    def test_default_values(self):
        vp = VoucherPage()
        assert vp.source_pdf == ""
        assert vp.page_index == 0
        assert vp.voucher_no == ""
        assert vp.is_voucher is True
        assert vp.amounts == []
        assert vp.max_amount == 0.0

    def test_custom_values(self):
        vp = VoucherPage(source_pdf="test.pdf", page_index=3, voucher_no="记-5")
        assert vp.source_pdf == "test.pdf"
        assert vp.page_index == 3
        assert vp.voucher_no == "记-5"


class TestBookMap:
    """测试账簿映射常量"""

    def test_book_map_has_entries(self):
        assert len(BOOK_FULL_TO_SHORT) >= 4

    def test_book_map_values(self):
        assert BOOK_FULL_TO_SHORT["金湾广场项目"] == "金湾"
        assert BOOK_FULL_TO_SHORT["茶溪商业街项目"] == "茶溪"


class TestExtractInfo:
    """测试 VoucherCutter.extract_info"""

    def setup_method(self):
        self.cutter = VoucherCutter()

    def test_non_voucher_page(self):
        """不含凭证关键词的页面应标记为非凭证"""
        vp = self.cutter.extract_info("普通文本，无凭证关键词", "test.pdf", 0)
        assert vp.is_voucher is False

    def test_voucher_no_extraction(self):
        """提取凭证号: 记5号凭证 → 记-5"""
        text = "记账凭证\n记5号凭证\n2026/01/08"
        vp = self.cutter.extract_info(text, "test.pdf", 0)
        assert vp.is_voucher is True
        assert vp.voucher_no == "记-5"

    def test_voucher_no_alt_format(self):
        """备选格式: 凭证号：记-5"""
        text = "凭证号：记-5\n2026/01/08"
        vp = self.cutter.extract_info(text, "test.pdf", 0)
        assert vp.is_voucher is True
        assert vp.voucher_no == "记-5"

    def test_voucher_no_with_dash(self):
        """带横线格式: 记-5号凭证"""
        text = "记账凭证\n记-5号凭证\n2026/01/08"
        vp = self.cutter.extract_info(text, "test.pdf", 0)
        assert vp.is_voucher is True
        assert vp.voucher_no == "记-5"

    def test_date_extraction(self):
        """提取日期: 2026/01/08"""
        text = "记账凭证\n记5号凭证\n2026/01/08"
        vp = self.cutter.extract_info(text, "test.pdf", 0)
        assert vp.voucher_date == "2026/01/08"

    def test_period_from_date(self):
        """从日期推断期间: 2026/01/08 → 2026-01"""
        text = "记账凭证\n记5号凭证\n2026/01/08"
        vp = self.cutter.extract_info(text, "test.pdf", 0)
        assert vp.period == "2026-01"

    def test_period_explicit(self):
        """显式期间: 期间：2026-03"""
        text = "记账凭证\n记5号凭证\n期间：2026-03"
        vp = self.cutter.extract_info(text, "test.pdf", 0)
        assert vp.period == "2026-03"

    def test_account_unit_extraction(self):
        """提取核算单位"""
        text = "记账凭证\n记5号凭证\n核算单位：金湾广场项目\n2026/01/08"
        vp = self.cutter.extract_info(text, "test.pdf", 0)
        assert vp.account_unit == "金湾广场项目"
        assert vp.book_short == "金湾"

    def test_amount_extraction_from_total(self):
        """从合计行提取金额"""
        text = "记账凭证\n记5号凭证\n2026/01/08\n合计\n1,700.00"
        vp = self.cutter.extract_info(text, "test.pdf", 0)
        assert 1700.0 in vp.amounts
        assert vp.max_amount == 1700.0

    def test_no_voucher_no_returns_not_voucher(self):
        """有凭证关键词但无凭证号 → 非凭证页"""
        text = "记账凭证\n无凭证号内容"
        vp = self.cutter.extract_info(text, "test.pdf", 0)
        assert vp.is_voucher is False

    def test_raw_text_truncated(self):
        """原始文本应被截断到3000字符"""
        long_text = "记账凭证\n记5号凭证\n" + "x" * 5000
        vp = self.cutter.extract_info(long_text, "test.pdf", 0)
        assert len(vp.raw_text) <= 3000


class TestVoucherLinkerScoreSummary:
    """测试 VoucherLinker._score_summary"""

    def setup_method(self):
        self.linker = VoucherLinker()

    def test_empty_summary_returns_zero(self):
        assert self.linker._score_summary("", "收款人", "合同付款单") == 0.0

    def test_payee_exact_match(self):
        """收款人完全匹配得50分"""
        score = self.linker._score_summary("示例商业管理有限公司", "示例商业管理有限公司", "")
        assert score >= 50

    def test_payee_partial_match(self):
        """收款人前4字匹配得35分"""
        score = self.linker._score_summary("示例商业付了款", "示例商业管理有限公司", "")
        assert score >= 35

    def test_source_keyword_match(self):
        """业务来源关键词匹配得30分"""
        score = self.linker._score_summary("支付合同款", "某人", "合同付款单")
        assert score >= 30

    def test_no_match_returns_zero(self):
        """无任何匹配返回0"""
        score = self.linker._score_summary("完全不相关的内容", "某某公司", "差旅报销单")
        assert score == 0.0

    def test_payee_suffix_stripped(self):
        """收款人公司后缀被剥离后匹配"""
        score = self.linker._score_summary("示例付了款", "示例有限公司", "")
        assert score >= 20
