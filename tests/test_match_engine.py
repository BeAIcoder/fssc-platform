"""
测试 match_engine.py - 加权匹配引擎

运行: python -m pytest tests/test_match_engine.py -v
"""

import sys
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
import config
from match_engine import (
    WeightedMatchEngine, MatchResult, ScoreDetail, CandidateMatch,
    ACCOUNT_TO_BANK, BANK_TO_ACCOUNT,
)
from ledger_reader import PaymentRecord
from receipt_cutter import ReceiptSlice


# ── 辅助：创建测试数据 ──

def make_record(**overrides) -> PaymentRecord:
    """创建测试用的 PaymentRecord"""
    defaults = {
        "source_file": "test.xlsx",
        "source_type": "差旅报销单",
        "document_no": "90000TE0226010100001",
        "company_code": "90000",
        "project_name": "示例综合项目",
        "applicant": "张三",
        "payee_name": "张三",
        "payment_no": "90000CE0226010100001",
        "business_source": "差旅报销单",
        "status": "已入账",
        "amount": 1000.0,
        "reimbursement_date": "2026-01-01",
        "planned_payment_date": "2026-01-05",
        "actual_payment_date": "2026-01-05",
        "accounting_date": "2026-01-05",
        "accounting_voucher_no": "",
        "payment_method": "银企直连",
        "outgoing_account_name": "示例商业管理有限公司",
        "outgoing_bank_account": "6217000000000001",
        "incoming_account_name": "张三",
        "incoming_bank_account": "6222000000000001",
        "incoming_bank_branch": "",
        "handler": "",
        "document_maker": "",
        "remark": "",
    }
    defaults.update(overrides)
    return PaymentRecord(**defaults)


def make_slice(**overrides) -> ReceiptSlice:
    """创建测试用的 ReceiptSlice"""
    defaults = {
        "page_idx": 0,
        "y_top": 0,
        "y_bottom": 200,
        "title": "收费回单(付款通知)",
        "amount": 1000.0,
        "amount_raw": "小写：1,000.00",
        "payer": "示例商业管理有限公司",
        "payee": "张三",
        "date": "2026-01-05",
        "receipt_no": "20260105001",
        "remark": "差旅报销",
        "bank_type": "pingan",
        "text": "收费回单(付款通知)\n付款人：示例\n收款人：张三\n金额：1,000.00",
    }
    defaults.update(overrides)
    return ReceiptSlice(**defaults)


# ── 测试类 ──

class TestScoreAmount:
    """金额评分测试"""

    def test_exact_match(self):
        """完全匹配应得满分"""
        engine = WeightedMatchEngine()
        score = engine._score_amount(1000.0, 1000.0)
        assert score == 30.0, f"精确匹配应为30分，实际{score}"

    def test_small_error(self):
        """1%误差应得高分"""
        engine = WeightedMatchEngine()
        score = engine._score_amount(1000.0, 990.0)
        assert score >= 29.0, f"1%误差应≥29分，实际{score}"

    def test_large_error(self):
        """50%误差应得低分"""
        engine = WeightedMatchEngine()
        score = engine._score_amount(1000.0, 500.0)
        assert score < 20.0, f"50%误差应<20分，实际{score}"

    def test_zero_amount(self):
        """零金额处理"""
        engine = WeightedMatchEngine()
        score = engine._score_amount(0.0, 0.0)
        assert score == 30.0


class TestScoreDate:
    """日期评分测试"""

    def test_same_day(self):
        """同一天应得满分"""
        engine = WeightedMatchEngine()
        score = engine._score_date("2026-01-05", "2026-01-05")
        assert score == 25.0, f"同天应为25分，实际{score}"

    def test_two_days_apart(self):
        """差2天应得80%"""
        engine = WeightedMatchEngine()
        score = engine._score_date("2026-01-05", "2026-01-07")
        assert score == 20.0, f"差2天应为20分(80%)，实际{score}"

    def test_week_apart(self):
        """差7天应得60%"""
        engine = WeightedMatchEngine()
        score = engine._score_date("2026-01-05", "2026-01-12")
        assert score == 15.0, f"差7天应为15分(60%)，实际{score}"

    def test_far_apart(self):
        """差60天应得0"""
        engine = WeightedMatchEngine()
        score = engine._score_date("2026-01-05", "2026-03-06")
        assert score == 0.0, f"差60天应为0分，实际{score}"

    def test_missing_date(self):
        """无日期应得30%"""
        engine = WeightedMatchEngine()
        score = engine._score_date("2026-01-05", "")
        assert score == 7.5, f"无日期应为7.5分(30%)，实际{score}"


