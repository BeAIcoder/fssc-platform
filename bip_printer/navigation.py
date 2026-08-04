"""BIP 凭证打印 - 导航相关方法（生命周期+登录+页面定位+frame查找）"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Optional, Tuple

from dotenv import load_dotenv

from playwright.async_api import (
    Page,
    Frame,
    async_playwright,
)

load_dotenv(override=True)

from secrets_manager import decrypt_env

BIP_URL = os.getenv("BIP_URL", "")  # 必须在 .env 中配置
BIP_USERNAME = decrypt_env("BIP_USERNAME", "")
BIP_PASSWORD = decrypt_env("BIP_PASSWORD", "")


def _validate_bip_credentials() -> None:
    """运行时校验 BIP 凭据（延迟到 setup() 调用，避免 import 即崩）。"""
    missing = []
    if not BIP_USERNAME:
        missing.append("BIP_USERNAME")
    if not BIP_PASSWORD:
        missing.append("BIP_PASSWORD")
    if missing:
        raise RuntimeError(
            f"缺少环境变量 {', '.join(missing)}，请在项目根目录 .env 中配置；"
            "已移除硬编码默认密码，禁止再写回源码。"
        )

import config
from bip_printer.constants import (
    VOUCHER_KEYWORDS,
    BILLCODE_SELECTORS,
)
from bip_printer.utils import (
    log as _log,
)
from logger import log_error

OUTPUT_DIR = config.OUTPUT_DIR
MATCH_FILE = config.V2_MATCH_FILE
PDF_DIR = config.BIP_PDF_DIR

class BIPNavigationMixin:
    """BIP 凭证打印 - 导航相关方法（生命周期+登录+页面定位+frame查找）"""

    async def setup(self) -> None:
        """初始化浏览器"""
        _validate_bip_credentials()
        print("=" * 70)
        print("  BIP 凭证打印 - 最终版")
        print("=" * 70)

        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(
            headless=self.headless,
            args=[
                "--ignore-certificate-errors",
                "--disable-web-security",
                "--disable-features=IsolateOrigins,site-per-process",
            ],
        )
        self.context = await self.browser.new_context(
            viewport={"width": config.VIEWPORT_WIDTH, "height": config.VIEWPORT_HEIGHT},
            accept_downloads=True,
            ignore_https_errors=True,
        )

        # 监听新tab打开
        self.context.on("page", self._on_new_page)

        self.main_page = await self.context.new_page()
        _log("浏览器启动完成", "OK")


    async def _on_new_page(self, page: Page) -> None:
        """新tab打开时的回调"""
        url = page.url or "about:blank"
        _log(f"检测到新tab: {url[:80]}")
        self._pending_new_page = page
        self._new_page_event.set()


    async def teardown(self) -> None:
        """关闭浏览器"""
        if self.browser:
            _log("关闭浏览器...")
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()

    # ── 验证码识别 ──

    async def _solve_bip_captcha(self, cas_frame: Frame) -> bool:
        """自动识别BIP CAS验证码并填写（移植自auth.py的ddddocr流水线）。

        Args:
            cas_frame: CAS登录iframe

        Returns:
            是否成功识别并填写验证码
        """
        try:
            import ddddocr
        except ImportError:
            _log("ddddocr未安装，无法自动识别验证码", "WARN")
            return False

        try:
            # 1. 查找验证码图片
            img_src = None
            for selector in ["img[src*='captcha']", "img[src*='code']", "img[alt*='验证']"]:
                try:
                    img = cas_frame.locator(selector).first
                    if await img.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        img_src = await img.get_attribute("src") or ""
                        if img_src:
                            break
                except Exception as e:
                    log_error("查找验证码图片失败", e)
                    continue

            if not img_src:
                # 回退：截图验证码输入区域
                _log("未找到验证码图片元素，尝试截图识别", "WARN")
                return False

            # 2. 获取验证码图片字节
            from urllib.parse import urljoin
            if img_src.startswith("/") or not img_src.startswith("http"):
                img_src = urljoin(self.main_page.url, img_src)

            response = await self.main_page.request.get(img_src)
            if not response.ok:
                _log(f"验证码图片获取失败: HTTP {response.status}", "ERROR")
                return False
            image_bytes = await response.body()

            # 3. 多策略OCR识别
            ocr = ddddocr.DdddOcr(show_ad=False)
            processed_list = self._preprocess_captcha(image_bytes)

            best_code = ""
            best_score = 0
            for processed_bytes in processed_list:
                try:
                    code = ocr.classification(processed_bytes)
                    if code:
                        cleaned = "".join(ch for ch in code if ch.isalnum())
                        final_code = cleaned if cleaned else code
                        score = len(final_code) if 4 <= len(final_code) <= 6 else 0
                        if score > best_score:
                            best_code = final_code
                            best_score = score
                            _log(f"验证码OCR: {code} -> {final_code}, 评分: {score}")
                except Exception as e:
                    log_error("验证码OCR识别失败", e)
                    continue

            if not best_code:
                _log("验证码OCR识别失败", "ERROR")
                return False

            # 4. 填写验证码
            code_input = cas_frame.locator("#inputCode")
            await code_input.fill("")
            await asyncio.sleep(config.UI_MICRO_WAIT)
            await code_input.fill(best_code)
            await asyncio.sleep(config.UI_INPUT_WAIT)

            # 验证填写结果
            actual = await code_input.input_value()
            if actual != best_code:
                await cas_frame.evaluate(
                    """(code) => {
                        const el = document.getElementById('inputCode');
                        if (el) {
                            el.value = code;
                            el.dispatchEvent(new Event('input', { bubbles: true }));
                            el.dispatchEvent(new Event('change', { bubbles: true }));
                        }
                    }""",
                    best_code,
                )
                await asyncio.sleep(config.UI_INPUT_WAIT)

            _log(f"验证码识别结果: {best_code}", "OK")
            return True

        except Exception as e:
            _log(f"验证码自动识别失败: {e}", "ERROR")
            return False

    # ── 登录 ──

    async def login(self) -> bool:
        """登录BIP系统"""
        print("\n" + "─" * 70)
        print("[1/5] 登录 BIP 系统")
        print("─" * 70)

        await self.main_page.goto(BIP_URL, wait_until="networkidle", timeout=config.DOWNLOAD_TIMEOUT_MS)
        await asyncio.sleep(config.UI_MODAL_WAIT)

        # 查找CAS登录iframe
        cas_frame = None
        for f in self.main_page.frames:
            if "cas/login" in f.url:
                cas_frame = f
                break

        if not cas_frame:
            _log("未找到CAS登录框，可能已登录或页面结构变化", "WARN")
            return True

        # 填写凭据
        try:
            await cas_frame.fill("#username", BIP_USERNAME)
            await cas_frame.fill("#password", BIP_PASSWORD)
            _log(f"已填入账号: {BIP_USERNAME}")

            # 检查验证码 - 优先自动识别，失败则等待手动输入
            code_input = cas_frame.locator("#inputCode")
            if await code_input.is_visible():
                _log("检测到验证码，尝试自动识别...")

                # 自动识别重试最多3次
                captcha_solved = False
                for attempt in range(3):
                    if attempt > 0:
                        # 刷新验证码
                        try:
                            refresh_img = cas_frame.locator("img[src*='captcha'], img[src*='code']").first
                            if await refresh_img.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                                await refresh_img.click()
                                await asyncio.sleep(config.UI_SHORT_WAIT)
                        except Exception as e:
                            log_error("刷新验证码失败", e)
                            pass

                    if await self._solve_bip_captcha(cas_frame):
                        captcha_solved = True
                        break
                    _log(f"验证码识别失败，重试 {attempt+1}/3", "WARN")

                if not captcha_solved:
                    _log("自动识别失败，请手动输入验证码...", "WARN")

                # 点击登录
                await cas_frame.locator("#submit_btn_login").click()
                _log("已点击登录按钮")

                # 等待登录完成（自动识别或手动输入）
                for i in range(150):  # 最多5分钟
                    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                    if not any("cas/login" in (f.url or "") for f in self.main_page.frames):
                        _log(f"登录成功 ({i*2}s)", "OK")
                        await asyncio.sleep(config.UI_MODAL_WAIT)
                        return True
                    # 检查是否有错误提示（验证码错误）
                    if captcha_solved and i < 5:
                        try:
                            error_el = cas_frame.locator(".error, .errmsg, [class*='error'], #msg")
                            if await error_el.is_visible(timeout=config.UI_PROBE_TIMEOUT_MS):
                                error_text = await error_el.inner_text()
                                if "验证码" in error_text or "错误" in error_text:
                                    _log(f"验证码错误: {error_text[:50]}，尝试重新识别", "WARN")
                                    # 重新识别
                                    if await self._solve_bip_captcha(cas_frame):
                                        await cas_frame.locator("#submit_btn_login").click()
                                        _log("已重新提交登录")
                        except Exception as e:
                            log_error("检查登录错误提示失败", e)
                            pass
                _log("登录超时", "ERROR")
                return False
            else:
                await cas_frame.locator("#submit_btn_login").click()
                _log("已点击登录按钮")
        except Exception as e:
            _log(f"登录操作失败: {e}", "ERROR")
            return False

        # 等待登录完成
        print("  等待登录完成...")
        for i in range(150):
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            if not any("cas/login" in (f.url or "") for f in self.main_page.frames):
                _log(f"登录成功 ({i*2}s)", "OK")
                await asyncio.sleep(config.UI_MODAL_WAIT)
                return True

        _log("登录超时", "ERROR")
        return False

    # ── 导航 ──

    async def navigate_to_voucher_query(self) -> bool:
        """导航到凭证查询页面"""
        print("\n" + "─" * 70)
        print("[2/5] 导航到凭证查询页面")
        print("─" * 70)

        # 先尝试自动点击菜单
        auto_success = await self._try_auto_navigate()
        if auto_success:
            _log("自动导航成功!", "OK")
            return True

        # 自动导航失败，提示用户手动操作
        print("\n" + "=" * 70)
        print("⚠️  自动导航失败，请手动操作:")
        print("   1) 点击顶部菜单 '常用'")
        print("   2) 点击 '凭证查询'")
        print("   3) 在凭证号框输入任意数字(如 5)然后点搜索")
        print("=" * 70)
        print("   提示：脚本会自动检测页面，完成后无需操作")
        print("   或运行: echo ready > bip_ready.signal 来继续")
        print("=" * 70)

        # 等待用户手动操作（最多10分钟）
        signal_file = Path("bip_ready.signal")
        if signal_file.exists():
            signal_file.unlink()

        for i in range(300):  # 10分钟
            # 检查文件信号
            if signal_file.exists():
                signal_file.unlink()
                _log("收到继续信号!", "OK")
                break

            # 检查是否已到达凭证查询页面
            frame, page = await self._find_voucher_page()
            if frame:
                self._frame_cache = frame
                self._frame_cache_page = page
                _log(f"检测到凭证查询页面! ({i*2}s)", "OK")
                return True

            if i % 15 == 0 and i > 0:
                _log(f"等待手动导航... ({i*2}s)", "WARN")

            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        else:
            _log("等待超时，未检测到凭证查询页面", "ERROR")
            return False

        return True


    async def _scroll_and_click(self, text: str) -> bool:
        """先滚动元素到视口内，再用Playwright点击（触发Vue事件）。

        BIP菜单元素可能被CSS定位在视口外，需要先调整位置再点击。
        """
        # 策略1: 用evaluate把元素移到视口内，再Playwright click
        try:
            # 先让元素可见并移到视口内
            await self.main_page.evaluate(
                """(text) => {
                    const els = [...document.querySelectorAll('*')];
                    const el = els.find(e => e.textContent.trim() === text && e.offsetParent !== null);
                    if (el) {
                        // 确保所有父容器overflow可见
                        let p = el.parentElement;
                        while (p) {
                            p.style.overflow = 'visible';
                            p = p.parentElement;
                        }
                        el.scrollIntoView({block:'start', inline:'nearest'});
                    }
                }""",
                text,
            )
            await asyncio.sleep(config.UI_RENDER_WAIT)

            # 现在Playwright click应该能工作
            loc = self.main_page.locator(f"text={text}").first
            if await loc.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                await loc.click(force=True)
                return True
        except Exception as e:
            _log(f"scroll+click '{text}' 失败: {e}", "WARN")

        # 策略2: 获取元素坐标，用mouse.click
        try:
            box = await self.main_page.evaluate(
                """(text) => {
                    const els = [...document.querySelectorAll('*')];
                    const el = els.find(e => e.textContent.trim() === text);
                    if (el) {
                        const r = el.getBoundingClientRect();
                        return {x: r.x + r.width/2, y: r.y + r.height/2, w: r.width, h: r.height};
                    }
                    return null;
                }""",
                text,
            )
            if box and box['w'] > 0:
                # 如果坐标在视口外，先滚动
                if box['y'] < 0 or box['y'] > 1080:
                    await self.main_page.evaluate(f"window.scrollTo(0, {max(0, int(box['y'])-200)})")
                    await asyncio.sleep(config.UI_CLICK_WAIT)
                await self.main_page.mouse.click(box['x'], box['y'])
                return True
        except Exception as e:
            log_error("坐标点击失败", e)
            pass

        # 策略3: 在子frame中尝试
        for f in self.main_page.frames:
            if "cas" in (f.url or ""):
                continue
            try:
                loc = f.locator(f"text={text}").first
                if await loc.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    await loc.click(force=True)
                    return True
            except Exception as e:
                log_error("子frame点击失败", e)
                continue

        return False


    async def _try_auto_navigate(self) -> bool:
        """尝试自动导航到凭证查询页面

        BIP页面结构（根据诊断结果）：
        - SPAN.topText-domain "常用" 在隐藏侧边栏(x=-1236)，不可直接点击
        - DIV.sceneApp "常用" 在收藏菜单(x=6,y=119)，可见可点击
        - 点击收藏菜单"常用"后，"凭证查询"会出现在子菜单中
        """
        _log("尝试自动点击菜单...")

        # 等待页面完全加载
        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        await self.main_page.evaluate("window.scrollTo(0, 0)")

        for attempt in range(5):
            # ── 策略A: 点击收藏菜单中的"常用"（DIV.sceneApp，在视口内） ──
            try:
                # 点击收藏菜单"常用" - 使用精确的class选择器
                changyong_selectors = [
                    "div.sceneApp:has-text('常用')",
                    "div.sceneApp_name:has-text('常用')",
                    "div.favorMenu >> text=常用",
                ]
                clicked_changyong = False
                for sel in changyong_selectors:
                    try:
                        loc = self.main_page.locator(sel).first
                        if await loc.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                            await loc.click(force=True)
                            _log(f"点击收藏菜单 '常用' ({sel})", "OK")
                            clicked_changyong = True
                            break
                    except Exception as e:
                        log_error("点击收藏菜单常用失败", e)
                        continue

                if not clicked_changyong:
                    # 回退：用坐标点击 (诊断显示 DIV.sceneApp at x=6, y=119)
                    try:
                        await self.main_page.mouse.click(77, 134)  # center of sceneApp
                        _log("坐标点击 '常用' (77, 134)", "OK")
                        clicked_changyong = True
                    except Exception as e:
                        log_error("坐标点击常用失败", e)
                        pass

                if clicked_changyong:
                    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

                    # 点击"凭证查询" - 展开后应该出现在子菜单
                    pzcx_selectors = [
                        "div.firstMenu:has-text('凭证查询')",
                        "div.firstMenu_favor:has-text('凭证查询')",
                        "div.service-node:has-text('凭证查询')",
                        "span.new-node-name:has-text('凭证查询')",
                        "text=凭证查询",
                    ]
                    for sel in pzcx_selectors:
                        try:
                            loc = self.main_page.locator(sel).first
                            if await loc.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                                await loc.click(force=True)
                                _log(f"点击 '凭证查询' ({sel})", "OK")
                                await asyncio.sleep(config.UI_MODAL_WAIT)

                                # 检查是否到达
                                frame, page = await self._find_voucher_page()
                                if frame:
                                    self._frame_cache = frame
                                    self._frame_cache_page = page
                                    return True
                                break  # 点击了但没到达，跳出内层循环
                        except Exception as e:
                            log_error("点击凭证查询失败", e)
                            continue

                    # 再次检查（可能在新tab中打开）
                    frame, page = await self._find_voucher_page()
                    if frame:
                        self._frame_cache = frame
                        self._frame_cache_page = page
                        return True

            except Exception as e:
                _log(f"策略A尝试 {attempt+1} 失败: {e}", "WARN")

            # ── 策略B: 先展开隐藏侧边栏，再点击 ──
            if attempt >= 1:
                try:
                    _log("尝试展开侧边栏菜单...")
                    # 侧边栏由 menuBarPart--3JX9x hidden 控制
                    # 点击菜单按钮展开
                    menu_btn_selectors = [
                        "div.menuBox--2BJYX",
                        "div.menuWrap--3oJM8",
                        "[class*='menuBox']",
                        "[class*='menuBtn']",
                    ]
                    for sel in menu_btn_selectors:
                        try:
                            loc = self.main_page.locator(sel).first
                            if await loc.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                                await loc.click(force=True)
                                _log(f"点击菜单按钮 ({sel})", "OK")
                                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                                break
                        except Exception as e:
                            log_error("点击菜单按钮失败", e)
                            continue

                    # 侧边栏展开后，"常用"应该可见
                    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                    loc = self.main_page.locator("span.topText-domain:has-text('常用')").first
                    if await loc.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                        await loc.click(force=True)
                        _log("点击侧边栏 '常用'", "OK")
                        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

                        # 点击"凭证查询"
                        loc2 = self.main_page.locator("div.service-node:has-text('凭证查询')").first
                        if await loc2.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                            await loc2.click(force=True)
                            _log("点击侧边栏 '凭证查询'", "OK")
                            await asyncio.sleep(config.UI_MODAL_WAIT)

                            frame, page = await self._find_voucher_page()
                            if frame:
                                self._frame_cache = frame
                                self._frame_cache_page = page
                                return True
                except Exception as e:
                    _log(f"策略B失败: {e}", "WARN")

            # ── 策略C: Vue路由导航 ──
            if attempt >= 2:
                try:
                    _log("尝试Vue路由导航...")
                    navigated = await self.main_page.evaluate(
                        """() => {
                            // 尝试找到Vue实例并触发路由
                            const app = document.querySelector('#app');
                            if (app && app.__vue__) {
                                const router = app.__vue__.$router;
                                if (router) {
                                    const routes = router.options.routes || [];
                                    const vqRoute = routes.find(r =>
                                        r.path && (r.path.includes('voucher') || r.path.includes('credential') || r.path.includes('pzcx'))
                                    );
                                    if (vqRoute) {
                                        router.push(vqRoute.path);
                                        return 'router_push:' + vqRoute.path;
                                    }
                                }
                            }
                            // 尝试直接修改hash
                            const hashes = [
                                '#/voucherquery',
                                '#/pzcx',
                                '#/gl/voucherquery',
                                '#/gl/pzcx',
                                '#/totalaccount/voucherquery',
                            ];
                            for (const h of hashes) {
                                if (window.location.hash !== h) {
                                    window.location.hash = h;
                                    return 'hash:' + h;
                                }
                            }
                            return null;
                        }"""
                    )
                    if navigated:
                        _log(f"Vue路由导航: {navigated}", "OK")
                        await asyncio.sleep(config.UI_MODAL_WAIT)
                        frame, page = await self._find_voucher_page()
                        if frame:
                            self._frame_cache = frame
                            self._frame_cache_page = page
                            return True
                except Exception as e:
                    _log(f"Vue路由导航失败: {e}", "WARN")

            # ── 策略D: URL直接导航 ──
            if attempt >= 3:
                try:
                    _log("尝试直接URL导航...")
                    for hash_path in ["voucherquery", "pzcx", "gl/voucherquery", "gl/pzcx"]:
                        url = BIP_URL.rstrip("#/") + "#/" + hash_path
                        await self.main_page.goto(url, wait_until="networkidle", timeout=config.DEFAULT_TIMEOUT_MS)
                        await asyncio.sleep(config.UI_MODAL_WAIT)
                        frame, page = await self._find_voucher_page()
                        if frame:
                            self._frame_cache = frame
                            self._frame_cache_page = page
                            return True
                except Exception as e:
                    _log(f"URL导航失败: {e}", "WARN")

            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

        return False

    # ── Frame定位 ──

    async def _find_voucher_page(self, max_retries: int = 3, wait_between: float = 3.0) -> Tuple[Optional[Frame], Optional[Page]]:
        """在所有page和frame中查找凭证查询页面（带重试）

        使用三种检测策略:
          1. 元素选择器检测: 查找凭证号输入框(fieldid含billcode)
          2. HTML关键词检测: 查找bd_voucherlist等特征字符串
          3. 递归iframe检测: 检查所有嵌套iframe

        Args:
            max_retries: 最大重试次数
            wait_between: 重试间隔秒数

        返回: (frame, page) 或 (None, None)
        """
        if not self.context:
            return None, None

        for retry in range(max_retries):
            for pg in self.context.pages:
                url = pg.url or ""
                if url in ("about:blank",) or "cas/login" in url:
                    continue

                # 检查主页面
                result = await self._check_frame(pg.main_frame, pg, depth=0)
                if result[0]:
                    return result

                # 递归检查所有frames
                for frame in pg.frames:
                    if frame == pg.main_frame:
                        continue
                    result = await self._check_frame(frame, pg, depth=1)
                    if result[0]:
                        return result

            if retry < max_retries - 1:
                _log(f"未找到凭证页面，{wait_between}s后重试 ({retry+1}/{max_retries})", "WARN")
                await asyncio.sleep(wait_between)

        return None, None


    async def _check_frame(
        self, frame: Frame, page: Page, depth: int = 0
    ) -> Tuple[Optional[Frame], Optional[Page]]:
        """递归检查frame及其子iframe"""
        furl = frame.url or ""
        if "cas" in furl or "about:blank" in furl:
            return None, None

        indent = "  " * depth

        # 策略1: 元素选择器检测（最精确）
        try:
            for sel in BILLCODE_SELECTORS:
                try:
                    el = frame.locator(sel).first
                    if await el.is_visible(timeout=config.UI_PROBE_TIMEOUT_MS):
                        _log(f"{indent}[selector] 找到凭证号输入框: {sel[:40]}")
                        return frame, page
                except Exception as e:
                    log_error("检测凭证号输入框失败", e)
                    continue
        except Exception as e:
            log_error("元素选择器检测失败", e)
            pass

        # 策略2: HTML关键词检测
        try:
            html = await frame.evaluate(
                "() => document.body ? document.body.innerHTML.substring(0, 100000) : ''"
            )
            if html:
                matched = [kw for kw in VOUCHER_KEYWORDS if kw in html]
                if matched:
                    _log(
                        f"{indent}[keyword] 关键词匹配 ({', '.join(matched[:3])})"
                    )
                    return frame, page
        except Exception as e:
            log_error("HTML关键词检测失败", e)
            pass

        # 策略3: 递归检查子iframe
        try:
            for child_frame in frame.child_frames:
                result = await self._check_frame(child_frame, page, depth + 1)
                if result[0]:
                    return result
        except Exception as e:
            log_error("递归检查子iframe失败", e)
            pass

        return None, None


    async def get_voucher_frame(self) -> Tuple[Optional[Frame], Optional[Page]]:
        """获取凭证查询frame（带缓存，验证内容有效性）"""
        # 先检查缓存的frame是否仍然有效且包含凭证查询内容
        if self._frame_cache is not None:
            try:
                # 验证frame上下文仍然可用
                await self._frame_cache.evaluate("() => true")
                # 验证凭证号输入框仍然存在
                billcode = self._frame_cache.locator('[fieldid="bd_voucherlist|billcode"]').first
                if await billcode.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    return self._frame_cache, self._frame_cache_page
                else:
                    _log("缓存frame中凭证号输入框不可见，重新查找", "WARN")
            except Exception as e:
                _log(f"缓存frame失效: {e}", "WARN")
            # 缓存失效
            self._frame_cache = None
            self._frame_cache_page = None

        # 重新查找
        frame, page = await self._find_voucher_page()
        if frame:
            self._frame_cache = frame
            self._frame_cache_page = page
            _log(f"重新定位frame: url={frame.url[:60] if frame.url else 'N/A'}", "OK")
        else:
            _log("未找到凭证查询frame", "ERROR")
        return frame, page

    # ── 页面分析 ──

    async def analyze_page(self, frame: Frame) -> None:
        """分析页面关键元素"""
        print("\n--- 页面元素分析 ---")
        try:
            info = await frame.evaluate("""() => {
                let btns = [];
                document.querySelectorAll('[fieldid]').forEach(el => {
                    let fid = el.getAttribute('fieldid') || '';
                    if (fid.includes('voucher') || fid.includes('Query') || fid.includes('Print') || fid.includes('Export')) {
                        btns.push({
                            text: (el.innerText || '').trim().substring(0, 15),
                            fieldid: fid,
                            id: el.id || ''
                        });
                    }
                });
                let inputs = [];
                document.querySelectorAll('input:not([type="hidden"]):not([readonly])').forEach(el => {
                    let rect = el.getBoundingClientRect();
                    if (rect.width > 0 && el.offsetParent !== null) {
                        inputs.push({
                            id: el.id || '',
                            placeholder: el.placeholder || '',
                            fieldid: el.getAttribute('fieldid') || ''
                        });
                    }
                });
                return {btns, inputs};
            }""")

            print(f"  关键按钮: {len(info['btns'])}")
            for b in info["btns"][:15]:
                print(f"    {b['text']} fieldid={b['fieldid']} id={b['id'][:20]}")
            print(f"  输入框: {len(info['inputs'])}")
            for i in info["inputs"][:10]:
                print(f"    id={i['id'][:20]} ph={i['placeholder'][:15]} fieldid={i['fieldid'][:35]}")

            # ── 表格结构分析 ──
            try:
                table_info = await frame.evaluate("""() => {
                    const result = {};

                    // 1. 查找表头
                    const headerCells = document.querySelectorAll('[class*="fixedDataTableLayout_header"] [class*="header_cell"], th, [role="columnheader"]');
                    const headers = [];
                    headerCells.forEach((h, i) => {
                        if (i > 10) return;
                        const t = (h.innerText || '').trim();
                        if (t) headers.push({col: i, text: t.substring(0, 30)});
                    });
                    result.headers = headers;

                    // 2. 查找所有checkbox及其fieldid
                    const cbs = document.querySelectorAll('input[type="checkbox"][fieldid]');
                    const cbList = [];
                    cbs.forEach((cb, i) => {
                        const fid = cb.getAttribute('fieldid') || '';
                        const rect = cb.getBoundingClientRect();
                        const row = cb.closest('[class*="row"], tr');
                        const rowText = row ? (row.innerText || '').trim().substring(0, 100) : '';
                        cbList.push({
                            idx: i,
                            fid: fid.substring(0, 50),
                            header: fid.includes('header'),
                            visible: rect.width > 0,
                            rowText: rowText,
                        });
                    });
                    result.checkboxes = cbList.slice(0, 15);

                    // 3. 查找表格容器class
                    const tableWrappers = document.querySelectorAll('[class*="fixedDataTable"], [class*="table"]');
                    const wrapperClasses = [];
                    tableWrappers.forEach(el => {
                        const cls = (el.className || '').toString();
                        if (cls.length > 5 && cls.length < 200) wrapperClasses.push(cls.substring(0, 80));
                    });
                    result.tableClasses = wrapperClasses.slice(0, 5);

                    return result;
                }""")

                if table_info:
                    headers = table_info.get('headers', [])
                    if headers:
                        print(f"  表格列头: {headers}")
                    cbs = table_info.get('checkboxes', [])
                    if cbs:
                        print(f"  Checkbox ({len(cbs)}个):")
                        for c in cbs:
                            marker = "☑H" if c['header'] else " ☐"
                            print(f"    [{c['idx']}]{marker} fid={c['fid'][:40]} vis={c['visible']}")
                            if c['rowText']:
                                print(f"         row='{c['rowText'][:80]}'")
                    tbl_cls = table_info.get('tableClasses', [])
                    if tbl_cls:
                        print(f"  表格容器class: {tbl_cls}")
            except Exception as e:
                _log(f"表格分析失败: {e}", "WARN")
        except Exception as e:
            _log(f"页面分析失败: {e}", "WARN")

    # ── 弹窗管理 ──

    async def _close_all_popups(self, page: Optional[Page] = None) -> None:
        """关闭打印预览等弹窗（不影响凭证查询主页面）"""
        target_page = page or self.main_page
        if not target_page:
            return

        try:
            # 方式1: ESC键关闭弹窗
            await target_page.keyboard.press("Escape")
            await asyncio.sleep(config.UI_CLICK_WAIT)
            await target_page.keyboard.press("Escape")
            await asyncio.sleep(config.UI_CLICK_WAIT)

            # 方式2: 只关闭打印预览/对话框等浮层，不关闭凭证查询内容
            await target_page.evaluate("""() => {
                // 只移除modal/dialog/drawer/overlay/mask类浮层
                document.querySelectorAll(
                    '[class*="modal"]:not([class*="voucherlist"]):not([class*="billcode"]), ' +
                    '[class*="dialog"]:not([class*="voucherlist"]), ' +
                    '[class*="drawer"], ' +
                    '[class*="overlay"]:not([class*="voucherlist"]), ' +
                    '[class*="mask"]:not([class*="voucherlist"]), ' +
                    '[class*="print-preview"], ' +
                    '[class*="PrintPreview"]'
                ).forEach(el => {
                    el.style.display = 'none';
                    el.style.pointerEvents = 'none';
                    el.style.zIndex = '-9999';
                });
                // 隐藏col-float浮层
                document.querySelectorAll('.col-float').forEach(el => {
                    el.style.pointerEvents = 'none';
                    el.style.zIndex = '-1';
                });
            }""")
            await asyncio.sleep(config.UI_RENDER_WAIT)

            # 方式3: 再次ESC
            await target_page.keyboard.press("Escape")
            await asyncio.sleep(config.UI_CLICK_WAIT)

        except Exception as e:
            _log(f"关闭弹窗时出错: {e}", "WARN")


    async def _hide_col_float(self, frame: Frame) -> None:
        """隐藏.col-float浮层，防止拦截点击"""
        try:
            await frame.evaluate("""() => {
                document.querySelectorAll('.col-float').forEach(el => {
                    el.style.pointerEvents = 'none';
                    el.style.zIndex = '-1';
                });
            }""")
        except Exception as e:
            log_error("隐藏col-float浮层失败", e)
            pass

    # ── 核心操作：设置会计期间 ──

