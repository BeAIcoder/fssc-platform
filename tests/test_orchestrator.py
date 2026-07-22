"""Orchestrator 模块测试"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator import Orchestrator


class TestOrchestratorInit:
    """测试 Orchestrator 初始化"""

    def test_default_values(self):
        orch = Orchestrator()
        assert orch.headless is False
        assert orch.date_start is not None
        assert orch.date_end is not None
        assert orch.sources is not None
        assert orch.max_agents >= 1
        assert orch.limit is None
        assert orch.resume is False
        assert orch.analyze_only is False

    def test_custom_values(self):
        orch = Orchestrator(
            headless=True,
            date_start="2026-01-01",
            date_end="2026-06-30",
            sources=["合同付款单"],
            max_agents=5,
            limit=10,
            resume=True,
            analyze_only=True,
        )
        assert orch.headless is True
        assert orch.date_start == "2026-01-01"
        assert orch.date_end == "2026-06-30"
        assert orch.sources == ["合同付款单"]
        assert orch.max_agents == 5
        assert orch.limit == 10
        assert orch.resume is True
        assert orch.analyze_only is True


class TestOrchestratorProperties:
    """测试 Orchestrator 属性"""

    def test_records_property(self):
        orch = Orchestrator()
        assert orch.records == []
        orch._records = [{"document_no": "DOC001"}]
        assert orch.records == [{"document_no": "DOC001"}]

    def test_ledger_path_property(self):
        orch = Orchestrator()
        assert orch.ledger_path == ""
        orch._ledger_path = "/tmp/test.xlsx"
        assert orch.ledger_path == "/tmp/test.xlsx"

    def test_reconciliation_report_property(self):
        orch = Orchestrator()
        assert orch.reconciliation_report is None
        orch._reconciliation_report = MagicMock(match_rate=100.0)
        assert orch.reconciliation_report is not None

    def test_worker_results_property(self):
        orch = Orchestrator()
        assert orch.worker_results == []
        orch._worker_results = [{"overall_status": "completed"}]
        assert len(orch.worker_results) == 1


class TestOrchestratorFilterAndExport:
    """测试 filter_and_export 方法"""

    @pytest.mark.asyncio
    async def test_filter_returns_records(self):
        orch = Orchestrator(date_start="2026-01-01", date_end="2026-06-30", sources=["合同付款单"], limit=5)
        # Mock 所有依赖
        orch._audit_logger = MagicMock()
        orch._data_filter = MagicMock()
        orch._data_filter.filter_by_each_source = AsyncMock(return_value=[
            {"document_no": "DOC001", "company_code": "90001", "business_source": "合同付款单", "status": "已入账"},
        ])
        orch._ledger_exporter = MagicMock()
        orch._ledger_exporter.export_to_excel = MagicMock(return_value=True)
        orch._reconciliation_engine = MagicMock()
        orch._reconciliation_engine.reconcile = MagicMock(return_value=MagicMock(matched_count=1, mismatched_count=0))
        orch._reconciliation_engine.save_report = MagicMock()

        # Mock generate_combined_ledger
        with patch("orchestrator.generate_combined_ledger") as mock_combined:
            mock_combined.return_value = (1, 1000.0)
            records, ledger_path = await orch.filter_and_export()

        assert len(records) == 1
        assert "待付池台账" in ledger_path

    @pytest.mark.asyncio
    async def test_filter_no_records(self):
        orch = Orchestrator()
        orch._audit_logger = MagicMock()
        orch._data_filter = MagicMock()
        orch._data_filter.filter_by_each_source = AsyncMock(return_value=[])
        orch._ledger_exporter = MagicMock()
        orch._ledger_exporter.export_to_excel = MagicMock(return_value=True)
        orch._reconciliation_engine = MagicMock()
        orch._reconciliation_engine.reconcile = MagicMock(return_value=MagicMock())
        orch._reconciliation_engine.save_report = MagicMock()

        with patch("orchestrator.generate_combined_ledger") as mock_combined:
            mock_combined.return_value = (0, 0.0)
            records, ledger_path = await orch.filter_and_export()

        assert records == []


class TestOrchestratorProcessRecords:
    """测试 process_records 方法"""

    @pytest.mark.asyncio
    async def test_empty_records(self):
        orch = Orchestrator()
        result = await orch.process_records([], "/tmp/ledger.xlsx")
        assert result == []

    @pytest.mark.asyncio
    async def test_process_single_record(self):
        orch = Orchestrator(max_agents=1)
        orch._audit_logger = MagicMock()
        orch._status_tracker = MagicMock()
        orch._status_tracker.initialize_statuses = MagicMock()
        orch._status_tracker.update_status = MagicMock()
        orch._print_worker = MagicMock()
        orch._attachment_manager = MagicMock()
        orch._application_exporter = MagicMock()
        orch._pdf_merger = MagicMock()
        orch._browser_manager = MagicMock()

        # Mock WorkerAgent.run
        with patch("orchestrator.WorkerAgent") as MockWorker:
            mock_worker = MagicMock()
            mock_worker.run = AsyncMock(return_value=[{"overall_status": "completed"}])
            mock_worker.close = AsyncMock()
            MockWorker.return_value = mock_worker

            records = [{"document_no": "DOC001"}]
            results = await orch.process_records(records, "/tmp/ledger.xlsx")

        assert len(results) == 1
        assert results[0]["overall_status"] == "completed"


class TestOrchestratorCleanup:
    """测试 cleanup 方法"""

    @pytest.mark.asyncio
    async def test_cleanup_no_resources(self):
        orch = Orchestrator()
        # 无任何资源时应正常完成
        await orch.cleanup()

    @pytest.mark.asyncio
    async def test_cleanup_with_resources(self):
        orch = Orchestrator()
        orch._status_tracker = MagicMock()
        orch._status_tracker.save_progress = MagicMock()
        orch._audit_logger = MagicMock()
        orch._audit_logger.export_audit_report = MagicMock()
        orch._browser_manager = MagicMock()
        orch._browser_manager.close = AsyncMock()

        await orch.cleanup()

        orch._status_tracker.save_progress.assert_called_once()
        orch._audit_logger.export_audit_report.assert_called_once()
        orch._browser_manager.close.assert_awaited_once()


class TestOrchestratorGenerateFinalReport:
    """测试 generate_final_report 方法"""

    @pytest.mark.asyncio
    async def test_report_with_no_data(self):
        orch = Orchestrator()
        orch._status_tracker = None
        orch._audit_logger = None
        orch._reconciliation_report = None
        orch._worker_results = []
        orch._ledger_path = ""

        report_path = await orch.generate_final_report()
        assert "最终报告" in report_path
        assert Path(report_path).exists()
        Path(report_path).unlink()

    @pytest.mark.asyncio
    async def test_report_with_full_data(self):
        orch = Orchestrator()
        orch._started_at = "2026-07-01 10:00:00"
        orch._status_tracker = MagicMock()
        orch._status_tracker.generate_progress_report = MagicMock(return_value="# 进度报告\n\n完成")
        orch._audit_logger = MagicMock()
        orch._audit_logger.get_summary = MagicMock(return_value={
            "total": 10, "success_count": 8, "failure_count": 1, "warning_count": 1,
            "by_type": {"print": {"total": 5, "success": 4, "failure": 1, "warning": 0}},
        })
        orch._reconciliation_report = MagicMock(
            total_records=10, matched_count=9, mismatched_count=1, match_rate=90.0,
        )
        orch._worker_results = [
            {"overall_status": "completed", "document_no": "DOC001"},
            {"overall_status": "failed", "document_no": "DOC002", "error_messages": ["测试错误"]},
        ]
        orch._ledger_path = "/tmp/test.xlsx"

        report_path = await orch.generate_final_report()
        content = Path(report_path).read_text(encoding="utf-8")
        assert "财务共享平台自动化处理" in content
        assert "进度报告" in content
        assert "审计摘要" in content
        assert "对账结果" in content
        assert "记录处理汇总" in content
        Path(report_path).unlink()
