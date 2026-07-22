"""对账引擎单元测试 - 测试 ReconciliationEngine 的核心对账逻辑。"""

import pytest

from reconciliation import (
    ReconciliationEngine,
    ReconciliationReport,
    ReconciliationResult,
    _normalize_date,
    _to_float,
)


# ---------------------------------------------------------------------------
# Fixture 数据
# ---------------------------------------------------------------------------

@pytest.fixture
def engine():
    """创建对账引擎实例。"""
    return ReconciliationEngine()


@pytest.fixture
def matching_ledger():
    """与页面记录完全匹配的台账数据。"""
    return [
        {"单据编号": "DOC-001", "金额": "1000.00", "日期": "2026-01-15", "业务来源": "差旅报销单"},
        {"单据编号": "DOC-002", "金额": "2500.50", "日期": "2026-02-20", "业务来源": "业务招待报销单"},
        {"单据编号": "DOC-003", "金额": "800.00", "日期": "2026-03-10", "业务来源": "差旅报销单"},
    ]


@pytest.fixture
def matching_page():
    """与台账记录完全匹配的页面数据。"""
    return [
        {"单据编号": "DOC-001", "金额": "1000.00", "日期": "2026-01-15", "业务来源": "差旅报销单"},
        {"单据编号": "DOC-002", "金额": "2500.50", "日期": "2026-02-20", "业务来源": "业务招待报销单"},
        {"单据编号": "DOC-003", "金额": "800.00", "日期": "2026-03-10", "业务来源": "差旅报销单"},
    ]


# ---------------------------------------------------------------------------
# reconcile() 测试
# ---------------------------------------------------------------------------

class TestReconcile:
    """测试 ReconciliationEngine.reconcile() 方法。"""

    def test_matching_records(self, engine, matching_ledger, matching_page):
        """台账与页面记录完全匹配时，应全部为 matched。"""
        report = engine.reconcile(matching_ledger, matching_page)

        assert report.total_records == 3
        assert report.matched_count == 3
        assert report.mismatched_count == 0
        assert report.missing_in_ledger == 0
        assert report.missing_in_page == 0
        assert report.match_rate == 100.0

    def test_mismatched_amounts(self, engine, matching_ledger):
        """金额不一致时，应产生 mismatched 记录。"""
        page_records = [
            {"单据编号": "DOC-001", "金额": "999.00", "日期": "2026-01-15", "业务来源": "差旅报销单"},
            {"单据编号": "DOC-002", "金额": "2500.50", "日期": "2026-02-20", "业务来源": "业务招待报销单"},
            {"单据编号": "DOC-003", "金额": "800.00", "日期": "2026-03-10", "业务来源": "差旅报销单"},
        ]

        report = engine.reconcile(matching_ledger, page_records)

        assert report.matched_count == 2
        assert report.mismatched_count == 1
        mismatched = [d for d in report.details if d.status == "mismatched"]
        assert len(mismatched) == 1
        assert mismatched[0].record_id == "DOC-001"
        assert "金额" in mismatched[0].field_differences

    def test_missing_in_page(self, engine, matching_ledger):
        """台账有但页面没有的记录，应为 missing_in_page。"""
        page_records = [
            {"单据编号": "DOC-001", "金额": "1000.00", "日期": "2026-01-15", "业务来源": "差旅报销单"},
            # DOC-002 缺失
            {"单据编号": "DOC-003", "金额": "800.00", "日期": "2026-03-10", "业务来源": "差旅报销单"},
        ]

        report = engine.reconcile(matching_ledger, page_records)

        assert report.missing_in_page == 1
        missing = [d for d in report.details if d.status == "missing_in_page"]
        assert len(missing) == 1
        assert missing[0].record_id == "DOC-002"

    def test_missing_in_ledger(self, engine, matching_page):
        """页面有但台账没有的记录，应为 missing_in_ledger。"""
        ledger_records = [
            {"单据编号": "DOC-001", "金额": "1000.00", "日期": "2026-01-15", "业务来源": "差旅报销单"},
            # DOC-002 缺失
            {"单据编号": "DOC-003", "金额": "800.00", "日期": "2026-03-10", "业务来源": "差旅报销单"},
        ]

        report = engine.reconcile(ledger_records, matching_page)

        assert report.missing_in_ledger == 1
        missing = [d for d in report.details if d.status == "missing_in_ledger"]
        assert len(missing) == 1
        assert missing[0].record_id == "DOC-002"

    def test_empty_records(self, engine):
        """两边都为空记录时，match_rate 应为 0。"""
        report = engine.reconcile([], [])

        assert report.total_records == 0
        assert report.match_rate == 0.0
        assert report.matched_count == 0

    def test_one_side_empty(self, engine, matching_ledger):
        """一边为空时，所有记录应为缺失。"""
        report = engine.reconcile(matching_ledger, [])

        assert report.total_records == 3
        assert report.matched_count == 0
        assert report.missing_in_page == 3
        assert report.match_rate == 0.0

    def test_match_rate_calculation(self, engine, matching_ledger):
        """验证匹配率计算是否正确。"""
        page_records = [
            {"单据编号": "DOC-001", "金额": "1000.00", "日期": "2026-01-15", "业务来源": "差旅报销单"},
        ]

        report = engine.reconcile(matching_ledger, page_records)

        # 3 条台账 + 1 条匹配 = 3 条总计（2 条 missing_in_page）
        assert report.total_records == 3
        assert report.matched_count == 1
        expected_rate = round(1 / 3 * 100, 2)
        assert report.match_rate == expected_rate