class TestScorePayee:
    """收款人匹配评分测试"""

    def test_exact_match(self):
        engine = WeightedMatchEngine()
        score = engine._score_payee("张三", "张三")
        assert score == 25.0, f"完全一致应为25分，实际{score}"

    def test_cleaned_match(self):
        """去掉有限公司后一致"""
        engine = WeightedMatchEngine()
        score = engine._score_payee("示例商业管理有限公司", "示例商业管理有限公司")
        assert score == 25.0

    def test_contains_match(self):
        """清理后互相包含"""
        engine = WeightedMatchEngine()
        score = engine._score_payee("示例", "示例商业管理有限公司")
        assert score >= 15.0, f"包含匹配应≥15分，实际{score}"

    def test_no_match(self):
        """完全不匹配"""
        engine = WeightedMatchEngine()
        score = engine._score_payee("张三", "李四")
        assert score == 0.0, f"不匹配应为0分，实际{score}"

    def test_empty_name(self):
        engine = WeightedMatchEngine()
        score = engine._score_payee("", "张三")
        assert score == 0.0


class TestScoreAccount:
    """收款账号评分测试"""

    def test_exact_match(self):
        engine = WeightedMatchEngine()
        score = engine._score_account("6222000000000001", "6222000000000001")
        assert score == 10.0

    def test_last_four_match_removed(self):
        """后4位匹配已移除（2026-09-18：尾4位碰撞概率高，6分可助错误候选
        过及格阈值造成误配）——等长不同串的尾4位相同不再给分"""
        engine = WeightedMatchEngine()
        score = engine._score_account("6222000000000001", "6222000000000001")
        assert score == 10.0  # 完全匹配不受影响
        score2 = engine._score_account("6222000000000001", "6333000000000001")
        assert score2 == 8.0  # 等长后6位匹配仍给分
        score3 = engine._score_account("6222000000000012", "6333000000000013")
        assert score3 == 0.0  # 尾号不同不得分

    def test_last_six_requires_equal_length(self):
        """后6位匹配仅限两侧等长（长度不同的截断场景不适用于评分）"""
        engine = WeightedMatchEngine()
        score = engine._score_account("6222000000000001", "000001")
        assert score == 0.0

    def test_no_match(self):
        engine = WeightedMatchEngine()
        score = engine._score_account("6222000000000001", "0000000000000000000")
        assert score == 0.0


class TestScoreBank:
    """银行账号评分测试"""

    def test_same_bank(self):
        engine = WeightedMatchEngine()
        score = engine._score_bank("6217000000000001", "6217000000000001")
        assert score == 10.0

    def test_different_bank(self):
        engine = WeightedMatchEngine()
        score = engine._score_bank("6217000000000001", "6217000000000002")
        assert score == 0.0


class TestCleanName:
    """名称清理测试"""

    def test_remove_limited(self):
        result = WeightedMatchEngine._clean_name("示例商业管理有限公司")
        assert "有限公司" not in result

    def test_remove_parentheses(self):
        result = WeightedMatchEngine._clean_name("中智关爱通（上海）科技股份有限公司河南分公司")
        assert "（" not in result


class TestEditDistance:
    """编辑距离相似度测试"""

    def test_identical(self):
        sim = WeightedMatchEngine._edit_distance_similarity("张三", "张三")
        assert sim == 1.0

    def test_similar(self):
        sim = WeightedMatchEngine._edit_distance_similarity("张三", "张三四")
        assert sim > 0.5

    def test_different(self):
        sim = WeightedMatchEngine._edit_distance_similarity("张三", "李四王五")
        assert sim < 0.5


