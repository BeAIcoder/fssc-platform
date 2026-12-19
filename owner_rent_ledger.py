#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""业主租金付款台账 + 付款流程审批单合订工具（owner_rent_ledger.py）
=====================================================================

业务场景
--------
按「业主租金」口径统计付给业主方（默认：某业主）的全部租金付款：
从 FSSC 付款池会计提取 **2018-01-01 起至今**、**已审批完且已付款**
（有实际支付日期）的全部记录，逐条产出「付款流程审批单合订件」并解析
「付款费用归属周期」，最终产出：

1. Excel 台账（含付款费用归属周期列、按实际支付日期排序、合计行）
2. 付款流程审批单合订 PDF（按实际支付日期排序、按单据书签导航）

合订件结构（对齐 download_payments 主流程的合同付款单链路）
------------------------------------------------------------
每笔一个 PDF：**付款流程审批表**（common_print_approval_history 打印，
等待审批日志表格渲染后再出 PDF）+ **详情页附件**（发票/合同/补充协议，
requests 直下）→ 页指纹去重 + 发票内容去重 → 按「审批表 → 发票 → 其他
附件 → 立项合同」排序合并（原子写 .part → 改名）。审批日志条数写入台账
报告：平台 `workFlow/getCommentsById` 对部分历史单据返回「未获取到该
流程的审批历史」，此类笔次打印页审批日志为空表头（平台真实数据，
非漏采），报告 `no_approval_log` 字段可见笔数。

复用现有内核（不重复实现浏览器链路）
------------------------------------
- ``auth.AuthManager`` / ``navigator.Navigator``：登录与菜单导航
- ``filter.DataFilter``：实际支付日期范围 + 业务来源筛选
- ``data_extractor.DataExtractor``：分页提取记录
- ``batch_export_v5.BatchExporterV5``：详情打开 / 审批单打印 / 附件下载
- ``utils.pdf_utils.merge_pdfs``：PDF 合并
- ``utils.ledger_utils``：to_float / safe_filename / resolve_under

口径说明
--------
- 「已付款」：实际支付日期非空（付款池会计按实际支付日期筛选即已支付记录）
- 「已审批」：出现在付款池会计列表且完成支付的记录均已通过审批；
  列表状态列（如 已入账）原样记入台账备查
- 「付款费用归属周期」：从审批单正文（common_print_approval_history
  打印页）文本中按多组标签正则解析，解析不到记「未识别」并保留原文行

用法
----
    python owner_rent_ledger.py                       # 默认 2018-01-01 起、某业主
    python owner_rent_ledger.py --payee "XX房地产"
    python owner_rent_ledger.py --date-end 2026-06-30
    python owner_rent_ledger.py --sources 合同付款单,付款单
    python owner_rent_ledger.py --username X --password Y
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from batch_export_v5 import BatchExporterV5
from browser_manager import BrowserManager
from auth import AuthManager
from navigator import Navigator
from filter import DataFilter
from data_extractor import DataExtractor
# 复用主流程（download_payments）的合并链路：页指纹去重 / 合并排序 / 发票内容去重
from download_payments import (
    PaymentDownloader,
    _dedupe_invoices_by_content,
    _is_invoice_file,
    _sort_files_for_merge,
    deduplicate_by_content,
)
from logger import log_console, log_error, log_debug
from utils.ledger_utils import to_float, safe_filename, resolve_under
from utils.pdf_utils import merge_pdfs as _merge_pdfs_util, open_pdf, get_page_count

# ── 常量 ──

#: 默认租金收款方（付款对象名称模糊匹配关键词），来自 config（业务档案）
DEFAULT_PAYEE = config.OWNER_PAYEE

#: 默认起始日期（用户口径：2018 年起至今）
DEFAULT_DATE_START = "2018-01-01"
DEFAULT_DATE_END = ""

#: 付款池会计全部业务来源（单选下拉，需逐项查询）。
#: 不含「全部」与「发票补录单」（后者走独立查询页，不在付款池列表）。
POOL_SOURCES: list[str] = [
    "资金划拨单",
    "差旅报销单",
    "合同付款单",
    "付款单",
    "薪酬计提单",
    "薪酬付款单",
    "业务招待报销单",
    "合同分摊付款单",
    "借款单",
    "分摊费用付款单",
    "还款单",
    "商户结算单",
]

#: 无效状态（出现即剔除，不再计入台账）
_VOID_STATUS_KEYWORDS = ("作废", "驳回", "撤销")

#: 列表 iframe URL 特征（与 filter/data_extractor 一致）
_LIST_FRAME_MARK = "fin_index"

#: 付款池 bootstrapTable 原始行字段 → 内部字段映射（dev/_归档/owner_rent_raw_fields.py 实测 61 字段）。
#: getData 一次 evaluate 即取全量，避免 DataExtractor 逐格 inner_text
#: （1085 行 × 35 列 ≈ 30-45 分钟/来源）。
_RAW_FIELD_MAP: dict[str, str] = {
    "document_no": "sourceDocumentNum",
    "business_source": "sourceDocumentName",
    "payment_object_name": "paymentObjectName",
    "applied_payment_amount": "amount",
    "status": "paymentStatusName",
    "actual_payment_date": "actualPaymentDate",
    "planned_payment_date": "paymentDate",
    "apply_date": "applyDate",
    "payment_no": "paymentNum",
    "payment_method": "paymentMethodName",
    "outgoing_account_name": "payBankAccountName",
    "outgoing_bank_account": "payBankAccountNum",
    "incoming_account_name": "recBankAccountName",
    "incoming_bank_account": "recBankAccountNum",
    "applicant": "applyPersonName",
    "document_maker": "createUserName",
    "company_code": "companyCode",
    "reimbursement_remark": "remarks",
    "source_document_type": "sourceDocumentType",
    "source_document_id": "sourceDocumentId",
    "payment_id": "paymentId",
}

#: getData 中需要日期归一化的内部字段
_RAW_DATE_FIELDS = ("actual_payment_date", "planned_payment_date", "apply_date")

# 公共导出（P2-11）：替代跨模块私有符号导入（input_vat_ledger 等引用方改用此名）
RAW_FIELD_MAP = _RAW_FIELD_MAP
RAW_DATE_FIELDS = _RAW_DATE_FIELDS

#: 输出子目录名
DIR_APPROVALS = "审批单明细"

# ── 归属周期解析 ──

#: 审批单正文中可能的「付款费用归属周期」标签（按优先级排序）
_PERIOD_LABELS: list[str] = [
    "付款费用归属周期",
    "费用归属周期",
    "付款费用归属期间",
    "费用归属期间",
    "归属周期",
    "归属期间",
    "付款费用期间",
    "费用期间",
    "租赁期间",
    "租金归属期间",
    "账期",
]

