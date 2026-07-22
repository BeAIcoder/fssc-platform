"""审计日志模块单元测试 - 测试 AuditLogger 的日志记录、查询和报告导出功能。"""

import json
import os
from pathlib import Path

import pytest

from audit_log import AuditLogger, AuditEntry


# ---------------------------------------------------------------------------
# Fixture 数据
# ---------------------------------------------------------------------------

@pytest.fixture
def audit_logger(temp_dir):
    """创建审计日志记录器实例，使用临时目录。"""
    log_dir = str(temp_dir / "audit_logs")
    return AuditLogger(log_dir)


@pytest.fixture
def populated_logger(audit_logger):
    """填充多条审计日志并返回记录器。"""
    audit_logger.log_operation("login", "用户登录", record_id="", status="success")
    audit_logger.log_operation("filter", "筛选差旅费", record_id="DOC-001", status="success")
    audit_logger.log_operation("export", "导出台账", record_id="", status="success")
    audit_logger.log_operation("print", "打印工单", record_id="DOC-001", status="failure", error="打印机故障")
    audit_logger.log_operation("download", "下载附件", record_id="DOC-002", status="success")
    audit_logger.log_operation("merge", "合并PDF", record_id="DOC-002", status="warning", error="部分文件跳过")
    audit_logger.log_operation("status_update", "更新状态", record_id="DOC-001", status="success")
    return audit_logger


# ---------------------------------------------------------------------------
# log_operation() 测试
# ---------------------------------------------------------------------------

class TestLogOperation:
    """测试 AuditLogger.log_operation() 方法。"""

    def test_creates_entry_in_memory(self, audit_logger):
        """日志操作应在内存中创建条目。"""
        audit_logger.log_operation("login", "用户登录", status="success")

        assert len(audit_logger.entries) == 1
        assert audit_logger.entries[0].operation_type == "login"
        assert audit_logger.entries[0].operation_detail == "用户登录"
        assert audit_logger.entries[0].status == "success"

    def test_creates_entry_with_record_id(self, audit_logger):
        """带 record_id 的日志应正确记录。"""
        audit_logger.log_operation("print", "打印工单", record_id="DOC-001", status="success")

        assert audit_logger.entries[0].record_id == "DOC-001"

    def test_creates_entry_with_error(self, audit_logger):
        """带错误信息的日志应正确记录。"""
        audit_logger.log_operation("print", "打印失败", status="failure", error="打印机故障")

        assert audit_logger.entries[0].error_message == "打印机故障"
        assert audit_logger.entries[0].status == "failure"

    def test_creates_entry_with_duration(self, audit_logger):
        """带耗时的日志应正确记录。"""
        audit_logger.log_operation("download", "下载完成", status="success", duration_ms=1500)

        assert audit_logger.entries[0].duration_ms == 1500

    def test_writes_to_jsonl_file(self, audit_logger):
        """日志应写入 JSONL 文件。"""
        audit_logger.log_operation("login", "用户登录", status="success")

        # 查找审计日志文件
        jsonl_files = list(audit_logger.log_dir.glob("audit_*.jsonl"))
        assert len(jsonl_files) >= 1

        # 验证文件内容
        with open(jsonl_files[0], "r", encoding="utf-8") as f:
            lines = f.readlines()
        assert len(lines) >= 1
        data = json.loads(lines[0])
        assert data["operation_type"] == "login"

    def test_entry_has_timestamp(self, audit_logger):
        """日志条目应包含时间戳。"""
        audit_logger.log_operation("login", "用户登录", status="success")

        assert audit_logger.entries[0].timestamp != ""
        # 验证时间戳格式 YYYY-MM-DD HH:MM:SS
        assert len(audit_logger.entries[0].timestamp) == 19


# ---------------------------------------------------------------------------
# query_logs() 测试
# ---------------------------------------------------------------------------

class TestQueryLogs:
    """测试 AuditLogger.query_logs() 方法。"""

    def test_filter_by_operation_type(self, populated_logger):
        """按操作类型过滤应返回匹配的条目。"""
        results = populated_logger.query_logs(operation_type="print")

        assert len(results) == 1
        assert results[0].operation_type == "print"

    def test_filter_by_status(self, populated_logger):
        """按状态过滤应返回匹配的条目。"""
        results = populated_logger.query_logs(status="failure")

        assert len(results) == 1
        assert results[0].status == "failure"
        assert results[0].operation_type == "print"

    def test_filter_by_record_id(self, populated_logger):
        """按记录标识过滤应返回匹配的条目。"""
        results = populated_logger.query_logs(record_id="DOC-001")

        # DOC-001 出现在 filter, print, status_update 中
        assert len(results) == 3
        for r in results:
            assert r.record_id == "DOC-001"

    def test_filter_by_time_range(self, populated_logger):
        """按时间范围过滤应返回匹配的条目。"""
        # 使用一个极宽的时间范围
        results = populated_logger.query_logs(
            start_time="2020-01-01 00:00:00",
            end_time="2099-12-31 23:59:59",
        )
        assert len(results) == 7

    def test_filter_by_narrow_time_range(self, populated_logger):
        """使用狭窄时间范围应过滤掉不匹配的条目。"""
        # 使用不可能的时间范围
        results = populated_logger.query_logs(
            start_time="2099-01-01 00:00:00",
            end_time="2099-12-31 23:59:59",
        )
        assert len(results) == 0

    def test_combined_filters(self, populated_logger):
        """组合多个过滤条件应返回同时满足的条目。"""
        results = populated_logger.query_logs(
            operation_type="print",
            status="failure",
        )

        assert len(results) == 1
        assert results[0].operation_type == "print"
        assert results[0].status == "failure"

    def test_no_filters_returns_all(self, populated_logger):
        """不提供过滤条件应返回全部条目。"""
        results = populated_logger.query_logs()

        assert len(results) == 7


