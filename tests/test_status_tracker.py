"""状态追踪模块单元测试 - 测试 StatusTracker 的状态管理、进度保存和报告功能。"""

import json
import os
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from status_tracker import StatusTracker, RecordStatus, ProcessingProgress


# ---------------------------------------------------------------------------
# Fixture 数据
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_records():
    """提供样本记录列表（需要包含 document_no 字段）。"""
    return [
        {"document_no": "DOC-001", "amount": "1000.00", "date": "2026-01-15"},
        {"document_no": "DOC-002", "amount": "2000.00", "date": "2026-02-20"},
        {"document_no": "DOC-003", "amount": "3000.00", "date": "2026-03-10"},
    ]


@pytest.fixture
def tracker(temp_dir):
    """创建状态追踪器实例，使用临时目录避免写入项目 output 目录。"""
    # 临时修改 OUTPUT_DIR 以避免影响项目目录
    with patch("status_tracker.OUTPUT_DIR", temp_dir):
        with patch("status_tracker.LedgerExporter") as mock_exporter_cls:
            mock_exporter = MagicMock()
            mock_exporter_cls.return_value = mock_exporter
            t = StatusTracker(str(temp_dir / "test_ledger.xlsx"))
            t.progress_file = temp_dir / "progress.json"
            # 保存 mock 引用以便后续验证
            t._mock_exporter = mock_exporter
            yield t


# ---------------------------------------------------------------------------
# initialize_statuses() 测试
# ---------------------------------------------------------------------------

class TestInitializeStatuses:
    """测试 StatusTracker.initialize_statuses() 方法。"""

    def test_creates_correct_initial_states(self, tracker, sample_records):
        """初始化后所有记录应为 pending 状态。"""
        tracker.initialize_statuses(sample_records)

        assert len(tracker.statuses) == 3
        for rid, status in tracker.statuses.items():
            assert status.print_status == "pending"
            assert status.attachment_status == "pending"
            assert status.merge_status == "pending"
            assert status.overall_status == "pending"

    def test_creates_record_ids_from_document_no(self, tracker, sample_records):
        """记录 ID 应从 document_no 字段提取。"""
        tracker.initialize_statuses(sample_records)

        assert "DOC-001" in tracker.statuses
        assert "DOC-002" in tracker.statuses
        assert "DOC-003" in tracker.statuses

    def test_sets_started_at(self, tracker, sample_records):
        """初始化后应设置 started_at 时间戳。"""
        tracker.initialize_statuses(sample_records)

        assert tracker.started_at != ""

    def test_empty_records(self, tracker):
        """空记录列表应创建空状态。"""
        tracker.initialize_statuses([])

        assert len(tracker.statuses) == 0


# ---------------------------------------------------------------------------
# update_status() 测试
# ---------------------------------------------------------------------------

class TestUpdateStatus:
    """测试 StatusTracker.update_status() 方法。"""

    def test_update_print_status(self, tracker, sample_records):
        """更新打印状态应正确设置字段值。"""
        tracker.initialize_statuses(sample_records)
        tracker.update_status("DOC-001", "print_status", "completed")

        assert tracker.statuses["DOC-001"].print_status == "completed"

    def test_update_attachment_status(self, tracker, sample_records):
        """更新附件状态应正确设置字段值。"""
        tracker.initialize_statuses(sample_records)
        tracker.update_status("DOC-001", "attachment_status", "in_progress")

        assert tracker.statuses["DOC-001"].attachment_status == "in_progress"

    def test_update_with_error(self, tracker, sample_records):
        """带错误的更新应记录错误信息。"""
        tracker.initialize_statuses(sample_records)
        tracker.update_status("DOC-001", "print_status", "failed", error="打印机故障")

        assert tracker.statuses["DOC-001"].print_status == "failed"
        assert "打印机故障" in tracker.statuses["DOC-001"].error_messages

    def test_update_nonexistent_record(self, tracker, sample_records):
        """更新不存在的记录应不产生异常。"""
        tracker.initialize_statuses(sample_records)
        # 不应抛出异常
        tracker.update_status("DOC-NOT-EXIST", "print_status", "completed")

    def test_overall_status_transition_to_processing(self, tracker, sample_records):
        """任一组件变为 in_progress 时，整体应为 processing。"""
        tracker.initialize_statuses(sample_records)
        tracker.update_status("DOC-001", "print_status", "in_progress")

        assert tracker.statuses["DOC-001"].overall_status == "processing"


# ---------------------------------------------------------------------------
# overall_status 计算逻辑测试
# ---------------------------------------------------------------------------