#: 归属周期取值：标签后跟可选冒号，取至行尾/分隔符
_PERIOD_VALUE_RE = re.compile(
    r"(?:%s)\s*[：:]?\s*([^\n，,；;|]{2,40})" % "|".join(_PERIOD_LABELS)
)

#: 兜底：显式期间范围样式（2025年1月-2025年12月 / 2025.01-2025.12 / 2025-01至2025-12）
_PERIOD_RANGE_RE = re.compile(
    r"20\d{2}\s*[年./\-]?\s*\d{1,2}\s*月?\s*(?:[-—~～至到])\s*"
    r"20\d{2}\s*[年./\-]?\s*\d{1,2}\s*月?"
)

#: 兜底仅在与「归属/期间/账期/租赁」同行的上下文里生效，避免误抓审批日期
_PERIOD_CONTEXT_RE = re.compile(r"归属|期间|账期|租赁|周期")

# ── 事项说明（付款流程正文）期间语义提取 ──
# 某租金呈批单无显式「归属周期」字段，期间写在事项说明里，实测 14 单的写法：
#   「2023年度上半年应付业主租金219.5万元…2023年上半年度实际应付租金159.5万元」
#   「支付2021年1-6月业主租金，合同约定2021年全年租金553万元…现申请支付上半年租金」
#   「2022年度…支付业主租金为439万元…支付上半年度租金219.5万元…支付160万元租金的方案」
# 口径：取**最后一个具体期间表述**（呈批语序上即"本次拟支付"的那个期间；
# 前文期间多为去年/上期已付的追述），裸「上半年」继承前方最近的年份。

#: 事项说明分节边界（正文结束、表单字段开始）
_BODY_SECTION_END_MARKERS = ("归属公司", "归属部门", "收款方", "付款信息",
                             "总审批", "业务类型", "费用项")

#: 具体期间（优先级从高到低）：年月+半年 / 月区间 / 季度
_SPECIFIC_PERIOD_RES: list[re.Pattern] = [
    # 2023年上半年 / 2023年度上半年 / 2023年上半年度
    re.compile(r"(20\d{2})年度?(上|下)半年度?"),
    # 2021年1-6月 / 2021年1月至6月 / 2021年1月-12月
    re.compile(r"(20\d{2})年\d{1,2}月?[-—~～至到]\d{1,2}月"),
    # 2022年第三季度
    re.compile(r"(20\d{2})年第?[一二三四1-4]季度?"),
]

#: 全年期（最低优先，仅当无具体期间时使用）
_FULL_YEAR_RE = re.compile(r"(20\d{2})年度?(?:全|整)年度?")

#: 裸「上/下半年」——需继承前方最近的年份
_BARE_HALF_RE = re.compile(r"(上|下)半年度?")

#: 年份
_YEAR_RE = re.compile(r"(20\d{2})年")


def normalize_payee(name: str) -> str:
    """规范化收款方名称：去空白（含全角），用于包含匹配。"""
    return re.sub(r"[\s\u3000]+", "", str(name or ""))


def _extract_body_section(text: str) -> str:
    """截取「事项说明」正文段（到表单字段边界为止）。

    找不到「事项说明」时返回全文（标题等仍参与兜底匹配）。
    """
    idx = text.find("事项说明")
    if idx < 0:
        return text
    body = text[idx:]
    end = len(body)
    for marker in _BODY_SECTION_END_MARKERS:
        pos = body.find(marker)
        if 0 < pos < end:
            end = pos
    return body[:end]


def _normalize_period(value: str) -> str:
    """期间值归一：去空白、「年度」→「年」、「上半年度」→「上半年」。"""
    v = re.sub(r"\s+", "", value or "")
    v = v.replace("年度", "年")
    v = re.sub(r"(上|下)半年年度?", r"\1半年", v)
    v = re.sub(r"(全|整)年年度?", r"\1年", v)
    return v


def _find_last_specific_period(section: str) -> tuple[str, bool]:
    """在正文段内找最后一个具体期间表述。

    Returns:
        (归一化期间值, 是否裸半年需补年份；未找到返回 ("", False))。
    """
    # 统一去空白再匹配：PDF 文本提取会在数字内插入空格（「219 5万元」）
    compact = re.sub(r"\s+", "", section)

    mentions: list[tuple[int, str, bool]] = []  # (位置, 归一化值, 是否裸半年)
    for pattern in _SPECIFIC_PERIOD_RES:
        for m in pattern.finditer(compact):
            mentions.append((m.start(), _normalize_period(m.group(0)), False))
    if not mentions:
        for m in _FULL_YEAR_RE.finditer(compact):
            mentions.append((m.start(), _normalize_period(m.group(0)), False))
    if not mentions:
        # 只找到裸「上/下半年」——按最后一个算，年份待补
        for m in _BARE_HALF_RE.finditer(compact):
            mentions.append((m.start(), m.group(1) + "半年", True))
    if not mentions:
        return "", False
    mentions.sort(key=lambda x: x[0])
    return mentions[-1][1], mentions[-1][2]


def _nearest_year_before(compact: str, pos: int) -> str:
    """取 compact 中 pos 之前最近的年份（如 "2022"）。"""
    year = ""
    for m in _YEAR_RE.finditer(compact):
        if m.start() < pos:
            year = m.group(1)
        else:
            break
    return year


def parse_attribution_period(text: str, title: str = "") -> tuple[str, str]:
    """从审批单文本解析「付款费用归属周期」。

    策略（按优先级）：
    1. 显式标签匹配：已知标签（付款费用归属周期/归属周期/账期/租赁期间…）后取值；
    2. 事项说明语义提取：取正文中**最后一个具体期间**（年月+半年/月区间/季度），
       裸「上/下半年」继承正文中前方最近的年份；无正文期间时回退标题期间；
    3. 显式期间范围兜底：仅当行内含「归属/期间/账期/租赁」上下文时接受
       「2025年1月-2025年12月」样式；
    4. 均未命中返回 ("", "")。

    Args:
        text: 审批单全文文本。
        title: 付款流程标题（正文无期间时兜底）。

    Returns:
        (归属周期, 命中的来源标签)；未识别为 ("", "")。
    """
    if not text and not title:
        return "", ""
    normalized = str(text or "").replace("\u3000", " ")

    # 1. 显式标签
    m = _PERIOD_VALUE_RE.search(normalized)
    if m:
        value = m.group(1).strip().strip("。.")
        label = m.group(0).split(m.group(1))[0].strip().strip("：: ")
        if value:
            return value, label or "归属周期"

    # 2. 事项说明语义提取
    body = _extract_body_section(normalized)
    compact_body = re.sub(r"\s+", "", body)
    period, bare = _find_last_specific_period(body)
    if period:
        if bare:
            pos = compact_body.rfind(period)
            year = _nearest_year_before(compact_body, pos if pos >= 0 else 0)
            if year:
                return f"{year}年{period}", "事项说明期间"
        else:
            return period, "事项说明期间"

    # 3. 标题兜底
    if title:
        t_period, t_bare = _find_last_specific_period(str(title))
        if t_period and not t_bare:
            return t_period, "标题期间"

    # 4. 显式期间范围（行级上下文控制）
    for line in normalized.splitlines():
        if not _PERIOD_CONTEXT_RE.search(line):
            continue
        rm = _PERIOD_RANGE_RE.search(line)
        if rm:
            return _normalize_period(rm.group(0)), line.strip()[:20]
    return "", ""


