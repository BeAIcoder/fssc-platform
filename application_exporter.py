"""申请单导出模块 - 业务招待申请单/出差申请单的识别、导出与审批表打印。"""

import asyncio
import re
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from playwright.async_api import Frame, Page

from browser_manager import BrowserManager
import config
from config import FSSC_BASE_URL
from logger import log_operation, log_error, log_audit


class ApplicationExporter:
    """管理工单关联申请单（业务招待申请单/出差申请单）的导出流程。"""

    def __init__(self, browser_manager: BrowserManager) -> None:
        """初始化申请单导出器。

        Args:
            browser_manager: 浏览器管理器实例。
        """
        self._bm = browser_manager

    async def export_application_forms(
        self,
        detail_frame: Frame,
        document_no: str,
        business_source: str,
        save_dir: str,
    ) -> list[dict]:
        """导出工单关联的申请单及审批表为 PDF。

        根据业务来源确定申请单类型：
        - 业务招待报销单 -> 业务招待申请单
        - 差旅报销单 -> 出差申请单

        Args:
            detail_frame: 工单详情页 Frame 对象。
            document_no: 单据编号。
            business_source: 业务来源（用于确定申请单类型）。
            save_dir: PDF 保存目录。

        Returns:
            导出结果列表，每项包含申请单类型、PDF 路径、是否成功。
        """
        log_operation(
            "导出申请单",
            f"单据编号: {document_no}, 业务来源: {business_source}",
        )
        results: list[dict] = []
        save_path = Path(save_dir)
        save_path.mkdir(parents=True, exist_ok=True)

        application_type = self._get_application_type(business_source)
        if not application_type:
            log_operation(
                "导出申请单跳过",
                f"单据编号: {document_no}, 业务来源 {business_source} 无对应申请单类型",
            )
            return results

        try:
            apply_links = await self._find_application_links(detail_frame, application_type)
            log_operation(
                "查找申请单链接",
                f"单据编号: {document_no}, 找到 {len(apply_links)} 个链接",
            )

            if not apply_links:
                result = await self._export_application_via_url(
                    detail_frame, document_no, application_type, save_path,
                )
                if result:
                    results.append(result)
            else:
                for idx, link_info in enumerate(apply_links):
                    result = await self._export_application_from_link(
                        detail_frame, document_no, application_type,
                        link_info, idx, save_path,
                    )
                    if result:
                        results.append(result)

        except Exception as e:
            log_error(f"导出申请单异常 (单据编号: {document_no})", e)

        success_count = sum(1 for r in results if r.get("is_success"))
        log_operation(
            "导出申请单完成",
            f"单据编号: {document_no}, 成功: {success_count}/{len(results)}",
        )
        log_audit("导出申请单", document_no, f"成功{success_count}/{len(results)}")
        return results

    @staticmethod
    def _get_application_type(business_source: str) -> str:
        """根据业务来源获取申请单类型。"""
        source = str(business_source or "").strip()
        if "招待" in source:
            return "reception"
        if "差旅" in source or "出差" in source:
            return "travel"
        return ""

    async def _find_application_links(
        self, detail_frame: Frame, application_type: str
    ) -> list[dict]:
        """在详情页中查找申请单链接。"""
        from page_utils import SELECTORS

        links: list[dict] = []
        seen: set[str] = set()

        keywords = (
            ["业务招待申请", "招待申请单", "招待申请"]
            if application_type == "reception"
            else ["出差申请", "差旅申请单", "出差申请单", "差旅申请"]
        )

        try:
            for kw in keywords:
                selectors = [
                    s.format(kw=kw)
                    for s in SELECTORS["ATTACHMENT"]["application_link"]
                ]
                for selector in selectors:
                    try:
                        elements = detail_frame.locator(selector)
                        count = await elements.count()
                        for i in range(count):
                            try:
                                el = elements.nth(i)
                                if not await el.is_visible(timeout=config.UI_PROBE_TIMEOUT_MS):
                                    continue
                                text = (await el.inner_text()).strip()
                                onclick = await el.get_attribute("onclick") or ""
                                href = await el.get_attribute("href") or ""
                                key = text + onclick + href
                                if key and key not in seen:
                                    seen.add(key)
                                    links.append({"text": text, "onclick": onclick, "href": href})
                            except Exception as e:
                                log_error("查找申请单链接元素失败", e)
                                continue
                    except Exception as e:
                        log_error("查找申请单链接选择器失败", e)
                        continue
        except Exception as e:
            log_error("查找申请单链接异常", e)

        return links

    async def _export_application_from_link(
        self,
        detail_frame: Frame,
        document_no: str,
        application_type: str,
        link_info: dict,
        index: int,
        save_path: Path,
    ) -> Optional[dict]:
        """通过点击链接导出申请单 PDF。"""
        type_name = "业务招待申请单" if application_type == "reception" else "出差申请单"
        log_operation(
            "通过链接导出申请单",
            f"单据编号: {document_no}, 类型: {type_name}, 链接: {link_info.get('text', '')}",
        )

        result: dict = {
            "application_type": application_type,
            "application_type_name": type_name,
            "document_no": document_no,
            "apply_pdf_path": "",
            "approval_pdf_path": "",
            "is_success": False,
            "error_message": "",
        }

        try:
            page = await self._bm.get_page()
            context = page.context

            apply_url = self._extract_url_from_onclick(
                link_info.get("onclick", ""), link_info.get("href", ""),
            )
            if not apply_url:
                result["error_message"] = "无法从链接中提取申请单 URL"
                log_error("导出申请单", f"无法提取 URL: {link_info}")
                return result

            apply_page = await context.new_page()
            try:
                full_url = self._normalize_url(apply_url)
                await apply_page.goto(full_url, wait_until="domcontentloaded")
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                try:
                    await apply_page.wait_for_load_state("networkidle", timeout=config.DEFAULT_TIMEOUT_MS)
                except Exception as e:
                    log_error("等待申请单页面加载失败", e)
                    pass

                apply_pdf_name = f"{document_no}_{type_name}_{index + 1}.pdf"
                apply_pdf_path = str(save_path / apply_pdf_name)
                await apply_page.pdf(path=apply_pdf_path, format="A4")

                if Path(apply_pdf_path).exists() and Path(apply_pdf_path).stat().st_size > 0:
                    result["apply_pdf_path"] = apply_pdf_path
                    log_operation("申请单PDF生成成功", f"路径: {apply_pdf_path}")

                    approval_pdf_path = await self._print_application_approval_history(
                        apply_page, full_url, document_no, type_name, index, save_path,
                    )
                    if approval_pdf_path:
                        result["approval_pdf_path"] = approval_pdf_path

                    result["is_success"] = True
                else:
                    result["error_message"] = "申请单 PDF 文件未生成或为空"
            finally:
                await apply_page.close()

        except Exception as e:
            result["error_message"] = str(e)
            log_error(f"通过链接导出申请单异常 (单据编号: {document_no})", e)

        return result

    async def _export_application_via_url(
        self,
        detail_frame: Frame,
        document_no: str,
        application_type: str,
        save_path: Path,
    ) -> Optional[dict]:
        """通过详情页 URL 构造申请单打印 URL 并导出 PDF。"""
        type_name = "业务招待申请单" if application_type == "reception" else "出差申请单"
        result: dict = {
            "application_type": application_type,
            "application_type_name": type_name,
            "document_no": document_no,
            "apply_pdf_path": "",
            "approval_pdf_path": "",
            "is_success": False,
            "error_message": "",
        }

        try:
            detail_url = detail_frame.url
            apply_id = self._extract_apply_id_from_url(detail_url)
            if not apply_id:
                result["error_message"] = "无法从详情页 URL 提取申请单 ID"
                return result

            if application_type == "reception":
                apply_url = f"{FSSC_BASE_URL}/page/te/te_entertain_apply.html?id={apply_id}"
            else:
                apply_url = f"{FSSC_BASE_URL}/page/te/te_travel_apply.html?id={apply_id}"

            page = await self._bm.get_page()
            context = page.context
            apply_page = await context.new_page()
            try:
                await apply_page.goto(apply_url, wait_until="domcontentloaded")
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                try:
                    await apply_page.wait_for_load_state("networkidle", timeout=config.DEFAULT_TIMEOUT_MS)
                except Exception as e:
                    log_error("等待申请单页面加载失败", e)
                    pass

                apply_pdf_name = f"{document_no}_{type_name}.pdf"
                apply_pdf_path = str(save_path / apply_pdf_name)
                await apply_page.pdf(path=apply_pdf_path, format="A4")

                if Path(apply_pdf_path).exists() and Path(apply_pdf_path).stat().st_size > 0:
                    result["apply_pdf_path"] = apply_pdf_path
                    log_operation("申请单PDF生成成功", f"路径: {apply_pdf_path}")

                    approval_pdf_path = await self._print_application_approval_history(
                        apply_page, apply_url, document_no, type_name, 0, save_path,
                    )
                    if approval_pdf_path:
                        result["approval_pdf_path"] = approval_pdf_path

                    result["is_success"] = True
                else:
                    result["error_message"] = "申请单 PDF 文件未生成或为空"
            finally:
                await apply_page.close()

        except Exception as e:
            result["error_message"] = str(e)
            log_error(f"通过URL导出申请单异常 (单据编号: {document_no})", e)

        return result

    async def _print_application_approval_history(
        self,
        apply_page: Page,
        apply_url: str,
        document_no: str,
        type_name: str,
        index: int,
        save_path: Path,
    ) -> Optional[str]:
        """打印申请单的审批历史表单为 PDF。"""
        try:
            print_url = (
                f"{FSSC_BASE_URL}/page/common/common_print_approval_history"
                f"?src={quote(apply_url, safe='')}&documentNum={document_no}"
            )
            log_operation("打印申请单审批历史", f"单据编号: {document_no}")

            page = await self._bm.get_page()
            context = page.context
            print_page = await context.new_page()
            try:
                await print_page.goto(print_url, wait_until="domcontentloaded")
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                try:
                    await print_page.wait_for_load_state("networkidle", timeout=config.DEFAULT_TIMEOUT_MS)
                except Exception as e:
                    log_error("等待审批历史页面加载失败", e)
                    pass

                approval_pdf_name = f"{document_no}_{type_name}_审批表_{index + 1}.pdf"
                approval_pdf_path = str(save_path / approval_pdf_name)
                await print_page.pdf(path=approval_pdf_path, format="A4")

                if Path(approval_pdf_path).exists() and Path(approval_pdf_path).stat().st_size > 0:
                    log_operation("申请单审批表PDF生成成功", f"路径: {approval_pdf_path}")
                    return approval_pdf_path
                return None
            finally:
                await print_page.close()
        except Exception as e:
            log_error(f"打印申请单审批历史异常 (单据编号: {document_no})", e)
            return None

    @staticmethod
    def _extract_url_from_onclick(onclick: str, href: str) -> str:
        """从 onclick 属性或 href 中提取 URL。"""
        if href and href.startswith(("http", "/")):
            return href
        if onclick:
            patterns = [
                r"window\.open\(['\"]([^'\"]+)['\"]",
                r"location\.href\s*=\s*['\"]([^'\"]+)['\"]",
                r"openTab\(['\"][^'\"]+['\"],\s*['\"]([^'\"]+)['\"]",
                r"viewApply\(['\"][^'\"]+['\"],\s*['\"]([^'\"]+)['\"]",
                r"['\"](https?://[^'\"]+)['\"]",
                r"['\"](/page/[^'\"]+)['\"]",
            ]
            for pattern in patterns:
                match = re.search(pattern, onclick)
                if match:
                    return match.group(1)
        return ""

    @staticmethod
    def _normalize_url(url: str) -> str:
        """将相对 URL 转换为绝对 URL。"""
        if url.startswith("http"):
            return url
        if url.startswith("/"):
            return f"{FSSC_BASE_URL}{url}"
        return f"{FSSC_BASE_URL}/{url}"

    @staticmethod
    def _extract_apply_id_from_url(url: str) -> str:
        """从详情页 URL 中提取申请单 ID。"""
        if not url:
            return ""
        match = re.search(r"[?&]id=([^&]+)", url)
        if match:
            return match.group(1)
        match = re.search(r"/(\d+)(?:\?|$|/)", url)
        if match:
            return match.group(1)
        return ""
