"""merge_abc.py 单元测试"""

import sys
import tempfile
from pathlib import Path

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from merge_abc import (
    classify_file,
    to_float,
    safe_filename,
    CATEGORY_ORDER,
    INVOICE_KEYWORDS,
    APPROVAL_KEYWORDS,
    PAYMENT_KEYWORDS,
)
import pytest


class TestClassifyFile:
    """测试文件分类算法"""

    def test_old_merge_skipped(self):
        """旧合并文件应跳过"""
        assert classify_file("some_doc_合并.pdf", "DOC001") == "OLD_MERGE"

    def test_voucher_records(self):
        """凭证_前缀文件"""
        assert classify_file("凭证_2026-01_记-17.pdf", "DOC001") == "VOUCHER_RECORDS"

    def test_receipt_by_name(self):
        """回单文件（含回单关键词）"""
        assert classify_file("银行回单.pdf", "DOC001") == "RECEIPT"
        assert classify_file("付款回单.pdf", "DOC001") == "RECEIPT"

    def test_receipt_by_code(self):
        """回单文件（公司编码前缀）"""
        assert classify_file("90001CE_12345.pdf", "DOC001") == "RECEIPT"
        assert classify_file("90002CE_67890.pdf", "DOC001") == "RECEIPT"

    def test_payment_keywords(self):
        """付款单关键词"""
        assert classify_file("报销单审批表.pdf", "DOC001") == "PAYMENT"

    def test_approval_by_prefix(self):
        """审批流程（print_前缀）"""
        assert classify_file("print_DOC001.pdf", "DOC001") == "APPROVAL"

    def test_approval_keywords(self):
        """审批流程关键词"""
        assert classify_file("审批历史_2026.pdf", "DOC001") == "APPROVAL"
        assert classify_file("申请单审批表.pdf", "DOC001") == "APPROVAL"
        assert classify_file("立项流程.pdf", "DOC001") == "APPROVAL"
        assert classify_file("合同审批.pdf", "DOC001") == "APPROVAL"

    def test_invoice_keywords(self):
        """发票关键词"""
        assert classify_file("增值税发票.pdf", "DOC001") == "INVOICE"
        assert classify_file("电子发票.pdf", "DOC001") == "INVOICE"
        assert classify_file("完税证明.pdf", "DOC001") == "INVOICE"
        assert classify_file("纳税凭证.pdf", "DOC001") == "INVOICE"

    def test_receipt_as_invoice(self):
        """收据归入发票类"""
        assert classify_file("收据_2026.pdf", "DOC001") == "INVOICE"

    def test_attachment(self):
        """其他附件"""
        assert classify_file("合同_2026.pdf", "DOC001") == "ATTACHMENT"
        assert classify_file("附件_图片.png", "DOC001") == "ATTACHMENT"  # PNG is in IMAGE_EXTS → ATTACHMENT

    def test_skip(self):
        """跳过非PDF/图片文件"""
        assert classify_file("document.txt", "DOC001") == "SKIP"
        assert classify_file("data.csv", "DOC001") == "SKIP"
        assert classify_file("report.xls", "DOC001") == "SKIP"


class TestToFloat:
    """测试金额转换"""

    def test_none(self):
        assert to_float(None) == 0.0

    def test_int(self):
        assert to_float(100) == 100.0

    def test_float(self):
        assert to_float(100.50) == 100.5

    def test_standard_number(self):
        assert to_float("31745.15") == 31745.15

    def test_thousand_separator(self):
        assert to_float("31,745.15") == 31745.15

    def test_yuan_symbol(self):
        assert to_float("￥31745.15") == 31745.15  # 使用全角日元符号

    def test_yuan_unit(self):
        assert to_float("31745.15元") == 31745.15

    def test_combined(self):
        # 内核已增强: 同时替换全角￥、半角¥、"元"及全角/半角逗号
        assert to_float("￥31,745.15元") == 31745.15

    def test_empty_string(self):
        assert to_float("") == 0.0

    def test_invalid_string(self):
        assert to_float("invalid") == 0.0


class TestSafeFilename:
    """测试文件名清理"""

    def test_normal_name(self):
        assert safe_filename("正常文件名") == "正常文件名"

    def test_illegal_chars(self):
        assert safe_filename("a/b:c*d?e<f>g|h") == "a_b_c_d_e_f_g_h"

    def test_long_name(self):
        long_name = "a" * 100
        result = safe_filename(long_name, max_len=30)
        assert len(result) == 30

    def test_max_len_parameter(self):
        assert len(safe_filename("test", max_len=2)) == 2


class TestConstants:
    """测试常量定义"""

    def test_category_order(self):
        """6级排序验证"""
        expected = ["VOUCHER", "RECEIPT", "PAYMENT", "APPROVAL", "INVOICE", "ATTACHMENT"]
        assert CATEGORY_ORDER == expected

    def test_invoice_keywords(self):
        """发票关键词列表非空"""
        assert len(INVOICE_KEYWORDS) > 0
        assert "发票" in INVOICE_KEYWORDS
        assert "增值税" in INVOICE_KEYWORDS

    def test_approval_keywords(self):
        """审批关键词列表非空"""
        assert len(APPROVAL_KEYWORDS) > 0
        assert "审批历史" in APPROVAL_KEYWORDS

    def test_payment_keywords(self):
        """付款单关键词列表非空"""
        assert len(PAYMENT_KEYWORDS) > 0
        assert "报销单审批表" in PAYMENT_KEYWORDS


