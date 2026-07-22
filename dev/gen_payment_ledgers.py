"""生成付款池会计已付款完成的差旅费/招待费报销单台账。

从原始 JSON 数据中筛选出 2026.1.1-2026.6.30 已入账的记录，
按业务来源分为差旅报销单和业务招待报销单，
分别导出为美化的 Excel 台账文件。
"""

import json
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, Border, Side, PatternFill, NamedStyle
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

from config import OUTPUT_DIR, COMPANY_CODE_MAP


# ── 数据源 ──────────────────────────────────────────────
RAW_DATA_FILE = OUTPUT_DIR / "原始数据_20260701_080848.json"

# 日期范围（含两端）
DATE_START = datetime(2026, 1, 1)
DATE_END = datetime(2026, 6, 30)


# ── 表头定义 ─────────────────────────────────────────────
# (内部字段名, 中文显示名, 列宽)
TRAVEL_HEADERS = [
    ("document_no", "单据编号", 24),
    ("company_code", "公司代码", 10),
    ("project_name", "项目名称", 18),
    ("applicant", "申请人", 10),
    ("payment_object_name", "收款人", 10),
    ("payment_no", "付款编号", 24),
    ("business_source", "业务来源", 14),
    ("status", "状态", 10),
    ("applied_payment_amount", "付款金额(元)", 14),
    ("reimbursement_date", "报账日期", 12),
    ("planned_payment_date", "计划付款日期", 14),
    ("actual_payment_date", "实际付款日期", 14),
    ("accounting_date", "入账日期", 12),
    ("accounting_voucher_no", "会计凭证号", 12),
    ("payment_method", "付款方式", 12),
    ("outgoing_account_name", "汇出账户名称", 28),
    ("outgoing_bank_account", "汇出银行账号", 20),
    ("incoming_account_name", "汇入账户名称", 14),
    ("incoming_bank_account", "汇入银行账号", 22),
    ("incoming_bank_branch", "汇入银行分行", 22),
    ("handler", "经办人", 10),
    ("document_maker", "制单人", 10),
    ("remark", "备注", 20),
]

ENTERTAIN_HEADERS = [
    ("document_no", "单据编号", 24),
    ("company_code", "公司代码", 10),
    ("project_name", "项目名称", 18),
    ("applicant", "申请人", 10),
    ("payment_object_name", "收款人", 10),
    ("payment_no", "付款编号", 24),
    ("business_source", "业务来源", 14),
    ("status", "状态", 10),
    ("applied_payment_amount", "付款金额(元)", 14),
    ("reimbursement_date", "报账日期", 12),
    ("planned_payment_date", "计划付款日期", 14),
    ("actual_payment_date", "实际付款日期", 14),
    ("accounting_date", "入账日期", 12),
    ("accounting_voucher_no", "会计凭证号", 12),
    ("payment_method", "付款方式", 12),
    ("outgoing_account_name", "汇出账户名称", 28),
    ("outgoing_bank_account", "汇出银行账号", 20),
    ("incoming_account_name", "汇入账户名称", 14),
    ("incoming_bank_account", "汇入银行账号", 22),
    ("incoming_bank_branch", "汇入银行分行", 22),
    ("handler", "经办人", 10),
    ("document_maker", "制单人", 10),
    ("remark", "备注", 20),
]


# ── 金额解析 ─────────────────────────────────────────────
def parse_amount(value) -> float:
    """将字符串金额解析为浮点数。"""
    if value is None:
        return 0.0
    s = str(value).replace(",", "").replace("，", "").strip()
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def parse_date(value) -> datetime | None:
    """解析日期字符串，返回 datetime 对象。"""
    if not value:
        return None
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


