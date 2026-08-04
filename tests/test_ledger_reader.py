"""
测试 ledger_reader.py - 统一台账读取器

运行: python -m pytest tests/test_ledger_reader.py -v
"""

import sys
from pathlib import Path

# 添加项目根目录到路径
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from ledger_reader import LedgerReader, PaymentRecord, COLUMN_MAP, FIELD_CN
from config import PAYMENT_ACCOUNT_DIR

# 数据文件存在性检查（全流程清空后可能缺失）
_TRAVEL_FILE = PAYMENT_ACCOUNT_DIR / "付款池台账_差旅费报销单_2026上半年.xlsx"
_ENTERTAIN_FILE = PAYMENT_ACCOUNT_DIR / "付款池台账_招待费报销单_2026上半年.xlsx"
_CONTRACT_FILES = list(PAYMENT_ACCOUNT_DIR.glob("付款台账_合同及付款单_*.xlsx"))
_HAS_TRAVEL = _TRAVEL_FILE.exists()
_HAS_ENTERTAIN = _ENTERTAIN_FILE.exists()
_HAS_CONTRACT = len(_CONTRACT_FILES) > 0
_HAS_ALL = _HAS_TRAVEL and _HAS_ENTERTAIN and _HAS_CONTRACT

skip_no_data = pytest.mark.skipif(not _HAS_ALL, reason="台账数据文件缺失（需运行 FSSC 或手动放置）")


@pytest.mark.skipif(not _HAS_ALL, reason="台账数据文件缺失（需运行 FSSC 或手动放置）")
class TestLedgerReader:
    """台账读取器测试"""

    @pytest.fixture
    def reader(self):
        return LedgerReader()

    # ── 差旅费台账 ──

    def test_read_travel(self, reader):
        """读取差旅费台账：应有37条记录"""
        records = reader.read_travel()
        assert len(records) == 37, f"期望37条差旅费记录，实际{len(records)}条"

        # 验证第一条记录
        r = records[0]
        assert isinstance(r, PaymentRecord)
        assert r.source_type == "差旅报销单"
        assert r.amount > 0
        assert r.payment_no
        assert r.payee_name
        assert r.actual_payment_date

    def test_travel_bank_distribution(self, reader):
        """差旅费台账银行分布"""
        records = reader.read_travel()
        from collections import Counter
        bank_dist = Counter(r.bank_type for r in records)
        # 差旅费应该有BOC和平安银行的记录
        assert bank_dist["BOC"] > 0 or bank_dist["PingAn5600"] > 0 or bank_dist["PingAn8158"] > 0

    def test_travel_amount_range(self, reader):
        """差旅费台账金额合理范围"""
        records = reader.read_travel()
        for r in records:
            assert r.amount > 0, f"金额应为正数: {r.payment_no} = {r.amount}"
            assert r.amount < 100000, f"单笔差旅费不应超过10万: {r.payment_no} = {r.amount}"

    # ── 招待费台账 ──

    def test_read_entertain(self, reader):
        """读取招待费台账：应有17条记录"""
        records = reader.read_entertain()
        assert len(records) == 17, f"期望17条招待费记录，实际{len(records)}条"

        for r in records:
            assert r.source_type == "业务招待报销单"

    # ── 合同付款台账 ──

    def test_read_contract(self, reader):
        """读取合同付款台账：应有144条记录"""
        records = reader.read_contract()
        assert len(records) == 144, f"期望144条合同付款记录，实际{len(records)}条"

        # 验证业务来源分布
        from collections import Counter
        source_dist = Counter(r.source_type for r in records)
        assert source_dist.get("合同付款单", 0) == 61
        assert source_dist.get("付款单", 0) == 58
        assert source_dist.get("合同分摊付款单", 0) == 25

    def test_contract_has_company_payees(self, reader):
        """合同付款台账应有公司名收款人"""
        records = reader.read_contract()
        company_payees = [r for r in records if "公司" in r.payee_name or "有限" in r.payee_name]
        assert len(company_payees) > 0, "合同付款台账应有公司名收款人"

    # ── 全量读取 ──

    def test_read_all(self, reader):
        """全量读取：应有198条记录"""
        records = reader.read_all()
        assert len(records) == 198, f"期望198条记录，实际{len(records)}条"

    def test_read_all_no_duplicates(self, reader):
        """全量读取：付款编号应无重复"""
        records = reader.read_all()
        payment_nos = [r.payment_no for r in records]
        assert len(payment_nos) == len(set(payment_nos)), "存在重复的付款编号"

    def test_read_all_valid_fields(self, reader):
        """全量读取：关键字段不应为空"""
        records = reader.read_all()
        for r in records:
            assert r.payment_no, f"付款编号不应为空"
            assert r.amount > 0, f"金额应>0: {r.payment_no}"
            assert r.source_type, f"业务来源不应为空: {r.payment_no}"

    # ── 按来源筛选 ──

    def test_read_specific_sources(self, reader):
        """按来源筛选读取"""
        records = reader.read_all(sources=["travel"])
        assert all(r.source_type == "差旅报销单" for r in records)
        assert len(records) == 37

        records = reader.read_all(sources=["entertain"])
        assert all(r.source_type == "业务招待报销单" for r in records)
        assert len(records) == 17

    # ── DataFrame 转换 ──

    def test_to_dataframe(self, reader):
        """转为 DataFrame"""
        records = reader.read_all(sources=["travel"])
        df = reader.to_dataframe(records)
        assert len(df) == 37
        assert "amount" in df.columns
        assert "payee_name" in df.columns

    # ── PayeeOrg 属性 ──

    def test_payee_org_property(self, reader):
        """收款人单位属性应等于收款人"""
        records = reader.read_all(sources=["travel", "entertain"])
        for r in records:
            assert r.payee_org == r.payee_name

    # ── 摘要打印 ──

    def test_print_summary(self, reader):
        """摘要打印不应报错"""
        records = reader.read_all(sources=["travel"])
        reader.print_summary(records)  # 不应抛异常

    # ── 常量映射 ──

    def test_column_map_consistency(self):
        """每个标准字段名在反向映射中都有对应的中文列名"""
        for cn, en in COLUMN_MAP.items():
            # 多对一时（别名），只检查标准字段在 FIELD_CN 中存在即可
            assert en in FIELD_CN, f"标准字段 {en} 在 FIELD_CN 中不存在"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
