"""认证模块 - 处理财务共享平台的登录与登录状态检测。

登录流程说明：
- 门户地址 门户地址会重定向到
  SSO 登录页面进行登录
- 登录采用 SSO Cookie 认证方式，登录成功后 cookie 自动管理
- 用户可能已经通过 SSO 会话登录，无需重复登录
"""

import asyncio
from typing import Optional
from urllib.parse import urljoin

from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from browser_manager import BrowserManager
import config
from logger import log_operation, log_error, log_audit, log_debug, mask_username
from page_utils import safe_click, wait_for_element
from ui_selectors import SELECTORS

# 兼容直接引用
PORTAL_URL = config.PORTAL_URL
FSSC_URL = config.FSSC_URL
USERNAME = config.USERNAME
PASSWORD = config.PASSWORD

# GUI 验证码弹窗"换一张"的哨兵返回值。
# 使用控制字符包裹，正常验证码（字母数字）不可能与之相等。
CAPTCHA_REFRESH = "\x00REFRESH\x00"

# 可安全重试的站点提示（验证码/必填项问题）。
# 账号或密码类错误绝不自动重试，避免连续失败触发账号临时锁定。
_RETRYABLE_LOGIN_ERRORS = ("验证码", "请输入信息", "请输入", "不能为空")

# 验证码元素截图不可用时，最多自动刷新 OCR 的次数
_CAPTCHA_OCR_ATTEMPTS = 3
# GUI 手动输入时允许用户连续"换一张"的次数
_CAPTCHA_REFRESH_LIMIT = 6

# 登录页上与登录结果无关、需忽略的错误文本（浏览器 Cookie 警告等）
_IGNORED_ERROR_FRAGMENTS = (
    "cookies disabled",
    "does not accept cookies",
    "single sign on will not work",
)


