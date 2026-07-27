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

# ── 批量打印参数 ──────────────────────────────────────────────
# BIP 单页最大行数（全选只选当前页）
BIP_PAGE_LIMIT: int = 50

# 翻页后等待页面渲染的秒数
SLEEP_AFTER_PAGE_TURN: float = 1.0

# 搜索后等待结果加载的秒数
SLEEP_AFTER_SEARCH: float = 2.0

# 点击打印按钮后等待预览生成的秒数
SLEEP_AFTER_PRINT_CLICK: float = 5.0

# 全选checkbox后等待UI响应的秒数
SLEEP_AFTER_SELECT_ALL: float = 1.0

# PDF下载超时：自适应超时 = BATCH_PDF_TIMEOUT_MIN + cb_count * BATCH_PDF_TIMEOUT_PER_VOUCHER
BATCH_PDF_TIMEOUT_MIN: int = 60
BATCH_PDF_TIMEOUT_PER_VOUCHER: int = 2

# 磁盘空间阈值（字节）
DISK_SPACE_WARN_BYTES: int = 500 * 1024 * 1024   # 500 MB
DISK_SPACE_CRITICAL_BYTES: int = 100 * 1024 * 1024  # 100 MB

# ---- 超时与等待 ----
PDF_DOWNLOAD_TIMEOUT_S: int = 60            # 单条凭证 PDF 下载超时（秒）
PDF_BATCH_TIMEOUT_PER_VOUCHER_S: int = 2    # 批量打印每条额外超时（秒）
PAGE_NAVIGATE_WAIT_S: int = 2               # 翻页后等待加载（秒）
BATCH_PRINT_WAIT_S: int = 30                # 批量打印后浏览器保持打开（秒）
MIN_DISK_FREE_MB: int = 500                 # 最低磁盘剩余空间（MB）

# ---- 重试 ----
SINGLE_VOUCHER_MAX_RETRIES: int = 3         # 单条凭证最大重试次数
