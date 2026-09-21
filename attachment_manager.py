"""附件与发票下载管理模块 - 工单详情页的附件识别、下载与状态跟踪。"""

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

from playwright.async_api import Download, Frame, Page

from browser_manager import BrowserManager
from config import DOWNLOAD_TIMEOUT_MS
import config
from logger import log_operation, log_error, log_audit
from page_utils import wait_for_download, SELECTORS
from utils.ledger_utils import safe_filename


@dataclass
class AttachmentInfo:
    """附件信息数据类。"""

    name: str
    url: str
    file_type: str  # 'attachment', 'invoice', 'other'
    download_path: str = ""
    is_success: bool = False
    error_message: str = ""


@dataclass
class MergeResult:
    """合并结果数据类。"""

    record_id: str
    merged_pdf_path: str
    total_pages: int
    total_size: int  # bytes
    source_files: list[str]
    is_success: bool
    error_message: str = ""
    missing_attachments: list[str] = field(default_factory=list)


# 附件区域常见选择器模式
_ATTACHMENT_AREA_SELECTORS = SELECTORS["ATTACHMENT"]["attachment_area"]
_INVOICE_AREA_SELECTORS = SELECTORS["ATTACHMENT"]["invoice_area"]

# 附件链接/按钮选择器
_ATTACHMENT_LINK_SELECTORS = SELECTORS["ATTACHMENT"]["attachment_link"]