class AuthManager:
    """管理财务共享平台的登录认证。"""

    def __init__(
        self,
        browser_manager: BrowserManager,
        username: str | None = None,
        password: str | None = None,
        captcha_handler=None,
    ) -> None:
        """初始化认证管理器。

        Args:
            browser_manager: 浏览器管理器实例。
            username: 登录用户名，为 None 时使用 config.USERNAME（.env）。
            password: 登录密码，为 None 时使用 config.PASSWORD（.env）。
            captcha_handler: 验证码处理回调，签名 `(image_bytes: bytes) -> str | None`，
                接收验证码图片字节、返回用户输入的验证码（None 表示放弃，
                CAPTCHA_REFRESH 表示换一张）。
                为 None 时使用 ddddocr 自动识别（CLI 默认行为）。
        """
        self._bm = browser_manager
        self._username = username if username is not None else USERNAME
        self._password = password if password is not None else PASSWORD
        self._captcha_handler = captcha_handler

        # 最近一次登录失败的原始原因，供 GUI 展示（不再一律提示"检查密码"）
        self.last_error: str = ""
        # 验证码处理状态：区分"页面无验证码"与"用户取消/处理失败"
        self._captcha_present: bool = False
        self._captcha_cancelled: bool = False
        self._captcha_failed: bool = False

    async def login(self, max_retries: int = 3) -> bool:
        """执行自动登录流程，支持验证码错误时重试。

        导航至门户地址（会重定向到 SSO 登录页面），
        填写用户名密码并点击登录按钮，等待登录成功的标识出现。

        注意：本站点对"验证码错误"和"账号/密码错误"统一返回
        "用户名或密码错误。"，因此拿到该提示时不会自动重试，
        避免连续失败触发账号临时锁定。

        Args:
            max_retries: 验证码/必填项问题时的最大尝试次数。

        Returns:
            登录是否成功。失败原因记录在 ``last_error`` 中。
        """
        self.last_error = ""
        self._captcha_present = False
        self._captcha_cancelled = False
        self._captcha_failed = False
        log_operation("开始登录", f"URL: {PORTAL_URL}, 用户名: {mask_username(self._username)}")
        log_debug(
            "登录参数",
            f"密码长度={len(self._password or '')}, "
            f"验证码方式={'手动输入' if self._captcha_handler else 'OCR'}",
        )
        try:
            page = await self._bm.get_page()

            # 导航到门户地址（会重定向到 SSO 登录页面）
            await page.goto(PORTAL_URL, wait_until="domcontentloaded")
            await asyncio.sleep(config.UI_SHORT_WAIT)
            log_operation("页面已加载", f"标题: {await page.title()}, URL: {page.url}")

            # 检查是否已通过 SSO 登录（页面未重定向到登录页）
            if "login" not in page.url.lower():
                log_operation("SSO已登录", "页面未重定向到登录页，可能已通过SSO认证")
                log_audit("登录", PORTAL_URL, "已登录(SSO)")
                return True

            # 等待登录表单出现
            login_form_found = await self._wait_for_login_form(page)
            if not login_form_found:
                self.last_error = "未找到登录表单（页面结构可能已变化）"
                log_error("登录失败", self.last_error)
                await self._safe_screenshot("login_form_not_found")
                return False

            # 确保选中"用户名"登录方式（部分页面默认手机号）
            await self._ensure_username_tab(page)

            # 填写用户名
            username_filled = await self._fill_username(page)
            if not username_filled:
                self.last_error = "无法填写用户名"
                log_error("登录失败", self.last_error)
                return False

            # 填写密码
            password_filled = await self._fill_password(page)
            if not password_filled:
                self.last_error = "无法填写密码"
                log_error("登录失败", self.last_error)
                return False

            # 清除页面记住用户名相关的 cookie，防止自动填充覆盖
            await self._clear_remember_cookies(page)

            # 最终确认用户名和密码（通过 JS 直接设置，避免异步自动填充覆盖）
            await self._direct_set_credentials(page)

            # 尝试登录，验证码错误时重试
            for attempt in range(1, max_retries + 1):
                # 验证码错误后页面可能刷新导致凭据被清空，每次重试都重新填写
                if attempt > 1:
                    log_operation("重新填写凭据", f"第 {attempt} 次尝试")
                    if not await self._fill_username(page) or \
                            not await self._fill_password(page):
                        self.last_error = "重新填写用户名/密码失败"
                        log_error("登录失败", self.last_error)
                        await self._safe_screenshot("login_refill_failed")
                        return False
                    await self._clear_remember_cookies(page)
                    await self._direct_set_credentials(page)

                # 填写验证码（如果存在）
                await self._fill_captcha_if_present(page)
                if self._captcha_cancelled or self._captcha_failed:
                    self.last_error = self.last_error or "验证码处理失败"
                    log_audit("登录", PORTAL_URL, f"失败: {self.last_error}")
                    log_error("登录失败", self.last_error)
                    await self._safe_screenshot("login_captcha_failed")
                    return False

                # 记录点击前页面上的错误提示，避免把上一次的旧错误当成新结果
                previous_error = await self._get_login_error_text(page)

                # 点击登录按钮
                login_clicked = await self._click_login_button(page)
                if not login_clicked:
                    self.last_error = "无法点击登录按钮"
                    log_error("登录失败", self.last_error)
                    return False

                # 等待登录结果
                success, error_msg = await self._wait_for_login_result(
                    page, previous_error=previous_error
                )
                if success:
                    log_audit("登录", PORTAL_URL, "成功")
                    log_operation("登录成功")
                    return True

                # 检查是否为验证码错误或表单信息缺失（可能因验证码未填写成功）
                should_retry = any(
                    kw in (error_msg or "") for kw in _RETRYABLE_LOGIN_ERRORS
                )
                if should_retry and attempt < max_retries:
                    log_operation(
                        "登录失败",
                        f"第 {attempt} 次尝试失败: {error_msg}，准备刷新验证码重试",
                    )
                    await self._refresh_captcha(page)
                    await asyncio.sleep(config.UI_SHORT_WAIT)
                    continue

                # 非验证码错误或已用完重试次数：记录网站真实提示，不自动重试
                # （帐号/密码错误连续提交可能触发临时锁定）
                self.last_error = error_msg or "登录后未检测到成功标识"
                await self._safe_screenshot("login_failed")
                log_audit("登录", PORTAL_URL, f"失败: {error_msg}")
                log_operation("网站返回的登录提示", error_msg or "（无提示）")
                log_error("登录失败", self.last_error)
                return False

            return False

        except PlaywrightTimeout as e:
            self.last_error = "登录超时（页面加载或操作超时）"
            log_error("登录超时", e)
            await self._safe_screenshot("login_timeout")
            return False
        except Exception as e:
            self.last_error = f"登录异常: {e}"
            log_error("登录异常", e)
            await self._safe_screenshot("login_error")
            return False

    async def _safe_screenshot(self, name: str) -> None:
        """保存调试截图，失败只记日志，绝不覆盖真实登录错误。

        截图可能因完整页面字体加载而超时；旧实现让截图异常冒泡，
        把"用户名或密码错误"伪装成"登录超时/任务异常"。
        """
        try:
            await self._bm.take_screenshot(name)
        except Exception as e:
            log_error(f"保存截图失败 ({name})", e)

    async def is_logged_in(self) -> bool:
        """检查当前是否已登录。

        通过检测页面上的登录成功标识（如仪表盘、菜单、用户信息等）
        来判断是否已处于登录状态。

        Returns:
            是否已登录。
        """
        log_operation("检查登录状态")
        try:
            page = await self._bm.get_page()
            current_url = page.url

            # 如果仍在登录页面，则未登录
            if "login" in current_url.lower():
                log_operation("登录状态检查", "当前在登录页面，未登录")
                return False

            # 检查常见的登录成功标识
            for selector in SELECTORS["AUTH"]["logged_in_indicators"]:
                try:
                    element = page.locator(selector).first
                    if await element.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        log_operation("登录状态检查", "检测到已登录标识")
                        return True
                except Exception as e:
                    log_error("登录状态标识检测", e)
                    continue

            log_operation("登录状态检查", "未检测到登录标识")
            return False

        except Exception as e:
            log_error("检查登录状态异常", e)
            return False

    async def login_fssc(self) -> bool:
        """登录财务共享平台（FSSC）。

        导航至 FSSC 地址后，若页面仍处于登录状态，则填写用户名密码并提交。
        财务共享平台有独立的登录页，需要单独认证。

        Returns:
            登录是否成功。
        """
        log_operation("开始登录财务共享平台", f"URL: {FSSC_URL}")
        self.last_error = ""
        try:
            page = await self._bm.get_page()
            await page.goto(FSSC_URL, wait_until="domcontentloaded")
            await asyncio.sleep(config.UI_SHORT_WAIT)
            log_operation("财务共享平台页面已加载", f"URL: {page.url}, 标题: {await page.title()}")

            # 如果已登录（URL 不含 login），直接返回成功
            if "login" not in page.url.lower():
                log_operation("财务共享平台已登录", f"URL: {page.url}")
                log_audit("登录财务共享平台", FSSC_URL, "已登录")
                return True

            # 填写用户名
            if not await self._robust_fill(page, SELECTORS["AUTH"]["fssc_username"][0], self._username):
                log_error("登录财务共享平台", "用户名填写失败")
                return False
            log_operation("FSSC用户名", "已填写" if self._username else "未填写")

            # 填写密码（FSSC 使用 input#password1 作为可见密码输入框）
            if not await self._robust_fill(page, SELECTORS["AUTH"]["fssc_password"][0], self._password):
                log_error("登录财务共享平台", "密码填写失败")
                return False
            log_operation("FSSC密码", "已填写" if self._password else "未填写")

            # 点击登录按钮，JS 会自动将密码转为 md5 并提交
            if not await safe_click(page, SELECTORS["AUTH"]["fssc_login_button"][0]):
                log_error("登录财务共享平台", "登录按钮点击失败")
                return False

            # 等待跳转
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=config.UI_LOAD_TIMEOUT_MS)
            except PlaywrightTimeout:
                pass
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

            if "login" not in page.url.lower():
                log_audit("登录财务共享平台", FSSC_URL, "成功")
                log_operation("财务共享平台登录成功")
                return True
            else:
                await self._safe_screenshot("fssc_login_failed")
                log_audit("登录财务共享平台", FSSC_URL, "失败")
                log_error("登录财务共享平台", "登录后仍在登录页")
                self.last_error = "财务共享平台登录后仍在登录页"
                return False

        except Exception as e:
            log_error("登录财务共享平台异常", e)
            self.last_error = f"财务共享平台登录异常: {e}"
            await self._safe_screenshot("fssc_login_error")
            return False

    async def _wait_for_login_form(self, page: Page) -> bool:
        """等待登录表单加载。

        尝试多种选择器以适配不同的登录页面布局。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否找到登录表单。
        """
        for selector in SELECTORS["AUTH"]["login_form_username"]:
            if await wait_for_element(page, selector, timeout=config.UI_ELEMENT_TIMEOUT_MS):
                log_operation("找到用户名输入框", f"选择器: {selector}")
                return True

        log_error("等待登录表单", "所有选择器均未匹配")
        return False

    async def _fill_username(self, page: Page) -> bool:
        """填写用户名，尝试多种选择器并验证结果。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否成功填写。
        """
        for selector in SELECTORS["AUTH"]["fill_username"]:
            if await self._robust_fill(page, selector, self._username):
                log_operation("用户名填写成功", f"选择器: {selector}")
                return True

        log_error("填写用户名", "所有选择器均失败")
        return False

    async def _fill_password(self, page: Page) -> bool:
        """填写密码，尝试多种选择器并验证结果。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否成功填写。
        """
        for selector in SELECTORS["AUTH"]["fill_password"]:
            if await self._robust_fill(page, selector, self._password):
                log_operation("密码填写成功", f"选择器: {selector}")
                return True

        log_error("填写密码", "所有选择器均失败")
        return False

    async def _robust_fill(self, page: Page, selector: str, value: str) -> bool:
        """稳健填充输入框，处理页面自动填充覆盖的情况。

        Args:
            page: Playwright Page 对象。
            selector: 输入框选择器。
            value: 要填入的值。

        Returns:
            是否成功填充并验证通过。
        """
        try:
            el = page.locator(selector).first
            await el.wait_for(state="visible", timeout=config.UI_ELEMENT_TIMEOUT_MS)

            # 方法1：使用 Playwright 的 fill（先清空再填充）
            await el.fill("")
            await asyncio.sleep(config.UI_MICRO_WAIT)
            await el.fill(value)
            await asyncio.sleep(config.UI_INPUT_WAIT)

            # 验证值是否正确设置
            actual = await el.input_value()
            if actual == value:
                return True

            # 方法2：通过 JS 设置值并触发事件（应对 jQuery 自动填充覆盖）
            await el.click()
            await page.keyboard.press("Control+a")
            await page.keyboard.press("Delete")
            await el.type(value, delay=10)
            await page.evaluate(
                """(args) => {
                    const el = document.querySelector(args.selector);
                    if (el) {
                        el.value = args.value;
                        el.dispatchEvent(new Event('input', { bubbles: true }));
                        el.dispatchEvent(new Event('change', { bubbles: true }));
                        el.dispatchEvent(new Event('keyup', { bubbles: true }));
                    }
                }""",
                {"selector": selector, "value": value},
            )
            await asyncio.sleep(config.UI_INPUT_WAIT)
            actual = await el.input_value()
            return actual == value
        except Exception as e:
            log_error(f"稳健填充失败 ({selector})", e)
            return False

    async def _clear_remember_cookies(self, page: Page) -> None:
        """清除登录页记住用户名的 cookie，避免自动填充覆盖凭据。

        Args:
            page: Playwright Page 对象。
        """
        try:
            await page.evaluate(
                """() => {
                    try {
                        if (typeof $ !== 'undefined' && $.cookie) {
                            $.cookie('signup.lh.un', null);
                            $.cookie('signup.lh.irb', null);
                            $.cookie('signup.lh.tp', null);
                        }
                    } catch (e) {}
                    document.cookie = 'signup.lh.un=; expires=Thu, 01 Jan 1970 00:00:00 UTC; path=/;';
                    document.cookie = 'signup.lh.irb=; expires=Thu, 01 Jan 1970 00:00:00 UTC; path=/;';
                    document.cookie = 'signup.lh.tp=; expires=Thu, 01 Jan 1970 00:00:00 UTC; path=/;';
                }"""
            )
            log_operation("清除记住用户名cookie")
        except Exception as e:
            log_error("清除记住用户名cookie失败", e)

    async def _direct_set_credentials(self, page: Page) -> bool:
        """通过 JavaScript 直接设置用户名和密码，并触发必要事件。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否成功设置。
        """
        try:
            await page.evaluate(
                """(args) => {
                    const usernameEl = document.querySelector('input[name="username"], input#username, input[type="text"]');
                    const passwordEl = document.querySelector('input[name="password"], input#password, input[type="password"]');
                    if (usernameEl) {
                        usernameEl.value = args.username;
                        usernameEl.dispatchEvent(new Event('input', { bubbles: true }));
                        usernameEl.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                    if (passwordEl) {
                        passwordEl.value = args.password;
                        passwordEl.dispatchEvent(new Event('input', { bubbles: true }));
                        passwordEl.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                    return { username: usernameEl ? usernameEl.value : null, password: passwordEl ? passwordEl.value : null };
                }""",
                {"username": self._username, "password": self._password},
            )
            await asyncio.sleep(config.UI_CLICK_WAIT)
            log_operation("直接设置凭据", "凭据已设置")
            return True
        except Exception as e:
            log_error("直接设置凭据失败", e)
            return False

    async def _ensure_username_tab(self, page: Page) -> bool:
        """确保选中"用户名"登录方式。

        部分登录页默认展示手机号登录，需先点击用户名标签。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否成功选中用户名登录方式。
        """
        for selector in SELECTORS["AUTH"]["username_tab"]:
            try:
                tab = page.locator(selector).first
                if await tab.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    await tab.click()
                    log_operation("点击用户名登录标签", f"选择器: {selector}")
                    await asyncio.sleep(config.UI_RENDER_WAIT)
                    return True
            except Exception as e:
                log_error("用户名登录标签切换", e)
                continue
        return False

    async def _detect_captcha(self, page: Page) -> Optional[str]:
        """检测验证码图片并返回其 src。

        定位验证码输入框与图片元素，返回图片的 src 属性。
        无验证码或未找到图片源时返回 None。

        Args:
            page: Playwright Page 对象。

        Returns:
            验证码图片的 src 字符串，无验证码时返回 None。
        """
        captcha_input_selectors = SELECTORS["AUTH"]["captcha_input"]
        captcha_img_selectors = SELECTORS["AUTH"]["captcha_image"]

        # 先确认验证码输入框存在
        input_found = False
        for selector in captcha_input_selectors:
            try:
                el = page.locator(selector).first
                if await el.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    input_found = True
                    break
            except Exception as e:
                log_error("验证码输入框检测", e)
                continue

        if not input_found:
            return None

        log_operation("检测到验证码输入框", "准备获取验证码图片")

        # 查找验证码图片并获取图片 URL
        for selector in captcha_img_selectors:
            try:
                img = page.locator(selector).first
                if await img.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    img_src = await img.get_attribute("src") or ""
                    if img_src:
                        return img_src
            except Exception as e:
                log_error("验证码图片检测", e)
                continue

        log_operation("验证码图片", "未找到图片源")
        return None

    async def _fetch_captcha_image(self, page: Page, img_src: str) -> Optional[bytes]:
        """获取验证码图片字节。

        通过页面请求（复用 Cookie）获取验证码原图，支持相对/绝对 URL。
        HTTP 错误或异常时返回 None。

        Args:
            page: Playwright Page 对象。
            img_src: 验证码图片的 src（相对或绝对 URL）。

        Returns:
            图片字节数据，失败返回 None。
        """
        try:
            if img_src.startswith("/") or not img_src.startswith("http"):
                img_src = urljoin(page.url, img_src)
            response = await page.request.get(img_src)
            if not response.ok:
                log_operation("验证码图片获取失败", f"HTTP {response.status}: {img_src}")
                return None
            return await response.body()
        except Exception as e:
            log_error("获取验证码图片失败", e)
            return None

    async def _capture_captcha_image(self, page: Page, img_src: str) -> Optional[bytes]:
        """截取页面上"当前已显示"的验证码图片（优先，不触发刷新）。

        验证码接口每 GET 一次就会在服务端生成新验证码；用 HTTP 重新请求
        会让页面显示与用户看到的图片不一致（有界面模式下尤其容易输错）。
        直接对 img 元素截图可拿到用户眼前的那一张，不会轮换会话验证码。

        Args:
            page: Playwright Page 对象。
            img_src: 验证码图片 src，仅在元素截图不可用时作为 HTTP 兜底。

        Returns:
            图片字节，失败返回 None。
        """
        for selector in SELECTORS["AUTH"]["captcha_image"]:
            try:
                img = page.locator(selector).first
                if not await img.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    continue
                try:
                    loaded = await img.evaluate(
                        "(el) => !!(el && el.complete && el.naturalWidth > 0)"
                    )
                    if not loaded:
                        log_operation("验证码图片", f"元素尚未加载完成: {selector}")
                        break
                    try:
                        # 元素截图会等 document.fonts.ready；部分登录页
                        # 字体事件永不触发，Playwright 会一直等到页面默认
                        # 超时（实测 30s）。这里硬性 5s 上限，超时立即走
                        # HTTP 回退，避免每次登录白等半分钟。
                        data = await asyncio.wait_for(
                            img.screenshot(
                                type="png", timeout=config.UI_ELEMENT_TIMEOUT_MS
                            ),
                            timeout=5.0,
                        )
                    except asyncio.TimeoutError:
                        log_operation(
                            "验证码截图",
                            "元素截图 5s 未完成，回退 HTTP 获取",
                        )
                        break
                    if isinstance(data, (bytes, bytearray)) and data:
                        log_operation(
                            "验证码截图完成",
                            f"{len(data)} 字节（未刷新服务端验证码）",
                        )
                        return bytes(data)
                except Exception as e:
                    log_error("验证码元素截图失败", e)
                    break
            except Exception as e:
                log_error("验证码元素定位", e)
                continue

        # 兜底：HTTP 重新获取（会轮换服务端验证码，页面显示随之失效）
        log_operation("验证码截图", "元素截图不可用，回退 HTTP 获取（会刷新验证码）")
        return await self._fetch_captcha_image(page, img_src)

    async def _ocr_captcha(self, image_bytes: bytes) -> str:
        """对验证码图片执行多策略 OCR，返回最佳识别结果。

        使用 ddddocr 对预处理后的图片逐策略识别，按长度评分选优；
        所有策略失败时回退到备用 OCR。

        Args:
            image_bytes: 原始验证码图片字节。

        Returns:
            最佳识别结果字符串，无结果时返回空字符串。
        """
        try:
            import ddddocr

            processed_list = self._preprocess_captcha(image_bytes)
            ocr = ddddocr.DdddOcr(show_ad=False)

            best_code = ""
            best_score = 0

            for processed_bytes in processed_list:
                try:
                    code = ocr.classification(processed_bytes)
                    if code:
                        cleaned = "".join(ch for ch in code if ch.isalnum())
                        final_code = cleaned if cleaned else code
                        # 验证码通常为4-6位字母数字
                        score = len(final_code) if 4 <= len(final_code) <= 6 else 0
                        if score > best_score:
                            best_code = final_code
                            best_score = score
                            log_operation("验证码OCR", f"策略识别结果: {code} -> {final_code}, 长度评分: {score}")
                except Exception as e:
                    log_error("验证码OCR单策略失败", e)
                    continue

            if not best_code:
                # 所有 ddddocr 策略均失败，尝试备用OCR
                best_code = await self._fallback_ocr(image_bytes)

            return best_code
        except Exception as e:
            log_error("验证码识别失败", e)
            return ""

    async def _fill_captcha_input(self, page: Page, best_code: str) -> bool:
        """将识别结果填入验证码输入框。

        先用 Playwright fill 填写，验证后若不一致则用 JS 回退设置。

        Args:
            page: Playwright Page 对象。
            best_code: 识别出的验证码字符串。

        Returns:
            是否成功填写。
        """
        captcha_input_selectors = SELECTORS["AUTH"]["captcha_input"]
        input_selector = ""
        input_el = None

        for selector in captcha_input_selectors:
            try:
                el = page.locator(selector).first
                if await el.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    input_el = el
                    input_selector = selector
                    break
            except Exception as e:
                log_error("验证码输入框定位", e)
                continue

        if input_el is None:
            return False

        await input_el.fill("")
        await asyncio.sleep(config.UI_MICRO_WAIT)
        await input_el.fill(best_code)
        await asyncio.sleep(config.UI_INPUT_WAIT)
        # 验证填写结果
        actual = await input_el.input_value()
        if actual != best_code:
            await page.evaluate(
                """(args) => {
                    const el = document.querySelector(args.selector);
                    if (el) {
                        el.value = args.value;
                        el.dispatchEvent(new Event('input', { bubbles: true }));
                        el.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                }""",
                {"selector": input_selector, "value": best_code},
            )
            await asyncio.sleep(config.UI_INPUT_WAIT)
        log_operation("验证码填写完成", f"结果: {best_code}")
        return True

    async def _fill_captcha_if_present(self, page: Page) -> bool:
        """如果页面存在验证码输入框，填写验证码。

        有 captcha_handler（GUI 手动输入）时：
          截取页面已显示的验证码 → 调用回调等待用户输入 → 填写。
          用户可返回 ``CAPTCHA_REFRESH`` 要求换一张；返回 None 视为取消。
        无 handler（CLI）时：
          使用 ddddocr 自动识别；识别失败会刷新验证码后重试若干次。

        判定状态会写入 ``_captcha_present`` / ``_captcha_cancelled`` /
        ``_captcha_failed``，供调用方区分"无验证码"与"验证码处理失败"。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否成功填写验证码；无验证码或失败时返回 False。
        """
        self._captcha_present = False
        self._captcha_cancelled = False
        self._captcha_failed = False
        try:
            img_src = await self._detect_captcha(page)
            if not img_src:
                return False
            self._captcha_present = True

            if self._captcha_handler is not None:
                # GUI 手动输入：回调在界面线程弹出验证码窗口并等待输入
                for _ in range(_CAPTCHA_REFRESH_LIMIT):
                    image_bytes = await self._capture_captcha_image(page, img_src)
                    if not image_bytes:
                        self._captcha_failed = True
                        self.last_error = "验证码图片获取失败"
                        return False

                    try:
                        best_code = await asyncio.to_thread(
                            self._captcha_handler, image_bytes
                        )
                    except Exception as e:
                        log_error("验证码手动输入异常", e)
                        self._captcha_failed = True
                        self.last_error = "验证码输入窗口异常"
                        return False

                    if best_code == CAPTCHA_REFRESH:
                        log_operation("验证码", "用户请求换一张")
                        if not await self._refresh_captcha(page):
                            self._captcha_failed = True
                            self.last_error = "验证码刷新失败"
                            return False
                        await asyncio.sleep(config.UI_RENDER_WAIT)
                        continue

                    if not best_code:
                        self._captcha_cancelled = True
                        self.last_error = "已取消验证码输入"
                        return False

                    _filled = await self._fill_captcha_input(page, best_code)
                    if not _filled:
                        self._captcha_failed = True
                        self.last_error = "验证码填写失败"
                    return _filled

                self._captcha_failed = True
                self.last_error = "验证码刷新次数过多"
                return False

            for attempt in range(_CAPTCHA_OCR_ATTEMPTS):
                image_bytes = await self._capture_captcha_image(page, img_src)
                if not image_bytes:
                    self._captcha_failed = True
                    self.last_error = "验证码图片获取失败"
                    return False

                best_code = await self._ocr_captcha(image_bytes)
                if best_code:
                    _filled = await self._fill_captcha_input(page, best_code)
                    if not _filled:
                        self._captcha_failed = True
                        self.last_error = "验证码填写失败"
                    return _filled

                if attempt < _CAPTCHA_OCR_ATTEMPTS - 1:
                    log_operation("验证码识别失败", "刷新验证码后重试")
                    await self._refresh_captcha(page)
                    await asyncio.sleep(config.UI_RENDER_WAIT)

            self._captcha_failed = True
            self.last_error = "验证码自动识别失败"
            return False
        except Exception as e:
            log_error("验证码识别并填写异常", e)
            self._captcha_failed = True
            self.last_error = "验证码处理异常"
            return False

    async def _fallback_ocr(self, image_bytes: bytes) -> str:
        """备用OCR识别方案，当 ddddocr 失败时调用。

        可接入商业OCR服务（如百度OCR、腾讯OCR等）。
        当前为占位实现，返回空字符串。

        Args:
            image_bytes: 原始图片字节。

        Returns:
            识别结果文本，失败返回空字符串。
        """
        # TODO: 接入商业OCR API
        # 示例：百度OCR
        # import aiohttp
        # async with aiohttp.ClientSession() as session:
        #     # 获取access_token
        #     # 调用OCR接口
        #     pass
        log_operation("备用OCR", "当前未配置商业OCR，跳过")
        return ""

    async def _refresh_captcha(self, page: Page) -> bool:
        """刷新验证码图片。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否成功刷新。
        """
        try:
            img = page.locator(SELECTORS["AUTH"]["captcha_refresh"][0]).first
            if await img.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                await img.click()
                log_operation("刷新验证码")
                return True
        except Exception as e:
            log_error("刷新验证码失败", e)
        return False

    @staticmethod
    def _preprocess_captcha(image_bytes: bytes) -> list[bytes]:
        """对验证码图片进行多策略预处理，返回所有策略的预处理结果。

        处理流程：
        策略1: 灰度化 -> 自动对比度增强 -> 二值化
        策略2: 灰度化 -> 中值滤波去噪 -> 二值化
        策略3: 灰度化 -> 形态学开运算 -> 二值化

        Args:
            image_bytes: 原始图片字节。

        Returns:
            预处理后的图片字节列表，按优先级排序。
        """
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
        filtered = gray.filter(ImageFilter.MedianFilter(size=3))
        binary2 = filtered.point(lambda p: 255 if p > 130 else 0, mode="1")
        output2 = io.BytesIO()
        binary2.save(output2, format="PNG")
        results.append(output2.getvalue())

        # 策略3: 形态学开运算（先腐蚀后膨胀）去噪 + 二值化
        try:
            # 使用 MinFilter(3) 模拟腐蚀，MaxFilter(3) 模拟膨胀，组合为开运算
            # binary1 为 mode "1"，转 "L" 以确保 MinFilter/MaxFilter 兼容
            eroded = binary1.convert("L").filter(ImageFilter.MinFilter(size=3))
            opened = eroded.filter(ImageFilter.MaxFilter(size=3))
            output3 = io.BytesIO()
            opened.save(output3, format="PNG")
            results.append(output3.getvalue())
        except Exception as e:
            log_error("验证码形态学预处理", e)
            # 形态学操作失败时跳过策略3
            pass

        return results

    async def _click_login_button(self, page: Page) -> bool:
        """点击登录按钮，尝试多种选择器。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否成功点击。
        """
        for selector in SELECTORS["AUTH"]["login_button"]:
            if await safe_click(page, selector):
                log_operation("登录按钮点击成功", f"选择器: {selector}")
                return True

        log_error("点击登录按钮", "所有选择器均失败")
        return False

    async def _wait_for_login_result(
        self, page: Page, previous_error: str = ""
    ) -> tuple[bool, str]:
        """等待登录结果，返回是否成功及错误信息。

        Args:
            page: Playwright Page 对象。
            previous_error: 点击登录前页面上已有的错误文本。用于识别旧提示，
                避免页面未刷新时把上一次的失败误判为本次结果。

        Returns:
            (是否成功, 错误信息)。
        """
        # 等待页面跳转或加载完成，最多 20 秒
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=config.UI_LOAD_TIMEOUT_MS)
        except PlaywrightTimeout:
            pass

        # 错误提示可能在 DOMContentLoaded 之后才渲染，轮询一段时间
        rounds = max(10, min(20, int(config.UI_LOAD_TIMEOUT_MS / 1000)))
        saw_error_cleared = not previous_error
        stale_rounds = 0
        for attempt_i in range(rounds):
            current_url = page.url
            if "login" not in current_url.lower():
                log_operation("登录成功判断", "URL 已离开登录页面")
                log_debug("登录判定", f"第{attempt_i + 1}轮 URL 离开登录页: {current_url[:100]}")
                return True, ""

            # 检查错误提示
            error_text = await self._get_login_error_text(page)
            if error_text:
                is_stale = (not saw_error_cleared) and error_text == previous_error
                if is_stale:
                    # 页面尚未刷新：旧提示还停留在页面上，继续观察，
                    # 给新一次提交留出导航/渲染时间（最多约 5 秒）
                    stale_rounds += 1
                    log_debug(
                        "登录判定",
                        f"第{attempt_i + 1}轮 仍是点击前的旧提示"
                        f"（{stale_rounds}）: {error_text[:100]}",
                    )
                    if stale_rounds < 5:
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        continue
                log_debug("登录判定", f"第{attempt_i + 1}轮 检测到错误提示: {error_text[:100]}")
                return False, error_text
            else:
                saw_error_cleared = True
                stale_rounds = 0

            # 检查是否出现登录成功标识（URL 仍是登录页时需谨慎，选择器已排除页头）
            if await self._has_success_indicator(page):
                log_debug("登录判定", f"第{attempt_i + 1}轮 检测到成功标识")
                return True, ""

            log_debug("登录判定",
                      f"第{attempt_i + 1}轮 未离开登录页，URL={current_url[:100]}")
            await asyncio.sleep(config.UI_SHORT_WAIT)

        # 最后检查一次 URL
        if "login" not in page.url.lower():
            log_debug("登录判定", f"末轮 URL 离开登录页: {page.url[:100]}")
            return True, ""

        log_debug("登录判定", "轮询结束仍未检测到成功，判定超时")
        return False, "登录超时，未检测到成功标识"

    async def _get_login_error_text(self, page: Page) -> str:
        """获取登录页面上的错误提示文本。

        忽略浏览器 Cookie 警告等与登录结果无关的文本。

        Args:
            page: Playwright Page 对象。

        Returns:
            错误文本，无错误时返回空字符串。
        """
        for selector in SELECTORS["AUTH"]["login_error"]:
            try:
                el = page.locator(selector).first
                if await el.is_visible(timeout=config.UI_PROBE_TIMEOUT_MS):
                    text = (await el.inner_text()).strip()
                    if text and not any(
                        frag in text.lower() for frag in _IGNORED_ERROR_FRAGMENTS
                    ):
                        return text
            except Exception as e:
                log_error("登录错误文本获取", e)
                continue
        return ""

    async def _has_success_indicator(self, page: Page) -> bool:
        """检查页面上是否存在登录成功标识。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否存在成功标识。
        """
        for selector in SELECTORS["AUTH"]["success_indicator"]:
            try:
                element = page.locator(selector).first
                if await element.is_visible(timeout=config.UI_PROBE_TIMEOUT_MS):
                    return True
            except Exception as e:
                log_error("登录成功标识检测", e)
                continue
        return False
