#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
报告生成工具包 - utils/report_utils.py
========================================

Excel报告生成、统计汇总、颜色样式等工具函数。

依赖: openpyxl, pathlib

用法:
    from utils.report_utils import ReportGenerator, ColorScheme

作者: AI Agent
日期: 2026-07-17
版本: 1.0
"""

from pathlib import Path

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter


class ColorScheme:
    """常用颜色样式定义。"""

    # 填充色
    GREEN = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    RED = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
    YELLOW = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
    HEADER_BG = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")

    # 字体
    HEADER_FONT = Font(bold=True, color="FFFFFF")
    BOLD = Font(bold=True)


def write_header_row(ws, headers: list[str], start_row: int = 1) -> None:
    """写入表头行并应用样式。

    Args:
        ws: 工作表对象
        headers: 表头列表
        start_row: 起始行号（默认第1行）
    """
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=start_row, column=col, value=h)
        cell.font = ColorScheme.HEADER_FONT
        cell.fill = ColorScheme.HEADER_BG
        cell.alignment = Alignment(horizontal="center")


def set_column_widths(ws, widths: list[int | float]) -> None:
    """设置列宽。

    Args:
        ws: 工作表对象
        widths: 列宽列表
    """
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def color_cell_by_status(ws, row: int, col: int, status: bool) -> None:
    """根据状态给单元格上色。

    Args:
        ws: 工作表对象
        row: 行号
        col: 列号
        status: True=绿色, False=红色
    """
    cell = ws.cell(row=row, column=col)
    cell.fill = ColorScheme.GREEN if status else ColorScheme.RED


def add_summary_sheet(
    wb,
    sheet_name: str,
    stats: list[list],
) -> None:
    """添加统计汇总Sheet。

    Args:
        wb: 工作簿对象
        sheet_name: Sheet名称
        stats: 统计数据列表，每项为 [标题, 数值]
    """
    ws = wb.create_sheet(sheet_name)
    for row_data in stats:
        ws.append(row_data)


class ReportGenerator:
    """报告生成器基类。"""

    def __init__(self, output_path: Path):
        self.output_path = output_path
        self.wb = openpyxl.Workbook()
        self.ws = self.wb.active

    def write_header(self, headers: list[str]) -> None:
        """写入表头。"""
        write_header_row(self.ws, headers)

    def set_column_widths(self, widths: list[int | float]) -> None:
        """设置列宽。"""
        set_column_widths(self.ws, widths)

    def freeze_panes(self, cell: str = "B2") -> None:
        """冻结窗格。"""
        self.ws.freeze_panes = cell

    def add_summary_sheet(self, sheet_name: str, stats: list[list]) -> None:
        """添加统计Sheet。"""
        add_summary_sheet(self.wb, sheet_name, stats)

    def save(self) -> None:
        """保存工作簿。"""
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.wb.save(str(self.output_path))
        self.wb.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.save()


def print_summary_report(
    title: str,
    metrics: list[tuple[str, any]],
    separator: str = "=",
    width: int = 60,
) -> None:
    """打印控制台摘要报告。

    Args:
        title: 报告标题
        metrics: 指标列表，每项为 (名称, 值)
        separator: 分隔符
        width: 分隔线宽度
    """
    print("\n" + separator * width)
    print(f"  {title}")
    print(separator * width)
    for name, value in metrics:
        print(f"  {name:<20} {value}")
    print(separator * width)


def format_percentage(numerator: int, denominator: int) -> str:
    """格式化百分比。

    Args:
        numerator: 分子
        denominator: 分母

    Returns:
        百分比字符串（如 "95.5%"）
    """
    if denominator == 0:
        return "0.0%"
    return f"{numerator / denominator * 100:.1f}%"
