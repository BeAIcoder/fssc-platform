"""审计日志模块 - 记录所有操作的详细审计信息，支持查询和报告导出。"""

import json
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path

from logger import logger


@dataclass
class AuditEntry:
    """审计日志条目。"""

    timestamp: str
    operation_type: str  # login, filter, export, print, download, merge, status_update
    operation_detail: str
    record_id: str
    status: str  # success, failure, warning
    error_message: str = ""
    duration_ms: int = 0


class AuditLogger:
    """审计日志记录器，使用 JSONL 格式存储，支持查询和统计。"""

    VALID_OPERATION_TYPES = {"login", "filter", "export", "print", "download", "merge", "status_update"}
    VALID_STATUSES = {"success", "failure", "warning"}

    def __init__(self, log_dir: str) -> None:
        """初始化审计日志记录器。

        Args:
            log_dir: 审计日志文件目录。
        """
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.entries: list[AuditEntry] = []
        self._current_date: str = ""
        self._current_file: Path | None = None

    def _get_log_file(self) -> Path:
        """获取当前日期对应的审计日志文件路径。

        Returns:
            当天的 JSONL 文件路径。
        """
        today = datetime.now().strftime("%Y-%m-%d")
        if today != self._current_date:
            self._current_date = today
            self._current_file = self.log_dir / f"audit_{today}.jsonl"
        return self._current_file

    def log_operation(
        self,
        operation_type: str,
        detail: str,
        record_id: str = "",
        status: str = "success",
        error: str = "",
        duration_ms: int = 0,
    ) -> None:
        """记录一条审计日志。

        同时写入 JSONL 文件和标准 Python logger。

        Args:
            operation_type: 操作类型。
            detail: 操作详情。
            record_id: 关联记录标识。
            status: 结果状态（success / failure / warning）。
            error: 错误信息。
            duration_ms: 操作耗时（毫秒）。
        """
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        entry = AuditEntry(
            timestamp=now,
            operation_type=operation_type,
            operation_detail=detail,
            record_id=record_id,
            status=status,
            error_message=error,
            duration_ms=duration_ms,
        )

        self.entries.append(entry)

        # 写入 JSONL 文件
        try:
            log_file = self._get_log_file()
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
        except Exception as e:
            logger.error(f"审计日志写入文件异常: {e}")

        # 同时写入标准 logger
        log_msg = (
            f"审计 | 类型: {operation_type} | 详情: {detail}"
            f" | 记录: {record_id} | 状态: {status}"
        )
        if error:
            log_msg += f" | 错误: {error}"
        if duration_ms > 0:
            log_msg += f" | 耗时: {duration_ms}ms"

        if status == "failure":
            logger.error(log_msg)
        elif status == "warning":
            logger.warning(log_msg)
        else:
            logger.info(log_msg)

    def query_logs(
        self,
        operation_type: str = None,
        record_id: str = None,
        status: str = None,
        start_time: str = None,
        end_time: str = None,
    ) -> list[AuditEntry]:
        """按条件查询审计日志。

        Args:
            operation_type: 按操作类型过滤。
            record_id: 按记录标识过滤。
            status: 按结果状态过滤。
            start_time: 起始时间（含），格式 YYYY-MM-DD HH:MM:SS。
            end_time: 结束时间（含），格式 YYYY-MM-DD HH:MM:SS。

        Returns:
            匹配的审计条目列表。
        """
        # 先从文件加载全部条目（覆盖多天）
        all_entries = self._load_all_entries()

        results: list[AuditEntry] = []
        for entry in all_entries:
            if operation_type and entry.operation_type != operation_type:
                continue
            if record_id and entry.record_id != record_id:
                continue
            if status and entry.status != status:
                continue
            if start_time and entry.timestamp < start_time:
                continue
            if end_time and entry.timestamp > end_time:
                continue
            results.append(entry)

        return results

    def get_summary(self) -> dict:
        """获取审计日志汇总统计。

        Returns:
            包含 total, success_count, failure_count, warning_count,
            by_type 等统计信息的字典。
        """
        all_entries = self._load_all_entries()
        total = len(all_entries)

        success_count = sum(1 for e in all_entries if e.status == "success")
        failure_count = sum(1 for e in all_entries if e.status == "failure")
        warning_count = sum(1 for e in all_entries if e.status == "warning")

        by_type: dict[str, dict] = {}
        for entry in all_entries:
            op = entry.operation_type
            if op not in by_type:
                by_type[op] = {"total": 0, "success": 0, "failure": 0, "warning": 0}
            by_type[op]["total"] += 1
            by_type[op][entry.status] += 1

        return {
            "total": total,
            "success_count": success_count,
            "failure_count": failure_count,
            "warning_count": warning_count,
            "by_type": by_type,
        }

    def export_audit_report(self, filepath: str) -> None:
        """导出完整审计报告为 Markdown 文件。

        按操作类型分组统计，包含操作时间线。

        Args:
            filepath: 输出文件路径。
        """
        all_entries = self._load_all_entries()
        summary = self.get_summary()

        lines = [
            "# 审计报告",
            "",
            f"**导出时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"**日志条目总数**: {summary['total']}",
            "",
            "## 总体统计",
            "",
            f"| 指标 | 数量 |",
            f"|------|------|",
            f"| 成功 | {summary['success_count']} |",
            f"| 失败 | {summary['failure_count']} |",
            f"| 警告 | {summary['warning_count']} |",
            "",
        ]

        # 按操作类型分组统计
        if summary["by_type"]:
            lines.append("## 按操作类型统计")
            lines.append("")
            lines.append("| 操作类型 | 总数 | 成功 | 失败 | 警告 |")
            lines.append("|----------|------|------|------|------|")
            for op_type, counts in sorted(summary["by_type"].items()):
                lines.append(
                    f"| {op_type} | {counts['total']} | {counts['success']} "
                    f"| {counts['failure']} | {counts['warning']} |"
                )
            lines.append("")

        # 操作时间线
        if all_entries:
            lines.append("## 操作时间线")
            lines.append("")
            for entry in all_entries:
                status_icon = {"success": "✓", "failure": "✗", "warning": "⚠"}.get(entry.status, "?")
                line = (
                    f"- `{entry.timestamp}` {status_icon} **{entry.operation_type}**"
                    f" | {entry.operation_detail}"
                )
                if entry.record_id:
                    line += f" | 记录: {entry.record_id}"
                if entry.error_message:
                    line += f" | 错误: {entry.error_message}"
                if entry.duration_ms > 0:
                    line += f" | 耗时: {entry.duration_ms}ms"
                lines.append(line)
            lines.append("")

        # 失败操作详情
        failed_entries = [e for e in all_entries if e.status == "failure"]
        if failed_entries:
            lines.append("## 失败操作详情")
            lines.append("")
            for entry in failed_entries:
                lines.append(f"- **{entry.timestamp}** [{entry.operation_type}] {entry.operation_detail}")
                if entry.record_id:
                    lines.append(f"  - 记录: {entry.record_id}")
                if entry.error_message:
                    lines.append(f"  - 错误: {entry.error_message}")
            lines.append("")

        try:
            Path(filepath).parent.mkdir(parents=True, exist_ok=True)
            Path(filepath).write_text("\n".join(lines), encoding="utf-8")
            logger.info(f"审计报告已导出: {filepath}")
        except Exception as e:
            logger.error(f"审计报告导出异常: {e}")

    def _load_all_entries(self) -> list[AuditEntry]:
        """从所有 JSONL 审计日志文件加载条目。

        Returns:
            全部审计条目列表（按时间排序）。
        """
        entries: list[AuditEntry] = []

        # 先加入内存中的条目
        entries.extend(self.entries)

        # 从文件加载（可能有历史文件）
        seen_timestamps: set[str] = {e.timestamp + e.operation_detail for e in self.entries}

        try:
            for log_file in self.log_dir.glob("audit_*.jsonl"):
                with open(log_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            # 去重：跳过内存中已有的条目
                            dedup_key = data.get("timestamp", "") + data.get("operation_detail", "")
                            if dedup_key in seen_timestamps:
                                continue
                            seen_timestamps.add(dedup_key)
                            entries.append(AuditEntry(
                                timestamp=data.get("timestamp", ""),
                                operation_type=data.get("operation_type", ""),
                                operation_detail=data.get("operation_detail", ""),
                                record_id=data.get("record_id", ""),
                                status=data.get("status", ""),
                                error_message=data.get("error_message", ""),
                                duration_ms=data.get("duration_ms", 0),
                            ))
                        except json.JSONDecodeError:
                            continue
        except Exception as e:
            logger.error(f"加载审计日志文件异常: {e}")

        # 按时间排序
        entries.sort(key=lambda e: e.timestamp)
        return entries
