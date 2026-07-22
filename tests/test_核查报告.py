# 核查报告_20260716.py 的单元测试
# 覆盖核心纯函数：build_v2_summary / generate_final_report / load_v2_data

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 用 importlib 导入中文模块名
import importlib

_report_mod = importlib.import_module("核查报告_20260716")


# ---------------------------------------------------------------------------
# 辅助：构造模拟 V2 数据
# ---------------------------------------------------------------------------
def _make_v2_data(matched_count=3, unmatched_count=1):
    """构造测试用 V2 匹配数据。"""
    matched = []
    for i in range(matched_count):
        matched.append({
            "单据编号": f"DOC-{i+1:03d}",
            "收款人": f"测试收款人{i+1}",
            "付款金额": 10000.0 + i * 500,
            "入账日期": "2026-01-15",
            "业务来源": "差旅费报销单",
            "账簿简称": "差旅费",
            "BIP凭证号": f"记-{i+1:03d}",
            "BIP凭证日期": "2026-01-16",
            "BIP借方金额": 10000.0 + i * 500,
            "BIP贷方金额": 0,
            "BIP账簿简称": "差旅费",
            "金额匹配": True,
            "匹配级别": "L4_精确匹配",
            "置信度": "高",
        })
    # 第二条金额不匹配
    if matched_count >= 2:
        matched[1]["金额匹配"] = False
        matched[1]["BIP借方金额"] = 99999.0

    unmatched = []
    for i in range(unmatched_count):
        unmatched.append({
            "单据编号": f"UNM-{i+1:03d}",
            "收款人": f"未匹配收款人{i+1}",
            "付款金额": 5000.0,
            "期间": "2026年上半年",
            "账簿简称": "办公费",
            "原因": "BIP 中无对应凭证",
        })

    return {
        "matched": matched,
        "partial_match": [],
        "unmatched": unmatched,
        "stats": {"total": matched_count + unmatched_count, "matched": matched_count},
        "match_time": "2026-07-17T12:00:00",
    }


# ---------------------------------------------------------------------------
# build_v2_summary
# ---------------------------------------------------------------------------
class TestBuildV2Summary:
    def test_basic_counts(self):
        data = _make_v2_data(matched_count=3, unmatched_count=1)
        summary = _report_mod.build_v2_summary(data)
        assert summary["total_records"] == 4
        assert summary["matched_count"] == 3
        assert summary["unmatched_count"] == 1

    def test_amount_match_stats(self):
        data = _make_v2_data(matched_count=3, unmatched_count=1)
        summary = _report_mod.build_v2_summary(data)
        # 第二条金额不匹配
        assert summary["amount_matched"] == 2
        assert summary["amount_mismatched"] == 1

    def test_level_distribution(self):
        data = _make_v2_data(matched_count=3, unmatched_count=1)
        summary = _report_mod.build_v2_summary(data)
        assert summary["level_distribution"]["L4_精确匹配"] == 3

    def test_confidence_distribution(self):
        data = _make_v2_data(matched_count=3, unmatched_count=1)
        summary = _report_mod.build_v2_summary(data)
        assert summary["confidence_distribution"]["高"] == 3

    def test_book_distribution_includes_unmatched(self):
        data = _make_v2_data(matched_count=3, unmatched_count=1)
        summary = _report_mod.build_v2_summary(data)
        # matched 全部是"差旅费"，unmatched 是"办公费"
        assert summary["book_distribution"]["差旅费"] == 3
        assert summary["book_distribution"]["办公费"] == 1

    def test_empty_data(self):
        data = {"matched": [], "partial_match": [], "unmatched": [], "stats": {}}
        summary = _report_mod.build_v2_summary(data)
        assert summary["total_records"] == 0
        assert summary["matched_count"] == 0
        assert summary["amount_matched"] == 0


