"""付款池会计专用的详情页操作模块。"""

import asyncio
import re
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from playwright.async_api import Page, Frame

from browser_manager import BrowserManager
from config import FSSC_BASE_URL
import config
from logger import log_operation, log_error, log_audit
from ui_selectors import SELECTORS


class DetailPageHandler:
    """付款池会计详情页操作：打开详情、打印审批历史、关闭详情。"""

    def __init__(self, browser_manager: BrowserManager) -> None:
        self._bm = browser_manager

    async def _get_page(self) -> Page:
        """获取当前页面对象。"""
        return await self._bm.get_page()

    async def get_iframe_content(self) -> Page:
        """获取付款池会计 Iframe 内的内容页面对象。"""
        page = await self._get_page()
        for attempt in range(20):
            try:
                frame = page.frame(url=lambda url: url and "fin_index" in url)
                if frame:
                    return frame
                iframes = await page.locator(SELECTORS["COMMON"]["iframe"][0]).all()
                for iframe_element in iframes:
                    try:
                        if await iframe_element.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                            frame = await iframe_element.content_frame()
                            if frame:
                                return frame
                    except Exception as e:
                        log_error("获取Iframe内容失败", e)
                        continue
            except Exception as e:
                log_error("DetailPageHandler 获取Iframe内容失败", e)
            await asyncio.sleep(config.UI_RENDER_WAIT)
        return page

    async def open_detail_by_record(self, record: dict) -> tuple[Optional[Frame], str]:
        """通过调用 viewDocDetail 打开工单详情页。

        付款池会计列表通过 bootstrap-table 加载数据，详情页使用全局函数
        viewDocDetail(sourceDocumentType, sourceDocumentId) 打开。

        Args:
            record: 工单记录字典，需要包含 source_document_type 和
                    source_document_id 字段（来自表格原始数据）。

        Returns:
            (detail_frame, document_no) 元组。detail_frame 为 None 表示打开失败。
        """
        document_no = record.get("document_no", "")
        log_operation("打开工单详情", f"单据编号: {document_no}")

        # 兼容中英文 key
        doc_type = (
            record.get("source_document_type")
            or record.get("sourceDocumentType")
            or record.get("业务来源")
            or ""
        )
        doc_id = (
            record.get("source_document_id")
            or record.get("sourceDocumentId")
            or ""
        )

        if not doc_type or not doc_id:
            log_error("打开工单详情", f"缺少 source_document_type/id: {record.keys()}")
            # ── 回退：尝试从 iframe 的 bootstrap-table 原始数据中重新获取 ──
            try:
                frame = await self.get_iframe_content()
                raw_data = await frame.evaluate(
                    """() => {
                        const table = $('#payment_table');
                        if (table.length && typeof table.bootstrapTable === 'function') {
                            return table.bootstrapTable('getData') || [];
                        }
                        return [];
                    }"""
                )
                if raw_data:
                    norm_no = re.sub(r'[\s\-_]', '', str(document_no)).upper()
                    for raw in raw_data:
                        if not isinstance(raw, dict):
                            continue
                        raw_doc_no = str(raw.get("sourceDocumentNum", raw.get("documentNo", raw.get("document_no", "")))).strip()
                        if raw_doc_no and (
                            raw_doc_no == document_no
                            or re.sub(r'[\s\-_]', '', raw_doc_no).upper() == norm_no
                        ):
                            doc_type = str(
                                raw.get("sourceDocumentType", raw.get("source_document_type", ""))
                            ).strip()
                            doc_id = str(
                                raw.get("sourceDocumentId", raw.get("source_document_id", ""))
                            ).strip()
                            if doc_type and doc_id:
                                log_operation(
                                    "打开工单详情",
                                    "从 bootstrap-table 回退获取到 source_document_type/id",
                                )
                                # 回填到 record 字典，避免后续再次失败
                                record["source_document_type"] = doc_type
                                record["source_document_id"] = doc_id
                                break
                    else:
                        log_error("打开工单详情", "回退获取失败：bootstrap-table 中无匹配记录")
                        return None, document_no
            except Exception as e:
                log_error("打开工单详情", f"回退获取原始数据失败: {e}")
                return None, document_no

        try:
            # 重试获取 iframe 并调用 viewDocDetail，防止 Frame detached
            # 注意：Playwright evaluate() 只接受单个 arg 参数，多参数需打包为列表/字典
            for attempt in range(3):
                try:
                    frame = await self.get_iframe_content()
                    await frame.evaluate(
                        "([t, i]) => viewDocDetail(t, i)",
                        [doc_type, doc_id],
                    )
                    log_operation("调用 viewDocDetail", f"type={doc_type}, id={doc_id}")
                    break
                except Exception as e:
                    if "detached" in str(e).lower() and attempt < 2:
                        log_operation("重试打开工单详情", f"第 {attempt + 2} 次尝试 (Frame detached)")
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        continue
                    raise

            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

            detail_frame = await self._find_detail_frame(document_no)
            if detail_frame:
                log_operation("打开工单详情成功", f"单据编号: {document_no}")
                return detail_frame, document_no

            log_error("打开工单详情", "未找到详情页 Iframe")
            return None, document_no

        except Exception as e:
            log_error(f"打开工单详情异常 (单据编号: {document_no})", e)
            return None, document_no

    async def _find_detail_frame(self, document_no: str) -> Optional[Frame]:
        """在所有 Iframe 中查找包含指定单据编号的详情页 Frame。

        付款池会计列表页 iframe（URL 含 fin_index）的表格数据中也包含单据编号，
        会导致误匹配为详情页。因此排除 fin_index iframe，只匹配真正的详情页。

        详情页加载需要时间，若首次未找到则重试等待，避免因加载延迟而失败。
        """
        if not document_no:
            return None

        page = await self._get_page()
        # 最多重试 4 次，每次间隔 1 秒，给详情页充足的加载时间
        for attempt in range(4):
            try:
                iframe_elements = await page.query_selector_all("iframe")
                for i, iframe_element in enumerate(iframe_elements):
                    try:
                        f = await iframe_element.content_frame()
                        if not f:
                            continue
                        # 排除列表页 iframe（fin_index），其表格数据包含单据编号会导致误匹配
                        if "fin_index" in (f.url or ""):
                            continue
                        text = await f.content()
                        if document_no in text:
                            log_operation("定位详情Iframe", f"索引: {i}, URL: {f.url}")
                            return f
                    except Exception as e:
                        log_error("检查详情Iframe失败", e)
                        continue
            except Exception as e:
                log_error("查找详情Iframe异常", e)

            # 未找到详情页 iframe，等待后重试
            if attempt < 3:
                log_operation("等待详情页Iframe加载", f"第 {attempt + 1} 次未找到，重试")
                await asyncio.sleep(config.UI_SHORT_WAIT)

        return None

    async def print_approval_history(
        self,
        detail_frame: Frame,
        document_no: str,
        save_path: str,
    ) -> bool:
        """打印工单详情页的完整审批历史表单为 PDF。

        通过构造 common_print_approval_history 页面 URL，在新标签页中打开并生成 PDF。

        Args:
            detail_frame: 详情页 Frame 对象。
            document_no: 单据编号。
            save_path: PDF 保存路径。

        Returns:
            是否打印成功。
        """
        log_operation("打印审批历史", f"单据编号: {document_no}")
        try:
            detail_frame_url = detail_frame.url
            print_url = (
                f"{FSSC_BASE_URL}/page/common/common_print_approval_history"
                f"?src={quote(detail_frame_url, safe='')}&documentNum={document_no}"
            )
            log_operation("打开审批历史打印页", print_url)

            page = await self._get_page()
            context = page.context
            print_page = await context.new_page()
            try:
                await print_page.goto(print_url, wait_until="domcontentloaded")
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                await print_page.wait_for_load_state("networkidle", timeout=config.DEFAULT_TIMEOUT_MS)

                Path(save_path).parent.mkdir(parents=True, exist_ok=True)
                await print_page.pdf(path=save_path, format="A4")

                if Path(save_path).exists() and Path(save_path).stat().st_size > 0:
                    log_operation("打印审批历史成功", f"路径: {save_path}")
                    log_audit("打印审批历史", document_no, "成功")
                    return True

                log_error("打印审批历史", "PDF 文件未生成或为空")
                return False
            finally:
                await print_page.close()

        except Exception as e:
            log_error(f"打印审批历史异常 (单据编号: {document_no})", e)
            return False

    async def close_detail(self) -> bool:
        """关闭详情页/弹窗，返回付款池会计列表。"""
        log_operation("关闭详情页")
        try:
            page = await self._get_page()
            # 优先点击 layer 弹窗的关闭按钮
            close_selectors = SELECTORS["DIALOG"]["detail_close"]
            for selector in close_selectors:
                try:
                    btn = page.locator(selector).first
                    if await btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await btn.click()
                        log_operation("关闭详情页成功", f"选择器: {selector}")
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        return True
                except Exception as e:
                    log_error("点击关闭按钮失败", e)
                    continue

            # 回退：按 Escape
            await page.keyboard.press("Escape")
            await asyncio.sleep(config.UI_SHORT_WAIT)
            return True

        except Exception as e:
            log_error("关闭详情页异常", e)
            return False
