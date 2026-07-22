"""WorkerAgent 模块测试"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from worker_agent import (
    WorkerAgent,
    get_project_dir_name,
    get_fee_category_dir_name,
    build_record_save_dir,
)


class TestGetProjectDirName:
    """测试 get_project_dir_name 函数"""

    def test_known_code(self):
        # 90001 -> 金湾
        result = get_project_dir_name("90001")
        assert result == "金湾"

    def test_unknown_code(self):
        result = get_project_dir_name("99999")
        assert result == "99999"

    def test_empty_code(self):
        result = get_project_dir_name("")
        assert result == ""

    def test_none_code(self):
        result = get_project_dir_name(None)
        assert result == ""


class TestGetFeeCategoryDirName:
    """测试 get_fee_category_dir_name 函数"""

    def test_reception(self):
        assert get_fee_category_dir_name("业务招待报销单") == "招待费"

    def test_travel(self):
        assert get_fee_category_dir_name("差旅报销单") == "差旅费"

    def test_business_trip(self):
        assert get_fee_category_dir_name("出差报销单") == "差旅费"

    def test_other(self):
        assert get_fee_category_dir_name("合同付款单") == "其他"

    def test_empty(self):
        assert get_fee_category_dir_name("") == "其他"

    def test_none(self):
        assert get_fee_category_dir_name(None) == "其他"


class TestBuildRecordSaveDir:
    """测试 build_record_save_dir 函数"""

    def test_normal_path(self):
        result = build_record_save_dir("/output/records", "90001", "差旅报销单", "DOC001")
        # 应该用项目名称替换公司代码
        assert "金湾" in result
        assert "差旅费" in result
        assert "DOC001" in result

    def test_unknown_company(self):
        result = build_record_save_dir("/output/records", "99999", "业务招待报销单", "DOC002")
        assert "99999" in result
        assert "招待费" in result
        assert "DOC002" in result

    def test_path_separator(self):
        result = build_record_save_dir("/output/records", "90001", "差旅报销单", "DOC003")
        # 检查路径分隔符
        assert "金湾" in result and "差旅费" in result and "DOC003" in result


def _make_worker():
    """创建带全部 mock 依赖的 WorkerAgent"""
    bm = MagicMock()
    # Properly mock page_operation as an async context manager
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=None)
    cm.__aexit__ = AsyncMock(return_value=False)  # Don't suppress exceptions
    bm.page_operation.return_value = cm

    print_worker = MagicMock()
    attachment_manager = MagicMock()
    application_exporter = MagicMock()
    pdf_merger = MagicMock()
    status_tracker = MagicMock()
    audit_logger = MagicMock()

    worker = WorkerAgent(
        agent_id=1,
        browser_manager=bm,
        print_worker=print_worker,
        attachment_manager=attachment_manager,
        application_exporter=application_exporter,
        pdf_merger=pdf_merger,
        status_tracker=status_tracker,
        audit_logger=audit_logger,
    )
    return worker


class TestWorkerAgentInit:
    """测试 WorkerAgent 初始化"""

    def test_agent_id_stored(self):
        worker = _make_worker()
        assert worker.agent_id == 1

    def test_dependencies_stored(self):
        worker = _make_worker()
        assert worker._bm is not None
        assert worker._print_worker is not None
        assert worker._attachment_manager is not None
        assert worker._application_exporter is not None
        assert worker._pdf_merger is not None
        assert worker._status_tracker is not None
        assert worker._audit_logger is not None


class TestProcessRecord:
    """测试 process_record 方法"""

    @pytest.mark.asyncio
    async def test_missing_document_no(self):
        """缺少必要字段时 process_record 应抛出异常"""
        worker = _make_worker()
        worker._detail_handler = MagicMock()
        worker._detail_handler.open_detail_by_record = AsyncMock(return_value=(None, ""))

        with pytest.raises(Exception):
            await worker.process_record({}, "/tmp/test_records")

    @pytest.mark.asyncio
    async def test_detail_page_open_failure(self):
        """详情页打开失败时应抛出异常"""
        worker = _make_worker()
        worker._detail_handler = MagicMock()
        worker._detail_handler.open_detail_by_record = AsyncMock(return_value=(None, "DOC001"))

        record = {
            "document_no": "DOC001",
            "company_code": "90001",
            "business_source": "差旅报销单",
            "source_document_type": "travel",
            "source_document_id": "12345",
        }

        with pytest.raises(Exception):
            await worker.process_record(record, "/tmp/test_records")

    @pytest.mark.asyncio
    async def test_successful_print_only(self):
        """测试打印步骤成功但其他步骤待定"""
        worker = _make_worker()
        # mock detail handler
        mock_frame = MagicMock()
        worker._detail_handler = MagicMock()
        worker._detail_handler.open_detail_by_record = AsyncMock(return_value=(mock_frame, "DOC001"))
        worker._detail_handler.print_approval_history = AsyncMock(return_value=True)
        worker._detail_handler.close_detail = AsyncMock(return_value=True)
        # mock attachment manager
        worker._attachment_manager.download_detail_attachments = AsyncMock(return_value=[])
        # mock application exporter
        worker._application_exporter.export_application_forms = AsyncMock(return_value=[])
        # mock pdf merger
        worker._pdf_merger.merge_record_files = MagicMock(return_value=MagicMock(
            is_success=True, merged_pdf_path="/tmp/merged.pdf", total_pages=1,
            total_size=100, source_files=[], error_message="",
        ))
        # mock status tracker
        worker._status_tracker.get_status = MagicMock(return_value=None)

        record = {
            "document_no": "DOC001",
            "company_code": "90001",
            "business_source": "差旅报销单",
            "source_document_type": "travel",
            "source_document_id": "12345",
        }

        result = await worker.process_record(record, "/tmp/test_records")
        assert result["print_status"] == "completed"
        assert result["attachment_status"] == "completed"

    @pytest.mark.asyncio
    async def test_print_failure_does_not_block_attachment(self):
        """打印失败后仍应继续附件下载"""
        worker = _make_worker()
        mock_frame = MagicMock()
        worker._detail_handler = MagicMock()
        worker._detail_handler.open_detail_by_record = AsyncMock(return_value=(mock_frame, "DOC001"))
        worker._detail_handler.print_approval_history = AsyncMock(return_value=False)
        worker._detail_handler.close_detail = AsyncMock()
        worker._attachment_manager.download_detail_attachments = AsyncMock(return_value=[])
        worker._application_exporter.export_application_forms = AsyncMock(return_value=[])
        worker._pdf_merger.merge_record_files = MagicMock(return_value=MagicMock(
            is_success=True, merged_pdf_path="/tmp/merged.pdf", total_pages=1,
            total_size=100, source_files=[], error_message="",
        ))
        worker._status_tracker.get_status = MagicMock(return_value=None)

        record = {
            "document_no": "DOC001",
            "company_code": "90001",
            "business_source": "差旅报销单",
            "source_document_type": "travel",
            "source_document_id": "12345",
        }

        result = await worker.process_record(record, "/tmp/test_records")
        assert result["print_status"] == "failed"


class TestWorkerRun:
    """测试 run 方法（批量处理）"""

    @pytest.mark.asyncio
    async def test_empty_records(self):
        worker = _make_worker()
        results = await worker.run([], "/tmp/test_records")
        assert results == []

    @pytest.mark.asyncio
    async def test_multiple_records(self):
        worker = _make_worker()
        worker._detail_handler = MagicMock()
        worker._detail_handler.open_detail_by_record = AsyncMock(return_value=(None, "DOC001"))
        worker._detail_handler.close_detail = AsyncMock()

        records = [
            {"document_no": "DOC001", "company_code": "90001", "business_source": "差旅报销单"},
            {"document_no": "DOC002", "company_code": "90001", "business_source": "差旅报销单"},
        ]

        results = await worker.run(records, "/tmp/test_records")
        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_exception_does_not_crash_batch(self):
        """单条记录异常不应中断批次 — 验证 run() 的错误处理格式"""
        worker = _make_worker()
        worker._detail_handler = MagicMock()
        worker._detail_handler.open_detail_by_record = AsyncMock(side_effect=Exception("boom"))
        worker._detail_handler.close_detail = AsyncMock()

        records = [
            {"document_no": "DOC001", "company_code": "90001", "business_source": "差旅报销单"},
        ]

        results = await worker.run(records, "/tmp/test_records")
        assert len(results) == 1
        # The error result should have the expected keys
        assert "overall_status" in results[0]
        assert results[0]["record_id"] == "DOC001"
