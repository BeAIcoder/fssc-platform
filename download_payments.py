#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
付款单 + 审批附件下载脚本（按 项目-标题 组织，不含银行回单）

从 FSSC 付款池会计页面下载指定项目（默认 4 个云南项目）自指定日期起的
全部业务来源（差旅报销单、业务招待报销单、合同付款单、合同分摊付款单、付款单）
付款记录，复用现有自动化内核：

发票补录单（AP08，v3.7 新增）：不在付款池会计列表，走独立菜单
「发票补录 → 发票补录单查询」，筛单据状态=审批通过，下载审批表+附件
并合并（见 invoice_supplement.py）。

- 复用 batch_export_v5.BatchExporterV5 的逐记录下载逻辑
  （报销单审批表 + 附件/发票 + 申请单审批表(差旅/招待) + 立项流程合同(付款单类)）
- 权威标题取自详情页 input[name="title"]（batch_export_v5.extract_detail_title）
- 每条记录合并为一个 PDF，输出组织为：
    output/download_payments/{项目}/{标题}/{单据编号}_{业务来源}_{收款人}_{金额}元.pdf
- 不参与 BIP 凭证 / 银行回单阶段 → 输出天然不含银行回单

用法:
    python download_payments.py                      # 默认 2026-07-01 起，4 个项目
    python download_payments.py --date-start 2026-07-01
    python download_payments.py --date-end 2026-07-31
    python download_payments.py --headless           # 无头模式
