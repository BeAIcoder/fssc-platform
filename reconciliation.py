"""自动对账引擎 - 比对台账记录与页面记录，生成对账报告"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from re import sub as re_sub

from logger import log_operation, log_error
from utils.ledger_utils import to_float


# ---------------------------------------------------------------------------
# 数据类
# ---------------------------------------------------------------------------

@dataclass
class ReconciliationResult:
    """单条记录对账结果"""

    record_id: str
    is_matched: bool
    field_differences: dict  # field_name -> (expected, actual)
    status: str  # 'matched' | 'mismatched' | 'missing_in_ledger' | 'missing_in_page'


@dataclass
class ReconciliationReport:
    """对账报告"""

    total_records: int
    matched_count: int
    mismatched_count: int
    missing_in_ledger: int
    missing_in_page: int
    match_rate: float  # 百分比
    details: list[ReconciliationResult] = field(default_factory=list)
    generated_at: str = ""


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def _normalize_date(value) -> str:
    """将各种日期格式统一为 YYYY-MM-DD 字符串。

    支持: YYYY-MM-DD, YYYY/MM/DD, YYYY年MM月DD日, 以及 datetime 实例。
    无法解析时返回原始字符串的 strip 结果。
    """
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")

    if not isinstance(value, str):
        return str(value).strip()

    text = value.strip()
    if not text:
        return text

    # 尝试常见格式
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y年%m月%d日"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue

    # 去掉中文"日"后再试
    cleaned = re_sub(r"[年月]", "-", text).replace("日", "")
    for fmt in ("%Y-%m-%d",):
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue

    return text


def _to_float(value) -> float | None:
    """安全地将值转换为 float；失败返回 None。

    委托至平台共享内核 utils.ledger_utils.to_float（已增强为超集清洗：
    同时处理半角¥、全角￥、全角逗号、元）。此处仅固定 default=None 以保持
    对账引擎"缺失/非法即 None"的语义（test_reconciliation 已锁定该行为）。
    """
    return to_float(value, default=None)


# ---------------------------------------------------------------------------
# 对账引擎
# ---------------------------------------------------------------------------

class ReconciliationEngine:
    """自动对账引擎：比对台账与页面记录，生成对账报告。"""

    # 默认需要比对的字段（不含 key_field）
    DEFAULT_COMPARE_FIELDS: list[str] = ["金额", "日期", "业务来源"]

    # 页面记录英文字段名 -> 台账中文字段名 的映射
    # 用于将 data_extractor 提取的英文字段名转换为对账使用的中文字段名
    PAGE_FIELD_MAP: dict[str, str] = {
        "document_no": "单据编号",
        "applied_payment_amount": "金额",
        "reimbursement_amount": "金额",
        "accounting_amount": "金额",
        "actual_payment_date": "日期",
        "planned_payment_date": "日期",
        "business_source": "业务来源",
    }

    def __init__(self) -> None:
        log_operation("对账引擎初始化", "ReconciliationEngine 已创建")

    def _normalize_page_record(self, record: dict) -> dict:
        """将页面记录的英文字段名转换为中文字段名。

        data_extractor 提取的记录使用英文字段名（如 'applied_payment_amount'），
        而对账引擎使用中文字段名（如 '金额'）进行比较。
        本方法将英文字段名映射为中文，保留原有中文key。

        Args:
            record: 原始页面记录字典。

        Returns:
            字段名标准化后的记录字典。
        """
        normalized = {}
        for key, value in record.items():
            # 如果已经是中文key，直接保留
            if key in ("单据编号", "金额", "日期", "业务来源", "状态", "流水号", "备注"):
                normalized[key] = value
            else:
                # 英文字段名映射为中文
                chinese_key = self.PAGE_FIELD_MAP.get(key, key)
                # 对于金额字段，只保留第一个非空值（避免覆盖）
                if chinese_key == "金额" and "金额" in normalized and normalized["金额"]:
                    continue
                normalized[chinese_key] = value
        return normalized

    # ----- 核心对账方法 -----

    def reconcile(
        self,
        ledger_records: list[dict],
        page_records: list[dict],
        key_field: str = "单据编号",
    ) -> ReconciliationReport:
        """比对台账记录与页面记录，返回对账报告。

        Parameters
        ----------
        ledger_records : list[dict]
            台账（系统侧）记录列表
        page_records : list[dict]
            页面（网页侧）记录列表
        key_field : str
            用于匹配记录的关键字段，默认 "单据编号"
        """
        log_operation(
            "开始对账",
            f"台账记录: {len(ledger_records)} 条, 页面记录: {len(page_records)} 条, 关键字段: {key_field}",
        )

        try:
            # 建立索引
            ledger_map: dict[str, dict] = {}
            for rec in ledger_records:
                key = str(rec.get(key_field, "")).strip()
                if key:
                    ledger_map[key] = rec

            page_map: dict[str, dict] = {}
            for rec in page_records:
                # 将页面记录的英文字段名转换为中文字段名
                normalized_rec = self._normalize_page_record(rec)
                key = str(normalized_rec.get(key_field, "")).strip()
                if key:
                    page_map[key] = normalized_rec

            all_keys = set(ledger_map.keys()) | set(page_map.keys())
            details: list[ReconciliationResult] = []

            matched_count = 0
            mismatched_count = 0
            missing_in_ledger = 0
            missing_in_page = 0

            for key in sorted(all_keys):
                in_ledger = key in ledger_map
                in_page = key in page_map

                if in_ledger and in_page:
                    diffs = self.compare_fields(
                        ledger_map[key], page_map[key], self.DEFAULT_COMPARE_FIELDS
                    )
                    is_matched = len(diffs) == 0
                    if is_matched:
                        matched_count += 1
                        status = "matched"
                    else:
                        mismatched_count += 1
                        status = "mismatched"
                    details.append(
                        ReconciliationResult(
                            record_id=key,
                            is_matched=is_matched,
                            field_differences=diffs,
                            status=status,
                        )
                    )
                elif in_ledger and not in_page:
                    missing_in_page += 1
                    details.append(
                        ReconciliationResult(
                            record_id=key,
                            is_matched=False,
                            field_differences={},
                            status="missing_in_page",
                        )
                    )
                else:  # in_page and not in_ledger
                    missing_in_ledger += 1
                    details.append(
                        ReconciliationResult(
                            record_id=key,
                            is_matched=False,
                            field_differences={},
                            status="missing_in_ledger",
                        )
                    )

            total = len(all_keys)
            match_rate = round((matched_count / total * 100) if total > 0 else 0.0, 2)

            report = ReconciliationReport(
                total_records=total,
                matched_count=matched_count,
                mismatched_count=mismatched_count,
                missing_in_ledger=missing_in_ledger,
                missing_in_page=missing_in_page,
                match_rate=match_rate,
                details=details,
                generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )

            log_operation(
                "对账完成",
                f"总计: {total}, 匹配: {matched_count}, 差异: {mismatched_count}, "
                f"台账多出: {missing_in_page}, 页面多出: {missing_in_ledger}, 匹配率: {match_rate}%",
            )
            return report

        except Exception as exc:
            log_error("对账失败", exc)
            raise

    # ----- 字段比较 -----

    def compare_fields(
        self,
        ledger_record: dict,
        page_record: dict,
        fields: list[str],
    ) -> dict:
        """比较两条记录的指定字段，返回差异字典。

        Returns
        -------
        dict
            {field_name: (ledger_value, page_value)} 仅包含有差异的字段
        """
        differences: dict = {}

        for fld in fields:
            ledger_val = ledger_record.get(fld)
            page_val = page_record.get(fld)

            if fld == "金额":
                ledger_num = _to_float(ledger_val)
                page_num = _to_float(page_val)
                if ledger_num is not None and page_num is not None:
                    if abs(ledger_num - page_num) > 0.01:
                        differences[fld] = (ledger_val, page_val)
                else:
                    # 无法转换为数字时按字符串比较
                    if str(ledger_val).strip() != str(page_val).strip():
                        differences[fld] = (ledger_val, page_val)

            elif fld == "日期":
                norm_ledger = _normalize_date(ledger_val)
                norm_page = _normalize_date(page_val)
                if norm_ledger != norm_page:
                    differences[fld] = (ledger_val, page_val)

            elif fld == "业务来源":
                if str(ledger_val).strip() != str(page_val).strip():
                    differences[fld] = (ledger_val, page_val)

            elif fld == "单据编号":
                if str(ledger_val).strip() != str(page_val).strip():
                    differences[fld] = (ledger_val, page_val)

            else:
                # 通用比较：strip 后的字符串
                if str(ledger_val).strip() != str(page_val).strip():
                    differences[fld] = (ledger_val, page_val)

        return differences

    # ----- 报告生成 -----

    def generate_report_text(self, report: ReconciliationReport) -> str:
        """生成人类可读的 Markdown 对账报告。"""
        lines: list[str] = []

        lines.append("# 对账报告")
        lines.append("")
        lines.append(f"**生成时间**: {report.generated_at}")
        lines.append("")

        # 汇总统计
        lines.append("## 汇总统计")
        lines.append("")
        lines.append(f"| 指标 | 数值 |")
        lines.append(f"|------|------|")
        lines.append(f"| 总记录数 | {report.total_records} |")
        lines.append(f"| 匹配 | {report.matched_count} |")
        lines.append(f"| 差异 | {report.mismatched_count} |")
        lines.append(f"| 台账多出（页面缺失） | {report.missing_in_page} |")
        lines.append(f"| 页面多出（台账缺失） | {report.missing_in_ledger} |")
        lines.append(f"| 匹配率 | {report.match_rate}% |")
        lines.append("")

        # 差异记录
        mismatched = [d for d in report.details if d.status == "mismatched"]
        if mismatched:
            lines.append("## 差异记录")
            lines.append("")
            for item in mismatched:
                lines.append(f"### {item.record_id}")
                lines.append("")
                lines.append("| 字段 | 台账值 | 页面值 |")
                lines.append("|------|--------|--------|")
                for fld, (exp, act) in item.field_differences.items():
                    lines.append(f"| {fld} | {exp} | {act} |")
                lines.append("")

        # 台账多出
        missing_page = [d for d in report.details if d.status == "missing_in_page"]
        if missing_page:
            lines.append("## 台账多出（页面缺失）")
            lines.append("")
            for item in missing_page:
                lines.append(f"- {item.record_id}")
            lines.append("")

        # 页面多出
        missing_ledger = [d for d in report.details if d.status == "missing_in_ledger"]
        if missing_ledger:
            lines.append("## 页面多出（台账缺失）")
            lines.append("")
            for item in missing_ledger:
                lines.append(f"- {item.record_id}")
            lines.append("")

        return "\n".join(lines)

    # ----- 报告保存 -----

    def save_report(self, report: ReconciliationReport, filepath: str) -> None:
        """将对账报告保存为 Markdown 文件。"""
        try:
            path = Path(filepath)
            path.parent.mkdir(parents=True, exist_ok=True)
            text = self.generate_report_text(report)
            path.write_text(text, encoding="utf-8")
            log_operation("保存对账报告", f"已保存至 {path}")
        except Exception as exc:
            log_error("保存对账报告失败", exc)
            raise

    # ----- 通过判定 -----

    def is_reconciliation_passed(
        self,
        report: ReconciliationReport,
        threshold: float = 100.0,
    ) -> bool:
        """检查匹配率是否达到阈值。

        Parameters
        ----------
        report : ReconciliationReport
            对账报告
        threshold : float
            匹配率阈值（百分比），默认 100.0

        Returns
        -------
        bool
            匹配率 >= 阈值 返回 True，否则 False
        """
        passed = report.match_rate >= threshold
        log_operation(
            "对账通过判定",
            f"匹配率: {report.match_rate}%, 阈值: {threshold}%, 结果: {'通过' if passed else '未通过'}",
        )
        return passed
