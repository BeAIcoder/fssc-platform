"""发票补录单下载模块 - invoice_supplement.py
=============================================

下载「发票补录单」（业务来源编码 AP08）已审批通过单据的审批表单+附件，
并复用统一内核合并为单个 PDF。

与付款池下载（download_payments.py）的差异（2026-09-15 探索结论，见
dev/explore_invoice_e2e.py 实测报告）：
  - 列表入口不是付款池会计，而是独立菜单：发票补录 → 发票补录单查询
    （iframe URL 特征: page/ap/invoice_payment_query_detail）
  - "已审批通过" = 行数据 status == "APPROVED"（单据状态下拉含
    待提交/审批中/已驳回/审批通过/已作废）
  - 详情打开: 查询页全局 JS viewDocDetail("AP08", paymentRequestId)
    （详情 iframe URL 特征: page/ap/invoice_peyment_detail——peyment 为平台拼写）
  - 无申请单（applyId 为空）→ 无申请单审批表环节；无立项合同环节
  - 审批表打印/附件下载/合并与付款池完全通用（BatchExporterV5 内核）

行数据关键字段（bootstrapTable #mainTable getData）:
  paymentRequestId / documentNum / title / status("APPROVED") /
  amount(发票总金额) / postFlag("Y"=已过账) / paymentType("INVOICE")

单据编号形如 90000AP0826090300003（公司代码前缀），据此映射项目分组。
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

import config
from batch_export_v5 import BatchExporterV5
from browser_manager import BrowserManager
from download_payments import (
    PaymentDownloader,
    build_final_dirname,
    deduplicate_by_content,
    find_existing_pdf,
    resolve_project,
)
from utils.ledger_utils import to_float, resolve_under
from utils.pdf_utils import merge_pdfs as _merge_pdfs_util
from logger import log_console, log_error, log_debug

# 单据状态（英文枚举 → 中文）
STATUS_APPROVED = "APPROVED"
STATUS_CN = {
    "DRAFT": "待提交",
    "APPROVING": "审批中",
    "REJECTED": "已驳回",
    "APPROVED": "审批通过",
    "VOIDED": "已作废",
}

# 业务来源编码（单据编号中段），用于推导 viewDocDetail 的 documentType 参数
_SOURCE_CODES = ("AP08", "AP01", "AP06", "AP09", "AP02", "AP03", "AP07",
                 "TE02", "TE03", "TE04", "TE06", "SA01", "SA02")

# 查询页 / 详情页 iframe URL 特征
QUERY_FRAME_MARK = "invoice_payment_query_detail"
DETAIL_FRAME_MARK = "invoice_peyment_detail"  # 平台拼写如此

BUSINESS_SOURCE = "发票补录单"


def extract_company_code(document_num: str) -> str:
    """从单据编号提取公司代码（前缀数字段，如 90000AP08... → 90000）。"""
    m = re.match(r"^(\d{3,6})", str(document_num or "").strip())
    return m.group(1) if m else ""


def row_source_code(document_num: str) -> str:
    """从单据编号推导业务来源编码（viewDocDetail 的 documentType 参数）。"""
    num = str(document_num or "")
    for code in _SOURCE_CODES:
        if code in num:
            return code
    return ""


_DATE_VALUE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def find_date_field(row: dict) -> str:
    """探测行数据中的制单日期字段名（值形如 2026-08-07 的首个字符串字段）。

    行数据字段名随平台版本可能变化（createTime/makeDate 等），
    按值形态自适应识别，比硬编码字段名稳。

    Args:
        row: bootstrapTable 行数据。

    Returns:
        字段名；未找到返回 ""。
    """
    for k, v in row.items():
        if isinstance(v, str) and _DATE_VALUE_RE.match(v.strip()):
            return k
    return ""


def row_make_date(row: dict) -> str:
    """提取行数据的制单日期（YYYY-MM-DD）；无法识别返回空串。"""
    field = find_date_field(row)
    if not field:
        return ""
    return str(row.get(field, "")).strip()[:10]


_PROJECT_NAMES = config.PROJECT_NAMES


def project_from_cost_center(cost_center: str) -> str:
    """从归属成本中心名称提取项目名。

    成本中心形如「金湾项目-人力资源部」「茶溪项目-工程物业部」，
    项目名为其前缀；无匹配时返回空串（回退公司代码映射）。

    Args:
        cost_center: 归属成本中心名称（行数据 costCenterName）。

    Returns:
        项目名；无法识别返回空串。
    """
    text = str(cost_center or "").strip()
    if not text:
        return ""
    for name in _PROJECT_NAMES:
        if text.startswith(name):
            return name
    # 成本中心写法多样（「茶溪项目-xx」「茶溪-xx」等），用项目关键词兜底
    for name, keywords in config.PROJECT_KEYWORDS:
        if any(kw in text for kw in keywords):
            return name
    return ""


def row_to_record(row: dict, target_codes: set[str] | None = None) -> dict | None:
    """将查询页行数据映射为下载记录。

    项目归属优先取行数据 costCenterName（归属成本中心）的项目前缀，
    解析不到再按单据编号公司代码映射——补录单多由示例商业本体（90000）
    统一发起，直接按公司代码会把全部补录单归到「示例综合项目」，
    与实际归属（茶溪/金湾等）不符。

    Args:
        row: bootstrapTable 行数据（paymentRequestId/documentNum/title/...）。
        target_codes: 项目白名单；None 时不限项目（账号权限自然边界）。

    Returns:
        记录字典；不属于目标项目时返回 None。
    """
    doc_no = str(row.get("documentNum") or "").strip()
    if not doc_no:
        return None
    code = extract_company_code(doc_no)
    # 项目归属：成本中心前缀优先，公司代码兜底
    fallback = resolve_project(code, target_codes)
    from_cost_center = project_from_cost_center(row.get("costCenterName"))
    if target_codes is None:
        project = from_cost_center or fallback
    else:
        # 白名单模式：成本中心归属或公司代码命中其一即保留
        allowed = {resolve_project(c, target_codes) for c in target_codes if c}
        if from_cost_center and from_cost_center in allowed:
            project = from_cost_center
        elif fallback and fallback in allowed:
            project = fallback
        else:
            return None

    make_date = row_make_date(row)

    return {
        "document_no": doc_no,
        "project_name": project or code,
        "business_source": BUSINESS_SOURCE,
        "title": str(row.get("title") or "").strip(),
        "amount": to_float(row.get("amount")),
        "payee": str(row.get("payeeName") or row.get("vendorName") or "").strip(),
        "payment_request_id": row.get("paymentRequestId"),
        "status": str(row.get("status") or "").strip(),
        "post_flag": str(row.get("postFlag") or "").strip(),
        "make_date": make_date,
        # 回单匹配字段：发票补录单无汇出账户信息；制单日期作为参考日期
        "outgoing_account_name": "",
        "outgoing_bank_account": "",
        "actual_pay_date": make_date,
    }


class InvoiceSupplementDownloader:
    """发票补录单（已审批通过）审批表+附件 下载合并器。"""

    def __init__(
        self,
        bm: BrowserManager,
        output_dir: Path | None = None,
        target_codes: set[str] | None = None,
        log_callback=None,
        stop_event=None,
    ) -> None:
        self._bm = bm
        self._exporter = BatchExporterV5(bm)
        self.out_root: Path = (output_dir or config.OUTPUT_DIR) / "download_payments"
        self.tmp_root: Path = (output_dir or config.OUTPUT_DIR) / "payments_tmp"
        self.target_codes = target_codes
        self.log_callback = log_callback
        self.stop_event = stop_event

    def _log(self, msg: str) -> None:
        if self.log_callback:
            try:
                self.log_callback(msg)
            except Exception as e:
                log_error("日志回调异常", e)
        else:
            log_console(msg, "发票补录")

    def _should_stop(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    # ── 查询页导航 ──

    async def _wait_frame(self, mark: str, timeout_s: int = 30):
        """等待 URL 含 mark 的 frame 出现。"""
        for _ in range(timeout_s // 2):
            await asyncio.sleep(2)
            page = await self._bm.get_page()
            for f in page.frames:
                if mark in (f.url or ""):
                    return f
        return None

    @staticmethod
    def _dismiss_dialogs(page) -> None:
        """注册 dialog 自动 dismiss。

        查询页/详情弹窗在异常状态下可能弹 confirm/alert（如 layer 嵌套），
        无人处理会让 page.evaluate 无限挂起——统一自动关闭。
        """
        try:
            page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
        except Exception as e:
            log_error("注册dialog处理", e)

    async def _ensure_detail_closed(self) -> None:
        """强制关闭详情弹窗 + 移除残留详情 iframe + 切回列表页签。

        仅 layer.closeAll() 会把详情 iframe 元素残留 DOM，frames 只增不减，
        累积后污染后续来源筛选表单渲染（与 download_payments 同问题）。
        另：平台详情可能开成页签（Bootstrap nav-link），详情页签 active 时
        列表页签退到后台、其按钮全部 hidden，须显式点回列表页签。
        """
        page = await self._bm.get_page()
        # 先切回列表页签（详情页签残留会让列表按钮全部 hidden）
        try:
            await page.evaluate(
                """() => {
                    const links = Array.from(
                        document.querySelectorAll('.nav-link, [role=tab]'));
                    const list = links.find(
                        x => (x.innerText || '').includes('发票补录单查询'));
                    if (list && !list.classList.contains('active')) { list.click(); }
                }"""
            )
        except Exception as e:
            log_error("切回列表页签", e)
        try:
            await page.evaluate(
                """() => {
                    if (typeof layer !== 'undefined' && layer.closeAll) {
                        layer.closeAll();
                    }
                    if (typeof $ !== 'undefined') {
                        $('.layui-layer, .modal-dialog, .el-dialog, .ant-modal').each(
                            function(){ $(this).hide(); $(this).remove(); });
                        $('.layui-layer-shade, .modal-backdrop').each(
                            function(){ $(this).hide(); $(this).remove(); });
                    }
                    const detailMarks = ['/detail/', 'toDetails', '/salary/payment/',
                                         '/contract/sharePay/', 'invoice_peyment'];
                    document.querySelectorAll('iframe').forEach(f => {
                        const src = f.src || f.getAttribute('src') || '';
                        if (detailMarks.some(m => src.includes(m))) { f.remove(); }
                    });
                }"""
            )
        except Exception as e:
            log_error("JS强制关闭弹窗", e)
        await asyncio.sleep(config.UI_RENDER_WAIT)
        try:
            await page.keyboard.press("Escape")
        except Exception as e:
            log_error("Escape关闭", e)
        await asyncio.sleep(config.UI_RENDER_WAIT)

    async def open_query_page(self):
        """从侧栏菜单进入 发票补录 → 发票补录单查询，返回查询 frame。"""
        page = await self._bm.get_page()

        clicked = False
        for sel in ['text="发票补录"', 'a:has-text("发票补录")']:
            try:
                loc = page.locator(sel).first
                if await loc.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    await loc.click()
                    clicked = True
                    break
            except Exception:
                continue
        if not clicked:
            log_error("发票补录导航", "未找到「发票补录」菜单")
            return None
        await asyncio.sleep(config.UI_RENDER_WAIT)

        await page.locator('a:has-text("发票补录单查询")').first.click()
        qframe = await self._wait_frame(QUERY_FRAME_MARK)
        if qframe is None:
            log_error("发票补录导航", "查询页 frame 未出现")
        return qframe

    async def filter_approved(self, qframe, date_start: str | None = None,
                              date_end: str | None = None) -> bool:
        """在查询页设置 单据状态=审批通过 + 制单日期范围 并执行查询。

        查询页筛选字段（2026-09-20 实测）：`applyDate_begin` / `applyDate_end`
        （placeholder「制单日期从/至」）。日期范围与付款审批单下载日期一致
        （用户口径：不是每次都全量下载，按可选时间范围增量下载）。
        """
        try:
            await qframe.select_option('select[name="status"]', label=STATUS_CN[STATUS_APPROVED])
        except Exception as e:
            log_error("状态筛选", e)
            return False

        # 制单日期范围（服务端筛选，减少全量拉取）
        if date_start or date_end:
            try:
                await qframe.fill('input[name="applyDate_begin"]',
                                  date_start or "")
                await qframe.fill('input[name="applyDate_end"]',
                                  date_end or "")
                log_console(f"  发票补录单 时间范围: {date_start or '不限'} ~ {date_end or '不限'}",
                            "发票补录")
            except Exception as e:
                log_error("设置时间范围", e)
                # 服务端筛选失败时保留本地过滤兜底（run 内）

        # 点查询按钮
        try:
            await qframe.evaluate(
                """() => {
                    const btns = [...document.querySelectorAll('button, a, input')]
                        .filter(b => (b.innerText || b.value || '').trim() === '查询');
                    if (btns.length) { btns[0].click(); return true; }
                    return false;
                }"""
            )
        except Exception as e:
            log_error("执行查询", e)
            return False
        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        return True

    async def collect_rows(self, qframe) -> list[dict]:
        """收集全部页的行数据（bootstrapTable getData + 翻页）。"""
        rows: list[dict] = []
        seen: set[str] = set()
        for _page in range(50):  # 硬上限防死循环
            data = await qframe.evaluate(
                """() => {
                    const el = $('#mainTable');
                    if (!el.length || typeof el.bootstrapTable !== 'function') return null;
                    const d = el.bootstrapTable('getData') || [];
                    return JSON.parse(JSON.stringify(d));
                }"""
            )
            if data is None:
                break
            new_count = 0
            for r in data:
                num = str(r.get("documentNum") or "")
                if num and num not in seen:
                    seen.add(num)
                    rows.append(r)
                    new_count += 1
            self._log(f"  第{_page + 1}页: {len(data)} 行，新增 {new_count}")
            if new_count == 0:
                break
            # 翻页：bootstrapTable nextPage
            has_next = await qframe.evaluate(
                """() => {
                    const el = $('#mainTable');
                    if (!el.length) return false;
                    const o = el.bootstrapTable('getOptions') || {};
                    return (o.pageNumber || 1) < (o.totalPages || 1);
                }"""
            )
            if not has_next:
                break
            await qframe.evaluate("() => $('#mainTable').bootstrapTable('nextPage')")
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        return rows

    # ── 详情打开 ──

    async def open_detail(self, qframe, record: dict):
        """viewDocDetail 打开详情并等待详情 frame。"""
        src_code = row_source_code(record["document_no"]) or "AP08"
        req_id = record.get("payment_request_id")
        if req_id is None:
            log_error("打开详情", f"{record['document_no']} 缺 paymentRequestId")
            return None
        pre = {f.url for f in (await self._bm.get_page()).frames}
        try:
            # evaluate 无内置超时：页面若弹 dialog（无人处理）会无限挂起，
            # 这里用 wait_for 兜底超时（dialog 已在 run() 注册自动 dismiss，双保险）
            await asyncio.wait_for(
                qframe.evaluate("([t, i]) => viewDocDetail(t, i)", [src_code, int(req_id)]),
                timeout=30,
            )
        except asyncio.TimeoutError:
            log_error(f"viewDocDetail超时 ({record['document_no']})", "30s 无响应")
            return None
        except Exception as e:
            log_error(f"viewDocDetail失败 ({record['document_no']})", e)
            return None

        detail = None
        for _ in range(10):
            await asyncio.sleep(2)
            page = await self._bm.get_page()
            for f in page.frames:
                u = f.url or ""
                if DETAIL_FRAME_MARK in u and u not in pre:
                    detail = f
                    break
            if detail:
                break
        if detail is None:
            # 同 URL 详情（弹窗复用 frame）兜底：按特征匹配，但必须校验
            # frame 内容确实属于当前单据，否则可能是上一条记录的残留详情
            # （若直接用残留 frame，会把 A 的附件合进 B 的 PDF —— 张冠李戴）
            page = await self._bm.get_page()
            for f in page.frames:
                if DETAIL_FRAME_MARK in (f.url or ""):
                    try:
                        body = await asyncio.wait_for(f.text_content("body"), timeout=5)
                    except Exception as e:
                        log_error(f"兜底 frame 内容校验失败 ({record['document_no']})", e)
                        body = ""
                    if body and record["document_no"] in body:
                        detail = f
                    break
        if detail is None:
            log_error(f"详情页未打开 ({record['document_no']})",
                      "无新 frame 且兜底校验未通过，判失败跳过（宁缺勿错）")
        if detail is not None:
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        log_debug("发票补录详情打开",
                  f"doc={record['document_no']}, viewDocDetail({src_code}, {req_id}), "
                  f"frame={'命中' if detail else '未找到'}, "
                  f"url={(detail.url if detail else '')[:120]}")
        return detail

    # ── 单条处理 ──

    async def process_one(self, qframe, record: dict, index: int, total: int) -> dict:
        """下载单条：详情页审批表 + 附件 → 去重 → 合并 PDF。"""
        doc_no = record["document_no"]
        project = record["project_name"]
        amount = float(record.get("amount") or 0.0)
        title_hint = record.get("title") or BUSINESS_SOURCE

        result = {
            "document_no": doc_no,
            "project": project,
            "business_source": BUSINESS_SOURCE,
            "status": "failed",
            "title": "",
            "output_pdf": "",
            "errors": [],
            "amount": amount,
            "payee": record.get("payee", ""),
            "outgoing_account_name": "",
            "outgoing_bank_account": "",
            "actual_pay_date": "",
        }

        self._log(f"[{index}/{total}] {doc_no} | {project} | {amount:.2f}元")

        # 单条记录中间目录（doc_no 为服务端数据，resolve_under 防路径穿越）
        try:
            rec_tmp = resolve_under(self.tmp_root, doc_no)
        except ValueError as e:
            result["errors"].append(f"非法单据编号: {e}")
            return result
        rec_tmp.mkdir(parents=True, exist_ok=True)

        try:
            detail = await self.open_detail(qframe, record)
            if detail is None:
                result["errors"].append("打开详情页失败")
                return result

            title = await self._exporter.extract_detail_title(detail)
            if not title:
                title = title_hint
            result["title"] = title

            name_prefix = f"{doc_no}_{BUSINESS_SOURCE}_{amount:.2f}元"
            files: list[Path] = []

            # 审批表（通用 workFlow 审批打印，发票补录单无独立申请单）
            approval_pdf = rec_tmp / f"{name_prefix}_审批表.pdf"
            ok_print = await self._exporter.print_approval_history(
                detail.url, doc_no, str(approval_pdf)
            )
            if ok_print and approval_pdf.exists():
                files.append(approval_pdf)

            # 附件（发票 PDF 等）
            atts = await self._exporter.extract_attachments(detail, doc_no)
            if atts:
                # 同步下载放线程池执行，避免阻塞事件循环（P0-3）
                paths = await asyncio.to_thread(
                    self._exporter.download_attachments, atts, str(rec_tmp), detail.url)
                files.extend(Path(p) for p in (paths or []))

            # 关闭详情弹窗（close_detail 点关闭按钮，再 JS 强制清层防止残留
            # 遮挡后续 viewDocDetail——实测残留会导致下一条挂起）
            try:
                await self._exporter.close_detail()
            except Exception as e:
                log_error("关闭详情页", e)
            await self._ensure_detail_closed()

            if not files:
                result["errors"].append("无任何文件可合并")
                return result

            files = deduplicate_by_content(files)
            if not files:
                result["errors"].append("去重后无文件可合并")
                return result

            final_dir = self.out_root / build_final_dirname(project, title)
            final_dir.mkdir(parents=True, exist_ok=True)
            # 发票补录单无收款人字段，文件名用标题片段替代（避免空段双下划线）
            from utils.ledger_utils import safe_filename
            title_short = safe_filename(title, max_len=30)
            final_pdf = final_dir / (
                f"{safe_filename(doc_no, 40)}_{safe_filename(BUSINESS_SOURCE, 20)}"
                f"_{title_short}_{amount:.2f}元.pdf"
            )

            # 原子写入：先合并到 .part 临时文件，成功后再改名，
            # 避免中途崩溃留下半截 PDF 被断点续跑误判"已完成"
            tmp_pdf = final_pdf.with_name(final_pdf.name + ".part")
            skipped_files: list[Path] = []
            ok, pages = _merge_pdfs_util(files, tmp_pdf, skipped=skipped_files)
            if ok:
                os.replace(str(tmp_pdf), str(final_pdf))
                # 未能并入 PDF 的附件（zip/xlsx/转换失败的 Word）另存，
                # 否则随中间目录清理丢失（补录单常见「结算资料.zip」）
                kept = PaymentDownloader._preserve_unmergeable(
                    files, final_dir, force=skipped_files)
                if kept:
                    self._log(f"    另存未合并附件 {len(kept)} 个")
                result["status"] = "completed"
                result["output_pdf"] = str(final_pdf)
                result["pages"] = pages
                self._log(f"    → {pages}页 ✅ {final_pdf.name}")
            else:
                kept = PaymentDownloader._preserve_unmergeable(
                    files, final_dir, force=files)
                note = f"（附件已另存 {len(kept)} 个）" if kept else ""
                result["errors"].append(f"合并 PDF 失败{note}")
                try:
                    if tmp_pdf.exists():
                        tmp_pdf.unlink()
                except OSError:
                    pass
        except Exception as e:
            log_error(f"处理发票补录单 {doc_no}", e)
            result["errors"].append(str(e))
        finally:
            try:
                import shutil
                tmp_resolved = self.tmp_root.resolve()
                rec_resolved = rec_tmp.resolve()
                if rec_tmp.exists() and tmp_resolved in rec_resolved.parents:
                    shutil.rmtree(rec_tmp, ignore_errors=True)
            except Exception as e:
                log_error("清理中间目录", e)

        return result

    # ── 主流程 ──

    async def run(self, limit: int | None = None,
                  date_start: str | None = None,
                  date_end: str | None = None) -> list[dict]:
        """主流程：查询页 → 审批通过筛选 → 收集 → 逐条下载合并。

        Args:
            limit: 最多处理的记录数（测试/灰度用）；None 不限。
            date_start: 制单日期范围起（YYYY-MM-DD）；None 不限。
                发票补录单无实际支付日期，GUI 的日期范围按制单日期口径生效。
            date_end: 制单日期范围止（YYYY-MM-DD）；None 不限。
        """
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.out_root.mkdir(parents=True, exist_ok=True)

        # dialog 自动 dismiss（防 evaluate 无限挂起）
        try:
            page = await self._bm.get_page()
            self._dismiss_dialogs(page)
        except Exception as e:
            log_error("dialog处理注册失败", e)

        qframe = await self.open_query_page()
        if qframe is None:
            return []
        if not await self.filter_approved(qframe, date_start=date_start,
                                          date_end=date_end):
            return []

        rows = await self.collect_rows(qframe)
        self._log(f"审批通过共 {len(rows)} 条（不限项目提取，按项目白名单过滤）")

        # 制单日期范围过滤（发票补录单口径：GUI/CLI 的日期范围按制单日期生效）
        if date_start or date_end:
            kept = []
            for row in rows:
                d = row_make_date(row)
                if d and date_start and d < date_start:
                    continue
                if d and date_end and d > date_end:
                    continue
                kept.append(row)  # 日期无法识别的行保守保留
            self._log(f"  制单日期 {date_start or '不限'} ~ {date_end or '不限'}: "
                      f"{len(rows)} → {len(kept)} 条")
            rows = kept

        results = []
        records = []
        for row in rows:
            if str(row.get("status") or "") != STATUS_APPROVED:
                continue  # 双保险：只处理审批通过
            rec = row_to_record(row, self.target_codes)
            if rec is not None:
                records.append(rec)

        skipped = len(rows) - len(records)
        if skipped:
            self._log(f"  非审批通过或非目标项目跳过 {skipped} 条")

        total = len(records)
        if limit is not None and total > limit:
            self._log(f"  测试限制: 仅处理前 {limit} 条（共 {total} 条）")
            records = records[:limit]
            total = limit
        for i, rec in enumerate(records, 1):
            if self._should_stop():
                self._log("收到停止请求，中断发票补录单下载")
                break

            doc_no = rec["document_no"]
            # 断点续跑：全 output 递归查找已生成且完好的最终 PDF
            # （跳过条件与保存目录脱钩，权威标题可能与列表标题不同；
            #   并校验页数>0，防半截文件误判已完成）
            existing = find_existing_pdf(self.out_root, doc_no)
            if existing is not None:
                self._log(f"[{i}/{total}] {doc_no} 已存在，跳过")
                results.append({
                    "document_no": doc_no, "project": rec["project_name"],
                    "business_source": BUSINESS_SOURCE, "status": "skipped",
                    "title": rec.get("title", ""), "output_pdf": str(existing),
                    "errors": [],
                    "amount": rec.get("amount", 0.0), "payee": rec.get("payee", ""),
                    "outgoing_account_name": "", "outgoing_bank_account": "",
                    "actual_pay_date": "",
                })
                continue

            try:
                r = await self.process_one(qframe, rec, i, total)
            except Exception as e:
                log_error(f"发票补录单 {doc_no} 处理异常", e)
                r = {
                    "document_no": doc_no, "project": rec["project_name"],
                    "business_source": BUSINESS_SOURCE, "status": "failed",
                    "title": "", "output_pdf": "", "errors": [str(e)],
                    "amount": rec.get("amount", 0.0), "payee": rec.get("payee", ""),
                    "outgoing_account_name": "", "outgoing_bank_account": "",
                    "actual_pay_date": "",
                }
            results.append(r)

        return results