# ---------------------------------------------------------------------------
# compare_fields() 测试
# ---------------------------------------------------------------------------

class TestCompareFields:
    """测试 ReconciliationEngine.compare_fields() 方法。"""

    def test_date_format_normalization(self, engine):
        """不同日期格式归一化后应视为相同。"""
        ledger = {"日期": "2026-01-15", "金额": "100.00", "业务来源": "差旅报销单"}
        page = {"日期": "2026/01/15", "金额": "100.00", "业务来源": "差旅报销单"}

        diffs = engine.compare_fields(ledger, page, ["金额", "日期", "业务来源"])
        assert "日期" not in diffs

    def test_date_chinese_format(self, engine):
        """中文日期格式归一化后应与标准格式匹配。"""
        ledger = {"日期": "2026年01月15日", "金额": "100.00", "业务来源": "差旅报销单"}
        page = {"日期": "2026-01-15", "金额": "100.00", "业务来源": "差旅报销单"}

        diffs = engine.compare_fields(ledger, page, ["金额", "日期", "业务来源"])
        assert "日期" not in diffs

    def test_date_different_dates(self, engine):
        """实际日期不同时应产生差异。"""
        ledger = {"日期": "2026-01-15", "金额": "100.00", "业务来源": "差旅报销单"}
        page = {"日期": "2026-01-16", "金额": "100.00", "业务来源": "差旅报销单"}

        diffs = engine.compare_fields(ledger, page, ["金额", "日期", "业务来源"])
        assert "日期" in diffs

    def test_amount_tolerance_within(self, engine):
        """金额差异在容差（0.01）内应视为匹配。"""
        ledger = {"金额": "100.001", "日期": "2026-01-15", "业务来源": "差旅报销单"}
        page = {"金额": "100.005", "日期": "2026-01-15", "业务来源": "差旅报销单"}

        diffs = engine.compare_fields(ledger, page, ["金额", "日期", "业务来源"])
        assert "金额" not in diffs

    def test_amount_tolerance_exceeded(self, engine):
        """金额差异超出容差（0.01）应产生差异。"""
        ledger = {"金额": "100.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}
        page = {"金额": "100.02", "日期": "2026-01-15", "业务来源": "差旅报销单"}

        diffs = engine.compare_fields(ledger, page, ["金额", "日期", "业务来源"])
        assert "金额" in diffs

    def test_amount_with_comma(self, engine):
        """带千分位逗号的金额应正确比较。"""
        ledger = {"金额": "1,500.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}
        page = {"金额": "1500.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}

        diffs = engine.compare_fields(ledger, page, ["金额", "日期", "业务来源"])
        assert "金额" not in diffs

    def test_amount_with_currency_symbol(self, engine):
        """带人民币符号的金额应正确比较。"""
        ledger = {"金额": "¥1500.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}
        page = {"金额": "1500.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}

        diffs = engine.compare_fields(ledger, page, ["金额", "日期", "业务来源"])
        assert "金额" not in diffs

    def test_business_source_mismatch(self, engine):
        """业务来源不同时应产生差异。"""
        ledger = {"金额": "100.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}
        page = {"金额": "100.00", "日期": "2026-01-15", "业务来源": "业务招待报销单"}

        diffs = engine.compare_fields(ledger, page, ["金额", "日期", "业务来源"])
        assert "业务来源" in diffs

    def test_no_differences(self, engine):
        """所有字段完全匹配时差异字典应为空。"""
        ledger = {"金额": "100.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}
        page = {"金额": "100.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}

        diffs = engine.compare_fields(ledger, page, ["金额", "日期", "业务来源"])
        assert diffs == {}


# ---------------------------------------------------------------------------
# _normalize_date 辅助函数测试
# ---------------------------------------------------------------------------

class TestNormalizeDate:
    """测试日期归一化辅助函数。"""

    def test_iso_format(self):
        assert _normalize_date("2026-01-15") == "2026-01-15"

    def test_slash_format(self):
        assert _normalize_date("2026/01/15") == "2026-01-15"

    def test_chinese_format(self):
        assert _normalize_date("2026年01月15日") == "2026-01-15"

    def test_datetime_object(self):
        from datetime import datetime
        dt = datetime(2026, 1, 15)
        assert _normalize_date(dt) == "2026-01-15"

    def test_empty_string(self):
        assert _normalize_date("") == ""

    def test_non_date_string(self):
        """无法解析的字符串原样返回。"""
        assert _normalize_date("not-a-date") == "not-a-date"


# ---------------------------------------------------------------------------
# _to_float 辅助函数测试
# ---------------------------------------------------------------------------

class TestToFloat:
    """测试金额转换辅助函数。"""

    def test_plain_number(self):
        assert _to_float("100.50") == 100.50

    def test_with_comma(self):
        assert _to_float("1,500.00") == 1500.00

    def test_with_yen_symbol(self):
        assert _to_float("¥2500") == 2500.0

    def test_with_chinese_yen(self):
        assert _to_float("￥3000") == 3000.0

    def test_none_value(self):
        assert _to_float(None) is None

    def test_invalid_string(self):
        assert _to_float("abc") is None

    def test_numeric_input(self):
        assert _to_float(100) == 100.0


# ---------------------------------------------------------------------------
# is_reconciliation_passed() 测试
# ---------------------------------------------------------------------------

class TestIsReconciliationPassed:
    """测试 ReconciliationEngine.is_reconciliation_passed() 方法。"""

    def test_full_match_passes_default_threshold(self, engine):
        """100% 匹配率应通过默认阈值 100.0。"""
        report = ReconciliationReport(
            total_records=3, matched_count=3, mismatched_count=0,
            missing_in_ledger=0, missing_in_page=0, match_rate=100.0,
        )
        assert engine.is_reconciliation_passed(report) is True

    def test_below_default_threshold(self, engine):
        """匹配率低于 100% 应不通过默认阈值。"""
        report = ReconciliationReport(
            total_records=3, matched_count=2, mismatched_count=1,
            missing_in_ledger=0, missing_in_page=0, match_rate=66.67,
        )
        assert engine.is_reconciliation_passed(report) is False

    def test_custom_threshold_pass(self, engine):
        """匹配率满足自定义阈值应通过。"""
        report = ReconciliationReport(
            total_records=10, matched_count=8, mismatched_count=2,
            missing_in_ledger=0, missing_in_page=0, match_rate=80.0,
        )
        assert engine.is_reconciliation_passed(report, threshold=80.0) is True

    def test_custom_threshold_fail(self, engine):
        """匹配率不满足自定义阈值应不通过。"""
        report = ReconciliationReport(
            total_records=10, matched_count=7, mismatched_count=3,
            missing_in_ledger=0, missing_in_page=0, match_rate=70.0,
        )
        assert engine.is_reconciliation_passed(report, threshold=80.0) is False

    def test_zero_records_pass(self, engine):
        """零记录时匹配率为 0，应不通过默认阈值。"""
        report = ReconciliationReport(
            total_records=0, matched_count=0, mismatched_count=0,
            missing_in_ledger=0, missing_in_page=0, match_rate=0.0,
        )
        assert engine.is_reconciliation_passed(report) is False


# ---------------------------------------------------------------------------
# generate_report_text() 测试
# ---------------------------------------------------------------------------

class TestGenerateReportText:
    """测试 ReconciliationEngine.generate_report_text() 方法。"""

    def test_output_format(self, engine):
        """验证报告输出格式包含所有必要章节。"""
        details = [
            ReconciliationResult(
                record_id="DOC-001", is_matched=True,
                field_differences={}, status="matched",
            ),
            ReconciliationResult(
                record_id="DOC-002", is_matched=False,
                field_differences={"金额": ("1000.00", "999.00")},
                status="mismatched",
            ),
            ReconciliationResult(
                record_id="DOC-003", is_matched=False,
                field_differences={}, status="missing_in_page",
            ),
            ReconciliationResult(
                record_id="DOC-004", is_matched=False,
                field_differences={}, status="missing_in_ledger",
            ),
        ]

        report = ReconciliationReport(
            total_records=4, matched_count=1, mismatched_count=1,
            missing_in_ledger=1, missing_in_page=1, match_rate=25.0,
            details=details, generated_at="2026-06-17 10:00:00",
        )

        text = engine.generate_report_text(report)

        # 检查标题
        assert "# 对账报告" in text
        assert "**生成时间**: 2026-06-17 10:00:00" in text

        # 检查汇总统计
        assert "## 汇总统计" in text
        assert "| 总记录数 | 4 |" in text
        assert "| 匹配 | 1 |" in text
        assert "| 差异 | 1 |" in text
        assert "| 匹配率 | 25.0% |" in text

        # 检查差异记录
        assert "## 差异记录" in text
        assert "### DOC-002" in text
        assert "金额" in text
        assert "1000.00" in text
        assert "999.00" in text

        # 检查缺失记录
        assert "## 台账多出（页面缺失）" in text
        assert "DOC-003" in text
        assert "## 页面多出（台账缺失）" in text
        assert "DOC-004" in text

    def test_all_matched_report(self, engine):
        """全部匹配时不应有差异记录和缺失记录章节。"""
        details = [
            ReconciliationResult(
                record_id="DOC-001", is_matched=True,
                field_differences={}, status="matched",
            ),
        ]

        report = ReconciliationReport(
            total_records=1, matched_count=1, mismatched_count=0,
            missing_in_ledger=0, missing_in_page=0, match_rate=100.0,
            details=details, generated_at="2026-06-17 10:00:00",
        )

        text = engine.generate_report_text(report)

        assert "## 差异记录" not in text
        assert "## 台账多出" not in text
        assert "## 页面多出" not in text
