"""utils/ledger_utils.py 测试 — 台账工具函数。"""

import pytest
from pathlib import Path
import openpyxl

from utils.ledger_utils import (
    to_float,
    safe_filename,
    format_amount,
    is_summary_row,
    build_doc_no_index,
    load_ledger_records,
)


class TestToFloat:
    """金额转换"""

    def test_plain_number(self):
        assert to_float("31745.15") == 31745.15

    def test_int(self):
        assert to_float(100) == 100.0

    def test_float(self):
        assert to_float(99.5) == 99.5

    def test_thousands_separator(self):
        assert to_float("31,745.15") == 31745.15

    def test_full_width_comma(self):
        assert to_float("31，745.15") == 31745.15

    def test_yen_symbol_half(self):
        assert to_float("¥31745.15") == 31745.15

    def test_yen_symbol_full(self):
        assert to_float("￥31745.15") == 31745.15

    def test_yuan_unit(self):
        assert to_float("31745.15元") == 31745.15

    def test_none(self):
        assert to_float(None) == 0.0

    def test_empty_string(self):
        assert to_float("") == 0.0

    def test_invalid_string(self):
        assert to_float("abc") == 0.0

    def test_custom_default(self):
        assert to_float("abc", default=-1.0) == -1.0

    def test_combined_symbols(self):
        assert to_float("¥31,745.15元") == 31745.15


class TestSafeFilename:
    """文件名清理"""

    def test_plain_name(self):
        assert safe_filename("test_file") == "test_file"

    def test_backslash(self):
        assert safe_filename("a\\b") == "a_b"

    def test_slash(self):
        assert safe_filename("a/b") == "a_b"

    def test_colon(self):
        assert safe_filename("a:b") == "a_b"

    def test_asterisk(self):
        assert safe_filename("a*b") == "a_b"

    def test_question_mark(self):
        assert safe_filename("a?b") == "a_b"

    def test_quotes(self):
        assert safe_filename('a"b<c>d|e') == "a_b_c_d_e"

    def test_max_length(self):
        long_name = "a" * 100
        result = safe_filename(long_name, max_len=30)
        assert len(result) == 30

    def test_short_name_not_truncated(self):
        assert safe_filename("short", max_len=30) == "short"


class TestFormatAmount:
    """金额格式化"""

    def test_with_unit(self):
        assert format_amount(1234.5) == "1234.50元"

    def test_without_unit(self):
        assert format_amount(1234.5, with_unit=False) == "1234.50"

    def test_zero(self):
        assert format_amount(0) == "0.00元"

    def test_negative(self):
        assert format_amount(-100.5) == "-100.50元"


class TestIsSummaryRow:
    """汇总行判断"""

    def test_subtotal(self):
        assert is_summary_row("小计") is True

    def test_total(self):
        assert is_summary_row("合计") is True

    def test_grand_total(self):
        assert is_summary_row("总计") is True

    def test_normal_row(self):
        assert is_summary_row("90000TE0226052000001") is False

    def test_contains_subtotal(self):
        assert is_summary_row("本页小计") is True

    def test_empty(self):
        assert is_summary_row("") is False


class TestBuildDocNoIndex:
    """单据编号索引构建"""

    def test_build_index(self):
        records = [
            {"单据编号": "DOC001", "金额": 100},
            {"单据编号": "DOC002", "金额": 200},
        ]
        index = build_doc_no_index(records)
        assert len(index) == 2
        assert index["DOC001"]["金额"] == 100
        assert index["DOC002"]["金额"] == 200

    def test_empty_records(self):
        assert build_doc_no_index([]) == {}

    def test_skip_empty_doc_no(self):
        records = [{"单据编号": "", "金额": 100}, {"单据编号": "DOC001", "金额": 200}]
        index = build_doc_no_index(records)
        assert len(index) == 1

    def test_strip_whitespace(self):
        records = [{"单据编号": "  DOC001  ", "金额": 100}]
        index = build_doc_no_index(records)
        assert "DOC001" in index

    def test_duplicate_last_wins(self):
        records = [
            {"单据编号": "DOC001", "金额": 100},
            {"单据编号": "DOC001", "金额": 200},
        ]
        index = build_doc_no_index(records)
        assert index["DOC001"]["金额"] == 200


class TestLoadLedgerRecords:
    """台账文件读取"""

    def _create_test_excel(self, path: Path):
        wb = openpyxl.Workbook()
        ws = wb.active
        # Row 1: title
        ws.append(["台账标题"])
        # Row 2: empty
        ws.append([])
        # Row 3: headers (header_row=2 in 0-based)
        ws.append(["单据编号", "金额", "状态"])
        # Row 4+: data
        ws.append(["DOC001", 1000, "已入账"])
        ws.append(["DOC002", 2000, "已入账"])
        # Summary row to skip
        ws.append(["小计", 3000, ""])
        wb.save(path)
        wb.close()

    def test_read_records(self, tmp_path):
        path = tmp_path / "test.xlsx"
        self._create_test_excel(path)
        records = load_ledger_records(tmp_path, header_row=2, data_start_row=3)
        assert len(records) == 2
        assert records[0]["单据编号"] == "DOC001"
        assert records[0]["金额"] == 1000
        assert records[1]["单据编号"] == "DOC002"

    def test_summary_row_skipped(self, tmp_path):
        path = tmp_path / "test.xlsx"
        self._create_test_excel(path)
        records = load_ledger_records(tmp_path, header_row=2, data_start_row=3)
        assert len(records) == 2  # 小计行被跳过

    def test_source_file_recorded(self, tmp_path):
        path = tmp_path / "test.xlsx"
        self._create_test_excel(path)
        records = load_ledger_records(tmp_path, header_row=2, data_start_row=3)
        assert records[0]["_source_file"] == "test.xlsx"

    def test_empty_directory(self, tmp_path):
        records = load_ledger_records(tmp_path)
        assert records == []

    def test_nonexistent_directory(self, tmp_path):
        records = load_ledger_records(tmp_path / "nonexistent")
        assert records == []
