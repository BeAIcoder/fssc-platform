"""BIP凭证打印最终版 - 统一、健壮的凭证打印解决方案

整合各版本优点，解决所有已知问题：
  1. 智能导航（自动+手动 fallback）
  2. 递归frame定位（缓存机制）
  3. 打印按钮点击修复（隐藏浮层+force+JS回退）
  4. 弹窗彻底关闭（ESC+JS+移除浮层）
  5. PDF保存修复（验证大小+截图备选）
  6. 断点续打、详细日志、错误重试

架构（2026-07-17 阶段 3 mixin 拆分）：
  bip_print_final.py — BIPPrinter 主类（继承 3 个 mixin）+ main()
  bip_printer/navigation.py — BIPNavigationMixin（生命周期+登录+导航+frame）
  bip_printer/query.py — BIPQueryMixin（期间+账簿+搜索+分页）
  bip_printer/printing.py — BIPPrintingMixin（打印+PDF提取+断点续打）
  bip_printer/models.py — VoucherRecord 数据模型
  bip_printer/constants.py — DOM 选择器常量
  bip_printer/utils.py — PDF验证/数据加载/日志

用法:
  python bip_print_final.py          # 打印所有匹配凭证
  python bip_print_final.py --headless  # 无头模式
"""

from __future__ import annotations

import asyncio
import os
import sys
from typing import Optional

from dotenv import load_dotenv
from playwright.async_api import async_playwright, Page, Frame, Browser, BrowserContext, Playwright

# ── 环境配置 ──
load_dotenv(override=True)

BIP_URL = os.getenv("BIP_URL", "https://REDACTED_DOMAIN:18021/#/")
BIP_USERNAME = os.getenv("BIP_USERNAME", "REDACTED_PHONE")
BIP_PASSWORD = os.getenv("BIP_PASSWORD")
if not BIP_PASSWORD:
    raise RuntimeError(
        "缺少环境变量 BIP_PASSWORD，请在项目根目录 .env 中配置；"
        "已移除硬编码默认密码（原 'REDACTED_PASSWORD'），禁止再写回源码。"
    )

import config
from bip_printer.models import VoucherRecord, BOOK_SHORT_MAP as _BOOK_SHORT_MAP
from bip_printer.constants import (
    VOUCHER_KEYWORDS, BILLCODE_SELECTORS, SEARCH_SELECTORS, PRINT_SELECTORS,
)
from bip_printer.utils import (
    extract_number as _extract_number,
    verify_pdf_content as _verify_pdf_content,
    log as _log,
)
from bip_printer.navigation import BIPNavigationMixin
from bip_printer.query import BIPQueryMixin
from bip_printer.printing import BIPPrintingMixin

OUTPUT_DIR = config.OUTPUT_DIR
MATCH_FILE = config.V2_MATCH_FILE
PDF_DIR = config.BIP_PDF_DIR
PDF_DIR.mkdir(parents=True, exist_ok=True)

# ── 加载匹配数据（薄壳）──
def _load_matched_vouchers():
    from bip_printer.utils import load_matched_vouchers
    return load_matched_vouchers(MATCH_FILE)


# ── BIPPrinter 主类（继承 3 个 mixin，仅保留初始化和静态方法）──
class BIPPrinter(BIPNavigationMixin, BIPQueryMixin, BIPPrintingMixin):
    """BIP凭证打印器 - 最终版

    架构：BIPPrinter 继承 3 个 mixin（导航/查询/打印），
    各 mixin 方法通过 self 共享状态，主类仅保留 __init__ 和 _preprocess_captcha。
    """

    def __init__(self, headless: bool = False):
        self.headless = headless
        self.playwright: Optional[Playwright] = None
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None
        self.main_page: Optional[Page] = None
        self._new_page_event = asyncio.Event()
        self._pending_new_page: Optional[Page] = None
        self._frame_cache: Optional[Frame] = None
        self._frame_cache_page: Optional[Page] = None
        self._period_filter: str = ""       # 期间过滤，如"2026-03"
        self._period_filter_set: bool = False  # 是否启用期间过滤
        self._search_interceptor_registered: bool = False  # 搜索API拦截器是否已注册
        self._search_route_handler: Optional[object] = None  # route handler引用(用于unroute)
        self._precise_rangeperiod: str = ""  # 精确期间值，如"2026-03,2026-03,0"

    # ── 生命周期 ──


    @staticmethod
    def _preprocess_captcha(image_bytes: bytes) -> list[bytes]:
        """对验证码图片进行多策略预处理（移植自auth.py）。"""
        from PIL import Image, ImageOps, ImageFilter
        import io

        img = Image.open(io.BytesIO(image_bytes))
        gray = img.convert("L")
        results: list[bytes] = []

        # 策略1: 自动对比度增强 + 二值化
        enhanced = ImageOps.autocontrast(gray, cutoff=1)
        binary1 = enhanced.point(lambda p: 255 if p > 128 else 0, mode="1")
        output1 = io.BytesIO()
        binary1.save(output1, format="PNG")
        results.append(output1.getvalue())

        # 策略2: 中值滤波去噪 + 二值化
        denoised = gray.filter(ImageFilter.MedianFilter(size=3))
        binary2 = denoised.point(lambda p: 255 if p > 130 else 0, mode="1")
        output2 = io.BytesIO()
        binary2.save(output2, format="PNG")
        results.append(output2.getvalue())

        # 策略3: 形态学开运算 + 二值化
        opened = gray.filter(ImageFilter.MinFilter(size=3)).filter(ImageFilter.MaxFilter(size=3))
        binary3 = opened.point(lambda p: 255 if p > 135 else 0, mode="1")
        output3 = io.BytesIO()
        binary3.save(output3, format="PNG")
        results.append(output3.getvalue())

        return results



async def main():
    import argparse

    parser = argparse.ArgumentParser(description="BIP凭证打印工具")
    parser.add_argument("--headless", action="store_true", help="无头模式（不推荐）")
    parser.add_argument("--book", type=str, default="", help="只打印指定账簿，如 --book 金湾 或 --book 金湾,茶溪（逗号分隔）")
    parser.add_argument("--test-one", action="store_true", help="测试模式：每个账簿只打印1条凭证验证算法，不批量")
    args = parser.parse_args()

    printer = BIPPrinter(headless=args.headless)
    results = await printer.run(book_filter=args.book, test_one=args.test_one)

    # 输出最终结果
    print(f"\n{'=' * 70}")
    print(f"最终统计: 成功={results['success']}, 失败={results['failed']}, 跳过={results['skipped']}, 总计={results['total']}")
    print(f"{'=' * 70}")


if __name__ == "__main__":
    asyncio.run(main())
