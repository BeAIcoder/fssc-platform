"""AuthManager 集成测试 - 验证认证模块的核心逻辑。

使用 AsyncMock 模拟 Playwright Page 对象，验证 AuthManager 的方法
是否正确调用了 Playwright API 并按预期逻辑执行。
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from auth import AuthManager, CAPTCHA_REFRESH
from ui_selectors import SELECTORS


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_mock_locator(**overrides):
    """创建模拟的 Playwright Locator 对象，支持链式调用。"""
    locator = AsyncMock()
    locator.first = locator
    locator.is_visible = AsyncMock(return_value=True)
    locator.inner_text = AsyncMock(return_value="测试文本")
    locator.input_value = AsyncMock(return_value="")
    locator.click = AsyncMock()
    locator.dblclick = AsyncMock()
    locator.fill = AsyncMock()
    locator.count = AsyncMock(return_value=1)
    locator.nth = MagicMock(return_value=locator)
    locator.wait_for = AsyncMock()
    locator.get_attribute = AsyncMock(return_value=None)
    locator.type = AsyncMock()
    for key, val in overrides.items():
        setattr(locator, key, val)
    return locator


@pytest.fixture
def mock_page():
    """创建模拟的 Playwright Page 对象。"""
    page = AsyncMock()
    page.url = "http://portal.example.com:8080/signup/login"
    page.title = AsyncMock(return_value="登录页面")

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
    page.request.get = AsyncMock()
    page.request.post = AsyncMock()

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
def auth(mock_bm):
    """创建 AuthManager 实例。"""
    return AuthManager(mock_bm)


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


class TestAuthLogin:
    """测试 AuthManager.login() 方法。"""

    @pytest.mark.asyncio
    async def test_login_sso_already_logged_in(self, auth, mock_page):
        """验证 SSO 已登录时直接返回 True。"""
        # 模拟页面 URL 不含 login，表示已登录
        mock_page.url = "http://portal.example.com/portal/index.jsp"

        result = await auth.login()

        assert result is True
        # 不应填写用户名
        mock_page.fill.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_login_fills_credentials_and_clicks(self, auth, mock_page):
        """验证登录流程填写用户名密码并点击登录按钮。"""
        # 模拟页面 URL 含 login
        mock_page.url = "http://portal.example.com:8080/signup/login"

        # 模拟 wait_for_element 找到登录表单
        with patch("auth.wait_for_element", new_callable=AsyncMock) as mock_wait, \
             patch("auth.safe_click", new_callable=AsyncMock) as mock_safe_click:

            mock_wait.return_value = True  # 找到登录表单
            mock_safe_click.return_value = True  # 点击登录成功

            # 模拟 _robust_fill 成功填写用户名和密码
            with patch.object(auth, "_robust_fill", new_callable=AsyncMock) as mock_fill, \
                 patch.object(auth, "_fill_captcha_if_present", new_callable=AsyncMock) as mock_captcha, \
                 patch.object(auth, "_wait_for_login_result", new_callable=AsyncMock) as mock_result:

                mock_fill.return_value = True
                mock_captcha.return_value = False
                mock_result.return_value = (True, "")

                # 模拟 is_visible 返回 True（用于 _ensure_username_tab）
                mock_page.locator().is_visible = AsyncMock(return_value=True)

                with patch.object(auth, "_clear_remember_cookies", new_callable=AsyncMock), \
                     patch.object(auth, "_direct_set_credentials", new_callable=AsyncMock) as mock_direct:

                    mock_direct.return_value = True
                    result = await auth.login()

        assert result is True
        # 验证 robust_fill 被调用（用户名和密码）
        assert mock_fill.call_count >= 2

    @pytest.mark.asyncio
    async def test_login_retries_on_captcha_error(self, auth, mock_page):
        """验证验证码错误时重试。"""
        mock_page.url = "http://portal.example.com:8080/signup/login"

        with patch("auth.wait_for_element", new_callable=AsyncMock) as mock_wait, \
             patch("auth.safe_click", new_callable=AsyncMock) as mock_safe_click:

            mock_wait.return_value = True
            mock_safe_click.return_value = True

            with patch.object(auth, "_robust_fill", new_callable=AsyncMock) as mock_fill, \
                 patch.object(auth, "_fill_captcha_if_present", new_callable=AsyncMock) as mock_captcha, \
                 patch.object(auth, "_wait_for_login_result", new_callable=AsyncMock) as mock_result, \
                 patch.object(auth, "_refresh_captcha", new_callable=AsyncMock) as mock_refresh, \
                 patch.object(auth, "_clear_remember_cookies", new_callable=AsyncMock), \
                 patch.object(auth, "_direct_set_credentials", new_callable=AsyncMock) as mock_direct:

                mock_fill.return_value = True
                mock_captcha.return_value = False
                mock_direct.return_value = True
                mock_page.locator().is_visible = AsyncMock(return_value=True)

                # 第一次：验证码错误，第二次：成功
                mock_result.side_effect = [
                    (False, "验证码错误"),
                    (True, ""),
                ]

                result = await auth.login(max_retries=3)

        assert result is True
        # 验证重试时 refresh_captcha 被调用
        mock_refresh.assert_awaited()

    @pytest.mark.asyncio
    async def test_login_returns_false_when_form_not_found(self, auth, mock_page):
        """验证找不到登录表单时返回 False。"""
        mock_page.url = "http://portal.example.com:8080/signup/login"

        with patch("auth.wait_for_element", new_callable=AsyncMock) as mock_wait:
            mock_wait.return_value = False  # 未找到登录表单
            result = await auth.login()

        assert result is False

    @pytest.mark.asyncio
    async def test_login_returns_false_on_timeout(self, auth, mock_page):
        """验证 Playwright 超时时返回 False。"""
        from playwright.async_api import TimeoutError as PlaywrightTimeout

        mock_page.goto.side_effect = PlaywrightTimeout("导航超时")

        result = await auth.login()
        assert result is False


class TestAuthIsLoggedIn:
    """测试 AuthManager.is_logged_in() 方法。"""

    @pytest.mark.asyncio
    async def test_is_logged_in_detects_indicators(self, auth, mock_page):
        """验证 is_logged_in 检测登录标识。"""
        # URL 不含 login，且元素可见
        mock_page.url = "http://portal.example.com/portal/index.jsp"

        # 模拟第一个 indicator 可见
        mock_page.locator().is_visible = AsyncMock(return_value=True)

        result = await auth.is_logged_in()
        assert result is True

    @pytest.mark.asyncio
    async def test_is_logged_in_returns_false_on_login_page(self, auth, mock_page):
        """验证在登录页时 is_logged_in 返回 False。"""
        mock_page.url = "http://portal.example.com:8080/signup/login"

        result = await auth.is_logged_in()
        assert result is False

    @pytest.mark.asyncio
    async def test_is_logged_in_returns_false_no_indicators(self, auth, mock_page):
        """验证无登录标识时 is_logged_in 返回 False。"""
        mock_page.url = "http://portal.example.com/portal/somepage"
        mock_page.locator().is_visible = AsyncMock(return_value=False)

        result = await auth.is_logged_in()
        assert result is False


class TestAuthFillCaptcha:
    """测试 AuthManager._fill_captcha_if_present() 方法。"""

    @pytest.mark.asyncio
    async def test_fill_captcha_if_present_no_captcha(self, auth, mock_page):
        """验证无验证码时返回 False。"""
        # 模拟所有验证码输入框不可见
        mock_page.locator().is_visible = AsyncMock(return_value=False)

        result = await auth._fill_captcha_if_present(mock_page)
        assert result is False

    @pytest.mark.asyncio
    async def test_fill_captcha_with_handler(self, mock_bm, mock_page):
        """验证提供 captcha_handler 时使用手动输入而非 OCR。"""
        from PIL import Image
        import io

        img = Image.new("RGB", (100, 40), color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        image_bytes = buf.getvalue()

        called = {"flag": False}

        def fake_handler(b):  # 同步回调（与 GUI 一致，to_thread 调用）
            called["flag"] = True
            return "ABC1"

        auth = AuthManager(mock_bm, captcha_handler=fake_handler)

        # 模拟检测到验证码：输入框可见、图片有 src、request.get 返回图片
        mock_page.locator().is_visible = AsyncMock(return_value=True)
        mock_page.locator().get_attribute = AsyncMock(return_value="/captcha.jpg")
        mock_page.request.get = AsyncMock(return_value=AsyncMock(ok=True, body=AsyncMock(return_value=image_bytes)))
        mock_page.locator().input_value = AsyncMock(return_value="ABC1")
        mock_page.evaluate = AsyncMock(return_value=None)

        result = await auth._fill_captcha_if_present(mock_page)
        assert result is True
        assert called["flag"] is True  # handler 被调用（未走 OCR）

    @pytest.mark.asyncio
    async def test_fill_captcha_handler_none_result(self, mock_bm, mock_page):
        """验证 handler 返回 None（放弃输入）时返回 False。"""
        from PIL import Image
        import io

        img = Image.new("RGB", (100, 40), color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        def fake_handler(b):
            return None

        auth = AuthManager(mock_bm, captcha_handler=fake_handler)

        mock_page.locator().is_visible = AsyncMock(return_value=True)
        mock_page.locator().get_attribute = AsyncMock(return_value="/captcha.jpg")
        mock_page.request.get = AsyncMock(return_value=AsyncMock(ok=True, body=AsyncMock(return_value=buf.getvalue())))

        result = await auth._fill_captcha_if_present(mock_page)
        assert result is False


class TestAuthCaptchaHandlerDefault:
    """验证不传 captcha_handler 时仍走 OCR（默认行为不变）。"""

    @pytest.mark.asyncio
    async def test_default_uses_ocr(self, auth, mock_page):
        from PIL import Image
        import io

        img = Image.new("RGB", (100, 40), color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        # 不传 handler → 走 OCR 分支
        assert auth._captcha_handler is None
        # 检测验证码：输入框可见、图片有 src、request.get 返回图片
        mock_page.locator().is_visible = AsyncMock(return_value=True)
        mock_page.locator().get_attribute = AsyncMock(return_value="/captcha.jpg")
        mock_page.request.get = AsyncMock(return_value=AsyncMock(ok=True, body=AsyncMock(return_value=buf.getvalue())))
        mock_page.locator().input_value = AsyncMock(return_value="X")
        mock_page.evaluate = AsyncMock(return_value=None)

        # 用 patch 替换 _ocr_captcha 观察是否被调用
        with patch.object(auth, "_ocr_captcha", new=AsyncMock(return_value="Q9Z")) as mock_ocr:
            result = await auth._fill_captcha_if_present(mock_page)
            mock_ocr.assert_called_once()
            assert result is True


class TestAuthPreprocessCaptcha:
    """测试 AuthManager._preprocess_captcha() 静态方法。"""

    def test_preprocess_captcha_returns_list(self):
        """验证 _preprocess_captcha 返回多策略结果列表。"""
        from PIL import Image
        import io

        # 创建一个简单的测试图片
        img = Image.new("RGB", (100, 40), color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        image_bytes = buf.getvalue()

        results = AuthManager._preprocess_captcha(image_bytes)

        # 至少有策略1和策略2的结果
        assert isinstance(results, list)
        assert len(results) >= 2
        # 每个结果都是 bytes
        for item in results:
            assert isinstance(item, bytes)
            assert len(item) > 0


class TestAuthEnsureUsernameTab:
    """测试 AuthManager._ensure_username_tab() 方法。"""

    @pytest.mark.asyncio
    async def test_ensure_username_tab_clicks_tab(self, auth, mock_page):
        """验证 _ensure_username_tab 点击用户名标签。"""
        mock_page.locator().is_visible = AsyncMock(return_value=True)

        result = await auth._ensure_username_tab(mock_page)
        assert result is True
        mock_page.locator().click.assert_awaited()

    @pytest.mark.asyncio
    async def test_ensure_username_tab_returns_false(self, auth, mock_page):
        """验证 _ensure_username_tab 所有选择器不可见时返回 False。"""
        mock_page.locator().is_visible = AsyncMock(return_value=False)

        result = await auth._ensure_username_tab(mock_page)
        assert result is False


class TestAuthClickLoginButton:
    """测试 AuthManager._click_login_button() 方法。"""

    @pytest.mark.asyncio
    async def test_click_login_button_tries_selectors(self, auth, mock_page):
        """验证 _click_login_button 按序尝试选择器。"""
        with patch("auth.safe_click", new_callable=AsyncMock) as mock_safe_click:
            # 第一个选择器成功
            mock_safe_click.return_value = True

            result = await auth._click_login_button(mock_page)

        assert result is True
        mock_safe_click.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_click_login_button_all_fail(self, auth, mock_page):
        """验证 _click_login_button 所有选择器失败时返回 False。"""
        with patch("auth.safe_click", new_callable=AsyncMock) as mock_safe_click:
            mock_safe_click.return_value = False

            result = await auth._click_login_button(mock_page)

        assert result is False
        # 验证尝试了所有选择器
        assert mock_safe_click.call_count == len(SELECTORS["AUTH"]["login_button"])


# ---------------------------------------------------------------------------
# 验证码截图 / 换一张 / OCR 重试
# ---------------------------------------------------------------------------


class TestAuthCaptchaCapture:
    """验证码优先截取页面已显示的图片，避免 HTTP GET 轮换服务端验证码。"""

    @pytest.mark.asyncio
    async def test_element_screenshot_avoids_http_refresh(self, auth, mock_page):
        img = mock_page.locator()
        img.evaluate = AsyncMock(return_value=True)
        img.screenshot = AsyncMock(return_value=b"\x89PNG-data")

        with patch.object(auth, "_fetch_captcha_image", new_callable=AsyncMock) as fetch:
            data = await auth._capture_captcha_image(mock_page, "/signup/captcha.jpg")

        assert data == b"\x89PNG-data"
        fetch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_falls_back_to_http_when_screenshot_fails(self, auth, mock_page):
        img = mock_page.locator()
        img.evaluate = AsyncMock(return_value=True)
        img.screenshot = AsyncMock(side_effect=RuntimeError("capture failed"))

        with patch.object(
            auth, "_fetch_captcha_image", new_callable=AsyncMock,
            return_value=b"http-bytes",
        ) as fetch:
            data = await auth._capture_captcha_image(mock_page, "/captcha.jpg")

        assert data == b"http-bytes"
        fetch.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_screenshot_timeout_falls_back_to_http(self, auth, mock_page):
        """元素截图等字体事件不返回时，5s 上限后立即走 HTTP 回退。"""
        img = mock_page.locator()
        img.evaluate = AsyncMock(return_value=True)
        img.screenshot = AsyncMock(return_value=b"should-not-be-used")

        async def _timeout(coro, timeout):
            coro.close()  # 避免未等待的协程告警
            raise asyncio.TimeoutError

        with patch("auth.asyncio.wait_for", new=_timeout), patch.object(
            auth, "_fetch_captcha_image", new_callable=AsyncMock,
            return_value=b"http-bytes",
        ) as fetch:
            data = await auth._capture_captcha_image(mock_page, "/captcha.jpg")

        assert data == b"http-bytes"
        fetch.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_falls_back_when_image_not_loaded(self, auth, mock_page):
        img = mock_page.locator()
        img.evaluate = AsyncMock(return_value=False)
        img.screenshot = AsyncMock(return_value=b"should-not-be-used")

        with patch.object(
            auth, "_fetch_captcha_image", new_callable=AsyncMock,
            return_value=b"http",
        ) as fetch:
            data = await auth._capture_captcha_image(mock_page, "/captcha.jpg")

        assert data == b"http"
        fetch.assert_awaited_once()
        img.screenshot.assert_not_awaited()


class TestAuthCaptchaRefresh:
    """验证码手动输入：换一张哨兵与取消语义。"""

    @pytest.mark.asyncio
    async def test_refresh_sentinel_reexecutes_handler(self, auth, mock_page):
        handler = MagicMock(side_effect=[CAPTCHA_REFRESH, "AB12"])
        auth._captcha_handler = handler
        mock_page.locator().is_visible = AsyncMock(return_value=True)
        mock_page.locator().get_attribute = AsyncMock(return_value="/captcha.jpg")

        with patch.object(
            auth, "_capture_captcha_image", new_callable=AsyncMock,
            return_value=b"png",
        ), patch.object(
            auth, "_refresh_captcha", new_callable=AsyncMock, return_value=True,
        ) as refresh, patch.object(
            auth, "_fill_captcha_input", new_callable=AsyncMock, return_value=True,
        ) as fill, patch("auth.config.UI_RENDER_WAIT", 0):
            result = await auth._fill_captcha_if_present(mock_page)

        assert result is True
        assert auth._captcha_present is True
        assert handler.call_count == 2
        refresh.assert_awaited_once()
        fill.assert_awaited_once_with(mock_page, "AB12")

    @pytest.mark.asyncio
    async def test_cancel_sets_state_and_error(self, auth, mock_page):
        auth._captcha_handler = lambda _b: None
        mock_page.locator().is_visible = AsyncMock(return_value=True)
        mock_page.locator().get_attribute = AsyncMock(return_value="/captcha.jpg")

        with patch.object(
            auth, "_capture_captcha_image", new_callable=AsyncMock,
            return_value=b"png",
        ):
            result = await auth._fill_captcha_if_present(mock_page)

        assert result is False
        assert auth._captcha_cancelled is True
        assert auth.last_error == "已取消验证码输入"

    @pytest.mark.asyncio
    async def test_ocr_refreshes_and_retries(self, auth, mock_page):
        mock_page.locator().is_visible = AsyncMock(return_value=True)
        mock_page.locator().get_attribute = AsyncMock(return_value="/captcha.jpg")

        with patch.object(
            auth, "_capture_captcha_image", new_callable=AsyncMock,
            return_value=b"png",
        ), patch.object(
            auth, "_ocr_captcha", new_callable=AsyncMock,
            side_effect=["", "OK"],
        ), patch.object(
            auth, "_refresh_captcha", new_callable=AsyncMock, return_value=True,
        ) as refresh, patch.object(
            auth, "_fill_captcha_input", new_callable=AsyncMock, return_value=True,
        ) as fill, patch("auth.config.UI_RENDER_WAIT", 0):
            result = await auth._fill_captcha_if_present(mock_page)

        assert result is True
        refresh.assert_awaited_once()
        fill.assert_awaited_once_with(mock_page, "OK")


# ---------------------------------------------------------------------------
# 登录错误透传 / 不盲目重试 / 截图异常不掩盖真实原因
# ---------------------------------------------------------------------------


def _patch_login_flow(auth, error_msg="", wait_result=None, safe_click_mock=None):
    """返回一组 patch 上下文，模拟表单填写成功与指定登录结果。"""
    if wait_result is None:
        wait_result = (False, error_msg)
    return [
        patch("auth.wait_for_element", new_callable=AsyncMock, return_value=True),
        patch("auth.safe_click", new_callable=AsyncMock, return_value=True),
        patch.object(auth, "_robust_fill", new_callable=AsyncMock, return_value=True),
        patch.object(auth, "_fill_captcha_if_present", new_callable=AsyncMock, return_value=True),
        patch.object(auth, "_clear_remember_cookies", new_callable=AsyncMock),
        patch.object(auth, "_direct_set_credentials", new_callable=AsyncMock),
        patch.object(auth, "_get_login_error_text", new_callable=AsyncMock, return_value=""),
        patch.object(
            auth, "_wait_for_login_result", new_callable=AsyncMock,
            return_value=wait_result,
        ),
    ]


class TestAuthLoginErrorReporting:
    @pytest.mark.asyncio
    async def test_generic_auth_error_not_retried_and_saved(self, auth, mock_page):
        """"用户名或密码错误"不自动重试（防止触发临时锁定），并记录原文。"""
        mock_page.url = "http://portal.example.com:8080/signup/login"
        patches = _patch_login_flow(auth, error_msg="用户名或密码错误。")
        with patches[0], patches[1] as click, patches[2], patches[3], \
                patches[4], patches[5], patches[6], patches[7]:
            result = await auth.login(max_retries=3)

        assert result is False
        assert auth.last_error == "用户名或密码错误。"
        assert click.await_count == 1  # 只提交一次

    @pytest.mark.asyncio
    async def test_screenshot_failure_does_not_mask_real_error(self, auth, mock_page):
        mock_page.url = "http://portal.example.com:8080/signup/login"
        auth._bm.take_screenshot = AsyncMock(side_effect=RuntimeError("font timeout"))
        patches = _patch_login_flow(auth, error_msg="用户名或密码错误。")
        with patches[0], patches[1], patches[2], patches[3], \
                patches[4], patches[5], patches[6], patches[7]:
            result = await auth.login()

        assert result is False
        assert auth.last_error == "用户名或密码错误。"

    @pytest.mark.asyncio
    async def test_captcha_cancel_aborts_before_submit(self, auth, mock_page):
        mock_page.url = "http://portal.example.com:8080/signup/login"

        async def cancel_captcha(_page):
            auth._captcha_cancelled = True
            auth.last_error = "已取消验证码输入"
            return False

        patches = _patch_login_flow(auth)
        patches[3] = patch.object(auth, "_fill_captcha_if_present", new=cancel_captcha)
        with patches[0], patches[1] as click, patches[2], patches[3], \
                patches[4], patches[5], patches[6], patches[7]:
            result = await auth.login()

        assert result is False
        assert auth.last_error == "已取消验证码输入"
        click.assert_not_awaited()  # 用户取消后不再提交表单


class TestAuthWaitForLoginResult:
    @pytest.mark.asyncio
    async def test_leaving_login_page_is_success(self, auth, mock_page):
        mock_page.url = "http://portal.example.com/portal/index.jsp"
        result = await auth._wait_for_login_result(mock_page)
        assert result == (True, "")

    @pytest.mark.asyncio
    async def test_stale_error_ignored_until_new_error(self, auth, mock_page):
        """点击前的旧错误不能被当成本次登录结果。"""
        mock_page.url = "http://portal.example.com:8080/signup/login"
        mock_page.locator().is_visible = AsyncMock(return_value=True)
        mock_page.locator().inner_text = AsyncMock(side_effect=["旧错误", "新错误"])

        with patch.object(auth, "_has_success_indicator", new_callable=AsyncMock,
                          return_value=False), \
                patch("auth.config.UI_SHORT_WAIT", 0):
            success, message = await auth._wait_for_login_result(
                mock_page, previous_error="旧错误"
            )

        assert success is False
        assert message == "新错误"
