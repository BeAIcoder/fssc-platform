"""bip_printer 包 —— BIP 凭证打印的子模块集合。

从 bip_print_final.py 提取的数据模型、常量、工具函数。
bip_print_final.py 保留 BIPPrinter 主类和 main() 入口。
"""
from bip_printer.models import VoucherRecord, BOOK_SHORT_MAP
from bip_printer.constants import (
    VOUCHER_KEYWORDS,
    BILLCODE_SELECTORS,
    SEARCH_SELECTORS,
    PRINT_SELECTORS,
)
from bip_printer.utils import (
    extract_number,
    verify_pdf_content,
    load_matched_vouchers,
    log,
)

__all__ = [
    "VoucherRecord",
    "BOOK_SHORT_MAP",
    "VOUCHER_KEYWORDS",
    "BILLCODE_SELECTORS",
    "SEARCH_SELECTORS",
    "PRINT_SELECTORS",
    "extract_number",
    "verify_pdf_content",
    "load_matched_vouchers",
    "log",
]
