"""BrowserManager 集成测试 - 验证浏览器生命周期管理的核心逻辑。

使用 AsyncMock 模拟 Playwright 对象，验证 BrowserManager 的方法
是否正确调用了 Playwright API。
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_manager import BrowserManager


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def bm():
    """创建 BrowserManager 实例（headless 模式）。"""
    return BrowserManager(headless=True)


@pytest.fixture
def mock_playwright():
    """创建模拟的 Playwright 对象链。"""
    # mock page
    mock_page = AsyncMock()
    mock_page.is_closed = MagicMock(return_value=False)

    # mock context
    mock_context = AsyncMock()
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.route = AsyncMock()
    mock_context.set_default_timeout = MagicMock()
    mock_context.close = AsyncMock()

    # mock browser
    mock_browser = AsyncMock()
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock()

    # mock playwright
    mock_pw = AsyncMock()
    mock_pw.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_pw.stop = AsyncMock()

    return {
        "playwright": mock_pw,
        "browser": mock_browser,
        "context": mock_context,
        "page": mock_page,
    }


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


class TestBrowserManagerStart:
    """测试 BrowserManager.start() 方法。"""

    @pytest.mark.asyncio
    async def test_start_launches_browser(self, bm, mock_playwright):
        """验证 start() 正确初始化 playwright/browser/context/page。"""
        with patch("browser_manager.async_playwright") as mock_ap:
            mock_ap.return_value.start = AsyncMock(
                return_value=mock_playwright["playwright"]
            )
            await bm.start()

            # 验证 playwright 被启动
            mock_ap.return_value.start.assert_awaited_once()

            # 验证 chromium.launch 被调用且 headless=True
            mock_playwright["playwright"].chromium.launch.assert_awaited_once()
            call_kwargs = mock_playwright["playwright"].chromium.launch.call_args
            assert call_kwargs.kwargs.get("headless") is True

            # 验证 browser.new_context 被调用
            mock_playwright["browser"].new_context.assert_awaited_once()

            # 验证 context.new_page 被调用
            mock_playwright["context"].new_page.assert_awaited_once()

            # 验证内部状态已设置
            assert bm._playwright is mock_playwright["playwright"]
            assert bm._browser is mock_playwright["browser"]
            assert bm._context is mock_playwright["context"]
            assert bm._page is mock_playwright["page"]

    @pytest.mark.asyncio
    async def test_start_cleans_up_on_failure(self, bm, mock_playwright):
        """验证 start() 失败时调用 close() 清理资源。"""
        mock_playwright["playwright"].chromium.launch.side_effect = RuntimeError(
            "启动失败"
        )

        with patch("browser_manager.async_playwright") as mock_ap:
            mock_ap.return_value.start = AsyncMock(
                return_value=mock_playwright["playwright"]
            )
            with pytest.raises(RuntimeError, match="启动失败"):
                await bm.start()

        # 验证异常后所有资源被清理
        assert bm._playwright is None
        assert bm._browser is None
        assert bm._context is None
        assert bm._page is None


class TestBrowserManagerGetPage:
    """测试 BrowserManager.get_page() 方法。"""

    @pytest.mark.asyncio
    async def test_get_page_returns_active_page(self, bm):
        """验证 get_page() 返回 _page。"""
        mock_page = AsyncMock()
        mock_page.is_closed = MagicMock(return_value=False)
        bm._page = mock_page

        result = await bm.get_page()
        assert result is mock_page

    @pytest.mark.asyncio
    async def test_get_page_raises_when_not_started(self, bm):
        """验证未启动时 get_page() 抛出 RuntimeError。"""
        bm._page = None
        with pytest.raises(RuntimeError, match="浏览器尚未启动"):
            await bm.get_page()

    @pytest.mark.asyncio
    async def test_get_page_raises_when_page_closed(self, bm):
        """验证页面已关闭时 get_page() 抛出 RuntimeError。"""
        mock_page = AsyncMock()
        mock_page.is_closed = MagicMock(return_value=True)
        bm._page = mock_page

        with pytest.raises(RuntimeError, match="页面已关闭"):
            await bm.get_page()


class TestBrowserManagerNewPage:
    """测试 BrowserManager.new_page() 方法。"""

    @pytest.mark.asyncio
    async def test_new_page_creates_and_replaces(self, bm):
        """验证 new_page() 创建新页并替换 _page。"""
        old_page = AsyncMock()
        new_page = AsyncMock()

        mock_context = AsyncMock()
        mock_context.new_page = AsyncMock(return_value=new_page)
        bm._context = mock_context
        bm._page = old_page

        result = await bm.new_page()

        mock_context.new_page.assert_awaited_once()
        assert result is new_page
        assert bm._page is new_page

    @pytest.mark.asyncio
    async def test_new_page_raises_without_context(self, bm):
        """验证无上下文时 new_page() 抛出 RuntimeError。"""
        bm._context = None
        with pytest.raises(RuntimeError, match="浏览器上下文尚未初始化"):
            await bm.new_page()


class TestBrowserManagerWorkerPages:
    """测试 BrowserManager worker page 管理。"""

    @pytest.mark.asyncio
    async def test_create_worker_page(self, bm):
        """验证 create_worker_page() 为 worker 创建独立 page。"""
        worker_page = AsyncMock()
        mock_context = AsyncMock()
        mock_context.new_page = AsyncMock(return_value=worker_page)
        bm._context = mock_context

        result = await bm.create_worker_page(worker_id=1)

        mock_context.new_page.assert_awaited_once()
        assert result is worker_page
        assert bm._worker_pages[1] is worker_page

    @pytest.mark.asyncio
    async def test_create_worker_page_returns_existing(self, bm):
        """验证 create_worker_page() 对已存在的 worker 返回同一 page。"""
        existing_page = AsyncMock()
        bm._worker_pages[1] = existing_page
        bm._context = AsyncMock()

        result = await bm.create_worker_page(worker_id=1)

        # 不应创建新 page
        bm._context.new_page.assert_not_awaited()
        assert result is existing_page

    @pytest.mark.asyncio
    async def test_create_worker_page_raises_without_context(self, bm):
        """验证无上下文时 create_worker_page() 抛出 RuntimeError。"""
        bm._context = None
        with pytest.raises(RuntimeError, match="浏览器上下文尚未初始化"):
            await bm.create_worker_page(worker_id=1)

    @pytest.mark.asyncio
    async def test_get_worker_page_returns_existing(self, bm):
        """验证 get_worker_page() 返回已创建的 worker page。"""
        existing_page = AsyncMock()
        existing_page.is_closed = MagicMock(return_value=False)
        bm._worker_pages[1] = existing_page

        result = await bm.get_worker_page(worker_id=1)
        assert result is existing_page

    @pytest.mark.asyncio
    async def test_get_worker_page_creates_if_missing(self, bm):
        """验证 get_worker_page() 对不存在的 worker 自动创建。"""
        new_page = AsyncMock()
        mock_context = AsyncMock()
        mock_context.new_page = AsyncMock(return_value=new_page)
        bm._context = mock_context

        result = await bm.get_worker_page(worker_id=2)
        assert result is new_page
        assert bm._worker_pages[2] is new_page

    @pytest.mark.asyncio
    async def test_get_worker_page_recreates_if_closed(self, bm):
        """验证 get_worker_page() 在 page 已关闭时重新创建。"""
        closed_page = AsyncMock()
        closed_page.is_closed = MagicMock(return_value=True)
        bm._worker_pages[1] = closed_page

        new_page = AsyncMock()
        mock_context = AsyncMock()
        mock_context.new_page = AsyncMock(return_value=new_page)
        bm._context = mock_context

        result = await bm.get_worker_page(worker_id=1)
        assert result is new_page
        assert bm._worker_pages[1] is new_page

    @pytest.mark.asyncio
    async def test_close_worker_page(self, bm):
        """验证 close_worker_page() 关闭指定 worker page 并移除。"""
        worker_page = AsyncMock()
        bm._worker_pages[1] = worker_page

        await bm.close_worker_page(worker_id=1)

        worker_page.close.assert_awaited_once()
        assert 1 not in bm._worker_pages

    @pytest.mark.asyncio
    async def test_close_worker_page_handles_close_error(self, bm):
        """验证 close_worker_page() 即使关闭出错也能移除记录。"""
        worker_page = AsyncMock()
        worker_page.close.side_effect = Exception("关闭失败")
        bm._worker_pages[1] = worker_page

        await bm.close_worker_page(worker_id=1)

        # 应该被移除，不抛异常
        assert 1 not in bm._worker_pages

    @pytest.mark.asyncio
    async def test_close_worker_page_noop_for_unknown(self, bm):
        """验证 close_worker_page() 对不存在的 worker 不做任何操作。"""
        # 不应抛异常
        await bm.close_worker_page(worker_id=99)


class TestBrowserManagerPageOperation:
    """测试 BrowserManager.page_operation() 上下文管理器。"""

    @pytest.mark.asyncio
    async def test_page_operation_lock(self, bm):
        """验证 page_operation() 正确获取/释放锁。"""
        assert not bm._page_lock.locked()

        async with bm.page_operation("测试操作"):
            # 在上下文内锁应被持有
            assert bm._page_lock.locked()

        # 退出后锁应被释放
        assert not bm._page_lock.locked()

    @pytest.mark.asyncio
    async def test_page_operation_releases_on_exception(self, bm):
        """验证 page_operation() 在异常时也释放锁。"""
        try:
            async with bm.page_operation("异常操作"):
                raise ValueError("模拟异常")
        except ValueError:
            pass

        assert not bm._page_lock.locked()


class TestBrowserManagerClose:
    """测试 BrowserManager.close() 方法。"""

    @pytest.mark.asyncio
    async def test_close_cleans_up(self, bm):
        """验证 close() 清理所有资源。"""
        mock_page = AsyncMock()
        mock_context = AsyncMock()
        mock_browser = AsyncMock()
        mock_playwright = AsyncMock()

        bm._page = mock_page
        bm._context = mock_context
        bm._browser = mock_browser
        bm._playwright = mock_playwright

        await bm.close()

        mock_context.close.assert_awaited_once()
        mock_browser.close.assert_awaited_once()
        mock_playwright.stop.assert_awaited_once()

        assert bm._playwright is None
        assert bm._browser is None
        assert bm._context is None
        assert bm._page is None

    @pytest.mark.asyncio
    async def test_close_cleans_worker_pages(self, bm):
        """验证 close() 关闭所有 worker pages。"""
        worker_page_1 = AsyncMock()
        worker_page_2 = AsyncMock()
        bm._worker_pages[1] = worker_page_1
        bm._worker_pages[2] = worker_page_2

        await bm.close()

        worker_page_1.close.assert_awaited_once()
        worker_page_2.close.assert_awaited_once()
        assert len(bm._worker_pages) == 0

    @pytest.mark.asyncio
    async def test_close_handles_context_error(self, bm):
        """验证 close() 在 context 关闭出错时不影响后续清理。"""
        mock_context = AsyncMock()
        mock_context.close.side_effect = Exception("context 关闭失败")
        mock_browser = AsyncMock()

        bm._context = mock_context
        bm._browser = mock_browser
        bm._playwright = AsyncMock()

        await bm.close()

        # browser 仍然应该被关闭
        mock_browser.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_close_noop_when_not_started(self, bm):
        """验证 close() 在未启动时不抛异常。"""
        bm._playwright = None
        bm._browser = None
        bm._context = None
        bm._page = None

        await bm.close()  # 不应抛异常
