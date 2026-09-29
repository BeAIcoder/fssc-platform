# receipt_extractor_gui 单元测试 — 聚焦 _parse_amounts 纯函数

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from receipt_extractor_gui import ReceiptExtractorGUI


class TestParseAmounts:
    """测试 ReceiptExtractorGUI._parse_amounts"""

    def setup_method(self):
        """创建 mock 实例以调用方法"""
        with patch.object(ReceiptExtractorGUI, "__init__", return_value=None):
            self.app = ReceiptExtractorGUI()

    def test_single_amount(self):
        result = self.app._parse_amounts("780")
        assert result == [780.0]

    def test_multiple_comma_separated(self):
        result = self.app._parse_amounts("780, 1200, 3500")
        assert result == [780.0, 1200.0, 3500.0]

    def test_fullwidth_comma(self):
        result = self.app._parse_amounts("780，1200")
        assert result == [780.0, 1200.0]

    def test_semicolon_separated(self):
        result = self.app._parse_amounts("780;1200;3500")
        assert result == [780.0, 1200.0, 3500.0]

    def test_fullwidth_semicolon(self):
        result = self.app._parse_amounts("780；1200")
        assert result == [780.0, 1200.0]

    def test_space_separated(self):
        result = self.app._parse_amounts("780 1200 3500")
        assert result == [780.0, 1200.0, 3500.0]

    def test_decimal_amounts(self):
        result = self.app._parse_amounts("780.50, 1200.00")
        assert result == [780.5, 1200.0]

    def test_thousands_separator(self):
        """千分位逗号被当作分隔符，1,234.56 被拆为 1 和 234.56"""
        result = self.app._parse_amounts("1,234.56")
        assert result == [1.0, 234.56]

    def test_empty_string(self):
        result = self.app._parse_amounts("")
        assert result == []

    def test_whitespace_only(self):
        result = self.app._parse_amounts("   ")
        assert result == []

    def test_invalid_values_skipped(self):
        """非数字被跳过"""
        result = self.app._parse_amounts("780, abc, 1200")
        assert result == [780.0, 1200.0]

    def test_mixed_separators(self):
        """混合分隔符"""
        result = self.app._parse_amounts("780, 1200；3500")
        assert result == [780.0, 1200.0, 3500.0]