class TestOverallStatusCalculation:
    """测试 _calculate_overall_status() 方法的逻辑。"""

    def test_all_completed(self):
        """所有组件完成时整体状态应为 completed。"""
        status = RecordStatus(
            record_id="DOC-001", document_no="DOC-001",
            print_status="completed", attachment_status="completed",
            application_status="completed", merge_status="completed",
        )
        assert StatusTracker._calculate_overall_status(status) == "completed"

    def test_all_pending(self):
        """所有组件待处理时整体状态应为 pending。"""
        status = RecordStatus(
            record_id="DOC-001", document_no="DOC-001",
            print_status="pending", attachment_status="pending",
            application_status="pending", merge_status="pending",
        )
        assert StatusTracker._calculate_overall_status(status) == "pending"

    def test_one_in_progress(self):
        """任一组件处理中时整体状态应为 processing。"""
        status = RecordStatus(
            record_id="DOC-001", document_no="DOC-001",
            print_status="in_progress", attachment_status="pending",
            application_status="pending", merge_status="pending",
        )
        assert StatusTracker._calculate_overall_status(status) == "processing"

    def test_one_failed(self):
        """任一组件失败（且没有 completed）时整体状态应为 failed。"""
        status = RecordStatus(
            record_id="DOC-001", document_no="DOC-001",
            print_status="failed", attachment_status="pending",
            application_status="pending", merge_status="pending",
        )
        assert StatusTracker._calculate_overall_status(status) == "failed"

    def test_partial_completion(self):
        """部分完成部分失败时整体状态应为 partial。"""
        status = RecordStatus(
            record_id="DOC-001", document_no="DOC-001",
            print_status="completed", attachment_status="completed",
            application_status="completed", merge_status="failed",
        )
        assert StatusTracker._calculate_overall_status(status) == "partial"

    def test_mixed_completed_and_pending(self):
        """部分完成部分待处理时，因为不是全完成且有 in_progress 暗示但实际是 pending，
        应返回 processing（因为并非全 pending）。"""
        # 注意：根据代码逻辑，既不是全 completed，也没有 failed，也没有 in_progress
        # 但有 completed，所以实际上这种状态组合在正常流程中不会出现
        # 因为组件只会从 pending -> in_progress -> completed/failed
        # 但如果直接设置，代码会返回 pending（因为全非 in_progress，无 failed，非全 completed）
        status = RecordStatus(
            record_id="DOC-001", document_no="DOC-001",
            print_status="completed", attachment_status="pending",
            application_status="pending", merge_status="pending",
        )
        result = StatusTracker._calculate_overall_status(status)
        # 2026-09-18 起：部分完成+部分 pending → "partial"（部分完成），
        # 使断点续跑能重试未完成组件，不再落入 pending 黑洞
        assert result == "partial"


# ---------------------------------------------------------------------------
# save_progress() 和 load_progress() 测试
# ---------------------------------------------------------------------------

class TestProgressPersistence:
    """测试 StatusTracker 的进度保存和加载功能。"""

    def test_save_and_load_roundtrip(self, tracker, sample_records):
        """保存后重新加载，状态应一致。"""
        tracker.initialize_statuses(sample_records)
        tracker.update_status("DOC-001", "print_status", "completed")
        tracker.update_status("DOC-002", "attachment_status", "failed", error="下载超时")

        # 保存
        tracker.save_progress()

        # 创建新 tracker 加载
        with patch("status_tracker.OUTPUT_DIR", tracker.progress_file.parent):
            with patch("status_tracker.LedgerExporter"):
                tracker2 = StatusTracker(str(tracker.ledger_path))
                tracker2.progress_file = tracker.progress_file

        result = tracker2.load_progress()

        assert result is True
        assert len(tracker2.statuses) == 3
        assert tracker2.statuses["DOC-001"].print_status == "completed"
        assert tracker2.statuses["DOC-002"].attachment_status == "failed"
        assert "下载超时" in tracker2.statuses["DOC-002"].error_messages

    def test_load_nonexistent_file(self, tracker):
        """加载不存在的进度文件应返回 False。"""
        tracker.progress_file = Path("/nonexistent/progress.json")

        result = tracker.load_progress()

        assert result is False

    def test_load_empty_progress(self, tracker, temp_dir):
        """加载空的进度文件应返回 False。"""
        empty_file = temp_dir / "empty_progress.json"
        empty_file.write_text('{"started_at": "", "statuses": {}}', encoding="utf-8")
        tracker.progress_file = empty_file

        result = tracker.load_progress()

        assert result is False

    def test_progress_file_is_valid_json(self, tracker, sample_records):
        """保存的进度文件应为有效 JSON。"""
        tracker.initialize_statuses(sample_records)

        content = tracker.progress_file.read_text(encoding="utf-8")
        data = json.loads(content)

        assert "started_at" in data
        assert "statuses" in data
        assert len(data["statuses"]) == 3


# ---------------------------------------------------------------------------
# generate_progress_report() 测试
# ---------------------------------------------------------------------------

class TestGenerateProgressReport:
    """测试 StatusTracker.generate_progress_report() 方法。"""

    def test_report_contains_key_sections(self, tracker, sample_records):
        """进度报告应包含关键章节。"""
        tracker.initialize_statuses(sample_records)

        report = tracker.generate_progress_report()

        assert "# 处理进度报告" in report
        assert "## 总体进度" in report
        assert "总记录数" in report
        assert "完成率" in report

    def test_report_with_failed_records(self, tracker, sample_records):
        """有失败记录时报告应包含失败详情。"""
        tracker.initialize_statuses(sample_records)
        tracker.update_status("DOC-001", "print_status", "failed", error="打印失败")

        report = tracker.generate_progress_report()

        assert "## 失败记录详情" in report
        assert "DOC-001" in report

    def test_report_with_pending_records(self, tracker, sample_records):
        """有待处理记录时报告应包含待处理列表。"""
        tracker.initialize_statuses(sample_records)

        report = tracker.generate_progress_report()

        assert "## 待处理记录" in report

    def test_report_completion_rate(self, tracker, sample_records):
        """报告中的完成率应正确。"""
        tracker.initialize_statuses(sample_records)
        # 完成一条记录的所有组件
        tracker.update_status("DOC-001", "print_status", "completed")
        tracker.update_status("DOC-001", "attachment_status", "completed")
        tracker.update_status("DOC-001", "application_status", "completed")
        tracker.update_status("DOC-001", "merge_status", "completed")

        report = tracker.generate_progress_report()

        assert "33.3%" in report  # 1/3 完成

    def test_report_zero_records(self, tracker):
        """无记录时报告应正常生成。"""
        report = tracker.generate_progress_report()

        assert "# 处理进度报告" in report
        assert "总记录数 | 0" in report