def match_payee(payment_object_name: str, payee: str) -> bool:
    """付款对象名称是否命中目标收款方（模糊包含匹配）。

    「某业主」可命中「云南某业主开发有限公司」「某业主」等。

    Args:
        payment_object_name: 列表行 付款对象名称。
        payee: 目标收款方关键词。

    Returns:
        是否命中。
    """
    key = normalize_payee(payee)
    name = normalize_payee(payment_object_name)
    if not key or not name:
        return False
    return key in name


def is_paid_record(record: dict) -> bool:
    """是否「已审批完且已付款」：实际支付日期非空且未被作废/驳回。"""
    pay_date = str(record.get("actual_payment_date", "") or "").strip()
    if not pay_date:
        return False
    status = str(record.get("status", "") or "")
    return not any(kw in status for kw in _VOID_STATUS_KEYWORDS)


def filter_rent_records(records: list[dict], payee: str) -> list[dict]:
    """从原始记录中筛选目标收款方的已付款记录（跨来源去重按单据编号）。"""
    seen: set[str] = set()
    kept: list[dict] = []
    for rec in records:
        doc_no = str(rec.get("document_no", "") or "").strip()
        if not doc_no or doc_no in seen:
            continue
        if not is_paid_record(rec):
            continue
        if not match_payee(rec.get("payment_object_name", ""), payee):
            continue
        seen.add(doc_no)
        kept.append(rec)
    return kept


def extract_pdf_text(pdf_path: Path) -> str:
    """提取 PDF 全文文本（逐页拼接），失败返回空串。"""
    try:
        doc = open_pdf(pdf_path)
        try:
            return "\n".join(doc[i].get_text() or "" for i in range(doc.page_count))
        finally:
            doc.close()
    except Exception as e:
        log_error("提取PDF文本", f"{pdf_path.name}: {e}")
        return ""


#: 审批日志动作词（用于统计审批流程条数）
_APPROVAL_ACTION_RE = re.compile(r"批准|已通过|提交|驳回|批注|转办|委派|知会")


def count_approval_entries(text: str) -> int:
    """统计审批单文本中的审批流程条数（动作词出现次数）。

    用途：平台 `workFlow/getCommentsById` 对部分历史单据返回
    「未获取到该流程的审批历史」（打印页审批日志为空表头），此计数写入
    台账报告，便于识别「平台无审批历史」的笔次（非工具漏采）。
    """
    if not text:
        return 0
    return len(_APPROVAL_ACTION_RE.findall(str(text)))


def build_approval_name(record: dict, amount: float) -> str:
    """审批单明细文件名：{单据编号}_{收款方}_{金额}元.pdf。"""
    doc_no = safe_filename(str(record.get("document_no", "")), 40)
    payee = safe_filename(str(record.get("payment_object_name", "")), 30)
    return f"{doc_no}_{payee}_{amount:.2f}元.pdf"


def parse_date(value) -> str:
    """日期值归一为 YYYY-MM-DD 文本；无法解析原样返回。"""
    s = str(value or "").strip()
    if not s:
        return ""
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return s


_JS_DATE_RE = re.compile(r"^([A-Za-z]{3})\s+(\d{1,2}),\s*(\d{4})")


def normalize_date_value(value) -> str:
    """bootstrapTable getData 原始日期值归一为 YYYY-MM-DD。

    getData 返回 JS Date 的英文 toString（"Sep 17, 2026 5:27:43 PM"），
    DOM 通道返回 "2026-09-17" 文本；两种通道统一走本函数。
    无法解析时原样返回（不静默丢值）。
    """
    s = str(value or "").strip()
    if not s:
        return ""
    m = _JS_DATE_RE.match(s)
    if m:
        try:
            return datetime.strptime(
                f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y"
            ).strftime("%Y-%m-%d")
        except ValueError:
            return s
    return parse_date(s)


# ── 台账列定义 ──

LEDGER_HEADERS: list[tuple[str, str, int]] = [
    ("seq", "序号", 6),
    ("document_no", "单据编号", 24),
    ("title", "付款流程标题", 34),
    ("payment_object_name", "付款对象", 26),
    ("business_source", "业务来源", 14),
    ("status", "状态", 10),
    ("applied_payment_amount", "付款金额(元)", 14),
    ("planned_payment_date", "计划付款日期", 13),
    ("actual_payment_date", "实际支付日期", 13),
    ("payment_no", "付款编号", 22),
    ("outgoing_account_name", "汇出账户名称", 26),
    ("outgoing_bank_account", "汇出银行账号", 20),
    ("applicant", "申请人", 10),
    ("document_maker", "制单人", 10),
    ("attribution_period", "付款费用归属周期", 22),
    ("approval_file", "审批单文件", 30),
]