class AttachmentManager:
    """管理工单详情页的附件与发票下载流程。"""

    def __init__(self, browser_manager: BrowserManager) -> None:
        """初始化附件管理器。

        Args:
            browser_manager: 浏览器管理器实例。
        """
        self._bm = browser_manager

    async def get_attachment_list(self) -> list[AttachmentInfo]:
        """在工单详情页上查找所有附件链接，识别类型并返回列表。"""
        log_operation("获取附件列表")
        attachments: list[AttachmentInfo] = []

        try:
            page = await self._bm.get_page()

            attachment_items = await self._find_file_items(page, _ATTACHMENT_AREA_SELECTORS)
            for item in attachment_items:
                attachments.append(AttachmentInfo(name=item["name"], url=item["url"], file_type="attachment"))

            invoice_items = await self._find_file_items(page, _INVOICE_AREA_SELECTORS)
            for item in invoice_items:
                attachments.append(AttachmentInfo(name=item["name"], url=item["url"], file_type="invoice"))

            if not attachments:
                attachments = await self._fallback_find_attachments(page)

            log_operation(
                "附件列表获取完成",
                f"共 {len(attachments)} 个附件"
                f"（附件 {sum(1 for a in attachments if a.file_type == 'attachment')}，"
                f"发票 {sum(1 for a in attachments if a.file_type == 'invoice')}）",
            )

        except Exception as e:
            log_error("获取附件列表异常", e)

        return attachments

    async def download_attachment(
        self, attachment: AttachmentInfo, save_dir: str
    ) -> AttachmentInfo:
        """下载单个附件到指定目录。"""
        log_operation("下载附件", f"名称: {attachment.name}, 类型: {attachment.file_type}")
        save_path = Path(save_dir)
        save_path.mkdir(parents=True, exist_ok=True)

        try:
            page = await self._bm.get_page()

            download = None
            if attachment.url:
                download = await self._download_by_url(page, attachment.url)
            if download is None:
                download = await self._download_by_click(page, attachment.name)

            if download is not None:
                suggested = download.suggested_filename or attachment.name
                if not Path(suggested).suffix:
                    suggested += self._guess_extension(attachment.url or "")
                # suggested/name 均为服务端可控数据：只取文件名部分并消毒，
                # 防路径穿越（不依赖 Chromium 剥离目录成分的行为）
                suggested = safe_filename(Path(suggested).name, max_len=200)
                dest = save_path / suggested

                await download.save_as(str(dest))
                attachment.download_path = str(dest)
                attachment.is_success = True
                log_operation("附件下载成功", f"文件: {suggested}, 路径: {dest}")
                log_audit("下载附件", attachment.name, "成功")
            else:
                attachment.is_success = False
                attachment.error_message = "无法触发下载"
                log_error("附件下载失败", f"无法触发下载: {attachment.name}")
                log_audit("下载附件", attachment.name, "失败")

        except Exception as e:
            attachment.is_success = False
            attachment.error_message = str(e)
            log_error(f"下载附件异常 ({attachment.name})", e)
            log_audit("下载附件", attachment.name, "异常")

        return attachment

    async def download_all_attachments(
        self, attachments: list[AttachmentInfo], save_dir: str
    ) -> list[AttachmentInfo]:
        """批量下载所有附件，即使部分失败也继续下载剩余的。"""
        log_operation("批量下载附件", f"共 {len(attachments)} 个")
        results: list[AttachmentInfo] = []

        for attachment in attachments:
            result = await self.download_attachment(attachment, save_dir)
            results.append(result)
            await asyncio.sleep(config.UI_RENDER_WAIT)

        success_count = sum(1 for a in results if a.is_success)
        fail_count = len(results) - success_count
        log_operation("批量下载完成", f"成功: {success_count}, 失败: {fail_count}")
        return results

    async def process_record_attachments(
        self, record_id: str, save_dir: str
    ) -> list[AttachmentInfo]:
        """执行完整附件处理流程：获取列表 -> 批量下载。"""
        log_operation("处理工单附件", f"工单: {record_id}")
        record_dir = str(Path(save_dir) / record_id)

        attachments = await self.get_attachment_list()
        if not attachments:
            log_operation("工单无附件", f"工单: {record_id}")
            return []

        results = await self.download_all_attachments(attachments, record_dir)
        log_audit("处理工单附件", record_id, "完成")
        return results

    async def download_detail_attachments(
        self,
        detail_frame: Frame,
        document_no: str,
        save_dir: str,
    ) -> list[AttachmentInfo]:
        """从付款池会计工单详情页下载所有附件/发票。"""
        log_operation("下载详情页附件", f"单据编号: {document_no}")
        download_dir = Path(save_dir)
        download_dir.mkdir(parents=True, exist_ok=True)

        results: list[AttachmentInfo] = []
        try:
            links = await detail_frame.locator(SELECTORS["ATTACHMENT"]["detail_attachment_link"][0]).all()
            log_operation("发现 oDownLoad 链接", f"数量: {len(links)}")

            if not links:
                return results

            page = await self._bm.get_page()
            for idx, link in enumerate(links):
                try:
                    onclick = await link.get_attribute("onclick") or ""
                    match = re.search(r"oDownLoad\('([^']+)'", onclick)
                    if not match:
                        continue

                    url = match.group(1)
                    # 将相对 URL 规范化为绝对 URL，以详情页 Frame URL 为基准
                    # 避免 page.request.get() 因相对 URL 解析基准不一致而失败
                    base_url = detail_frame.url or ""
                    if base_url and not url.startswith(("http://", "https://")):
                        url = urljoin(base_url, url)

                    file_name = url.split("/")[-1] or f"file_{idx + 1}"
                    file_name = file_name.split("?")[0]

                    file_type = self._classify_file_type(file_name, url)
                    info = AttachmentInfo(name=file_name, url=url, file_type=file_type)

                    log_operation("下载附件", f"{idx + 1}/{len(links)}: {file_name}")

                    try:
                        # 显式超时：playwright API 请求默认无限等待，服务端挂起会卡死整条下载链
                        response = await page.request.get(url, timeout=DOWNLOAD_TIMEOUT_MS)
                        if response.ok:
                            content = await response.body()
                            dest = download_dir / file_name
                            # 同名防覆盖：已有文件时追加序号（与 batch_export_v5 一致）
                            if dest.exists():
                                base = dest.with_suffix("")
                                ext = dest.suffix
                                counter = 1
                                while dest.exists():
                                    dest = Path(f"{base}_{counter}{ext}")
                                    counter += 1
                                log_operation("下载附件", f"同名附件已重命名: {file_name} → {dest.name}")
                            dest.write_bytes(content)
                            info.download_path = str(dest)
                            info.is_success = True
                            log_operation("附件下载成功", f"{file_name} ({len(content)} bytes)")
                        else:
                            info.is_success = False
                            info.error_message = f"HTTP {response.status}"
                            log_error("附件下载失败", f"{file_name}: HTTP {response.status}")
                    except Exception as de:
                        info.is_success = False
                        info.error_message = str(de)
                        log_error("附件下载异常", f"{file_name}: {de}")

                    results.append(info)
                except Exception as e:
                    log_error(f"处理附件 {idx + 1} 失败", e)

        except Exception as e:
            log_error(f"下载详情页附件异常 (单据编号: {document_no})", e)

        success_count = sum(1 for a in results if a.is_success)
        log_operation(
            "下载详情页附件完成",
            f"单据编号: {document_no}, 成功: {success_count}/{len(results)}",
        )
        log_audit("下载详情页附件", document_no, f"成功{success_count}/{len(results)}")
        return results

    # ---- 内部辅助方法 ----

    async def _find_file_items(
        self, page: Page, area_selectors: list[str]
    ) -> list[dict]:
        """在指定区域选择器下查找文件条目。"""
        items: list[dict] = []

        for area_sel in area_selectors:
            try:
                area = page.locator(area_sel)
                if not await area.count():
                    continue

                for link_sel in _ATTACHMENT_LINK_SELECTORS:
                    links = area.locator(link_sel)
                    count = await links.count()
                    for i in range(count):
                        try:
                            link = links.nth(i)
                            if not await link.is_visible():
                                continue
                            name = await link.inner_text()
                            href = await link.get_attribute("href") or ""
                            name = name.strip()
                            if not name:
                                continue
                            if any(it["name"] == name for it in items):
                                continue
                            items.append({"name": name, "url": href})
                        except Exception as e:
                            log_error("查找文件条目失败", e)
                            continue
            except Exception as e:
                log_error("查找文件区域失败", e)
                continue

        return items

    async def _fallback_find_attachments(
        self, page: Page
    ) -> list[AttachmentInfo]:
        """当区域选择器均未命中时，使用全局搜索查找附件链接。"""
        attachments: list[AttachmentInfo] = []
        seen_names: set[str] = set()

        try:
            download_link_selectors = SELECTORS["ATTACHMENT"]["fallback_download"][:4]
            download_links = page.locator(", ".join(download_link_selectors))
            count = await download_links.count()
            for i in range(count):
                try:
                    link = download_links.nth(i)
                    if not await link.is_visible():
                        continue
                    name = (await link.inner_text()).strip()
                    href = await link.get_attribute("href") or ""
                    if not name or name in seen_names:
                        continue
                    seen_names.add(name)

                    file_type = self._classify_file_type(name, href)
                    attachments.append(AttachmentInfo(name=name, url=href, file_type=file_type))
                except Exception as e:
                    log_error("回退查找下载链接失败", e)
                    continue

            download_button_selectors = SELECTORS["ATTACHMENT"]["fallback_download"][4:]
            download_buttons = page.locator(", ".join(download_button_selectors))
            btn_count = await download_buttons.count()
            for i in range(btn_count):
                try:
                    btn = download_buttons.nth(i)
                    btn_text = (await btn.inner_text()).strip()
                    if not btn_text or btn_text in seen_names:
                        continue
                    seen_names.add(btn_text)
                    file_type = self._classify_file_type(btn_text, "")
                    attachments.append(AttachmentInfo(name=btn_text, url="", file_type=file_type))
                except Exception as e:
                    log_error("回退查找下载按钮失败", e)
                    continue

        except Exception as e:
            log_error("全局搜索附件异常", e)

        return attachments

    async def _download_by_url(
        self, page: Page, url: str
    ) -> Optional[Download]:
        """通过 URL 直接触发下载。"""
        try:
            async with page.expect_download(timeout=DOWNLOAD_TIMEOUT_MS) as download_info:
                await page.evaluate("(u) => { window.location.href = u; }", url)
            return await download_info.value
        except Exception as e:
            log_error("URL 下载失败", e)
            return None

    async def _download_by_click(
        self, page: Page, name: str
    ) -> Optional[Download]:
        """通过点击页面上的附件元素触发下载。"""
        try:
            selectors = [
                s.format(name=name)
                for s in SELECTORS["ATTACHMENT"]["download_by_name"]
            ]
            for selector in selectors:
                try:
                    download = await wait_for_download(
                        page,
                        action=lambda sel=selector: page.click(sel),
                        timeout=DOWNLOAD_TIMEOUT_MS,
                    )
                    if download is not None:
                        return download
                except Exception as e:
                    log_error("点击下载选择器失败", e)
                    continue
        except Exception as e:
            log_error(f"点击下载失败 ({name})", e)

        return None

    @staticmethod
    def _classify_file_type(name: str, url: str) -> str:
        """根据名称和 URL 判断文件类型。

        分类:
          - invoice: 发票（含invoice/receipt/票据/增值税/电子发票关键词）
          - water_ticket: 水票/水单（含水单/水票/住宿水关键词）
          - small_receipt: 小票（含小票/消费清单/购物小票关键词）
          - contract: 合同（含合同/协议/contract关键词）
          - attachment: 其他通用附件
        """
        combined = (name + " " + url).lower()

        # 发票
        invoice_keywords = ["发票", "invoice", "票据", "增值税", "电子发票",
                           "完税", "完税证", "税收"]
        for kw in invoice_keywords:
            if kw.lower() in combined:
                return "invoice"

        # 水票/水单
        water_keywords = ["水单", "水票", "住宿水", "住宿水单", "酒店水单"]
        for kw in water_keywords:
            if kw.lower() in combined:
                return "water_ticket"

        # 小票
        receipt_keywords = ["小票", "消费清单", "购物小票", "刷卡小票", "结账单"]
        for kw in receipt_keywords:
            if kw.lower() in combined:
                return "small_receipt"

        # 合同
        contract_keywords = ["合同", "协议", "contract", "补充协议", "立项"]
        for kw in contract_keywords:
            if kw.lower() in combined:
                return "contract"

        return "attachment"

    @staticmethod
    def _guess_extension(url: str) -> str:
        """根据 URL 猜测文件扩展名。"""
        url_lower = url.lower()
        for ext in [".pdf", ".jpg", ".jpeg", ".png", ".xlsx", ".doc", ".docx"]:
            if ext in url_lower:
                return ext
        return ".pdf"
