"""导航模块 - 财务共享平台的菜单导航与页面跳转。

页面结构说明：
- 门户登录后，财务共享平台地址为 财务共享平台地址
- 左侧边栏菜单：资金管理 → 付款池资金 / 付款池会计 / 待付池
- 主内容区域在 Iframe 中加载
"""

import asyncio
import socket
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeout

from browser_manager import BrowserManager
from auth import AuthManager
from logger import log_operation, log_error, log_audit
from page_utils import safe_click, recover_from_error
from ui_selectors import SELECTORS
import config

# 兼容直接引用
PORTAL_URL = config.PORTAL_URL
FSSC_BASE_URL = config.FSSC_BASE_URL

# 可重试的 Chromium 链路级错误码：超时、断连、DNS 抖动等。
# 只有这类"根本没连上"的失败才退避重试；元素找不到之类的业务失败不重试。
_TRANSIENT_NET_ERRORS = (
    "ERR_CONNECTION_TIMED_OUT",
    "ERR_CONNECTION_RESET",
    "ERR_CONNECTION_CLOSED",
    "ERR_CONNECTION_ABORTED",
    "ERR_CONNECTION_REFUSED",
    "ERR_CONNECTION_FAILED",
    "ERR_TIMED_OUT",
    "ERR_EMPTY_RESPONSE",
    "ERR_NETWORK_CHANGED",
    "ERR_INTERNET_DISCONNECTED",
    "ERR_ADDRESS_UNREACHABLE",
    "ERR_NAME_NOT_RESOLVED",
    "ERR_SOCKET_TIMEOUT",
)


