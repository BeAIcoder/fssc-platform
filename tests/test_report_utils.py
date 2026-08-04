"""utils/report_utils.py 测试 — Excel报告生成工具。"""

import pytest
from pathlib import Path
from unittest.mock import MagicMock
import openpyxl

from utils.report_utils import (
    ColorScheme,
    write_header_row,
    set_column_widths,
    color_cell_by_status,
    add_summary_sheet,
    ReportGenerator,
    print_summary_report,
    format_percentage,
)


class TestColorScheme:
    """颜色样式定义"""

    def test_green_fill(self):
        assert ColorScheme.GREEN is not None

    def test_red_fill(self):
        assert ColorScheme.RED is not None

    def test_header_font_bold(self):
        assert ColorScheme.HEADER_FONT.bold is True


class TestWriteHeaderRow:
    """表头写入"""

    def test_write_headers(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        write_header_row(ws, ["序号", "名称", "金额"])
        assert ws.cell(row=1, column=1).value == "序号"
        assert ws.cell(row=1, column=2).value == "名称"
        assert ws.cell(row=1, column=3).value == "金额"
        wb.close()

    def test_header_style_applied(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        write_header_row(ws, ["测试"])
        cell = ws.cell(row=1, column=1)
        assert cell.font.bold is True
        assert cell.fill.fill_type == "solid"
        wb.close()

    def test_custom_start_row(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        write_header_row(ws, ["A", "B"], start_row=3)
        assert ws.cell(row=3, column=1).value == "A"
        assert ws.cell(row=2, column=1).value is None
        wb.close()


class TestSetColumnWidths:
    """列宽设置"""

    def test_set_widths(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        set_column_widths(ws, [10, 20, 30])
        assert ws.column_dimensions["A"].width == 10
        assert ws.column_dimensions["B"].width == 20
        assert ws.column_dimensions["C"].width == 30
        wb.close()


class TestColorCellByStatus:
    """单元格上色"""

    def test_green_for_pass(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.cell(row=1, column=1, value="pass")
        color_cell_by_status(ws, 1, 1, True)
        assert ws.cell(row=1, column=1).fill == ColorScheme.GREEN
        wb.close()

    def test_red_for_fail(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.cell(row=1, column=1, value="fail")
        color_cell_by_status(ws, 1, 1, False)
        assert ws.cell(row=1, column=1).fill == ColorScheme.RED
        wb.close()


class TestAddSummarySheet:
    """统计汇总Sheet"""

    def test_add_sheet(self):
        wb = openpyxl.Workbook()
        add_summary_sheet(wb, "统计", [["总计", 100], ["通过", 95]])
        assert "统计" in wb.sheetnames
        ws = wb["统计"]
        assert ws.cell(row=1, column=1).value == "总计"
        assert ws.cell(row=1, column=2).value == 100
        wb.close()


class TestReportGenerator:
    """报告生成器"""

    def test_create_and_save(self, tmp_path):
        path = tmp_path / "test_report.xlsx"
        with ReportGenerator(path) as rg:
            rg.write_header(["序号", "名称"])
            rg.set_column_widths([10, 20])
            rg.freeze_panes("A2")
        assert path.exists()

    def test_context_manager_saves(self, tmp_path):
        path = tmp_path / "ctx_report.xlsx"
        rg = ReportGenerator(path)
        rg.write_header(["A"])
        rg.__exit__(None, None, None)
        assert path.exists()


class TestPrintSummaryReport:
    """控制台摘要"""

    def test_output_contains_title(self, capsys):
        print_summary_report("测试报告", [("通过", 100), ("失败", 0)])
        captured = capsys.readouterr()
        assert "测试报告" in captured.out
        assert "通过" in captured.out
        assert "100" in captured.out


class TestFormatPercentage:
    """百分比格式化"""

    def test_normal(self):
        assert format_percentage(95, 100) == "95.0%"

    def test_zero_denominator(self):
        assert format_percentage(10, 0) == "0.0%"

    def test_half(self):
        assert format_percentage(1, 2) == "50.0%"

    def test_rounding(self):
        assert format_percentage(1, 3) == "33.3%"

    def test_over_100(self):
        assert format_percentage(150, 100) == "150.0%"
