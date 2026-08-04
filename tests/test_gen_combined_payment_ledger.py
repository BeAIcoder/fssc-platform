# gen_combined_payment_ledger 单元测试

import json
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from gen_combined_payment_ledger import (
    CombinedLedgerGenerator,
    parse_amount,
    parse_date,
    COMBINED_HEADERS,
    TARGET_SOURCES,
    DATE_START,
    DATE_END,
)


class TestParseAmount:
    """测试 parse_amount 静态方法"""

    def test_none(self):
        assert parse_amount(None) == 0.0

    def test_integer_string(self):
        assert parse_amount("1000") == 1000.0

    def test_float_string(self):
        assert parse_amount("1,700.50") == 1700.5

    def test_fullwidth_comma(self):
        assert parse_amount("1，000.00") == 1000.0

    def test_empty_string(self):
        assert parse_amount("") == 0.0

    def test_invalid_string(self):
        assert parse_amount("abc") == 0.0

    def test_int_input(self):
        assert parse_amount(500) == 500.0

    def test_float_input(self):
        assert parse_amount(123.45) == 123.45


class TestParseDate:
    """测试 parse_date 静态方法"""

    def test_none(self):
        assert parse_date(None) is None

    def test_empty(self):
        assert parse_date("") is None

    def test_dash_format(self):
        result = parse_date("2026-01-15")
        assert result == datetime(2026, 1, 15)

    def test_slash_format(self):
        result = parse_date("2026/01/15")
        assert result == datetime(2026, 1, 15)

    def test_dot_format(self):
        result = parse_date("2026.01.15")
        assert result == datetime(2026, 1, 15)

    def test_invalid_format(self):
        assert parse_date("2026年1月15日") is None


class TestConstants:
    """测试模块常量"""

    def test_target_sources(self):
        assert "合同付款单" in TARGET_SOURCES
        assert "合同分摊付款单" in TARGET_SOURCES
        assert "付款单" in TARGET_SOURCES

    def test_date_range(self):
        assert DATE_START == datetime(2026, 1, 1)
        assert DATE_END == datetime(2026, 6, 30)

    def test_combined_headers_has_amount(self):
        fields = [h[0] for h in COMBINED_HEADERS]
        assert "applied_payment_amount" in fields
        assert "document_no" in fields
        assert "business_source" in fields

    def test_combined_headers_format(self):
        for entry in COMBINED_HEADERS:
            assert len(entry) == 3  # (field, display, width)


class TestLoadAndFilter:
    """测试 CombinedLedgerGenerator.load_and_filter"""

    def test_filters_by_source(self, tmp_path):
        """只保留目标业务来源（含差旅报销单）"""
        raw = tmp_path / "raw.json"
        raw.write_text(json.dumps([
            {"business_source": "合同付款单", "status": "已入账", "actual_payment_date": "2026-03-01"},
            {"business_source": "差旅报销单", "status": "已入账", "actual_payment_date": "2026-03-01"},
            {"business_source": "其他单据", "status": "已入账", "actual_payment_date": "2026-03-01"},
        ]), encoding="utf-8")
        gen = CombinedLedgerGenerator(output_dir=tmp_path)
        result = gen.load_and_filter(raw)
        # 差旅报销单现在是目标来源，应保留
        assert len(result) == 2
        assert result[0]["business_source"] == "合同付款单"
        assert result[1]["business_source"] == "差旅报销单"

    def test_filters_by_status(self):
        """只保留已入账记录"""
        gen = CombinedLedgerGenerator()
        mock_data = [
            {"business_source": "付款单", "status": "已入账", "actual_payment_date": "2026-03-01"},
            {"business_source": "付款单", "status": "审批中", "actual_payment_date": "2026-03-01"},
        ]
        with patch("builtins.open", MagicMock()):
            with patch("json.load", return_value=mock_data):
                result = gen.load_and_filter(Path("dummy"))
        assert len(result) == 1
        assert result[0]["status"] == "已入账"

    def test_filters_by_date_range(self):
        """只保留日期范围内的记录"""
        gen = CombinedLedgerGenerator()
        mock_data = [
            {"business_source": "付款单", "status": "已入账", "actual_payment_date": "2026-01-15"},
            {"business_source": "付款单", "status": "已入账", "actual_payment_date": "2025-12-31"},  # 超出范围
            {"business_source": "付款单", "status": "已入账", "actual_payment_date": "2026-07-01"},  # 超出范围
        ]
        with patch("builtins.open", MagicMock()):
            with patch("json.load", return_value=mock_data):
                result = gen.load_and_filter(Path("dummy"))
        assert len(result) == 1
        assert result[0]["actual_payment_date"] == "2026-01-15"

    def test_sorts_by_source_then_date(self):
        """按业务来源+日期排序"""
        gen = CombinedLedgerGenerator()
        mock_data = [
            {"business_source": "付款单", "status": "已入账", "actual_payment_date": "2026-03-01"},
            {"business_source": "合同付款单", "status": "已入账", "actual_payment_date": "2026-02-01"},
            {"business_source": "合同付款单", "status": "已入账", "actual_payment_date": "2026-01-01"},
        ]
        with patch("builtins.open", MagicMock()):
            with patch("json.load", return_value=mock_data):
                result = gen.load_and_filter(Path("dummy"))
        # 合同付款单排在付款单前面
        assert result[0]["business_source"] == "合同付款单"
        assert result[0]["actual_payment_date"] == "2026-01-01"
        assert result[-1]["business_source"] == "付款单"

    def test_adds_project_name(self):
        """补充项目名称"""
        gen = CombinedLedgerGenerator()
        mock_data = [
            {"business_source": "付款单", "status": "已入账",
             "actual_payment_date": "2026-03-01", "company_code": "90000"},
        ]
        with patch("builtins.open", MagicMock()):
            with patch("json.load", return_value=mock_data):
                result = gen.load_and_filter(Path("dummy"))
        assert "示例" in result[0]["project_name"]


class TestFindLatestRawData:
    """测试 _find_latest_raw_data"""

    def test_raises_when_no_files(self, tmp_path):
        gen = CombinedLedgerGenerator(output_dir=tmp_path)
        with pytest.raises(FileNotFoundError):
            gen._find_latest_raw_data()

    def test_returns_latest(self, tmp_path):
        """返回修改时间最新的文件"""
        import time
        f1 = tmp_path / "原始数据_20260101_000000.json"
        f2 = tmp_path / "原始数据_20260201_000000.json"
        f1.write_text("[]", encoding="utf-8")
        time.sleep(0.1)
        f2.write_text("[]", encoding="utf-8")
        gen = CombinedLedgerGenerator(output_dir=tmp_path)
        result = gen._find_latest_raw_data()
        assert result == f2
