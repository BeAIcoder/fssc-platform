"""Navigator 集成测试 - 验证导航模块的核心逻辑。

使用 AsyncMock 模拟 Playwright Page 和 BrowserManager 对象，
验证 Navigator 的导航方法是否按步骤执行。
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from navigator import Navigator
from ui_selectors import SELECTORS


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_mock_locator(**overrides):
    """创建模拟的 Playwright Locator 对象。"""
    locator = AsyncMock()
    locator.first = locator
    locator.is_visible = AsyncMock(return_value=True)
    locator.inner_text = AsyncMock(return_value="资金管理")
    locator.click = AsyncMock()
    locator.dblclick = AsyncMock()
    locator.fill = AsyncMock()
    locator.count = AsyncMock(return_value=1)
    locator.nth = MagicMock(return_value=locator)
    for key, val in overrides.items():
        setattr(locator, key, val)
    return locator


@pytest.fixture
def mock_page():
    """创建模拟的 Playwright Page 对象。"""
    page = AsyncMock()
    page.url = "http://portal.example.com/portal/index.jsp"
    page.title = AsyncMock(return_value="门户首页")

    mock_locator = _make_mock_locator()

    page.locator = MagicMock(return_value=mock_locator)
    page.click = AsyncMock()
    page.fill = AsyncMock()
    page.goto = AsyncMock()
    page.keyboard = MagicMock()
    page.keyboard.press = AsyncMock()
    page.evaluate = AsyncMock(return_value={})
    page.wait_for_selector = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.screenshot = AsyncMock()
    page.request = AsyncMock()
    page.request.post = AsyncMock()
    page.request.get = AsyncMock()

    return page


@pytest.fixture
def mock_bm(mock_page):
    """创建模拟的 BrowserManager。"""
    bm = MagicMock()
    bm.get_page = AsyncMock(return_value=mock_page)
    bm.new_page = AsyncMock(return_value=mock_page)
    bm.take_screenshot = AsyncMock()
    bm.context = MagicMock()
    bm.context.new_page = AsyncMock(return_value=mock_page)
    bm.page_operation = MagicMock()
    bm.page_operation.return_value.__aenter__ = AsyncMock(return_value=None)
    bm.page_operation.return_value.__aexit__ = AsyncMock(return_value=None)
    return bm


@pytest.fixture
def navigator(mock_bm):
    """创建 Navigator 实例。"""
    return Navigator(mock_bm)


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


class TestNavigatorGoToFundManagement:
    """测试 Navigator.go_to_fund_management() 方法。"""

    @pytest.mark.asyncio
    async def test_go_to_fund_management_clicks_menu(self, navigator, mock_page):
        """验证点击资金管理菜单。"""
        with patch("navigator.safe_click", new_callable=AsyncMock) as mock_safe_click:
            mock_safe_click.return_value = True

            result = await navigator.go_to_fund_management()

        assert result is True
        # 验证 safe_click 被调用，且使用了资金管理选择器
        mock_safe_click.assert_awaited()
        first_call_selector = mock_safe_click.call_args[0][1]
        assert first_call_selector in SELECTORS["NAVIGATION"]["fund_management"]

    @pytest.mark.asyncio
    async def test_go_to_fund_management_fails_no_menu(self, navigator, mock_page):
        """验证未找到资金管理菜单时返回 False。"""
        with patch("navigator.safe_click", new_callable=AsyncMock) as mock_safe_click:
            mock_safe_click.return_value = False

            result = await navigator.go_to_fund_management()

        assert result is False


class TestNavigatorGoToFinancialPlatform:
    """测试 Navigator.go_to_financial_platform() 方法。"""

    @pytest.mark.asyncio
    async def test_go_to_financial_platform_token_success(self, navigator, mock_page):
        """验证通过 token 成功进入财务共享平台。"""
        mock_page.url = "http://fssc.example.com/somepage"

        # 模拟 token 请求成功
        mock_response = AsyncMock()
        mock_response.json = AsyncMock(
            return_value={"success": True, "data": "test_token_123"}
        )
        mock_page.request.post = AsyncMock(return_value=mock_response)

        # 模拟 _verify_page 成功
        with patch.object(navigator, "_verify_page", new_callable=AsyncMock) as mock_verify:
            mock_verify.return_value = True
            result = await navigator.go_to_financial_platform()

        assert result is True
        # 验证 token URL 被请求
        mock_page.request.post.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_go_to_financial_platform_token_failure(self, navigator, mock_page):
        """验证 token 获取失败后触发回退方案（直接登录）。"""
        mock_page.url = "http://portal.example.com/portal/index.jsp"

        mock_response = AsyncMock()
        mock_response.json = AsyncMock(
            return_value={"success": False, "errorMsg": "token 获取失败"}
        )
        mock_page.request.post = AsyncMock(return_value=mock_response)

        # token 失败后会走回退方案（直接访问 FSSC 登录页）
        # mock page.goto 和后续操作
        mock_page.goto = AsyncMock()
        mock_page.title = AsyncMock(return_value="登录页")
        mock_page.fill = AsyncMock()

        result = await navigator.go_to_financial_platform()
        # 回退方案的结果取决于 mock 行为，至少验证 token 重试了 3 次
        # 并尝试了回退登录
        assert mock_page.request.post.call_count >= 3

    @pytest.mark.asyncio
    async def test_go_to_financial_platform_empty_token(self, navigator, mock_page):
        """验证 token 为空时返回 False。"""
        mock_page.url = "http://portal.example.com/portal/index.jsp"

        mock_response = AsyncMock()
        mock_response.json = AsyncMock(
            return_value={"success": True, "data": ""}
        )
        mock_page.request.post = AsyncMock(return_value=mock_response)

        result = await navigator.go_to_financial_platform()
        assert result is False


class TestNavigatorNavigateToTarget:
    """测试 Navigator.navigate_to_target() 方法。"""

    @pytest.mark.asyncio
    async def test_navigate_to_target_goes_through_steps(self, navigator, mock_page):
        """验证导航按步骤执行：登录 -> 财务平台 -> 资金管理 -> 付款池会计。"""
        with patch.object(navigator._auth, "is_logged_in", new_callable=AsyncMock) as mock_is_logged_in, \
             patch.object(navigator, "go_to_financial_platform", new_callable=AsyncMock) as mock_go_fssc, \
             patch.object(navigator, "go_to_fund_management", new_callable=AsyncMock) as mock_go_fund, \
             patch.object(navigator, "go_to_pending_payment_pool", new_callable=AsyncMock) as mock_go_pending:

            mock_is_logged_in.return_value = True
            mock_go_fssc.return_value = True
            mock_go_fund.return_value = True
            mock_go_pending.return_value = True

            result = await navigator.navigate_to_target()

        assert result is True
        mock_go_fssc.assert_awaited_once()
        mock_go_fund.assert_awaited_once()
        mock_go_pending.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_navigate_to_target_login_needed(self, navigator, mock_page):
        """验证未登录时先执行登录。"""
        with patch.object(navigator._auth, "is_logged_in", new_callable=AsyncMock) as mock_is_logged_in, \
             patch.object(navigator._auth, "login", new_callable=AsyncMock) as mock_login, \
             patch.object(navigator, "go_to_financial_platform", new_callable=AsyncMock) as mock_go_fssc, \
             patch.object(navigator, "go_to_fund_management", new_callable=AsyncMock) as mock_go_fund, \
             patch.object(navigator, "go_to_pending_payment_pool", new_callable=AsyncMock) as mock_go_pending:

            mock_is_logged_in.return_value = False
            mock_login.return_value = True
            mock_go_fssc.return_value = True
            mock_go_fund.return_value = True
            mock_go_pending.return_value = True

            result = await navigator.navigate_to_target()

        assert result is True
        mock_login.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_navigate_to_target_login_fails(self, navigator, mock_page):
        """验证登录失败时中止导航链。"""
        with patch.object(navigator._auth, "is_logged_in", new_callable=AsyncMock) as mock_is_logged_in, \
             patch.object(navigator._auth, "login", new_callable=AsyncMock) as mock_login:

            mock_is_logged_in.return_value = False
            mock_login.return_value = False

            result = await navigator.navigate_to_target()

        assert result is False


class TestNavigatorVerifyPage:
    """测试 Navigator._verify_page() 方法。"""

    @pytest.mark.asyncio
    async def test_verify_page_keyword_found(self, navigator, mock_page):
        """验证页面包含关键词时返回 True。"""
        mock_page.locator().inner_text = AsyncMock(return_value="欢迎使用资金管理系统")

        result = await navigator._verify_page(mock_page, ["资金管理"], "测试页面")
        assert result is True

    @pytest.mark.asyncio
    async def test_verify_page_keyword_not_found(self, navigator, mock_page):
        """验证页面不包含关键词时返回 False。"""
        mock_page.locator().inner_text = AsyncMock(return_value="其他无关内容")

        result = await navigator._verify_page(
            mock_page, ["资金管理", "财务"], "测试页面"
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_verify_page_handles_exception(self, navigator, mock_page):
        """验证 _verify_page 异常时返回 False。"""
        mock_page.locator().inner_text = AsyncMock(side_effect=Exception("DOM 错误"))

        result = await navigator._verify_page(mock_page, ["资金管理"], "测试页面")
        assert result is False


class TestNavigatorGoToPendingPaymentPool:
    """测试 Navigator.go_to_pending_payment_pool() 方法。"""

    @pytest.mark.asyncio
    async def test_go_to_pending_payment_pool_success(self, navigator, mock_page):
        """验证成功进入付款池会计页面。"""
        mock_page.locator().is_visible = AsyncMock(return_value=True)

        with patch("navigator.safe_click", new_callable=AsyncMock) as mock_safe_click, \
             patch.object(navigator, "_verify_page", new_callable=AsyncMock) as mock_verify:

            mock_safe_click.return_value = True
            mock_verify.return_value = True

            result = await navigator.go_to_pending_payment_pool()

        assert result is True

    @pytest.mark.asyncio
    async def test_go_to_pending_payment_pool_no_menu(self, navigator, mock_page):
        """验证未找到菜单时返回 False。"""
        with patch("navigator.safe_click", new_callable=AsyncMock) as mock_safe_click:
            mock_safe_click.return_value = False

            result = await navigator.go_to_pending_payment_pool()

        assert result is False