def build_ledger_xlsx(
    rows: list[dict],
    out_path: Path,
    title_text: str,
    date_range_text: str,
) -> tuple[int, float]:
    """生成业主租金付款台账 Excel（样式参照 gen_combined_payment_ledger）。

    Args:
        rows: 台账行（字段名见 LEDGER_HEADERS，含 attribution_period）。
        out_path: 输出 xlsx 路径。
        title_text: 标题行文本。
        date_range_text: 副信息行文本。

    Returns:
        (笔数, 总金额)。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.properties import PageSetupProperties

    wb = Workbook()
    ws = wb.active
    ws.title = "业主租金付款台账"

    n_cols = len(LEDGER_HEADERS)
    last_col = get_column_letter(n_cols)

    title_font = Font(name="微软雅黑", bold=True, size=16, color="1F4E79")
    subtitle_font = Font(name="微软雅黑", size=10, color="595959")
    header_font = Font(name="微软雅黑", bold=True, size=11, color="FFFFFF")
    header_fill = PatternFill("solid", start_color="1F4E79", end_color="1F4E79")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin = Side(style="thin", color="B4C6E7")
    thin_border = Border(left=thin, right=thin, top=thin, bottom=thin)
    data_font = Font(name="微软雅黑", size=10)
    data_alignment = Alignment(vertical="center", wrap_text=True)
    center_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    right_alignment = Alignment(horizontal="right", vertical="center")
    even_fill = PatternFill("solid", start_color="EAF1FB", end_color="EAF1FB")
    summary_font = Font(name="微软雅黑", bold=True, size=11, color="1F4E79")
    summary_fill = PatternFill("solid", start_color="BDD7EE", end_color="BDD7EE")

    amount_idx = next(i for i, (f, _, _) in enumerate(LEDGER_HEADERS, 1)
                      if f == "applied_payment_amount")

    ws.merge_cells(f"A1:{last_col}1")
    c = ws.cell(row=1, column=1, value=title_text)
    c.font = title_font
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 32

    ws.merge_cells(f"A2:{last_col}2")
    c = ws.cell(row=2, column=1, value=date_range_text)
    c.font = subtitle_font
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 22

    HEADER_ROW = 3
    for col, (_, display, _) in enumerate(LEDGER_HEADERS, 1):
        cell = ws.cell(row=HEADER_ROW, column=col, value=display)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border
    ws.row_dimensions[HEADER_ROW].height = 30

    grand_total = 0.0
    row_no = HEADER_ROW + 1
    for i, row in enumerate(rows):
        fill = even_fill if i % 2 == 0 else PatternFill()
        for col, (field, _, _) in enumerate(LEDGER_HEADERS, 1):
            cell = ws.cell(row=row_no, column=col)
            cell.font = data_font
            cell.border = thin_border
            cell.fill = fill
            if field == "seq":
                cell.value = i + 1
                cell.alignment = center_alignment
            elif field == "applied_payment_amount":
                amt = to_float(row.get(field, 0))
                cell.value = amt
                cell.number_format = "#,##0.00"
                cell.alignment = right_alignment
                grand_total += amt
            else:
                cell.value = str(row.get(field, "") or "")
                cell.alignment = center_alignment if col in (6, 8, 9) else data_alignment
        ws.row_dimensions[row_no].height = 20
        row_no += 1

    summary_row = row_no
    if amount_idx > 1:
        ws.merge_cells(f"A{summary_row}:{get_column_letter(amount_idx - 1)}{summary_row}")
    c = ws.cell(row=summary_row, column=1, value="合计")
    c.font = summary_font
    c.fill = summary_fill
    c.alignment = Alignment(horizontal="right", vertical="center")
    c.border = thin_border
    c = ws.cell(row=summary_row, column=amount_idx, value=grand_total)
    c.font = summary_font
    c.fill = summary_fill
    c.alignment = right_alignment
    c.number_format = "#,##0.00"
    c.border = thin_border
    c = ws.cell(row=summary_row, column=amount_idx + 1,
                value=f"共 {len(rows)} 笔")
    c.font = summary_font
    c.fill = summary_fill
    c.alignment = center_alignment
    c.border = thin_border
    for col in range(1, n_cols + 1):
        cell = ws.cell(row=summary_row, column=col)
        if cell.value is None:
            cell.fill = summary_fill
            cell.border = thin_border
    ws.row_dimensions[summary_row].height = 26

    for col, (_, _, width) in enumerate(LEDGER_HEADERS, 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = f"A{HEADER_ROW + 1}"
    ws.auto_filter.ref = f"A{HEADER_ROW}:{last_col}{summary_row - 1}"

    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetupPr = PageSetupProperties(fitToPage=True)
    ws.print_title_rows = f"1:{HEADER_ROW}"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out_path))
    return len(rows), grand_total


def _cover_page_lines(payee: str, rows: list[dict], date_start: str,
                      date_end: str, total_amount: float) -> list[str]:
    """合订 PDF 封面文字行。"""
    end_text = date_end or "至今"
    return [
        "业主租金付款流程审批单合订",
        f"收款方：{payee}",
        f"实际支付期间：{date_start or '不限'} — {end_text}",
        f"单据数量：{len(rows)} 笔",
        f"合计金额：¥{total_amount:,.2f}",
        f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "口径：付款池会计·已审批完已付款（实际支付日期非空）",
    ]


def merge_approval_pdfs(
    items: list[tuple[str, Path]],
    out_path: Path,
    cover_lines: list[str],
) -> tuple[bool, int]:
    """按顺序合并审批单 PDF，并写入书签（每单一签）。

    Args:
        items: [(书签标题, PDF路径), ...] 按实际支付日期排序。
        out_path: 输出 PDF。
        cover_lines: 封面文字行；为空则不生成封面。

    Returns:
        (是否成功, 总页数)。
    """
    if not items:
        return False, 0
    try:
        import fitz
        out_doc = fitz.open()
        toc: list[list] = []
        try:
            if cover_lines:
                cover = out_doc.new_page(width=595, height=842)
                y = 120.0
                for i, line in enumerate(cover_lines):
                    size = 20 if i == 0 else 12
                    try:
                        cover.insert_text(
                            (80, y), line, fontsize=size,
                            fontname="china-s",
                            color=(0.12, 0.31, 0.48) if i == 0 else (0.2, 0.2, 0.2),
                        )
                    except Exception:
                        # china-s 不可用时退化为默认字体（可能不显示中文，不影响结构）
                        cover.insert_text((80, y), line, fontsize=size)
                    y += 60 if i == 0 else 30
            for label, pdf in items:
                start_page = out_doc.page_count + 1
                doc = open_pdf(pdf)
                try:
                    out_doc.insert_pdf(doc)
                finally:
                    doc.close()
                toc.append([1, label, start_page])
            out_doc.set_toc(toc)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_doc.save(str(out_path))
            return True, out_doc.page_count
        finally:
            out_doc.close()
    except Exception as e:
        log_error("合并审批单", f"{out_path.name}: {e}")
        return False, 0


# ── 主流程 ──


class OwnerRentLedger:
    """业主租金台账：查询 → 审批单下载 → 归属周期解析 → 台账 + 合订 PDF。"""

    def __init__(
        self,
        bm: BrowserManager,
        payee: str = DEFAULT_PAYEE,
        date_start: str = DEFAULT_DATE_START,
        date_end: str = DEFAULT_DATE_END,
        sources: list[str] | None = None,
        output_dir: Path | None = None,
        log_callback=None,
        stop_event=None,
    ) -> None:
        self._bm = bm
        self.payee = payee or DEFAULT_PAYEE
        self.date_start = date_start or DEFAULT_DATE_START
        self.date_end = date_end or DEFAULT_DATE_END
        self.sources = sources or list(POOL_SOURCES)
        self.out_root: Path = (Path(output_dir) if output_dir else config.OUTPUT_DIR) / "owner_rent"
        self.download_dir = self.out_root / DIR_APPROVALS
        self.log_callback = log_callback
        self.stop_event = stop_event

    # ── 基础设施 ──

    def _should_stop(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    def _log(self, msg: str) -> None:
        if self.log_callback:
            try:
                self.log_callback(msg)
                return
            except Exception as e:
                log_error("日志回调异常", e)
        log_console(msg, "租金台账")

    # ── 阶段一：查询付款池会计 ──

    async def _apply_source_filter(self, source: str) -> bool:
        """导航到付款池会计并按「实际支付日期范围 + 单个业务来源」执行查询。

        每个来源查询前重新导航菜单，清除上一来源的残留弹窗/状态
        （与 download_payments.extract_source_records 同口径）。
        """
        df = DataFilter(self._bm)
        try:
            nav = Navigator(self._bm)
            await nav.go_to_pending_payment_pool()
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        except Exception as e:
            log_error("重新导航", e)

        await df.reset_filter()
        await asyncio.sleep(config.UI_SHORT_WAIT)
        if not await df.set_date_range(self.date_start, self.date_end):
            log_error("查询", f"来源 {source}: 实际支付日期范围设置失败")
            return False
        if not await df.set_business_source(source):
            log_error("查询", f"来源 {source}: 业务来源设置失败")
            return False
        if not await df.apply_filter():
            log_error("查询", f"来源 {source}: 查询执行失败")
            return False
        return True

    async def _get_list_frame(self):
        """获取付款池会计列表所在 iframe（fin_index），失败返回 None。"""
        page = await self._bm.get_page()
        for _ in range(20):
            frame = page.frame(url=lambda url: url and _LIST_FRAME_MARK in url)
            if frame:
                return frame
            await asyncio.sleep(config.UI_RENDER_WAIT)
        return None

    async def extract_source_records_fast(self, source: str) -> list[dict] | None:
        """快速通道：bootstrapTable getData 原始 JSON 一次取全量记录。

        Returns:
            目标收款方已付款记录列表；返回 None 表示关键字段缺失或异常，
            调用方回退 DOM 通道（DataExtractor 逐格读取）。
        """
        if not await self._apply_source_filter(source):
            return None
        frame = await self._get_list_frame()
        if frame is None:
            log_error("快速通道", f"{source}: 未找到列表 iframe，回退 DOM 通道")
            return None
        try:
            raw = await frame.evaluate("""() => {
                const table = $('#payment_table');
                if (table.length && typeof table.bootstrapTable === 'function') {
                    return table.bootstrapTable('getData') || [];
                }
                return [];
            }""")
        except Exception as e:
            log_error("快速通道", f"{source}: getData 失败，回退 DOM 通道: {e}")
            return None
        if not raw:
            return []

        records: list[dict] = []
        for row in raw:
            if not isinstance(row, dict):
                log_error("快速通道", f"{source}: 原始行非对象，回退 DOM 通道")
                return None
            rec: dict = {}
            for internal, raw_key in _RAW_FIELD_MAP.items():
                v = row.get(raw_key, "")
                if v is None:
                    v = ""
                rec[internal] = normalize_date_value(v) if internal in _RAW_DATE_FIELDS else v
            # 关键字段缺失 → 映射不可靠，整体回退 DOM 通道
            if not rec.get("document_no") or not rec.get("payment_object_name") \
                    or not rec.get("actual_payment_date"):
                log_error("快速通道", f"{source}: 关键字段缺失，回退 DOM 通道")
                return None
            records.append(rec)

        kept = filter_rent_records(records, self.payee)
        self._log(f"  {source}: 快速通道 {len(records)} 条，命中 {self.payee} "
                  f"已付款 {len(kept)} 条")
        return kept

    async def extract_source_records(self, source: str) -> list[dict]:
        """DOM 通道：筛选单个业务来源并分页提取全量记录（DataExtractor 逐格读取）。

        快速通道（extract_source_records_fast）不可用时的回退实现。
        """
        extractor = DataExtractor(self._bm)

        if not await self._apply_source_filter(source):
            return []

        records = await extractor.get_all_records()
        # DOM 行不带 sourceDocumentType/Id 以外的原始字段时不影响台账
        # （get_page_records 已合并 sourceDocumentType/Id/Num/paymentId）
        kept = filter_rent_records(records, self.payee)
        self._log(f"  {source}: DOM 通道 {len(records)} 条，命中 {self.payee} 已付款 "
                  f"{len(kept)} 条")
        return kept

    # ── 阶段二：审批单 + 归属周期 ──

    async def _print_approval_with_log(
        self, source_url: str, doc_no: str, save_path: str,
    ) -> bool:
        """打印付款流程审批表，并等待审批日志行渲染完成后再出 PDF。

        背景：`common_print_approval_history` 打印页的审批日志表由 JS 异步
        渲染，batch_export_v5.print_approval_history 的固定等待对部分单据
        会打出「空表头」（实测 14 笔中 8 笔）。这里在其等待策略基础上追加
        「定位审批日志表格 → 轮询等待 tbody 行出现」（最多约 12s），
        行出现或超时后再 settle 打印；日志表确实无行的老单据不受影响
        （只多等一个轮询周期）。

        Args:
            source_url: 详情页 URL（打印页 src 参数）。
            doc_no: 单据编号（documentNum 参数）。
            save_path: 输出 PDF 路径。

        Returns:
            是否成功打印且文件非空。
        """
        page = await self._bm.get_page()
        from urllib.parse import quote
        print_url = (f"{config.FSSC_BASE_URL}/page/common/common_print_approval_history"
                     f"?src={quote(source_url)}&documentNum={doc_no}")
        print_page = None
        try:
            print_page = await page.context.new_page()
            await print_page.goto(print_url, wait_until="domcontentloaded",
                                  timeout=config.DEFAULT_TIMEOUT_MS)
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            try:
                await print_page.wait_for_load_state(
                    "networkidle", timeout=config.DEFAULT_TIMEOUT_MS)
            except Exception:
                pass
            # 等待审批日志表格行渲染（表头含「审批人/审批结果」的 table）
            waited = 0
            for _ in range(12):
                try:
                    rows = await print_page.evaluate("""() => {
                        const tables = Array.from(document.querySelectorAll('table'));
                        for (const t of tables) {
                            const txt = t.innerText || '';
                            if (txt.includes('审批人') && txt.includes('审批结果')) {
                                return t.querySelectorAll('tbody tr').length;
                            }
                        }
                        return -1;
                    }""")
                    if rows > 0:
                        waited = rows
                        break
                except Exception as e:
                    log_debug("审批日志行等待", f"{doc_no}: {e}")
                    break
                await asyncio.sleep(1)
            if waited:
                log_debug("审批日志已渲染", f"{doc_no}: {waited} 行")
            else:
                log_debug("审批日志行等待", f"{doc_no}: 未探到行（表空或选择器未命中）")
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            await print_page.pdf(path=save_path, format="A4", print_background=True)
            return Path(save_path).exists() and Path(save_path).stat().st_size > 0
        except Exception as e:
            log_error("打印审批表（等日志）", f"{doc_no}: {e}")
            return False
        finally:
            if print_page is not None:
                try:
                    await print_page.close()
                except Exception as e:
                    log_error("打印页关闭", e)

    async def process_one(self, record: dict, index: int, total: int) -> dict:
        """处理单条记录（对齐 download_payments 主流程的合同付款单链路）。

        步骤：打开详情 → 打印付款流程审批表（等审批日志渲染）→ 下载详情页
        附件（发票/合同/补充协议）→ 页指纹去重 + 发票内容去重 → 按
        「审批表 → 发票 → 其他附件 → 立项合同」排序合并为单个 PDF →
        解析归属周期。产出即「付款流程审批单 + 全套附件」合订件。
        """
        doc_no = str(record.get("document_no", "")).strip()
        amount = to_float(record.get("applied_payment_amount", ""))
        result = {
            "document_no": doc_no,
            "business_source": str(record.get("business_source", "")),
            "status": "failed",
            "title": "",
            "amount": amount,
            "payee": str(record.get("payment_object_name", "")),
            "actual_pay_date": parse_date(record.get("actual_payment_date", "")),
            "approval_pdf": "",
            "attribution_period": "",
            "attribution_label": "",
            "attachments": 0,
            "pages": 0,
            "approval_entries": 0,
            "errors": [],
        }
        if not doc_no:
            result["errors"].append("缺少单据编号")
            return result
        if self._should_stop():
            result["status"] = "skipped"
            return result

        self._log(f"[{index}/{total}] {doc_no} | {result['payee'][:16]} | {amount:.2f}元 "
                  f"| {result['actual_pay_date']}")

        exporter = BatchExporterV5(self._bm)
        # 幂等：合订件已存在且非空则跳过「打开详情+打印+下载」（重跑只重建台账/合订）
        try:
            rec_dir = resolve_under(self.download_dir, f"{doc_no}")
        except ValueError as e:
            result["errors"].append(f"非法单据编号: {e}")
            return result
        approval_pdf = rec_dir / build_approval_name(record, amount)
        meta_path = rec_dir / f"{doc_no}_meta.json"
        if approval_pdf.exists() and approval_pdf.stat().st_size > 0:
            result["approval_pdf"] = str(approval_pdf)
            result["status"] = "completed"
            result["pages"] = get_page_count(approval_pdf)
            merged_text = extract_pdf_text(approval_pdf)
            period, label = parse_attribution_period(
                merged_text, str(record.get("reimbursement_remark", "") or ""))
            result["attribution_period"] = period or "未识别"
            result["attribution_label"] = label
            # 审批日志条数以处理时落盘的 meta 为准（合订件含附件文本，
            # 直接统计会把附件里的审批类字样算进来）
            if meta_path.exists():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    result["approval_entries"] = int(meta.get("approval_entries", 0))
                    result["attachments"] = int(meta.get("attachments", 0))
                except Exception as e:
                    log_error("读取 meta", f"{doc_no}: {e}")
            self._log(f"  合订件已存在，跳过: {approval_pdf.name}"
                      f"（{result['pages']}页，归属周期: {result['attribution_period']}）")
            return result

        parts_dir = rec_dir / "_parts"
        try:
            detail = await exporter.open_detail(doc_no)
            if not detail:
                result["errors"].append("打开详情页失败")
                return result
            frame = detail["detail_frame"]
            url = detail["detail_url"]

            title = await exporter.extract_detail_title(frame)
            result["title"] = title or str(record.get("reimbursement_remark", "") or "")

            parts_dir.mkdir(parents=True, exist_ok=True)
            rec_dir.mkdir(parents=True, exist_ok=True)

            files: list[Path] = []

            # 1. 付款流程审批表（等审批日志渲染）
            form_pdf = parts_dir / f"{doc_no}_付款流程审批表.pdf"
            if await self._print_approval_with_log(url, doc_no, str(form_pdf)):
                files.append(form_pdf)
                result["approval_entries"] = count_approval_entries(
                    extract_pdf_text(form_pdf))
                if result["approval_entries"] == 0:
                    self._log(f"    ⚠ {doc_no} 平台无审批历史"
                              f"（getCommentsById 返回未获取到该流程的审批历史）")

            # 2. 详情页附件（发票/合同/补充协议等，与主流程同链路）
            try:
                atts = await exporter.extract_attachments(frame, doc_no)
                if atts:
                    # 同步下载放线程池执行，避免阻塞事件循环（P0-3）
                    att_paths = await asyncio.to_thread(
                        exporter.download_attachments, atts, str(parts_dir), url)
                    files.extend(Path(p) for p in att_paths)
                    result["attachments"] = len(att_paths)
            except Exception as e:
                log_error(f"附件下载 {doc_no}", e)

            # 3. 关闭详情（切回列表页签，防遮挡后续）
            await self._ensure_detail_closed(exporter)

            # 4. 去重 + 排序（复用主流程算法）
            files = [f for f in files if f.exists() and f.stat().st_size > 0]
            if not files:
                result["errors"].append("无任何文件可合并")
                return result
            files = deduplicate_by_content(files)
            invoices = [f for f in files if _is_invoice_file(f)]
            if len(invoices) > 1:
                uniq, removed = _dedupe_invoices_by_content(invoices)
                if removed:
                    others = [f for f in files if not _is_invoice_file(f)]
                    files = others + uniq
            # 审批表置首，其余按「发票 → 其他 → 立项合同」排
            form_first = [f for f in files if "审批表" in f.name]
            rest = _sort_files_for_merge([f for f in files if "审批表" not in f.name])
            files = form_first + rest

            # 5. 合并为合订件（原子写：.part → 改名，防半截文件被幂等误判）
            tmp_pdf = approval_pdf.with_name(approval_pdf.name + ".part")
            skipped_files: list[Path] = []
            ok, pages = _merge_pdfs_util(files, tmp_pdf, skipped=skipped_files)
            if not ok:
                kept = PaymentDownloader._preserve_unmergeable(
                    files, rec_dir, force=files)
                note = f"（附件已另存 {len(kept)} 个）" if kept else ""
                result["errors"].append(f"合并 PDF 失败{note}")
                try:
                    if tmp_pdf.exists():
                        tmp_pdf.unlink()
                except OSError:
                    pass
                return result
            os.replace(str(tmp_pdf), str(approval_pdf))
            result["approval_pdf"] = str(approval_pdf)
            result["status"] = "completed"
            result["pages"] = pages

            # 落盘处理元数据（审批日志条数以审批表单件为准；幂等重跑时读它，
            # 避免把合订件里附件文本的审批类字样统计进来）
            try:
                meta_path.write_text(json.dumps({
                    "approval_entries": result["approval_entries"],
                    "attachments": result["attachments"],
                    "pages": pages,
                }, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as e:
                log_error("写 meta", f"{doc_no}: {e}")

            # 6. 未能并入 PDF 的附件（xlsx/zip/转换失败的 Word）随合订件保留
            kept = PaymentDownloader._preserve_unmergeable(
                files, rec_dir, force=skipped_files)
            if kept:
                self._log(f"    另存未合并附件 {len(kept)} 个")

            # 7. 归属周期从合订件全文解析
            period, label = parse_attribution_period(
                extract_pdf_text(approval_pdf), title)
            result["attribution_period"] = period or "未识别"
            result["attribution_label"] = label
            if not period:
                self._log(f"    ⚠ {doc_no} 未解析到付款费用归属周期")
            self._log(f"    → {pages}页合订（审批表+{result['attachments']}附件）✅")
        except Exception as e:
            log_error(f"处理 {doc_no}", e)
            result["errors"].append(str(e))
        finally:
            # 清理中间件目录（删除前二次校验仍在 rec_dir 内）
            try:
                import shutil
                rec_resolved = rec_dir.resolve()
                parts_resolved = parts_dir.resolve()
                if parts_dir.exists() and rec_resolved in parts_resolved.parents:
                    shutil.rmtree(parts_dir, ignore_errors=True)
            except Exception as e:
                log_error("清理中间件目录", e)
        return result

    async def _ensure_detail_closed(self, exporter: BatchExporterV5) -> None:
        """确保详情关闭并切回列表页签（复用 download_payments v3.9 修复思路）。

        平台会把详情开成 Bootstrap 页签，active 时列表按钮全部 hidden；
        layer/layer.closeAll 与 iframe 移除都管不到页签，须点回列表页签。
        """
        page = await self._bm.get_page()
        try:
            await exporter.close_detail()
        except Exception as e:
            log_error("关闭详情页", e)
        await asyncio.sleep(config.UI_RENDER_WAIT)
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
                log_debug("详情关闭", "已点回列表页签")
                await asyncio.sleep(config.UI_RENDER_WAIT)
        except Exception as e:
            log_error("切回列表页签", e)

    async def _recover_source_list(self, source: str) -> None:
        """详情打开失败后的页面恢复（切页签 + 重新导航 + 重设筛选）。"""
        try:
            page = await self._bm.get_page()
            try:
                await page.evaluate("""() => {
                    const links = Array.from(document.querySelectorAll('.nav-link, [role=tab]'));
                    const list = links.find(x => (x.innerText || '').includes('付款池会计'));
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
            await df.set_date_range(self.date_start, self.date_end)
            await df.set_business_source(source)
            await df.apply_filter()
            log_debug("恢复页面状态", f"{source} 已重设筛选")
        except Exception as e:
            log_error("恢复页面状态异常", e)

    # ── 主流程 ──

    async def _process_source(self, source: str) -> tuple[list[dict], list[tuple[str, Path]]]:
        """查询单个来源并立即逐条处理（列表保持加载，open_detail 才能定位单据）。

        Returns:
            (台账行列表, [(书签标题, 审批单PDF), ...])。
        """
        rows: list[dict] = []
        items: list[tuple[str, Path]] = []
        self._log(f"─── 业务来源: {source} ───")
        try:
            recs = await self.extract_source_records_fast(source)
            if recs is None:
                recs = await self.extract_source_records(source)
        except Exception as e:
            log_error(f"查询 {source}", e)
            return rows, items
        if not recs:
            return rows, items

        total = len(recs)
        self._log(f"  开始下载付款流程审批单（{total} 条）…")
        for i, rec in enumerate(recs, 1):
            if self._should_stop():
                self._log(f"收到停止请求，中断 {source} 剩余记录")
                break
            doc_no = str(rec.get("document_no", "")).strip()
            try:
                r = await self.process_one(rec, i, total)
            except Exception as e:
                log_error(f"记录 {doc_no} 处理异常", e)
                r = {"document_no": doc_no, "status": "failed",
                     "errors": [str(e)], "approval_pdf": "",
                     "attribution_period": "", "amount": 0.0}
            if r["status"] == "failed" and any(
                    "打开详情页失败" in e for e in r["errors"]):
                self._log(f"  {doc_no} 详情打开失败，恢复页面后重试一次")
                await self._recover_source_list(source)
                try:
                    r = await self.process_one(rec, i, total)
                except Exception as e2:
                    log_error(f"记录 {doc_no} 重试异常", e2)

            amount = to_float(rec.get("applied_payment_amount", ""))
            pdf = Path(r.get("approval_pdf", "")) if r.get("approval_pdf") else None
            rows.append({
                "document_no": doc_no,
                "title": r.get("title", "") or str(rec.get("reimbursement_remark", "") or ""),
                "payment_object_name": str(rec.get("payment_object_name", "")),
                "business_source": str(rec.get("business_source", "")),
                "status": str(rec.get("status", "")),
                "applied_payment_amount": amount,
                "planned_payment_date": parse_date(rec.get("planned_payment_date", "")),
                "actual_payment_date": parse_date(rec.get("actual_payment_date", "")),
                "payment_no": str(rec.get("payment_no", "")),
                "outgoing_account_name": str(rec.get("outgoing_account_name", "")),
                "outgoing_bank_account": str(rec.get("outgoing_bank_account", "")),
                "applicant": str(rec.get("applicant", "")),
                "document_maker": str(rec.get("document_maker", "")),
                "attribution_period": r.get("attribution_period", "") or "未识别",
                "approval_file": pdf.name if pdf else "",
                # 合订件质检字段（审批日志条数/附件数/页数）
                "approval_entries": int(r.get("approval_entries", 0) or 0),
                "attachments": int(r.get("attachments", 0) or 0),
                "pages": int(r.get("pages", 0) or 0),
            })
            if pdf and pdf.exists() and pdf.stat().st_size > 0:
                items.append((f"{parse_date(rec.get('actual_payment_date', ''))} "
                              f"{doc_no} {amount:,.2f}元", pdf))
        return rows, items

    async def run(self) -> dict:
        """主流程：逐来源查询+处理 → 台账 → 合订 PDF → 报告。

        逐来源处理的原因：BatchExporterV5.open_detail 从**当前列表页**
        bootstrapTable 数据定位单据（sourceDocumentType/Id），必须先查该来源、
        再处理该来源命中的记录，不能先全部查完再统一处理。
        """
        self.download_dir.mkdir(parents=True, exist_ok=True)
        rows: list[dict] = []
        items: list[tuple[str, Path]] = []
        completed = 0
        failed = 0
        for source in self.sources:
            if self._should_stop():
                self._log("收到停止请求，中断后续来源")
                break
            src_rows, src_items = await self._process_source(source)
            rows.extend(src_rows)
            items.extend(src_items)
            completed += sum(1 for r in src_rows if r["approval_file"])
            failed += sum(1 for r in src_rows if not r["approval_file"])

        if not rows:
            self._log(f"未查询到 {self.payee} 的已付款记录")
            return {"records": 0, "results": [], "report": None}

        rows.sort(key=lambda r: r.get("actual_payment_date", ""))
        items.sort(key=lambda it: it[0])

        ledgers = self.out_root / "台账"
        ledgers.mkdir(parents=True, exist_ok=True)
        period_text = f"{self.date_start or '不限'}_{self.date_end or '至今'}"
        xlsx_path = ledgers / f"业主租金付款台账_{safe_filename(self.payee, 24)}_{period_text}.xlsx"

        source_strs: dict[str, list] = {}
        for row in rows:
            source_strs.setdefault(row["business_source"], [0, 0.0])
            source_strs[row["business_source"]][0] += 1
            source_strs[row["business_source"]][1] += row["applied_payment_amount"]
        src_summary = "；".join(
            f"{k}: {v[0]}笔/¥{v[1]:,.2f}" for k, v in sorted(source_strs.items()))
        count, total_amount = build_ledger_xlsx(
            rows, xlsx_path,
            f"业主租金付款台账（{self.payee}）",
            f"口径：付款池会计·已审批完已付款（实际支付日期非空）｜实际支付期间："
            f"{self.date_start or '不限'} — {self.date_end or '至今'}｜{src_summary}",
        )

        merged_path = ledgers / (
            f"{safe_filename(self.payee, 24)}_付款流程审批单合订_{period_text}.pdf")
        ok, pages = merge_approval_pdfs(
            items, merged_path,
            _cover_page_lines(self.payee, rows, self.date_start,
                              self.date_end, total_amount),
        )

        report = {
            "payee": self.payee,
            "date_start": self.date_start,
            "date_end": self.date_end or "至今",
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_records": len(rows),
            "completed": completed,
            "failed": failed,
            "period_unresolved": sum(
                1 for row in rows if row["attribution_period"] == "未识别"),
            "total_amount": total_amount,
            "ledger_xlsx": str(xlsx_path),
            "merged_pdf": str(merged_path) if ok else "",
            "merged_pages": pages,
            "attachment_total": sum(row.get("attachments", 0) for row in rows),
            "approval_log_total": sum(row.get("approval_entries", 0) for row in rows),
            "no_approval_log": sum(
                1 for row in rows if not row.get("approval_entries")),
            "rows": rows,
        }
        report_path = ledgers.parent / "台账报告.json"
        report_path = resolve_under(report_path.parent, report_path.name)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        with Path(report_path).open("w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        report["report"] = str(report_path)

        self._log("=" * 56)
        self._log(f"台账: {xlsx_path}（{count} 笔 / ¥{total_amount:,.2f}）")
        self._log(f"审批单合订: {merged_path}（{pages} 页 / {len(items)} 单）" if ok
                  else "审批单合订: 失败或无审批单")
        self._log(f"归属周期未识别: {report['period_unresolved']} 条")
        self._log(f"审批单附件合计: {report['attachment_total']} 个；"
                  f"审批日志合计: {report['approval_log_total']} 条"
                  f"（其中 {report['no_approval_log']} 笔平台无审批历史）")
        self._log(f"报告: {report_path}")
        self._log("=" * 56)
        return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="业主租金付款台账 + 付款流程审批单合订（FSSC 付款池会计）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--payee", type=str, default=DEFAULT_PAYEE,
                        help=f"租金收款方关键词（默认 {DEFAULT_PAYEE}）")
    parser.add_argument("--date-start", type=str, default=DEFAULT_DATE_START,
                        help=f"实际支付日期起（默认 {DEFAULT_DATE_START}）")
    parser.add_argument("--date-end", type=str, default=DEFAULT_DATE_END,
                        help="实际支付日期止（默认空=至今）")
    parser.add_argument("--sources", type=str, default=None,
                        help="业务来源，逗号分隔（默认全部付款池来源）")
    parser.add_argument("--output-dir", type=str, default=None,
                        help="输出根目录（默认 config.OUTPUT_DIR）")
    parser.add_argument("--username", type=str, default=None,
                        help="登录用户名（默认 .env USERNAME）")
    parser.add_argument("--password", type=str, default=None,
                        help="登录密码（默认 .env PASSWORD）")
    parser.add_argument("--headless", action="store_true", default=False,
                        help="无头模式")
    parser.add_argument("--debug", action="store_true", default=False,
                        help="开启 DEBUG 日志")
    return parser.parse_args(argv)


async def main_async(args: argparse.Namespace) -> dict:
    config.ensure_directories()
    if getattr(args, "debug", False):
        from logger import enable_debug_logging
        log_console(f"DEBUG 日志: {enable_debug_logging()}", "租金台账")
    bm = BrowserManager(headless=getattr(args, "headless", False))
    await bm.start()
    try:
        auth = AuthManager(bm, username=args.username, password=args.password)
        if not await auth.login():
            log_error("租金台账", "登录失败")
            return {}
        nav = Navigator(bm, username=args.username, password=args.password)
        if not await nav.navigate_to_target():
            log_error("租金台账", "导航到付款池会计失败")
            return {}
        sources = None
        if getattr(args, "sources", None):
            sources = [s.strip() for s in args.sources.split(",") if s.strip()]
        ledger = OwnerRentLedger(
            bm,
            payee=args.payee,
            date_start=args.date_start,
            date_end=args.date_end,
            sources=sources,
            output_dir=Path(args.output_dir) if args.output_dir else None,
        )
        return await ledger.run()
    finally:
        await bm.close()


def main() -> None:
    args = parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