# ---------------------------------------------------------------------------
# get_summary() 测试
# ---------------------------------------------------------------------------

class TestGetSummary:
    """测试 AuditLogger.get_summary() 方法。"""

    def test_correct_statistics(self, populated_logger):
        """汇总统计应返回正确的计数。"""
        summary = populated_logger.get_summary()

        assert summary["total"] == 7
        # login(filter), filter(success), export(success), print(failure),
        # download(success), merge(warning), status_update(success)
        assert summary["success_count"] == 5
        assert summary["failure_count"] == 1
        assert summary["warning_count"] == 1

    def test_by_type_breakdown(self, populated_logger):
        """按操作类型统计应正确分组。"""
        summary = populated_logger.get_summary()

        assert "print" in summary["by_type"]
        assert summary["by_type"]["print"]["total"] == 1
        assert summary["by_type"]["print"]["failure"] == 1

        assert "merge" in summary["by_type"]
        assert summary["by_type"]["merge"]["total"] == 1
        assert summary["by_type"]["merge"]["warning"] == 1

    def test_empty_logger_summary(self, audit_logger):
        """空日志的汇总应返回全零。"""
        summary = audit_logger.get_summary()

        assert summary["total"] == 0
        assert summary["success_count"] == 0
        assert summary["failure_count"] == 0
        assert summary["warning_count"] == 0
        assert summary["by_type"] == {}


# ---------------------------------------------------------------------------
# export_audit_report() 测试
# ---------------------------------------------------------------------------

class TestExportAuditReport:
    """测试 AuditLogger.export_audit_report() 方法。"""

    def test_generates_valid_markdown(self, populated_logger, temp_dir):
        """导出的审计报告应为有效的 Markdown 文件。"""
        filepath = str(temp_dir / "audit_report.md")

        populated_logger.export_audit_report(filepath)

        assert os.path.exists(filepath)
        content = Path(filepath).read_text(encoding="utf-8")

        assert "# 审计报告" in content
        assert "## 总体统计" in content
        assert "## 按操作类型统计" in content
        assert "## 操作时间线" in content

    def test_report_contains_statistics(self, populated_logger, temp_dir):
        """报告中应包含正确的统计数据。"""
        filepath = str(temp_dir / "audit_report.md")

        populated_logger.export_audit_report(filepath)

        content = Path(filepath).read_text(encoding="utf-8")

        assert "| 成功 | 5 |" in content
        assert "| 失败 | 1 |" in content
        assert "| 警告 | 1 |" in content

    def test_report_contains_failure_details(self, populated_logger, temp_dir):
        """报告中有失败记录时应包含失败详情章节。"""
        filepath = str(temp_dir / "audit_report.md")

        populated_logger.export_audit_report(filepath)

        content = Path(filepath).read_text(encoding="utf-8")

        assert "## 失败操作详情" in content
        assert "打印机故障" in content

    def test_report_with_no_failures(self, audit_logger, temp_dir):
        """无失败记录时不应包含失败详情章节。"""
        filepath = str(temp_dir / "audit_report.md")
        audit_logger.log_operation("login", "登录成功", status="success")

        audit_logger.export_audit_report(filepath)

        content = Path(filepath).read_text(encoding="utf-8")
        assert "## 失败操作详情" not in content

    def test_creates_parent_directory(self, audit_logger, temp_dir):
        """输出目录不存在时应自动创建。"""
        filepath = str(temp_dir / "nested" / "dir" / "audit_report.md")
        audit_logger.log_operation("login", "测试", status="success")

        audit_logger.export_audit_report(filepath)

        assert os.path.exists(filepath)

    def test_empty_logger_report(self, audit_logger, temp_dir):
        """空日志应仍能生成报告。"""
        filepath = str(temp_dir / "empty_report.md")

        audit_logger.export_audit_report(filepath)

        assert os.path.exists(filepath)
        content = Path(filepath).read_text(encoding="utf-8")
        assert "# 审计报告" in content
        assert "日志条目总数" in content
