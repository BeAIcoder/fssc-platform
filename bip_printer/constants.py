"""bip_printer.constants —— BIP 页面 DOM 选择器常量。

从 bip_print_final.py 提取（2026-07-17 阶段 3 安全清理）。
这些常量在 BIPPrinter 类的导航/查询/打印方法中被引用。
"""
from __future__ import annotations

# 凭证查询页面的特征关键词（用于frame检测）
VOUCHER_KEYWORDS: list[str] = [
    "bd_voucherlist",
    "billcode",
    "凭证查询",
    "凭证号",
    "会计期间",
    "AcPrintOp",
    "emptyNoQuery",
    "voucherlist",
    "yonbip-fi-eglinputbi",
    'fieldid="bd_voucher',
    "voucherno",
    "voucherNo",
]

# 凭证号输入框选择器（按优先级）
BILLCODE_SELECTORS: list[str] = [
    '[fieldid="bd_voucherlist|billcode"]',
    '#yonbip-fi-eglinputbi',
    'input[placeholder*="1,3,10"]',
    'input[placeholder*="凭证"]',
]

# 搜索按钮选择器
# 注意：emptyNoQuery 是"空号查询"按钮，不是搜索按钮！
# BIP凭证查询的正确搜索方式：填入凭证号后按Enter键
# 如果需要点击按钮，应查找"搜索"文本按钮
SEARCH_SELECTORS: list[str] = [
    'button:has-text("搜索")',
    'button:has-text("查询")',
    '[class*="search"]:has-text("搜")',
    '[class*="query"]:has-text("查")',
]

# 打印按钮选择器
PRINT_SELECTORS: list[str] = [
    '[fieldid="bd_voucherlist|AcPrintOp_btn"]',
    '#dropdownbuttonAcPrintOp',
    '[fieldid*="AcPrintOp"]',
    'button:has-text("打印")',
]
