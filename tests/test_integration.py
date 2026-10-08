"""
集成测试 - 模块间集成验证（离线可运行）。

验证核心模块在不启动浏览器的情况下能够正确交互：
1. 数据提取 + 台账导出 + 对账的端到端数据流
2. PDF合并模块的输入/输出验证
3. 状态跟踪器的保存/恢复
4. 审计日志的记录/查询
5. 回单切分引擎的PDF解析与字段提取

注意: 这些测试不依赖浏览器或网络，使用固定的测试数据文件。
运行: pytest tests/test_integration.py -v
"""
import json
import os
import tempfile
from pathlib import Path

import pytest

# 添加项目根目录到路径
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))


class TestLedgerExportFlow:
    """台账导出全流程"""

    def test_export_csv_from_raw_data(self):
        """从原始JSON导出CSV台账"""
        from ledger_export import LedgerExporter
        exporter = LedgerExporter()
        records = [{
            "document_no": "TEST-001",
            "company_code": "11960",
            "applicant": "测试人",
            "applied_payment_amount": "1,000.00",
            "business_source": "差旅报销单",
            "status": "已入账",
        }]
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "test_output.csv"
            exporter.export_to_csv(records, str(path))
            assert path.exists()

    def test_export_excel_with_styling(self):
        """导出Excel带样式"""
        from ledger_export import LedgerExporter
        exporter = LedgerExporter()
        records = [{
            "document_no": "TEST-001", "company_code": "11960",
            "applicant": "测试", "applied_payment_amount": "1,000.00",
            "business_source": "差旅报销单", "status": "已入账",
        }]
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "test_output.xlsx"
            exporter.export_to_excel(records, str(path))
            assert path.exists()


class TestReconciliationEngine:
    """对账引擎（_normalize_page_record 将英文字段转为中文，key_field 使用中文名）"""

    def test_match_same_records(self):
        """完全相同记录应对账通过"""
        from reconciliation import ReconciliationEngine
        engine = ReconciliationEngine()
        # 使用中文 key_field，与 _normalize_page_record 输出一致
        ledger = [{"单据编号": "A001", "金额": 100.00,
                   "日期": "2026-01-01", "业务来源": "差旅报销单"}]
        page_data = [{"单据编号": "A001", "金额": 100.00,
                      "日期": "2026-01-01", "业务来源": "差旅报销单"}]
        result = engine.reconcile(ledger, page_data, key_field="单据编号")
        assert result.matched_count == 1

    def test_detect_amount_mismatch(self):
        """金额不一致应检测到"""
        from reconciliation import ReconciliationEngine
        engine = ReconciliationEngine()
        ledger = [{"单据编号": "A001", "金额": 100.00,
                   "日期": "2026-01-01", "业务来源": "差旅报销单"}]
        page_data = [{"单据编号": "A001", "金额": 200.00,
                      "日期": "2026-01-01", "业务来源": "差旅报销单"}]
        result = engine.reconcile(ledger, page_data, key_field="单据编号")
        assert result.mismatched_count >= 1


class TestPDFMerger:
    """PDF合并"""

    def test_merge_pdfs_creates_output(self):
        """合并两个PDF"""
        from pypdf import PdfWriter
        from pdf_merger import PDFMerger

        with tempfile.TemporaryDirectory() as tmpdir:
            # 创建两个测试PDF
            p1 = Path(tmpdir) / "a.pdf"
            w = PdfWriter()
            w.add_blank_page(595, 842)
            with Path(p1).open("wb") as f:
                w.write(f)

            p2 = Path(tmpdir) / "b.pdf"
            w2 = PdfWriter()
            w2.add_blank_page(595, 842)
            with Path(p2).open("wb") as f:
                w2.write(f)

            merger = PDFMerger()
            out = Path(tmpdir) / "merged.pdf"
            merger.merge_pdfs([str(p1), str(p2)], str(out))
            assert out.exists()


class TestStatusTracker:
    """状态跟踪器（注意 __init__ 接收 ledger Excel 路径，需指向实际文件）"""

    def test_save_and_load_progress(self):
        """保存和恢复进度（使用临时 Excel 文件作为 ledger）"""
        from status_tracker import StatusTracker
        import json

        with tempfile.TemporaryDirectory() as tmpdir:
            # 创建一个空的 ledger Excel 文件
            from openpyxl import Workbook
            ledger_xlsx = Path(tmpdir) / "ledger.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.title = "台账"
            ws.append(["单据编号", "状态"])
            ws.append(["DOC-001", "pending"])
            ws.append(["DOC-002", "pending"])
            wb.save(str(ledger_xlsx))

            # StatusTracker 用 ledger_xlsx 路径构造，内部 progress_file 固定指向
            # 输出目录下。直接测试底层数据结构。
            tracker = StatusTracker(str(ledger_xlsx))
            tracker.initialize_statuses([
                {"document_no": "DOC-001"},
                {"document_no": "DOC-002"},
            ])
            tracker.update_status("DOC-001", "print_status", "completed")
            status = tracker.get_status("DOC-001")
            assert status is not None
            assert status.print_status == "completed"

            # 验证内存中的 statuses 持久化到了 JSON
            assert tracker.progress_file.exists()
            with open(tracker.progress_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            assert data["statuses"]["DOC-001"]["print_status"] == "completed"


class TestAuditLog:
    """审计日志"""

    def test_log_and_query(self):
        """记录和查询审计日志"""
        from audit_log import AuditLogger

        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "audit.jsonl"
            logger = AuditLogger(str(log_file))

            # log_operation: operation_type, detail, record_id, status, error, duration_ms
            logger.log_operation("login", "登录成功", record_id="DOC-001")
            logger.log_operation("export", "导出完成", record_id="DOC-002")

            entries = logger.query_logs(operation_type="login")
            assert len(entries) >= 1
            assert entries[0].operation_type == "login"


class TestReceiptCutter:
    """回单切分引擎 (离线测试)"""

    def test_parse_pingan_amount(self):
        """平安银行金额提取"""
        from receipt_cutter import ReceiptCutter
        text = "小写：780.00"
        amount, raw = ReceiptCutter._extract_amount(text)
        assert amount == 780.00

    def test_parse_boc_amount(self):
        """中行金额提取"""
        from receipt_cutter import ReceiptCutter
        text = "金额：CNY13,500.00"
        result = ReceiptCutter._parse_boc_fields(text)
        assert result["amount"] == 13500.00

    def test_detect_bank(self):
        """银行类型识别"""
        from receipt_cutter import ReceiptCutter
        assert ReceiptCutter._detect_bank("平安银行深圳分行") == "pingan"
        assert ReceiptCutter._detect_bank("中国银行昆明分行") == "boc"
        assert ReceiptCutter._detect_bank("中国建设银行") == "ccb"

    def test_receipt_filename(self):
        """回单文件名生成"""
        from receipt_cutter import ReceiptSlice
        r = ReceiptSlice(
            page_idx=0, y_top=0, y_bottom=100,
            title="收付款业务回单", amount=780.00, amount_raw="小写：780.00",
            payer="示例商业管理有限公司", payee="经办人甲",
            date="2026-06-25", receipt_no="26062521010010024744",
            remark="业务招待报销单(实时转账)", bank_type="pingan", text="",
        )
        name = r.to_filename()
        assert "经办人甲" in name
        assert "招待" in name or "报销" in name


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
