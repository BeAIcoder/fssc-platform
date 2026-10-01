"""浏览器会话管理模块 - 基于 Playwright 的浏览器生命周期管理。"""

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Optional

from playwright.async_api import async_playwright, Browser, BrowserContext, Page, Playwright

from config import OUTPUT_DIR
import config
from logger import log_operation, log_error, log_debug, log_console


class BrowserManager:
    """管理 Playwright 浏览器实例的生命周期，包括启动、页面管理和截图。"""

    def __init__(self, headless: bool = False) -> None:
        """初始化浏览器管理器。

        Args:
            headless: 是否以无头模式运行浏览器，默认为 False（有界面模式）。
        """
        self.headless = headless
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._default_timeout: int = 30000  # 30秒
        # 操作锁：保护对主 Page 的并发访问，避免多 Worker 同时操作同一页面
        self._page_lock = asyncio.Lock()
        # Worker 专用的 Page 池：每个 worker 拥有独立的 Page 实例
        self._worker_pages: dict[int, Page] = {}

    # 项目内置浏览器 revision（与 requirements-lock.txt 的 playwright 1.60.0 绑定；
    # 升级 playwright 时需同步更新此处与项目根 browsers/）
    _BROWSER_REVISIONS = ("chromium-1223", "chromium_headless_shell-1223")

    @staticmethod
    def _ensure_browsers_available() -> None:
        """源码模式浏览器兜底：全局 ms-playwright 缺当前 revision 时回退项目内置。

        全局浏览器目录可能被系统清理等外部因素清掉（已发生两次）；
        frozen 模式由 GUI 入口设置 PLAYWRIGHT_BROWSERS_PATH，不在此处理。
        必须在 playwright driver 启动前设置环境变量才生效。
        """
        if getattr(sys, "frozen", False) or os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
            return

        local = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
        missing = [
            rev for rev in BrowserManager._BROWSER_REVISIONS
            if not (local / rev).exists()
        ]
        if not missing:
            return

        project_browsers = Path(__file__).resolve().parent / "browsers"
        if all((project_browsers / rev).exists() for rev in missing):
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(project_browsers)
            log_console(
                f"全局浏览器缺失 {missing}，已回退项目内置: {project_browsers}", "浏览器"
            )
        else:
            log_error(
                "浏览器缺失",
                f"全局 {missing} 不存在且项目 browsers/ 不完整，"
                "请运行 playwright install chromium 或从 dist 复制",
            )

    async def start(self) -> None:
        """启动 Chromium 浏览器并创建上下文。

        创建浏览器实例时配置视口大小为 1920x1080，设置下载路径，
        并将默认超时设为 30000ms。
        """
        self._ensure_browsers_available()
        log_operation("启动浏览器", f"headless={self.headless}")
        try:
            self._playwright = await async_playwright().start()

            # 构建浏览器启动参数
            launch_args = [
                "--disable-blink-features=AutomationControlled",
            ]

            # 可选：kiosk-printing 参数，通过环境变量控制
            # 启用后 Ctrl+P 会自动保存 PDF，无需手动操作打印对话框
            if os.getenv("KIOSK_PRINTING", "").lower() in ("1", "true", "yes"):
                launch_args.append("--kiosk-printing")
                kiosk_pdf_path = os.getenv("KIOSK_PRINTING_PDF_PATH", "")
                if kiosk_pdf_path:
                    launch_args.append(f"--kiosk-printing-pdf-path={kiosk_pdf_path}")
                log_operation("启动浏览器", "已启用 kiosk-printing 模式")

            self._browser = await self._playwright.chromium.launch(
                headless=self.headless,
                args=launch_args,
            )
            self._context = await self._browser.new_context(
                viewport={"width": 1920, "height": 1080},
                accept_downloads=True,
            )
            self._context.set_default_timeout(self._default_timeout)
            self._page = await self._context.new_page()
            log_operation("浏览器启动成功")
            log_debug("浏览器启动完成",
                      f"headless={self.headless}, args={launch_args}, "
                      f"默认超时={self._default_timeout}ms")
        except Exception as e:
            log_error("启动浏览器", e)
            await self.close()
            raise

    async def get_page(self) -> Page:
        """获取当前活跃页面。

        Returns:
            当前活跃的 Page 对象。

        Raises:
            RuntimeError: 浏览器尚未启动。
        """
        if self._page is None or self._page.is_closed():
            raise RuntimeError("浏览器尚未启动或页面已关闭，请先调用 start()")
        log_debug("获取页面", f"URL={str(self._page.url)[:120]}, frames={len(self._page.frames)}")
        return self._page

    async def new_page(self) -> Page:
        """打开一个新的浏览器标签页并设为活跃页面。

        Returns:
            新创建的 Page 对象。

        Raises:
            RuntimeError: 浏览器上下文尚未初始化。
        """
        if self._context is None:
            raise RuntimeError("浏览器上下文尚未初始化，请先调用 start()")
        self._page = await self._context.new_page()
        log_operation("新建标签页")
        return self._page

    async def create_worker_page(self, worker_id: int) -> Page:
        """为指定 worker 创建独立的浏览器标签页。

        每个 worker 拥有自己的 Page 实例，避免并发冲突。
        创建后会共享主 Page 所在的 BrowserContext（含 cookies 等）。

        Args:
            worker_id: Worker 编号。

        Returns:
            该 worker 专属的 Page 对象。

        Raises:
            RuntimeError: 浏览器上下文尚未初始化。
        """
        if self._context is None:
            raise RuntimeError("浏览器上下文尚未初始化，请先调用 start()")
        if worker_id in self._worker_pages:
            return self._worker_pages[worker_id]
        page = await self._context.new_page()
        self._worker_pages[worker_id] = page
        log_operation("创建Worker页面", f"Worker-{worker_id}")
        return page

    async def get_worker_page(self, worker_id: int) -> Page:
        """获取指定 worker 的专属 Page，若未创建则自动创建。

        如果 Page 已关闭，会自动移除并重新创建。

        Args:
            worker_id: Worker 编号。

        Returns:
            该 worker 专属的 Page 对象。
        """
        if worker_id in self._worker_pages:
            page = self._worker_pages[worker_id]
            if not page.is_closed():
                return page
            # Page 已关闭，移除旧记录以便 create_worker_page 创建新的
            del self._worker_pages[worker_id]
        return await self.create_worker_page(worker_id)

    async def close_worker_page(self, worker_id: int) -> None:
        """关闭指定 worker 的专属 Page 并从池中移除。"""
        if worker_id in self._worker_pages:
            try:
                await self._worker_pages[worker_id].close()
            except Exception as e:
                log_error("关闭Worker页面", e)
                pass
            del self._worker_pages[worker_id]

    @asynccontextmanager
    async def page_operation(self, operation_name: str = "") -> AsyncIterator[None]:
        """获取页面操作锁，确保对主 Page 的操作互斥。

        用于需要独占访问主 Page 的场景（如 Worker 处理记录、API 分析等），
        防止多个协程同时操作同一个 Page 导致数据错乱。

        用法::

            async with bm.page_operation("打开工单"):
                page = await bm.get_page()
                await page.click(...)

        Args:
            operation_name: 操作名称，仅用于日志标识。
        """
        await self._page_lock.acquire()
        try:
            log_operation("页面操作锁", f"获取: {operation_name}")
            yield
        finally:
            self._page_lock.release()
            log_operation("页面操作锁", f"释放: {operation_name}")

    async def close(self) -> None:
        """优雅关闭浏览器，释放所有资源。"""
        log_operation("关闭浏览器")
        # 先关闭所有 worker pages
        for wid in list(self._worker_pages.keys()):
            try:
                await self._worker_pages[wid].close()
            except Exception as e:
                log_error("关闭Worker页面", e)
                pass
        self._worker_pages.clear()
        # 原有的关闭逻辑保持不变
        try:
            if self._context is not None:
                await self._context.close()
        except Exception as e:
            log_error("关闭浏览器上下文", e)
        try:
            if self._browser is not None:
                await self._browser.close()
        except Exception as e:
            log_error("关闭浏览器实例", e)
        try:
            if self._playwright is not None:
                await self._playwright.stop()
        except Exception as e:
            log_error("停止 Playwright", e)
        finally:
            self._playwright = None
            self._browser = None
            self._context = None
            self._page = None

    async def take_screenshot(self, name: str) -> Path:
        """保存当前页面截图到输出目录，用于调试。

        优先尝试完整页面截图；若因字体加载等原因超时，
        则回退为视口截图，确保调试信息可保存。

        Args:
            name: 截图文件名（不含扩展名）。

        Returns:
            截图文件的完整路径。
        """
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        screenshot_path = OUTPUT_DIR / f"{name}.png"
        try:
            page = await self.get_page()
            try:
                await page.screenshot(path=str(screenshot_path), full_page=True, timeout=config.UI_SCREENSHOT_TIMEOUT_MS)
            except Exception as e:
                log_error("完整页面截图", e)
                # 完整页面截图失败时回退为视口截图
                await page.screenshot(path=str(screenshot_path), full_page=False, timeout=config.UI_ELEMENT_TIMEOUT_MS)
            log_operation("截图保存", f"路径: {screenshot_path}")
        except Exception as e:
            log_error(f"截图失败 ({name})", e)
            raise
        return screenshot_path

    @property
    def context(self) -> Optional[BrowserContext]:
        """获取当前浏览器上下文。"""
        return self._context

    @property
    def browser(self) -> Optional[Browser]:
        """获取当前浏览器实例。"""
        return self._browser


