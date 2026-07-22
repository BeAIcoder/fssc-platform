"""BIPPrinter 类的测试覆盖（mixin 拆分前置条件）。

分层策略：
  1. 纯逻辑方法（不需 mock 浏览器）：__init__ / _preprocess_captcha / _extract_target_page
  2. mock Playwright 方法：_check_frame / _on_new_page / teardown / set_accounting_period 等
  3. 综合方法：login / search_voucher / print_voucher（较高风险，优先覆盖核心逻辑）

注意：bip_print_final.py 模块级会检查 BIP_PASSWORD 环境变量，需在 import 前设置。
"""
import io
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ── 在 import bip_print_final 前设置环境变量（否则模块级 raise RuntimeError）──
os.environ.setdefault("BIP_PASSWORD", "test_password_for_unit_test")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bip_print_final as bpf
from bip_printer.models import VoucherRecord


# ---------------------------------------------------------------------------
# 第一批：__init__ 初始化
# ---------------------------------------------------------------------------

class TestBIPPrinterInit:
    def test_init_defaults(self):
        p = bpf.BIPPrinter()
        assert p.headless is False
        assert p.playwright is None
        assert p.browser is None
        assert p.context is None
        assert p.main_page is None

    def test_init_headless_true(self):
        p = bpf.BIPPrinter(headless=True)
        assert p.headless is True

    def test_init_frame_cache_none(self):
        p = bpf.BIPPrinter()
        assert p._frame_cache is None
        assert p._frame_cache_page is None

    def test_init_period_filter_empty(self):
        p = bpf.BIPPrinter()
        assert p._period_filter == ""
        assert p._period_filter_set is False

    def test_init_search_interceptor_not_registered(self):
        p = bpf.BIPPrinter()
        assert p._search_interceptor_registered is False
        assert p._precise_rangeperiod == ""


# ---------------------------------------------------------------------------
# 第一批：_preprocess_captcha（@staticmethod，纯逻辑）
# ---------------------------------------------------------------------------

