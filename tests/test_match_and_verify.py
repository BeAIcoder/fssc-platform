# match_and_verify 单元测试 — 聚焦 AutoVerifier + VerificationResult 纯函数

import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from match_and_verify import AutoVerifier, VerificationResult


class TestAutoVerifierInit:
    """测试 AutoVerifier 初始化"""

    def test_default_tolerance(self):
        v = AutoVerifier()
        assert v.amount_tolerance == 0.005
        assert v.date_max_gap == 7

    def test_strict_mode(self):
        v = AutoVerifier(strict=True)
        assert v.amount_tolerance == 0.001
        assert v.date_max_gap == 3

    def test_custom_params(self):
        v = AutoVerifier(amount_tolerance=0.02, date_max_gap=14)
        assert v.amount_tolerance == 0.02
        assert v.date_max_gap == 14

    def test_strict_overrides_custom(self):
        v = AutoVerifier(amount_tolerance=0.02, strict=True)
        assert v.amount_tolerance == 0.001  # strict 覆盖


class TestAutoVerifierParseDate:
    """测试 AutoVerifier._parse_date"""

    def test_dash_format(self):
        result = AutoVerifier._parse_date("2026-01-15")
        assert result == datetime(2026, 1, 15)

    def test_slash_format(self):
        result = AutoVerifier._parse_date("2026/01/15")
        assert result == datetime(2026, 1, 15)

    def test_dot_format(self):
        result = AutoVerifier._parse_date("2026.01.15")
        assert result == datetime(2026, 1, 15)

    def test_chinese_format(self):
        result = AutoVerifier._parse_date("2026年01月15日")
        assert result == datetime(2026, 1, 15)

    def test_invalid_format_returns_none(self):
        result = AutoVerifier._parse_date("invalid-date")
        assert result is None

    def test_empty_string_returns_none(self):
        result = AutoVerifier._parse_date("")
        assert result is None


class TestAutoVerifierTaxKeywords:
    """测试税务关键词常量"""

    def test_tax_keywords_exist(self):
        assert "国税局" in AutoVerifier.TAX_KEYWORDS
        assert "税务局" in AutoVerifier.TAX_KEYWORDS

    def test_tax_keywords_is_tuple(self):
        assert isinstance(AutoVerifier.TAX_KEYWORDS, tuple)


class TestVerificationResultToDict:
    """测试 VerificationResult.to_dict"""

    def test_to_dict_returns_dict(self):
        mock_match = MagicMock()
        mock_match.to_dict.return_value = {"document_no": "DOC001", "status": "matched"}

        vr = VerificationResult(
            record=MagicMock(),
            match_result=mock_match,
            verified=True,
            amount_ok=True,
            payee_ok=False,
            date_ok=True,
            details="金额匹配 | 收款人不匹配",
        )

        d = vr.to_dict()
        assert d["document_no"] == "DOC001"
        assert d["verified"] is True
        assert d["amount_ok"] is True
        assert d["payee_ok"] is False
        assert d["date_ok"] is True
        assert d["verify_details"] == "金额匹配 | 收款人不匹配"

    def test_to_dict_default_values(self):
        mock_match = MagicMock()
        mock_match.to_dict.return_value = {}

        vr = VerificationResult(
            record=MagicMock(),
            match_result=mock_match,
        )

        d = vr.to_dict()
        assert d["verified"] is False
        assert d["amount_ok"] is False
        assert d["payee_ok"] is False
        assert d["date_ok"] is False
        assert d["verify_details"] == ""
