"""bip_printer 包的测试（阶段 3 安全清理）。

覆盖提取到包里的数据模型、常量、工具函数。
"""
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bip_printer.models import VoucherRecord, BOOK_SHORT_MAP
from bip_printer.constants import VOUCHER_KEYWORDS, BILLCODE_SELECTORS, SEARCH_SELECTORS, PRINT_SELECTORS
from bip_printer.utils import extract_number, verify_pdf_content, load_matched_vouchers, log


# ---- VoucherRecord ----

def test_voucher_record_save_name_with_book():
    r = VoucherRecord(period="2026-01", voucher_no="记-5", book_short="金湾")
    assert r.save_name == "金湾_2026-01_记-5"


def test_voucher_record_save_name_without_book():
    r = VoucherRecord(period="2026-01", voucher_no="记-5")
    assert r.save_name == "2026-01_记-5"


def test_voucher_record_save_name_replaces_slash():
    r = VoucherRecord(period="2026/01", voucher_no="记-5", book_short="金湾")
    assert "/" not in r.save_name


def test_voucher_record_legacy_save_name():
    r = VoucherRecord(period="2026-01", voucher_no="记-5", book_short="金湾")
    assert r.legacy_save_name == "2026-01_记-5"


def test_voucher_record_defaults():
    r = VoucherRecord(period="2026-01", voucher_no="记-5")
    assert r.bill_no == ""
    assert r.payee == ""
    assert r.amount == 0.0
    assert r.entry_date == ""
    assert r.book_short == ""
    assert r.book_full == ""


# ---- BOOK_SHORT_MAP ----

def test_book_short_map_has_4_entries():
    assert len(BOOK_SHORT_MAP) == 4


def test_book_short_map_values():
    assert BOOK_SHORT_MAP["金湾广场项目"] == "金湾"
    assert BOOK_SHORT_MAP["茶溪商业街项目"] == "茶溪"


# ---- 常量 ----

def test_voucher_keywords_is_list():
    assert isinstance(VOUCHER_KEYWORDS, list)
    assert "凭证查询" in VOUCHER_KEYWORDS
    assert len(VOUCHER_KEYWORDS) > 5


def test_billcode_selectors_is_list():
    assert isinstance(BILLCODE_SELECTORS, list)
    assert any("billcode" in s for s in BILLCODE_SELECTORS)


def test_search_selectors_is_list():
    assert isinstance(SEARCH_SELECTORS, list)


def test_print_selectors_is_list():
    assert isinstance(PRINT_SELECTORS, list)
    assert any("AcPrintOp" in s for s in PRINT_SELECTORS)


# ---- extract_number ----

def test_extract_number_simple():
    assert extract_number("记-5") == "5"


def test_extract_number_no_dash():
    assert extract_number("记5") == "5"


def test_extract_number_multi():
    assert extract_number("记-123") == "123"


def test_extract_number_no_match():
    assert extract_number("abc") == "abc"


# ---- verify_pdf_content ----

def test_verify_pdf_content_file_not_found(tmp_path):
    result = verify_pdf_content(tmp_path / "no_such.pdf")
    assert result["valid"] is False
    assert "读取PDF失败" in result["error"]


def test_verify_pdf_content_mock_no_voucher(tmp_path):
    """mock fitz 返回无凭证内容的文本，应返回 has_voucher=False。"""
    fake_pdf = tmp_path / "fake.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4 fake")
    mock_doc = MagicMock()
    mock_doc.page_count = 1
    mock_page = MagicMock()
    mock_page.get_text.return_value = "这是普通文本，没有凭证内容"
    mock_doc.__getitem__ = lambda self, i: mock_page
    mock_doc.close = lambda: None
    with patch("bip_printer.utils.open_pdf", return_value=mock_doc):
        result = verify_pdf_content(fake_pdf)
    assert result["has_voucher"] is False
    assert result["valid"] is False


def test_verify_pdf_content_mock_with_voucher(tmp_path):
    """mock fitz 返回含凭证号+期间+账簿的文本，应验证通过。"""
    fake_pdf = tmp_path / "fake.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4 fake")
    mock_doc = MagicMock()
    mock_doc.page_count = 1
    mock_page = MagicMock()
    mock_page.get_text.return_value = (
        "记账凭证\n"
        "记5号凭证\n"
        "2026/01/08\n"
        "核算单位：金湾广场项目\n"
    )
    mock_doc.__getitem__ = lambda self, i: mock_page
    mock_doc.close = lambda: None
    with patch("bip_printer.utils.open_pdf", return_value=mock_doc):
        result = verify_pdf_content(
            fake_pdf,
            expected_period="2026-01",
            expected_voucher_no="记-5",
            expected_book_short="金湾",
        )
    assert result["has_voucher"] is True
    assert result["actual_voucher_no"] == "记-5"
    assert result["actual_period"] == "2026-01"
    assert result["actual_book_short"] == "金湾"
    assert result["valid"] is True


# ---- load_matched_vouchers ----

def test_load_matched_vouchers_file_not_found(tmp_path):
    import pytest
    with pytest.raises(FileNotFoundError):
        load_matched_vouchers(tmp_path / "no_such.json")


def test_load_matched_vouchers_dedup(tmp_path):
    """重复记录应被去重。"""
    data = {
        "matched": [
            {"BIP期间": "2026-01", "BIP凭证号": "记-5", "BIP账簿简称": "金湾", "单据编号": "A001"},
            {"BIP期间": "2026-01", "BIP凭证号": "记-5", "BIP账簿简称": "金湾", "单据编号": "A001"},  # 重复
            {"BIP期间": "2026-02", "BIP凭证号": "记-10", "BIP账簿简称": "茶溪"},
        ]
    }
    f = tmp_path / "match.json"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    records = load_matched_vouchers(f)
    assert len(records) == 2  # 去重后2条
    assert records[0].voucher_no == "记-5"
    assert records[1].voucher_no == "记-10"


def test_load_matched_vouchers_skips_empty(tmp_path):
    """期间或凭证号为空的记录应跳过。"""
    data = {
        "matched": [
            {"BIP期间": "", "BIP凭证号": "记-5"},  # 期间空，跳过
            {"BIP期间": "2026-01", "BIP凭证号": ""},  # 凭证号空，跳过
            {"BIP期间": "2026-01", "BIP凭证号": "记-5"},  # 保留
        ]
    }
    f = tmp_path / "match.json"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    records = load_matched_vouchers(f)
    assert len(records) == 1


def test_load_matched_vouchers_backward_compat(tmp_path):
    """无账簿信息时退化为期间+凭证号去重。"""
    data = {
        "matched": [
            {"BIP期间": "2026-01", "BIP凭证号": "记-5"},  # 无账簿
            {"BIP期间": "2026-01", "BIP凭证号": "记-5"},  # 重复（无账簿）
        ]
    }
    f = tmp_path / "match.json"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    records = load_matched_vouchers(f)
    assert len(records) == 1


# ---- log ----

def test_log_prints(caplog):
    import logging
    with caplog.at_level(logging.DEBUG, logger="bip_printer"):
        log("测试消息", "INFO")
    assert "测试消息" in caplog.text


def test_log_levels(caplog):
    import logging
    with caplog.at_level(logging.DEBUG, logger="bip_printer"):
        for level in ["INFO", "OK", "WARN", "ERROR", "SKIP"]:
            log(f"msg-{level}", level)
    assert "msg-INFO" in caplog.text
    assert "msg-OK" in caplog.text
    assert "msg-WARN" in caplog.text
    assert "msg-ERROR" in caplog.text
    assert "msg-SKIP" in caplog.text