def ensure_browsers(browsers_dir: Path) -> bool:
    """确保 browsers/ 存在；缺失时调用 playwright 下载 chromium。

    使用国内镜像加速（默认官方 cdn.playwright.dev 在国内访问受限）：
      - 主镜像: https://cdn.npmmirror.com/binaries/playwright （已验证可用）
      - 备用:   https://mirrors.huaweicloud.com/playwright

    原三 GUI（download_tool_gui / input_vat_gui / owner_rent_gui）各持一份
    逐字副本，2026-10-01 收敛至此（P2-11），GUI 侧改为 import 别名。

    Returns:
        browsers/ 是否就绪。
    """
    if browsers_dir.exists():
        # 强制指向 exe 同级捆绑浏览器（不用 setdefault：用户系统若已设该变量且版本
        # 不一致，会忽略捆绑浏览器并报 Executable doesn't exist）
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir)
        return True

    # 缺失 → 调用打包内的 playwright driver 下载 chromium（含 headless shell）
    import subprocess
    browsers_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir)
    # 国内镜像（若用户已设置 PLAYWRIGHT_DOWNLOAD_HOST 则优先使用）
    env.setdefault("PLAYWRIGHT_DOWNLOAD_HOST", "https://cdn.npmmirror.com/binaries/playwright")
    try:
        from playwright._impl._driver import compute_driver_executable
        node_exe, cli_js = compute_driver_executable()
    except Exception:
        node_exe, cli_js = "playwright", None  # 源码模式回退

    cmd = [node_exe, cli_js, "install", "chromium"] if cli_js else [node_exe, "install", "chromium"]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=3600)
    if proc.returncode != 0:
        raise RuntimeError(f"浏览器下载失败:\n{proc.stderr[-500:]}")
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir)
    return True
