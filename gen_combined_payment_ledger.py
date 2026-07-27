"""生成合同付款单、合同分摊付款单、付款单合并台账。

从原始 JSON 数据中筛选出 2026.1.1-2026.6.30 已入账的三个付款类型记录，
合并生成一个美化的 Excel 台账文件，按业务来源分组展示。
"""

import json
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

from config import OUTPUT_DIR, COMPANY_CODE_MAP


# ── 数据源（默认值，可通过参数覆盖）──────────────────────────
# 原始数据文件按时间戳命名（原始数据_YYYYMMDD_HHMMSS.json），每次抓取会生成新文件，
# 因此不再硬编码具体文件名，而是在调用时（懒加载）自动选取 output 目录下最新的一个。


def _find_latest_raw_data() -> Path:
    """查找最新的原始数据 JSON 文件。

    在 OUTPUT_DIR 下匹配 原始数据_*.json，并按文件修改时间（st_mtime）
    降序排序，返回最新的一个。

    Returns:
        最新的原始数据文件路径。

    Raises:
        FileNotFoundError: 当 OUTPUT_DIR 下不存在任何匹配文件时抛出。
    """
    candidates = sorted(
        OUTPUT_DIR.glob("原始数据_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"未找到原始数据文件，请检查 {OUTPUT_DIR}")
    return candidates[0]

# 日期范围（含两端）
DATE_START = datetime(2026, 1, 1)
DATE_END = datetime(2026, 6, 30)

# 目标业务来源
TARGET_SOURCES = {"合同付款单", "合同分摊付款单", "付款单"}

# ── 表头定义 ─────────────────────────────────────────────
# (内部字段名, 中文显示名, 列宽)
COMBINED_HEADERS = [
    ("document_no", "单据编号", 24),
    ("company_code", "公司代码", 10),
    ("project_name", "项目名称", 18),
    ("applicant", "申请人", 10),
    ("payment_object_name", "收款人", 10),
    ("payment_no", "付款编号", 24),
    ("business_source", "业务来源", 16),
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


# ── 数据解析 ─────────────────────────────────────────────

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


# ── 数据加载与过滤 ─────────────────────────────────────────

def load_and_filter(raw_path: Path) -> list[dict]:
    """加载原始数据，按业务来源过滤三种付款类型、已入账、日期范围。

    Args:
        raw_path: 原始 JSON 数据文件路径。

    Returns:
        按（业务来源 → 实际付款日期）排序的记录列表。
    """
    with open(raw_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    filtered: list[dict] = []

    for r in data:
        source = r.get("business_source", "")

        # 只取三种目标业务来源
        if source not in TARGET_SOURCES:
            continue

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

        filtered.append(r)

    # 排序：业务来源优先（合同付款单->合同分摊付款单->付款单），再按实际付款日期升序
    source_order = {"合同付款单": 0, "合同分摊付款单": 1, "付款单": 2}

    filtered.sort(key=lambda x: (
        source_order.get(x.get("business_source", ""), 99),
        parse_date(x.get("actual_payment_date", "")) or datetime.min,
    ))

    return filtered


# ── Excel 导出 ────────────────────────────────────────────

def _build_excel(records: list[dict], filepath: Path,
                 title_text: str, date_range_text: str) -> tuple[int, float]:
    """构建美化的 Excel 台账文件。

    特性：
    - 标题行（合并单元格）+ 副信息行
    - 专业表头（深蓝底白字加粗）
    - 隔行变色（浅蓝/白）
    - 金额右对齐 + 千分位格式
    - 日期居中
    - 合计行（含业务来源分组小计）
    - 冻结首行 + 自动筛选
    - 边框、列宽优化

    Args:
        records: 记录列表。
        filepath: 输出文件路径。
        title_text: 标题文本。
        date_range_text: 日期范围说明文本。

    Returns:
        (总笔数, 总金额) 元组。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "付款合并台账"

    n_cols = len(COMBINED_HEADERS)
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

    # 分组小计样式
    subtotal_font = Font(name="微软雅黑", bold=True, size=10, color="375623")
    subtotal_fill = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")

    # 总计样式
    summary_font = Font(name="微软雅黑", bold=True, size=11, color="1F4E79")
    summary_fill = PatternFill(start_color="BDD7EE", end_color="BDD7EE", fill_type="solid")

    # ── 预计算金额列索引 ──
    amount_col_idx = None
    for idx, (field_name, _, _) in enumerate(COMBINED_HEADERS, 1):
        if field_name == "applied_payment_amount":
            amount_col_idx = idx
            break

    # 日期字段索引（用于居中显示）
    date_fields = {"actual_payment_date", "planned_payment_date",
                   "accounting_date", "reimbursement_date"}

    # 居中对齐字段
    center_fields = {"company_code", "status", "business_source",
                     "payment_method", "project_name"}

    # ── 标题行（第1行）──
    ws.merge_cells(f"A1:{last_col_letter}1")
    title_cell = ws.cell(row=1, column=1, value=title_text)
    title_cell.font = title_font
    title_cell.alignment = title_alignment
    ws.row_dimensions[1].height = 32

    # ── 副信息行（第2行）──
    ws.merge_cells(f"A2:{last_col_letter}2")
    sub_cell = ws.cell(row=2, column=1, value=date_range_text)
    sub_cell.font = subtitle_font
    sub_cell.alignment = subtitle_alignment
    ws.row_dimensions[2].height = 22

    # ── 表头行（第3行）──
    HEADER_ROW = 3
    for col_idx, (_, display, _) in enumerate(COMBINED_HEADERS, 1):
        cell = ws.cell(row=HEADER_ROW, column=col_idx, value=display)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border
    ws.row_dimensions[HEADER_ROW].height = 30

    # ── 数据行（按业务来源分组展示，组间插入小计行）──
    # 构建分组索引：(group_start, group_end, source_name, records_in_group)
    groups: list[tuple[int, int, str, list[dict]]] = []
    if records:
        current_source = records[0].get("business_source", "未知")
        group_start = 0
        for i, rec in enumerate(records):
            src = rec.get("business_source", "未知")
            if src != current_source:
                groups.append((group_start, i, current_source, records[group_start:i]))
                current_source = src
                group_start = i
        groups.append((group_start, len(records), current_source, records[group_start:]))

    grand_total_amount = 0.0
    global_row_counter = 0  # 数据行的全局计数（用于隔行变色）

    # 跟踪小计行对应的组（用于后续计算总计行位置）
    subtotal_rows: list[int] = []

    # 当前 Excel 行号（从表头之后开始）
    current_excel_row = HEADER_ROW + 1

    for g_idx, (g_start, g_end, source_name, group_records) in enumerate(groups):
        if g_idx > 0:
            # 在组间插入一个空行（分隔）
            for col_idx in range(1, n_cols + 1):
                cell = ws.cell(row=current_excel_row, column=col_idx)
                cell.border = Border()  # 无边框的空行
            ws.row_dimensions[current_excel_row].height = 8
            current_excel_row += 1

        group_amount = 0.0

        for row_offset, record in enumerate(group_records):
            local_row = row_offset  # 组内行索引
            row_fill = even_fill if (global_row_counter % 2 == 0) else odd_fill

            for col_idx, (field_name, _, _) in enumerate(COMBINED_HEADERS, 1):
                value = record.get(field_name, "")
                cell = ws.cell(row=current_excel_row, column=col_idx)
                cell.font = data_font
                cell.border = thin_border
                cell.fill = row_fill

                if field_name == "applied_payment_amount":
                    amt = parse_amount(value)
                    cell.value = amt
                    cell.number_format = '#,##0.00'
                    cell.alignment = right_alignment
                    group_amount += amt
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

            ws.row_dimensions[current_excel_row].height = 20
            current_excel_row += 1
            global_row_counter += 1

        # 小计行
        grand_total_amount += group_amount
        subtotal_start_row = current_excel_row

        # 小计标签合并到金额列前一列
        if amount_col_idx and amount_col_idx > 1:
            merge_end = amount_col_idx - 1
            ws.merge_cells(
                f"A{subtotal_start_row}:{get_column_letter(merge_end)}{subtotal_start_row}"
            )
        label_text = f"小计：{source_name}"
        label_cell = ws.cell(row=subtotal_start_row, column=1, value=label_text)
        label_cell.font = subtotal_font
        label_cell.fill = subtotal_fill
        label_cell.alignment = Alignment(horizontal="right", vertical="center")
        label_cell.border = thin_border

        if amount_col_idx:
            amt_cell = ws.cell(row=subtotal_start_row, column=amount_col_idx, value=group_amount)
            amt_cell.font = subtotal_font
            amt_cell.fill = subtotal_fill
            amt_cell.alignment = right_alignment
            amt_cell.border = thin_border
            amt_cell.number_format = '#,##0.00'

        # 笔数放在金额列后一列
        count_col = amount_col_idx + 1 if amount_col_idx else n_cols - 1
        count_cell = ws.cell(row=subtotal_start_row, column=count_col,
                             value=f"{len(group_records)} 笔")
        count_cell.font = subtotal_font
        count_cell.fill = subtotal_fill
        count_cell.alignment = center_alignment
        count_cell.border = thin_border

        # 填充小计行剩余单元格（含合并区域内的非主单元格）
        for col_idx in range(1, n_cols + 1):
            cell = ws.cell(row=subtotal_start_row, column=col_idx)
            if cell.value is None:
                cell.fill = subtotal_fill
                cell.border = thin_border

        ws.row_dimensions[subtotal_start_row].height = 24
        subtotal_rows.append(subtotal_start_row)
        current_excel_row += 1

    # ── 总计行 ──
    # 如果没有任何记录，只显示空总计行
    summary_row = current_excel_row

    if amount_col_idx and amount_col_idx > 1:
        merge_end = amount_col_idx - 1
        ws.merge_cells(
            f"A{summary_row}:{get_column_letter(merge_end)}{summary_row}"
        )
    summary_label = ws.cell(row=summary_row, column=1, value="合计")
    summary_label.font = summary_font
    summary_label.fill = summary_fill
    summary_label.alignment = Alignment(horizontal="right", vertical="center")
    summary_label.border = thin_border

    if amount_col_idx:
        amt_cell = ws.cell(row=summary_row, column=amount_col_idx, value=grand_total_amount)
        amt_cell.font = summary_font
        amt_cell.fill = summary_fill
        amt_cell.alignment = right_alignment
        amt_cell.border = thin_border
        amt_cell.number_format = '#,##0.00'

    count_col = amount_col_idx + 1 if amount_col_idx else n_cols - 1
    count_cell = ws.cell(row=summary_row, column=count_col,
                         value=f"共 {len(records)} 笔")
    count_cell.font = summary_font
    count_cell.fill = summary_fill
    count_cell.alignment = center_alignment
    count_cell.border = thin_border

    # 填充总计行剩余单元格
    for col_idx in range(1, n_cols + 1):
        cell = ws.cell(row=summary_row, column=col_idx)
        if cell.value is None:
            cell.fill = summary_fill
            cell.border = thin_border

    ws.row_dimensions[summary_row].height = 28

    # ── 列宽 ──
    for col_idx, (_, _, width) in enumerate(COMBINED_HEADERS, 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    # ── 冻结表头 ──
    ws.freeze_panes = f"A{HEADER_ROW + 1}"

    # ── 自动筛选 ──
    # 筛选范围只包含数据行（不包含小计行和总计行是很难的，这里包含所有非标题行的区域）
    ws.auto_filter.ref = f"A{HEADER_ROW}:{last_col_letter}{summary_row - 1}"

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

    return len(records), grand_total_amount


# ── 公共接口 ──────────────────────────────────────────────

def generate_combined_ledger(
    raw_data_path: Path | None = None,
    output_path: Path | None = None,
) -> tuple[int, float]:
    """生成合同付款单+合同分摊付款单+付款单合并台账。

    Args:
        raw_data_path: 原始 JSON 数据文件路径。为 None 时自动选取 OUTPUT_DIR 下
                       最新的 原始数据_*.json 文件（见 _find_latest_raw_data）。
        output_path: 输出 Excel 文件路径，
                     默认 OUTPUT_DIR / "付款台账_三种付款单合并_2026上半年.xlsx"。

    Returns:
        (总笔数, 总金额) 元组。
    """
    raw_path = raw_data_path or _find_latest_raw_data()
    out_path = output_path or (
        OUTPUT_DIR / "付款台账_三种付款单合并_2026上半年.xlsx"
    )

    # 加载、过滤、排序
    records = load_and_filter(raw_path)

    # 按业务来源统计
    source_counts: dict[str, int] = {}
    source_amounts: dict[str, float] = {}
    for r in records:
        src = r.get("business_source", "未知")
        source_counts[src] = source_counts.get(src, 0) + 1
        amt = parse_amount(r.get("applied_payment_amount", 0))
        source_amounts[src] = source_amounts.get(src, 0.0) + amt

    total_amount = sum(source_amounts.values())

    # 构建副信息行文本
    source_strs = []
    source_order = ["合同付款单", "合同分摊付款单", "付款单"]
    for src in source_order:
        if src in source_counts:
            source_strs.append(
                f"{src}：{source_counts[src]}笔 / ¥{source_amounts.get(src, 0):,.2f}"
            )
    for src, cnt in sorted(source_counts.items()):
        if src not in source_order:
            source_strs.append(f"{src}：{cnt}笔 / ¥{source_amounts.get(src, 0):,.2f}")

    date_range_text = (
        f"统计期间：{DATE_START.strftime('%Y年%m月%d日')} — "
        f"{DATE_END.strftime('%Y年%m月%d日')}"
        f"　|　状态：已入账（已付款完成）"
        f"　|　{'　|　'.join(source_strs)}"
    )

    title_text = "付款台账（合同付款单·合同分摊付款单·付款单）"

    # 生成 Excel
    count, amount = _build_excel(records, out_path, title_text, date_range_text)

    # 终端输出汇总
    print()
    print("=" * 60)
    print(f"  付款合并台账已生成: {out_path}")
    print("-" * 60)
    for src in source_order:
        if src in source_counts:
            print(f"  {src}:  {source_counts[src]:>3} 笔 | ¥{source_amounts.get(src, 0):>14,.2f}")
    for src, cnt in sorted(source_counts.items()):
        if src not in source_order:
            print(f"  {src}:  {cnt:>3} 笔 | ¥{source_amounts.get(src, 0):>14,.2f}")
    print("-" * 60)
    print(f"  总计:        {len(records):>3} 笔 | ¥{total_amount:>14,.2f}")
    print("=" * 60)
    print()

    return count, total_amount


# ── CLI 入口 ──────────────────────────────────────────────

def main() -> None:
    """独立运行入口：自动选取最新的原始数据文件生成合并台账。"""
    raw_path = _find_latest_raw_data()
    print(f"使用原始数据文件: {raw_path}")
    generate_combined_ledger(raw_data_path=raw_path)


if __name__ == "__main__":
    main()