"""

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from browser_manager import BrowserManager
from auth import AuthManager
from navigator import Navigator
from filter import DataFilter
from batch_export_v5 import BatchExporterV5
import config
from config import OUTPUT_DIR, ensure_directories
from logger import log_error, log_console, log_debug
from utils.ledger_utils import to_float, safe_filename, resolve_under
from utils.pdf_utils import merge_pdfs as _merge_pdfs_util, open_pdf

# ── 常量 ──

# 本项目关注的项目（公司代码 → 项目名），单一数据源：config（业务档案）
TARGET_COMPANY_CODES = set(config.COMPANY_CODE_MAP)
TARGET_PROJECTS = set(config.COMPANY_CODE_MAP.values())

# 全部 8 种业务来源（含发票补录单——走独立查询页链路 invoice_supplement.py）
TARGET_SOURCES = [
    "差旅报销单",
    "业务招待报销单",
    "合同付款单",
    "合同分摊付款单",
    "付款单",
    "薪酬付款单",
    "资金划拨单",
    "发票补录单",
]

DEFAULT_DATE_START = "2026-07-01"
DEFAULT_DATE_END = ""

# 中间下载目录（每条记录一个子目录）
TMP_ROOT = OUTPUT_DIR / "payments_tmp"
# 最终输出目录
OUT_ROOT = OUTPUT_DIR / "download_payments"

# 下载报告
REPORT_FILE = OUT_ROOT / "下载报告.json"


# ── 纯逻辑（可测试） ──

def company_code_from_doc_no(document_no: str) -> str:
    """从单据编号提取前 5 位公司代码（FSSC 编号形如 12345AP06...）。"""
    m = re.match(r"\s*(\d{5})", str(document_no or ""))
    return m.group(1) if m else ""


def resolve_project(
    company_code: str,
    target_codes: set[str] | None = None,
    document_no: str | None = None,
) -> str:
    """根据公司代码返回项目名。

    优先用 config.COMPANY_CODE_MAP 映射，映射不到且不在目标白名单时返回空串。
    合同分摊付款单等来源的「公司代码」列可能为空，此时用单据编号前 5 位兜底
    （实测 2026-11-16 该来源 9 条全被丢弃，10 月批次一条未下载）。

    Args:
        company_code: 公司代码。
        target_codes: 目标公司代码集合；为 None 时用 TARGET_COMPANY_CODES。
        document_no: 单据编号，公司代码为空/未映射时用于兜底。

    Returns:
        项目名；不在目标项目内返回 ""。
    """
    codes = target_codes if target_codes is not None else TARGET_COMPANY_CODES
    raw_code = str(company_code or "").strip()
    prefix_code = company_code_from_doc_no(document_no or "")
    candidates = [raw_code] if raw_code else []
    if prefix_code and prefix_code != raw_code:
        candidates.append(prefix_code)

    for code in candidates:
        name = config.COMPANY_CODE_MAP.get(code, "")
        if target_codes is not None:
            # GUI 显式指定项目白名单：仅按该集合过滤（含未映射但属于集合的代码）
            if code in target_codes:
                return name if name else code
            continue

        # 默认行为：4 个目标项目
        if name in TARGET_PROJECTS:
            return name
        # 兼容未映射但属于目标项目的代码
        if code in codes:
            return config.COMPANY_CODE_MAP.get(code, code)
    return ""


def filter_records_by_project(records: list[dict], target_codes: set[str] | None = None) -> list[dict]:
    """只保留目标项目的记录，并注入项目名到每条记录。

    Args:
        records: 提取的原始记录列表（含 company_code 字段）。
        target_codes: 目标公司代码集合；为 None 时用 TARGET_COMPANY_CODES。

    Returns:
        目标项目记录列表（每条带 project_name 字段）。
    """
    codes = target_codes if target_codes is not None else TARGET_COMPANY_CODES
    kept = []
    dropped_by_code: dict[str, int] = {}
    for rec in records:
        doc_no = str(rec.get("document_no", "") or "").strip()
        code = str(rec.get("company_code", "") or "").strip()
        project = resolve_project(code, codes, document_no=doc_no)
        if not project:
            key = code or company_code_from_doc_no(doc_no) or "空"
            dropped_by_code[key] = dropped_by_code.get(key, 0) + 1
            log_debug(
                "项目过滤剔除",
                f"{doc_no}: 公司代码={code or '空'}, 单据编号前缀="
                f"{company_code_from_doc_no(doc_no) or '无'}",
            )
            continue
        rec["project_name"] = project
        kept.append(rec)
    if dropped_by_code:
        detail = ", ".join(f"{k}×{v}" for k, v in sorted(dropped_by_code.items()))
        log_console(f"  项目过滤剔除 {sum(dropped_by_code.values())} 条（{detail}）",
                    "项目过滤")
    return kept


def title_group_dir(title: str) -> str:
    """将详情页标题转为安全的目录名。

    Args:
        title: 详情页标题（input[name="title"]）或回退值。

    Returns:
        清理后的标题目录名；空标题回退为 "无标题"。
    """
    t = str(title or "").strip()
    if not t:
        return "无标题"
    return safe_filename(t, max_len=120)


def build_final_dirname(project: str, title: str) -> str:
    """构建最终输出子目录路径：{项目}/{标题}。

    Args:
        project: 项目名。
        title: 详情页标题。

    Returns:
        safe_filename 处理后的 项目/标题 相对路径。
    """
    return f"{safe_filename(project, 20)}/{title_group_dir(title)}"


def build_output_name(record: dict, amount: float) -> str:
    """构建最终合并 PDF 文件名。

    样本格式: {单据编号}_{业务来源}_{收款人}_{金额}元.pdf

    Args:
        record: 记录字典。
        amount: 付款金额。

    Returns:
        合并后的输出文件名。
    """
    doc_no = safe_filename(str(record.get("document_no", "")), 40)
    source = safe_filename(str(record.get("business_source", "")), 20)
    payee = safe_filename(str(record.get("payment_object_name", "")
                             or record.get("收款人", "")), 30)
    amount_str = f"{amount:.2f}元"
    return f"{doc_no}_{source}_{payee}_{amount_str}.pdf"


def find_existing_pdf(out_root: Path, doc_no: str) -> Path | None:
    """递归查找某单据已生成的最终 PDF（断点续跑用）。

    跳过条件与保存目录脱钩：权威标题取自详情页，可能与列表标题不同，
    按 项目/标题 目录推断会永不命中，故直接全 output 递归按文件名前缀
    查找；并校验 PDF 可打开且页数>0，防止上次崩溃留下的半截文件被
    误判"已完成"而跳过。

    Args:
        out_root: 输出根目录。
        doc_no: 单据编号。

    Returns:
        有效的已存在 PDF 路径；未找到或均损坏返回 None。
    """
    if not doc_no:
        return None
    prefix = safe_filename(doc_no, 40) + "_"
    if not out_root.exists():
        return None
    for f in sorted(out_root.rglob(f"{prefix}*.pdf")):
        # 排除回单匹配/合并等衍生产物目录
        if any(seg in ("回单匹配", "已匹配", "已合并") for seg in f.parts):
            continue
        try:
            with open_pdf(f) as d:
                if d.page_count > 0:
                    return f
        except Exception:
            continue  # 损坏文件不视为已完成，交由重下覆盖
    return None


def deduplicate_by_content(files: list[Path]) -> list[Path]:
    """按 PDF 页指纹序列去重，保留每个重复序列的第一个文件。

    付款单类记录会同时打印「报销单审批表」与「立项流程打印式合同」，
    两者经 common_print_approval_history 用同一 URL 打印、页面内容完全相同，
    但打印时间不同会导致文件字节（MD5）不同，故需按页指纹而非文件字节去重，
    否则会在合并 PDF 中首尾重复（审批流程前后都有）。

    Args:
        files: 待合并文件列表（顺序有意义，保留每个重复序列首次出现）。

    Returns:
        去重后的文件列表（保持相对顺序）。
    """
    seen: set[str] = set()
    unique: list[Path] = []
    for f in files:
        seq = _page_fingerprint_sequence(f)
        if not seq:
            # 无法解析（损坏/非PDF）的文件保留，交由 merge_pdfs 处理
            unique.append(f)
            continue
        if seq in seen:
            log_console(f"  去重相同内容文件: {f.name}", "下载")
            continue
        seen.add(seq)
        unique.append(f)
    return unique


_WATERMARK_RE = re.compile(
    r"扫描全能王|CS扫描王|CamScanner|扫描件|扫描仪|全能扫描", re.IGNORECASE)


def _page_fingerprint_sequence(pdf: Path) -> str | None:
    """计算 PDF 逐页内容指纹序列，用于跨文件内容去重。

    每页按内容形态取指纹：
    - 有文本层：清掉整行水印词后文本的 SHA-256
    - 无文本层但含内嵌图片（扫描件）：72dpi 灰度渲染像素的 SHA-256
    - 纯空白页 / 纯文本水印页：跳过，不参与指纹

    扫描件参与指纹（2026-10-29）：此前只对文本页取指纹，纯扫描附件
    （无文本层）一律跳过，同一附件被平台重复列出或重复下载时无法识别，
    会整份重复并入同一 PDF。改为对含图片的页做像素指纹后，重复扫描件
    按页序比对即可精确判重；像素指纹取整页渲染结果，不受 PDF 生成时间、
    压缩参数影响。

    纯文本水印页仍按原口径跳过：水印页长相相同，无法区分不同扫描件的
    水印页，宁重复不丢失（与 v3.6.1 口径一致）。

    Args:
        pdf: PDF 文件路径。

    Returns:
        逐页指纹拼接串（低信息量页被跳过）；无法解析返回 None。
    """
    import hashlib

    try:
        import fitz
        doc = fitz.open(str(pdf))
        try:
            hashes = []
            for i in range(doc.page_count):
                page = doc[i]
                text = page.get_text().strip()
                if text:
                    # 按行去水印：含水印词的整行删除（水印行如「扫描全能王 创建」）
                    cleaned = "\n".join(
                        ln for ln in text.splitlines()
                        if not _WATERMARK_RE.search(ln)
                    ).strip()
                    if cleaned:
                        hashes.append(
                            "T" + hashlib.sha256(cleaned.encode("utf-8", "ignore")).hexdigest()
                        )
                        continue

                # 无实质文本：仅扫描件（含内嵌图片）参与像素指纹
                if not page.get_images(full=True):
                    continue

                pix = page.get_pixmap(dpi=72, colorspace=fitz.csGRAY, alpha=False)
                data = pix.samples
                if not data or max(data) - min(data) < 8:
                    continue  # 空白页（白纸/纯色）不参与指纹
                labeled = f"{pix.width}x{pix.height}|".encode("ascii") + data
                hashes.append("R" + hashlib.sha256(labeled).hexdigest())
            return "|".join(hashes)
        finally:
            doc.close()
    except Exception as e:
        log_error("计算页指纹失败", f"{pdf.name}: {e}")
        return None


def _render_fingerprint(pdf: Path, dpi: int = 72) -> str | None:
    """计算 PDF 渲染内容指纹（每页低分辨率像素 MD5 序列）。

    用途：纯扫描件（文本指纹为空）的内容级判重——同一次下载重试产生的
    内容相同副本（a.pdf / a_1.pdf）指纹一致可去重；不同发票扫描件指纹
    不同则保留。像素级判重不受水印图层影响（水印也在渲染里，同内容
    副本水印位置一致；不同附件内容不同渲染即不同）。

    Args:
        pdf: PDF 文件路径。
        dpi: 渲染分辨率（72 足够判重且快）。

    Returns:
        逐页渲染 MD5 拼接串；无法解析返回 None。
    """
    import hashlib

    try:
        import fitz
        doc = fitz.open(str(pdf))
        try:
            hashes = []
            for i in range(doc.page_count):
                pix = doc[i].get_pixmap(dpi=dpi)
                hashes.append(hashlib.md5(pix.samples).hexdigest())
            return "|".join(hashes)
        finally:
            doc.close()
    except Exception as e:
        log_error("计算渲染指纹失败", f"{pdf.name}: {e}")
        return None


# 发票识别关键词（与 pdf_merger._sort_files_by_type 口径一致）
_INVOICE_KEYWORDS = ("发票", "invoice", "票据")


def _is_invoice_file(path: Path) -> bool:
    """按文件名判断是否发票类文件。"""
    return any(kw in path.name for kw in _INVOICE_KEYWORDS)


def _sort_files_for_merge(files: list[Path]) -> list[Path]:
    """合并顺序统一化：审批表 → 发票 → 其他附件 → 立项合同。

    用户口径：发票统一放在付款审批单之后。

    Args:
        files: 待合并文件列表。

    Returns:
        排序后的文件列表。
    """
    def key(p: Path) -> tuple:
        n = p.name
        if "申请单审批表" in n:
            return (0, n)
        if "审批表" in n:
            return (1, n)
        if any(kw in n for kw in _INVOICE_KEYWORDS):
            return (2, n)
        if "立项流程" in n:
            return (4, n)
        return (3, n)

    return sorted(files, key=key)


def _dedupe_invoices_by_content(invoice_files: list[Path]) -> tuple[list[Path], int]:
    """发票内容级去重：渲染指纹相同的发票（重复下载副本）只保留第一份。

    仅处理发票类文件；非发票文件不在本函数处理。

    Args:
        invoice_files: 发票 PDF 路径列表。

    Returns:
        (去重后的发票列表, 去重数量)。
    """
    seen: set[str] = set()
    unique: list[Path] = []
    removed = 0
    for f in invoice_files:
        fp = _render_fingerprint(f)
        if fp is None:
            unique.append(f)  # 无法解析的保守保留
            continue
        if fp in seen:
            removed += 1
            log_console(f"  发票内容重复，去重: {f.name}", "下载")
            continue
        seen.add(fp)
        unique.append(f)
    return unique, removed


class PaymentDownloader:
    """付款单 + 审批附件下载器（按 项目-标题 组织，不含银行回单）。"""

    def __init__(
        self,
        bm: BrowserManager,
        date_start: str = DEFAULT_DATE_START,
        date_end: str = DEFAULT_DATE_END,
        sources: list[str] | None = None,
        output_dir: Path | None = None,
        target_codes: set[str] | None = None,
        log_callback=None,
        stop_event=None,
    ) -> None:
        self._bm = bm
        self.date_start = date_start
        self.date_end = date_end
        self.sources = sources or TARGET_SOURCES
        self._exporter = BatchExporterV5(bm)
        # 自定义输出目录（GUI 用），默认模块级 OUTPUT_DIR
        self.out_root: Path = (output_dir or OUTPUT_DIR) / "download_payments"
        self.tmp_root: Path = (output_dir or OUTPUT_DIR) / "payments_tmp"
        self.target_codes: set[str] = target_codes if target_codes is not None else TARGET_COMPANY_CODES
        # 进度/日志回调（GUI 用），为 None 时仅走 logger
        self.log_callback = log_callback
        # 停止事件（GUI 用）：为 None 时不停（CLI 行为不变）
        self.stop_event = stop_event

    def _should_stop(self) -> bool:
        """是否收到停止请求（GUI 点击停止）。"""
        return self.stop_event is not None and self.stop_event.is_set()

    def _log(self, msg: str) -> None:
        """输出日志：有回调则回调，否则写 logger。"""
        if self.log_callback:
            try:
                self.log_callback(msg)
            except Exception as e:
                log_error("日志回调异常", e)
        else:
            log_console(msg, "下载")

    # ── 提取 ──

    async def extract_source_records(self, source: str) -> list[dict]:
        """筛选单个业务来源并提取全量记录，再按项目过滤。

        使用「实际支付日期」(actualPaymentDate) 起止筛选：
        用户按 实际支付日期起止 查询付款池会计，结果即实际已支付记录。

        Args:
            source: 业务来源名称。

        Returns:
            该来源下属于目标项目的记录列表（含 project_name 字段）。
        """
        from data_extractor import DataExtractor

        df = DataFilter(self._bm)
        extractor = DataExtractor(self._bm)

        # 重新导航到付款池会计页面，彻底清除残留弹窗/状态
        # （page.reload() 会破坏 SPA 页面上下文，这里用重新导航菜单）
        try:
            nav = Navigator(self._bm)
            await nav.go_to_pending_payment_pool()
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            log_console(f"  {source}: 已重新导航清除残留状态", "下载")
        except Exception as e:
            log_error("重新导航", e)

        # 重置筛选条件
        await df.reset_filter()
        await asyncio.sleep(config.UI_SHORT_WAIT)

        # 设置实际支付日期范围
        if not await df.set_date_range(self.date_start, self.date_end):
            log_error("按来源筛选", f"来源 {source}: 实际支付日期范围设置失败")
            return []

        # 设置业务来源（单选）
        if not await df.set_business_source(source):
            log_error("按来源筛选", f"来源 {source}: 业务来源设置失败")
            return []

        # 执行查询
        if not await df.apply_filter():
            log_error("按来源筛选", f"来源 {source}: 查询执行失败")
            return []

        # 提取数据（该来源列表已就绪，open_detail 可直接定位）
        records = await extractor.get_all_records()
        log_console(f"  {source}: 提取 {len(records)} 条", "下载")
        kept = filter_records_by_project(records, self.target_codes)
        log_console(f"  {source}: 目标项目 {len(kept)} 条", "下载")
        return kept

    # ── 申请单审批表（正确 URL） ──

    async def _print_application_form(
        self, detail_frame, document_no: str, business_source: str, save_path: str,
    ) -> bool:
        """用正确 URL 打印出差/接待申请单审批表 PDF。

        正确 URL（已验证可渲染完整申请单表单 + 审批日志）：
          - 差旅: {FSSC}/te/travelApply/approval/{applyId}
          - 招待: {FSSC}/te/expenseApply/approval/{applyId}
        旧 URL（batch_export_v5.print_application_approval 所用）：
          - workFlow/approval/expenseApply/approval → 招待输出为空
          - workFlow/approval/travelApply/approval → 差旅无"出差申请单"标题

        Args:
            detail_frame: 详情页 frame。
            document_no: 单据编号。
            business_source: 业务来源（差旅/招待）。
            save_path: 输出 PDF 路径。

        Returns:
            是否成功打印且文件非空。
        """
        is_travel = "差旅" in business_source or "出差" in business_source
        if not is_travel and "招待" not in business_source:
            return False

        info = await self._exporter.extract_detail_info(detail_frame)
        apply_id = info.get("applyId", "")
        apply_no = info.get("applyNo", "")
        if not apply_id:
            log_error("打印申请单审批表", f"{document_no} 未找到applyId")
            return False

        if is_travel:
            app_src_url = f"{config.FSSC_BASE_URL}/te/travelApply/approval/{apply_id}"
        else:
            app_src_url = f"{config.FSSC_BASE_URL}/te/expenseApply/approval/{apply_id}"

        log_console(
            f"  申请单审批表 applyId={apply_id}, applyNo={apply_no}, URL={app_src_url}",
            "下载",
        )
        ok = await self._exporter.print_approval_history(
            app_src_url, apply_no or document_no, save_path,
        )
        if not ok:
            return False
        return Path(save_path).exists() and Path(save_path).stat().st_size > 0

    # ── 弹窗关闭（稳健版） ──

    async def _ensure_detail_closed(self) -> None:
        """确保详情已关闭并切回列表页签（多重策略 + 验证）。

        batch_export_v5.close_detail 在弹窗关闭按钮不可见时仅按 Escape，
        有时无法真正关闭，导致后续来源的筛选表单被弹窗遮挡（重置按钮 hidden）。
        这里追加 JS 强制关闭 + 可见性验证。

        另有一类更隐蔽的残留：平台把详情开成**页签**（Bootstrap nav-link，
        文字「工单详情」），打开后该页签变 active、列表页签退到后台，列表
        里所有按钮 display:none —— 重置/日期控件全部点不到，表现为薪酬等
        来源第 2 条起连续「打开详情页失败」（实测 2026-09-20：11 条薪酬只成
        功 1 条，截图显示顶部堆积 8 个「工单详情」页签、内容区空白）。
        layer 关闭与 iframe 移除都管不到页签，须显式点回列表页签。
        """
        page = await self._bm.get_page()
        try:
            await self._exporter.close_detail()
        except Exception as e:
            log_error("关闭详情页", e)
        await asyncio.sleep(config.UI_RENDER_WAIT)

        # 切回列表页签（详情页签残留会让列表按钮全部 hidden）
        try:
            switched = await page.evaluate("""() => {
                const links = Array.from(document.querySelectorAll('.nav-link, [role=tab]'));
                const list = links.find(x => (x.innerText || '').includes('付款池会计'));
                if (!list) return false;
                if (list.classList.contains('active')) return false;
                list.click();
                return true;
            }""")
            if switched:
                log_console("  已切回列表页签", "下载")
                await asyncio.sleep(config.UI_RENDER_WAIT)
        except Exception as e:
            log_error("切回列表页签", e)

        # JS 强制关闭 layer/layui 弹窗 + 真正移除残留详情 iframe
        # （layer.closeAll() 只隐藏 layer，详情若用独立 iframe 承载时
        #  iframe 元素会残留在 DOM 中——frames 只增不减，累积到一定数量
        #  会污染后续来源的筛选表单渲染，导致重置/日期控件找不到。
        #  实测：详情打开后 frames 7→8，多次后到 10-11 即触发该问题）
        try:
            closed = await page.evaluate("""() => {
                let any = false;
                if (typeof layer !== 'undefined' && layer.closeAll) {
                    layer.closeAll();
                    any = true;
                }
                if (typeof $ !== 'undefined') {
                    $('.layui-layer, .modal-dialog, .el-dialog, .ant-modal').each(function(){
                        const el = $(this);
                        if (el.is(':visible')) { el.hide(); el.remove(); any = true; }
                    });
                    $('.layui-layer-shade, .modal-backdrop, .el-overlay, .ant-modal-mask').each(function(){
                        const el = $(this);
                        if (el.is(':visible')) { el.hide(); el.remove(); any = true; }
                    });
                }
                // 真正移除详情类 iframe（按 URL 特征识别，避免误删菜单/列表 iframe）
                const detailMarks = ['/detail/', 'toDetails', '/salary/payment/',
                                     '/contract/sharePay/'];
                document.querySelectorAll('iframe').forEach(f => {
                    const src = f.src || f.getAttribute('src') || '';
                    if (detailMarks.some(m => src.includes(m))) {
                        f.remove();
                        any = true;
                    }
                });
                return any;
            }""")
            if closed:
                log_console("  弹窗已强制关闭", "下载")
        except Exception as e:
            log_error("JS强制关闭弹窗", e)

        # 验证弹窗确实消失（最多等 5 秒）
        for _ in range(5):
            try:
                visible = await page.evaluate("""() => {
                    const sels = ['.layui-layer', '.modal-dialog', '.el-dialog', '.ant-modal'];
                    for (const s of sels) {
                        const el = document.querySelector(s);
                        if (el && el.offsetParent !== null) return true;
                    }
                    return false;
                }""")
                if not visible:
                    return
            except Exception as e:
                log_error("验证弹窗关闭", e)
                return
            await asyncio.sleep(config.UI_SHORT_WAIT)

        # 最后兜底：按 Escape
        try:
            await page.keyboard.press("Escape")
            await asyncio.sleep(config.UI_RENDER_WAIT)
        except Exception as e:
            log_error("Escape兜底关闭", e)

    # ── 单条处理 ──

    async def process_one(self, record: dict, index: int, total: int) -> dict:
        """处理单条付款记录：下载审批附件并合并为单个 PDF。

        Args:
            record: 记录字典。
            index: 处理序号（日志）。
            total: 总记录数（日志）。

        Returns:
            处理结果字典。
        """
        doc_no = str(record.get("document_no", "")).strip()
        project = record.get("project_name", "")
        source = str(record.get("business_source", "")).strip()
        applicant = str(record.get("applicant", "")).strip()
        payee = str(record.get("payment_object_name", "")).strip()
        amount = to_float(record.get("applied_payment_amount", ""))

        result = {
            "document_no": doc_no,
            "project": project,
            "business_source": source,
            "status": "failed",
            "title": "",
            "output_pdf": "",
            "errors": [],
            # 回单匹配所需字段（receipt_matcher 消费）
            "amount": amount,
            "payee": payee,
            "outgoing_account_name": str(record.get("outgoing_account_name", "")).strip(),
            "outgoing_bank_account": str(record.get("outgoing_bank_account", "")).strip(),
            "actual_pay_date": str(record.get("actual_payment_date", "")).strip(),
        }

        if not doc_no or not project:
            result["errors"].append("缺少单据编号或项目")
            return result

        if self._should_stop():
            result["status"] = "skipped"
            result["errors"].append("已停止")
            return result

        self._log(f"[{index}/{total}] {doc_no} | {project} | {payee[:15]} | {amount:.2f}元")

        # 单条记录中间目录（doc_no 为服务端数据，resolve_under 防路径穿越）
        try:
            rec_tmp = resolve_under(self.tmp_root, doc_no)
        except ValueError as e:
            result["errors"].append(f"非法单据编号: {e}")
            return result
        rec_tmp.mkdir(parents=True, exist_ok=True)

        try:
            # 1. 打开详情页
            detail_info = await self._exporter.open_detail(doc_no)
            if not detail_info:
                result["errors"].append("打开详情页失败")
                return result
            detail_frame = detail_info["detail_frame"]
            detail_url = detail_info["detail_url"]

            # 2. 权威标题
            title = await self._exporter.extract_detail_title(detail_frame)
            if not title:
                title = str(record.get("reimbursement_remark", "") or source)
            result["title"] = title

            name_prefix = safe_filename(
                f"{doc_no}_{applicant}_{payee}_{source}_{amount:.2f}元", max_len=500
            )

            files: list[Path] = []

            # 3. 出差/接待申请单审批表（仅差旅/招待，放最前）
            #    正确 URL: te/travelApply/approval/{applyId} / te/expenseApply/approval/{applyId}
            #    （旧 workFlow/approval/expenseApply/approval 招待为空、差旅无标题）
            if "差旅" in source or "出差" in source or "招待" in source:
                app_pdf = rec_tmp / f"{name_prefix}_申请单审批表.pdf"
                await self._print_application_form(detail_frame, doc_no, source, str(app_pdf))
                if app_pdf.exists() and app_pdf.stat().st_size > 0:
                    files.append(app_pdf)

            # 4. 报销单审批表
            expense_pdf = rec_tmp / f"{name_prefix}_报销单审批表.pdf"
            await self._exporter.print_approval_history(detail_url, doc_no, str(expense_pdf))
            if expense_pdf.exists():
                files.append(expense_pdf)

            # 5. 下载附件/发票
            attachments = await self._exporter.extract_attachments(detail_frame, doc_no)
            if attachments:
                # 同步下载放线程池执行，避免阻塞事件循环（P0-3）
                att_paths = await asyncio.to_thread(
                    self._exporter.download_attachments, attachments, str(rec_tmp), detail_url)
                files.extend(Path(p) for p in att_paths)

            # 6. 立项流程打印式合同（仅付款单类）
            if source in ("付款单", "合同付款单", "合同分摊付款单"):
                contract_pdf = rec_tmp / f"{name_prefix}_立项流程打印式合同.pdf"
                await self._exporter.print_contract_approval(
                    detail_frame, detail_url, doc_no, str(contract_pdf)
                )
                if contract_pdf.exists():
                    files.append(contract_pdf)

            # 7. 关闭详情页（稳健版，确保弹窗真正关闭，避免遮挡后续筛选）
            await self._ensure_detail_closed()

            # 8. 合并为单个 PDF，输出到 {项目}/{标题}/
            if not files:
                result["errors"].append("无任何文件可合并")
                return result

            # 断根去重：付款单类的「报销单审批表」与「立项流程打印式合同」
            # 用同一 URL 打印内容完全相同，去掉首尾重复的审批流程页
            log_debug("合并前文件清单", f"{doc_no}: {[f.name for f in files]}")
            files = deduplicate_by_content(files)
            log_debug("去重后文件清单", f"{doc_no}: {[f.name for f in files]}")
            if not files:
                result["errors"].append("去重后无文件可合并")
                return result

            # 发票内容级去重：重复下载的同一张发票副本（渲染内容一致）只保留一份
            invoices = [f for f in files if _is_invoice_file(f)]
            if len(invoices) > 1:
                uniq_invoices, removed = _dedupe_invoices_by_content(invoices)
                if removed:
                    others = [f for f in files if not _is_invoice_file(f)]
                    files = _sort_files_for_merge(others + uniq_invoices)
                    log_debug("发票去重后清单", f"{doc_no}: {[f.name for f in files]}")

            # 合并顺序统一化：审批表 → 发票 → 其他附件 → 立项合同
            # （用户口径：发票统一放在付款审批单之后）
            files = _sort_files_for_merge(files)

            final_dir = self.out_root / build_final_dirname(project, title)
            final_dir.mkdir(parents=True, exist_ok=True)
            final_pdf = final_dir / build_output_name(record, amount)

            # 原子写入：先合并到 .part 临时文件，成功后再改名，
            # 避免中途崩溃留下半截 PDF 被断点续跑误判"已完成"
            tmp_pdf = final_pdf.with_name(final_pdf.name + ".part")
            skipped_files: list[Path] = []
            ok, pages = _merge_pdfs_util(files, tmp_pdf, skipped=skipped_files)
            if ok:
                os.replace(str(tmp_pdf), str(final_pdf))
                # 保留未能并入 PDF 的附件：xlsx/zip 等格式无法转换，
                # Word 转换失败也属于此类；它们都是业务凭证，必须随
                # 合并 PDF 另存到最终目录，避免中间目录清理后丢失。
                kept = self._preserve_unmergeable(
                    files, final_dir, force=skipped_files)
                if kept:
                    self._log(f"    另存未合并附件 {len(kept)} 个: "
                              f"{[k.name for k in kept]}")
                result["status"] = "completed"
                result["output_pdf"] = str(final_pdf)
                result["pages"] = pages
                self._log(f"    → {pages}页 ✅ {final_pdf.name}")
            else:
                # 整份合并失败时把全部附件另存，宁多勿丢
                kept = self._preserve_unmergeable(
                    files, final_dir, force=files)
                note = f"（附件已另存 {len(kept)} 个）" if kept else ""
                result["errors"].append(f"合并 PDF 失败{note}")
                try:
                    if tmp_pdf.exists():
                        tmp_pdf.unlink()
                except OSError:
                    pass
        except Exception as e:
            log_error(f"处理 {doc_no}", e)
            result["errors"].append(str(e))
        finally:
            # 清理单条记录中间目录（删除前二次校验仍在 tmp_root 内）
            try:
                import shutil
                tmp_resolved = self.tmp_root.resolve()
                rec_resolved = rec_tmp.resolve()
                if rec_tmp.exists() and tmp_resolved in rec_resolved.parents:
                    shutil.rmtree(rec_tmp, ignore_errors=True)
            except Exception as e:
                log_error("清理中间目录", e)

        return result

    # 与 utils.pdf_utils.merge_pdfs 支持的格式保持一致（pdf/图片/docx）
    _MERGEABLE_EXTS = {".pdf", ".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".docx", ".doc"}

    @staticmethod
    def _preserve_unmergeable(
        files: list[Path],
        final_dir: Path,
        force: list[Path] | None = None,
    ) -> list[Path]:
        """把无法并入 PDF 的附件（xlsx/zip/转换失败的 Word）复制到最终目录。

        merge_pdfs 只支持 pdf/图片/docx，其余格式在合并时被跳过；
        中间目录随后会被清理，若不另存，这类业务凭证（如税金底稿 xlsx）
        会整体丢失。force 中的文件即使扩展名「可合并」也强制另存
        （用于 Word 转换失败、整份合并失败等场景）。复制失败仅记日志，
        不影响主流程。
        """
        import shutil

        final_dir.mkdir(parents=True, exist_ok=True)
        force_keys = {
            str(Path(p).resolve()) for p in (force or []) if p is not None
        }
        kept: list[Path] = []
        for f in files:
            try:
                if not f.exists():
                    continue
                key = str(f.resolve())
                if (f.suffix.lower() in PaymentDownloader._MERGEABLE_EXTS
                        and key not in force_keys):
                    continue
                dest = final_dir / f.name
                if dest.exists():
                    continue  # 断点续跑场景：已保留过
                shutil.copy2(str(f), str(dest))
                kept.append(dest)
            except Exception as e:
                log_error(f"保留附件失败 ({f.name})", e)
        return kept

    # ── 主流程 ──

    async def run(self) -> list[dict]:
        """下载全部目标项目记录并合并，返回结果列表。

        按业务来源逐个处理：筛选该来源 → 提取 → 立即逐条下载合并。
        原因：open_detail 从当前列表页定位单据，若先提取全部来源再处理，
        列表停留在最后一个来源，其他来源的记录无法定位。

        发票补录单走独立链路（invoice_supplement.py）：菜单「发票补录 →
        发票补录单查询」，筛单据状态=审批通过，viewDocDetail 打开详情，
        其余付款池类来源走本类流程。
        """
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.out_root.mkdir(parents=True, exist_ok=True)

        # run 级附件缓存：同一 URL 只下载一次，供后续记录复用；
        # 上一轮异常退出可能留下缓存，先清掉避免占用磁盘
        import shutil
        cache_dir = self.tmp_root / "_attachment_cache"
        if cache_dir.exists():
            shutil.rmtree(cache_dir, ignore_errors=True)
        self._exporter.set_download_cache(cache_dir)

        results = []

        # ── 发票补录单：独立查询页链路 ──
        if "发票补录单" in (self.sources or []):
            if not self._should_stop():
                self._log("─── 业务来源: 发票补录单（独立查询页） ───")
                from invoice_supplement import InvoiceSupplementDownloader
                sup = InvoiceSupplementDownloader(
                    self._bm,
                    output_dir=self.out_root.parent,
                    target_codes=self.target_codes,
                    log_callback=self.log_callback,
                    stop_event=self.stop_event,
                )
                sup_results = await sup.run(
                    date_start=self.date_start or None,
                    date_end=self.date_end or None,
                )
                results.extend(sup_results)

        # ── 付款池类来源 ──
        pool_sources = [s for s in (self.sources or []) if s != "发票补录单"]
        for source in pool_sources:
            if self._should_stop():
                self._log("收到停止请求，中断后续来源")
                break
            self._log(f"─── 业务来源: {source} ───")
            records = await self.extract_source_records(source)
            if not records:
                self._log(f"  {source}: 无目标记录，跳过")
                continue

            total = len(records)
            for i, rec in enumerate(records, 1):
                if self._should_stop():
                    self._log(f"收到停止请求，中断 {source} 剩余记录")
                    break
                # 断点续跑：全 output 递归查找已生成且完好的最终 PDF
                doc_no = str(rec.get("document_no", "")).strip()
                project = rec.get("project_name", "")
                title_hint = str(rec.get("reimbursement_remark", "")).strip()
                existing = find_existing_pdf(self.out_root, doc_no)
                if existing is not None:
                    self._log(f"[{i}/{total}] {doc_no} 已存在，跳过")
                    # 标题优先取详情页权威标题（父目录名，下载时由详情页标题
                    # 生成，含工资/公积金/个税/社保等类别信息）；父目录为
                    # 「无标题」时才回退列表备注列。
                    # 反例（实测 2026-09-20）：薪酬等来源的列表备注只有
                    # 「薪酬付款单」这类来源名，优先用备注会让整组标题缺类别，
                    # 下游分组求和全部落「未找到回单」（11 条薪酬四张总额回单
                    # 一个都没配上）。
                    parent_title = existing.parent.name
                    skip_title = (parent_title
                                  if parent_title and parent_title != "无标题"
                                  else title_hint)
                    results.append({
                        "document_no": doc_no, "project": project,
                        "business_source": rec.get("business_source", ""),
                        "status": "skipped", "title": skip_title,
                        "output_pdf": str(existing), "errors": [],
                        "amount": to_float(rec.get("applied_payment_amount", "")),
                        "payee": str(rec.get("payment_object_name", "")).strip(),
                        "outgoing_account_name": str(rec.get("outgoing_account_name", "")).strip(),
                        "outgoing_bank_account": str(rec.get("outgoing_bank_account", "")).strip(),
                        "actual_pay_date": str(rec.get("actual_payment_date", "")).strip(),
                    })
                    continue

                try:
                    r = await self.process_one(rec, i, total)
                except Exception as e:
                    log_error(f"记录 {doc_no} 处理异常", e)
                    r = {
                        "document_no": doc_no, "project": project,
                        "business_source": rec.get("business_source", ""),
                        "status": "failed", "title": "", "output_pdf": "",
                        "errors": [str(e)],
                        "amount": to_float(rec.get("applied_payment_amount", "")),
                        "payee": str(rec.get("payment_object_name", "")).strip(),
                        "outgoing_account_name": str(rec.get("outgoing_account_name", "")).strip(),
                        "outgoing_bank_account": str(rec.get("outgoing_bank_account", "")).strip(),
                        "actual_pay_date": str(rec.get("actual_payment_date", "")).strip(),
                    }

                # 恢复重试：详情打开失败多半是残留弹窗/详情视图遮挡列表
                # （实测 2026-09-18：薪酬第 1 条成功后，后续 10 条全部
                # 「打开详情页失败」，且下一来源重置按钮 hidden）——
                # 重新导航 + 重设筛选恢复列表后重试一次
                if r["status"] == "failed" and any(
                        "打开详情页失败" in e for e in r["errors"]):
                    self._log(f"  {doc_no} 详情打开失败，恢复页面状态后重试一次")
                    await self._recover_source_list(source)
                    try:
                        r2 = await self.process_one(rec, i, total)
                        if r2["status"] == "completed":
                            r = r2
                        else:
                            r["errors"].extend(f"重试: {e}" for e in r2["errors"])
                    except Exception as e2:
                        log_error(f"记录 {doc_no} 重试异常", e2)
                results.append(r)

        # 任务结束清理缓存（合并已全部完成，缓存不再需要）
        try:
            self._exporter.clear_download_cache()
        except Exception as e:
            log_error("清理附件缓存", e)
        return results

    async def _recover_source_list(self, source: str) -> None:
        """恢复当前来源的列表页状态（切回页签 + 重新导航 + 重设筛选）。

        详情弹窗/详情视图/详情页签残留会遮挡列表与筛选表单（按钮 hidden、
        行链接点不动）。先点回列表页签（详情页签 active 时列表按钮全 hidden），
        再重新导航菜单 + 重新设置筛选，恢复到干净列表供失败记录重试。
        失败仅记日志（重试会再次失败并落报告）。
        """
        try:
            page = await self._bm.get_page()
            try:
                await page.evaluate("""() => {
                    const links = Array.from(
                        document.querySelectorAll('.nav-link, [role=tab]'));
                    const list = links.find(
                        x => (x.innerText || '').includes('付款池会计'));
                    if (list && !list.classList.contains('active')) { list.click(); }
                }""")
                await asyncio.sleep(config.UI_RENDER_WAIT)
            except Exception as e:
                log_error("恢复页面状态-切页签", e)

            df = DataFilter(self._bm)
            nav = Navigator(self._bm)
            await nav.go_to_pending_payment_pool()
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            await df.reset_filter()
            await asyncio.sleep(config.UI_SHORT_WAIT)
            if not await df.set_date_range(self.date_start, self.date_end):
                log_error("恢复页面状态", f"{source}: 日期范围设置失败")
                return
            if not await df.set_business_source(source):
                log_error("恢复页面状态", f"{source}: 业务来源设置失败")
                return
            if not await df.apply_filter():
                log_error("恢复页面状态", f"{source}: 查询执行失败")
                return
            log_console(f"  {source}: 页面状态已恢复（重设筛选完成）", "下载")
        except Exception as e:
            log_error("恢复页面状态异常", e)


def save_report(results: list[dict], output_root: Path | None = None) -> None:
    """保存下载报告 JSON 并打印控制台统计。

    Args:
        results: 处理结果列表。
        output_root: 输出根目录；为 None 时用模块级 OUT_ROOT。
    """
    out_root = output_root if output_root is not None else OUT_ROOT
    report_file = out_root / "下载报告.json"
    report_file.parent.mkdir(parents=True, exist_ok=True)
    with Path(report_file).open("w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    completed = sum(1 for r in results if r["status"] == "completed")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    failed = sum(1 for r in results if r["status"] == "failed")
    total = len(results)

    # 各项目统计
    by_project = {}
    for r in results:
        if r["status"] == "completed":
            by_project[r["project"]] = by_project.get(r["project"], 0) + 1

    # console=False 的窗口化 exe 中 sys.stdout 为 None，print() 会崩溃，
    # 统一改用 logger（日志文件/回调），并安全回退控制台输出
    def _out(line: str) -> None:
        try:
            print(line)
        except Exception:
            pass

    _out("\n" + "=" * 60)
    log_console("  付款单+审批附件下载完成 - 运行摘要", "下载")
    _out("=" * 60)
    _out(f"  总记录数:     {total}")
    _out(f"  ✅ 完成:      {completed}")
    _out(f"  ⏭ 跳过(已存在): {skipped}")
    _out(f"  ❌ 失败:      {failed}")
    if by_project:
        _out("  ────────────────────────")
        for proj, cnt in sorted(by_project.items()):
            _out(f"  {proj}: {cnt} 条")
    _out("  ────────────────────────")
    _out(f"  输出目录: {out_root}")
    _out(f"  下载报告: {report_file}")
    _out("=" * 60)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(
        description="付款单+审批附件下载（按 项目-标题 组织，不含银行回单）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--headless", action="store_true", default=False,
                        help="无头模式运行浏览器")
    parser.add_argument("--date-start", type=str, default=DEFAULT_DATE_START,
                        help=f"起始日期（默认 {DEFAULT_DATE_START}）")
    parser.add_argument("--date-end", type=str, default=DEFAULT_DATE_END,
                        help="结束日期（默认空=不设截止）")
    parser.add_argument("--sources", type=str, default=None,
                        help=f"业务来源，逗号分隔（默认: {','.join(TARGET_SOURCES)}）")
    parser.add_argument("--debug", action="store_true", default=False,
                        help="开启 DEBUG 日志（写入 logs/debug.log）")
    return parser.parse_args(argv)


async def main_async(args: argparse.Namespace) -> None:
    """主协程：登录 → 导航 → 提取 → 逐条下载合并。

    支持通过 args 附加自定义凭据/输出目录（GUI 使用）：
      - args.username / args.password: 手动登录凭据（为 None 时用 config）
      - args.output_dir: 输出根目录（为 None 时用默认 OUTPUT_DIR）
    """
    ensure_directories()
    if getattr(args, "debug", False):
        from logger import enable_debug_logging
        debug_path = enable_debug_logging()
        log_console(f"DEBUG 日志已开启: {debug_path}", "下载")
    bm = BrowserManager(headless=getattr(args, "headless", False))
    await bm.start()
    try:
        auth = AuthManager(
            bm,
            username=getattr(args, "username", None),
            password=getattr(args, "password", None),
        )
        if not await auth.login():
            log_error("下载", "登录失败")
            return
        nav = Navigator(bm)
        if not await nav.navigate_to_target():
            log_error("下载", nav.failure_message())
            return

        sources = None
        if getattr(args, "sources", None):
            sources = [s.strip() for s in args.sources.split(",") if s.strip()]

        output_dir = getattr(args, "output_dir", None)
        output_dir = Path(output_dir) if output_dir else None

        downloader = PaymentDownloader(
            bm,
            date_start=args.date_start,
            date_end=args.date_end,
            sources=sources,
            output_dir=output_dir,
        )
        results = await downloader.run()
        save_report(results, downloader.out_root)
    finally:
        await bm.close()


def main() -> None:
    """入口点。"""
    args = parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
