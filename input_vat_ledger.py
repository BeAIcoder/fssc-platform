# -*- coding: utf-8 -*-
"""进项抵扣对账工具 - input_vat_ledger.py
=======================================

从 FSSC 提取两路进项发票，合并为一个可打印 PDF，并按项目生成
「进项抵扣对账台账」Excel：

1. 发票补录单（独立查询页，status=APPROVED，制单/审批日期窗口内）
   的进项发票——复用 invoice_supplement 的查询页链路；
2. 付款池会计（已审批完已通过：状态剔除作废/驳回/撤销/审批中等）单据
   涉及的运输发票与可抵扣进项发票——复用付款池 fast lane（bootstrapTable
   getData，_RAW_FIELD_MAP 承自 owner_rent_ledger）。

日期口径
--------
默认窗口 2026-09-01 起（--date-start）。服务端按「制单日期/申请日期」
筛选并放宽 --lookback-days（默认 60 天）以覆盖「早制单、晚审批」的单据；
每条单据再取审批日志的完成时间（详情 DOM 或 /workFlow/getCommentsById），
保留规则：制单日期 ≥ 窗口起点 **或** 审批完成时间 ≥ 窗口起点。
发票补录单平台只支持制单日期筛选，审批完成时间从详情审批日志取。

字段来源
--------
- 发票 PDF 文本层（invoice_pdf_parser.parse_invoice_pdf）：发票号码/
  开票日期/销售方/金额三元组/税率/发票类型（2026-09-28 用 8 月真实
  发票校准，8/8 全对）；
- 详情页明细表（表头同义词驱动扫描）：发票类型/到票金额/税率/税额/
  不含税金额（补录单「到票明细」）——金额以发票 PDF 为准，明细表补缺；
- 扫描件（无文本层）字段留空并标「需人工核对」，仍并入打印 PDF。

可抵扣判定（v1 口径，未纳入明细见台账「未纳入」页与报告）
    发票类型含「专用」或 运输/货运发票 → 可抵扣；其余普票不纳入
    （--include-all 可全部纳入并标注）。

复用内核
--------
auth / navigator / filter / batch_export_v5 / invoice_supplement /
download_payments（附件下载、内容去重）/ owner_rent_ledger（fast lane
字段映射、日期归一）/ utils.pdf_utils / utils.ledger_utils

用法
----
    python input_vat_ledger.py                     # 默认 2026-09-01 起
    python input_vat_ledger.py --date-start 2026-09-01 --date-end 2026-09-30
    python input_vat_ledger.py --skip-pool         # 只跑发票补录单
    python input_vat_ledger.py --sources 合同付款单,付款单
    python input_vat_ledger.py --headless --debug
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from auth import AuthManager
from batch_export_v5 import BatchExporterV5
from browser_manager import BrowserManager
from data_extractor import DataExtractor
from filter import DataFilter
from invoice_pdf_parser import (
    KNOWN_BUYER_TAXIDS,
    classify_deductible,
    is_ticket_page_text,
    is_transport_text,
    parse_invoice_pdf,
    parse_supplement_form_text,
    validate_amounts,
)
from debug_trace import DebugRun
from invoice_supplement import (
    BUSINESS_SOURCE as SUPP_SOURCE,
    InvoiceSupplementDownloader,
    row_make_date,
    row_to_record,
)
from logger import log_console, log_debug, log_error
from navigator import Navigator
from owner_rent_ledger import (
    RAW_DATE_FIELDS,
    RAW_FIELD_MAP,
    normalize_date_value,
)
from download_payments import (
    _is_invoice_file,
)
from utils.ledger_utils import resolve_under, safe_filename, to_float
from utils.pdf_utils import get_page_count, merge_pdfs as _merge_pdfs_util

# ── 拆分回挂（2026-10-01）：附件发票判定/文本提取已拆至 input_vat_file_probe，
# 此处导入保持对外接口不变（dev/ 与 tests/ 均从本模块导入这些名字）。
from input_vat_file_probe import (  # noqa: F401
    INVOICE_FILE_KEYWORDS,
    _IMAGE_EXTS,
    _IMAGE_INVOICE_MARKERS,
    _NON_INVOICE_NAME_KEYWORDS,
    _NON_INVOICE_TEXT_MARKERS,
    _is_invoice_like,
    _pdf_first_page_text,
    extract_file_text_for_parse,
    is_invoice_like_by_content,
    normalize_for_match,
    parse_any_invoice_file,
)

# ── 常量 ──

#: 默认窗口起点（用户口径：2026.9.1 起审批的进项）
DEFAULT_DATE_START = "2026-09-01"
DEFAULT_DATE_END = ""

#: 服务端查询窗口放宽天数（覆盖「早制单、晚审批」单据）
DEFAULT_LOOKBACK_DAYS = 60

#: 付款池默认业务来源（TARGET_SOURCES 去掉发票补录单——其走独立查询页）
POOL_SOURCES = [
    "差旅报销单",
    "业务招待报销单",
    "合同付款单",
    "合同分摊付款单",
    "付款单",
    "薪酬付款单",
    "资金划拨单",
]

#: 无效状态关键词（付款池状态列剔除）。
#: 用户口径「付款成功」= 状态已完成付款/入账且非作废类；
#: 兼容平台不同措辞（已入账/已付款/已完成/已支付/付款成功）。
_VOID_STATUS_KEYWORDS = ("作废", "驳回", "撤销", "退回", "审批中", "待审批",
                         "待提交", "草稿", "暂存", "失败", "退票", "未支付",
                         "待支付")

#: 进项抵扣范围关键词（用户口径：专用发票、汽车票、火车票、飞机行程单、
#: 住宿专票、采购专用发票 —— 即专票 + 旅客运输票据）
DEDUCT_INVOICE_HINT = ("专用发票", "专票", "汽车票", "火车票", "行程单",
                       "航空", "运输", "住宿")

#: 发票类附件的 URL/名称特征（补充关键词判定）
INVOICE_URL_HINTS = ("invoice", "fapiao", "ticket", "air", "rail", "travel")

#: 图片类发票扩展名 / 发票文件名与非发票名关键词：见 input_vat_file_probe（已拆分回挂）

#: 详情页明细表头同义词（canonical 字段 → 表头候选，专有列在前）
_HEADER_SYNONYMS: dict[str, tuple[str, ...]] = {
    "invoice_no": ("发票号码", "全电发票号码", "发票号", "票据号码"),
    "invoice_date": ("开票日期", "发票日期"),
    "invoice_type": ("发票类型", "发票种类", "票种"),
    "amount_total": ("价税合计", "到票金额", "含税金额", "发票金额"),
    "amount_tax": ("税额", "进项税额", "可抵扣税额", "抵扣税额"),
    "amount_no_tax": ("不含税金额",),
    "tax_rate": ("税率/征收率", "税率", "征收率"),
    "seller_name": ("销售方名称", "销售方单位名称", "销售方单位名",
                    "销货单位", "销方名称", "销售单位", "销售方"),
    "goods_name": ("货物或应税劳务、服务名称", "货物名称", "项目名称",
                   "品名", "费用项"),
    "remark": ("备注",),
}

#: 付款池 getData 原始行补充字段（owner_rent 映射未含的；成本中心用于项目归属，
#: update_date/gl_date 为审批完成时间兜底——实测 2026-09-28：
#: 部分单据平台无审批历史（getCommentsById 报错、打印页空表），
#: 列表行 updateDate≈最后审批时刻、glDate=入账日期，是唯一可靠来源）
_EXTRA_RAW_FIELDS: dict[str, str] = {
    "cost_center": "costCenterName",
    "remarks": "remarks",
    "payment_status": "paymentStatusName",
    "update_date": "updateDate",
    "gl_date": "glDate",
}

#: 行内「审批完成时间」候选字段（行数据形态，按优先级：最后更新 → 入账）
_APPROVAL_TIME_ROW_KEYS = ("updateDate", "update_date", "glDate", "gl_date")


def row_approval_time(row: dict) -> str:
    """从行数据取审批完成时间（epoch 毫秒/日期串混合形态）。

    优先 updateDate（最后更新≈审批完成时刻），其次 glDate（入账日期）。
    返回 YYYY-MM-DD HH:MM:SS；取不到返回空串。
    """
    for key in _APPROVAL_TIME_ROW_KEYS:
        if key not in row:
            continue
        v = row.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            n = float(v)
            if 946684800000 <= n <= 4102444800000:
                try:
                    return datetime.fromtimestamp(n / 1000).strftime(
                        "%Y-%m-%d %H:%M:%S")
                except (ValueError, OSError, OverflowError):
                    continue
        elif isinstance(v, str) and v.strip():
            s = v.strip()
            if _TIMESTAMP_RE.match(s):
                return s[:19]
            norm = normalize_date_value(s)
            if _DATE_PREFIX_RE.match(norm):
                return norm + " 00:00:00" if len(norm) == 10 else norm[:19]
    return ""

_TIMESTAMP_RE = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")

# ── 台账列（用户指定 8 列在前，备查列在后） ──

LEDGER_HEADERS: list[tuple[str, str, int]] = [
    ("seq", "序号", 6),
    ("invoice_no", "发票号码", 24),
    ("tax_rate", "税率", 10),
    ("amount_tax", "发票可抵税额(元)", 15),
    ("amount_total", "发票含税金额(元)", 16),
    ("amount_no_tax", "不含税金额(元)", 15),
    ("seller_name", "销售方单位名", 34),
    ("invoice_date", "开票日期", 12),
    ("invoice_kind", "票据种类", 14),
    ("invoice_type", "发票类型", 22),
    ("transport", "运输发票", 8),
    ("business_source", "来源单据类型", 14),
    ("source_doc_no", "来源单据编号", 22),
    ("source_date", "付款/补录日期", 13),
    ("project", "项目", 14),
    ("remark", "备注", 26),
]

_AMOUNT_FIELDS = ("amount_total", "amount_tax", "amount_no_tax")


# ── 详情页 DOM 解析（表头同义词驱动的明细表扫描） ──

_TABLE_SCAN_JS = """() => {
    const out = [];
    document.querySelectorAll('table').forEach((t, ti) => {
        const trs = Array.from(t.querySelectorAll('tr'));
        if (!trs.length) return;
        const rows = trs.map(tr =>
            Array.from(tr.querySelectorAll('th,td'))
                .map(c => (c.innerText || c.textContent || '').trim()))
            .filter(r => r.length);
        const cols = Math.max(0, ...rows.map(r => r.length));
        if (cols < 2 || cols > 40) return;
        out.push({ti: ti, rows: rows});
    });
    return out;
}"""


async def extract_detail_tables(frame) -> list[list[list[str]]]:
    """提取详情页全部表格的行列文本（过度抓取由表头映射过滤）。

    JS 返回 [{ti, rows}]；此处解包为 rows（行→列→单元格文本），
    与 map_header_row / map_detail_invoice_rows 的入参口径一致。
    """
    try:
        tables = await asyncio.wait_for(frame.evaluate(_TABLE_SCAN_JS),
                                        timeout=30)
    except Exception as e:
        log_error("详情表格扫描", e)
        return []
    out: list[list[list[str]]] = []
    for t in tables or []:
        rows = t.get("rows") if isinstance(t, dict) else t
        if isinstance(rows, list) and rows:
            out.append(rows)
    return out


def map_header_row(rows: list[list[str]]) -> tuple[int, dict[int, str]] | None:
    """在一张表里定位表头行 → {列号: canonical字段}。

    命中 >= 2 个已知字段（且至少含金额/号码/销售方之一的实义字段）
    才视为发票明细表。金额类通用表头「金额」只在无「不含税金额」列时兜底。
    """
    best: tuple[int, dict[int, str]] | None = None
    for ri, row in enumerate(rows[:8]):
        col_map: dict[int, str] = {}
        for ci, cell in enumerate(row):
            header = (cell or "").strip().replace("\n", "")
            if not header:
                continue
            for field, syns in _HEADER_SYNONYMS.items():
                if field in col_map.values():
                    continue
                if header in syns:
                    col_map[ci] = field
                    break
        # 通用「金额」列兜底（仅当未映射到不含税金额）
        if "amount_no_tax" not in col_map.values():
            for ci, cell in enumerate(row):
                if (cell or "").strip() == "金额" and ci not in col_map:
                    col_map[ci] = "amount_no_tax"
                    break
        if len(col_map) >= 2 and any(
                f in col_map.values()
                for f in ("invoice_no", "amount_total", "amount_tax",
                          "seller_name")):
            if best is None or len(col_map) > len(best[1]):
                best = (ri, col_map)
    return best


def map_detail_invoice_rows(tables: list[list[list[str]]]) -> list[dict]:
    """从详情表格集合提取发票明细行（canonical 字段字典列表）。"""
    records: list[dict] = []
    for rows in tables:
        hit = map_header_row(rows)
        if hit is None:
            continue
        header_idx, col_map = hit
        for row in rows[header_idx + 1:]:
            rec: dict = {}
            for ci, field in col_map.items():
                if ci < len(row) and row[ci]:
                    rec[field] = row[ci].strip()
            # 数据行须有实义内容（金额或号码）
            if rec.get("invoice_no") or rec.get("amount_total") \
                    or rec.get("amount_tax"):
                records.append(rec)
    return records


async def extract_approval_time_dom(frame) -> str:
    """从详情页审批日志表取最后（最大）审批时间戳。"""
    try:
        stamps = await asyncio.wait_for(
            frame.evaluate("""() => {
                const stamps = [];
                document.querySelectorAll('table').forEach(t => {
                    const txt = t.innerText || '';
                    if (txt.includes('审批人') &&
                            (txt.includes('审批结果') ||
                             txt.includes('审批时间'))) {
                        (txt.match(/\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2}/g)
                         || []).forEach(s => stamps.push(s));
                    }
                });
                return stamps;
            }"""), timeout=20)
        return max(stamps) if stamps else ""
    except Exception as e:
        log_debug("审批日志DOM提取", f"{e}")
        return ""


async def _detail_body_text(frame) -> str:
    """详情页正文文本（发票 PDF 无文本层时，退路解析补录单到票明细用）。"""
    try:
        return await asyncio.wait_for(
            frame.evaluate("() => document.body ? document.body.innerText : ''"),
            timeout=20) or ""
    except Exception as e:
        log_debug("详情正文提取", f"{e}")
        return ""


def fetch_approval_time_requests(doc_no: str) -> str:
    """退路1：POST /workFlow/getCommentsById（内网免 cookie，与附件下载同前提）。"""
    import requests
    if not config.FSSC_BASE_URL:
        return ""
    try:
        resp = requests.post(
            f"{config.FSSC_BASE_URL}/workFlow/getCommentsById",
            data={"documentNum": doc_no}, timeout=15)
        stamps = _TIMESTAMP_RE.findall(resp.text or "")
        return max(stamps) if stamps else ""
    except Exception as e:
        log_debug("getCommentsById", f"{doc_no}: {e}")
        return ""


async def fetch_approval_time_in_page(page, doc_no: str) -> str:
    """退路2：在 FSSC 页面内 fetch getCommentsById（带 cookie，最可靠）。

    实测（2026-09-28）：补录单详情页的审批日志 DOM 在部分单据上取不到，
    且 Python 直连 getCommentsById 无 cookie 亦无返回；页面内 fetch 同源
    带 cookie，返回体全文抓时间戳取最大（形状无关）。
    """
    try:
        js = """async (docNo) => {
            try {
                const body = 'documentNum=' + encodeURIComponent(docNo);
                const r = await fetch('/workFlow/getCommentsById', {
                    method: 'POST',
                    headers: {'Content-Type':
                        'application/x-www-form-urlencoded; charset=UTF-8'},
                    body: body,
                    credentials: 'include'
                });
                return await r.text();
            } catch (e) { return ''; }
        }"""
        text = await asyncio.wait_for(page.evaluate(js, doc_no), timeout=25)
        stamps = _TIMESTAMP_RE.findall(text or "")
        return max(stamps) if stamps else ""
    except Exception as e:
        log_debug("页面内getCommentsById", f"{doc_no}: {e}")
        return ""


# ── 纯逻辑 ──

# 附件发票判定相关常量与函数（_NON_INVOICE_TEXT_MARKERS、_IMAGE_INVOICE_MARKERS、
# _pdf_first_page_text、is_invoice_like_by_content、normalize_for_match、
# _is_invoice_like、extract_file_text_for_parse、parse_any_invoice_file）
# 已于 2026-10-01 拆至 input_vat_file_probe.py，顶部导入回挂。


def _row_make_date_robust(row: dict) -> str:
    """行数据制单日期（兼容 getData 的 ISO / JS-Date / epoch 毫秒形态）。

    invoice_supplement.row_make_date 只认 `YYYY-MM-DD` 文本（DOM 通道）；
    getData 通道下日期字段实测三种形态（2026-09-28 9 月实测）：
      1) epoch 毫秒整数：applyDate = 1786099657000（补录单）
      2) JS Date 英文串："Sep 17, 2026 5:27:43 PM"
      3) ISO 串："2026-09-17T00:00:00.000Z"
    """
    try:
        d = row_make_date(row)
        if d and len(d) == 10:
            return d
    except Exception:
        pass
    for v in row.values():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            # epoch 毫秒（13 位；10 位按秒兼容）
            n = float(v)
            if 946684800000 <= n <= 4102444800000:  # 2000-01-01 ~ 2100-01-01 ms
                try:
                    return datetime.fromtimestamp(n / 1000).strftime("%Y-%m-%d")
                except (ValueError, OSError, OverflowError):
                    pass
            continue
        if not isinstance(v, str):
            continue
        s = v.strip()
        if _DATE_PREFIX_RE.match(s):
            return s[:10]
        norm = normalize_date_value(s)
        if _DATE_PREFIX_RE.match(norm):
            return norm[:10]
    return ""


_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def is_approved_status(status: str) -> bool:
    """付款池状态是否「已审批完已通过」（排除作废/驳回/审批中等）。"""
    s = str(status or "")
    return bool(s) and not any(kw in s for kw in _VOID_STATUS_KEYWORDS)


def within_window(make_date: str, approval_time: str, date_start: str) -> tuple[bool, str]:
    """窗口保留规则：制单日期 ≥ 起点 或 审批完成时间 ≥ 起点。

    Returns:
        (是否保留, 排除原因)。
    """
    md = (make_date or "")[:10]
    at = (approval_time or "")[:10]
    if md and date_start and md >= date_start:
        return True, ""
    if at and date_start and at >= date_start:
        return True, ""
    if not md and not at:
        return True, ""  # 两个日期都未知时保守保留（宁多勿漏，报告可见）
    return False, f"制单{md or '未知'}/审批完成{at or '未知'} 均早于 {date_start}"


def invoice_dedupe_key(rec: dict) -> str:
    """跨单据发票去重键：发票号码优先，退金额+日期+销售方。"""
    no = str(rec.get("invoice_no") or "").strip()
    if no:
        return f"no:{no}"
    return "k:{:.2f}|{}|{}".format(
        to_float(rec.get("amount_total")) or 0.0,
        rec.get("invoice_date", ""), rec.get("seller_name", ""))


def merge_invoice_record(pdf_rec: dict | None, dom_rec: dict | None,
                         form_rec: dict | None) -> dict:
    """合成单张发票记录：PDF 字段优先，明细表/表单退路补缺。"""
    rec: dict = {
        "invoice_no": "", "invoice_date": "", "seller_name": "",
        "buyer_name": "",
        "tax_rate": "", "invoice_type": "",
        "amount_total": None, "amount_tax": None, "amount_no_tax": None,
        "goods_name": "", "confidence": "", "data_source": "",
        # 进项/销项方向（"in"/"out"/"unknown"）与解析诊断字段：
        # 旧实现未透传，导致 finalize 拿不到方向、销项票混进进项台账
        "direction": "unknown", "amount_check": "", "amount_source": "",
        "page_no": 1,
    }
    for src, priority in ((pdf_rec, 0), (dom_rec, 1), (form_rec, 2)):
        if not src:
            continue
        for k in ("invoice_no", "invoice_date", "seller_name", "buyer_name",
                  "goods_name"):
            if not rec.get(k) and src.get(k):
                rec[k] = str(src[k]).strip()
        # 票面运输/旅客运输标记（任一来源命中即保留）
        for k in ("transport", "passenger", "ticket_kind", "is_ticket"):
            if src.get(k):
                rec[k] = src[k]
        for k in ("direction", "amount_check", "amount_source", "page_no"):
            if src.get(k):
                rec[k] = src[k]
        if not rec.get("tax_rate") and src.get("tax_rate"):
            rec["tax_rate"] = str(src["tax_rate"]).strip()
        if (not rec.get("invoice_type")
                or ("发票" in rec["invoice_type"] and "专用" not in rec["invoice_type"]
                    and "普通" not in rec["invoice_type"] and src.get("invoice_type"))):
            if src.get("invoice_type"):
                rec["invoice_type"] = str(src["invoice_type"]).strip()
        for k in _AMOUNT_FIELDS:
            if rec.get(k) is None and src.get(k) is not None:
                rec[k] = to_float(src[k])
        if src is pdf_rec:
            rec["confidence"] = src.get("confidence", "")
    rec["data_source"] = "发票PDF" if pdf_rec else (
        "明细表" if dom_rec else "需人工核对")
    # 合计=不含税+税额 时推缺失项
    total, tax, no_tax = (rec.get("amount_total"), rec.get("amount_tax"),
                          rec.get("amount_no_tax"))
    if total is not None and tax is not None and no_tax is None:
        rec["amount_no_tax"] = round(total - tax, 2)
    elif total is not None and no_tax is not None and tax is None:
        rec["amount_tax"] = round(total - no_tax, 2)
    return rec


# ── 台账 Excel（汇总 + 按项目分页） ──

def build_ledger_xlsx(invoices: list[dict], out_path: Path,
                      title_text: str, subtitle_text: str,
                      extra_sheets: list[tuple[str, list[dict], str]] | None = None,
                      ) -> tuple[int, float]:
    """生成进项抵扣对账台账：首个 sheet 汇总，其后每项目一页。

    Args:
        extra_sheets: 附加 sheet（名称, 行, 页脚说明），如「待定-旅客运输
            电子普票」——独立列示不进汇总合计。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.properties import PageSetupProperties

    n_cols = len(LEDGER_HEADERS)
    last_col = get_column_letter(n_cols)

    title_font = Font(name="微软雅黑", bold=True, size=15, color="1F4E79")
    subtitle_font = Font(name="微软雅黑", size=10, color="595959")
    header_font = Font(name="微软雅黑", bold=True, size=11, color="FFFFFF")
    header_fill = PatternFill("solid", start_color="1F4E79", end_color="1F4E79")
    header_alignment = Alignment(horizontal="center", vertical="center",
                                 wrap_text=True)
    thin = Side(style="thin", color="B4C6E7")
    thin_border = Border(left=thin, right=thin, top=thin, bottom=thin)
    data_font = Font(name="微软雅黑", size=10)
    data_alignment = Alignment(vertical="center", wrap_text=True)
    center_alignment = Alignment(horizontal="center", vertical="center",
                                 wrap_text=True)
    right_alignment = Alignment(horizontal="right", vertical="center")
    even_fill = PatternFill("solid", start_color="EAF1FB", end_color="EAF1FB")
    summary_font = Font(name="微软雅黑", bold=True, size=11, color="1F4E79")
    summary_fill = PatternFill("solid", start_color="BDD7EE", end_color="BDD7EE")

    def write_header(ws) -> int:
        for col, (_, display, _) in enumerate(LEDGER_HEADERS, 1):
            cell = ws.cell(row=3, column=col, value=display)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_alignment
            cell.border = thin_border
        ws.row_dimensions[3].height = 30
        return 3

    def write_row(ws, i: int, row: dict) -> float:
        fill = even_fill if i % 2 == 0 else PatternFill()
        row_no = 4 + i
        total = 0.0
        for col, (field, _, _) in enumerate(LEDGER_HEADERS, 1):
            cell = ws.cell(row=row_no, column=col)
            cell.font = data_font
            cell.border = thin_border
            cell.fill = fill
            if field == "seq":
                cell.value = i + 1
                cell.alignment = center_alignment
            elif field in _AMOUNT_FIELDS:
                amt = to_float(row.get(field)) or 0.0
                cell.value = amt
                cell.number_format = "#,##0.00"
                cell.alignment = right_alignment
                if field == "amount_total":
                    total = amt
            elif field in ("tax_rate", "invoice_date", "transport"):
                cell.value = str(row.get(field, "") or "")
                cell.alignment = center_alignment
            else:
                cell.value = str(row.get(field, "") or "")
                cell.alignment = data_alignment
        ws.row_dimensions[row_no].height = 20
        return total

    wb = Workbook()

    # ── sheet 1：汇总 ──
    projects: dict[str, list[dict]] = {}
    for inv in invoices:
        projects.setdefault(inv.get("project") or "未归属", []).append(inv)

    ws = wb.active
    ws.title = "汇总"
    ws.merge_cells(f"A1:E1")
    c = ws.cell(row=1, column=1, value=title_text)
    c.font = title_font
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 32
    ws.merge_cells("A2:E2")
    c = ws.cell(row=2, column=1, value=subtitle_text)
    c.font = subtitle_font
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 22

    sum_headers = ("项目", "发票张数", "含税金额合计(元)",
                   "可抵税额合计(元)", "不含税金额合计(元)")
    for col, h in enumerate(sum_headers, 1):
        cell = ws.cell(row=3, column=col, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border
    ws.row_dimensions[3].height = 26
    r = 4
    idx = 0
    grand = {"count": 0, "total": 0.0, "tax": 0.0, "no_tax": 0.0}
    for project in sorted(projects):
        invs = projects[project]
        fill = even_fill if idx % 2 == 0 else PatternFill()
        vals = (project, len(invs),
                round(sum(to_float(x.get("amount_total")) or 0.0 for x in invs), 2),
                round(sum(to_float(x.get("amount_tax")) or 0.0 for x in invs), 2),
                round(sum(to_float(x.get("amount_no_tax")) or 0.0 for x in invs), 2))
        for col, v in enumerate(vals, 1):
            cell = ws.cell(row=r, column=col, value=v)
            cell.font = data_font
            cell.border = thin_border
            cell.fill = fill
            cell.alignment = right_alignment if col > 2 else (
                center_alignment if col == 2 else data_alignment)
            if col > 2:
                cell.number_format = "#,##0.00"
        grand["count"] += len(invs)
        grand["total"] += vals[2]
        grand["tax"] += vals[3]
        grand["no_tax"] += vals[4]
        r += 1
        idx += 1
    vals = ("合计", grand["count"], round(grand["total"], 2),
            round(grand["tax"], 2), round(grand["no_tax"], 2))
    for col, v in enumerate(vals, 1):
        cell = ws.cell(row=r, column=col, value=v)
        cell.font = summary_font
        cell.fill = summary_fill
        cell.border = thin_border
        cell.alignment = right_alignment if col > 2 else (
            center_alignment if col == 2 else data_alignment)
        if col > 2:
            cell.number_format = "#,##0.00"
    ws.row_dimensions[r].height = 26
    for col, w in enumerate((20, 12, 18, 18, 18), 1):
        ws.column_dimensions[get_column_letter(col)].width = w
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.fitToWidth = 1

    # ── 按项目分页 ──
    for project in sorted(projects):
        invs = sorted(
            projects[project],
            key=lambda x: (str(x.get("invoice_date") or ""),
                           str(x.get("invoice_no") or "")))
        pws = wb.create_sheet(safe_filename(project, 28) or "项目")
        pws.merge_cells(f"A1:{last_col}1")
        c = pws.cell(row=1, column=1, value=f"{title_text} — {project}")
        c.font = title_font
        c.alignment = Alignment(horizontal="center", vertical="center")
        pws.row_dimensions[1].height = 32
        pws.merge_cells(f"A2:{last_col}2")
        c = pws.cell(row=2, column=1, value=subtitle_text)
        c.font = subtitle_font
        c.alignment = Alignment(horizontal="center", vertical="center")
        pws.row_dimensions[2].height = 22
        write_header(pws)
        for i, row in enumerate(invs):
            write_row(pws, i, row)
        srow = 4 + len(invs)
        pws.merge_cells(f"A{srow}:C{srow}")
        c = pws.cell(row=srow, column=1, value=f"合计（{len(invs)} 张）")
        c.font = summary_font
        c.fill = summary_fill
        c.alignment = right_alignment
        for col, (field, _, _) in enumerate(LEDGER_HEADERS, 1):
            cell = pws.cell(row=srow, column=col)
            cell.font = summary_font
            cell.fill = summary_fill
            cell.border = thin_border
            if field in _AMOUNT_FIELDS:
                cell.value = round(sum(to_float(x.get(field)) or 0.0
                                       for x in invs), 2)
                cell.number_format = "#,##0.00"
                cell.alignment = right_alignment
        for col in range(1, n_cols + 1):
            pws.cell(row=srow, column=col).fill = summary_fill
            pws.cell(row=srow, column=col).border = thin_border
        pws.row_dimensions[srow].height = 26
        for col, (_, _, width) in enumerate(LEDGER_HEADERS, 1):
            pws.column_dimensions[get_column_letter(col)].width = width
        pws.freeze_panes = "A4"
        pws.page_setup.orientation = pws.ORIENTATION_LANDSCAPE
        pws.page_setup.fitToWidth = 1
        pws.page_setup.fitToHeight = 0
        pws.sheet_properties.pageSetupPr = PageSetupProperties(fitToPage=True)
        pws.print_title_rows = "1:3"

    # ── 附加 sheet（待定清单等，独立列示不进汇总合计） ──
    for sheet_name, rows, note in (extra_sheets or []):
        ews = wb.create_sheet(safe_filename(sheet_name, 28) or "附表")
        ews.merge_cells(f"A1:{last_col}1")
        c = ews.cell(row=1, column=1, value=sheet_name)
        c.font = title_font
        c.alignment = Alignment(horizontal="center", vertical="center")
        ews.row_dimensions[1].height = 32
        ews.merge_cells(f"A2:{last_col}2")
        c = ews.cell(row=2, column=1, value=note or "")
        c.font = subtitle_font
        c.alignment = Alignment(vertical="center", wrap_text=True)
        ews.row_dimensions[2].height = 40
        write_header(ews)
        for i, row in enumerate(rows):
            write_row(ews, i, row)
        srow = 4 + len(rows)
        ews.merge_cells(f"A{srow}:C{srow}")
        c = ews.cell(row=srow, column=1,
                     value=f"小计（{len(rows)} 张，未计入主台账）")
        c.font = summary_font
        c.fill = summary_fill
        c.alignment = right_alignment
        for col, (field, _, _) in enumerate(LEDGER_HEADERS, 1):
            cell = ews.cell(row=srow, column=col)
            cell.font = summary_font
            cell.fill = summary_fill
            cell.border = thin_border
            if field in _AMOUNT_FIELDS:
                cell.value = round(sum(to_float(x.get(field)) or 0.0
                                       for x in rows), 2)
                cell.number_format = "#,##0.00"
                cell.alignment = right_alignment
        for col in range(1, n_cols + 1):
            ews.cell(row=srow, column=col).fill = summary_fill
            ews.cell(row=srow, column=col).border = thin_border
        ews.row_dimensions[srow].height = 26
        for col, (_, _, width) in enumerate(LEDGER_HEADERS, 1):
            ews.column_dimensions[get_column_letter(col)].width = width
        ews.freeze_panes = "A4"
        ews.page_setup.orientation = ews.ORIENTATION_LANDSCAPE
        ews.page_setup.fitToWidth = 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out_path))
    return len(invoices), round(grand["total"], 2)


