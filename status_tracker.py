"""状态追踪模块 - 跟踪每条记录的打印、附件下载、合并等处理状态，支持断点续跑。"""

import json
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime

from config import OUTPUT_DIR
from logger import log_operation, log_error
from ledger_export import LedgerExporter


def _get_field(record: dict, field_name: str, default=""):
    """从记录中取值，同时支持中文和英文字段名。"""
    if field_name in record:
        return record[field_name]
    # 尝试中文key
    for eng, chn in [("document_no", "单据编号"), ("amount", "金额"), ("date", "日期"),
                     ("business_source", "业务来源"), ("status", "状态"), ("serial_no", "流水号")]:
        if field_name == eng and chn in record:
            return record[chn]
    return default


@dataclass
class RecordStatus:
    """单条记录的处理状态。"""

    record_id: str
    document_no: str
    print_status: str = "pending"  # pending, in_progress, completed, failed
    attachment_status: str = "pending"  # pending, in_progress, completed, failed, partial
    application_status: str = "pending"  # pending, in_progress, completed, failed, partial
    merge_status: str = "pending"  # pending, in_progress, completed, failed
    overall_status: str = "pending"  # pending, processing, completed, failed, partial
    remark: str = ""
    last_updated: str = ""
    error_messages: list[str] = field(default_factory=list)


@dataclass
class ProcessingProgress:
    """整体处理进度。"""

    total_records: int = 0
    completed: int = 0
    failed: int = 0
    pending: int = 0
    in_progress: int = 0
    completion_rate: float = 0.0
    started_at: str = ""
    last_updated: str = ""


