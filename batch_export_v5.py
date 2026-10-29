"""批量导出PDF V5 - 点击申请单号超链接生成完整审批表PDF。

改进：
1. 申请单审批表：用lookApplayDoc的正确URL路径生成完整表单+审批意见PDF
   - 差旅: /workFlow/approval/travelApply/approval/{applyId}
   - 招待: /workFlow/approval/expenseApply/approval/{applyId}
2. 附件去重：MD5内容去重 + 文件名去重
3. 文件名：单据编号_发起人_出差地_业务来源.pdf
4. 删除V4旧文件
"""

import asyncio
import json
import os
import re
import shutil
import sys
import hashlib
from pathlib import Path
from urllib.parse import urljoin, quote, unquote

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from browser_manager import BrowserManager
from auth import AuthManager
from navigator import Navigator
from filter import DataFilter
from config import DATE_START, DATE_END, OUTPUT_DIR, FSSC_BASE_URL
import config
from logger import log_operation, log_error, log_console, log_debug
from ui_selectors import SELECTORS
from utils.pdf_utils import merge_pdfs as _merge_pdfs_util
from utils.ledger_utils import to_float, safe_filename as _safe_filename

SAVE_ROOT = OUTPUT_DIR / "pdf_exports_v5"


def find_latest_json() -> Path | None:
    jsons = sorted(OUTPUT_DIR.glob("原始数据_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return jsons[0] if jsons else None


def sanitize_filename(name) -> str:
    """清理文件名非法字符（委托给 utils.ledger_utils.safe_filename，不截断）。"""
    return _safe_filename(name, max_len=500)


def file_hash(filepath) -> str:
    h = hashlib.md5()
    with open(filepath, 'rb') as f:
        while True:
            chunk = f.read(8192)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def deduplicate_files(filepaths) -> tuple[list[str], list[str]]:
    """MD5内容去重 + 文件名去重。"""
    seen_hashes = {}
    unique = []
    duplicates = []
    for fp in filepaths:
        fp = str(fp)
        if not os.path.exists(fp):
            continue
        h = file_hash(fp)
        name = os.path.basename(fp)
        if h in seen_hashes:
            duplicates.append(fp)
            log_operation("去重", f"重复文件(内容相同): {name}")
        elif name in [os.path.basename(u) for u in unique]:
            duplicates.append(fp)
            log_operation("去重", f"重复文件(名称相同): {name}")
        else:
            seen_hashes[h] = fp
            unique.append(fp)
    return unique, duplicates


def extract_keywords_from_title(title, applicant) -> str:
    person = applicant or ""
    match = re.search(r'项目(.+?)关于', title)
    if match:
        person = match.group(1).strip()
    dest_match = re.search(r'赴(.+?)(?:出差|考察|培训|接待|报销|的)', title)
    if dest_match:
        dest_raw = dest_match.group(1).strip()
        dest_parts = re.split(r'[及和/、]', dest_raw)
        dest_parts = [p.strip() for p in dest_parts if p.strip() and len(p.strip()) >= 2]
        dest_short = ''.join(p[:3] for p in dest_parts[:3])
        keywords = f"{person}_{dest_short}"
    else:
        project_match = re.search(r'项目(.+?)关于', title)
        if project_match:
            keywords = f"{person}_{title[:6]}"
        else:
            keywords = person
    return sanitize_filename(keywords)



def get_category_dir(business_source) -> str:
    """根据业务来源返回分类目录名。"""
    if "差旅" in business_source or "出差" in business_source:
        return "差旅"
    if "招待" in business_source:
        return "业务招待"
    if "合同分摊" in business_source:
        return "合同分摊付款单"
    if "合同" in business_source:
        return "合同付款单"
    if "付款单" in business_source:
        return "付款单"
    return "其他"


class BatchExporterV5:

    def __init__(self, bm: BrowserManager):
        self._bm = bm
        self._page = None
        # 跨记录附件缓存：同一 URL 在整次任务里只走一次网络（附件是静态文件）
        self._url_cache: dict[str, Path] = {}
        self._cache_dir: Path | None = None

    def set_download_cache(self, cache_dir) -> None:
        """启用跨记录附件缓存目录（按 URL 复用已下载文件）。"""
        self._cache_dir = Path(cache_dir)
        self._cache_dir.mkdir(parents=True, exist_ok=True)

    def clear_download_cache(self) -> None:
        """清空跨记录缓存（任务结束调用，避免长期占用磁盘）。"""
        self._url_cache.clear()
        if self._cache_dir and self._cache_dir.exists():
            shutil.rmtree(self._cache_dir, ignore_errors=True)
        self._cache_dir = None

    async def get_page(self):
        if self._page is None or self._page.is_closed():
            self._page = await self._bm.get_page()
        return self._page

    async def get_list_iframe(self):
        page = await self.get_page()
        for _ in range(20):
            frame = page.frame(url=lambda url: url and "fin_index" in url)
            if frame:
                return frame
            await asyncio.sleep(config.UI_RENDER_WAIT)
        return None

    async def open_detail(self, document_no: str) -> dict:
        page = await self.get_page()
        iframe = await self.get_list_iframe()
        if not iframe:
            return {}

        try:
            raw_data = await iframe.evaluate("""(docNo) => {
                const table = $('#payment_table');
                if (table.length && typeof table.bootstrapTable === 'function') {
                    const data = table.bootstrapTable('getData') || [];
                    for (const row of data) {
                        if (String(row.sourceDocumentNum || '').trim() === docNo) {
                            return {sourceDocumentType: row.sourceDocumentType, sourceDocumentId: row.sourceDocumentId};
                        }
                    }
                }
                return null;
            }""", document_no)

            if not raw_data or not raw_data.get("sourceDocumentType"):
                log_error("打开详情", f"未找到 {document_no}")
                return {}

            doc_type = raw_data["sourceDocumentType"]
            doc_id = raw_data["sourceDocumentId"]
        except Exception as e:
            log_error("提取表格数据失败", e)
            return {}

        try:
            for attempt in range(3):
                try:
                    await iframe.evaluate("([t, i]) => viewDocDetail(t, i)", [doc_type, doc_id])
                    break
                except Exception as e:
                    log_error("viewDocDetail重试", e)
                    if attempt < 2:
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        iframe = await self.get_list_iframe()
                        continue
                    raise
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        except Exception as e:
            log_error(f"viewDocDetail失败 ({document_no})", e)
            return {}

        for attempt in range(10):
            try:
                for iframe_el in await page.query_selector_all("iframe"):
                    try:
                        f = await iframe_el.content_frame()
                        if not f or "fin_index" in (f.url or ""):
                            continue
                        text = await f.content()
                        if document_no in text:
                            log_debug("详情iframe命中",
                                      f"doc={document_no}, url={f.url[:120]}")
                            return {"detail_frame": f, "detail_url": f.url,
                                    "doc_type": doc_type, "doc_id": doc_id}
                    except Exception as e:
                        log_error("iframe查找", e)
                        continue
            except Exception as e:
                log_error("详情页iframe遍历", e)
                pass
            await asyncio.sleep(config.UI_SHORT_WAIT)

        return {}

    async def extract_detail_info(self, detail_frame) -> dict:
        """从详情页提取标题和申请单信息。"""
        try:
            result = await detail_frame.evaluate("""() => {
                const titleEl = document.querySelector('input[name="title"]');
                const applyIdEl = document.querySelector('#applyIdId')
                    || document.querySelector('input[name="applyId"]');
                const applyNoEl = document.querySelector('#applyNoId')
                    || document.querySelector('input[name="applyNo"]')
                    || document.querySelector('input[name="applyNum"]');
                return {
                    title: titleEl ? titleEl.value : '',
                    applyId: applyIdEl ? applyIdEl.value : '',
                    applyNo: applyNoEl ? applyNoEl.value : '',
                };
            }""")
            return result or {}
        except Exception as e:
            log_error("提取详情信息失败", e)
            return {}

    async def print_approval_history(self, source_url, document_no, save_path) -> bool:
        """通过 common_print_approval_history 生成审批表PDF。"""
        page = await self.get_page()
        print_url = f"{FSSC_BASE_URL}/page/common/common_print_approval_history?src={quote(source_url)}&documentNum={document_no}"

        try:
            print_page = await page.context.new_page()
            await print_page.goto(print_url, wait_until="domcontentloaded", timeout=config.DEFAULT_TIMEOUT_MS)
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            try:
                await print_page.wait_for_load_state("networkidle", timeout=config.DEFAULT_TIMEOUT_MS)
            except Exception as e:
                log_error("networkidle等待", e)
                pass
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            await print_page.pdf(path=save_path, format="A4", print_background=True)
            log_operation("打印审批表", f"保存: {save_path}")
            await print_page.close()
            return True
        except Exception as e:
            log_error("打印审批表失败", e)
            try:
                await print_page.close()
            except Exception as e:
                log_error("打印页关闭", e)
                pass
            return False

    async def print_application_approval(self, detail_frame, document_no, business_source, save_path) -> bool:
        """用lookApplayDoc的正确URL路径生成申请单审批表PDF。

        差旅: /workFlow/approval/travelApply/approval/{applyId}
        招待: /workFlow/approval/expenseApply/approval/{applyId}
        付款单/合同付款单/合同分摊付款单: 这些类型没有独立的申请单，跳过
        """
        # 付款单/合同付款单/合同分摊付款单 没有独立的申请单审批表
        if not ("差旅" in business_source or "出差" in business_source or "招待" in business_source):
            log_operation("申请单审批表", f"{business_source} 无独立申请单，跳过")
            return False

        info = await self.extract_detail_info(detail_frame)
        apply_id = info.get("applyId", "")
        apply_no = info.get("applyNo", "")

        if not apply_id:
            log_error("打印申请单审批表", "未找到applyId")
            return False

        # 构造正确的申请单审批历史URL
        if "差旅" in business_source or "出差" in business_source:
            app_src_url = f"{FSSC_BASE_URL}/workFlow/approval/travelApply/approval/{apply_id}"
        else:
            app_src_url = f"{FSSC_BASE_URL}/workFlow/approval/expenseApply/approval/{apply_id}"

        log_operation("申请单审批表", f"applyId={apply_id}, applyNo={apply_no}, URL={app_src_url}")

        return await self.print_approval_history(app_src_url, apply_no or document_no, save_path)

    async def print_contract_approval(self, detail_frame, detail_url, document_no, save_path) -> bool:
        """打印立项流程的合同/审批表为PDF。

        适用于付款单/合同付款单/合同分摊付款单。
        通过详情页URL使用 common_print_approval_history 打印完整审批表，
        该表包含立项流程的合同信息。
        """
        log_operation("打印立项流程合同", f"单据编号: {document_no}")
        return await self.print_approval_history(detail_url, document_no, save_path)

    async def extract_attachments(self, detail_frame, document_no: str) -> list:
        attachments = []
        try:
            links = detail_frame.locator(SELECTORS["ATTACHMENT"]["detail_attachment_link"][0])
            count = await links.count()
            log_operation("提取附件", f"找到 {count} 个下载链接")

            for i in range(count):
                try:
                    link = links.nth(i)
                    onclick = await link.get_attribute("onclick") or ""
                    raw_url = None
                    match = re.search(r"oDownLoad\('([^']+)'", onclick)
                    if match:
                        raw_url = match.group(1)
                    elif onclick:
                        match2 = re.search(r'oDownLoad\("([^"]+)"', onclick)
                        if match2:
                            raw_url = match2.group(1)
                    if not raw_url:
                        href = await link.get_attribute("href") or ""
                        if href and href != "#":
                            raw_url = href
                        else:
                            continue

                    abs_url = urljoin(detail_frame.url, raw_url)
                    url_path = abs_url.split("?")[0]
                    url_filename = unquote(os.path.basename(url_path))

                    if url_filename and "." in url_filename:
                        att_name = url_filename
                    else:
                        text = (await link.inner_text() or "").strip()
                        att_name = text if text and text != "查看" else f"附件_{i+1}"

                    attachments.append({"url": abs_url, "name": att_name})
                    log_debug("附件链接", f"[{i + 1}/{count}] {att_name} <- {abs_url[:120]}")
                except Exception as e:
                    log_error("附件链接提取", e)
                    continue
        except Exception as e:
            log_error("提取附件异常", e)
        return attachments

    @staticmethod
    def _classify_attachment(name: str, url: str) -> str:
        """根据文件名和URL判断附件类型。

        分类:
          - invoice: 发票
          - water_ticket: 水票/水单
          - small_receipt: 小票
          - contract: 合同/协议/立项
          - attachment: 其他通用附件
        """
        combined = (name + " " + url).lower()

        invoice_keywords = ["发票", "invoice", "票据", "增值税", "电子发票",
                           "完税", "完税证", "税收"]
        for kw in invoice_keywords:
            if kw.lower() in combined:
                return "invoice"

        water_keywords = ["水单", "水票", "住宿水", "住宿水单", "酒店水单"]
        for kw in water_keywords:
            if kw.lower() in combined:
                return "water_ticket"

        receipt_keywords = ["小票", "消费清单", "购物小票", "刷卡小票", "结账单"]
        for kw in receipt_keywords:
            if kw.lower() in combined:
                return "small_receipt"

        contract_keywords = ["合同", "协议", "contract", "补充协议", "立项"]
        for kw in contract_keywords:
            if kw.lower() in combined:
                return "contract"

        return "attachment"

    def download_attachments(self, attachments: list, save_dir: str, detail_url: str) -> list:
        """下载一条记录的全部附件，按 URL 与内容指纹跳过重复。

        去重口径（2026-10-29）：
        1. 同一 URL 在一次调用内只下载一次——平台会把同一附件同时挂在
           附件区/发票区，重复下载会产出 name.pdf + name_1.pdf 两份并重复合并
        2. 不同 URL 但字节完全相同（sha256 一致）的附件只保留第一份
        3. 跨记录：同一 URL 命中 run 级缓存（set_download_cache）时不再走网络
        """
        session = requests.Session()
        session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': detail_url,
        })
        downloaded = []
        seen_urls: set[str] = set()
        seen_digests: dict[str, str] = {}

        for att in attachments:
            url = att["url"]
            name = sanitize_filename(att["name"])
            ext = os.path.splitext(url.split('?')[0])[1]
            if not ext:
                ext = '.pdf'
            if not name.lower().endswith(ext.lower()):
                name = name + ext

            if url in seen_urls:
                log_operation("下载附件", f"跳过重复链接: {name}")
                continue
            seen_urls.add(url)

            # 按类型分类到子目录
            att_type = self._classify_attachment(name, url)
            type_subdir = os.path.join(save_dir, att_type)
            os.makedirs(type_subdir, exist_ok=True)

            content = None
            cached = self._url_cache.get(url)
            if cached is not None and cached.exists():
                content = cached.read_bytes()
                log_operation("下载附件", f"复用缓存: {name} ({len(content)} bytes)")
            else:
                try:
                    resp = session.get(url, timeout=config.DOWNLOAD_TIMEOUT_MS // 1000)
                except Exception as e:
                    log_error(f"下载 {name}", e)
                    continue
                if resp.status_code != 200:
                    log_error("下载附件", f"{name} - HTTP {resp.status_code}")
                    continue
                content = resp.content

            # 内容校验：声明为 PDF 的附件必须真的是 PDF——
            # 鉴权失效时服务器会返回登录页 HTML，直接存成 .pdf
            # 会产出"能下载但打不开"的假附件
            if ext.lower() == ".pdf" and not content.startswith(b"%PDF"):
                log_error("下载附件",
                          f"{name} - 内容非PDF(疑似登录页/错误页)，已丢弃")
                continue

            digest = hashlib.sha256(content).hexdigest()
            if digest in seen_digests:
                log_operation(
                    "下载附件",
                    f"跳过重复内容: {name}（与 {seen_digests[digest]} 字节相同）",
                )
                continue
            seen_digests[digest] = name

            if cached is None:
                self._remember_download(url, digest, content, ext)

            filepath = os.path.join(type_subdir, name)
            counter = 1
            while os.path.exists(filepath):
                base, ext2 = os.path.splitext(filepath)
                filepath = f"{base}_{counter}{ext2}"
                counter += 1
            try:
                with Path(filepath).open('wb') as f:
                    f.write(content)
                downloaded.append(filepath)
                log_operation("下载附件", f"OK [{att_type}] {name} ({len(content)} bytes)")
            except Exception as e:
                log_error(f"保存 {name}", e)
        return downloaded

    def _remember_download(self, url: str, digest: str, content: bytes, ext: str) -> None:
        """把下载内容写入 run 级缓存并登记 URL，供后续记录复用。"""
        if not self._cache_dir:
            return
        try:
            cache_path = self._cache_dir / f"{digest[:32]}{ext.lower()}"
            if not cache_path.exists():
                tmp = cache_path.with_name(cache_path.name + ".part")
                with tmp.open("wb") as f:
                    f.write(content)
                os.replace(str(tmp), str(cache_path))
            self._url_cache[url] = cache_path
        except Exception as e:
            log_error("写附件缓存失败", e)

    async def close_detail(self):
        page = await self.get_page()
        for selector in SELECTORS["DIALOG"]["detail_close"]:
            try:
                btn = page.locator(selector).first
                if await btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    await btn.click()
                    # 事件等待：关闭按钮消失即弹窗已关闭（P1-7，替代固定 sleep）
                    try:
                        await btn.wait_for(state="hidden", timeout=config.UI_QUICK_TIMEOUT_MS)
                    except Exception:
                        pass
                    return
            except Exception as e:
                log_error("关闭按钮检查", e)
                continue
        try:
            await page.keyboard.press("Escape")
            await asyncio.sleep(config.UI_RENDER_WAIT)
        except Exception as e:
            log_error("Escape关闭", e)
            pass

    async def process_record(self, record: dict, save_root: str) -> dict:
        document_no = record.get("document_no", "")
        business_source = record.get("business_source", "")
        applicant = record.get("applicant", "")
        payee_name = record.get("payment_object_name", "") or record.get("payee_name", "")
        amount = record.get("applied_payment_amount", "") or record.get("amount", "")
        title = record.get("reimbursement_remark", "") or business_source

        category = get_category_dir(business_source)
        result = {"document_no": document_no, "business_source": business_source,
                  "category": category, "status": "pending", "files": [], "errors": []}

        log_operation("处理记录", f"=== {document_no} ({business_source}) ===")

        # 1. 打开详情页
        detail_info = await self.open_detail(document_no)
        if not detail_info:
            result["errors"].append("打开详情页失败")
            result["status"] = "failed"
            return result

        detail_frame = detail_info["detail_frame"]
        detail_url = detail_info["detail_url"]

        # 1.5 从详情页提取完整标题，重新计算关键字
        full_title = await self.extract_detail_title(detail_frame)
        if full_title:
            title = full_title

        keywords = extract_keywords_from_title(title, applicant)
        # 目录名: 付款单号_发起人_收款人_流程标题关键字
        dir_name = sanitize_filename(f"{document_no}_{applicant}_{payee_name}_{keywords}")
        record_dir = os.path.join(save_root, category, dir_name)
        os.makedirs(record_dir, exist_ok=True)
        result["dir_name"] = dir_name

        # 生成符合规范的文件名前缀: 付款单号_发起人_收款人_流程标题关键字_付款金额
        amt_val = to_float(amount)
        amount_str = f"{amt_val:.2f}元"
        name_prefix = sanitize_filename(
            f"{document_no}_{applicant}_{payee_name}_{business_source}_{amount_str}"
        )

        # 2. 打印报销单审批表
        expense_pdf = os.path.join(record_dir, f"{name_prefix}_报销单审批表.pdf")
        await self.print_approval_history(detail_url, document_no, expense_pdf)
        if os.path.exists(expense_pdf):
            result["files"].append(expense_pdf)

        # 3. 提取并下载附件
        attachments = await self.extract_attachments(detail_frame, document_no)
        if attachments:
            # 同步下载放线程池执行，避免阻塞事件循环（P0-3）
            att_paths = await asyncio.to_thread(
                self.download_attachments, attachments, record_dir, detail_url)
            result["files"].extend(att_paths)

        # 4. 打印申请单审批表（用lookApplayDoc的正确URL）
        #    仅差旅/招待有独立申请单；付款单/合同付款单/合同分摊付款单跳过
        app_pdf = os.path.join(record_dir, f"{name_prefix}_申请单审批表.pdf")
        await self.print_application_approval(detail_frame, document_no, business_source, app_pdf)
        if os.path.exists(app_pdf):
            result["files"].append(app_pdf)

        # 4.5 导出立项流程打印式合同（仅付款单/合同付款单/合同分摊付款单）
        #    通过 common_print_approval_history 或合同链接导出
        if business_source in ("付款单", "合同付款单", "合同分摊付款单"):
            contract_pdf = os.path.join(record_dir, f"{name_prefix}_立项流程打印式合同.pdf")
            await self.print_contract_approval(detail_frame, detail_url, document_no, contract_pdf)
            if os.path.exists(contract_pdf):
                result["files"].append(contract_pdf)

        # 5. 关闭详情页
        await self.close_detail()
        await asyncio.sleep(config.UI_SHORT_WAIT)

        # 6. 去重
        all_files = [f for f in result["files"] if os.path.exists(f)]
        unique_files, dup_files = deduplicate_files(all_files)
        if dup_files:
            log_operation("去重", f"去除 {len(dup_files)} 个重复文件")
            for df in dup_files:
                try:
                    os.remove(df)
                except Exception as e:
                    log_error("删除重复文件", e)
                    pass
            result["files"] = unique_files

        # 7. 合并PDF（排除已有合并PDF）
        ordered_files = []
        if os.path.exists(expense_pdf):
            ordered_files.append(expense_pdf)
        if os.path.exists(app_pdf):
            ordered_files.append(app_pdf)
        for f in unique_files:
            if f in ordered_files:
                continue
            basename = os.path.basename(f)
            if document_no + "_" in basename and basename.endswith(".pdf") and "审批表" not in basename and "申请单" not in basename:
                continue
            ordered_files.append(f)

        if ordered_files:
            final_pdf_name = f"{name_prefix}.pdf"
            final_pdf_path = os.path.join(record_dir, final_pdf_name)
            try:
                ok, _ = _merge_pdfs_util([Path(f) for f in ordered_files], Path(final_pdf_path))
                if ok:
                    result["files"].append(final_pdf_path)
                    result["status"] = "completed"
                    log_operation("合并PDF", f"OK {final_pdf_name} ({len(ordered_files)}个文件)")
                else:
                    result["errors"].append("合并PDF失败")
                    result["status"] = "partial"
            except Exception as e:
                result["errors"].append(f"合并失败: {e}")
                result["status"] = "partial"
        else:
            result["errors"].append("无可合并文件")
            result["status"] = "failed"

        return result

    async def extract_detail_title(self, detail_frame) -> str:
        try:
            title = await detail_frame.evaluate("""() => {
                const el = document.querySelector('input[name="title"]')
                    || document.querySelector('#title');
                return el ? el.value : '';
            }""")
            return title or ""
        except Exception as e:
            log_error("提取详情标题", e)
            return ""


async def run_batch(records, source_name, bm, df, page):
    SAVE_ROOT.mkdir(parents=True, exist_ok=True)
    exporter = BatchExporterV5(bm)
    results = []

    # 断点续跑
    pending = []
    for r in records:
        doc_no = r.get("document_no", "")
        category = get_category_dir(r.get("business_source", ""))
        category_dir = os.path.join(str(SAVE_ROOT), category)
        # 按目录前缀 {doc_no}_ 定位记录目录（不重建完整目录名——
        # 实际保存的目录名含详情页权威标题关键字，与列表标题可能不同，
        # 重建会永不命中导致续跑形同虚设）
        already = False
        if os.path.isdir(category_dir):
            for sub in os.listdir(category_dir):
                if not sub.startswith(f"{doc_no}_"):
                    continue
                sub_dir = os.path.join(category_dir, sub)
                if not os.path.isdir(sub_dir):
                    continue
                for f in os.listdir(sub_dir):
                    if f.endswith(".pdf") and doc_no in f:
                        already = True
                        break
                if already:
                    break
        if not already:
            pending.append(r)
        else:
            results.append({"document_no": doc_no, "status": "completed", "files": [], "errors": []})

    if not pending:
        log_console(f"  {source_name}: 全部已完成，跳过", "批量导出")
        return results

    log_console(f"  {source_name}: 待处理 {len(pending)}/{len(records)} 条", "批量导出")

    await df.reset_filter()
    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
    await df.set_date_range(DATE_START, DATE_END)
    await df.set_business_source(source_name)

    iframe = page.frame(url=lambda url: url and "fin_index" in url)
    if iframe:
        try:
            await iframe.evaluate("""() => {
                const btn = document.querySelector('#paymentFormSearch button#btn_query');
                if (btn) btn.click();
            }""")
        except Exception as e:
            log_error("查询按钮点击", e)
            await df.apply_filter()
        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        try:
            await iframe.evaluate("""() => {
                const table = $('#payment_table');
                if (table.length) table.bootstrapTable('refreshOptions', {pageSize: 500});
            }""")
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        except Exception as e:
            log_error("表格刷新", e)
            pass

    for idx, record in enumerate(pending, 1):
        document_no = record.get("document_no", "")
        print(f"\n  [{idx}/{len(pending)}] {document_no}")
        try:
            result = await exporter.process_record(record, str(SAVE_ROOT))
            results.append(result)
            print(f"    -> {result['status']}")
        except Exception as e:
            log_error(f"导出单条 {document_no}", e)
            results.append({"document_no": document_no, "status": "failed", "errors": [str(e)], "files": []})

    return results


async def main() -> None:
    print("=" * 70)
    print("  批量导出PDF V5 - 全业务来源（差旅/招待/付款单/合同付款/合同分摊）")
    print("=" * 70)

    json_path = find_latest_json()
    with open(json_path, 'r', encoding='utf-8') as f:
        all_records = json.load(f)
    print(f"总记录数: {len(all_records)}")

    # 按业务来源分组——覆盖全部5种类型
    travel_records = [r for r in all_records if "差旅" in r.get("business_source", "")]
    entertain_records = [r for r in all_records if "招待" in r.get("business_source", "")]
    contract_records = [r for r in all_records if r.get("business_source", "") == "合同付款单"]
    contract_alloc_records = [r for r in all_records if r.get("business_source", "") == "合同分摊付款单"]
    payment_records = [r for r in all_records if r.get("business_source", "") == "付款单"]

    bm = BrowserManager(headless=False)
    await bm.start()
    try:
        auth = AuthManager(bm)
        if not await auth.login():
            return
        nav = Navigator(bm)
        if not await nav.navigate_to_target():
            return

        df = DataFilter(bm)
        page = await bm.get_page()

        all_results = []

        # 按业务来源依次处理
        batches = [
            (travel_records, "差旅报销单"),
            (entertain_records, "业务招待报销单"),
            (contract_records, "合同付款单"),
            (contract_alloc_records, "合同分摊付款单"),
            (payment_records, "付款单"),
        ]

        for records, label in batches:
            if records:
                print(f"\n--- {label} ({len(records)} 条) ---")
                all_results.extend(await run_batch(records, label, bm, df, page))

        completed = sum(1 for r in all_results if r["status"] == "completed")
        failed = sum(1 for r in all_results if r["status"] == "failed")

        print(f"\n{'='*70}")
        log_console(f"  完成: {completed}/{len(all_results)} | 失败: {failed}", "批量导出")
        print(f"  输出: {SAVE_ROOT}")

        with Path(SAVE_ROOT / "export_report.json").open('w', encoding='utf-8') as f:
            json.dump(all_results, f, ensure_ascii=False, indent=2)

    finally:
        await bm.close()


if __name__ == "__main__":
    asyncio.run(main())
