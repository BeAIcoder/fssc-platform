# utils 单元测试

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from utils.ledger_utils import (
    to_float,
    safe_filename,
    is_summary_row,
    build_doc_no_index,
)
from utils.voucher_utils import normalize_voucher_no
from utils.pdf_utils import get_page_count


class TestLedgerUtils:
    """测试 ledger_utils.py 工具函数"""

    def test_to_float_none(self):
        assert to_float(None) == 0.0

    def test_to_float_int(self):
        assert to_float(100) == 100.0

    def test_to_float_string(self):
        assert to_float("31745.15") == 31745.15

    def test_to_float_with_thousand_sep(self):
        assert to_float("31,745.15") == 31745.15

    def test_to_float_halfwidth_yen(self):
        # 半角 ¥ 现也应被剥离（内核已增强为超集清洗）
        assert to_float("¥31,745.15") == 31745.15

    def test_to_float_fullwidth_comma(self):
        # 全角逗号 ，
        assert to_float("31，745.15") == 31745.15

    def test_to_float_with_default_none(self):
        assert to_float(None, default=None) is None
        assert to_float("invalid", default=None) is None
        assert to_float("", default=None) is None

    def test_safe_filename_normal(self):
        assert safe_filename("正常文件名") == "正常文件名"

    def test_safe_filename_illegal(self):
        assert safe_filename("a/b:c") == "a_b_c"

    def test_safe_filename_truncate(self):
        result = safe_filename("a" * 100, max_len=10)
        assert len(result) == 10

    def test_is_summary_row(self):
        assert is_summary_row("小计") is True
        assert is_summary_row("合计") is True
        assert is_summary_row("总计") is True
        assert is_summary_row("数据") is False

    def test_build_doc_no_index(self):
        records = [
            {"单据编号": "DOC001", "金额": 100},
            {"单据编号": "DOC002", "金额": 200},
        ]
        index = build_doc_no_index(records)
        assert len(index) == 2
        assert index["DOC001"]["金额"] == 100


class TestVoucherUtils:
    """测试 voucher_utils.py 工具函数"""

    def test_normalize_none(self):
        assert normalize_voucher_no(None) is None

    def test_normalize_simple_number(self):
        assert normalize_voucher_no("17") == "记-17"

    def test_normalize_with_prefix(self):
        assert normalize_voucher_no("记-17") == "记-17"

    def test_normalize_with_space(self):
        assert normalize_voucher_no("记 17") == "记-17"

    def test_normalize_float_string(self):
        assert normalize_voucher_no("17.0") == "记-17"

    def test_normalize_invalid(self):
        assert normalize_voucher_no("invalid") is None


class TestPDFUtils:
    """测试 pdf_utils.py 工具函数"""

    def test_get_page_count_nonexistent(self):
        """不存在的文件返回0"""
        assert get_page_count(Path("/nonexistent/test.pdf")) == 0