# ── 合并打印 PDF（封面 + 分节分隔页 + 书签） ──

def _insert_text_page(doc, lines: list[str], width: float = 595,
                      height: float = 842) -> None:
    import fitz
    page = doc.new_page(width=width, height=height)
    y = 120.0
    for i, line in enumerate(lines):
        size = 20 if i == 0 else 12
        try:
            page.insert_text((80, y), line, fontsize=size, fontname="china-s",
                             color=(0.12, 0.31, 0.48) if i == 0 else (0.2, 0.2, 0.2))
        except Exception:
            page.insert_text((80, y), line, fontsize=size)
        y += 60 if i == 0 else 30


def merge_invoice_bundle(
    sections: list[tuple[str, list[tuple]]],
    out_path: Path,
    cover_lines: list[str],
) -> tuple[bool, int, str]:
    """合并发票 PDF 为打印册：封面 + 每节分隔页 + 单张书签。

    Args:
        sections: [(节标题, [(书签, 发票PDF路径[, 页码]), ...]), ...]。
            页码为 1 基；给了页码就**只合并该页**——多页合订附件
            （如「电子发票-曲靖往返.pdf」含两张票）旧实现整文件插入，
            同一张票会在打印册里出现两次。
        out_path: 输出 PDF。
        cover_lines: 封面文字行。

    Returns:
        (是否成功, 总页数, 实际输出路径)。目标文件被占用（如正用阅读器
        开着旧打印册）时自动另存为带时间戳的新文件名。
    """
    if not any(items for _, items in sections):
        return False, 0, ""
    try:
        import fitz
        out_doc = fitz.open()
        toc: list[list] = []
        try:
            if cover_lines:
                _insert_text_page(out_doc, cover_lines)
            for sec_title, items in sections:
                if not items:
                    continue
                _insert_text_page(out_doc, [sec_title, "",
                                            f"共 {len(items)} 张"])
                for item in items:
                    label, pdf = item[0], item[1]
                    page_no = int(item[2]) if len(item) > 2 and item[2] else 0
                    start_page = out_doc.page_count + 1
                    doc = fitz.open(str(pdf))
                    try:
                        if page_no > 0:
                            idx = min(page_no - 1, max(doc.page_count - 1, 0))
                            out_doc.insert_pdf(doc, from_page=idx, to_page=idx)
                        else:
                            out_doc.insert_pdf(doc)
                    finally:
                        doc.close()
                    toc.append([1, label, start_page])
            out_doc.set_toc(toc)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            actual_path = out_path
            try:
                out_doc.save(str(actual_path))
            except Exception as save_err:
                alt = out_path.with_name(
                    f"{out_path.stem}_新{datetime.now().strftime('%H%M%S')}"
                    f"{out_path.suffix}")
                out_doc.save(str(alt))
                actual_path = alt
                log_console(f"  目标 PDF 被占用（{save_err}），已另存: {alt.name}",
                            "进项台账")
            return True, out_doc.page_count, str(actual_path)
        finally:
            out_doc.close()
    except Exception as e:
        log_error("合并发票打印册", f"{out_path.name}: {e}")
        return False, 0, ""


