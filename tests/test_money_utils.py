"""money_utils（Decimal 金额工具）单元测试。"""
from decimal import Decimal

import pytest

from money_utils import money_close, money_diff, money_eq, round_money, to_money


class TestToMoney:
    def test_int_float_str(self):
        assert to_money(100) == Decimal("100")
        assert to_money(0.1) == Decimal("0.1")  # float 经 str 化，无二进制尾数
        assert to_money("1234.56") == Decimal("1234.56")

    def test_thousands_and_currency(self):
        assert to_money("1,234,567.89") == Decimal("1234567.89")
        assert to_money("￥100.00") == Decimal("100.00")
        assert to_money("¥99.9") == Decimal("99.9")

    def test_invalid_raises(self):
        with pytest.raises(ValueError):
            to_money("abc")
        with pytest.raises(ValueError):
            to_money(None)
        with pytest.raises(ValueError):
            to_money("")


class TestRoundMoney:
    def test_half_up(self):
        # 财务口径 ROUND_HALF_UP：0.005 → 0.01（非银行家舍入）
        assert round_money("0.005") == Decimal("0.01")
        assert round_money("1.005") == Decimal("1.01")
        assert round_money("2.675") == Decimal("2.68")

    def test_places(self):
        assert round_money("1.23456", 4) == Decimal("1.2346")


class TestCompare:
    def test_money_diff(self):
        assert money_diff("100.00", "99.99") == Decimal("0.01")

    def test_money_close_default_tolerance(self):
        assert money_close("100.00", "100.001")  # 差 0.001 ≤ 0.01
        assert not money_close("100.00", "100.02")  # 差 0.02 > 0.01

    def test_money_close_custom_tolerance(self):
        assert money_close("100", "100.5", tolerance="1.0")
        assert not money_close("100", "101.5", tolerance="1.0")

    def test_money_eq(self):
        assert money_eq("100.00", "100")
        assert not money_eq("100.00", "100.01")

    def test_no_float_error_accumulation(self):
        # 经典 float 陷阱：0.1+0.2 != 0.3；Decimal 下必须相等
        assert to_money(0.1) + to_money(0.2) == to_money(0.3)
