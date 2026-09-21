# -*- coding: utf-8 -*-
"""2026-09-18 全面代码审查修复的回归测试。

覆盖：
- safe_filename / resolve_under 路径穿越防护
- download_payments.find_existing_pdf 断点续跑查找（含损坏文件剔除）
- receipt_matcher.account_matches 尾号匹配收紧
- verify_abc 金额提取防裸整数误判
- fix_vouchers dedup_receipt_pages 跨页回单保留
- status_tracker partial 状态机 + get_pending_records
"""
from __future__ import annotations

import sys
from pathlib import Path

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.ledger_utils import safe_filename, resolve_under  # noqa: E402
from download_payments import find_existing_pdf, PaymentDownloader  # noqa: E402
from receipt_matcher import account_matches  # noqa: E402
from verify_abc import ABCVerifier  # noqa: E402
from fix_vouchers_and_receipts import VoucherFixer  # noqa: E402
from status_tracker import StatusTracker, RecordStatus  # noqa: E402


def _make_pdf(path: Path, texts: list[str]) -> Path:
    """生成一个每页含指定文本的 PDF（china-s 内置中文字体）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for t in texts:
        page = doc.new_page()
        page.insert_text((72, 72), t, fontname="china-s")
    doc.save(str(path))
    doc.close()
    return path


# ── safe_filename / resolve_under ──


class TestSafeFilenameTraversal:
    def test_dotdot_removed(self):
        assert ".." not in safe_filename("../../etc/passwd")

    def test_dotdot_only_becomes_placeholder(self):
        assert safe_filename("..") not in ("", "..")

    def test_separators_replaced(self):
        assert "/" not in safe_filename("a/b")
        assert "\\" not in safe_filename("a\\b")

    def test_trailing_dot_stripped(self):
        assert not safe_filename("name.").endswith(".")

    def test_empty_becomes_placeholder(self):
        assert safe_filename("") == "_"


class TestResolveUnder:
    def test_normal_join(self, tmp_path):
        p = resolve_under(tmp_path, "a", "b")
        assert p.parent == (tmp_path / "a").resolve()

    def test_traversal_neutralized(self, tmp_path):
        # "../x" 经清洗后不再逃逸（.. 被替换为 _）
        p = resolve_under(tmp_path, "..", "x")
        assert str(p).startswith(str(tmp_path.resolve()))

    def test_backslash_traversal_neutralized(self, tmp_path):
        p = resolve_under(tmp_path, "..\\..\\evil")
        assert str(p).startswith(str(tmp_path.resolve()))
        assert "evil" in str(p)  # 内容保留为合法段名


# ── find_existing_pdf ──


class TestFindExistingPdf:
    def test_finds_valid_pdf_nested(self, tmp_path):
        target = _make_pdf(tmp_path / "90000示例" / "某标题" / "DOC001_付款单_张三_100.00元.pdf",
                           ["付款单"])
        found = find_existing_pdf(tmp_path, "DOC001")
        assert found == target

    def test_corrupt_pdf_not_accepted(self, tmp_path):
        bad = tmp_path / "DOC002_付款单_半截.pdf"
        bad.write_bytes(b"%PDF-1.4 broken")
        assert find_existing_pdf(tmp_path, "DOC002") is None

    def test_empty_pdf_not_accepted(self, tmp_path):
        # 0 页 PDF 无法直接 save，用垃圾字节模拟"半截/空壳"文件
        empty = tmp_path / "DOC003_付款单.pdf"
        empty.write_bytes(b"%PDF-1.7\n%%EOF")
        assert find_existing_pdf(tmp_path, "DOC003") is None

    def test_excludes_receipt_match_products(self, tmp_path):
        d = tmp_path / "回单匹配" / "已匹配"
        d.mkdir(parents=True)
        _make_pdf(d / "DOC004_100.00元.pdf", ["回单"])
        assert find_existing_pdf(tmp_path, "DOC004") is None

    def test_missing_doc_no(self, tmp_path):
        assert find_existing_pdf(tmp_path, "") is None

    def test_nonexistent_root(self, tmp_path):
        assert find_existing_pdf(tmp_path / "不存在", "DOC005") is None


# ── account_matches 尾号收紧 ──


class TestAccountMatchesTightened:
    def test_exact_match(self):
        assert account_matches("1234567890", "1234567890") is True

    def test_equal_length_different_rejected(self):
        # 等长不同串：即使尾8位相同也拒绝（防同批次开户尾号碰撞）
        assert account_matches("111100001111", "999900001111") is False

    def test_different_length_tail8_ok(self):
        # 截断/补零场景：长度不同且尾8位一致仍放行
        assert account_matches("000012345678", "12345678") is True

    def test_short_account_rejected(self):
        assert account_matches("1234", "1234") is True  # 完全相同仍通过
        assert account_matches("12345", "99912345") is False  # 不足8位不做尾号匹配

    def test_empty_rejected(self):
        assert account_matches("", "12345678") is False
        assert account_matches("12345678", "") is False


# ── verify_abc 金额提取防误判 ──


class TestExtractAmountsStrict:
    def test_decimal_amounts_extracted(self, tmp_path):
        pdf = _make_pdf(tmp_path / "a.pdf", ["金额：1,234.56 元"])
        amounts = ABCVerifier.extract_amounts_from_pdf(fitz.open(str(pdf)))
        assert 1234.56 in amounts

    def test_bare_integer_not_mistaken(self, tmp_path):
        # 页面含年份/序号 1234，但无标签邻近、无小数 → 不得提取出 1234
        pdf = _make_pdf(tmp_path / "b.pdf", ["2026年09月 序号1234 页码1234"])
        doc = fitz.open(str(pdf))
        amounts = ABCVerifier.extract_amounts_from_pdf(doc)
        doc.close()
        assert 1234.0 not in amounts
        assert 1234 not in amounts

    def test_label_adjacent_integer_allowed(self, tmp_path):
        # 标签邻近的整数允许（如「金额：5000」）
        pdf = _make_pdf(tmp_path / "c.pdf", ["金额：5000"])
        doc = fitz.open(str(pdf))
        amounts = ABCVerifier.extract_amounts_from_pdf(doc)
        doc.close()
        assert 5000.0 in amounts

    def test_year_not_extracted(self, tmp_path):
        pdf = _make_pdf(tmp_path / "d.pdf", ["日期 2026/04/10"])
        doc = fitz.open(str(pdf))
        amounts = ABCVerifier.extract_amounts_from_pdf(doc)
        doc.close()
        assert 2026.0 not in amounts


# ── dedup_receipt_pages 跨页回单保留 ──


class TestDedupReceiptPagesMultiPage:
    def test_multipage_receipt_kept(self, tmp_path):
        # P1: 回单号111 第1页；P2: 回单号111 第2页（跨页回单，应保留）；
        # P3: 回单号222；P4: 回单号111 再次出现（重复导出，应去重）
        pdf = _make_pdf(tmp_path / "r.pdf", [
            "付款回单 回单号：111 第一页",
            "付款回单 回单号：111 第二页",
            "付款回单 回单号：222",
            "付款回单 回单号：111 重复导出",
        ])
        doc = fitz.open(str(pdf))
        keep = VoucherFixer().dedup_receipt_pages(doc, "CCB")
        doc.close()
        assert keep == [0, 1, 2]

    def test_duplicate_export_removed(self, tmp_path):
        pdf = _make_pdf(tmp_path / "r2.pdf", [
            "付款回单 回单号：333",
            "普通附件页",
            "付款回单 回单号：333",  # 非连续重复 → 去重
        ])
        doc = fitz.open(str(pdf))
        keep = VoucherFixer().dedup_receipt_pages(doc, "CCB")
        doc.close()
        assert keep == [0, 1]

    def test_fallback_regex_no_far_number(self, tmp_path):
        # 兜底正则收紧：「验证码」与数字之间隔着长文本不应抓号
        pdf = _make_pdf(tmp_path / "r3.pdf", [
            "付款回单 验证码详见银行网站说明文档 123456789",
        ])
        doc = fitz.open(str(pdf))
        keep = VoucherFixer().dedup_receipt_pages(doc, "CCB")
        doc.close()
        # 抓不到号 → 不去重，页面保留（保守）
        assert keep == [0]


# ── 不可合并附件保留 ──


class TestPreserveUnmergeable:
    def test_xlsx_preserved_pdf_skipped(self, tmp_path):
        src = tmp_path / "tmp"
        src.mkdir()
        xlsx = src / "税金底稿.xlsx"
        xlsx.write_bytes(b"PK fake xlsx")
        pdf = src / "审批表.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        final_dir = tmp_path / "final"
        final_dir.mkdir()

        kept = PaymentDownloader._preserve_unmergeable([xlsx, pdf], final_dir)
        assert kept == [final_dir / "税金底稿.xlsx"]
        assert (final_dir / "税金底稿.xlsx").exists()
        assert not (final_dir / "审批表.pdf").exists()  # pdf 走合并不另存

    def test_idempotent_on_resume(self, tmp_path):
        src = tmp_path / "tmp"
        src.mkdir()
        xlsx = src / "a.xlsx"
        xlsx.write_bytes(b"new")
        final_dir = tmp_path / "final"
        final_dir.mkdir()
        (final_dir / "a.xlsx").write_bytes(b"old")
        kept = PaymentDownloader._preserve_unmergeable([xlsx], final_dir)
        assert kept == []  # 已存在不覆盖
        assert (final_dir / "a.xlsx").read_bytes() == b"old"

    def test_missing_file_ignored(self, tmp_path):
        final_dir = tmp_path / "final"
        final_dir.mkdir()
        kept = PaymentDownloader._preserve_unmergeable(
            [tmp_path / "不存在.xlsx"], final_dir)
        assert kept == []


# ── status_tracker partial 状态机 ──


class TestPartialStatus:
    def test_mixed_completed_pending_is_partial(self):
        s = RecordStatus(
            record_id="r1", document_no="D1",
            print_status="completed", attachment_status="pending",
            application_status="pending", merge_status="pending",
        )
        assert StatusTracker._calculate_overall_status(s) == "partial"

    def test_all_failed_completed_is_partial(self):
        s = RecordStatus(
            record_id="r2", document_no="D2",
            print_status="completed", attachment_status="failed",
            application_status="completed", merge_status="failed",
        )
        assert StatusTracker._calculate_overall_status(s) == "partial"

    def test_partial_records_are_pending_for_resume(self):
        tracker = StatusTracker.__new__(StatusTracker)
        tracker.statuses = {
            "a": RecordStatus(record_id="a", document_no="a", overall_status="partial"),
            "b": RecordStatus(record_id="b", document_no="b", overall_status="completed"),
            "c": RecordStatus(record_id="c", document_no="c", overall_status="failed"),
        }
        ids = {s.record_id for s in tracker.get_pending_records()}
        assert ids == {"a", "c"}
