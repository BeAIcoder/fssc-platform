# batch_export_v5 单元测试 — 聚焦纯函数

import hashlib
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from batch_export_v5 import (
    sanitize_filename,
    file_hash,
    deduplicate_files,
    extract_keywords_from_title,
    get_category_dir,
)


class TestSanitizeFilename:
    """测试 sanitize_filename"""

    def test_normal_name(self):
        assert sanitize_filename("正常文件名") == "正常文件名"

    def test_replaces_illegal_chars(self):
        assert sanitize_filename("a/b:c*d") == "a_b_c_d"

    def test_replaces_all_illegal(self):
        # 7 illegal chars: < > : " | ? *
        result = sanitize_filename('test<>:"|?*')
        assert "/" not in result
        assert ":" not in result
        assert "*" not in result
        assert "?" not in result
        assert '"' not in result
        assert "<" not in result
        assert ">" not in result
        assert "|" not in result
        assert result.startswith("test")

    def test_strips_whitespace(self):
        assert sanitize_filename("  文件名  ") == "文件名"


class TestFileHash:
    """测试 file_hash"""

    def test_consistent_hash(self, tmp_path):
        f = tmp_path / "test.txt"
        f.write_text("hello world", encoding="utf-8")
        h1 = file_hash(f)
        h2 = file_hash(f)
        assert h1 == h2

    def test_different_content_different_hash(self, tmp_path):
        f1 = tmp_path / "a.txt"
        f1.write_text("content A", encoding="utf-8")
        f2 = tmp_path / "b.txt"
        f2.write_text("content B", encoding="utf-8")
        assert file_hash(f1) != file_hash(f2)

    def test_returns_hex_string(self, tmp_path):
        f = tmp_path / "test.txt"
        f.write_text("test", encoding="utf-8")
        h = file_hash(f)
        assert len(h) == 32  # MD5 hex digest length
        int(h, 16)  # Should be valid hex


class TestDeduplicateFiles:
    """测试 deduplicate_files"""

    def test_removes_content_duplicates(self, tmp_path):
        f1 = tmp_path / "a.txt"
        f2 = tmp_path / "b.txt"
        f1.write_text("same content", encoding="utf-8")
        f2.write_text("same content", encoding="utf-8")
        unique, dups = deduplicate_files([f1, f2])
        assert len(unique) == 1
        assert len(dups) == 1

    def test_keeps_different_content(self, tmp_path):
        f1 = tmp_path / "a.txt"
        f2 = tmp_path / "b.txt"
        f1.write_text("content A", encoding="utf-8")
        f2.write_text("content B", encoding="utf-8")
        unique, dups = deduplicate_files([f1, f2])
        assert len(unique) == 2
        assert len(dups) == 0

    def test_removes_name_duplicates(self, tmp_path):
        """文件名相同也算重复"""
        sub1 = tmp_path / "dir1"
        sub2 = tmp_path / "dir2"
        sub1.mkdir()
        sub2.mkdir()
        f1 = sub1 / "same.txt"
        f2 = sub2 / "same.txt"
        f1.write_text("content A", encoding="utf-8")
        f2.write_text("content B", encoding="utf-8")
        unique, dups = deduplicate_files([f1, f2])
        assert len(unique) == 1
        assert len(dups) == 1

    def test_nonexistent_files_skipped(self, tmp_path):
        unique, dups = deduplicate_files([tmp_path / "nonexistent.txt"])
        assert len(unique) == 0
        assert len(dups) == 0

    def test_empty_input(self):
        unique, dups = deduplicate_files([])
        assert len(unique) == 0
        assert len(dups) == 0


class TestExtractKeywordsFromTitle:
    """测试 extract_keywords_from_title"""

    def test_extracts_person_and_destination(self):
        title = "示例项目张三关于赴北京出差的申请"
        result = extract_keywords_from_title(title, "")
        assert "张三" in result
        assert "北京" in result

    def test_extracts_person_from_project(self):
        title = "项目李四关于付款的申请"
        result = extract_keywords_from_title(title, "")
        assert "李四" in result

    def test_uses_applicant_when_no_person_in_title(self):
        title = "关于付款的申请"
        result = extract_keywords_from_title(title, "王五")
        assert "王五" in result

    def test_sanitizes_result(self):
        title = "项目张三关于赴北京/上海出差的申请"
        result = extract_keywords_from_title(title, "")
        assert "/" not in result


class TestGetCategoryDir:
    """测试 get_category_dir"""

    def test_travel(self):
        assert get_category_dir("差旅报销单") == "差旅"

    def test_entertainment(self):
        assert get_category_dir("业务招待报销单") == "业务招待"

    def test_contract_allocation(self):
        assert get_category_dir("合同分摊付款单") == "合同分摊付款单"

    def test_contract_payment(self):
        assert get_category_dir("合同付款单") == "合同付款单"

    def test_plain_payment(self):
        assert get_category_dir("付款单") == "付款单"

    def test_other(self):
        assert get_category_dir("其他类型") == "其他"

    def test_travel_keyword_chuchai(self):
        assert get_category_dir("出差申请") == "差旅"
