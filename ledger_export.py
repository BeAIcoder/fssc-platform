"""台账导出模块 - 将待付池记录导出为 Excel/CSV 台账文件，支持状态更新。

本模块从 data_extractor.py 提取的完整字段（34列）中导出所有数据，
保留完整的表头字段信息，并美化 Excel 格式。
"""

from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
from openpyxl.utils import get_column_letter
import pandas as pd

from config import OUTPUT_DIR, COMPANY_CODE_MAP, is_yunnan_record
from logger import log_operation, log_error, log_audit


# 完整的字段映射：内部字段名 -> 中文显示名
# 与 data_extractor.py 的 COLUMN_MAPPING 对应
FULL_HEADER_MAP: list[tuple[str, str]] = [
    # 核心标识
    ("document_no", "单据编号"),
    ("company_code", "公司代码"),
    ("applicant", "申请人"),
    ("first_reviewer", "初核人"),
    ("payment_object_name", "付款对象名称"),
    ("payment_batch_no", "付款批次号"),
    ("status", "状态"),
    ("accounting_date", "入账日期"),
    ("accounting_voucher_no", "会计凭证号"),
    ("is_posted", "是否已过账"),
    ("posting_return_value", "过账返回值"),
    ("payment_no", "付款编号"),
    ("business_source", "业务来源"),
    ("handler", "经办人"),
    ("payment_object_code", "付款对象编码"),
    # 金额与日期
    ("applied_payment_amount", "申请付款金额"),
    ("planned_payment_date", "计划付款日期"),
    ("actual_payment_date", "实际支付日期"),
    # 付款方式
    ("payment_method", "付款方式"),
    ("outgoing_bank_account", "汇出银行账号"),
    ("outgoing_account_name", "汇出账户名称"),
    ("outgoing_branch_name", "汇出分行名称"),
    ("incoming_bank_union_no", "汇入银行联行号"),
    ("incoming_bank_account", "汇入银行账号"),
    ("incoming_account_name", "汇入账户名称"),
    ("incoming_bank_branch", "汇入银行分行"),
    # 报销信息
    ("reimbursement_date", "报账日期"),
    ("reimbursement_amount", "报账金额"),
    ("reimbursement_remark", "报账单备注"),
    ("currency", "币种"),
    ("accounting_amount", "入账金额"),
    ("last_processing_date", "最后处理日期"),
    ("document_maker", "制单人"),
]

# 中文显示名 -> 内部字段名 的反向映射
DISPLAY_TO_FIELD = {display: field for field, display in FULL_HEADER_MAP}
FIELD_ALIASES: dict[str, str] = {
    "applied_payment_amount": "applied_payment_amount",
    "reimbursement_amount": "applied_payment_amount",
    "accounting_amount": "applied_payment_amount",
    "actual_payment_date": "actual_payment_date",
    "planned_payment_date": "actual_payment_date",
    "document_no": "document_no",
    "company_code": "company_code",
    "accounting_date": "accounting_date",
    "accounting_voucher_no": "accounting_voucher_no",
    "business_source": "business_source",
    "status": "status",
    "payment_no": "payment_no",
    "reimbursement_remark": "reimbursement_remark",
    "amount": "applied_payment_amount",
    "date": "actual_payment_date",
    "serial_no": "payment_no",
}

# 列宽配置（按字段索引）
COLUMN_WIDTHS: dict[int, int] = {
    0: 8,    # 序号
    1: 22,   # 单据编号
    2: 12,   # 公司代码
    3: 10,   # 申请人
    4: 10,   # 初核人
    5: 20,   # 付款对象名称
    6: 18,   # 付款批次号
    7: 10,   # 状态
    8: 12,   # 入账日期
    9: 18,   # 会计凭证号
    10: 10,  # 是否已过账
    11: 12,  # 过账返回值
    12: 18,  # 付款编号
    13: 14,  # 业务来源
    14: 10,  # 经办人
    15: 16,  # 付款对象编码
    16: 14,  # 申请付款金额
    17: 14,  # 计划付款日期
    18: 14,  # 实际支付日期
    19: 12,  # 付款方式
    20: 20,  # 汇出银行账号
    21: 16,  # 汇出账户名称
    22: 16,  # 汇出分行名称
    23: 16,  # 汇入银行联行号
    24: 20,  # 汇入银行账号
    25: 16,  # 汇入账户名称
    26: 16,  # 汇入银行分行
    27: 12,  # 报账日期
    28: 14,  # 报账金额
    29: 30,  # 报账单备注
    30: 8,   # 币种
    31: 14,  # 入账金额
    32: 14,  # 最后处理日期
    33: 10,  # 制单人
}

# 金额字段列表
AMOUNT_FIELDS = {"applied_payment_amount", "reimbursement_amount", "accounting_amount"}

