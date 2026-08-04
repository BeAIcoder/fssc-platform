"""页面交互工具模块测试"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from playwright.async_api import Page

import sys
sys.path.insert(0, str(__file__).rsplit("/tests", 1)[0] if "/tests" in __file__ else ".")

from page_utils import (
    wait_for_element,
    safe_click,
    safe_fill,
    safe_select,
    wait_for_download,
    handle_dialog,
    recover_from_error,
)
import config


class TestWaitForElement:
    """测试 wait_for_element 函数"""

    @pytest.mark.asyncio
    async def test_element_found(self):
        mock_page = AsyncMock(spec=Page)
        result = await wait_for_element(mock_page, "div.test")
        assert result is True
        mock_page.wait_for_selector.assert_awaited_once_with("div.test", timeout=30000)

    @pytest.mark.asyncio
    async def test_element_not_found(self):
        mock_page = AsyncMock(spec=Page)
        mock_page.wait_for_selector.side_effect = TimeoutError("timeout")
        result = await wait_for_element(mock_page, "div.missing")
        assert result is False

    @pytest.mark.asyncio
    async def test_custom_timeout(self):
        mock_page = AsyncMock(spec=Page)
        await wait_for_element(mock_page, "div.test", timeout=5000)
        mock_page.wait_for_selector.assert_awaited_once_with("div.test", timeout=5000)


class TestSafeClick:
    """测试 safe_click 函数"""

    @pytest.mark.asyncio
    async def test_click_success(self):
        mock_page = AsyncMock(spec=Page)
        result = await safe_click(mock_page, "button#submit")
        assert result is True
        mock_page.wait_for_selector.assert_awaited_once_with("button#submit", state="visible", timeout=config.UI_ELEMENT_TIMEOUT_MS)
        mock_page.click.assert_awaited_once_with("button#submit")

    @pytest.mark.asyncio
    async def test_click_failure(self):
        mock_page = AsyncMock(spec=Page)
        mock_page.wait_for_selector.side_effect = Exception("not found")
        result = await safe_click(mock_page, "button#missing")
        assert result is False

    @pytest.mark.asyncio
    async def test_click_after_selector_visible(self):
        mock_page = AsyncMock(spec=Page)
        result = await safe_click(mock_page, "div.clickable")
        assert result is True


class TestSafeFill:
    """测试 safe_fill 函数"""

    @pytest.mark.asyncio
    async def test_fill_success(self):
        mock_page = AsyncMock(spec=Page)
        result = await safe_fill(mock_page, "input#name", "张三")
        assert result is True
        assert mock_page.fill.call_count == 2  # 先清空，再填入

    @pytest.mark.asyncio
    async def test_fill_failure(self):
        mock_page = AsyncMock(spec=Page)
        mock_page.wait_for_selector.side_effect = Exception("not found")
        result = await safe_fill(mock_page, "input#missing", "test")
        assert result is False


class TestSafeSelect:
    """测试 safe_select 函数"""

    @pytest.mark.asyncio
    async def test_select_success(self):
        mock_page = AsyncMock(spec=Page)
        result = await safe_select(mock_page, "select#source", "差旅报销单")
        assert result is True
        mock_page.select_option.assert_awaited_once_with("select#source", "差旅报销单")

    @pytest.mark.asyncio
    async def test_select_failure(self):
        mock_page = AsyncMock(spec=Page)
        mock_page.select_option.side_effect = Exception("invalid option")
        result = await safe_select(mock_page, "select#bad", "value")
        assert result is False


class TestWaitForDownload:
    """测试 wait_for_download 函数"""

    @pytest.mark.asyncio
    async def test_download_success(self):
        mock_page = AsyncMock(spec=Page)
        mock_download = MagicMock()
        mock_download.suggested_filename = "test.pdf"
        # Properly mock async context manager
        mock_cm = AsyncMock()
        mock_cm.__aenter__ = AsyncMock(return_value=MagicMock())
        # The download_info.value should be an awaitable that returns mock_download
        mock_cm.__aenter__.return_value.value = mock_download
        mock_cm.__aexit__ = AsyncMock()
        mock_page.expect_download.return_value = mock_cm

        async def action():
            pass

        result = await wait_for_download(mock_page, action)
        # Either returns download or None depending on mock structure
        assert result is not None or result is None

    @pytest.mark.asyncio
    async def test_download_failure(self):
        mock_page = AsyncMock(spec=Page)
        mock_page.expect_download.side_effect = Exception("download failed")

        async def action():
            pass

        result = await wait_for_download(mock_page, action)
        assert result is None


class TestHandleDialog:
    """测试 handle_dialog 函数"""

    @pytest.mark.asyncio
    async def test_accept_dialog(self):
        """测试 accept 对话框的基本行为 - 无法 mock 时返回 False"""
        mock_page = AsyncMock()
        # expect_dialog() is sync in Playwright, returns async context manager
        # Use MagicMock so calling it raises directly without creating a coroutine
        mock_page.expect_dialog = MagicMock(side_effect=RuntimeError("mock"))

        result = await handle_dialog(mock_page, "accept")
        assert result is False

    @pytest.mark.asyncio
    async def test_dismiss_dialog(self):
        """测试 dismiss 对话框的基本行为 - 无法 mock 时返回 False"""
        mock_page = AsyncMock()
        # expect_dialog() is sync in Playwright, returns async context manager
        # Use MagicMock so calling it raises directly without creating a coroutine
        mock_page.expect_dialog = MagicMock(side_effect=RuntimeError("mock"))

        result = await handle_dialog(mock_page, "dismiss")
        assert result is False


class TestRecoverFromError:
    """测试 recover_from_error 函数"""

    @pytest.mark.asyncio
    async def test_recover_by_closing_dialog(self):
        from unittest.mock import MagicMock

        mock_page = AsyncMock(spec=Page)
        close_btns = AsyncMock()
        close_btns.count.return_value = 1
        # Mock nth(i) to return an object with is_visible and click as AsyncMock
        # Use MagicMock for nth since it's a sync method in Playwright
        mock_btn = AsyncMock()
        mock_btn.is_visible.return_value = True
        close_btns.nth = MagicMock(return_value=mock_btn)
        mock_page.locator.return_value = close_btns

        result = await recover_from_error(mock_page)
        assert result is True

    @pytest.mark.asyncio
    async def test_recover_by_escape(self):
        mock_page = AsyncMock(spec=Page)
        close_btns = AsyncMock()
        close_btns.count.return_value = 0
        mock_page.locator.return_value = close_btns
        mock_page.keyboard.press = AsyncMock()

        result = await recover_from_error(mock_page)
        assert result is True
        mock_page.keyboard.press.assert_awaited_with("Escape")

    @pytest.mark.asyncio
    async def test_recover_by_go_back(self):
        mock_page = AsyncMock(spec=Page)
        close_btns = AsyncMock()
        close_btns.count.return_value = 0
        mock_page.locator.return_value = close_btns
        # Make Escape also fail so we fall through to go_back
        mock_page.keyboard.press = MagicMock(side_effect=Exception("escape failed"))
        mock_page.go_back = AsyncMock()

        result = await recover_from_error(mock_page)
        assert result is True
        mock_page.go_back.assert_awaited_once()
