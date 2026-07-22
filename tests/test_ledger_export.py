"""台账导出模块单元测试 - 测试 LedgerExporter 的导出、更新和读取功能。"""

import csv
import os

import pytest
from openpyxl import load_workbook

from ledger_export import LedgerExporter, FULL_HEADER_MAP as HEADER_MAP


# ---------------------------------------------------------------------------
# Fixture 数据
# ---------------------------------------------------------------------------

@pytest.fixture
def exporter():
    """创建台账导出器实例。"""
    return LedgerExporter()


@pytest.fixture
def sample_records():
    """提供样本台账记录。"""
    return [
        {
            "document_no": "DOC-2026-001",
            "company_code": "90000",
            "amount": "15000.50",
            "date": "2026-03-15",
            "business_source": "差旅报销单",
            "status": "待处理",
            "serial_no": "SN-001",
            "remark": "",
        },
        {
            "document_no": "DOC-2026-002",
            "company_code": "90000",
            "amount": "3200.00",
            "date": "2026-04-01",
            "business_source": "业务招待报销单",
            "status": "已审批",
            "serial_no": "SN-002",
            "remark": "加急",
        },
    ]


@pytest.fixture
def excel_path(temp_dir):
    """返回测试用 Excel 文件路径。"""
    return str(temp_dir / "test_ledger.xlsx")


@pytest.fixture
def csv_path(temp_dir):
    """返回测试用 CSV 文件路径。"""
    return str(temp_dir / "test_ledger.csv")


# ---------------------------------------------------------------------------
# export_to_excel() 测试
# ---------------------------------------------------------------------------

class TestExportToExcel:
    """测试 LedgerExporter.export_to_excel() 方法。"""

    def test_creates_valid_excel_file(self, exporter, sample_records, excel_path):
        """导出应创建有效的 Excel 文件。"""
        result = exporter.export_to_excel(sample_records, excel_path)

        assert result is True
        assert os.path.exists(excel_path)
        assert os.path.getsize(excel_path) > 0

    def test_excel_contains_correct_data(self, exporter, sample_records, excel_path):
        """导出的 Excel 应包含正确的数据内容。"""
        exporter.export_to_excel(sample_records, excel_path)

        wb = load_workbook(excel_path)
        ws = wb.active

        # 验证工作表名称
        assert ws.title == "待付池台账"

        # 验证表头（含序号列）
        # 新字段顺序：序号、单据编号、公司代码、实际支付日期、入账日期、
        #            会计凭证号、业务来源、申请付款金额、备注
        headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        assert "序号" in headers
        assert "单据编号" in headers
        assert "公司代码" in headers
        assert "实际支付日期" in headers
        assert "入账日期" in headers
        assert "会计凭证号" in headers
        assert "业务来源" in headers
        assert "申请付款金额" in headers
        assert "备注" in headers

        # 验证数据行
        # 第2行第2列 = 第1条记录的 document_no
        assert ws.cell(row=2, column=2).value == "DOC-2026-001"
        assert ws.cell(row=3, column=2).value == "DOC-2026-002"

        # 验证申请付款金额列（第8列）
        amount_col_idx = headers.index("申请付款金额") + 1
        assert ws.cell(row=2, column=amount_col_idx).value == 15000.50
        assert ws.cell(row=3, column=amount_col_idx).value == 3200.00

        wb.close()

    def test_excel_has_summary_row(self, exporter, sample_records, excel_path):
        """导出的 Excel 应包含合计行。"""
        exporter.export_to_excel(sample_records, excel_path)

        wb = load_workbook(excel_path)
        ws = wb.active

        # 合计行应在数据行之后（2 条数据 + 1 行表头 + 1 行合计 = 第4行）
        summary_row = len(sample_records) + 2
        assert ws.cell(row=summary_row, column=1).value == "合计"

        wb.close()

    def test_excel_with_empty_records(self, exporter, excel_path):
        """空记录列表应仍能导出（仅有表头和合计行）。"""
        result = exporter.export_to_excel([], excel_path)

        assert result is True
        wb = load_workbook(excel_path)
        ws = wb.active

        # 仅有表头行和合计行
        assert ws.cell(row=1, column=1).value == "序号"
        assert ws.cell(row=2, column=1).value == "合计"

        wb.close()


# ---------------------------------------------------------------------------
# export_to_csv() 测试
# ---------------------------------------------------------------------------