# 日期字段列表
DATE_FIELDS = {"actual_payment_date", "planned_payment_date", "accounting_date", "reimbursement_date", "last_processing_date"}

# 居中对齐字段
CENTER_FIELDS = {"company_code", "status", "is_posted", "business_source", "currency", "document_maker"}


# 备注/状态列的列索引（1-based）
REMARK_COL_INDEX = len(FULL_HEADER_MAP) + 1  # 最后一列（序号列之后）


def _normalize_record(record: dict) -> dict:
    """将记录中的中文key和英文字段别名映射为内部字段名。

    兼容 '单据编号' 和 'document_no' 两种key格式，
    同时将 data_extractor 的字段别名映射为内部字段名。

    Args:
        record: 原始记录字典。

    Returns:
        标准化后的记录字典。
    """
    normalized = {}
    for key, value in record.items():
        # 优先查中文显示名映射
        field_name = DISPLAY_TO_FIELD.get(key)
        if field_name is None:
            # 再查字段别名映射
            field_name = FIELD_ALIASES.get(key, key)
        normalized[field_name] = value
    return normalized


def _get_project_name(company_code: str) -> str:
    """根据公司代码获取项目名称。

    Args:
        company_code: 公司代码字符串。

    Returns:
        项目名称，未匹配时返回公司代码原值。
    """
    code_str = str(company_code).strip()
    return COMPANY_CODE_MAP.get(code_str, code_str)


# 提供兼容导出（worker_agent.py 通过 from ledger_export import get_project_name 导入）
get_project_name = _get_project_name


