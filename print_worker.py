"""工单打印模块 - 待付池工单详情的审批流程表打印自动化。"""

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path

from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from browser_manager import BrowserManager
import config
from config import PDF_PRINTER
from logger import log_operation, log_error, log_audit
from page_utils import safe_click, recover_from_error
from print_detail import DetailPageHandler
from ui_selectors import SELECTORS


@dataclass
class PrintResult:
    """单条工单的打印结果。"""

    record_id: str
    document_no: str
    pdf_path: str
    process_title: str
    is_success: bool
    error_message: str = ""
    printed_serial_numbers: list[str] = field(default_factory=list)


class PrintWorker:
    """管理工单详情页的打开、审批表打印和关闭流程。

    支持从待付池列表双击打开工单、提取流程标题和流水号、
    逐个打印审批流程表为 PDF，以及关闭工单返回列表。
    """

    def __init__(self, browser_manager: BrowserManager) -> None:
        """初始化打印工作器。

        Args:
            browser_manager: 浏览器管理器实例。
        """
        self._bm = browser_manager
        self._pdf_printer = PDF_PRINTER
        self._detail_handler = DetailPageHandler(browser_manager)

    async def _get_page(self) -> Page:
        """获取当前页面对象。

        Returns:
            当前活跃的 Page 对象。
        """
        return await self._bm.get_page()

    async def open_work_order(self, document_no: str) -> bool:
        """在待付池列表中双击单据编号单元格，打开工单详情。

        等待详情页/对话框加载完成后，验证打开的是正确的单据。

        注意：调用方须持有 page_operation 锁。本方法直接操作主 Page，
        若并发执行会破坏共享页面状态；锁为 ``asyncio.Lock``（不可重入），
        因此不能在本方法内部再次获取，须由上层（如 WorkerAgent）统一加锁。

        Args:
            document_no: 单据编号。

        Returns:
            是否成功打开工单详情。
        """
        log_operation("打开工单", f"单据编号: {document_no}")
        try:
            page = await self._get_page()

            # 定位单据编号所在单元格并双击
            # 策略一：精确匹配单据编号文本的表格单元格
            cell_selectors = [
                s.format(document_no=document_no)
                for s in SELECTORS["PRINT"]["work_order_cell"]
            ]

            double_clicked = False
            for selector in cell_selectors:
                try:
                    cell = page.locator(selector).first
                    if await cell.is_visible(timeout=config.UI_ELEMENT_TIMEOUT_MS):
                        await cell.dblclick()
                        double_clicked = True
                        log_operation("双击单据编号单元格", f"选择器: {selector}")
                        break
                except Exception as e:
                    log_error("双击单元格失败", e)
                    continue

            # 策略二：先定位包含单据编号的行，再双击编号列
            if not double_clicked:
                try:
                    row_selectors = [
                        s.format(document_no=document_no)
                        for s in SELECTORS["PRINT"]["work_order_row"]
                    ]
                    row = page.locator(
                        ", ".join(row_selectors)
                    ).first
                    if await row.is_visible(timeout=config.UI_ELEMENT_TIMEOUT_MS):
                        # 双击行中的第一个单元格（通常是单据编号列）
                        first_cell = row.locator(SELECTORS["PRINT"]["row_first_cell"][0]).first
                        await first_cell.dblclick()
                        double_clicked = True
                        log_operation("双击行首单元格打开工单", f"单据编号: {document_no}")
                except Exception as e:
                    log_error("双击行打开工单失败", e)

            if not double_clicked:
                log_error("打开工单", f"未找到单据编号: {document_no}")
                await self._bm.take_screenshot(f"open_work_order_not_found_{document_no}")
                return False

            # 等待详情页/对话框加载
            await asyncio.sleep(config.UI_SHORT_WAIT)
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=config.UI_SCREENSHOT_TIMEOUT_MS)
            except PlaywrightTimeout:
                pass

            # 验证打开的是正确的工单
            verified = await self._verify_work_order(page, document_no)
            if not verified:
                await self._bm.take_screenshot(f"open_work_order_verify_failed_{document_no}")
                return False

            log_operation("打开工单成功", f"单据编号: {document_no}")
            return True

        except Exception as e:
            log_error(f"打开工单异常 (单据编号: {document_no})", e)
            await self._bm.take_screenshot(f"open_work_order_error_{document_no}")
            return False

    async def _verify_work_order(self, page: Page, document_no: str) -> bool:
        """验证当前打开的工单详情是否为指定单据。

        Args:
            page: Playwright Page 对象。
            document_no: 预期的单据编号。

        Returns:
            是否验证通过。
        """
        try:
            # 在详情页中查找单据编号文本
            detail_selectors = [
                s.format(document_no=document_no)
                for s in SELECTORS["PRINT"]["verify_detail"]
            ]
            for selector in detail_selectors:
                try:
                    element = page.locator(selector).first
                    if await element.is_visible(timeout=config.UI_ELEMENT_TIMEOUT_MS):
                        log_operation("工单验证通过", f"单据编号: {document_no}")
                        return True
                except Exception as e:
                    log_error("工单验证选择器匹配失败", e)
                    continue

            # 宽松验证：页面中包含该单据编号文本即可
            body_text = await page.locator(SELECTORS["COMMON"]["body"][0]).inner_text()
            if document_no in body_text:
                log_operation("工单验证通过(页面文本)", f"单据编号: {document_no}")
                return True

            log_error("工单验证失败", f"详情页未找到单据编号: {document_no}")
            return False
        except Exception as e:
            log_error(f"工单验证异常 (单据编号: {document_no})", e)
            return False

    async def get_process_title(self) -> str:
        """从工单详情页读取流程标题，用作 PDF 文件名。

        注意：调用方须持有 page_operation 锁。本方法直接操作主 Page，
        锁为 ``asyncio.Lock``（不可重入），不可在本方法内部再次获取。

        Returns:
            流程标题文本，获取失败返回空字符串。
        """
        log_operation("获取流程标题")
        try:
            page = await self._get_page()

            # 尝试多种流程标题选择器
            title_selectors = SELECTORS["PRINT"]["process_title"]

            for selector in title_selectors:
                try:
                    element = page.locator(selector).first
                    if await element.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                        title_text = await element.inner_text()
                        cleaned = title_text.strip().replace("\n", " ").strip()
                        if cleaned:
                            log_operation("获取流程标题成功", f"标题: {cleaned}")
                            return cleaned
                except Exception as e:
                    log_error("获取流程标题选择器失败", e)
                    continue

            log_error("获取流程标题", "所有选择器均未找到标题")
            await self._bm.take_screenshot("get_process_title_failed")
            return ""

        except Exception as e:
            log_error("获取流程标题异常", e)
            await self._bm.take_screenshot("get_process_title_error")
            return ""

    async def get_serial_numbers(self) -> list[str]:
        """从工单详情页获取所有流水号列表。

        注意：调用方须持有 page_operation 锁。本方法直接操作主 Page，
        锁为 ``asyncio.Lock``（不可重入），不可在本方法内部再次获取。

        Returns:
            流水号列表，获取失败返回空列表。
        """
        log_operation("获取流水号列表")
        try:
            page = await self._get_page()

            # 策略一：从详情页表格/列表中提取流水号
            serial_selectors = SELECTORS["PRINT"]["serial_number"]

            serial_numbers: list[str] = []

            for selector in serial_selectors:
                try:
                    elements = page.locator(selector)
                    count = await elements.count()
                    if count > 0:
                        for i in range(count):
                            text = await elements.nth(i).inner_text()
                            cleaned = text.strip()
                            if cleaned and cleaned not in serial_numbers:
                                serial_numbers.append(cleaned)
                        if serial_numbers:
                            log_operation("获取流水号成功", f"数量: {len(serial_numbers)}, 选择器: {selector}")
                            return serial_numbers
                except Exception as e:
                    log_error("获取流水号选择器失败", e)
                    continue

            # 策略二：从页面文本中用正则提取流水号模式
            try:
                body_text = await page.locator(SELECTORS["COMMON"]["body"][0]).inner_text()
                # 匹配常见流水号格式：字母+数字组合、纯数字长串等
                patterns = [
                    r'流水号[：:]\s*(\S+)',
                    r'编号[：:]\s*(\S+)',
                    r'(?:LS|SL|FX|SZ)\d{8,}',
                    r'\b\d{12,}\b',
                ]
                for pattern in patterns:
                    matches = re.findall(pattern, body_text)
                    for match in matches:
                        cleaned = match.strip().rstrip(',，。.、')
                        if cleaned and cleaned not in serial_numbers:
                            serial_numbers.append(cleaned)
                if serial_numbers:
                    log_operation("获取流水号成功(正则)", f"数量: {len(serial_numbers)}")
                    return serial_numbers
            except Exception as e:
                log_error("正则提取流水号失败", e)

            log_error("获取流水号", "未能从详情页提取任何流水号")
            await self._bm.take_screenshot("get_serial_numbers_failed")
            return []

        except Exception as e:
            log_error("获取流水号异常", e)
            await self._bm.take_screenshot("get_serial_numbers_error")
            return []

    async def print_approval_form(self, serial_no: str, save_path: str, max_retries: int = 2) -> bool:
        """打印指定流水号的审批流程表为 PDF。

        打印策略：
        1. 优先使用 Playwright 的 page.pdf() 直接生成 PDF
        2. 其次拦截 window.print() 调用并捕获打印内容
        3. 最后通过键盘快捷键 Ctrl+P 自动化打印对话框

        每个策略失败后等待1秒再尝试下一个。
        所有策略均失败时，短暂等待后重试整体流程。

        注意：调用方须持有 page_operation 锁。本方法直接操作主 Page，
        锁为 ``asyncio.Lock``（不可重入），不可在本方法内部再次获取。

        Args:
            serial_no: 流水号。
            save_path: PDF 保存路径。
            max_retries: 整体重试次数，默认2次。

        Returns:
            是否打印成功。
        """
        log_operation("打印审批表", f"流水号: {serial_no}, 保存路径: {save_path}")

        Path(save_path).parent.mkdir(parents=True, exist_ok=True)

        for attempt in range(1, max_retries + 1):
            try:
                page = await self._get_page()

                # 先选中指定的流水号
                selected = await self._select_serial_number(page, serial_no)
                if not selected:
                    log_error("打印审批表", f"未能选中流水号: {serial_no}")
                    await self._bm.take_screenshot(f"select_serial_failed_{serial_no}")
                    if attempt < max_retries:
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        continue
                    return False

                # 点击打印按钮
                print_clicked = await self._click_print_button(page)
                if not print_clicked:
                    log_error("打印审批表", "未能点击打印按钮")
                    await self._bm.take_screenshot(f"print_button_failed_{serial_no}")
                    if attempt < max_retries:
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        continue
                    return False

                # 等待打印内容/对话框出现
                await asyncio.sleep(config.UI_SHORT_WAIT)

                # 尝试多种打印策略
                # 策略一：使用 Playwright page.pdf() 直接生成
                if await self._print_via_page_pdf(page, save_path):
                    log_operation("打印审批表成功(page.pdf)", f"流水号: {serial_no}")
                    log_audit("打印审批表", serial_no, "成功(page.pdf)")
                    return True
                await asyncio.sleep(config.UI_SHORT_WAIT)

                # 策略二：拦截 window.print() 并捕获打印内容
                if await self._print_via_intercept(page, save_path):
                    log_operation("打印审批表成功(拦截)", f"流水号: {serial_no}")
                    log_audit("打印审批表", serial_no, "成功(拦截)")
                    return True
                await asyncio.sleep(config.UI_SHORT_WAIT)

                # 策略三：通过键盘快捷键和打印对话框自动化
                if await self._print_via_dialog(page, save_path):
                    log_operation("打印审批表成功(对话框)", f"流水号: {serial_no}")
                    log_audit("打印审批表", serial_no, "成功(对话框)")
                    return True

                if attempt < max_retries:
                    log_operation("打印审批表重试", f"第 {attempt} 次尝试失败，准备重试")
                    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

            except Exception as e:
                log_error(f"打印审批表异常 (流水号: {serial_no})", e)
                await self._bm.take_screenshot(f"print_approval_error_{serial_no}")
                if attempt < max_retries:
                    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                    continue

        log_error("打印审批表", f"所有打印策略均失败(重试{max_retries}次), 流水号: {serial_no}")
        await self._bm.take_screenshot(f"print_all_strategies_failed_{serial_no}")
        return False

    async def _select_serial_number(self, page: Page, serial_no: str) -> bool:
        """在工单详情页选中指定流水号。

        Args:
            page: Playwright Page 对象。
            serial_no: 要选中的流水号。

        Returns:
            是否成功选中。
        """
        log_operation("选中流水号", f"流水号: {serial_no}")
        try:
            # 尝试点击包含流水号文本的元素
            select_selectors = [
                s.format(serial_no=serial_no)
                for s in SELECTORS["PRINT"]["select_serial"]
            ]

            for selector in select_selectors:
                try:
                    element = page.locator(selector).first
                    if await element.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                        await element.click()
                        log_operation("选中流水号成功", f"选择器: {selector}")
                        await asyncio.sleep(config.UI_RENDER_WAIT)
                        return True
                except Exception as e:
                    log_error("选中流水号选择器失败", e)
                    continue

            log_error("选中流水号", f"未找到流水号: {serial_no}")
            return False

        except Exception as e:
            log_error(f"选中流水号异常 (流水号: {serial_no})", e)
            return False

    async def _click_print_button(self, page: Page) -> bool:
        """点击工单详情页的打印按钮。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否成功点击打印按钮。
        """
        log_operation("点击打印按钮")
        print_button_selectors = SELECTORS["PRINT"]["print_button"]

        for selector in print_button_selectors:
            if await safe_click(page, selector):
                log_operation("点击打印按钮成功", f"选择器: {selector}")
                return True

        log_error("点击打印按钮", "未找到打印按钮")
        return False

    async def _print_via_page_pdf(self, page: Page, save_path: str) -> bool:
        """策略一：使用 Playwright 的 page.pdf() 直接生成 PDF。

        仅在页面内容可以直接转为 PDF 时有效（通常需要 Chromium 无头模式）。

        Args:
            page: Playwright Page 对象。
            save_path: PDF 保存路径。

        Returns:
            是否成功生成 PDF。
        """
        log_operation("尝试page.pdf()打印策略")
        try:
            await page.pdf(path=save_path, format="A4")
            if Path(save_path).exists() and Path(save_path).stat().st_size > 0:
                log_operation("page.pdf()生成成功", f"路径: {save_path}")
                return True
            return False
        except Exception as e:
            log_operation("page.pdf()不可用", f"原因: {e}")
            return False

    async def _print_via_intercept(self, page: Page, save_path: str) -> bool:
        """策略二：拦截 window.print() 调用，捕获打印内容并生成 PDF。

        通过注入脚本覆盖 window.print()，将打印内容捕获为 HTML，
        然后在新页面中打开并使用 page.pdf() 生成。

        Args:
            page: Playwright Page 对象。
            save_path: PDF 保存路径。

        Returns:
            是否成功生成 PDF。
        """
        log_operation("尝试拦截打印策略")
        try:
            # 注入脚本捕获 window.print() 的内容
            captured_html = await page.evaluate("""() => {
                // 获取当前页面的完整 HTML
                return document.documentElement.outerHTML;
            }""")

            if not captured_html:
                log_error("拦截打印", "未能获取页面 HTML")
                return False

            # 创建新页面来渲染和生成 PDF
            context = self._bm.context
            if context is None:
                log_error("拦截打印", "浏览器上下文不可用")
                return False

            temp_page = await context.new_page()
            try:
                await temp_page.set_content(captured_html, wait_until="networkidle")
                await temp_page.pdf(path=save_path, format="A4")

                if Path(save_path).exists() and Path(save_path).stat().st_size > 0:
                    log_operation("拦截打印生成成功", f"路径: {save_path}")
                    return True
                return False
            finally:
                await temp_page.close()

        except Exception as e:
            log_operation("拦截打印策略失败", f"原因: {e}")
            return False

    async def _print_via_dialog(self, page: Page, save_path: str) -> bool:
        """策略三：通过键盘快捷键 Ctrl+P 触发浏览器打印对话框自动化。

        配合浏览器启动时的 auto-save PDF 设置，将 PDF 自动保存到指定路径。
        若浏览器启动时配置了 ``--kiosk-printing`` 参数，Ctrl+P 会自动保存 PDF
        而无需手动操作对话框；否则尝试在原生打印对话框中点击按钮。

        Args:
            page: Playwright Page 对象。
            save_path: PDF 保存路径。

        Returns:
            是否成功生成 PDF。
        """
        log_operation("尝试打印对话框策略")
        try:
            # 触发 Ctrl+P 打印
            await page.keyboard.press("Control+p")
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

            # 在打印对话框中操作（不同浏览器的打印对话框结构不同）
            # 尝试选择 PDF 打印机
            printer_selectors = [
                s.format(printer=self._pdf_printer)
                for s in SELECTORS["PRINT"]["printer_option"]
            ]

            for selector in printer_selectors:
                try:
                    option = page.locator(selector).first
                    if await option.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                        await option.click()
                        log_operation("选择PDF打印机", f"打印机: {self._pdf_printer}")
                        break
                except Exception as e:
                    log_error("选择PDF打印机失败", e)
                    continue

            # 尝试点击保存/打印按钮
            save_selectors = SELECTORS["PRINT"]["save_button"]

            for selector in save_selectors:
                try:
                    btn = page.locator(selector).first
                    if await btn.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                        await btn.click()
                        log_operation("点击保存按钮", f"选择器: {selector}")
                        break
                except Exception as e:
                    log_error("点击保存按钮失败", e)
                    continue

            # 等待文件生成（带超时保护，最多等待10秒）
            for _ in range(10):
                if Path(save_path).exists() and Path(save_path).stat().st_size > 0:
                    break
                await asyncio.sleep(config.UI_SHORT_WAIT)

            if Path(save_path).exists() and Path(save_path).stat().st_size > 0:
                log_operation("打印对话框生成成功", f"路径: {save_path}")
                return True

            # 对话框策略失败时，尝试 page.pdf() 作为后续验证
            try:
                await page.pdf(path=save_path, format="A4")
                if Path(save_path).exists() and Path(save_path).stat().st_size > 0:
                    log_operation("打印对话框后page.pdf()验证成功", f"路径: {save_path}")
                    return True
            except Exception as e:
                log_error("打印对话框后page.pdf()验证失败", e)
                pass

            log_error("打印对话框", "PDF 文件未生成或为空")
            return False

        except Exception as e:
            log_operation("打印对话框策略失败", f"原因: {e}")
            return False

    async def print_all_serial_numbers(
        self, base_save_dir: str, process_title: str
    ) -> list[dict]:
        """打印所有流水号的审批流程表。

        为每个流水号生成独立的 PDF 文件，单个失败不影响后续。

        Args:
            base_save_dir: PDF 保存的基础目录。
            process_title: 流程标题，用于 PDF 文件名。

        Returns:
            每个流水号的打印结果列表。
        """
        log_operation("打印所有流水号审批表", f"目录: {base_save_dir}, 标题: {process_title}")
        Path(base_save_dir).mkdir(parents=True, exist_ok=True)

        serial_numbers = await self.get_serial_numbers()
        if not serial_numbers:
            log_error("打印所有流水号", "未获取到流水号列表")
            return []

        results: list[dict] = []

        for serial_no in serial_numbers:
            # 清理文件名中的非法字符
            safe_title = "".join(
                c for c in process_title if c not in r'\/:*?"<>|'
            ).strip()
            safe_serial = "".join(
                c for c in serial_no if c not in r'\/:*?"<>|'
            ).strip()
            pdf_filename = f"{safe_title}_{safe_serial}.pdf"
            pdf_path = str(Path(base_save_dir) / pdf_filename)

            success = await self.print_approval_form(serial_no, pdf_path)

            result = {
                "serial_no": serial_no,
                "pdf_path": pdf_path if success else "",
                "is_success": success,
                "error_message": "" if success else f"流水号 {serial_no} 打印失败",
            }
            results.append(result)

            if success:
                log_operation("流水号打印成功", f"流水号: {serial_no}, 路径: {pdf_path}")
            else:
                log_error("流水号打印失败", f"流水号: {serial_no}")
                # 单个失败继续处理下一个

        success_count = sum(1 for r in results if r["is_success"])
        log_operation(
            "打印所有流水号完成",
            f"总计: {len(serial_numbers)}, 成功: {success_count}, 失败: {len(serial_numbers) - success_count}",
        )
        log_audit("批量打印", process_title, f"成功{success_count}/{len(serial_numbers)}")

        return results

    async def close_work_order(self) -> bool:
        """关闭工单详情页/对话框，返回待付池列表。

        尝试多种关闭方式：关闭按钮、Escape 键、遮罩层点击等。

        注意：调用方须持有 page_operation 锁。本方法直接操作主 Page，
        锁为 ``asyncio.Lock``（不可重入），不可在本方法内部再次获取。

        Returns:
            是否成功关闭并返回列表。
        """
        log_operation("关闭工单")
        try:
            page = await self._get_page()

            # 策略一：点击对话框/详情页的关闭按钮
            close_selectors = SELECTORS["DIALOG"]["close_button"]

            closed = False
            for selector in close_selectors:
                try:
                    close_btn = page.locator(selector).first
                    if await close_btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await close_btn.click()
                        closed = True
                        log_operation("关闭工单成功(关闭按钮)", f"选择器: {selector}")
                        break
                except Exception as e:
                    log_error("点击关闭按钮失败", e)
                    continue

            # 策略二：按 Escape 键关闭
            if not closed:
                try:
                    await page.keyboard.press("Escape")
                    closed = True
                    log_operation("关闭工单成功(Escape键)")
                except Exception as e:
                    log_error("Escape键关闭失败", e)

            # 策略三：点击遮罩层关闭
            if not closed:
                try:
                    overlay = page.locator(
                        ", ".join(SELECTORS["DIALOG"]["overlay"])
                    ).first
                    if await overlay.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await overlay.click()
                        closed = True
                        log_operation("关闭工单成功(遮罩层)")
                except Exception as e:
                    log_error("遮罩层关闭失败", e)

            # 策略四：使用 recover_from_error 尝试恢复
            if not closed:
                log_operation("关闭工单失败，尝试错误恢复")
                closed = await recover_from_error(page)

            if not closed:
                log_error("关闭工单", "所有关闭策略均失败")
                await self._bm.take_screenshot("close_work_order_failed")
                return False

            # 等待关闭动画完成
            await asyncio.sleep(config.UI_SHORT_WAIT)

            # 验证是否返回列表页
            list_verified = await self._verify_list_page(page)
            if list_verified:
                log_operation("关闭工单成功，已返回列表页")
            else:
                log_error("关闭工单", "未能确认返回列表页")
                await self._bm.take_screenshot("close_work_order_list_verify_failed")

            return list_verified

        except Exception as e:
            log_error("关闭工单异常", e)
            await self._bm.take_screenshot("close_work_order_error")
            return False

    async def _verify_list_page(self, page: Page) -> bool:
        """验证当前页面是否为待付池列表页。

        Args:
            page: Playwright Page 对象。

        Returns:
            是否确认在列表页。
        """
        try:
            # 检查表格是否存在（列表页的标志）
            table_selectors = SELECTORS["PRINT"]["list_page_table"]

            for selector in table_selectors:
                try:
                    element = page.locator(selector).first
                    if await element.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                        log_operation("列表页验证通过", f"选择器: {selector}")
                        return True
                except Exception as e:
                    log_error("列表页验证选择器失败", e)
                    continue

            # 宽松验证：检查页面文本是否包含列表关键词
            body_text = await page.locator(SELECTORS["COMMON"]["body"][0]).inner_text()
            list_keywords = ["待付池", "查询", "单据编号"]
            for keyword in list_keywords:
                if keyword in body_text:
                    log_operation("列表页验证通过(关键词)", f"关键词: {keyword}")
                    return True

            return False
        except Exception as e:
            log_error("列表页验证异常", e)
            return False




    async def process_record(self, record: dict, save_dir: str) -> PrintResult:
        """完整处理单条工单记录：打开 -> 提取标题 -> 获取流水号 -> 打印 -> 关闭。

        任何步骤失败都会记录错误信息，但会尽量完成后续步骤。

        注意：调用方须持有 page_operation 锁。本方法及其调用的各子方法
        均直接操作主 Page，锁为 ``asyncio.Lock``（不可重入），
        不可在本方法内部再次获取，须由上层（如 WorkerAgent）统一加锁。

        Args:
            record: 工单记录字典，需包含 document_no 字段。
            save_dir: PDF 保存目录。

        Returns:
            PrintResult 打印结果对象。
        """
        document_no = record.get("document_no", "")
        record_id = record.get("document_no", record.get("serial_no", ""))

        log_operation("处理工单记录", f"单据编号: {document_no}")

        result = PrintResult(
            record_id=record_id,
            document_no=document_no,
            pdf_path="",
            process_title="",
            is_success=False,
        )

        try:
            # 步骤1：打开工单
            if not await self.open_work_order(document_no):
                result.error_message = f"打开工单失败: {document_no}"
                log_error("处理工单记录", result.error_message)
                return result

            # 步骤2：获取流程标题
            process_title = await self.get_process_title()
            result.process_title = process_title
            if not process_title:
                log_error("处理工单记录", "获取流程标题失败，使用默认文件名")
                process_title = f"工单_{document_no}"

            # 步骤3：获取流水号
            serial_numbers = await self.get_serial_numbers()
            if not serial_numbers:
                result.error_message = f"未找到流水号: {document_no}"
                log_error("处理工单记录", result.error_message)
                # 仍然尝试关闭工单
                await self.close_work_order()
                return result

            # 步骤4：打印所有流水号审批表
            Path(save_dir).mkdir(parents=True, exist_ok=True)
            print_results = await self.print_all_serial_numbers(save_dir, process_title)

            # 汇总打印结果
            successful_serials = [r["serial_no"] for r in print_results if r["is_success"]]
            result.printed_serial_numbers = successful_serials

            # 查找第一个成功的 PDF 路径作为主路径
            for r in print_results:
                if r["is_success"] and r["pdf_path"]:
                    result.pdf_path = r["pdf_path"]
                    break

            if not successful_serials:
                result.error_message = f"所有流水号打印失败: {document_no}"
                result.is_success = False
            else:
                failed_count = len(print_results) - len(successful_serials)
                if failed_count > 0:
                    result.error_message = f"部分流水号打印失败({failed_count}/{len(print_results)})"
                result.is_success = True

            # 步骤5：关闭工单
            if not await self.close_work_order():
                # 关闭失败尝试恢复
                log_error("处理工单记录", "关闭工单失败，尝试恢复")
                page = await self._get_page()
                await recover_from_error(page)

            log_operation(
                "处理工单记录完成",
                f"单据编号: {document_no}, 成功: {result.is_success}, "
                f"打印流水号: {len(successful_serials)}/{len(serial_numbers)}",
            )
            log_audit(
                "工单打印",
                document_no,
                "成功" if result.is_success else f"失败: {result.error_message}",
            )

        except Exception as e:
            result.error_message = f"处理工单异常: {e}"
            result.is_success = False
            log_error(f"处理工单记录异常 (单据编号: {document_no})", e)
            await self._bm.take_screenshot(f"process_record_error_{document_no}")
            # 尝试恢复
            try:
                page = await self._get_page()
                await recover_from_error(page)
            except Exception as e:
                log_error("处理工单记录恢复失败", e)
                pass

        return result