def _split_host_port(base_url: str) -> tuple[str, int]:
    """从站点 URL 解析出 (host, port)，缺省按 scheme 取 80/443。"""
    parsed = urlparse(base_url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return host, port


def _tcp_reachable(host: str, port: int, timeout: float) -> tuple[bool, str]:
    """TCP 预检：判断站点端口是否可达，不依赖浏览器网络栈。

    Returns:
        (是否可达, 失败原因)。失败原因可直接展示给用户。
    """
    if not host:
        return False, "站点地址为空"
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except socket.gaierror:
        return False, "域名解析失败"
    except (TimeoutError, socket.timeout):
        return False, "连接超时"
    except OSError as exc:
        return False, f"连接失败（{exc.strerror or exc.__class__.__name__}）"


def _network_error_code(exc: BaseException) -> str:
    """提取 Chromium 网络错误码（如 ERR_CONNECTION_TIMED_OUT），无则返回空串。"""
    text = str(exc)
    marker = "net::"
    idx = text.find(marker)
    if idx < 0:
        return ""
    code = ""
    for ch in text[idx + len(marker):]:
        if ch.isalnum() or ch == "_":
            code += ch
        else:
            break
    return code


def _is_transient_network_error(exc: BaseException) -> bool:
    """是否为可重试的链路级错误（超时/断连/DNS 抖动等）。"""
    code = _network_error_code(exc)
    return bool(code) and code in _TRANSIENT_NET_ERRORS


class Navigator:
    """管理财务共享平台的导航流程，从门户首页到目标功能模块。"""

    def __init__(
        self,
        browser_manager: BrowserManager,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        """初始化导航器。

        Args:
            browser_manager: 浏览器管理器实例。
            username: 登录用户名，为 None 时用 config/.env。
            password: 登录密码，为 None 时用 config/.env。
        """
        self._bm = browser_manager
        self._auth = AuthManager(browser_manager, username=username, password=password)
        self._username = username
        self._password = password
        # 失败诊断：让 GUI 能显示"卡在哪一步、为什么"，而不是笼统的一句导航失败
        self.failed_stage: str = ""
        self.last_error: str = ""
        # 标记失败是否为链路级（网络/TCP），供上层决定是否值得再整体重试一次
        self.network_error: bool = False

    def _fail(self, stage: str, message: str, *, network: bool = False) -> None:
        """记录失败阶段与原因，供 GUI/CLI 展示。"""
        self.failed_stage = stage
        self.last_error = message
        self.network_error = network

    def failure_message(self, target: str = "付款池会计") -> str:
        """生成给用户看的导航失败文案（失败阶段 + 真实原因）。"""
        stage = (self.failed_stage or "").strip()
        detail = (self.last_error or "").strip()
        msg = f"导航到{target}失败（{stage}阶段）" if stage else f"导航到{target}失败"
        if detail:
            msg += f"：\n{detail}"
        return msg

    async def go_to_financial_platform(self) -> bool:
        """导航到财务共享平台并完成登录。

        通过门户首页的 SSO 接口获取 token，然后跳转财务共享平台，
        避免直接访问 FSSC 登录页导致凭据不通用的问题。
        链路级失败（超时/断连）会先做 TCP 预检并按退避重试，
        最终失败时真实原因写入 last_error。

        Returns:
            是否成功进入财务共享平台。
        """
        log_operation("导航", "进入财务共享平台")
        self.failed_stage = ""
        self.last_error = ""
        self.network_error = False
        try:
            page = await self._bm.get_page()

            # 确保当前在门户首页（已登录状态）
            portal_host = _split_host_port(PORTAL_URL)[0]
            if portal_host and portal_host not in (page.url or ""):
                await page.goto(f"{PORTAL_URL}/portal/index.jsp", wait_until="domcontentloaded")
                await asyncio.sleep(config.UI_SHORT_WAIT)

            token_url = f"{PORTAL_URL}/portal/home/cwToken.htm"
            token = await self._fetch_fssc_token(page, token_url)

            if token is None:
                # 回退: 直接访问 FSSC 登录页（使用 FSSC 凭据直接登录）
                return await self._fallback_direct_fssc_login(page)
            if not token:
                log_error("获取FSSC token失败", "返回数据为空")
                self._fail("财务共享平台", "门户返回的 FSSC token 为空，门户会话可能异常，请重新登录后重试")
                return False

            if not await self._open_fssc_with_token(page, token, token_url):
                self._fail(
                    "财务共享平台",
                    self.last_error or "无法进入财务共享平台",
                    network=True,
                )
                return False

            # 等待页面加载
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=config.UI_LOAD_TIMEOUT_MS)
            except PlaywrightTimeout:
                pass
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

            # 如果 token 登录失败，回退到直接 FSSC 登录
            if "login" in page.url.lower():
                log_operation("财务共享平台", "token 登录失败，尝试直接登录")
                if not await self._auth.login_fssc():
                    log_error("导航到财务共享平台", "FSSC 登录失败")
                    self._fail("财务共享平台", "token 登录与账号直登均失败，请检查 FSSC 账号权限")
                    return False

            # 验证是否成功进入
            verified = await self._verify_page(
                page,
                ["资金管理", "财务", "共享"],
                "财务共享平台",
            )
            if not verified:
                await self._bm.take_screenshot("financial_platform_verify_failed")
                self._fail("财务共享平台", "已跳转 FSSC 但页面未出现预期内容（可能被重定向到登录或错误页）")

            return verified

        except Exception as e:
            log_error("导航到财务共享平台异常", e)
            await self._bm.take_screenshot("financial_platform_error")
            first_line = str(e).splitlines()[0] if str(e) else type(e).__name__
            self._fail("财务共享平台", f"进入财务共享平台异常：{first_line}")
            return False

    async def _fetch_fssc_token(self, page: Page, token_url: str) -> str | None:
        """向门户 SSO 接口申请 FSSC token（带 3 次重试）。

        Returns:
            token 字符串；接口成功但 data 为空返回 ""；接口失败返回 None。
        """
        token_data = None
        for attempt in range(3):
            if attempt > 0:
                log_operation("获取FSSC token", f"重试 {attempt+1}/3")
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            response = await page.request.post(
                token_url,
                form={"ip": FSSC_BASE_URL.replace("http://", "").replace("https://", "")},
            )
            token_data = await response.json()
            # 安全：token 是有效会话凭证，禁止落盘，仅记录 success 字段
            log_operation("获取FSSC token", f"success={token_data.get('success')}")
            if token_data.get("success") and token_data.get("data"):
                return token_data["data"]

        if not token_data or not token_data.get("success"):
            error_msg = token_data.get("errorMsg", "未知错误") if token_data else "无响应"
            log_error("获取FSSC token失败", error_msg)
            await self._bm.take_screenshot("fssc_token_failed")
            return None
        return ""

    async def _open_fssc_with_token(self, page: Page, token: str, token_url: str) -> bool:
        """用门户 token 打开 FSSC；链路级失败先 TCP 预检、再退避重试并刷新 token。"""
        host, port = _split_host_port(FSSC_BASE_URL)
        attempts = max(1, config.FSSC_NAV_RETRY_ATTEMPTS)
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                wait = config.FSSC_NAV_RETRY_BASE_WAIT * (2 ** (attempt - 2))
                log_operation("重试进入财务共享平台", f"第 {attempt}/{attempts} 次，{wait:.0f}s 后重试")
                await asyncio.sleep(wait)
                refreshed = await self._fetch_fssc_token(page, token_url)
                if not refreshed:
                    self.last_error = "重试前重新获取 token 失败（门户会话可能已失效）"
                    self.network_error = True
                    log_error("重试进入财务共享平台", self.last_error)
                    continue
                token = refreshed

            # TCP 预检：能在进浏览器前就区分"网络不通"和"页面不对"
            reachable, reason = await asyncio.to_thread(
                _tcp_reachable, host, port, config.FSSC_PREFLIGHT_TIMEOUT
            )
            if not reachable:
                self.last_error = (
                    f"无法连接 {host}:{port}（{reason}）。"
                    "请检查本机网络/VPN 是否正常后重试；"
                    "若其他网站正常而此处持续失败，多为平台服务器暂时不可用"
                )
                self.network_error = True
                log_error("FSSC 网络预检失败", self.last_error)
                continue

            try:
                await page.goto(
                    f"{FSSC_BASE_URL}/login/checkLogin/{token}",
                    wait_until="domcontentloaded",
                    timeout=config.UI_LOAD_TIMEOUT_MS,
                )
            except PlaywrightError as exc:
                if not _is_transient_network_error(exc):
                    raise
                code = _network_error_code(exc)
                self.last_error = (
                    f"打开 {host} 失败（{code}）。"
                    "本机到平台的网络不稳定或服务器无响应，已自动重试"
                )
                self.network_error = True
                log_error("打开财务共享平台失败", self.last_error)
                await self._bm.take_screenshot("financial_platform_error")
                continue

            # 安全：URL 内含 token，日志只记录脱敏形式
            log_operation("跳转财务共享平台", f"URL: {FSSC_BASE_URL}/login/checkLogin/***")
            self.last_error = ""
            self.network_error = False
            return True
        return False

    async def _fallback_direct_fssc_login(self, page: Page) -> bool:
        """token 获取失败时的回退：直接访问 FSSC 登录页并用账号登录。"""
        log_operation("回退方案", "直接访问 FSSC 登录页")
        fssc_login_url = f"{FSSC_BASE_URL}/login"
        await page.goto(fssc_login_url, wait_until="domcontentloaded")
        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

        # 检查是否已在 FSSC 页面（可能 session 仍有效）
        if "fssc" in page.url.lower() or "财务共享" in await page.title():
            log_operation("FSSC直接访问", "成功（session有效）")
            return True

        # 尝试用 FSSC 凭据直接登录（优先使用显式传入的凭据，其次 .env）
        try:
            username = self._username if self._username is not None else config.USERNAME
            password = self._password if self._password is not None else config.PASSWORD
            await page.fill('input[name="username"]', username)
            await page.fill('input[name="password"]', password)
            # 点击登录按钮
            login_btn = page.locator('button:has-text("登录"), input[type="submit"], #dologin').first
            if await login_btn.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                await login_btn.click()
                # 事件等待：登录按钮消失即表单已提交跳转（P1-7，替代固定 sleep）
                try:
                    await login_btn.wait_for(state="hidden", timeout=config.UI_MODAL_WAIT)
                except Exception:
                    pass
                log_operation("FSSC直接登录", "已提交")
                return True
        except Exception as e:
            log_error("FSSC直接登录失败", str(e))

        self._fail("财务共享平台", "门户 token 获取失败，且 FSSC 登录页直登未成功（网络不通或账号权限异常）")
        return False

    async def go_to_fund_management(self) -> bool:
        """导航到"资金管理"菜单。

        Returns:
            是否成功进入资金管理模块。
        """
        log_operation("导航", "进入资金管理")
        try:
            page = await self._bm.get_page()

            # 尝试多种选择器点击"资金管理"菜单
            clicked = False
            for selector in SELECTORS["NAVIGATION"]["fund_management"]:
                if await safe_click(page, selector):
                    clicked = True
                    log_operation("点击资金管理菜单", f"选择器: {selector}")
                    break

            if not clicked:
                log_error("导航失败", "未找到资金管理菜单")
                await self._bm.take_screenshot("fund_management_not_found")
                self._fail("资金管理", "未找到「资金管理」菜单，可能是账号无资金模块权限或页面未加载完成")
                return False

            # 等待子菜单展开
            await asyncio.sleep(config.UI_SHORT_WAIT)

            return True

        except Exception as e:
            log_error("导航到资金管理异常", e)
            await self._bm.take_screenshot("fund_management_error")
            first_line = str(e).splitlines()[0] if str(e) else type(e).__name__
            self._fail("资金管理", f"进入资金管理异常：{first_line}")
            return False

    async def go_to_pending_payment_pool(self) -> bool:
        """导航到"付款池会计"菜单。

        菜单结构：左侧边栏 "资金管理" → "付款池会计"。
        主内容区域在 Iframe 中加载。

        Returns:
            是否成功进入付款池会计页面。
        """
        log_operation("导航", "进入付款池会计")
        try:
            page = await self._bm.get_page()

            # 尝试多种选择器点击"付款池会计"菜单
            clicked = False
            for selector in SELECTORS["NAVIGATION"]["pending_payment_pool"]:
                if await safe_click(page, selector):
                    clicked = True
                    log_operation("点击付款池会计菜单", f"选择器: {selector}")
                    break

            if not clicked:
                log_error("导航失败", "未找到付款池会计菜单")
                await self._bm.take_screenshot("pending_payment_not_found")
                self._fail("付款池会计", "未找到「付款池会计」菜单，可能是账号无资金模块权限或菜单未展开")
                return False

            # 等待页面加载
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=config.UI_SCREENSHOT_TIMEOUT_MS)
            except PlaywrightTimeout:
                pass

            # 主内容在 Iframe 中加载，需要等待 Iframe 出现
            try:
                iframe = page.locator(SELECTORS["NAVIGATION"]["iframe"][0]).first
                if await iframe.is_visible(timeout=config.DEFAULT_TIMEOUT_MS):
                    log_operation("检测到内容Iframe", "主内容区域在Iframe中加载")
            except PlaywrightTimeout:
                log_operation("未检测到Iframe", "可能内容直接加载在页面中")

            # 验证是否成功进入付款池会计页面
            verified = await self._verify_page(
                page,
                ["付款池", "会计", "付款"],
                "付款池会计",
            )
            if not verified:
                await self._bm.take_screenshot("pending_payment_verify_failed")
                self._fail("付款池会计", "已点击「付款池会计」但内容区未出现付款池页面（可能仍在加载或被弹窗遮挡）")

            log_audit("导航", "付款池会计", "成功" if verified else "失败")
            return verified

        except Exception as e:
            log_error("导航到付款池会计异常", e)
            await self._bm.take_screenshot("pending_payment_error")
            first_line = str(e).splitlines()[0] if str(e) else type(e).__name__
            self._fail("付款池会计", f"进入付款池会计异常：{first_line}")
            return False

    async def navigate_to_target(self) -> bool:
        """执行完整导航链：登录 -> 财务共享平台 -> 资金管理 -> 付款池会计。

        每一步失败时尝试恢复，恢复失败则中止流程。

        Returns:
            是否成功到达目标页面。
        """
        log_operation("开始完整导航链")
        self.failed_stage = ""
        self.last_error = ""
        self.network_error = False
        try:
            # 第一步：登录
            if not await self._auth.is_logged_in():
                log_operation("导航链", "步骤1: 登录")
                login_ok = await self._auth.login()
                if not login_ok:
                    log_error("导航链中断", "登录失败")
                    return False
            else:
                log_operation("导航链", "步骤1: 已登录，跳过")

            # 第二步：进入财务共享平台
            log_operation("导航链", "步骤2: 进入财务共享平台")
            if not await self.go_to_financial_platform():
                if self.network_error:
                    # 链路级失败已在内部退避重试过，再整体重试只会让用户多等一轮
                    log_error("导航链中断", f"无法进入财务共享平台：{self.last_error}")
                    return False
                # 尝试恢复
                log_operation("导航链", "步骤2失败，尝试恢复")
                page = await self._bm.get_page()
                await recover_from_error(page)
                if not await self.go_to_financial_platform():
                    log_error("导航链中断", f"无法进入财务共享平台：{self.last_error}")
                    return False

            # 第三步：进入资金管理
            log_operation("导航链", "步骤3: 进入资金管理")
            if not await self.go_to_fund_management():
                log_operation("导航链", "步骤3失败，尝试恢复")
                page = await self._bm.get_page()
                await recover_from_error(page)
                if not await self.go_to_fund_management():
                    log_error("导航链中断", f"无法进入资金管理：{self.last_error}")
                    return False

            # 第四步：进入付款池会计
            log_operation("导航链", "步骤4: 进入付款池会计")
            if not await self.go_to_pending_payment_pool():
                log_operation("导航链", "步骤4失败，尝试恢复")
                page = await self._bm.get_page()
                await recover_from_error(page)
                if not await self.go_to_pending_payment_pool():
                    log_error("导航链中断", f"无法进入付款池会计：{self.last_error}")
                    return False

            log_operation("完整导航链成功")
            log_audit("导航链", "付款池会计", "成功")
            return True

        except Exception as e:
            log_error("完整导航链异常", e)
            await self._bm.take_screenshot("navigation_chain_error")
            return False

    async def _verify_page(
        self, page: Page, keywords: list[str], page_name: str
    ) -> bool:
        """验证当前页面是否包含预期关键词。

        Args:
            page: Playwright Page 对象。
            keywords: 预期出现的关键词列表。
            page_name: 页面名称（用于日志）。

        Returns:
            页面是否验证通过。
        """
        try:
            body_text = await page.locator(SELECTORS["COMMON"]["body"][0]).inner_text()
            for keyword in keywords:
                if keyword in body_text:
                    log_operation("页面验证通过", f"页面: {page_name}, 关键词: {keyword}")
                    return True

            log_error(
                "页面验证失败",
                f"页面: {page_name}, 未找到任何关键词: {keywords}",
            )
            return False
        except Exception as e:
            log_error(f"页面验证异常 ({page_name})", e)
            return False
