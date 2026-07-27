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


class CombinedLedgerGenerator:
    """合同付款单+合同分摊付款单+付款单合并台账生成器。"""

    def __init__(
        self,
        output_dir: Path | None = None,
        date_start: datetime | None = None,
        date_end: datetime | None = None,
        company_code_map: dict[str, str] | None = None,
    ):
        self.output_dir = output_dir or OUTPUT_DIR
        self.date_start = date_start or DATE_START
        self.date_end = date_end or DATE_END
        self.company_code_map = company_code_map if company_code_map is not None else dict(COMPANY_CODE_MAP)

    # ── 数据源 ──

    def _find_latest_raw_data(self) -> Path:
        """查找最新的原始数据 JSON 文件。

        在 output_dir 下匹配 原始数据_*.json，并按文件修改时间（st_mtime）
        降序排序，返回最新的一个。

        Raises:
            FileNotFoundError: 当 output_dir 下不存在任何匹配文件时抛出。
        """
        candidates = sorted(
            self.output_dir.glob("原始数据_*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            raise FileNotFoundError(f"未找到原始数据文件，请检查 {self.output_dir}")
        return candidates[0]

    # ── 数据解析 ──

    @staticmethod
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

    @staticmethod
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

    # ── 数据加载与过滤 ──

    def load_and_filter(self, raw_path: Path) -> list[dict]:
        """加载原始数据，按业务来源过滤三种付款类型、已入账、日期范围。

        Returns:
            按（业务来源 → 实际付款日期）排序的记录列表。
        """
        with open(raw_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        filtered: list[dict] = []

        for r in data:
            source = r.get("business_source", "")
            if source not in TARGET_SOURCES:
                continue
            status = r.get("status", "")
            if status != "已入账":
                continue
            pay_date = self.parse_date(r.get("actual_payment_date", ""))
            if pay_date is None:
                continue
            if not (self.date_start <= pay_date <= self.date_end):
                continue
            code = str(r.get("company_code", "")).strip()
            r["project_name"] = self.company_code_map.get(code, code)
            filtered.append(r)

        source_order = {"合同付款单": 0, "合同分摊付款单": 1, "付款单": 2}
        filtered.sort(key=lambda x: (
            source_order.get(x.get("business_source", ""), 99),
            self.parse_date(x.get("actual_payment_date", "")) or datetime.min,
        ))
        return filtered

    # ── Excel 导出 ──

    def _build_excel(
        self,
        records: list[dict],
        filepath: Path,
        title_text: str,
        date_range_text: str,
    ) -> tuple[int, float]:
        """构建美化的 Excel 台账文件。

        特性：标题行+副信息行+专业表头+隔行变色+金额格式化+小计/合计+冻结+筛选+A3横版打印。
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

        subtotal_font = Font(name="微软雅黑", bold=True, size=10, color="375623")
        subtotal_fill = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")

        summary_font = Font(name="微软雅黑", bold=True, size=11, color="1F4E79")
        summary_fill = PatternFill(start_color="BDD7EE", end_color="BDD7EE", fill_type="solid")

        # ── 预计算金额列索引 ──
        amount_col_idx = None
        for idx, (field_name, _, _) in enumerate(COMBINED_HEADERS, 1):
            if field_name == "applied_payment_amount":
                amount_col_idx = idx
                break

        date_fields = {"actual_payment_date", "planned_payment_date",
                       "accounting_date", "reimbursement_date"}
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
        global_row_counter = 0
        subtotal_rows: list[int] = []
        current_excel_row = HEADER_ROW + 1

        for g_idx, (g_start, g_end, source_name, group_records) in enumerate(groups):
            if g_idx > 0:
                for col_idx in range(1, n_cols + 1):
                    cell = ws.cell(row=current_excel_row, column=col_idx)
                    cell.border = Border()
                ws.row_dimensions[current_excel_row].height = 8
                current_excel_row += 1

            group_amount = 0.0

            for row_offset, record in enumerate(group_records):
                local_row = row_offset
                row_fill = even_fill if (global_row_counter % 2 == 0) else odd_fill

                for col_idx, (field_name, _, _) in enumerate(COMBINED_HEADERS, 1):
                    value = record.get(field_name, "")
                    cell = ws.cell(row=current_excel_row, column=col_idx)
                    cell.font = data_font
                    cell.border = thin_border
                    cell.fill = row_fill

                    if field_name == "applied_payment_amount":
                        amt = self.parse_amount(value)
                        cell.value = amt
                        cell.number_format = '#,##0.00'
                        cell.alignment = right_alignment
                        group_amount += amt
                    elif field_name in date_fields:
                        dt = self.parse_date(value)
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

            grand_total_amount += group_amount
            subtotal_start_row = current_excel_row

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

            count_col = amount_col_idx + 1 if amount_col_idx else n_cols - 1
            count_cell = ws.cell(row=subtotal_start_row, column=count_col,
                                 value=f"{len(group_records)} 笔")
            count_cell.font = subtotal_font
            count_cell.fill = subtotal_fill
            count_cell.alignment = center_alignment
            count_cell.border = thin_border

            for col_idx in range(1, n_cols + 1):
                cell = ws.cell(row=subtotal_start_row, column=col_idx)
                if cell.value is None:
                    cell.fill = subtotal_fill
                    cell.border = thin_border

            ws.row_dimensions[subtotal_start_row].height = 24
            subtotal_rows.append(subtotal_start_row)
            current_excel_row += 1

        # ── 总计行 ──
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

    # ── 公共接口 ──

    def generate(
        self,
        raw_data_path: Path | None = None,
        output_path: Path | None = None,
    ) -> tuple[int, float]:
        """生成合同付款单+合同分摊付款单+付款单合并台账。

        Returns:
            (总笔数, 总金额) 元组。
        """
        raw_path = raw_data_path or self._find_latest_raw_data()
        out_path = output_path or (
            self.output_dir / "付款台账_三种付款单合并_2026上半年.xlsx"
        )

        records = self.load_and_filter(raw_path)

        source_counts: dict[str, int] = {}
        source_amounts: dict[str, float] = {}
        for r in records:
            src = r.get("business_source", "未知")
            source_counts[src] = source_counts.get(src, 0) + 1
            amt = self.parse_amount(r.get("applied_payment_amount", 0))
            source_amounts[src] = source_amounts.get(src, 0.0) + amt

        total_amount = sum(source_amounts.values())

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
            f"统计期间：{self.date_start.strftime('%Y年%m月%d日')} — "
            f"{self.date_end.strftime('%Y年%m月%d日')}"
            f"　|　状态：已入账（已付款完成）"
            f"　|　{'　|　'.join(source_strs)}"
        )

        title_text = "付款台账（合同付款单·合同分摊付款单·付款单）"

        count, amount = self._build_excel(records, out_path, title_text, date_range_text)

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

    def run(self) -> None:
        """CLI 入口：自动选取最新的原始数据文件生成合并台账。"""
        raw_path = self._find_latest_raw_data()
        print(f"使用原始数据文件: {raw_path}")
        self.generate(raw_data_path=raw_path)


# ── 向后兼容：模块级函数别名 ──

_default = CombinedLedgerGenerator()


def _find_latest_raw_data() -> Path:
    return _default._find_latest_raw_data()


def parse_amount(value) -> float:
    return CombinedLedgerGenerator.parse_amount(value)


def parse_date(value) -> datetime | None:
    return CombinedLedgerGenerator.parse_date(value)


def load_and_filter(raw_path: Path) -> list[dict]:
    return _default.load_and_filter(raw_path)


def _build_excel(records: list[dict], filepath: Path,
                 title_text: str, date_range_text: str) -> tuple[int, float]:
    return _default._build_excel(records, filepath, title_text, date_range_text)


def generate_combined_ledger(
    raw_data_path: Path | None = None,
    output_path: Path | None = None,
) -> tuple[int, float]:
    return _default.generate(raw_data_path=raw_data_path, output_path=output_path)


def main() -> None:
    CombinedLedgerGenerator().run()


if __name__ == "__main__":
    main()
