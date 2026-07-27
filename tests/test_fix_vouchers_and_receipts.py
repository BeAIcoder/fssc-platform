# fix_vouchers_and_receipts 单元测试

import json
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


class TestBuildBipIndex:
    """测试 build_bip_index"""

    def test_empty_when_file_missing(self):
        """文件不存在时返回空字典"""
        import fix_vouchers_and_receipts as fvr
        with patch.object(fvr, "BIP_MATCH_JSON", Path("/nonexistent/file.json")):
            assert fvr.build_bip_index() == {}

    def test_matched_items(self, tmp_path):
        """matched 列表中的记录应正确索引"""
        import fix_vouchers_and_receipts as fvr
        json_file = tmp_path / "bip_match.json"
        json_file.write_text(json.dumps({
            "matched": [
                {"单据编号": "DOC001", "账簿简称": "示例", "BIP期间": "2026-01", "BIP凭证号": "记-1001"},
                {"单据编号": "DOC002", "账簿简称": "金湾", "BIP期间": "2026-02", "BIP凭证号": "记-1002"},
            ],
            "partial_match": [],
            "unmatched": [],
        }), encoding="utf-8")
        with patch.object(fvr, "BIP_MATCH_JSON", json_file):
            idx = fvr.build_bip_index()
        assert "DOC001" in idx
        assert idx["DOC001"]["book"] == "示例"
        assert idx["DOC001"]["voucher_no"] == "记-1001"
        assert "DOC002" in idx

    def test_partial_match_items(self):
        """partial_match 列表也应被索引"""
        import fix_vouchers_and_receipts as fvr
        with patch.object(fvr, "BIP_MATCH_JSON", MagicMock(exists=lambda: True)):
            mock_data = {"matched": [], "partial_match": [
                {"单据编号": "DOC003", "账簿简称": "茶溪", "BIP凭证号": "记-1003"},
            ], "unmatched": []}
            with patch("builtins.open", MagicMock()):
                with patch("json.load", return_value=mock_data):
                    idx = fvr.build_bip_index()
        assert "DOC003" in idx
        assert idx["DOC003"]["book"] == "茶溪"

    def test_unmatched_with_voucher_no_in_reason(self):
        """unmatched 列表中从原因提取凭证号"""
        import fix_vouchers_and_receipts as fvr
        with patch.object(fvr, "BIP_MATCH_JSON", MagicMock(exists=lambda: True)):
            mock_data = {
                "matched": [], "partial_match": [],
                "unmatched": [
                    {"单据编号": "DOC004", "账簿简称": "金湾", "原因": "凭证号=记-9999 未匹配"},
                ],
            }
            with patch("builtins.open", MagicMock()):
                with patch("json.load", return_value=mock_data):
                    idx = fvr.build_bip_index()
        assert "DOC004" in idx
        assert idx["DOC004"]["voucher_no"] == "记-9999"

    def test_voucher_no_correction_override(self):
        """BIP凭证号_修正字段应覆盖 BIP凭证号"""
        import fix_vouchers_and_receipts as fvr
        with patch.object(fvr, "BIP_MATCH_JSON", MagicMock(exists=lambda: True)):
            mock_data = {
                "matched": [{
                    "单据编号": "DOC005", "账簿简称": "园洲",
                    "BIP凭证号": "记-1000", "BIP凭证号_修正": "记-1001",
                }],
                "partial_match": [], "unmatched": [],
            }
            with patch("builtins.open", MagicMock()):
                with patch("json.load", return_value=mock_data):
                    idx = fvr.build_bip_index()
        assert idx["DOC005"]["voucher_no"] == "记-1001"


class TestBuildReceiptIndex:
    """测试 build_receipt_index"""

    def test_empty_when_file_missing(self):
        """文件不存在时返回空字典"""
        import fix_vouchers_and_receipts as fvr
        with patch.object(fvr, "RECEIPT_MATCH_JSON", Path("/nonexistent/receipt.json")):
            assert fvr.build_receipt_index() == {}

    def test_index_from_list(self):
        """列表格式的回单匹配结果应正确索引"""
        import fix_vouchers_and_receipts as fvr
        with patch.object(fvr, "RECEIPT_MATCH_JSON", MagicMock(exists=lambda: True)):
            mock_data = [
                {"document_no": "DOC001", "bank_type": "CCB", "payment_no": "PAY001", "matched_amount": 10000},
                {"document_no": "DOC002", "bank_type": "BOC", "payment_no": "PAY002", "amount": 20000},
            ]
            with patch("builtins.open", MagicMock()):
                with patch("json.load", return_value=mock_data):
                    idx = fvr.build_receipt_index()
        assert "DOC001" in idx
        assert idx["DOC001"]["bank_type"] == "CCB"
        assert idx["DOC001"]["amount"] == 10000
        assert idx["DOC002"]["bank_type"] == "BOC"


class TestLoadLedger:
    """测试 load_ledger 委托"""

    def test_load_ledger_returns_dict(self):
        """load_ledger 应返回 dict（通过 build_doc_no_index）"""
        import fix_vouchers_and_receipts as fvr
        mock_records = [
            {"单据编号": "DOC001", "项目名称": "测试项目"},
            {"单据编号": "DOC002", "项目名称": "测试项目2"},
        ]
        with patch("fix_vouchers_and_receipts.load_ledger_records", return_value=mock_records):
            with patch("fix_vouchers_and_receipts.build_doc_no_index", side_effect=lambda r: {item["单据编号"]: item for item in r}):
                result = fvr.load_ledger()
        assert isinstance(result, dict)
        assert "DOC001" in result
        assert "DOC002" in result


class TestMergePdfs:
    """测试 merge_pdfs 领域专用合并"""

    def test_merge_returns_false_on_empty_source(self, tmp_path):
        """源文件不存在时返回 False"""
        import fix_vouchers_and_receipts as fvr
        result = fvr.merge_pdfs(
            source_pdf=tmp_path / "nonexistent.pdf",
            voucher_pdf=None,
            output_path=tmp_path / "out.pdf",
            bank_type="CCB",
            ledger_amount=0,
        )
        assert result is False