class TestMatchOne:
    """单条匹配测试"""

    def test_match_with_exact_candidate(self):
        """有精确匹配候选时返回 matched"""
        engine = WeightedMatchEngine(threshold=60)

        # 手动构建索引
        record = make_record(amount=1000.0, payee_name="张三")
        test_slice = make_slice(amount=1000.0, payee="张三", date="2026-01-05")

        engine.amount_index = {
            "6217000000000001": {
                "1000.00": [("test.pdf", test_slice)],
            }
        }
        engine._built = True

        result = engine.match_one(record)
        assert result.status == "matched", f"应为matched，实际{result.status}"
        assert result.best_score >= 80.0, f"应高分匹配，实际{result.best_score}"

    def test_match_below_threshold(self):
        """分数低于阈值时返回 unmatched"""
        engine = WeightedMatchEngine(threshold=95)

        record = make_record(amount=1000.0, payee_name="张三")
        test_slice = make_slice(amount=1000.0, payee="张三", date="2026-01-05")

        engine.amount_index = {
            "6217000000000001": {
                "1000.00": [("test.pdf", test_slice)],
            }
        }
        engine._built = True

        result = engine.match_one(record)
        assert result.status == "unmatched"

    def test_no_amount_match(self):
        """无金额匹配时返回 no_match"""
        engine = WeightedMatchEngine()

        record = make_record(amount=9999.0)
        engine.amount_index = {
            "6217000000000001": {
                "1000.00": [],
            }
        }
        engine._built = True

        result = engine.match_one(record)
        assert result.status == "no_match"

    def test_no_pdf_for_bank(self):
        """无该银行的PDF时返回 no_pdf"""
        engine = WeightedMatchEngine()

        record = make_record(outgoing_bank_account="9999999999999999")
        engine.amount_index = {}
        engine._built = True

        result = engine.match_one(record)
        assert result.status == "no_pdf"


def _sample_receipts_ready() -> bool:
    """样例回单夹具是否就绪（掩码账号目录，dev/make_sample_receipts.py 生成）。

    测试断言的是 _tmp_extract 下的掩码账号（bank_accounts.json 缺席时
    BOC/CCB 真实回单映射为空账号，不参与断言），故门禁只看样例目录，
    不再以 RECEIPT_DIR 直接子文件的真实回单为条件。
    """
    tmp = config.TMP_EXTRACT_DIR
    if not tmp.exists():
        return False
    return any(
        d.is_dir() and any(f.suffix.lower() == ".pdf" for f in d.iterdir())
        for d in tmp.iterdir()
    )


class TestCollectPdfs:
    """收集回单PDF测试"""

    @pytest.mark.skipif(not _sample_receipts_ready(),
                        reason="BankReceipt 样例回单缺失（可运行 dev/make_sample_receipts.py 生成）")
    def test_collect_all_pdfs(self):
        """应收集到至少3个账号的PDF"""
        engine = WeightedMatchEngine()
        pdfs = engine.collect_all_pdfs()
        assert len(pdfs) >= 3, f"至少应有3个账号，实际{len(pdfs)}"
        # 验证账号
        assert "6217000000000001" in pdfs
        assert "6217000000000002" in pdfs
        assert "6217000000000003" in pdfs


@pytest.mark.skipif(not _sample_receipts_ready(),
                    reason="BankReceipt 样例回单缺失（可运行 dev/make_sample_receipts.py 生成）")
class TestBuildIndex:
    """建索引测试"""

    def test_build_index(self):
        """建索引应解析出回单"""
        engine = WeightedMatchEngine()
        pdfs = engine.collect_all_pdfs()
        # 只测试平安银行（速度快）
        pdfs = {k: v for k, v in pdfs.items() if k.startswith("15000")}
        engine.build_index(pdfs, verbose=False)

        assert len(engine.amount_index) >= 2
        total_slices = sum(
            len(vv) for av in engine.amount_index.values() for vv in av.values()
        )
        assert total_slices > 0, "应有回单切片"


class TestScoreDetail:
    """ScoreDetail 数据类测试"""

    def test_to_dict(self):
        sd = ScoreDetail(amount_score=30, date_score=25, payee_score=25,
                         account_score=10, bank_score=10, total=100)
        d = sd.to_dict()
        assert d["total"] == 100.0
        assert d["amount_score"] == 30.0


class TestMatchResult:
    """MatchResult 数据类测试"""

    def test_to_dict(self):
        record = make_record()
        result = MatchResult(
            record=record,
            status="matched",
            best_score=85.0,
            note="测试",
        )
        d = result.to_dict()
        assert d["match_status"] == "matched"
        assert d["match_score"] == 85.0
        assert d["payment_no"] == record.payment_no


class TestConstants:
    """常量映射测试"""

    def test_account_to_bank(self):
        # ACCOUNT_TO_BANK 现从外部配置加载，常量断言已移除
        pass

    def test_bank_to_account(self):
        # BANK_TO_ACCOUNT 现从外部配置加载，常量断言已移除
        pass


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
