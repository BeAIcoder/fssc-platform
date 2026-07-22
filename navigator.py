"""导航模块 - 财务共享平台的菜单导航与页面跳转。

页面结构说明：
- 门户登录后，财务共享平台地址为 http://fssc.REDACTED_DOMAIN.com
- 左侧边栏菜单：资金管理 → 付款池资金 / 付款池会计 / 待付池
- 主内容区域在 Iframe 中加载
"""

import asyncio

from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from browser_manager import BrowserManager
from auth import AuthManager
from logger import log_operation, log_error, log_audit
from page_utils import safe_click, recover_from_error
from selectors import SELECTORS
from config import PORTAL_URL, FSSC_BASE_URL


class Navigator:
    """管理财务共享平台的导航流程，从门户首页到目标功能模块。"""

    def __init__(self, browser_manager: BrowserManager) -> None:
        """初始化导航器。

        Args:
            browser_manager: 浏览器管理器实例。
        """
        self._bm = browser_manager
        self._auth = AuthManager(browser_manager)

    async def go_to_financial_platform(self) -> bool:
        """导航到财务共享平台 (http://fssc.REDACTED_DOMAIN.com) 并完成登录。

        通过门户首页的 SSO 接口获取 token，然后跳转财务共享平台，
        避免直接访问 FSSC 登录页导致凭据不通用的问题。

        Returns:
            是否成功进入财务共享平台。
        """
        log_operation("导航", "进入财务共享平台")
        try:
            page = await self._bm.get_page()

            # 确保当前在门户首页（已登录状态）
            if "portal.REDACTED_DOMAIN.com" not in page.url:
                await page.goto(f"{PORTAL_URL}/portal/index.jsp", wait_until="domcontentloaded")
                await asyncio.sleep(1)

            # 通过门户 SSO 接口获取 FSSC token
            token_url = f"{PORTAL_URL}/portal/home/cwToken.htm"
            response = await page.request.post(
                token_url,
                form={"ip": "fssc.REDACTED_DOMAIN.com"},
            )
            token_data = await response.json()
            log_operation("获取FSSC token", str(token_data))

            if not token_data.get("success"):
                error_msg = token_data.get("errorMsg", "未知错误")
                log_error("获取FSSC token失败", error_msg)
                await self._bm.take_screenshot("fssc_token_failed")
                return False

            token = token_data.get("data")
            if not token:
                log_error("获取FSSC token失败", "返回数据为空")
                return False

            # 使用 token 跳转财务共享平台
            fssc_login_url = f"{FSSC_BASE_URL}/login/checkLogin/{token}"
            await page.goto(fssc_login_url, wait_until="domcontentloaded")
            log_operation("跳转财务共享平台", f"URL: {fssc_login_url}")

            # 等待页面加载
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=20000)
            except PlaywrightTimeout:
                pass
            await asyncio.sleep(2)

            # 如果 token 登录失败，回退到直接 FSSC 登录
            if "login" in page.url.lower():
                log_operation("财务共享平台", "token 登录失败，尝试直接登录")
                if not await self._auth.login_fssc():
                    log_error("导航到财务共享平台", "FSSC 登录失败")
                    return False

            # 验证是否成功进入
            verified = await self._verify_page(
                page,
                ["资金管理", "财务", "共享"],
                "财务共享平台",
            )
            if not verified:
                await self._bm.take_screenshot("financial_platform_verify_failed")

            return verified

        except Exception as e:
            log_error("导航到财务共享平台异常", e)
            await self._bm.take_screenshot("financial_platform_error")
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
                return False

            # 等待子菜单展开
            await asyncio.sleep(1)

            return True

        except Exception as e:
            log_error("导航到资金管理异常", e)
            await self._bm.take_screenshot("fund_management_error")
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
                return False

            # 等待页面加载
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
            except PlaywrightTimeout:
                pass

            # 主内容在 Iframe 中加载，需要等待 Iframe 出现
            try:
                iframe = page.locator(SELECTORS["NAVIGATION"]["iframe"][0]).first
                if await iframe.is_visible(timeout=10000):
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

            log_audit("导航", "付款池会计", "成功" if verified else "失败")
            return verified

        except Exception as e:
            log_error("导航到付款池会计异常", e)
            await self._bm.take_screenshot("pending_payment_error")
            return False

    async def navigate_to_target(self) -> bool:
        """执行完整导航链：登录 -> 财务共享平台 -> 资金管理 -> 付款池会计。

        每一步失败时尝试恢复，恢复失败则中止流程。

        Returns:
            是否成功到达目标页面。
        """
        log_operation("开始完整导航链")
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
                # 尝试恢复
                log_operation("导航链", "步骤2失败，尝试恢复")
                page = await self._bm.get_page()
                await recover_from_error(page)
                if not await self.go_to_financial_platform():
                    log_error("导航链中断", "无法进入财务共享平台")
                    return False

            # 第三步：进入资金管理
            log_operation("导航链", "步骤3: 进入资金管理")
            if not await self.go_to_fund_management():
                log_operation("导航链", "步骤3失败，尝试恢复")
                page = await self._bm.get_page()
                await recover_from_error(page)
                if not await self.go_to_fund_management():
                    log_error("导航链中断", "无法进入资金管理")
                    return False

            # 第四步：进入付款池会计
            log_operation("导航链", "步骤4: 进入付款池会计")
            if not await self.go_to_pending_payment_pool():
                log_operation("导航链", "步骤4失败，尝试恢复")
                page = await self._bm.get_page()
                await recover_from_error(page)
                if not await self.go_to_pending_payment_pool():
                    log_error("导航链中断", "无法进入付款池会计")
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