# ── 记录过滤与准备 ─────────────────────────────────────────
def load_and_filter(raw_path: Path) -> tuple[list[dict], list[dict]]:
    """加载原始数据，按业务来源分类并按日期过滤。

    Returns:
        (travel_records, entertainment_records)
    """
    with open(raw_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    travel: list[dict] = []
    entertain: list[dict] = []

    for r in data:
        source = r.get("business_source", "")
        # 只取已入账（已付款完成）的记录
        status = r.get("status", "")
        if status != "已入账":
            continue

        # 按实际付款日期过滤
        pay_date = parse_date(r.get("actual_payment_date", ""))
        if pay_date is None:
            continue
        if not (DATE_START <= pay_date <= DATE_END):
            continue

        # 补充项目名称
        code = str(r.get("company_code", "")).strip()
        r["project_name"] = COMPANY_CODE_MAP.get(code, code)

        if source == "差旅报销单":
            travel.append(r)
        elif source == "业务招待报销单":
            entertain.append(r)

    # 按实际付款日期升序排序
    travel.sort(key=lambda x: parse_date(x.get("actual_payment_date", "")) or datetime.min)
    entertain.sort(key=lambda x: parse_date(x.get("actual_payment_date", "")) or datetime.min)

    return travel, entertain


# ── Excel 美化导出 ────────────────────────────────────────
def _build_excel(records: list[dict], headers: list, sheet_title: str,
                 filepath: Path, title_text: str) -> None:
    """构建美化的 Excel 台账文件。

    特性：
    - 标题行（合并单元格）+ 副信息行
    - 专业表头（深蓝底白字加粗）
    - 隔行变色（浅蓝/白）
    - 金额右对齐 + 千分位格式
    - 日期居中
    - 合计行
    - 冻结首行 + 自动筛选
    - 边框、列宽优化
    """
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title

    n_cols = len(headers)
    last_col_letter = get_column_letter(n_cols)

    # ── 样式定义 ──
    title_font = Font(name="微软雅黑", bold=True, size=16, color="1F4E79")
    title_alignment = Alignment(horizontal="center", vertical="center")
    subtitle_font = Font(name="微软雅黑", size=10, color="595959")
    subtitle_alignment = Alignment(horizontal="center", vertical="center")

    header_font = Font(name="微软雅黑", bold=True, size=11, color="FFFFFF")
    header_fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    thin_border = Border(
        left=Side(style="thin", color="B4C6E7"),
        right=Side(style="thin", color="B4C6E7"),
        top=Side(style="thin", color="B4C6E7"),
        bottom=Side(style="thin", color="B4C6E7"),
    )

    data_font = Font(name="微软雅黑", size=10)
    data_alignment = Alignment(vertical="center", wrap_text=True)
    center_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    right_alignment = Alignment(horizontal="right", vertical="center")

    even_fill = PatternFill(start_color="EAF1FB", end_color="EAF1FB", fill_type="solid")
    odd_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")

    summary_font = Font(name="微软雅黑", bold=True, size=11, color="1F4E79")
    summary_fill = PatternFill(start_color="BDD7EE", end_color="BDD7EE", fill_type="solid")

    # ── 标题行（第1行）──
    ws.merge_cells(f"A1:{last_col_letter}1")
    title_cell = ws.cell(row=1, column=1, value=title_text)
    title_cell.font = title_font
    title_cell.alignment = title_alignment
    ws.row_dimensions[1].height = 32

    # ── 副信息行（第2行）──
    ws.merge_cells(f"A2:{last_col_letter}2")
    date_range_text = f"统计期间：{DATE_START.strftime('%Y年%m月%d日')} — {DATE_END.strftime('%Y年%m月%d日')}　|　状态：已入账（已付款完成）　|　共 {len(records)} 笔"
    sub_cell = ws.cell(row=2, column=1, value=date_range_text)
    sub_cell.font = subtitle_font
    sub_cell.alignment = subtitle_alignment
    ws.row_dimensions[2].height = 22

    # ── 表头行（第3行）──
    HEADER_ROW = 3
    for col_idx, (_, display, _) in enumerate(headers, 1):
        cell = ws.cell(row=HEADER_ROW, column=col_idx, value=display)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border
    ws.row_dimensions[HEADER_ROW].height = 30

    # ── 数据行 ──
    total_amount = 0.0
    DATA_START_ROW = HEADER_ROW + 1

    amount_fields = {"applied_payment_amount"}
    date_fields = {"actual_payment_date", "planned_payment_date",
                   "accounting_date", "reimbursement_date"}
    center_fields = {"company_code", "status", "business_source",
                     "payment_method", "project_name"}

    for row_offset, record in enumerate(records):
        excel_row = DATA_START_ROW + row_offset
        row_fill = even_fill if (row_offset % 2 == 0) else odd_fill

        for col_idx, (field_name, _, _) in enumerate(headers, 1):
            value = record.get(field_name, "")

            cell = ws.cell(row=excel_row, column=col_idx)
            cell.font = data_font
            cell.border = thin_border
            cell.fill = row_fill

            if field_name in amount_fields:
                amt = parse_amount(value)
                cell.value = amt
                cell.number_format = '#,##0.00'
                cell.alignment = right_alignment
                total_amount += amt
            elif field_name in date_fields:
                dt = parse_date(value)
                if dt:
                    cell.value = dt.strftime("%Y-%m-%d")
                else:
                    cell.value = str(value) if value else ""
                cell.alignment = center_alignment
            elif field_name in center_fields:
                cell.value = str(value) if value else ""
                cell.alignment = center_alignment
            else:
                cell.value = str(value) if value else ""
                cell.alignment = data_alignment

        ws.row_dimensions[excel_row].height = 20

    # ── 合计行 ──
    summary_row = DATA_START_ROW + len(records)

    # 找到"付款金额"列索引
    amount_col_idx = None
    for idx, (field_name, _, _) in enumerate(headers, 1):
        if field_name == "applied_payment_amount":
            amount_col_idx = idx
            break

    # "合计"标签合并到金额列前一列为止
    if amount_col_idx and amount_col_idx > 1:
        merge_end_col = amount_col_idx - 1
        ws.merge_cells(
            f"A{summary_row}:{get_column_letter(merge_end_col)}{summary_row}"
        )
    summary_label = ws.cell(row=summary_row, column=1, value="合计")
    summary_label.font = summary_font
    summary_label.fill = summary_fill
    summary_label.alignment = Alignment(horizontal="right", vertical="center")
    summary_label.border = thin_border

    if amount_col_idx:
        amt_cell = ws.cell(row=summary_row, column=amount_col_idx, value=total_amount)
        amt_cell.font = summary_font
        amt_cell.fill = summary_fill
        amt_cell.alignment = right_alignment
        amt_cell.border = thin_border
        amt_cell.number_format = '#,##0.00'

    # 笔数放在金额列后一列
    count_col = amount_col_idx + 1 if amount_col_idx else n_cols - 1
    count_cell = ws.cell(row=summary_row, column=count_col, value=f"共 {len(records)} 笔")
    count_cell.font = summary_font
    count_cell.fill = summary_fill
    count_cell.alignment = center_alignment
    count_cell.border = thin_border

    # 填充合计行剩余单元格（含合并区域内的非主单元格）
    for col_idx in range(1, n_cols + 1):
        cell = ws.cell(row=summary_row, column=col_idx)
        if cell.value is None:
            cell.fill = summary_fill
            cell.border = thin_border

    ws.row_dimensions[summary_row].height = 26

    # ── 列宽 ──
    for col_idx, (_, _, width) in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    # ── 冻结首行（表头之下）──
    ws.freeze_panes = f"A{DATA_START_ROW}"

    # ── 自动筛选 ──
    ws.auto_filter.ref = f"A{HEADER_ROW}:{last_col_letter}{DATA_START_ROW + len(records) - 1}"

    # ── 页面设置（打印优化）──
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetupPr = PageSetupProperties(fitToPage=True)
    ws.page_margins.left = 0.3
    ws.page_margins.right = 0.3
    ws.page_margins.top = 0.4
    ws.page_margins.bottom = 0.4
    ws.print_title_rows = f"1:{HEADER_ROW}"

    # 保存
    filepath.parent.mkdir(parents=True, exist_ok=True)
    wb.save(filepath)


def main() -> None:
    """主函数：生成差旅费和招待费台账。"""
    if not RAW_DATA_FILE.exists():
        raise FileNotFoundError(f"原始数据文件不存在: {RAW_DATA_FILE}")

    travel, entertain = load_and_filter(RAW_DATA_FILE)
    print(f"[数据加载] 差旅报销单: {len(travel)} 条 | 业务招待报销单: {len(entertain)} 条")

    # 生成差旅费台账
    travel_path = OUTPUT_DIR / "付款池台账_差旅费报销单_2026上半年.xlsx"
    _build_excel(
        travel, TRAVEL_HEADERS, "差旅费报销单台账",
        travel_path, "差旅费报销单付款台账"
    )
    print(f"[导出完成] 差旅费台账: {travel_path}")

    # 生成招待费台账
    entertain_path = OUTPUT_DIR / "付款池台账_招待费报销单_2026上半年.xlsx"
    _build_excel(
        entertain, ENTERTAIN_HEADERS, "招待费报销单台账",
        entertain_path, "业务招待费报销单付款台账"
    )
    print(f"[导出完成] 招待费台账: {entertain_path}")

    # 汇总
    travel_total = sum(parse_amount(r.get("applied_payment_amount", 0)) for r in travel)
    entertain_total = sum(parse_amount(r.get("applied_payment_amount", 0)) for r in entertain)
    print()
    print("=" * 60)
    print(f"差旅费报销单:  {len(travel):>3} 笔 | 合计金额: ¥{travel_total:>12,.2f}")
    print(f"招待费报销单:  {len(entertain):>3} 笔 | 合计金额: ¥{entertain_total:>12,.2f}")
    print(f"总计:          {len(travel)+len(entertain):>3} 笔 | 合计金额: ¥{travel_total+entertain_total:>12,.2f}")
    print("=" * 60)


if __name__ == "__main__":
    main()