# ── 主流程 ──

class InputVatLedger:
    """进项抵扣对账：补录单 + 付款池两路采集 → 打印册 + 按项目台账。"""

    def __init__(
        self,
        bm: BrowserManager,
        date_start: str = DEFAULT_DATE_START,
        date_end: str = DEFAULT_DATE_END,
        lookback_days: int = DEFAULT_LOOKBACK_DAYS,
        sources: list[str] | None = None,
        output_dir: Path | None = None,
        include_all: bool = False,
        include_passenger_einvoice: bool = False,
        log_callback=None,
        stop_event=None,
        debug: bool = False,
    ) -> None:
        self._bm = bm
        self.date_start = date_start or DEFAULT_DATE_START
        self.date_end = date_end or DEFAULT_DATE_END
        self.lookback_days = int(lookback_days or 0)
        self.sources = sources or list(POOL_SOURCES)
        self.include_all = include_all
        self.include_passenger_einvoice = include_passenger_einvoice
        self.out_root: Path = (Path(output_dir) if output_dir
                               else config.OUTPUT_DIR) / "input_vat_ledger"
        self.invoice_dir = self.out_root / "发票PDF"
        self.ledger_dir = self.out_root / "台账"
        self.log_callback = log_callback
        self.stop_event = stop_event
        self.debug = DebugRun(self.out_root.parent / "input_vat_ledger_dev",
                              enabled=debug, run_label="input_vat")

    def _should_stop(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    def _log(self, msg: str) -> None:
        if self.log_callback:
            try:
                self.log_callback(msg)
                return
            except Exception as e:
                log_error("日志回调异常", e)
        log_console(msg, "进项台账")

    # ── 单据级共用处理 ──

    def _doc_invoice_dir(self, doc_no: str) -> Path | None:
        try:
            d = resolve_under(self.invoice_dir, safe_filename(doc_no, 60))
            d.mkdir(parents=True, exist_ok=True)
            return d
        except ValueError as e:
            log_error("发票目录", f"{doc_no}: {e}")
            return None

    async def _download_invoice_files(self, exporter: BatchExporterV5,
                                      detail, doc_no: str) -> list[Path]:
        """下载详情页附件中的**发票类**文件（幂等：已有则复用）。

        发票类判定扩到旅客运输票据、图片发票与 UUID 名附件
        （补录单发票附件名为 UUID，实测 9 月；仅靠文件名会全漏）。
        附件按类型分子目录（invoice/attachment/contract/…），
        复用与判定都遍历全部子目录，不只看 invoice/。
        """
        doc_dir = self._doc_invoice_dir(doc_no)
        if doc_dir is None:
            return []
        cached = [p for p in sorted(doc_dir.rglob("*")) if p.is_file()
                  and p.suffix.lower() in (".pdf",) + _IMAGE_EXTS]
        if cached:
            sel = [p for p in cached if _is_invoice_like(p)]
            self.debug.log("attachments_reused", doc=doc_no,
                           cached=len(cached), invoice_like=len(sel))
            return sel
        try:
            atts = await exporter.extract_attachments(detail, doc_no)
            if not atts:
                self.debug.log("attachments_empty", doc=doc_no)
                return []
            self.debug.dump(f"attachments_{doc_no}",
                            [{"name": a.get("name"), "url": a.get("url")}
                             for a in atts])
            # 同步下载放线程池执行，避免阻塞事件循环（P0-3）
            paths = await asyncio.to_thread(
                exporter.download_attachments, atts, str(doc_dir), detail.url)
            files = [Path(p) for p in (paths or [])]
            sel = [f for f in files if _is_invoice_like(f)]
            dropped = [f for f in files if not _is_invoice_like(f)]
            self.debug.log("attachments_downloaded", doc=doc_no,
                           total=len(files), invoice_like=len(sel),
                           dropped=[f.name for f in dropped][:20])
            if dropped:
                self.debug.dump(f"attachments_dropped_{doc_no}",
                                [f.name for f in dropped])
            return sel
        except Exception as e:
            log_error(f"附件下载 {doc_no}", e)
            self.debug.error(f"附件下载 {doc_no}", e)
            return []

    @staticmethod
    def _classify_invoice(rec: dict, context_text: str) -> None:
        """就地补充 运输/旅客运输/可抵扣 分类字段。

        口径（与用户 9 月结账票种清单一致）：
        - 专用发票 → 可抵扣（含住宿专票、采购专票）
        - 旅客运输（行程单/火车票/汽车票/客运服务费普票）→ 可抵扣
          （货物运输普票**不可抵**，普票+非旅客 → 排除并写明原因）
        - 旅客运输票无票面税额时按税法折算（铁路/航空 9%、公路 3%）
        """
        from invoice_pdf_parser import is_passenger_text
        transport = bool(rec.get("transport")) or is_transport_text(
            context_text, rec.get("goods_name"), rec.get("seller_name"),
            rec.get("invoice_type"))
        passenger = bool(rec.get("passenger")) or is_passenger_text(
            context_text, rec.get("goods_name"), rec.get("invoice_type"),
            rec.get("pdf_file"))
        rec["transport"] = transport
        inv_type = str(rec.get("invoice_type") or "")
        rec["invoice_type"] = inv_type or "未知"
        has_rate = bool(rec.get("tax_rate")) and "不征税" not in str(rec.get("tax_rate"))
        if "专用" in inv_type:
            rec["deductible"], rec["deductible_reason"] = True, "专用发票"
        elif passenger:
            rec["deductible"], rec["deductible_reason"] = True, "旅客运输票"
        elif inv_type in ("", "未知", "发票") and has_rate:
            rec["deductible"], rec["deductible_reason"] = True, "类型未知按税率纳入待确认"
        else:
            ok, reason = classify_deductible(inv_type, False)
            rec["deductible"], rec["deductible_reason"] = ok, reason

    def _build_doc_invoices(
        self,
        doc: dict,
        pdf_records: list[dict],
        dom_records: list[dict],
        form_text: str,
    ) -> list[dict]:
        """单据的发票记录集合（PDF × 明细表 × 表单退路合成）。"""
        invoices: list[dict] = []
        dom_invoice_rows = [r for r in dom_records
                            if r.get("invoice_no") or r.get("amount_total")
                            or r.get("amount_tax")]
        form_rec = parse_supplement_form_text(form_text) if form_text else None

        if pdf_records:
            paired = dom_invoice_rows \
                if len(dom_invoice_rows) == len(pdf_records) else None
            for i, pr in enumerate(pdf_records):
                dr = paired[i] if paired else None
                rec = merge_invoice_record(pr, dr, None)
                rec.update({
                    "business_source": doc.get("business_source", ""),
                    "source_doc_no": doc.get("document_no", ""),
                    "project": doc.get("project", ""),
                    "payee": doc.get("payee", ""),
                    "pdf_file": pr.get("source_file", ""),
                    "remark": "",
                })
                self._classify_invoice(rec, doc.get("context_text", ""))
                invoices.append(rec)
        elif dom_invoice_rows:
            for dr in dom_invoice_rows:
                rec = merge_invoice_record(None, dr, None)
                rec.update({
                    "business_source": doc.get("business_source", ""),
                    "source_doc_no": doc.get("document_no", ""),
                    "project": doc.get("project", ""),
                    "payee": doc.get("payee", ""),
                    "pdf_file": "",
                    "remark": "发票PDF未解析出字段",
                })
                self._classify_invoice(rec, doc.get("context_text", ""))
                invoices.append(rec)

        if not invoices and form_rec and form_rec.get("amount_total"):
            rec = merge_invoice_record(None, None, form_rec)
            rec.update({
                "business_source": doc.get("business_source", ""),
                "source_doc_no": doc.get("document_no", ""),
                "project": doc.get("project", ""),
                "payee": doc.get("payee", ""),
                "pdf_file": "",
                "remark": "取自补录单到票明细",
            })
            self._classify_invoice(rec, doc.get("context_text", ""))
            invoices.append(rec)

        if not invoices and doc.get("invoice_files"):
            for f in doc["invoice_files"]:
                rec = merge_invoice_record(None, None, None)
                rec.update({
                    "business_source": doc.get("business_source", ""),
                    "source_doc_no": doc.get("document_no", ""),
                    "project": doc.get("project", ""),
                    "payee": doc.get("payee", ""),
                    "pdf_file": Path(f).name,
                    "invoice_no": "",
                    "invoice_date": "",
                    "seller_name": "",
                    "tax_rate": "",
                    "amount_total": None,
                    "amount_tax": None,
                    "amount_no_tax": None,
                    "confidence": "low",
                    "data_source": "需人工核对",
                    "remark": "发票PDF无文本层（扫描件）或解析未命中",
                })
                rec["transport"] = is_transport_text(
                    doc.get("context_text", ""), Path(f).stem)
                self._classify_invoice(rec, doc.get("context_text", ""))
                invoices.append(rec)
        return invoices

    # ── 链路 A：发票补录单 ──

    async def run_supplement(self, limit: int | None = None) -> tuple[list[dict], list[dict]]:
        """发票补录单链路。Returns: (invoices, excluded_docs)。"""
        self._log("─── 链路A 发票补录单（审批通过） ───")
        supp = InvoiceSupplementDownloader(
            self._bm, output_dir=self.out_root,
            log_callback=self._log, stop_event=self.stop_event)
        qframe = await supp.open_query_page()
        if qframe is None:
            return [], [{"document_no": "-", "reason": "发票补录查询页打开失败"}]
        widened_start = _shift_date(self.date_start, -self.lookback_days)
        if not await supp.filter_approved(qframe, date_start=widened_start,
                                          date_end=self.date_end):
            return [], [{"document_no": "-", "reason": "查询筛选执行失败"}]
        rows = await supp.collect_rows(qframe)
        self._log(f"  查询到 {len(rows)} 条（窗口 {widened_start} ~ "
                  f"{self.date_end or '至今'}，本地再按审批窗口收窄）")

        records = []
        i_dbg = 0
        for row in rows:
            if str(row.get("status") or "") != "APPROVED":
                continue
            rec = row_to_record(row)
            if rec:
                rec["make_date"] = _row_make_date_robust(row) or rec.get("make_date", "")
                # 审批完成时间：行数据 updateDate/glDate 优先（平台审批日志
                # 对部分单据不可用，实测 2026-09-28），行内取不到再走页面链路
                rec["row_approval_time"] = row_approval_time(row)
                records.append(rec)
        if limit is not None and len(records) > limit:
            self._log(f"  测试限制: 仅处理前 {limit} 条")
            records = records[:limit]

        invoices: list[dict] = []
        excluded: list[dict] = []
        exporter = BatchExporterV5(self._bm)
        total = len(records)
        for i, rec in enumerate(records, 1):
            if self._should_stop():
                self._log("收到停止请求，中断补录单链路")
                break
            doc_no = rec["document_no"]
            make_date = rec.get("make_date", "")
            self._log(f"  [{i}/{total}] {doc_no} | {rec.get('project_name','')}"
                      f" | {rec.get('amount', 0):.2f}元 | 制单 {make_date}")
            try:
                detail = await supp.open_detail(qframe, rec)
                if detail is None:
                    # 重试一次（清残留 iframe 后重新 viewDocDetail）
                    await supp._ensure_detail_closed()
                    await asyncio.sleep(config.UI_SHORT_WAIT)
                    detail = await supp.open_detail(qframe, rec)
                if detail is None:
                    self.debug.log("open_detail_failed", doc=doc_no,
                                   source=SUPP_SOURCE)
                    excluded.append({"document_no": doc_no,
                                     "reason": "打开详情页失败"})
                    await supp._ensure_detail_closed()
                    continue
                title = await exporter.extract_detail_title(detail)
                tables = await extract_detail_tables(detail)
                dom_rows = map_detail_invoice_rows(tables)
                approval_time = (rec.get("row_approval_time")
                                 or await self._approval_time_async(detail, doc_no))
                if rec.get("row_approval_time"):
                    self.debug.log("approval_time_from_row", doc=doc_no,
                                   value=approval_time)
                inv_files = await self._download_invoice_files(
                    exporter, detail, doc_no)
                pdf_records: list[dict] = []
                for f in inv_files:
                    recs = parse_any_invoice_file(f)
                    pdf_records.extend(recs)
                    self.debug.log("parsed_file", doc=doc_no, file=f.name,
                                   records=len(recs),
                                   kinds=[r.get("invoice_type", "")
                                          for r in recs])
                    if not recs:
                        self.debug.log("parse_miss", doc=doc_no, file=f.name,
                                       ext=f.suffix.lower())
                self.debug.dump(f"doc_{doc_no}", {
                    "document_no": doc_no, "project": rec.get("project_name", ""),
                    "make_date": make_date, "approval_time": approval_time,
                    "title": title,
                    "tables": tables[:6], "dom_rows": dom_rows,
                    "invoice_files": [f.name for f in inv_files],
                    "pdf_records": pdf_records,
                })
                form_text = ""
                if not pdf_records and inv_files:
                    form_text = await _detail_body_text(detail)
                doc_ctx = {
                    "document_no": doc_no,
                    "business_source": SUPP_SOURCE,
                    "project": rec.get("project_name", ""),
                    "payee": rec.get("payee", ""),
                    "context_text": " ".join(filter(None, [
                        title, rec.get("title", ""),])),
                    "invoice_files": inv_files,
                    "make_date": make_date,
                    "approval_time": approval_time,
                }
                keep, reason = within_window(make_date, approval_time,
                                             self.date_start)
                if not keep:
                    self._log(f"    ✗ 排除：{reason}")
                    self.debug.log("window_excluded", doc=doc_no,
                                   make_date=make_date,
                                   approval_time=approval_time, reason=reason)
                    excluded.append({"document_no": doc_no, "reason": reason,
                                     "business_source": SUPP_SOURCE})
                else:
                    doc_invs = self._build_doc_invoices(
                        doc_ctx, pdf_records, dom_rows, form_text)
                    self.debug.dump(f"invoices_{doc_no}", doc_invs)
                    if doc_invs:
                        for inv in doc_invs:
                            inv["apply_date"] = make_date
                            inv["approval_time"] = approval_time
                        invoices.extend(doc_invs)
                        self._log(f"    → {len(doc_invs)} 张发票 "
                                  f"（审批完成 {approval_time or '未知'}）")
                    else:
                        self.debug.log("no_invoice_on_doc", doc=doc_no,
                                       make_date=make_date,
                                       approval_time=approval_time,
                                       files=[f.name for f in inv_files],
                                       dom_rows=len(dom_rows))
                        excluded.append({
                            "document_no": doc_no,
                            "reason": "详情无发票明细且附件无发票文件",
                            "business_source": SUPP_SOURCE})
                try:
                    await exporter.close_detail()
                except Exception as e:
                    log_error("关闭详情页", e)
                await supp._ensure_detail_closed()
            except Exception as e:
                log_error(f"补录单 {doc_no}", e)
                excluded.append({"document_no": doc_no, "reason": str(e)})
        return invoices, excluded

    # ── 链路 B：付款池会计 ──

    async def _apply_pool_filter(self, source: str) -> bool:
        """导航付款池会计并按「实际支付日期窗口 + 单一业务来源」查询。

        用户口径是「付款成功的付款单」——实际支付日期非空即已付款成功，
        故按**实际支付日期**筛（set_date_range），不能用申请日期：
        申请日期会把「9 月申请、尚未付款」的在池单据一并拉进来。
        """
        df = DataFilter(self._bm)
        try:
            nav = Navigator(self._bm)
            await nav.go_to_pending_payment_pool()
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        except Exception as e:
            log_error("重新导航", e)
            self.debug.error(f"重新导航 {source}", e)
        await df.reset_filter()
        await asyncio.sleep(config.UI_SHORT_WAIT)
        widened_start = _shift_date(self.date_start, -self.lookback_days)
        if not await df.set_date_range(widened_start, self.date_end):
            log_error("查询", f"{source}: 实际支付日期设置失败（本地过滤兜底）")
            self.debug.log("date_filter_failed", source=source)
        if not await df.set_business_source(source):
            log_error("查询", f"{source}: 业务来源设置失败")
            return False
        if not await df.apply_filter():
            log_error("查询", f"{source}: 查询执行失败")
            return False
        return True

    async def _get_list_frame(self):
        page = await self._bm.get_page()
        for _ in range(20):
            frame = page.frame(url=lambda u: u and "fin_index" in u)
            if frame:
                return frame
            await asyncio.sleep(config.UI_RENDER_WAIT)
        return None

    async def _pool_rows_fast(self, source: str) -> list[dict] | None:
        """付款池 fast lane：bootstrapTable getData 一次取全量。"""
        if not await self._apply_pool_filter(source):
            return None
        frame = await self._get_list_frame()
        if frame is None:
            log_error("快速通道", f"{source}: 未找到列表 iframe")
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
            log_error("快速通道", f"{source}: getData 失败: {e}")
            return None
        records: list[dict] = []
        for row in raw or []:
            if not isinstance(row, dict):
                continue
            rec: dict = {}
            for internal, raw_key in RAW_FIELD_MAP.items():
                v = row.get(raw_key, "")
                rec[internal] = "" if v is None else (
                    normalize_date_value(v)
                    if internal in RAW_DATE_FIELDS else v)
            for internal, raw_key in _EXTRA_RAW_FIELDS.items():
                v = row.get(raw_key, "")
                rec[internal] = "" if v is None else v
            if not rec.get("document_no"):
                continue
            records.append(rec)
        self._log(f"  {source}: fast lane {len(records)} 条")
        self.debug.log("pool_rows_fast", source=source, count=len(records),
                       with_pay_date=sum(
                           1 for r in records
                           if str(r.get("actual_payment_date") or "").strip()))
        return records

    async def _pool_rows_dom(self, source: str) -> list[dict]:
        """DOM 通道回退（DataExtractor 逐格，慢但稳）。"""
        if not await self._apply_pool_filter(source):
            return []
        extractor = DataExtractor(self._bm)
        records = await extractor.get_all_records()
        self._log(f"  {source}: DOM 通道 {len(records)} 条")
        return records

    async def _ensure_pool_detail_closed(self, exporter: BatchExporterV5) -> None:
        """关闭详情 + 移除残留详情 iframe + 切回付款池列表页签。

        v3.9 口径（实测 9 月复现）：详情弹窗关闭后 **iframe 元素仍残留
        DOM**（frames 累积 3→4→…→10），累积后 open_detail 找不到新 frame
        / 列表按钮 hidden → 薪酬付款单、资金划拨单连续「打开详情页失败」。
        仅切页签不够，必须同时删 iframe（download_payments v3.9 同款修复）。
        """
        page = await self._bm.get_page()
        try:
            await exporter.close_detail()
        except Exception as e:
            log_error("关闭详情页", e)
        # JS 兜底：关 layer + 移除详情类 iframe（与 download_payments 同特征表）
        try:
            await page.evaluate("""() => {
                if (typeof layer !== 'undefined' && layer.closeAll) {
                    layer.closeAll();
                }
                if (typeof $ !== 'undefined') {
                    $('.layui-layer, .modal-dialog, .el-dialog, .ant-modal')
                        .each(function(){ $(this).hide(); $(this).remove(); });
                    $('.layui-layer-shade, .modal-backdrop')
                        .each(function(){ $(this).hide(); $(this).remove(); });
                }
                const marks = ['/detail/', 'toDetails', '/salary/payment/',
                               '/contract/sharePay/', 'invoice_peyment'];
                document.querySelectorAll('iframe').forEach(f => {
                    const src = f.src || f.getAttribute('src') || '';
                    if (marks.some(m => src.includes(m))) { f.remove(); }
                });
            }""")
        except Exception as e:
            log_error("JS清理详情iframe", e)
        await asyncio.sleep(config.UI_RENDER_WAIT)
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
            log_error("切回列表页签", e)

    async def _approval_time_async(self, detail, doc_no: str) -> str:
        """审批完成时间：详情 DOM → 页面内 fetch → Python 直连（三级退路）。"""
        t = await extract_approval_time_dom(detail)
        if t:
            return t
        try:
            page = await self._bm.get_page()
            t = await fetch_approval_time_in_page(page, doc_no)
            if t:
                self.debug.log("approval_time_page_fetch", doc=doc_no,
                               value=t)
                return t
        except Exception as e:
            log_debug("审批时间页面fetch", f"{doc_no}: {e}")
        # 同步 requests 调用放线程池执行，避免阻塞事件循环（P0-3）
        t = await asyncio.to_thread(fetch_approval_time_requests, doc_no)
        if t:
            self.debug.log("approval_time_requests", doc=doc_no, value=t)
        else:
            self.debug.log("approval_time_unresolved", doc=doc_no)
        return t

    async def _open_detail_with_retry(self, exporter: BatchExporterV5,
                                      doc_no: str,
                                      source: str = "") -> dict | None:
        """打开详情；失败时清残留 iframe → 重导航重设筛选 → 再试（两级恢复）。

        实测 9 月：批量跑多来源后详情 iframe 残留累积，薪酬付款单/资金
        划拨单「打开详情页失败」（单独跑同单全部成功）。恢复两级：
        ①清理 iframe+切回列表页签；②**重新导航付款池+重设日期/来源筛选**
        （owner_rent._recover_source_list 已验证口径）后重试。
        另：薪酬详情 URL /salary/payment/detail/<id> 正文不含单据编号，
        文本匹配必失败，故追加「按详情类 URL 特征命中新 frame」的兜底。
        """
        info = await exporter.open_detail(doc_no)
        if info:
            return info
        page = await self._bm.get_page()
        self.debug.log("open_detail_retry", doc=doc_no,
                       frames=len(page.frames))
        # 详情 frame 基线（张冠李戴防护）：URL 兜底只接受**新出现**的详情
        # frame；若 viewDocDetail 根本没开新页，残留的旧详情绝不冒用
        detail_marks = ("/salary/payment/detail/", "/multipe/pay/toDetails/",
                        "/contract/sharePay/detail/", "invoice_peyment",
                        "/page/ap/")
        pre_detail_urls = {f.url for f in page.frames
                           if any(m in (f.url or "") for m in detail_marks)}
        for attempt in range(2):
            try:
                # 1) 移除残留详情 iframe + 关 layer + 切回列表页签
                await page.evaluate("""() => {
                    if (typeof layer !== 'undefined' && layer.closeAll) {
                        layer.closeAll();
                    }
                    const marks = ['/detail/', 'toDetails', '/salary/payment/',
                                   '/contract/sharePay/', 'invoice_peyment'];
                    document.querySelectorAll('iframe').forEach(f => {
                        const src = f.src || f.getAttribute('src') || '';
                        if (marks.some(m => src.includes(m))) { f.remove(); }
                    });
                    const links = Array.from(
                        document.querySelectorAll('.nav-link, [role=tab]'));
                    const list = links.find(
                        x => (x.innerText || '').includes('付款池会计'));
                    if (list && !list.classList.contains('active')) { list.click(); }
                }""")
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            except Exception as e:
                log_debug("重试前清理", f"{doc_no}: {e}")
            info = await exporter.open_detail(doc_no)
            if info:
                self.debug.log("open_detail_recovered", doc=doc_no,
                               attempt=attempt + 1)
                return info
            # 2) URL 特征兜底（薪酬/资金划拨等详情页文本不含单据编号）
            hit = await self._find_detail_frame_by_url(page, doc_no,
                                                       pre_detail_urls)
            if hit:
                return hit
            # 2) 二级恢复：重新导航付款池 + 重设日期/来源筛选
            # （实测 iframe 残留让 viewDocDetail 无法开新详情时，
            #   重新查询列表后即可正常打开——owner_rent 已验证口径）
            if source and attempt == 0:
                try:
                    df = DataFilter(self._bm)
                    nav = Navigator(self._bm)
                    await nav.go_to_pending_payment_pool()
                    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                    await df.reset_filter()
                    await asyncio.sleep(config.UI_SHORT_WAIT)
                    await df.set_date_range(
                        _shift_date(self.date_start, -self.lookback_days),
                        self.date_end)
                    await df.set_business_source(source)
                    await df.apply_filter()
                    self.debug.log("open_detail_renav", doc=doc_no,
                                   source=source)
                    # 重导航后 frame 全部换新，基线作废
                    pre_detail_urls = set()
                except Exception as e:
                    log_debug("重试重导航", f"{doc_no}: {e}")
            await asyncio.sleep(config.UI_SHORT_WAIT)
        self.debug.log("open_detail_failed", doc=doc_no,
                       frames=len(page.frames))
        return None

    async def _find_detail_frame_by_url(self, page, doc_no: str,
                                        pre_detail_urls: set[str] | None = None
                                        ) -> dict | None:
        """按详情类 URL 特征定位**新出现**的详情 frame（文本匹配失败时的兜底）。

        薪酬付款单详情页(/salary/payment/detail/<id>)、资金划拨
        (/multipe/pay/toDetails/<id>) 等页面正文不含单据编号，
        batchExporterV5 的文本匹配必然 miss；这里按 URL 特征取新增的
        详情 frame（pre_detail_urls 基线之外的），防止把上一单的残留
        详情误当当前单据（张冠李戴防护）。
        """
        marks = ("/salary/payment/detail/", "/multipe/pay/toDetails/",
                 "/contract/sharePay/detail/", "invoice_peyment",
                 "/page/ap/")
        page = await self._bm.get_page() if page is None else page
        cands = [f for f in page.frames
                 if any(m in (f.url or "") for m in marks)
                 and (f.url or "") not in (pre_detail_urls or set())]
        if not cands:
            self.debug.log("open_detail_url_fallback_stale", doc=doc_no)
            return None
        frame = cands[-1]
        try:
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            self.debug.log("open_detail_url_fallback", doc=doc_no,
                           url=(frame.url or "")[:120])
            return {"detail_frame": frame, "detail_url": frame.url,
                    "doc_type": "", "doc_id": ""}
        except Exception as e:
            log_debug("URL兜底详情", f"{doc_no}: {e}")
            return None

    async def run_pool(self, limit: int | None = None) -> tuple[list[dict], list[dict]]:
        """付款池会计链路。Returns: (invoices, excluded_docs)。"""
        self._log("─── 链路B 付款池会计（已审批完已通过） ───")
        exporter = BatchExporterV5(self._bm)
        invoices: list[dict] = []
        excluded: list[dict] = []
        seen_docs: set[str] = set()
        # 来源级失败计数（P0-6 教训：一个 NameError 就让 7 个来源全哑，
        # 台账静默变空。此处显式记账，全失败时直接报错而不是出空台账）
        ok_sources: list[str] = []
        failed_sources: list[tuple[str, str]] = []
        for source in self.sources:
            if self._should_stop():
                self._log("收到停止请求，中断付款池链路")
                break
            self._log(f"  ── 业务来源: {source} ──")
            try:
                recs = await self._pool_rows_fast(source)
                if recs is None:
                    recs = await self._pool_rows_dom(source)
            except Exception as e:
                log_error(f"查询 {source}", e)
                failed_sources.append((source, f"{type(e).__name__}: {e}"))
                self.debug.log("pool_source_error", source=source,
                               error=f"{type(e).__name__}: {e}")
                continue
            ok_sources.append(source)
            # 收窄：已审批完已通过 + **付款成功**（实际支付日期非空）
            pre = len(recs)
            recs = [r for r in recs
                    if str(r.get("actual_payment_date") or "").strip()]
            paid_dropped = pre - len(recs)
            if paid_dropped:
                self._log(f"    未付款剔除 {paid_dropped} 条（实际支付日期为空）")
                self.debug.log("pool_unpaid_dropped", source=source,
                               count=paid_dropped)
            candidates = [r for r in recs
                          if is_approved_status(str(r.get("status", "")))]
            skipped_status = len(recs) - len(candidates)
            if skipped_status:
                self._log(f"    状态剔除 {skipped_status} 条"
                          f"（作废/驳回/审批中等）")
            if limit is not None and len(candidates) > limit:
                candidates = candidates[:limit]
            total = len(candidates)
            for i, rec in enumerate(candidates, 1):
                if self._should_stop():
                    break
                doc_no = str(rec.get("document_no", "")).strip()
                if not doc_no or doc_no in seen_docs:
                    continue
                seen_docs.add(doc_no)
                pay_date = str(rec.get("actual_payment_date", "") or "")[:10]
                apply_date = str(rec.get("apply_date", "") or "")[:10]
                self._log(f"    [{i}/{total}] {doc_no} | "
                          f"{str(rec.get('payment_object_name',''))[:16]} | "
                          f"付款单金额 {to_float(rec.get('applied_payment_amount')) or 0:.2f}元 | "
                          f"付款 {pay_date}")
                try:
                    detail_info = await self._open_detail_with_retry(
                        exporter, doc_no, source=source)
                    if not detail_info:
                        excluded.append({"document_no": doc_no,
                                         "business_source": source,
                                         "reason": "打开详情页失败"})
                        self.debug.log("open_detail_failed", doc=doc_no,
                                       source=source)
                        await self._ensure_pool_detail_closed(exporter)
                        continue
                    detail = detail_info["detail_frame"]
                    title = await exporter.extract_detail_title(detail)
                    tables = await extract_detail_tables(detail)
                    dom_rows = map_detail_invoice_rows(tables)
                    row_approval = row_approval_time(rec)
                    approval_time = (row_approval
                                     or await self._approval_time_async(
                                         detail, doc_no))
                    if row_approval:
                        self.debug.log("approval_time_from_row", doc=doc_no,
                                       value=row_approval)
                    inv_files = await self._download_invoice_files(
                        exporter, detail, doc_no)
                    pdf_records: list[dict] = []
                    for f in inv_files:
                        recs_f = parse_any_invoice_file(f)
                        pdf_records.extend(recs_f)
                        self.debug.log("parsed_file", doc=doc_no, file=f.name,
                                       records=len(recs_f),
                                       kinds=[r.get("invoice_type", "")
                                              for r in recs_f])
                        if not recs_f:
                            self.debug.log("parse_miss", doc=doc_no,
                                           file=f.name, ext=f.suffix.lower())
                    self.debug.dump(f"doc_{doc_no}", {
                        "document_no": doc_no, "source": source,
                        "project": _pool_project(rec), "title": title,
                        "pay_date": pay_date, "apply_date": apply_date,
                        "approval_time": approval_time,
                        "status": str(rec.get("status", "")),
                        "tables": tables[:6], "dom_rows": dom_rows,
                        "invoice_files": [f.name for f in inv_files],
                        "pdf_records": pdf_records,
                    })
                    keep, reason = within_window(pay_date or apply_date,
                                                 approval_time,
                                                 self.date_start)
                    if not keep:
                        self._log(f"      ✗ 排除：{reason}")
                        self.debug.log("window_excluded", doc=doc_no,
                                       pay_date=pay_date, apply_date=apply_date,
                                       approval_time=approval_time,
                                       reason=reason)
                        excluded.append({"document_no": doc_no,
                                         "business_source": source,
                                         "reason": reason})
                    else:
                        doc_ctx = {
                            "document_no": doc_no,
                            "business_source": source,
                            "project": _pool_project(rec),
                            "payee": str(rec.get("payment_object_name", "")),
                            "context_text": " ".join(filter(None, [
                                title,
                                str(rec.get("reimbursement_remark", "") or "")])),
                            "invoice_files": inv_files,
                            "apply_date": apply_date,
                            "approval_time": approval_time,
                        }
                        doc_invs = self._build_doc_invoices(
                            doc_ctx, pdf_records, dom_rows, "")
                        self.debug.dump(f"invoices_{doc_no}", doc_invs)
                        if doc_invs:
                            for inv in doc_invs:
                                inv["apply_date"] = apply_date
                                inv["approval_time"] = approval_time
                                inv["pay_date"] = pay_date
                            invoices.extend(doc_invs)
                            self._log(
                                f"      → {len(doc_invs)} 张发票"
                                f"（审批完成 {approval_time or '未知'}）")
                        else:
                            self.debug.log("no_invoice_on_doc", doc=doc_no,
                                           source=source, pay_date=pay_date,
                                           files=[f.name for f in inv_files],
                                           dom_rows=len(dom_rows))
                            excluded.append({
                                "document_no": doc_no,
                                "business_source": source,
                                "reason": "无发票附件/明细（或均不可解析）"})
                    await self._ensure_pool_detail_closed(exporter)
                except Exception as e:
                    log_error(f"付款池 {doc_no}", e)
                    excluded.append({"document_no": doc_no,
                                     "business_source": source,
                                     "reason": str(e)})
                    await self._ensure_pool_detail_closed(exporter)
        # 全来源失败 = 链路整体不可用（典型：代码 NameError / 平台改版）。
        # 必须硬失败，否则会生成一份「0 张发票」的空台账覆盖上一次正确结果。
        if failed_sources and not ok_sources:
            detail = "；".join(f"{s}({e})" for s, e in failed_sources)
            raise RuntimeError(
                f"付款池链路全部 {len(failed_sources)} 个业务来源查询失败，"
                f"台账不可用：{detail}")
        if failed_sources:
            self._log(f"  [警告] {len(failed_sources)} 个来源查询失败："
                      + "、".join(s for s, _ in failed_sources))
        return invoices, excluded

    # ── 汇总输出 ──

    def finalize(self, supp_invoices: list[dict], pool_invoices: list[dict],
                 excluded: list[dict]) -> dict:
        """跨链路去重 → 分类过滤 → 台账 xlsx + 打印册 PDF + 报告。"""
        all_invoices: list[dict] = []
        seen: dict[str, dict] = {}
        dup_count = 0
        for inv in supp_invoices + pool_invoices:
            key = invoice_dedupe_key(inv)
            if key != "k:0.00||" and key in seen:
                dup_count += 1
                seen[key]["remark"] = (seen[key].get("remark", "") +
                                       "；与他单重复，仅计一次").lstrip("；")
                continue
            seen[key] = inv
            all_invoices.append(inv)

        kept: list[dict] = []
        dropped: list[dict] = []
        dropped_output: list[dict] = []
        dropped_invalid: list[dict] = []
        pending_einvoice: list[dict] = []
        for inv in all_invoices:
            # 闸门0（方向）：销售方=本方公司 → 销项发票，不进进项抵扣台账。
            # 2026-10-26 事故：某商户撤场的两张红字专票销售方是本公司，
            # 被当成进项专票入账，且金额解析错误，把合计放大到 2.65e19。
            if str(inv.get("direction") or "") == "out":
                inv = dict(inv)
                _append_remark(inv, "销售方为本方公司，属销项发票，不计入进项抵扣")
                dropped_output.append(inv)
                continue
            if not self.include_all and not inv.get("deductible"):
                dropped.append(inv)
                continue
            # 闸门1（金额合理性）：解析不出票面金额 / 金额超 1 亿 /
            # 不含税+税额≠价税合计 / 正负号不一致 → 待人工复核，不进台账。
            # 旧实现只判 amount_total is None，天量错误金额可一路进汇总。
            ok_amt, amt_reason = validate_amounts(inv)
            if not ok_amt:
                inv = dict(inv)
                inv["amount_check"] = amt_reason
                _append_remark(inv, f"金额校验不通过：{amt_reason}")
                dropped_invalid.append(inv)
                continue
            # 防御兜底2：税额缺失时按票面税率反推（某劳务等价税合计
            # 三元组配对失败的发票，税率 6% 明确可反推）。
            # 红字票（负数）同样要补，故此处只判「非零」。
            if inv.get("amount_tax") is None and to_float(
                    inv.get("amount_total"), default=0) != 0:
                _fill_missing_tax(inv)
            # 旅客运输**电子普票**（非客票/行程单/专票）：39号公告口径可抵
            # （票面税额），但用户审慎口径默认**分离为待定清单**——
            # 不进主台账、不合并打印；--include-passenger-einvoice 纳入
            is_pass_einvoice = (
                not self.include_passenger_einvoice
                and not inv.get("ticket_kind")
                and "专用" not in str(inv.get("invoice_type", ""))
                and inv.get("passenger"))
            if is_pass_einvoice:
                pending_einvoice.append(inv)
                continue
            # 跨年度提示：开票日期早于窗口年度 1 月 1 日（如 2026-10 窗口
            # 出现 2025-12-29 发票），需人工确认是否已在以前年度抵扣。
            inv_year = (self.date_start or "")[:4]
            inv_date = str(inv.get("invoice_date") or "")[:10]
            if (inv_year.isdigit() and inv_date
                    and inv_date < f"{inv_year}-01-01"):
                inv = dict(inv)
                _append_remark(
                    inv,
                    f"开票日期 {inv_date} 早于 {inv_year} 年，"
                    "请确认未在以前年度申报抵扣",
                )
            kept.append(inv)

        period = f"{self.date_start or '不限'}_{self.date_end or '至今'}"
        kept.sort(key=lambda x: (str(x.get("business_source", "")),
                                 str(x.get("invoice_date") or ""),
                                 str(x.get("invoice_no") or "")))

        # 台账行（含未纳入标记列值）
        ledger_rows = []
        for i, inv in enumerate(kept, 1):
            ledger_rows.append(_ledger_row_for(inv, i))

        # 口径文字按窗口月份动态生成（旧实现写死「9月结账」，10 月窗口
        # 仍显示 9 月，与内容矛盾）
        period_label = _period_label(self.date_start)
        subtitle = (f"口径：{period_label}—发票补录单（审批通过，当期补录计提）+ 付款池"
                    f"（付款成功=实际支付日期非空）｜含专用发票/飞机行程单/"
                    f"火车票/汽车票｜窗口：{self.date_start or '不限'} — "
                    f"{self.date_end or '至今'}｜共 {len(kept)} 张"
                    f"（不可抵 {len(dropped)} 张，销项排除 {len(dropped_output)} 张，"
                    f"解析异常 {len(dropped_invalid)} 张，跨单重复 {dup_count} 张）"
                    f"｜生成 {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        title = "进项抵扣对账台账"

        extra_sheets: list[tuple[str, list[dict], str]] = []
        if dropped_output:
            extra_sheets.append((
                "已排除-销项发票",
                [_ledger_row_for(i, n) for n, i in enumerate(dropped_output, 1)],
                "以下发票的**销售方为本方公司**，属销项发票（或销项红字发票），"
                "不属于进项抵扣范围，故不计入主台账、不合并打印；"
                "列出仅供与销项台账/申报表核对。",
            ))
        if dropped_invalid:
            extra_sheets.append((
                "待复核-解析异常",
                [_ledger_row_for(i, n) for n, i in enumerate(dropped_invalid, 1)],
                "以下发票未通过金额合理性校验（无票面金额/金额超 1 亿/"
                "价税合计≠不含税+税额/正负号不一致），**未计入主台账**。"
                "请核对原票后在下一期手工调整，或按备注原因修正 PDF 解析。",
            ))
        if pending_einvoice:
            extra_sheets.append((
                "待定-旅客运输电子普票",
                [_ledger_row_for(i, n) for n, i in enumerate(pending_einvoice, 1)],
                "政策依据：财税2019年39号公告——国内旅客运输服务的增值税电子普"
                "通发票可按票面税额抵扣（限公司抬头、本单位员工出差）；默认未纳"
                "入主台账，确认可抵后用 --include-passenger-einvoice 纳入。",
            ))

        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        xlsx_path = self.ledger_dir / f"进项抵扣对账台账_{period}.xlsx"
        count, total_amount = build_ledger_xlsx(
            ledger_rows, xlsx_path, title, subtitle,
            extra_sheets=extra_sheets or None)

        # 打印册：按链路分节，仅含有 PDF 文件的发票。
        # 元素带 page_no：多页合订附件（「电子发票-曲靖往返.pdf」2 页）
        # 旧实现整文件合并，同一张票会打印两遍（22 页 / 16 张票）。
        sections: list[tuple[str, list[tuple[str, Path, int]]]] = []
        sec_defs = [
            (f"一、发票补录单进项发票（审批通过，{self.date_start} 起）", SUPP_SOURCE),
            ("二、付款池会计进项发票（已审批完已通过）", None),
        ]
        for sec_title, src in sec_defs:
            items = []
            for inv in kept:
                if src is not None and inv.get("business_source") != src:
                    continue
                if src is None and inv.get("business_source") == SUPP_SOURCE:
                    continue
                pdf_name = inv.get("pdf_file") or ""
                if not pdf_name:
                    continue
                doc_dir = self.invoice_dir / safe_filename(
                    inv.get("source_doc_no", ""), 60)
                # 附件按类型分子目录（invoice/attachment/…），递归找同名文件
                pdf_path = None
                for cand in doc_dir.rglob(pdf_name):
                    if cand.is_file():
                        pdf_path = cand
                        break
                if pdf_path is None:
                    stem = Path(pdf_name).stem
                    cands = [p for p in doc_dir.rglob(f"{stem}*")
                             if p.is_file()]
                    pdf_path = cands[0] if cands else None
                if pdf_path is None:
                    self.debug.log("bundle_file_missing",
                                   doc=inv.get("source_doc_no"),
                                   file=pdf_name)
                    continue
                label = (f"{inv.get('invoice_no') or '无号码'} "
                         f"{to_float(inv.get('amount_total')) or 0:,.2f}元 "
                         f"{str(inv.get('seller_name', ''))[:18]} "
                         f"{inv.get('invoice_date', '')}")
                try:
                    page_no = max(1, int(inv.get("page_no") or 1))
                except (TypeError, ValueError):
                    page_no = 1
                items.append((label, pdf_path, page_no))
            items.sort(key=lambda it: it[0])
            sections.append((sec_title, items))

        supp_total = sum(to_float(x.get("amount_total")) or 0.0
                         for x in kept if x.get("business_source") == SUPP_SOURCE)
        pool_total = sum(to_float(x.get("amount_total")) or 0.0
                         for x in kept if x.get("business_source") != SUPP_SOURCE)
        cover = [
            "进项发票合并打印",
            f"窗口：{self.date_start or '不限'} — {self.date_end or '至今'}",
            f"口径：发票补录单（审批通过）+ 付款池会计（已审批完已通过）",
            f"发票张数：{len(kept)} 张（补录单 {sum(1 for x in kept if x.get('business_source') == SUPP_SOURCE)} 张"
            f" / 付款池 {sum(1 for x in kept if x.get('business_source') != SUPP_SOURCE)} 张）",
            f"含税合计：¥{total_amount:,.2f}（补录单 ¥{supp_total:,.2f} / 付款池 ¥{pool_total:,.2f}）",
            f"可抵税额合计：¥{sum(to_float(x.get('amount_tax')) or 0.0 for x in kept):,.2f}",
            f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
            "注：扫描件发票字段留空，见台账备注「需人工核对」",
        ]
        bundle_path = self.out_root / f"进项发票合并打印_{period}.pdf"
        ok, pages, actual_bundle = merge_invoice_bundle(
            sections, bundle_path, cover)
        if ok and actual_bundle != str(bundle_path):
            bundle_path = Path(actual_bundle)

        report = {
            "date_start": self.date_start,
            "date_end": self.date_end or "至今",
            "lookback_days": self.lookback_days,
            "include_all": self.include_all,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "invoice_count": len(kept),
            "total_amount": total_amount,
            "deduct_tax_total": round(sum(to_float(x.get("amount_tax")) or 0.0
                                          for x in kept), 2),
            "no_tax_total": round(sum(to_float(x.get("amount_no_tax")) or 0.0
                                      for x in kept), 2),
            "transport_count": sum(1 for x in kept if x.get("transport")),
            "need_manual_count": len(dropped_invalid) + sum(
                1 for x in kept if x.get("data_source") == "需人工核对"),
            "duplicate_skipped": dup_count,
            "dropped_not_deductible": [
                {"invoice_no": x.get("invoice_no", ""),
                 "seller_name": x.get("seller_name", ""),
                 "amount_total": x.get("amount_total"),
                 "source_doc_no": x.get("source_doc_no", ""),
                 "reason": x.get("deductible_reason", "")}
                for x in dropped],
            "dropped_output_invoices": [
                {"invoice_no": x.get("invoice_no", ""),
                 "seller_name": x.get("seller_name", ""),
                 "buyer_name": x.get("buyer_name", ""),
                 "amount_total": x.get("amount_total"),
                 "amount_tax": x.get("amount_tax"),
                 "invoice_date": x.get("invoice_date", ""),
                 "source_doc_no": x.get("source_doc_no", ""),
                 "project": x.get("project", ""),
                 "reason": "销售方为本方公司，属销项发票"}
                for x in dropped_output],
            "dropped_invalid_invoices": [
                {"invoice_no": x.get("invoice_no", ""),
                 "seller_name": x.get("seller_name", ""),
                 "amount_total": x.get("amount_total"),
                 "source_doc_no": x.get("source_doc_no", ""),
                 "pdf_file": x.get("pdf_file", ""),
                 "reason": x.get("amount_check", "") or "金额校验不通过"}
                for x in dropped_invalid],
            "passenger_einvoice_pending": {
                "count": len(pending_einvoice),
                "amount_total": round(sum(to_float(x.get("amount_total")) or 0.0
                                          for x in pending_einvoice), 2),
                "amount_tax": round(sum(to_float(x.get("amount_tax")) or 0.0
                                        for x in pending_einvoice), 2),
                "policy_note": ("财税2019年39号公告：国内旅客运输服务的增值税"
                                "电子普通发票可按票面税额抵扣（限公司抬头、本单位"
                                "员工出差）；默认未纳入，确认后加 "
                                "--include-passenger-einvoice"),
                "invoices": pending_einvoice,
            },
            "excluded_docs": excluded,
            "excluded_docs_count": len(excluded),
            "excluded_reasons": _count_by_key(excluded, "reason"),
            "ledger_xlsx": str(xlsx_path),
            "merged_pdf": str(bundle_path) if ok else "",
            "merged_pages": pages,
            "invoices": kept,
        }
        report_path = resolve_under(self.out_root, "台账报告.json")
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8")

        self._log("=" * 56)
        self._log(f"台账: {xlsx_path}（{count} 张 / 含税 ¥{total_amount:,.2f}）")
        self._log(f"打印册: {bundle_path}（{pages} 页）" if ok
                  else "打印册: 失败或无可合并发票 PDF")
        self._log(f"未纳入（非可抵扣）: {len(dropped)} 张；"
                  f"销项排除: {len(dropped_output)} 张；"
                  f"解析异常待复核: {len(dropped_invalid)} 张；"
                  f"跨单重复: {dup_count} 张")
        if pending_einvoice:
            self._log(f"待定-旅客运输电子普票: {len(pending_einvoice)} 张"
                      f"（含税 ¥{sum(to_float(x.get('amount_total')) or 0.0 for x in pending_einvoice):,.2f}"
                      f"/税额 ¥{sum(to_float(x.get('amount_tax')) or 0.0 for x in pending_einvoice):,.2f}）"
                      f"——未计入台账，见台账「待定」页；确认可抵加 "
                      f"--include-passenger-einvoice")
        self._log(f"报告: {report_path}")
        self._log("=" * 56)

        # DEBUG 收尾：问题汇总（供 dev/analyze_debug.py / 人工排查）
        if self.debug.enabled:
            try:
                self.debug.close(summary={
                    "window": f"{self.date_start}~{self.date_end or '至今'}",
                    "invoice_count": len(kept),
                    "dropped_not_deductible": len(dropped),
                    "dropped_output_invoices": len(dropped_output),
                    "dropped_invalid_invoices": len(dropped_invalid),
                    "duplicate_skipped": dup_count,
                    "need_manual_count": report["need_manual_count"],
                    "excluded_docs": len(excluded),
                    "excluded_reasons": _count_by_key(excluded, "reason"),
                    "invoice_data_source": _count_by_key(kept, "data_source"),
                    "ledger_xlsx": str(xlsx_path),
                    "merged_pdf": str(bundle_path) if ok else "",
                })
                self._log(f"DEBUG 采集: {self.debug.dir}")
            except Exception as e:
                log_error("DEBUG收尾", e)
        return report

    async def run(self, limit: int | None = None,
                  skip_supp: bool = False, skip_pool: bool = False) -> dict:
        """主流程：两链路 → finalize。"""
        self.invoice_dir.mkdir(parents=True, exist_ok=True)
        supp_invoices: list[dict] = []
        pool_invoices: list[dict] = []
        excluded: list[dict] = []
        if not skip_supp:
            supp_invoices, exc = await self.run_supplement(limit)
            excluded.extend(exc)
        if not skip_pool:
            pool_invoices, exc = await self.run_pool(limit)
            excluded.extend(exc)
        return self.finalize(supp_invoices, pool_invoices, excluded)


# ── 小工具 ──

def _shift_date(date_str: str, days: int) -> str:
    """日期字符串平移 days 天（负数前移）；空串原样返回。"""
    if not date_str:
        return ""
    try:
        d = datetime.strptime(date_str[:10], "%Y-%m-%d")
    except ValueError:
        return date_str
    from datetime import timedelta
    return (d + timedelta(days=days)).strftime("%Y-%m-%d")


def _pool_project(rec: dict) -> str:
    """付款池行项目归属：成本中心优先，公司代码兜底。"""
    from invoice_supplement import project_from_cost_center
    from download_payments import resolve_project
    return (project_from_cost_center(str(rec.get("cost_center", "") or ""))
            or resolve_project(str(rec.get("company_code", "") or "")) or "未归属")


def _count_by_key(rows: list[dict], key: str) -> dict[str, int]:
    """按字段值计数（DEBUG 汇总/报告用）。"""
    out: dict[str, int] = {}
    for r in rows:
        v = str(r.get(key, "") or "")
        if not v:
            v = "(空)"
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def _period_label(date_start: str) -> str:
    """窗口起点 → 「YYYY年M月结账」口径标签（解析失败则原样返回）。"""
    s = str(date_start or "").strip()
    m = re.match(r"(\d{4})-(\d{1,2})", s)
    if m:
        return f"{m.group(1)}年{int(m.group(2))}月结账"
    return "当期结账"


def _append_remark(inv: dict, text: str) -> None:
    """就地追加备注段（去重、空段忽略、分号连接）。"""
    seg = str(text or "").strip()
    if not seg:
        return
    cur = str(inv.get("remark") or "").strip()
    if seg in cur:
        return
    inv["remark"] = f"{cur}；{seg}" if cur else seg


def _fill_missing_tax(inv: dict) -> None:
    """就地补齐缺失的可抵税额（按票面税率反推）。

    某劳务等价税合计三元组配对失败的发票：含税金额与税率明确
    （如 6%），税额 = 含税 ÷ (1+税率) × 税率，不含税 = 含税 − 税额。
    红字票金额为负，税额随符号一起为负（抵扣期冲减），故只排除 0。
    """
    total = to_float(inv.get("amount_total"), default=0)
    if not total:
        return
    rate = None
    m = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%", str(inv.get("tax_rate") or ""))
    if m:
        v = float(m.group(1))
        if 0 < v <= 20:
            rate = v / 100.0
    if rate is None:
        return
    tax = round(total / (1 + rate) * rate, 2)
    inv["amount_tax"] = tax
    if inv.get("amount_no_tax") is None:
        inv["amount_no_tax"] = round(total - tax, 2)
    inv["remark"] = (str(inv.get("remark", "") or "") +
                     "；税额按票面税率反推").lstrip("；")


def _ledger_row_for(inv: dict, seq: int) -> dict:
    """发票记录 → 台账行（字段名见 LEDGER_HEADERS）。"""
    row = {f: inv.get(f, "") for f, _, _ in LEDGER_HEADERS}
    row["seq"] = seq
    row["transport"] = "是" if inv.get("transport") else ""
    kind = ("飞机行程单" if inv.get("ticket_kind") == "air" else
            "火车票" if inv.get("ticket_kind") == "rail" else
            "汽车票" if inv.get("ticket_kind") == "road" else "")
    row["invoice_kind"] = kind or ("专用发票" if "专用" in str(
        inv.get("invoice_type", "")) else
        ("普通发票" if "普通" in str(inv.get("invoice_type", ""))
         else str(inv.get("invoice_type", "") or "其他")))
    row["source_date"] = str(inv.get("pay_date") or
                             inv.get("apply_date") or "")[:10]
    # 备注段：解析备注 + 可抵/不可抵依据 + 红字提示。
    # 旧实现只在「可抵」时写依据，不可抵行备注空白——GUI 勾选项
    # 「纳入全部发票（含不可抵普票，备注标注）」名不副实。
    total = to_float(inv.get("amount_total"), default=0)
    segs = [inv.get("remark", "")]
    is_output = str(inv.get("direction") or "") == "out"
    if is_output:
        # 销项票不写「可抵扣依据」，避免排除页看起来像可抵
        pass
    elif inv.get("deductible"):
        segs.append(f"可抵扣依据:{inv.get('deductible_reason', '')}")
    elif inv.get("deductible_reason"):
        segs.append(f"不可抵扣:{inv['deductible_reason']}")
    if total < 0:
        segs.append("红字发票，冲减进项税额")
    if inv.get("amount_check"):
        segs.append(f"金额校验:{inv['amount_check']}")
    row["remark"] = "；".join(s for s in segs if s)
    return row


# ── CLI ──

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="进项抵扣对账工具（发票补录单 + 付款池会计 → 打印册 + 按项目台账）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--date-start", type=str, default=DEFAULT_DATE_START,
                        help=f"审批/制单窗口起点（默认 {DEFAULT_DATE_START}）")
    parser.add_argument("--date-end", type=str, default=DEFAULT_DATE_END,
                        help="窗口止（默认空=至今）")
    parser.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS,
                        help=f"服务端查询窗口向前放宽天数（默认 {DEFAULT_LOOKBACK_DAYS}，"
                             f"覆盖早制单晚审批单据；保留仍按窗口规则判定）")
    parser.add_argument("--sources", type=str, default=None,
                        help="付款池业务来源，逗号分隔（默认 7 类常见来源）")
    parser.add_argument("--limit", type=int, default=None,
                        help="每链路最多处理单据数（测试用）")
    parser.add_argument("--skip-supp", action="store_true", default=False,
                        help="跳过发票补录单链路")
    parser.add_argument("--skip-pool", action="store_true", default=False,
                        help="跳过付款池链路")
    parser.add_argument("--include-all", action="store_true", default=False,
                        help="纳入全部发票（含不可抵扣普票，备注标注）")
    parser.add_argument("--include-passenger-einvoice", action="store_true",
                        default=False,
                        help="将「旅客运输电子普票」（网约车/客运服务费数电普票）"
                             "计入主台账并合并打印（39号公告口径可抵；默认分离为"
                             "待定清单不计入）")
    parser.add_argument("--output-dir", type=str, default=None,
                        help="输出根目录（默认 output/input_vat_ledger）")
    parser.add_argument("--username", type=str, default=None,
                        help="登录用户名（默认 .env USERNAME）")
    parser.add_argument("--password", type=str, default=None,
                        help="登录密码（默认 .env PASSWORD）")
    parser.add_argument("--headless", action="store_true", default=False,
                        help="无头模式")
    parser.add_argument("--debug-run", action="store_true", default=False,
                        help="开启 DEBUG 采集（落 output/input_vat_ledger_dev/"
                             "run_*/：逐事件 trace.jsonl + 单据级 dump + "
                             "问题汇总 summary.json）")
    parser.add_argument("--debug", action="store_true", default=False,
                        help="开启 DEBUG 日志")
    return parser.parse_args(argv)


