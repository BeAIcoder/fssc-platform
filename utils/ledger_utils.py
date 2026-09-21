#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
台账工具包 - utils/ledger_utils.py
=====================================

统一台账读取、金额转换、文件名清理等工具函数。

依赖: openpyxl, pathlib

用法:
    from utils.ledger_utils import load_ledger_records, to_float, safe_filename

作者: AI Agent
日期: 2026-07-17
版本: 1.0
"""

import re
from pathlib import Path

import openpyxl


def load_ledger_records(
    directory: Path,
    header_row: int = 2,      # 第3行（0-based index=2）
    data_start_row: int = 3,  # 第4行起
) -> list[dict]:
    """读取台账Excel文件，返回统一的记录列表。

    读取规则:
    - 遍历目录下所有 .xlsx 文件
    - 读取每个文件的所有Sheet
    - header_row 指定表头行（默认第3行）
    - data_start_row 指定数据起始行（默认第4行）
    - 跳过包含"小计"/"合计"/"总计"的汇总行
    - 过滤无"单据编号"的记录

    Args:
        directory: 台账Excel所在目录
        header_row: 表头行索引（0-based，默认2）
        data_start_row: 数据起始行索引（0-based，默认3）

    Returns:
        记录列表，每条记录为 dict，包含原始字段 + _source_file + _sheet_name
    """
    records = []
    
    if not directory.exists():
        return records

    for excel_path in sorted(directory.glob("*.xlsx")):
        try:
            wb = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                rows = list(ws.iter_rows(min_row=1, values_only=True))
                
                if len(rows) <= header_row:
                    continue

                headers = [str(h).strip() if h else "" for h in rows[header_row]]
                
                for row in rows[data_start_row:]:
                    if not row or not row[0]:
                        continue
                    
                    first_cell = str(row[0]).strip() if row[0] else ""
                    if "小计" in first_cell or "合计" in first_cell or "总计" in first_cell:
                        continue

                    record = {}
                    for i, h in enumerate(headers):
                        if h and i < len(row):
                            record[h] = row[i]

                    if not record.get("单据编号"):
                        continue

                    record["_source_file"] = excel_path.name
                    record["_sheet_name"] = sheet_name
                    records.append(record)
            
            wb.close()
        except Exception:
            # 单个文件读取失败不影响整体
            continue

    return records


def to_float(val, default: float = 0.0) -> float:
    """安全转换为浮点数。

    支持格式:
    - 直接数字: 31745.15
    - 千分位: 31,745.15
    - 人民币符号: ¥31,745.15 / ￥31,745.15（半角与全角均支持）
    - 全角逗号: 31，745.15
    - 中文单位: 31745.15元
    - None/空字符串/非法 → default

    Args:
        val: 要转换的值
        default: 转换失败时的默认值

    Returns:
        转换后的浮点数
    """
    try:
        if val is None:
            return default
        if isinstance(val, (int, float)):
            result = float(val)
        else:
            s = (str(val)
                 .replace(",", "").replace("，", "")
                 .replace("￥", "").replace("¥", "")
                 .replace("元", "").strip())
            if not s or s.lower() == "nan":
                return default
            result = float(s)
        # NaN/Inf 视为无效
        if result != result or result in (float("inf"), float("-inf")):
            return default
        return result
    except (ValueError, TypeError):
        return default


def safe_filename(name: str, max_len: int = 30) -> str:
    """清理文件名中的非法字符，截断超长字符串。

    Args:
        name: 原始文件名
        max_len: 最大长度

    Returns:
        安全的文件名
    """
    name = re.sub(r'[\\/:*?"<>|]', '_', name).strip()
    # 防路径穿越：剥离目录成分，拒绝 .. / . / 空名
    name = name.replace("..", "_")
    name = name.rstrip(". ")
    if not name:
        name = "_"
    return name[:max_len] if len(name) > max_len else name


def safe_path_component(name: str, max_len: int = 100) -> str:
    """清理用作路径单段（目录名）的字符串，防路径穿越。

    与 safe_filename 的区别：用于目录段，长度上限更宽，
    且强制保证结果不含路径分隔符与上级引用。
    """
    return safe_filename(name, max_len=max_len)


def resolve_under(root, *parts):
    """在 root 下拼接路径并验证结果仍在 root 内（防路径穿越）。

    Args:
        root: 根目录（Path 或 str）
        parts: 路径段，逐段经 safe_path_component 清洗

    Returns:
        Path: 校验通过的绝对路径

    Raises:
        ValueError: 解析结果逃逸出 root
    """
    from pathlib import Path as _P

    root_p = _P(root).resolve()
    cleaned = [safe_path_component(str(p)) for p in parts]
    target = root_p.joinpath(*cleaned).resolve()
    if target != root_p and root_p not in target.parents:
        raise ValueError(f"路径逃逸根目录: {parts!r} -> {target}")
    return target


def format_amount(amount: float, with_unit: bool = True) -> str:
    """格式化金额显示。

    Args:
        amount: 金额
        with_unit: 是否包含"元"单位

    Returns:
        格式化后的金额字符串
    """
    if with_unit:
        return f"{amount:.2f}元"
    return f"{amount:.2f}"


def is_summary_row(first_cell: str) -> bool:
    """判断是否为汇总行（小计/合计/总计）。

    Args:
        first_cell: 行首单元格内容

    Returns:
        是否为汇总行
    """
    return "小计" in first_cell or "合计" in first_cell or "总计" in first_cell


def build_doc_no_index(records: list[dict]) -> dict[str, dict]:
    """构建以单据编号为key的索引。

    Args:
        records: 记录列表

    Returns:
        {单据编号: 记录字典}
    """
    index = {}
    for record in records:
        doc_no = str(record.get("单据编号", "")).strip()
        if doc_no:
            index[doc_no] = record
    return index