class StatusTracker:
    """处理状态追踪器，管理记录状态、进度统计和断点续跑。"""

    PROGRESS_FILENAME = "progress.json"

    def __init__(self, ledger_path: str) -> None:
        """初始化状态追踪器。

        Args:
            ledger_path: 台账 Excel 文件路径。
        """
        self.ledger_path = ledger_path
        self.ledger_exporter = LedgerExporter()
        self.progress_file = OUTPUT_DIR / self.PROGRESS_FILENAME
        self.statuses: dict[str, RecordStatus] = {}
        self.started_at: str = ""

    def initialize_statuses(self, records: list[dict]) -> None:
        """为所有记录创建初始状态（全部为 pending）。

        Args:
            records: 记录字典列表，每条记录需包含 document_no 字段。
        """
        log_operation("初始化状态追踪", f"记录数: {len(records)}")
        self.started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        for idx, record in enumerate(records):
            record_id = _get_field(record, "document_no", f"record_{idx}")
            document_no = _get_field(record, "document_no", "")
            status = RecordStatus(
                record_id=record_id,
                document_no=document_no,
                last_updated=self.started_at,
            )
            self.statuses[record_id] = status

        self.save_progress()
        log_operation("状态追踪初始化完成", f"共 {len(self.statuses)} 条记录")

    def update_status(
        self, record_id: str, field_name: str, value: str, error: str = None
    ) -> None:
        """更新指定记录的某个状态字段。

        更新后自动重新计算 overall_status，保存进度文件，
        并在完成时更新台账 Excel 的备注列。

        Args:
            record_id: 记录标识（单据编号）。
            field_name: 状态字段名（print_status / attachment_status / merge_status）。
            value: 新状态值。
            error: 可选的错误信息。
        """
        if record_id not in self.statuses:
            log_error("更新状态", f"未找到记录: {record_id}")
            return

        status = self.statuses[record_id]
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if hasattr(status, field_name):
            setattr(status, field_name, value)

        status.last_updated = now

        if error:
            status.error_messages.append(error)

        # 重新计算 overall_status
        status.overall_status = self._calculate_overall_status(status)
        log_operation(
            "更新记录状态",
            f"记录: {record_id}, 字段: {field_name}, 值: {value}, 整体状态: {status.overall_status}",
        )

        # 整体完成时更新台账备注
        if status.overall_status == "completed":
            self.ledger_exporter.update_record_status(
                self.ledger_path, record_id, "已完成", status.remark
            )

        self.save_progress()

    def get_status(self, record_id: str) -> RecordStatus | None:
        """获取指定记录的当前状态。

        Args:
            record_id: 记录标识。

        Returns:
            RecordStatus 实例，不存在则返回 None。
        """
        return self.statuses.get(record_id)

    def get_progress(self) -> ProcessingProgress:
        """获取整体处理进度统计。

        Returns:
            ProcessingProgress 实例。
        """
        total = len(self.statuses)
        if total == 0:
            return ProcessingProgress()

        counts = {"completed": 0, "failed": 0, "pending": 0, "processing": 0, "partial": 0}
        for status in self.statuses.values():
            overall = status.overall_status
            if overall in counts:
                counts[overall] += 1

        completion_rate = round(counts["completed"] / total * 100, 1) if total > 0 else 0.0

        return ProcessingProgress(
            total_records=total,
            completed=counts["completed"],
            failed=counts["failed"],
            pending=counts["pending"],
            in_progress=counts["processing"],
            completion_rate=completion_rate,
            started_at=self.started_at,
            last_updated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def get_pending_records(self) -> list[RecordStatus]:
        """获取所有待处理、部分完成或处理失败的记录。

        Returns:
            overall_status 为 pending / failed / partial 的记录列表。
            partial（部分组件完成、部分失败或未完成）必须参与续跑重试，
            否则这些记录会永远无法补齐。
        """
        return [
            s for s in self.statuses.values()
            if s.overall_status in ("pending", "failed", "partial")
        ]

    def save_progress(self) -> None:
        """将当前状态保存到 JSON 进度文件（原子写入）。

        先写临时文件再 os.replace，避免进程中途崩溃留下半截
        progress.json 导致整个断点续跑状态损坏。
        """
        try:
            data = {
                "started_at": self.started_at,
                "statuses": {rid: asdict(s) for rid, s in self.statuses.items()},
            }
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            tmp_file = self.progress_file.with_name(self.progress_file.name + ".tmp")
            tmp_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp_file), str(self.progress_file))
        except Exception as e:
            log_error("保存进度文件异常", e)

    def load_progress(self) -> bool:
        """从 JSON 进度文件加载之前保存的状态。

        Returns:
            是否成功加载有效的进度文件（用于断点续跑）。
        """
        if not self.progress_file.exists():
            log_operation("加载进度", "进度文件不存在，将从零开始")
            return False

        try:
            data = json.loads(self.progress_file.read_text(encoding="utf-8"))

            if "statuses" not in data or not data["statuses"]:
                log_operation("加载进度", "进度文件无效或为空")
                return False

            self.started_at = data.get("started_at", "")
            self.statuses = {}

            for rid, sdata in data["statuses"].items():
                self.statuses[rid] = RecordStatus(
                    record_id=sdata.get("record_id", rid),
                    document_no=sdata.get("document_no", ""),
                    print_status=sdata.get("print_status", "pending"),
                    attachment_status=sdata.get("attachment_status", "pending"),
                    application_status=sdata.get("application_status", "pending"),
                    merge_status=sdata.get("merge_status", "pending"),
                    overall_status=sdata.get("overall_status", "pending"),
                    remark=sdata.get("remark", ""),
                    last_updated=sdata.get("last_updated", ""),
                    error_messages=sdata.get("error_messages", []),
                )

            log_operation("加载进度成功", f"已加载 {len(self.statuses)} 条记录状态")
            return True

        except Exception as e:
            log_error("加载进度文件异常", e)
            return False

    def generate_progress_report(self) -> str:
        """生成 Markdown 格式的进度报告。

        Returns:
            Markdown 文本。
        """
        progress = self.get_progress()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 计算耗时
        elapsed = ""
        if self.started_at:
            try:
                start = datetime.strptime(self.started_at, "%Y-%m-%d %H:%M:%S")
                end = datetime.strptime(now, "%Y-%m-%d %H:%M:%S")
                delta = end - start
                hours, remainder = divmod(int(delta.total_seconds()), 3600)
                minutes, seconds = divmod(remainder, 60)
                elapsed = f"{hours}小时{minutes}分{seconds}秒"
            except ValueError:
                elapsed = "未知"

        lines = [
            "# 处理进度报告",
            "",
            f"**报告时间**: {now}",
            f"**开始时间**: {self.started_at or '未知'}",
            f"**已耗时**: {elapsed}",
            "",
            "## 总体进度",
            "",
            "| 指标 | 值 |",
            "|------|-----|",
            f"| 总记录数 | {progress.total_records} |",
            f"| 已完成 | {progress.completed} |",
            f"| 处理中 | {progress.in_progress} |",
            f"| 待处理 | {progress.pending} |",
            f"| 失败 | {progress.failed} |",
            f"| 完成率 | {progress.completion_rate}% |",
            "",
        ]

        # 失败记录详情
        failed_records = [s for s in self.statuses.values() if s.overall_status == "failed"]
        if failed_records:
            lines.append("## 失败记录详情")
            lines.append("")
            for s in failed_records:
                lines.append(f"- **{s.document_no}** (整体: {s.overall_status})")
                lines.append(f"  - 打印: {s.print_status} | 附件: {s.attachment_status} | 申请单: {s.application_status} | 合并: {s.merge_status}")
                if s.error_messages:
                    for err in s.error_messages:
                        lines.append(f"  - 错误: {err}")
            lines.append("")

        # 待处理记录列表
        pending_records = [s for s in self.statuses.values() if s.overall_status == "pending"]
        if pending_records:
            lines.append("## 待处理记录")
            lines.append("")
            for s in pending_records:
                lines.append(f"- {s.document_no}")
            lines.append("")

        # 部分完成记录
        partial_records = [s for s in self.statuses.values() if s.overall_status == "partial"]
        if partial_records:
            lines.append("## 部分完成记录")
            lines.append("")
            for s in partial_records:
                lines.append(f"- **{s.document_no}**")
                lines.append(f"  - 打印: {s.print_status} | 附件: {s.attachment_status} | 申请单: {s.application_status} | 合并: {s.merge_status}")
            lines.append("")

        return "\n".join(lines)

    @staticmethod
    def _calculate_overall_status(status: RecordStatus) -> str:
        """根据四个组件状态计算整体状态。

        优先级: failed > partial > processing > pending > completed

        Args:
            status: 记录状态实例。

        Returns:
            整体状态字符串。
        """
        components = [
            status.print_status,
            status.attachment_status,
            status.application_status,
            status.merge_status,
        ]

        if all(c == "completed" for c in components):
            return "completed"

        if any(c == "failed" for c in components):
            if all(c in ("completed", "failed") for c in components):
                return "partial"
            return "failed"

        if any(c == "in_progress" for c in components):
            return "processing"

        # 部分组件已完成、其余仍 pending：整体为 partial（部分完成），
        # 续跑时需要重试未完成组件，不能落入 pending 黑洞被整体跳过
        if any(c == "completed" for c in components):
            return "partial"

        # 全部 pending
        return "pending"