class TestEmptyFirstPageDedupGuard:
    """回归测试：首页无文本（图片/扫描附件）的文件不应被指纹碰撞误删。

    v3.6.2 修复：merge_abc 三处首页文本指纹去重（v5 PAYMENT/APPROVAL、
    records 二轮、全局分组）曾把空文本首页 md5/sha256 成相同哈希，
    导致不同的图片附件被误判为重复只留一个（同 download_payments v3.6.1 根因）。
    """

    def _make_pdf(self, path: Path, first_page_text: str | None) -> None:
        """生成单页 PDF；first_page_text=None 时为纯图形页（无文本层）。"""
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        if first_page_text:
            page.insert_text((72, 72), first_page_text)
        else:
            page.draw_rect(fitz.Rect(100, 100, 200, 200))
        doc.save(str(path))
        doc.close()

    def _merger(self, tmp_path: Path):
        from merge_abc import ABCMerger
        return ABCMerger(
            output_dir=tmp_path / "output",
            payment_account_dir=tmp_path / "paymentAccount",
            bip_split_dir=tmp_path / "bip_split",
            bip_pdf_dir=tmp_path / "bip_pdfs",
            receipt_verified_dir=tmp_path / "verified",
            receipt_matched_dir=tmp_path / "matched",
            records_dir=tmp_path / "records",
            filtered_dir=tmp_path / "filtered",
            exports_v5_dir=tmp_path / "pdf_exports_v5",
            bip_match_json=tmp_path / "bip.json",
            receipt_match_json=tmp_path / "receipt.json",
        )

    def _collect(self, tmp_path: Path) -> dict:
        """在 tmp 下构造 v5 目录并收集文件分类结果。"""
        v5_source = tmp_path / "pdf_exports_v5" / "业务来源"
        rec_dir = v5_source / "DOC001_测试"
        rec_dir.mkdir(parents=True)
        return rec_dir

    def test_invoice_empty_first_page_not_collapsed(self, tmp_path):
        """两个首页无文本的发票都应保留（修复前 md5("") 碰撞只留 1 个）。"""
        rec_dir = self._collect(tmp_path)
        self._make_pdf(rec_dir / "电子发票_01.pdf", None)
        self._make_pdf(rec_dir / "电子发票_02.pdf", None)

        merger = self._merger(tmp_path)
        result = merger.collect_record_files(
            {"单据编号": "DOC001", "项目名称": "X"}, {}, {}
        )
        assert len(result["INVOICE"]) == 2, (
            f"空首页发票被指纹碰撞误删: {[f.name for f in result['INVOICE']]}"
        )

    def test_approval_empty_first_page_not_collapsed(self, tmp_path):
        """PAYMENT 无文本时，两个无文本首页的 APPROVAL 不应被碰撞去重。"""
        rec_dir = self._collect(tmp_path)
        self._make_pdf(rec_dir / "报销单审批表.pdf", None)   # PAYMENT, 无文本
        self._make_pdf(rec_dir / "print_A.pdf", None)        # APPROVAL, 无文本
        self._make_pdf(rec_dir / "print_B.pdf", None)        # APPROVAL, 无文本

        merger = self._merger(tmp_path)
        result = merger.collect_record_files(
            {"单据编号": "DOC001", "项目名称": "X"}, {}, {}
        )
        assert len(result["PAYMENT"]) == 1
        assert len(result["APPROVAL"]) == 2, (
            f"空首页审批文件被误删: {[f.name for f in result['APPROVAL']]}"
        )

    def test_identical_first_page_still_deduped(self, tmp_path):
        """有文本的正常去重不受影响：APPROVAL 首页与 PAYMENT 相同时仍去除。"""
        rec_dir = self._collect(tmp_path)
        self._make_pdf(rec_dir / "报销单审批表.pdf", "付款单主体 审批日志")
        self._make_pdf(rec_dir / "print_dup.pdf", "付款单主体 审批日志")   # 与 PAYMENT 首页相同
        self._make_pdf(rec_dir / "print_ok.pdf", "申请单审批表 另有内容")

        merger = self._merger(tmp_path)
        result = merger.collect_record_files(
            {"单据编号": "DOC001", "项目名称": "X"}, {}, {}
        )
        assert len(result["PAYMENT"]) == 1
        names = [f.name for f in result["APPROVAL"]]
        assert "print_dup.pdf" not in names, f"正常去重失效: {names}"
        assert "print_ok.pdf" in names

    def test_pure_image_invoice_kept(self, tmp_path):
        """纯图片扫描发票（全页无文本）不应被 INVOICE 去重丢弃。

        回归：INVOICE 逐页判重曾对无文本文件 keep_file 永远 False，
        纯扫描发票被整份丢弃（v3.6.2）。
        """
        rec_dir = self._collect(tmp_path)
        self._make_pdf(rec_dir / "电子发票_01.pdf", None)
        self._make_pdf(rec_dir / "电子发票_02.pdf", None)

        merger = self._merger(tmp_path)
        result = merger.collect_record_files(
            {"单据编号": "DOC001", "项目名称": "X"}, {}, {}
        )
        assert len(result["INVOICE"]) == 2, (
            f"纯图片发票被丢弃: {[f.name for f in result['INVOICE']]}"
        )

    def test_identical_text_invoice_still_deduped(self, tmp_path):
        """内容相同的文本发票仍应去重（修复不得破坏原判重能力）。"""
        rec_dir = self._collect(tmp_path)
        self._make_pdf(rec_dir / "电子发票_01.pdf", "电子发票 发票号码 123")
        self._make_pdf(rec_dir / "电子发票_02.pdf", "电子发票 发票号码 123")  # 完全相同

        merger = self._merger(tmp_path)
        result = merger.collect_record_files(
            {"单据编号": "DOC001", "项目名称": "X"}, {}, {}
        )
        assert len(result["INVOICE"]) == 1, (
            f"相同文本发票去重失效: {[f.name for f in result['INVOICE']]}"
        )