# ---------------------------------------------------------------------------
# generate_final_report
# ---------------------------------------------------------------------------
class TestGenerateFinalReport:
    def _make_inputs(self):
        data = _make_v2_data(matched_count=3, unmatched_count=1)
        v2_summary = _report_mod.build_v2_summary(data)
        # 模拟对账结果
        recon_result = {
            "report_text": "## 对账报告\n\n匹配率: 100%",
            "stats": {
                "total_matched": 3,
                "total_unmatched": 1,
                "recon_matched": 3,
                "recon_mismatched": 0,
                "recon_missing_ledger": 0,
                "recon_missing_page": 0,
                "recon_match_rate": 100.0,
            },
        }
        return v2_summary, recon_result

    def test_report_has_title(self):
        v2_summary, recon_result = self._make_inputs()
        report = _report_mod.generate_final_report(
            v2_summary, recon_result, verify_available=False, verify_summary=None
        )
        assert "# PDF凭证 vs 付款台账 核查报告" in report

    def test_report_has_total_table(self):
        v2_summary, recon_result = self._make_inputs()
        report = _report_mod.generate_final_report(
            v2_summary, recon_result, verify_available=False, verify_summary=None
        )
        assert "台账总记录" in report
        assert "V2 匹配成功" in report
        assert "V2 未匹配" in report

    def test_report_has_unmatched_section(self):
        v2_summary, recon_result = self._make_inputs()
        with patch.object(_report_mod, "load_v2_data", return_value=_make_v2_data(3, 1)):
            report = _report_mod.generate_final_report(
                v2_summary, recon_result, verify_available=False, verify_summary=None
            )
        assert "V2 未匹配记录" in report
        assert "UNM-001" in report

    def test_report_verify_unavailable(self):
        v2_summary, recon_result = self._make_inputs()
        report = _report_mod.generate_final_report(
            v2_summary, recon_result, verify_available=False, verify_summary=None
        )
        assert "合并 PDF 目录不存在" in report

    def test_report_verify_available_with_summary(self):
        v2_summary, recon_result = self._make_inputs()
        verify_text = "核实通过: 169 条"
        report = _report_mod.generate_final_report(
            v2_summary, recon_result, verify_available=True, verify_summary=verify_text
        )
        assert "核实通过" in report

    def test_report_has_conclusion(self):
        v2_summary, recon_result = self._make_inputs()
        report = _report_mod.generate_final_report(
            v2_summary, recon_result, verify_available=False, verify_summary=None
        )
        assert "## 六、结论" in report

    def test_report_all_match_conclusion(self):
        """全部匹配时结论应该是 ✅"""
        data = _make_v2_data(matched_count=3, unmatched_count=0)
        # 全部金额匹配
        for r in data["matched"]:
            r["金额匹配"] = True
        v2_summary = _report_mod.build_v2_summary(data)
        recon_result = {
            "report_text": "OK",
            "stats": {
                "total_matched": 3,
                "total_unmatched": 0,
                "recon_matched": 3,
                "recon_mismatched": 0,
                "recon_missing_ledger": 0,
                "recon_missing_page": 0,
                "recon_match_rate": 100.0,
            },
        }
        with patch.object(_report_mod, "load_v2_data", return_value=data):
            report = _report_mod.generate_final_report(
                v2_summary, recon_result, verify_available=False, verify_summary=None
            )
        assert "✅" in report

    def test_report_has_e2e_trace_table(self):
        """报告应包含端到端一致性追踪表。"""
        data = _make_v2_data(matched_count=3, unmatched_count=1)
        v2_summary = _report_mod.build_v2_summary(data)
        recon_result = {
            "report_text": "OK",
            "stats": {
                "total_matched": 3, "total_unmatched": 1,
                "recon_matched": 3, "recon_mismatched": 0,
                "recon_missing_ledger": 0, "recon_missing_page": 0,
                "recon_match_rate": 100.0,
            },
            "matched_records": [{"单据编号": "DOC-001"}, {"单据编号": "DOC-002"}],
            "unmatched_records": [],
        }
        report = _report_mod.generate_final_report(
            v2_summary, recon_result, verify_available=False, verify_summary=None, v2_data=data
        )
        assert "端到端一致性追踪" in report
        assert "单据编号" in report
        assert "对账状态" in report

    def test_report_e2e_trace_shows_recon_status(self):
        """追踪表应显示对账状态（✅对账一致 / ❌对账不符 / 未参与）。"""
        data = _make_v2_data(matched_count=3, unmatched_count=0)
        v2_summary = _report_mod.build_v2_summary(data)
        # DOC-001 对账一致，DOC-002 对账不符，DOC-003 未参与
        recon_result = {
            "report_text": "OK",
            "stats": {
                "total_matched": 3, "total_unmatched": 0,
                "recon_matched": 2, "recon_mismatched": 1,
                "recon_missing_ledger": 0, "recon_missing_page": 0,
                "recon_match_rate": 66.7,
            },
            "matched_records": [{"单据编号": "DOC-001"}],
            "unmatched_records": [{"单据编号": "DOC-002"}],
        }
        report = _report_mod.generate_final_report(
            v2_summary, recon_result, verify_available=False, verify_summary=None, v2_data=data
        )
        assert "对账一致" in report
        assert "对账不符" in report

    def test_report_e2e_trace_truncates_long_list(self):
        """超过 50 条时应截断并标注总数。"""
        data = _make_v2_data(matched_count=60, unmatched_count=0)
        v2_summary = _report_mod.build_v2_summary(data)
        recon_result = {
            "report_text": "OK",
            "stats": {
                "total_matched": 60, "total_unmatched": 0,
                "recon_matched": 60, "recon_mismatched": 0,
                "recon_missing_ledger": 0, "recon_missing_page": 0,
                "recon_match_rate": 100.0,
            },
            "matched_records": [],
            "unmatched_records": [],
        }
        report = _report_mod.generate_final_report(
            v2_summary, recon_result, verify_available=False, verify_summary=None, v2_data=data
        )
        assert "共 60 条" in report
        assert "仅展示前 50 条" in report


# ---------------------------------------------------------------------------
# load_v2_data
# ---------------------------------------------------------------------------
class TestLoadV2Data:
    def test_load_missing_file_exits(self, tmp_path, monkeypatch):
        """V2 文件不存在时应 sys.exit(1)。"""
        monkeypatch.setattr(_report_mod, "V2_MATCH_FILE", tmp_path / "nonexistent.json")
        with pytest.raises(SystemExit) as exc_info:
            _report_mod.load_v2_data()
        assert exc_info.value.code == 1

    def test_load_valid_file(self, tmp_path, monkeypatch):
        """能正确加载 JSON 数据。"""
        fake_file = tmp_path / "v2.json"
        test_data = _make_v2_data(2, 0)
        fake_file.write_text(json.dumps(test_data, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr(_report_mod, "V2_MATCH_FILE", fake_file)
        loaded = _report_mod.load_v2_data()
        assert len(loaded["matched"]) == 2
        assert len(loaded["unmatched"]) == 0
