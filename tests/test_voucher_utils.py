"""utils/voucher_utils.py 测试 — 凭证号工具函数。"""

import pytest
from pathlib import Path
from unittest.mock import patch

from utils.voucher_utils import (
    normalize_voucher_no,
    find_voucher_pdf,
    _try_find_voucher_pdf,
    build_voucher_filename,
)


class TestNormalizeVoucherNo:
    """凭证号归一化"""

    def test_plain_number_string(self):
        assert normalize_voucher_no("17") == "记-17"

    def test_number_int(self):
        assert normalize_voucher_no(17) == "记-17"

    def test_float_string(self):
        assert normalize_voucher_no("17.0") == "记-17"

    def test_dash_format(self):
        assert normalize_voucher_no("记-17") == "记-17"

    def test_no_dash(self):
        assert normalize_voucher_no("记17") == "记-17"

    def test_space(self):
        assert normalize_voucher_no("记 17") == "记-17"

    def test_underscore(self):
        assert normalize_voucher_no("记_17") == "记-17"

    def test_long_prefix(self):
        assert normalize_voucher_no("记账-17") == "记-17"

    def test_none(self):
        assert normalize_voucher_no(None) is None

    def test_empty_string(self):
        assert normalize_voucher_no("") is None

    def test_no_number(self):
        assert normalize_voucher_no("abc") is None

    def test_large_number(self):
        assert normalize_voucher_no("999") == "记-999"


class TestBuildVoucherFilename:
    """凭证文件名构建"""

    def test_standard(self):
        assert build_voucher_filename("金湾", "2026-01", "记-17") == "金湾_2026-01_记-17.pdf"

    def test_empty_book(self):
        assert build_voucher_filename("", "2026-01", "记-17") == "_2026-01_记-17.pdf"


class TestTryFindVoucherPdf:
    """凭证PDF查找"""

    def test_no_voucher_no(self, tmp_path):
        result = _try_find_voucher_pdf("", "金湾", "2026-01", tmp_path, tmp_path)
        assert result is None

    def test_file_not_found(self, tmp_path):
        result = _try_find_voucher_pdf("记-17", "金湾", "2026-01", tmp_path, tmp_path)
        assert result is None

    def test_find_standard_name(self, tmp_path):
        # 创建文件
        fname = "金湾_2026-01_记-17.pdf"
        fpath = tmp_path / fname
        fpath.write_bytes(b"x" * 200)  # > 100 bytes
        result = _try_find_voucher_pdf("记-17", "金湾", "2026-01", tmp_path, tmp_path)
        assert result == fpath

    def test_find_legacy_name(self, tmp_path):
        fname = "2026-01_记-17.pdf"
        fpath = tmp_path / fname
        fpath.write_bytes(b"x" * 200)
        result = _try_find_voucher_pdf("记-17", "金湾", "2026-01", tmp_path, tmp_path)
        assert result == fpath

    def test_skip_small_file(self, tmp_path):
        fname = "金湾_2026-01_记-17.pdf"
        fpath = tmp_path / fname
        fpath.write_bytes(b"x" * 50)  # < 100 bytes
        result = _try_find_voucher_pdf("记-17", "金湾", "2026-01", tmp_path, tmp_path)
        assert result is None

    def test_nonexistent_dir(self, tmp_path):
        result = _try_find_voucher_pdf("记-17", "金湾", "2026-01", tmp_path / "no", tmp_path / "no")
        assert result is None


class TestFindVoucherPdf:
    """find_voucher_pdf 完整测试"""

    def test_no_bip_match(self):
        assert find_voucher_pdf(None) is None

    def test_no_voucher_no(self):
        assert find_voucher_pdf({"voucher_no": ""}) is None

    def test_find_with_book_short(self, tmp_path):
        fpath = tmp_path / "金湾_2026-01_记-17.pdf"
        fpath.write_bytes(b"x" * 200)
        bip_match = {
            "voucher_no": "17",
            "book_short": "金湾",
            "period": "2026-01",
        }
        result = find_voucher_pdf(bip_match, bip_split_dir=tmp_path, bip_pdf_dir=tmp_path)
        assert result == fpath

    def test_find_with_book_alias(self, tmp_path):
        """fix_vouchers 风格: book 而非 book_short"""
        fpath = tmp_path / "金湾_2026-01_记-17.pdf"
        fpath.write_bytes(b"x" * 200)
        bip_match = {
            "voucher_no": "17",
            "book": "金湾",
            "period": "2026-01",
        }
        result = find_voucher_pdf(bip_match, bip_split_dir=tmp_path, bip_pdf_dir=tmp_path)
        assert result == fpath

    def test_voucher_no_fixed_priority(self, tmp_path):
        """voucher_no_fixed 优先于 normalize"""
        fpath = tmp_path / "金湾_2026-01_记-99.pdf"
        fpath.write_bytes(b"x" * 200)
        bip_match = {
            "voucher_no": "17",         # 原始
            "voucher_no_fixed": "记-99", # 修正后
            "book_short": "金湾",
            "period": "2026-01",
        }
        result = find_voucher_pdf(bip_match, bip_split_dir=tmp_path, bip_pdf_dir=tmp_path)
        assert result == fpath

    def test_ledger_vn_fallback(self, tmp_path):
        """台账原始凭证号回退查找"""
        fpath = tmp_path / "金湾_2026-01_记-88.pdf"
        fpath.write_bytes(b"x" * 200)
        bip_match = {
            "voucher_no": "99",           # BIP 侧修正后的
            "ledger_voucher_no": "88",     # 台账原始
            "book_short": "金湾",
            "period": "2026-01",
        }
        result = find_voucher_pdf(bip_match, bip_split_dir=tmp_path, bip_pdf_dir=tmp_path)
        assert result == fpath

    def test_ledger_vn_alias(self, tmp_path):
        """ledger_vn 字段别名（fix_voucher 风格）"""
        fpath = tmp_path / "金湾_2026-01_记-88.pdf"
        fpath.write_bytes(b"x" * 200)
        bip_match = {
            "voucher_no": "99",
            "ledger_vn": "88",
            "book": "金湾",
            "period": "2026-01",
        }
        result = find_voucher_pdf(bip_match, bip_split_dir=tmp_path, bip_pdf_dir=tmp_path)
        assert result == fpath
