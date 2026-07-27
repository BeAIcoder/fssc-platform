"""merge_abc.py 单元测试"""

import sys
import tempfile
from pathlib import Path

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from merge_abc import (
    classify_file,
    to_float,
    safe_filename,
    CATEGORY_ORDER,
    INVOICE_KEYWORDS,
    APPROVAL_KEYWORDS,
    PAYMENT_KEYWORDS,
)
import pytest


class TestClassifyFile:
    """测试文件分类算法"""

    def test_old_merge_skipped(self):
        """旧合并文件应跳过"""
        assert classify_file("some_doc_合并.pdf", "DOC001") == "OLD_MERGE"

    def test_voucher_records(self):
        """凭证_前缀文件"""
        assert classify_file("凭证_2026-01_记-17.pdf", "DOC001") == "VOUCHER_RECORDS"

    def test_receipt_by_name(self):
        """回单文件（含回单关键词）"""
        assert classify_file("银行回单.pdf", "DOC001") == "RECEIPT"
        assert classify_file("付款回单.pdf", "DOC001") == "RECEIPT"

    def test_receipt_by_code(self):
        """回单文件（公司编码前缀）"""
        assert classify_file("90001CE_12345.pdf", "DOC001") == "RECEIPT"
        assert classify_file("90002CE_67890.pdf", "DOC001") == "RECEIPT"

    def test_payment_keywords(self):
        """付款单关键词"""
        assert classify_file("报销单审批表.pdf", "DOC001") == "PAYMENT"

    def test_approval_by_prefix(self):
        """审批流程（print_前缀）"""
        assert classify_file("print_DOC001.pdf", "DOC001") == "APPROVAL"

    def test_approval_keywords(self):
        """审批流程关键词"""
        assert classify_file("审批历史_2026.pdf", "DOC001") == "APPROVAL"
        assert classify_file("申请单审批表.pdf", "DOC001") == "APPROVAL"
        assert classify_file("立项流程.pdf", "DOC001") == "APPROVAL"
        assert classify_file("合同审批.pdf", "DOC001") == "APPROVAL"

    def test_invoice_keywords(self):
        """发票关键词"""
        assert classify_file("增值税发票.pdf", "DOC001") == "INVOICE"
        assert classify_file("电子发票.pdf", "DOC001") == "INVOICE"
        assert classify_file("完税证明.pdf", "DOC001") == "INVOICE"
        assert classify_file("纳税凭证.pdf", "DOC001") == "INVOICE"

    def test_receipt_as_invoice(self):
        """收据归入发票类"""
        assert classify_file("收据_2026.pdf", "DOC001") == "INVOICE"

    def test_attachment(self):
        """其他附件"""
        assert classify_file("合同_2026.pdf", "DOC001") == "ATTACHMENT"
        assert classify_file("附件_图片.png", "DOC001") == "ATTACHMENT"  # PNG is in IMAGE_EXTS → ATTACHMENT

    def test_skip(self):
        """跳过非PDF/图片文件"""
        assert classify_file("document.txt", "DOC001") == "SKIP"
        assert classify_file("data.csv", "DOC001") == "SKIP"
        assert classify_file("report.xls", "DOC001") == "SKIP"


class TestToFloat:
    """测试金额转换"""

    def test_none(self):
        assert to_float(None) == 0.0

    def test_int(self):
        assert to_float(100) == 100.0

    def test_float(self):
        assert to_float(100.50) == 100.5

    def test_standard_number(self):
        assert to_float("31745.15") == 31745.15

    def test_thousand_separator(self):
        assert to_float("31,745.15") == 31745.15

    def test_yuan_symbol(self):
        assert to_float("￥31745.15") == 31745.15  # 使用全角日元符号

    def test_yuan_unit(self):
        assert to_float("31745.15元") == 31745.15

    def test_combined(self):
        # 内核已增强: 同时替换全角￥、半角¥、"元"及全角/半角逗号
        assert to_float("￥31,745.15元") == 31745.15

    def test_empty_string(self):
        assert to_float("") == 0.0

    def test_invalid_string(self):
        assert to_float("invalid") == 0.0


class TestSafeFilename:
    """测试文件名清理"""

    def test_normal_name(self):
        assert safe_filename("正常文件名") == "正常文件名"

    def test_illegal_chars(self):
        assert safe_filename("a/b:c*d?e<f>g|h") == "a_b_c_d_e_f_g_h"

    def test_long_name(self):
        long_name = "a" * 100
        result = safe_filename(long_name, max_len=30)
        assert len(result) == 30

    def test_max_len_parameter(self):
        assert len(safe_filename("test", max_len=2)) == 2


class TestConstants:
    """测试常量定义"""

    def test_category_order(self):
        """6级排序验证"""
        expected = ["VOUCHER", "RECEIPT", "PAYMENT", "APPROVAL", "INVOICE", "ATTACHMENT"]
        assert CATEGORY_ORDER == expected

    def test_invoice_keywords(self):
        """发票关键词列表非空"""
        assert len(INVOICE_KEYWORDS) > 0
        assert "发票" in INVOICE_KEYWORDS
        assert "增值税" in INVOICE_KEYWORDS

    def test_approval_keywords(self):
        """审批关键词列表非空"""
        assert len(APPROVAL_KEYWORDS) > 0
        assert "审批历史" in APPROVAL_KEYWORDS

    def test_payment_keywords(self):
        """付款单关键词列表非空"""
        assert len(PAYMENT_KEYWORDS) > 0
        assert "报销单审批表" in PAYMENT_KEYWORDS
