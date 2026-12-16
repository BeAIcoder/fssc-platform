"""数据过滤模块 - 付款池会计页面的筛选条件设置与查询操作。

页面结构说明：
- 筛选区域在 Iframe 内加载
- 业务来源为单选 combobox（非多选），选项包括：
  全部、资金划拨单、差旅报销单、合同付款单、发票补录单、付款单、
  薪酬计提单、薪酬付款单、业务招待报销单、合同分摊付款单、借款单、
  分摊费用付款单、还款单、商户结算单
- 由于单选限制，需分两次筛选（差旅报销单、业务招待报销单）再合并结果
- 日期字段为两个 textbox（实际支付日期起止）
- 查询按钮文本"查询"，重置按钮文本"重置"
"""

import asyncio
import re
from typing import Optional

from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from browser_manager import BrowserManager
import config
from logger import log_operation, log_error, log_audit
from page_utils import safe_click
from ui_selectors import SELECTORS

# 兼容直接引用
DATE_START = config.DATE_START
DATE_END = config.DATE_END
BUSINESS_SOURCES = config.BUSINESS_SOURCES


class DataFilter:
    """管理付款池会计页面的数据筛选操作。

    支持设置日期范围、业务来源等筛选条件，执行查询与重置操作。
    业务来源为单选 combobox，需分多次筛选并合并结果。
    筛选区域在 Iframe 内加载。
    """

    # 业务来源名称 -> select option value 映射
    BUSINESS_SOURCE_VALUE = {
        "全部": "",
        "资金划拨单": "AP02",
        "差旅报销单": "TE02",
        "合同付款单": "AP06",
        "发票补录单": "AP08",
        "付款单": "AP01",
        "薪酬计提单": "SA01",
        "薪酬付款单": "SA02",
        "业务招待报销单": "TE06",
        "合同分摊付款单": "AP09",
        "借款单": "TE03",
        "分摊费用付款单": "AP03",
        "还款单": "TE04",
        "商户结算单": "AP07",
    }

    def __init__(self, browser_manager: BrowserManager) -> None:
        """初始化数据过滤器。

        Args:
            browser_manager: 浏览器管理器实例。
        """
        self._bm = browser_manager

    async def _get_iframe_content(self) -> Page:
        """获取 Iframe 内的内容页面对象。

        付款池会计页面的筛选区域和表格都在 Iframe 内加载。
        优先通过 URL 特征匹配目标 Iframe，其次选择可见 Iframe。
        如果找不到 Iframe，则回退到主页面。

        Returns:
            Iframe 内的 Frame 对象，或主 Page 对象。
        """
        page = await self._bm.get_page()

        # 最多等待 10 秒，让 Iframe 加载完成
        for attempt in range(20):
            try:
                # 优先匹配付款池会计页面的 Iframe URL
                frame = page.frame(url=lambda url: url and "fin_index" in url)
                if frame:
                    log_operation("获取Iframe内容", "通过 URL 匹配成功进入 Iframe")
                    return frame

                # 回退：遍历所有可见 Iframe
                iframes = await page.locator(SELECTORS["COMMON"]["iframe"][0]).all()
                for iframe_element in iframes:
                    try:
                        if await iframe_element.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                            frame = await iframe_element.content_frame()
                            if frame:
                                log_operation("获取Iframe内容", "通过可见 Iframe 进入成功")
                                return frame
                    except Exception as e:
                        log_error("遍历Iframe失败", e)
                        continue
            except Exception as e:
                log_error("获取Iframe内容失败", e)

            await asyncio.sleep(config.UI_RENDER_WAIT)

        log_operation("获取Iframe内容", "回退到主页面")
        return page

    async def set_date_range(self, date_start: str, date_end: str = "") -> bool:
        """设置"实际支付日期"的日期范围筛选。

        付款池会计页面使用 bootstrap datetimepicker，实际支付日期自/至为普通文本输入框。
        筛选区域在 Iframe 内。
        支持截止日期为空（不填写或清空截止日期输入框），以获取完整数据集。

        Args:
            date_start: 起始日期，格式 YYYY-MM-DD。
            date_end: 结束日期，格式 YYYY-MM-DD。空字符串表示不设置截止日期。

        Returns:
            是否成功设置日期范围。
        """
        return await self._set_date_fields("actual", date_start, date_end)

    async def set_apply_date_range(self, date_start: str, date_end: str = "") -> bool:
        """设置"申请日期"（applyDate）的日期范围筛选。

        付款池记录在未实际支付前"实际支付日期"为空，按实际支付日期筛选会漏掉在池记录；
        因此按"申请日期"筛选可准确定位自某日起进入付款池的记录。

        Args:
            date_start: 起始日期，格式 YYYY-MM-DD。
            date_end: 结束日期，格式 YYYY-MM-DD。空字符串表示不设置截止日期。

        Returns:
            是否成功设置申请日期范围。
        """
        return await self._set_date_fields("apply", date_start, date_end)

    async def _set_date_fields(self, kind: str, date_start: str, date_end: str = "") -> bool:
        """内部通用：设置起始/截止日期输入框。

        Args:
            kind: "actual" 表示实际支付日期，或 "apply" 表示申请日期。
            date_start: 起始日期。
            date_end: 结束日期，空串表示清空。

        Returns:
            是否成功。
        """
        log_operation("设置日期范围", f"{date_start} ~ {date_end or '(无截止)'}")
        try:
            page = await self._get_iframe_content()

            if kind == "apply":
                start_selectors = SELECTORS["FILTER"]["apply_date_from"]
                end_selectors = SELECTORS["FILTER"]["apply_date_to"]
                label = "申请日期"
            else:
                start_selectors = SELECTORS["FILTER"]["date_from"]
                end_selectors = SELECTORS["FILTER"]["date_to"]
                label = "实际支付日期"

            start_filled = False
            end_filled = False

            for selector in start_selectors:
                try:
                    input_el = page.locator(selector).first
                    if await input_el.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await input_el.fill(date_start)
                        start_filled = True
                        log_operation("起始日期填写成功", f"选择器: {selector}")
                        break
                except Exception as e:
                    log_error("填写起始日期失败", e)
                    continue

            # 截止日期处理：有值则填写，空值则清空
            for selector in end_selectors:
                try:
                    input_el = page.locator(selector).first
                    if await input_el.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await input_el.fill(date_end)
                        end_filled = True
                        if date_end:
                            log_operation("结束日期填写成功", f"选择器: {selector}")
                        else:
                            log_operation("结束日期已清空（无截止）", f"选择器: {selector}")
                        break
                except Exception as e:
                    log_error("填写结束日期失败", e)
                    continue

            # 起始日期必须填写成功；截止日期仅在提供非空值时要求填写成功
            if start_filled and (not date_end or end_filled):
                log_audit("设置日期范围", f"{label} {date_start}~{date_end or '(无截止)'}", "成功")
                return True

            log_error("设置日期范围", f"未能填写{label}起止")
            await self._bm.take_screenshot("date_range_failed")
            return False

        except Exception as e:
            log_error("设置日期范围异常", e)
            await self._bm.take_screenshot("date_range_error")
            return False

    async def set_business_source(self, source: str) -> bool:
        """设置"业务来源"单选 combobox 筛选条件。

        业务来源为原生 select 下拉框（name="sourceDocumentType"），
        通过 option value 设置即可。

        Args:
            source: 业务来源名称，如 "差旅报销单" 或 "业务招待报销单"。

        Returns:
            是否成功设置业务来源筛选。
        """
        log_operation("设置业务来源", f"来源: {source}")
        try:
            page = await self._get_iframe_content()

            value = self.BUSINESS_SOURCE_VALUE.get(source, "")
            select = page.locator(SELECTORS["FILTER"]["business_source"][0]).first
            if await select.is_visible(timeout=config.UI_ELEMENT_TIMEOUT_MS):
                # 优先使用 value；若 value 为空则按文本选择
                if value:
                    await select.select_option(value=value)
                else:
                    await select.select_option(label=source)
                log_audit("设置业务来源", source, "成功")
                return True

            log_error("设置业务来源", "未找到 sourceDocumentType 下拉框")
            await self._bm.take_screenshot("business_source_failed")
            return False

        except Exception as e:
            log_error("设置业务来源异常", e)
            await self._bm.take_screenshot("business_source_error")
            return False

    async def set_page_size(self, size: int = 50) -> bool:
        """设置每页显示记录数。

        bootstrap-table 分页组件通过 select 下拉框选择每页条数。
        如果下拉框找不到，回退到直接调用 bootstrapTable API 修改 pageSize。

        Args:
            size: 每页显示条数，默认 50。

        Returns:
            是否成功设置每页显示条数。
        """
        log_operation("设置每页显示条数", f"条数: {size}")
        try:
            page = await self._get_iframe_content()

            # 策略1：通过 select 下拉框选择
            for selector in SELECTORS["TABLE"]["page_size_select"]:
                try:
                    select_el = page.locator(selector).first
                    if await select_el.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                        try:
                            await select_el.select_option(value=str(size))
                        except Exception as e:
                            log_error("下拉框选择值失败", e)
                            await select_el.select_option(label=str(size))
                        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                        try:
                            await page.wait_for_load_state("domcontentloaded", timeout=config.DEFAULT_TIMEOUT_MS)
                        except PlaywrightTimeout:
                            pass
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        log_audit("设置每页条数", str(size), "成功(select)")
                        return True
                except Exception as e:
                    log_error("设置每页条数选择器失败", e)
                    continue

            # 策略2：直接调用 bootstrapTable API 修改 pageSize
            try:
                js_code = """() => {
                    const table = $('#payment_table');
                    if (table.length && typeof table.bootstrapTable === 'function') {
                        table.bootstrapTable('refreshOptions', {pageSize: """ + str(size) + """});
                        return true;
                    }
                    return false;
                }"""
                result = await page.evaluate(js_code)
                if result:
                    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                    log_audit("设置每页条数", str(size), "成功(API)")
                    return True
            except Exception as e:
                log_error("设置每页条数(API)", e)

            log_error("设置每页显示条数", "未找到分页下拉框且API调用失败")
            return False

        except Exception as e:
            log_error("设置每页显示条数异常", e)
            return False

    async def apply_filter(self) -> bool:
        """点击查询/筛选按钮，应用当前筛选条件。

        等待结果加载完成，并记录查询结果数量。
        获取总数后通过 bootstrapTable API 将 pageSize 设为总数，
        一次性加载所有数据，避免分页翻页不可靠的问题。

        Returns:
            是否成功应用筛选。
        """
        log_operation("应用筛选条件")
        try:
            page = await self._get_iframe_content()

            # 尝试多种查询按钮选择器（精确选择器优先，避免多元素匹配）
            search_button_selectors = SELECTORS["FILTER"]["query_button"]

            clicked = False
            for selector in search_button_selectors:
                if await safe_click(page, selector):
                    clicked = True
                    log_operation("点击查询按钮", f"选择器: {selector}")
                    break

            if not clicked:
                log_error("应用筛选", "未找到查询按钮")
                await self._bm.take_screenshot("search_button_not_found")
                return False

            # 等待结果加载
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=config.UI_SCREENSHOT_TIMEOUT_MS)
            except PlaywrightTimeout:
                pass

            # 等待表格/结果区域出现
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

            # 先获取总记录数（在修改 pageSize 之前，分页信息文本可能更准确）
            total = await self.get_total_count()

            if total > 0:
                # 已知总数：将 pageSize 设为总数，一次性加载所有数据
                # 通过 bootstrapTable API 直接刷新选项，绕过 DOM 下拉框不可靠的问题
                await self._set_page_size_via_api(total)
                log_operation("一次性加载全部数据", f"pageSize={total}")
            else:
                # 无法获取总数：设置一个较大的 pageSize 作为兜底
                # bootstrap-table 默认最大 100/200/500/All，此处取 5000 确保覆盖
                await self.set_page_size(5000)
                log_operation("兜底大分页", "无法读取总记录数，设置 pageSize=5000")

            # 重新获取总数（设置 pageSize 后可能刷新了分页信息）
            total = await self.get_total_count()
            log_operation("筛选结果", f"共 {total} 条记录")
            log_audit("应用筛选", "查询", f"成功({total}条)")

            return True

        except Exception as e:
            log_error("应用筛选异常", e)
            await self._bm.take_screenshot("apply_filter_error")
            return False

    async def _set_page_size_via_api(self, size: int) -> bool:
        """通过 bootstrapTable API 直接设置 pageSize 并刷新数据。

        绕过 DOM select 下拉框，直接调用 bootstrap-table 的 JavaScript API。
        这是 FSSC 页面最可靠的方式，因为分页 select 选择器经常匹配不到。

        Args:
            size: 每页显示条数（通常设为总记录数以一次性加载所有数据）。

        Returns:
            是否成功设置。
        """
        try:
            page = await self._get_iframe_content()
            js_code = """(size) => {
                const table = $('#payment_table');
                if (table.length && typeof table.bootstrapTable === 'function') {
                    table.bootstrapTable('refreshOptions', {pageSize: size});
                    return true;
                }
                return false;
            }"""
            result = await page.evaluate(js_code, size)
            if result:
                # 等待数据刷新
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=config.DEFAULT_TIMEOUT_MS)
                except PlaywrightTimeout:
                    pass
                await asyncio.sleep(config.UI_SHORT_WAIT)
                log_audit("设置每页条数(API)", str(size), "成功")
                return True

            # API 调用失败，回退到 select 下拉框方式
            log_operation("设置每页条数(API)失败", "回退到 select 下拉框")
            return await self.set_page_size(size)
        except Exception as e:
            log_error("设置每页条数(API)异常", e)
            return await self.set_page_size(size)

    async def reset_filter(self) -> bool:
        """清除所有筛选条件，恢复默认状态。

        Returns:
            是否成功重置筛选。
        """
        log_operation("重置筛选条件")
        try:
            page = await self._get_iframe_content()

            # 尝试多种重置按钮选择器（限定在付款池会计筛选表单内）
            reset_button_selectors = SELECTORS["FILTER"]["reset_button"]

            clicked = False
            for selector in reset_button_selectors:
                if await safe_click(page, selector):
                    clicked = True
                    log_operation("点击重置按钮", f"选择器: {selector}")
                    break

            if not clicked:
                # JS 兜底：实测出现过按钮存在于 DOM 但被隐藏（detail 视图
                # 遮挡/弹窗残留，locator resolved to hidden）导致所有选择器
                # 超时。按钮 onclick="resetSearch()"，直接调用页面函数即可，
                # 不依赖可见性。
                try:
                    called = await page.evaluate(
                        "() => { if (typeof resetSearch === 'function') {"
                        " resetSearch(); return true; } return false; }"
                    )
                    if called:
                        clicked = True
                        log_operation("点击重置按钮", "JS resetSearch() 兜底")
                except Exception as e:
                    log_error("重置筛选JS兜底异常", e)

            if not clicked:
                log_error("重置筛选", "未找到重置按钮")
                return False

            # 等待页面刷新
            await asyncio.sleep(config.UI_SHORT_WAIT)
            log_audit("重置筛选", "重置", "成功")
            return True

        except Exception as e:
            log_error("重置筛选异常", e)
            return False

    async def get_total_count(self) -> int:
        """读取当前筛选结果的总记录数。

        从分页信息区域解析总条数，支持多种分页组件格式。
        若 DOM 选择器均无法解析，回退到 bootstrapTable API 获取总行数。

        Returns:
            总记录数，解析失败返回 0。
        """
        log_operation("获取总记录数")
        try:
            page = await self._get_iframe_content()

            # 策略1：尝试多种分页信息选择器（DOM 文本解析）
            pagination_selectors = SELECTORS["TABLE"]["pagination_info"]

            for selector in pagination_selectors:
                try:
                    element = page.locator(selector).first
                    if await element.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                        text = await element.inner_text()
                        numbers = re.findall(r'\d+', text)
                        if numbers:
                            total = int(numbers[-1])
                            log_operation("获取总记录数", f"总数: {total} (DOM)")
                            return total
                except Exception as e:
                    log_error("获取总记录数选择器失败", e)
                    continue

            # 策略1b：分页组件结构变化时，扫描正文中的「共 N 条」。
            # 2026-12 修复：部分来源（合同分摊/资金划拨）分页选择器
            # 全部匹配不到，原实现直接报错并返回 0，日志每次刷 ERROR。
            try:
                body_text = await page.locator("body").inner_text(
                    timeout=config.UI_CLICK_TIMEOUT_MS)
            except Exception:
                body_text = ""
            if body_text:
                matches = re.findall(
                    r"(?:共|总共|合计)\s*(\d+)\s*条", body_text)
                if matches:
                    total = max(int(m) for m in matches)
                    log_operation("获取总记录数", f"总数: {total} (正文)")
                    return total

            # 策略2：通过 bootstrapTable API 获取总记录数
            try:
                js_code = """() => {
                    const table = $('#payment_table');
                    if (table.length && typeof table.bootstrapTable === 'function') {
                        const opts = table.bootstrapTable('getOptions');
                        if (opts && typeof opts.totalRows !== 'undefined') {
                            return opts.totalRows;
                        }
                        // 部分版本不支持 getOptions，尝试从分页文本获取
                        if (opts && typeof opts.totalRows === 'undefined') {
                            return table.bootstrapTable('getData').length;
                        }
                    }
                    return 0;
                }"""
                total = await page.evaluate(js_code)
                if total and total > 0:
                    log_operation("获取总记录数", f"总数: {total} (bootstrapTable API)")
                    return int(total)
            except Exception as e:
                log_error("获取总记录数(bootstrapTable API)", e)

            # 策略3：统计表格行数（仅当前页，非真实总数）
            try:
                rows = page.locator(
                    ", ".join(SELECTORS["TABLE"]["table_rows_el"])
                )
                count = await rows.count()
                if count > 0:
                    # 总数未知不是运行错误：apply_filter 会用 pageSize=5000
                    # 兜底一次性加载。按 INFO 记录，避免日志每次刷 ERROR。
                    log_operation(
                        "获取总记录数",
                        f"分页信息不可解析，当前页 {count} 行；"
                        "将由调用方按 5000 条大分页兜底",
                    )
                    return 0
            except Exception as e:
                log_error("统计表格行数失败", e)

            log_operation("获取总记录数", "当前页无数据行")
            return 0

        except Exception as e:
            log_error("获取总记录数异常", e)
            return 0

    async def apply_all_filters(
        self,
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
        sources: Optional[list[str]] = None,
    ) -> bool:
        """便捷方法：按顺序应用所有筛选条件并执行查询。

        由于业务来源为单选 combobox，如需筛选多个来源，
        需要分多次筛选后合并结果。本方法处理单个来源的筛选流程。

        未指定的参数使用 config 中的默认值。

        Args:
            date_start: 起始日期，默认使用 config.DATE_START。
            date_end: 结束日期，默认使用 config.DATE_END。
            sources: 业务来源列表，默认使用 config.BUSINESS_SOURCES。
                    由于单选限制，实际只会处理列表中的第一个来源。

        Returns:
            所有筛选是否全部成功应用。
        """
        date_start = date_start or DATE_START
        date_end = date_end or DATE_END
        sources = sources or BUSINESS_SOURCES

        # 单选 combobox 只能选一个来源，取第一个
        source = sources[0] if sources else None
        log_operation("应用全部筛选", f"日期: {date_start}~{date_end}, 来源: {source}")

        # 第零步：先重置筛选条件，确保页面回到干净状态
        # （与 filter_by_each_source 重置逻辑一致）
        await self.reset_filter()
        await asyncio.sleep(config.UI_SHORT_WAIT)

        # 第一步：设置日期范围
        if not await self.set_date_range(date_start, date_end):
            log_error("应用全部筛选", "日期范围设置失败")
            return False

        # 第二步：设置业务来源（单选）
        if source and not await self.set_business_source(source):
            log_error("应用全部筛选", "业务来源设置失败")
            return False

        # 第三步：执行查询
        if not await self.apply_filter():
            log_error("应用全部筛选", "查询执行失败")
            return False

        log_audit("应用全部筛选", f"来源:{source}", "成功")
        return True

    async def filter_by_each_source(
        self,
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
        sources: Optional[list[str]] = None,
        max_records_per_source: int = 0,
    ) -> list[dict]:
        """对每个业务来源分别筛选并合并结果。

        由于业务来源为单选 combobox，无法同时选择多个来源，
        因此需要依次对每个来源执行筛选、查询、提取数据，
        最后合并所有结果。

        Args:
            date_start: 起始日期，默认使用 config.DATE_START。
            date_end: 结束日期，默认使用 config.DATE_END。
            sources: 业务来源列表，默认使用 config.BUSINESS_SOURCES。
            max_records_per_source: 每个业务来源最大提取记录数，0 表示不限制。

        Returns:
            所有来源的记录合并列表。
        """
        from data_extractor import DataExtractor

        date_start = date_start or DATE_START
        date_end = date_end or DATE_END
        sources = sources or BUSINESS_SOURCES

        all_records: list[dict] = []
        extractor = DataExtractor(self._bm)

        for source in sources:
            log_operation("按来源筛选", f"当前来源: {source}")

            # 重置筛选条件
            await self.reset_filter()
            await asyncio.sleep(config.UI_SHORT_WAIT)

            # 设置日期范围
            if not await self.set_date_range(date_start, date_end):
                log_error("按来源筛选", f"来源 {source}: 日期范围设置失败")
                continue

            # 设置业务来源（单选）
            if not await self.set_business_source(source):
                log_error("按来源筛选", f"来源 {source}: 业务来源设置失败")
                continue

            # 执行查询
            if not await self.apply_filter():
                log_error("按来源筛选", f"来源 {source}: 查询执行失败")
                continue

            # 提取数据
            records = await extractor.get_all_records(max_records=max_records_per_source)
            log_operation("按来源筛选完成", f"来源: {source}, 记录数: {len(records)}")
            all_records.extend(records)

        log_operation("所有来源筛选完成", f"总记录数: {len(all_records)}")
        log_audit("按来源筛选", str(sources), f"成功({len(all_records)}条)")
        return all_records