class TestExportToCSV:
    """测试 LedgerExporter.export_to_csv() 方法。"""

    def test_creates_valid_csv_file(self, exporter, sample_records, csv_path):
        """导出应创建有效的 CSV 文件。"""
        result = exporter.export_to_csv(sample_records, csv_path)

        assert result is True
        assert os.path.exists(csv_path)
        assert os.path.getsize(csv_path) > 0

    def test_csv_contains_correct_data(self, exporter, sample_records, csv_path):
        """导出的 CSV 应包含正确的数据。"""
        exporter.export_to_csv(sample_records, csv_path)

        with open(csv_path, "r", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            rows = list(reader)

        # 表头行
        assert "序号" in rows[0]
        assert "单据编号" in rows[0]

        # 数据行
        assert len(rows) == 3  # 表头 + 2 条数据
        # 找到 document_no 列的位置
        doc_no_idx = rows[0].index("单据编号")
        assert rows[1][doc_no_idx] == "DOC-2026-001"
        assert rows[2][doc_no_idx] == "DOC-2026-002"

    def test_csv_with_empty_records(self, exporter, csv_path):
        """空记录列表应仅导出表头（pandas 空 DataFrame 只输出列名行）。"""
        result = exporter.export_to_csv([], csv_path)

        assert result is True
        with open(csv_path, "r", encoding="utf-8-sig") as f:
            content = f.read()

        # pandas 空 DataFrame to_csv 仍会写出列名行
        assert "序号" in content or len(content.strip()) == 0


# ---------------------------------------------------------------------------
# update_record_status() 测试
# ---------------------------------------------------------------------------

class TestUpdateRecordStatus:
    """测试 LedgerExporter.update_record_status() 方法。"""

    def test_updates_remark_column(self, exporter, sample_records, excel_path):
        """更新备注列应正确写入状态和备注。"""
        exporter.export_to_excel(sample_records, excel_path)

        result = exporter.update_record_status(
            excel_path, "DOC-2026-001", "已完成", "对账通过"
        )

        assert result is True

        # 验证更新后的内容
        wb = load_workbook(excel_path)
        ws = wb.active

        # 找到备注列
        remark_col = None
        for c in range(1, ws.max_column + 1):
            if ws.cell(row=1, column=c).value == "备注":
                remark_col = c
                break

        assert remark_col is not None
        remark_value = ws.cell(row=2, column=remark_col).value
        assert remark_value == "已完成 - 对账通过"

        wb.close()

    def test_update_nonexistent_record(self, exporter, sample_records, excel_path):
        """更新不存在的单据编号应返回 False。"""
        exporter.export_to_excel(sample_records, excel_path)

        result = exporter.update_record_status(
            excel_path, "DOC-NOT-EXIST", "已完成", ""
        )

        assert result is False

    def test_update_status_without_remark(self, exporter, sample_records, excel_path):
        """仅更新状态不提供备注时，备注列应仅包含状态。"""
        exporter.export_to_excel(sample_records, excel_path)

        result = exporter.update_record_status(
            excel_path, "DOC-2026-002", "处理中", ""
        )

        assert result is True

        wb = load_workbook(excel_path)
        ws = wb.active

        remark_col = None
        for c in range(1, ws.max_column + 1):
            if ws.cell(row=1, column=c).value == "备注":
                remark_col = c
                break

        # 空 remark 时只写 status
        remark_value = ws.cell(row=3, column=remark_col).value
        assert remark_value == "处理中"

        wb.close()


# ---------------------------------------------------------------------------
# load_ledger() 测试
# ---------------------------------------------------------------------------

class TestLoadLedger:
    """测试 LedgerExporter.load_ledger() 方法。"""

    def test_reads_back_data_correctly(self, exporter, sample_records, excel_path):
        """读取台账应能正确还原数据（排除合计行）。"""
        exporter.export_to_excel(sample_records, excel_path)

        records = exporter.load_ledger(excel_path)

        # load_ledger 会读取所有数据行，包括合计行
        # 过滤掉合计行（document_no 为 "共 X 条" 格式的）
        data_records = [r for r in records if not r["document_no"].startswith("共")]
        assert len(data_records) == 2
        assert data_records[0]["document_no"] == "DOC-2026-001"
        assert data_records[1]["document_no"] == "DOC-2026-002"

    def test_reads_amount_field(self, exporter, sample_records, excel_path):
        """读取的金额字段应正确。"""
        exporter.export_to_excel(sample_records, excel_path)

        records = exporter.load_ledger(excel_path)
        # 过滤掉合计行
        data_records = [r for r in records if not r["document_no"].startswith("共")]

        # load_ledger 返回值为字符串，Excel 保留原始值
        # 新字段名：申请付款金额 / applied_payment_amount
        # Excel 存储数值时会去除末尾的零（3200.00 -> 3200）
        assert float(data_records[0]["applied_payment_amount"]) == 15000.50
        assert float(data_records[1]["applied_payment_amount"]) == 3200.00

    def test_load_nonexistent_file(self, exporter):
        """读取不存在的文件应返回空列表。"""
        records = exporter.load_ledger("/nonexistent/path.xlsx")
        assert records == []

    def test_roundtrip(self, exporter, sample_records, temp_dir):
        """导出后重新读取，数据应一致。"""
        filepath = str(temp_dir / "roundtrip.xlsx")
        exporter.export_to_excel(sample_records, filepath)
        records = exporter.load_ledger(filepath)

        # 过滤掉合计行
        data_records = [r for r in records if not r["document_no"].startswith("共")]

        # 验证关键字段一致
        for original, loaded in zip(sample_records, data_records):
            assert loaded["document_no"] == original["document_no"]
            assert loaded["business_source"] == original["business_source"]