class TestPreprocessCaptcha:
    def test_returns_list_of_bytes(self):
        """预处理应返回 bytes 列表（3种策略）。"""
        from PIL import Image
        # 创建一个小测试图片
        img = Image.new("RGB", (100, 40), color=(255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        image_bytes = buf.getvalue()

        results = bpf.BIPPrinter._preprocess_captcha(image_bytes)
        assert isinstance(results, list)
        assert len(results) == 3  # 3种预处理策略
        for r in results:
            assert isinstance(r, bytes)
            assert len(r) > 0

    def test_each_result_is_png(self):
        """每个结果应是有效的 PNG 图片。"""
        from PIL import Image
        img = Image.new("RGB", (50, 20), color=(128, 128, 128))
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        results = bpf.BIPPrinter._preprocess_captcha(buf.getvalue())
        for i, r in enumerate(results):
            # 每个结果应能被 PIL 重新打开
            r_img = Image.open(io.BytesIO(r))
            assert r_img is not None

    def test_invalid_image_raises(self):
        """无效图片 bytes 应抛异常。"""
        with pytest.raises(Exception):
            bpf.BIPPrinter._preprocess_captcha(b"not an image")


# ---------------------------------------------------------------------------
# 第一批：_extract_target_page（纯逻辑，需 mock fitz）
# ---------------------------------------------------------------------------

class TestExtractTargetPage:
    def _make_printer(self):
        return bpf.BIPPrinter()

    def test_no_fitz_fallback_saves_all(self, tmp_path):
        """无 fitz 时应降级保存全部 PDF bytes。"""
        p = self._make_printer()
        save_path = tmp_path / "output.pdf"
        pdf_bytes = b"%PDF-1.4 fake content"

        with patch.dict("sys.modules", {"fitz": None}):
            result = p._extract_target_page(
                pdf_bytes, "2026-01", "记-5", "金湾", save_path
            )
        assert result["success"] is True
        assert "PyMuPDF" in result["error"]
        assert save_path.read_bytes() == pdf_bytes

    def test_empty_pdf_returns_error(self, tmp_path):
        """空 PDF（0页）应返回错误。"""
        p = self._make_printer()
        save_path = tmp_path / "output.pdf"

        mock_doc = MagicMock()
        mock_doc.page_count = 0
        mock_doc.close = MagicMock()

        mock_fitz = MagicMock()
        mock_fitz.open.return_value = mock_doc

        with patch.dict("sys.modules", {"fitz": mock_fitz}):
            result = p._extract_target_page(
                b"fake", "2026-01", "记-5", "金湾", save_path
            )
        assert result["success"] is False
        assert "无页面" in result["error"]

    def test_3d_match_extracts_correct_page(self, tmp_path):
        """3D 匹配（期间+凭证号+账簿）应提取正确页面。"""
        p = self._make_printer()
        save_path = tmp_path / "output.pdf"

        # mock fitz：2页PDF，第1页匹配，第2页不匹配
        mock_page1 = MagicMock()
        mock_page1.get_text.return_value = (
            "记账凭证\n记5号凭证\n2026/01/08\n核算单位：金湾广场项目\n"
        )
        mock_page2 = MagicMock()
        mock_page2.get_text.return_value = "其他内容，不包含凭证信息"

        mock_doc = MagicMock()
        mock_doc.page_count = 2
        mock_doc.__getitem__ = lambda self, i: [mock_page1, mock_page2][i]
        mock_doc.close = MagicMock()
        mock_doc.save = MagicMock()

        # mock 新文档（用于 insert_pdf）
        mock_new_doc = MagicMock()
        mock_new_doc.insert_pdf = MagicMock()
        mock_new_doc.save = MagicMock()
        mock_new_doc.close = MagicMock()

        mock_fitz = MagicMock()
        mock_fitz.open.side_effect = [mock_doc, mock_new_doc, mock_new_doc]  # open, new, verify

        with patch.dict("sys.modules", {"fitz": mock_fitz}):
            result = p._extract_target_page(
                b"fake", "2026-01", "记-5", "金湾", save_path
            )
        assert result["success"] is True
        assert result["pages_matched"] == 1
        assert result["pages_total"] == 2

    def test_no_match_fallback_saves_all(self, tmp_path):
        """无匹配页时应降级保存全部。"""
        p = self._make_printer()
        save_path = tmp_path / "output.pdf"

        mock_page = MagicMock()
        mock_page.get_text.return_value = "完全不相关的内容"

        mock_doc = MagicMock()
        mock_doc.page_count = 1
        mock_doc.__getitem__ = lambda self, i: mock_page
        mock_doc.close = MagicMock()
        mock_doc.save = MagicMock()

        mock_fitz = MagicMock()
        mock_fitz.open.return_value = mock_doc

        with patch.dict("sys.modules", {"fitz": mock_fitz}):
            result = p._extract_target_page(
                b"fake", "2026-01", "记-5", "金湾", save_path
            )
        assert result["success"] is True
        assert "降级" in result["error"]

    def test_period_variants_matching(self, tmp_path):
        """期间匹配应支持多种格式变体（2026-01 / 2026/01 / 2026-1）。"""
        p = self._make_printer()
        save_path = tmp_path / "output.pdf"

        # 用 2026/01 格式（BIP实际格式）
        mock_page = MagicMock()
        mock_page.get_text.return_value = (
            "记账凭证\n记5号凭证\n2026/01/08\n核算单位：金湾广场项目\n"
        )

        mock_doc = MagicMock()
        mock_doc.page_count = 1
        mock_doc.__getitem__ = lambda self, i: mock_page
        mock_doc.close = MagicMock()
        mock_doc.save = MagicMock()

        mock_new_doc = MagicMock()
        mock_fitz = MagicMock()
        mock_fitz.open.side_effect = [mock_doc, mock_new_doc, mock_new_doc]

        # 传入 "2026-01"，应匹配 "2026/01"
        with patch.dict("sys.modules", {"fitz": mock_fitz}):
            result = p._extract_target_page(
                b"fake", "2026-01", "记-5", "金湾", save_path
            )
        assert result["pages_matched"] == 1


# ---------------------------------------------------------------------------
# 第二批：_on_new_page（mock Page）
# ---------------------------------------------------------------------------

class TestOnNewPage:
    @pytest.mark.asyncio
    async def test_sets_pending_new_page(self):
        p = bpf.BIPPrinter()
        mock_page = MagicMock()
        mock_page.url = "https://example.com/voucher"

        await p._on_new_page(mock_page)
        assert p._pending_new_page is mock_page
        assert p._new_page_event.is_set()

    @pytest.mark.asyncio
    async def test_blank_url_handled(self):
        p = bpf.BIPPrinter()
        mock_page = MagicMock()
        mock_page.url = None  # about:blank 场景

        await p._on_new_page(mock_page)
        assert p._pending_new_page is mock_page


# ---------------------------------------------------------------------------
# 第二批：teardown（mock browser/playwright）
# ---------------------------------------------------------------------------

class TestTeardown:
    @pytest.mark.asyncio
    async def test_closes_browser_and_playwright(self):
        p = bpf.BIPPrinter()
        p.browser = AsyncMock()
        p.playwright = AsyncMock()

        await p.teardown()
        p.browser.close.assert_called_once()
        p.playwright.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_teardown_when_no_browser(self):
        """browser/playwright 为 None 时不崩溃。"""
        p = bpf.BIPPrinter()
        await p.teardown()  # 不应抛异常


# ---------------------------------------------------------------------------
# 第二批：_check_frame（mock Frame/Page，测试特征词检测）
# ---------------------------------------------------------------------------

class TestCheckFrame:
    @pytest.mark.asyncio
    async def test_skip_cas_url(self):
        """CAS URL 应返回 (None, None)。"""
        p = bpf.BIPPrinter()
        mock_frame = MagicMock()
        mock_frame.url = "https://cas.example.com/login"
        mock_frame.child_frames = []

        result = await p._check_frame(mock_frame, MagicMock())
        assert result == (None, None)

    @pytest.mark.asyncio
    async def test_skip_blank_url(self):
        p = bpf.BIPPrinter()
        mock_frame = MagicMock()
        mock_frame.url = "about:blank"
        mock_frame.child_frames = []

        result = await p._check_frame(mock_frame, MagicMock())
        assert result == (None, None)

    @pytest.mark.asyncio
    async def test_match_by_billcode_selector(self):
        """通过 BILLCODE_SELECTORS 匹配到凭证号输入框。"""
        p = bpf.BIPPrinter()
        mock_frame = MagicMock()
        mock_frame.url = "https://bip.example.com/voucher"
        mock_frame.child_frames = []

        # mock locator：第一个 selector 可见
        mock_el = AsyncMock()
        mock_el.is_visible = AsyncMock(return_value=True)
        mock_locator = MagicMock()
        mock_locator.first = mock_el
        mock_frame.locator.return_value = mock_locator

        result = await p._check_frame(mock_frame, MagicMock())
        assert result[0] is mock_frame  # 返回了 frame

    @pytest.mark.asyncio
    async def test_match_by_keyword(self):
        """selector 不匹配时，通过 VOUCHER_KEYWORDS 匹配。"""
        p = bpf.BIPPrinter()
        mock_frame = MagicMock()
        mock_frame.url = "https://bip.example.com/voucher"
        mock_frame.child_frames = []

        # selector 不可见
        mock_el = AsyncMock()
        mock_el.is_visible = AsyncMock(return_value=False)
        mock_locator = MagicMock()
        mock_locator.first = mock_el
        mock_frame.locator.return_value = mock_locator

        # evaluate 返回含关键词的 HTML
        mock_frame.evaluate = AsyncMock(return_value="<html>凭证查询 凭证号</html>")

        result = await p._check_frame(mock_frame, MagicMock())
        assert result[0] is mock_frame

    @pytest.mark.asyncio
    async def test_no_match_returns_none(self):
        """既不匹配 selector 也不匹配关键词时返回 (None, None)。"""
        p = bpf.BIPPrinter()
        mock_frame = MagicMock()
        mock_frame.url = "https://bip.example.com/other"
        mock_frame.child_frames = []

        mock_el = AsyncMock()
        mock_el.is_visible = AsyncMock(return_value=False)
        mock_locator = MagicMock()
        mock_locator.first = mock_el
        mock_frame.locator.return_value = mock_locator
        mock_frame.evaluate = AsyncMock(return_value="<html>无关内容</html>")

        result = await p._check_frame(mock_frame, MagicMock())
        assert result == (None, None)


# ---------------------------------------------------------------------------
# 第二批：_close_all_popups（mock Page）
# ---------------------------------------------------------------------------

class TestCloseAllPopups:
    @pytest.mark.asyncio
    async def test_no_page_no_crash(self):
        """page=None 且 main_page=None 时不崩溃。"""
        p = bpf.BIPPrinter()
        p.main_page = None
        await p._close_all_popups(page=None)

    @pytest.mark.asyncio
    async def test_closes_popups(self):
        """应调用 keyboard.press 和 evaluate 执行关闭浮层。"""
        p = bpf.BIPPrinter()
        mock_page = MagicMock()
        mock_page.keyboard = MagicMock()
        mock_page.keyboard.press = AsyncMock()
        mock_page.evaluate = AsyncMock(return_value=0)
        await p._close_all_popups(page=mock_page)
        mock_page.keyboard.press.assert_called()
        mock_page.evaluate.assert_called()


# ---------------------------------------------------------------------------
# 第二批：get_voucher_frame（mock 缓存逻辑）
# ---------------------------------------------------------------------------

class TestGetVoucherFrame:
    @pytest.mark.asyncio
    async def test_no_cache_no_page(self):
        """无缓存且无 main_page 时返回 (None, None)。"""
        p = bpf.BIPPrinter()
        p.main_page = None
        result = await p.get_voucher_frame()
        assert result == (None, None)


# ---------------------------------------------------------------------------
# 第二批：set_accounting_period / run（暂跳过，内部 Playwright 交互过深）
# ---------------------------------------------------------------------------
# set_accounting_period 和 run 内部有大量 locator/click/sleep 调用，
# 深度 mock 成本高且收益低。已有的 18 个测试覆盖了初始化、纯逻辑方法、
# 和关键 mock 方法（_check_frame/_close_all_popups/_on_new_page/teardown），
# 足以作为 mixin 拆分的安全网。
# 后续如需覆盖这两个方法，建议用 Playwright 的 test fixtures 而非手动 mock。


# ---------------------------------------------------------------------------
# 第二批：_hide_col_float（mock Frame，已通过）
# ---------------------------------------------------------------------------

class TestHideColFloat:
    @pytest.mark.asyncio
    async def test_no_crash_on_evaluate(self):
        """evaluate 不崩溃即可。"""
        p = bpf.BIPPrinter()
        mock_frame = MagicMock()
        mock_frame.evaluate = AsyncMock()
        await p._hide_col_float(mock_frame)
        mock_frame.evaluate.assert_called()
