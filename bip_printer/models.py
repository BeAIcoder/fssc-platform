"""bip_printer.models —— 凭证记录数据模型与账簿映射。

从 bip_print_final.py 提取（2026-07-17 阶段 3 安全清理）。
纯数据类，无外部依赖。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, runtime_checkable, TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.async_api import Page, BrowserContext, Browser, Playwright, Frame

# 账簿全称→简称映射（统一引用 config 单一数据源，re-export for bip_printer.__init__）
from config import BOOK_FULL_TO_SHORT as BOOK_SHORT_MAP
BOOK_SHORT_MAP = BOOK_SHORT_MAP  # re-export


@dataclass
class VoucherRecord:
    """凭证记录"""
    period: str
    voucher_no: str
    bill_no: str = ""
    payee: str = ""
    amount: float = 0.0
    entry_date: str = ""
    book_short: str = ""  # 账簿简称: 金湾/茶溪/园洲/示例
    book_full: str = ""   # 账簿全称

    @property
    def save_name(self) -> str:
        """生成保存文件名（含账簿前缀以避免跨账簿重名）"""
        if self.book_short:
            return f"{self.book_short}_{self.period}_{self.voucher_no}".replace("/", "_")
        return f"{self.period}_{self.voucher_no}".replace("/", "_")

    @property
    def legacy_save_name(self) -> str:
        """旧格式文件名（无账簿前缀，用于向后兼容断点续打）"""
        return f"{self.period}_{self.voucher_no}".replace("/", "_")


@runtime_checkable
class BIPPrinterProtocol(Protocol):
    """BIP Printer Mixin 共享状态协议。"""

    main_page: "Page"
    context: "BrowserContext"
    browser: "Browser"
    playwright: "Playwright"
    headless: bool
    _frame_cache: Optional["Frame"]
    _frame_cache_page: Optional["Page"]
    _period_filter: str
    _search_interceptor_registered: bool
    _precise_rangeperiod: str