async def main_async(args: argparse.Namespace) -> dict:
    config.ensure_directories()
    if getattr(args, "debug", False):
        from logger import enable_debug_logging
        log_console(f"DEBUG 日志: {enable_debug_logging()}", "进项台账")
    bm = BrowserManager(headless=getattr(args, "headless", False))
    await bm.start()
    try:
        auth = AuthManager(bm, username=args.username, password=args.password)
        if not await auth.login():
            log_error("进项台账", "登录失败")
            return {}
        nav = Navigator(bm, username=args.username, password=args.password)
        if not await nav.navigate_to_target():
            log_error("进项台账", nav.failure_message())
            return {}
        sources = None
        if getattr(args, "sources", None):
            sources = [s.strip() for s in args.sources.split(",") if s.strip()]
        ledger = InputVatLedger(
            bm,
            date_start=args.date_start,
            date_end=args.date_end,
            lookback_days=args.lookback_days,
            sources=sources,
            output_dir=Path(args.output_dir) if args.output_dir else None,
            include_all=args.include_all,
            include_passenger_einvoice=args.include_passenger_einvoice,
            debug=getattr(args, "debug_run", False),
        )
        return await ledger.run(limit=args.limit,
                                skip_supp=args.skip_supp,
                                skip_pool=args.skip_pool)
    finally:
        await bm.close()


def main() -> None:
    # exe/GBK 控制台编码保护（中文 + 符号输出防 UnicodeEncodeError）
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                      errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8",
                                      errors="replace")
    except Exception:
        pass
    args = parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