class LedgerExporter:
    """将待付池记录导出为台账文件，支持 Excel 和 CSV 格式。

    提供台账的创建、状态更新和读取功能。
    """

    def __init__(self) -> None:
        """初始化台账导出器。"""
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    def export_to_excel(self, records: list[dict], filepath: str, filter_yunnan: bool = True) -> bool:
        """将记录列表导出为 Excel 台账文件。

        包含完整的表头（34列）、数据行、汇总行，自动调整列宽，
        添加"备注"列用于后续状态追踪。
        专业排版美化：表头加粗、边框、冻结首行、筛选、金额格式化、
        公司代码显示项目名称、隔行变色。

        Args:
            records: 记录字典列表。
            filepath: 输出文件路径。
            filter_yunnan: 是否只导出云南项目记录（默认 True）。

        Returns:
            是否导出成功。
        """
        log_operation("导出Excel台账", f"记录数: {len(records)}, 路径: {filepath}")
        try:
            # 标准化记录
            norm_records = [_normalize_record(r) for r in records]

            # 云南项目过滤
            if filter_yunnan:
                filtered = [r for r in norm_records if is_yunnan_record(r)]
                log_operation("云南项目过滤", f"原始 {len(norm_records)} 条 → 云南 {len(filtered)} 条")
                norm_records = filtered

            wb = Workbook()
            ws = wb.active
            ws.title = "待付池台账"

            # 样式定义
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
            # 隔行变色
            even_fill = PatternFill(start_color="F2F7FC", end_color="F2F7FC", fill_type="solid")
            odd_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")

            # 构建完整表头：序号 + 完整字段 + 备注
            headers = ["序号"] + [display for _, display in FULL_HEADER_MAP] + ["备注"]

            # 写入表头
            for col_idx, header in enumerate(headers, 1):
                cell = ws.cell(row=1, column=col_idx, value=header)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = header_alignment
                cell.border = thin_border

            total_amount = 0.0
            yunnan_count = 0

            for row_idx, record in enumerate(norm_records, 2):
                row_fill = even_fill if (row_idx % 2 == 0) else odd_fill

                # 序号
                seq_cell = ws.cell(row=row_idx, column=1, value=row_idx - 1)
                seq_cell.font = data_font
                seq_cell.alignment = center_alignment
                seq_cell.border = thin_border
                seq_cell.fill = row_fill

                # 完整字段数据
                for col_idx, (field_name, _) in enumerate(FULL_HEADER_MAP, 2):
                    value = record.get(field_name, "")

                    # 公司代码显示为"代码(项目名称)"格式
                    if field_name == "company_code" and value:
                        project_name = _get_project_name(str(value))
                        if project_name != str(value):
                            value = f"{value}({project_name})"

                    cell = ws.cell(row=row_idx, column=col_idx, value=value)
                    cell.font = data_font
                    cell.border = thin_border
                    cell.fill = row_fill

                    # 金额列右对齐并格式化
                    if field_name in AMOUNT_FIELDS:
                        cell.alignment = right_alignment
                        try:
                            amount_str = str(value).replace(",", "").replace("，", "").strip()
                            if amount_str:
                                amount = float(amount_str)
                                cell.value = amount
                                cell.number_format = '#,##0.00'
                                if field_name == "applied_payment_amount":
                                    total_amount += amount
                        except (ValueError, TypeError):
                            pass
                    # 日期列居中
                    elif field_name in DATE_FIELDS:
                        cell.alignment = center_alignment
                    # 居中对齐字段
                    elif field_name in CENTER_FIELDS:
                        cell.alignment = center_alignment
                    else:
                        cell.alignment = data_alignment

                # 备注列（空）
                remark_cell = ws.cell(row=row_idx, column=len(headers), value="")
                remark_cell.font = data_font
                remark_cell.border = thin_border
                remark_cell.fill = row_fill
                remark_cell.alignment = data_alignment

            # 汇总行
            summary_row = len(norm_records) + 2
            summary_font = Font(name="微软雅黑", bold=True, size=10, color="1F4E79")
            summary_fill = PatternFill(start_color="D9E2F3", end_color="D9E2F3", fill_type="solid")

            # 合计标签
            summary_cell = ws.cell(row=summary_row, column=1, value="合计")
            summary_cell.font = summary_font
            summary_cell.fill = summary_fill
            summary_cell.alignment = center_alignment
            summary_cell.border = thin_border

            # 记录数（放在单据编号列）
            count_cell = ws.cell(row=summary_row, column=2, value=f"共 {len(norm_records)} 条")
            count_cell.font = summary_font
            count_cell.fill = summary_fill
            count_cell.alignment = data_alignment
            count_cell.border = thin_border

            # 合计：申请付款金额
            amount_col_idx = None
            for idx, (field_name, _) in enumerate(FULL_HEADER_MAP, 2):
                if field_name == "applied_payment_amount":
                    amount_col_idx = idx
                    break

            if amount_col_idx:
                amount_cell = ws.cell(row=summary_row, column=amount_col_idx, value=total_amount)
                amount_cell.font = summary_font
                amount_cell.fill = summary_fill
                amount_cell.alignment = right_alignment
                amount_cell.border = thin_border
                amount_cell.number_format = '#,##0.00'

            # 填充汇总行其余单元格
            for col_idx in range(1, len(headers) + 1):
                if col_idx not in (1, 2, amount_col_idx):
                    cell = ws.cell(row=summary_row, column=col_idx)
                    cell.fill = summary_fill
                    cell.border = thin_border

            # 设置列宽（按字段类型优化）
            for col_idx, width in COLUMN_WIDTHS.items():
                excel_col = col_idx + 1  # 1-based
                if excel_col <= len(headers):
                    ws.column_dimensions[get_column_letter(excel_col)].width = width

            # 备注列宽度
            remark_col = len(headers)
            ws.column_dimensions[get_column_letter(remark_col)].width = 30

            # 设置行高
            ws.row_dimensions[1].height = 30  # 表头行高
            for row_idx in range(2, summary_row + 1):
                ws.row_dimensions[row_idx].height = 22

            # 冻结首行
            ws.freeze_panes = "A2"

            # 设置筛选
            ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(norm_records) + 1}"

            # 保存文件
            Path(filepath).parent.mkdir(parents=True, exist_ok=True)
            wb.save(filepath)

            log_operation(
                "Excel台账导出完成",
                f"路径: {filepath}, 记录: {len(norm_records)}条, "
                f"金额合计: {total_amount:.2f}, 云南项目: {yunnan_count}条"
            )
            log_audit("导出台账", filepath, "成功")
            return True

        except Exception as e:
            log_error("导出Excel台账异常", e)
            return False

    def export_to_csv(self, records: list[dict], filepath: str, filter_yunnan: bool = True) -> bool:
        """将记录列表导出为 CSV 文件。

        Args:
            records: 记录字典列表。
            filepath: 输出文件路径。
            filter_yunnan: 是否只导出云南项目记录（默认 True）。

        Returns:
            是否导出成功。
        """
        log_operation("导出CSV台账", f"记录数: {len(records)}, 路径: {filepath}")
        try:
            # 标准化记录
            norm_records = [_normalize_record(r) for r in records]

            # 云南项目过滤
            if filter_yunnan:
                filtered = [r for r in norm_records if is_yunnan_record(r)]
                norm_records = filtered

            # 构建列名
            field_keys = [field for field, _ in FULL_HEADER_MAP]
            columns = ["序号"] + [display for _, display in FULL_HEADER_MAP] + ["备注"]

            # 转换为 DataFrame
            rows = []
            for idx, record in enumerate(norm_records, 1):
                row = {"序号": idx}
                for field_name, display_name in FULL_HEADER_MAP:
                    row[display_name] = record.get(field_name, "")
                row["备注"] = ""
                rows.append(row)

            df = pd.DataFrame(rows)

            # 确保列顺序
            df = df[[col for col in columns if col in df.columns]]

            # 保存文件
            Path(filepath).parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(filepath, index=False, encoding="utf-8-sig")

            log_operation("CSV台账导出完成", f"路径: {filepath}, 记录: {len(norm_records)}条")
            log_audit("导出CSV", filepath, "成功")
            return True

        except Exception as e:
            log_error("导出CSV台账异常", e)
            return False

    def update_record_status(
        self, filepath: str, record_id: str, status: str, remark: str
    ) -> bool:
        """更新 Excel 台账中指定记录的备注列。

        根据"单据编号"列匹配记录，更新其"备注"列内容。

        Args:
            filepath: Excel 台账文件路径。
            record_id: 单据编号，用于定位记录。
            status: 状态值（写入备注列）。
            remark: 备注说明（写入备注列，与状态拼接）。

        Returns:
            是否成功更新。
        """
        log_operation("更新台账记录状态", f"单据编号: {record_id}, 状态: {status}, 备注: {remark}")
        try:
            wb = load_workbook(filepath)
            ws = wb.active

            # 查找"单据编号"列和"备注"列的索引
            doc_no_col: int | None = None
            remark_col: int | None = None

            for col_idx in range(1, ws.max_column + 1):
                header_value = ws.cell(row=1, column=col_idx).value
                if header_value == "单据编号":
                    doc_no_col = col_idx
                elif header_value == "备注":
                    remark_col = col_idx

            if doc_no_col is None:
                log_error("更新台账记录", "未找到'单据编号'列")
                return False

            if remark_col is None:
                log_error("更新台账记录", "未找到'备注'列")
                return False

            # 遍历数据行查找匹配记录
            updated = False
            for row_idx in range(2, ws.max_row + 1):
                cell_value = ws.cell(row=row_idx, column=doc_no_col).value
                if str(cell_value).strip() == str(record_id).strip():
                    # 拼接状态和备注
                    remark_text = f"{status}"
                    if remark:
                        remark_text = f"{status} - {remark}"
                    ws.cell(row=row_idx, column=remark_col).value = remark_text
                    updated = True
                    log_operation("更新台账记录", f"行: {row_idx}, 单据编号: {record_id}, 备注: {remark_text}")
                    break

            if not updated:
                log_error("更新台账记录", f"未找到单据编号: {record_id}")
                return False

            wb.save(filepath)
            log_audit("更新台账", f"{record_id} -> {status}", "成功")
            return True

        except Exception as e:
            log_error("更新台账记录异常", e)
            return False

    def load_ledger(self, filepath: str) -> list[dict]:
        """读取已有的 Excel 台账文件并返回记录列表。

        Args:
            filepath: Excel 台账文件路径。

        Returns:
            记录字典列表。
        """
        log_operation("读取台账文件", f"路径: {filepath}")
        try:
            wb = load_workbook(filepath, read_only=True)
            ws = wb.active

            # 读取表头
            headers: list[str] = []
            for col_idx in range(1, ws.max_column + 1):
                value = ws.cell(row=1, column=col_idx).value
                if value:
                    headers.append(str(value))

            if not headers:
                log_error("读取台账", "表头为空")
                wb.close()
                return []

            # 反向映射：中文显示名 -> 内部字段名
            display_to_field = {display: field for field, display in FULL_HEADER_MAP}

            # 读取数据行
            records: list[dict] = []
            for row_idx in range(2, ws.max_row + 1):
                row_data: dict[str, str] = {}
                all_empty = True
                for col_idx in range(1, min(len(headers) + 1, ws.max_column + 1)):
                    header = headers[col_idx - 1]
                    value = ws.cell(row=row_idx, column=col_idx).value
                    if value is not None:
                        all_empty = False

                    str_value = str(value) if value is not None else ""
                    # 保留中文表头作为key（对账引擎使用中文字段名）
                    row_data[header] = str_value
                    # 同时映射为内部英文字段名（兼容现有调用方）
                    field_name = display_to_field.get(header)
                    if field_name:
                        row_data[field_name] = str_value

                if all_empty:
                    continue
                # 跳过汇总行（序号列值为"合计"）
                if row_data.get("序号", "") == "合计":
                    continue

                # 添加对账引擎使用的别名
                if "申请付款金额" in row_data and "金额" not in row_data:
                    row_data["金额"] = row_data["申请付款金额"]
                if "实际支付日期" in row_data and "日期" not in row_data:
                    row_data["日期"] = row_data["实际支付日期"]

                records.append(row_data)

            wb.close()

            log_operation("读取台账完成", f"记录数: {len(records)}")
            return records

        except Exception as e:
            log_error("读取台账异常", e)
            return []
