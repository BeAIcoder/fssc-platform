"""utils/pdf_utils.py 测试 — PDF处理工具函数。"""

import pytest
from pathlib import Path
import fitz

from utils.pdf_utils import (
    merge_pdfs,
    split_print_pdf,
    extract_pages_by_indices,
    extract_text_from_page,
    get_page_count,
    is_receipt_page,
)


def _create_pdf(path: Path, pages: int = 1, text_prefix: str = "Page"):
    """辅助：创建测试PDF"""
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((50, 72), f"{text_prefix} {i+1}")
    doc.save(str(path))
    doc.close()


class TestIsReceiptPage:
    """回单页面判断"""

    def test_receipt_keyword(self):
        assert is_receipt_page("这是一张回单") is True

    def test_payment_receipt(self):
        assert is_receipt_page("付款回单") is True

    def test_business_receipt(self):
        assert is_receipt_page("收付款业务回单") is True

    def test_non_receipt(self):
        assert is_receipt_page("这是一张发票") is False

    def test_empty(self):
        assert is_receipt_page("") is False

    def test_none_like(self):
        assert is_receipt_page(None) is False


class TestGetPageCount:
    """PDF页数获取"""

    def test_valid_pdf(self, tmp_path):
        pdf_path = tmp_path / "test.pdf"
        _create_pdf(pdf_path, pages=2)
        assert get_page_count(pdf_path) == 2

    def test_nonexistent_file(self, tmp_path):
        assert get_page_count(tmp_path / "nonexistent.pdf") == 0


class TestMergePdfs:
    """PDF合并 — merge_pdfs 返回 (bool, int) 元组"""

    def test_merge_two_pdfs(self, tmp_path):
        p1 = tmp_path / "a.pdf"
        p2 = tmp_path / "b.pdf"
        out = tmp_path / "merged.pdf"
        _create_pdf(p1)
        _create_pdf(p2)
        success, pages = merge_pdfs([p1, p2], out)
        assert success is True
        assert pages == 2
        assert get_page_count(out) == 2

    def test_merge_empty_list(self, tmp_path):
        out = tmp_path / "merged.pdf"
        success, pages = merge_pdfs([], out)
        assert success is False
        assert pages == 0

    def test_merge_nonexistent(self, tmp_path):
        out = tmp_path / "merged.pdf"
        success, pages = merge_pdfs([tmp_path / "no1.pdf", tmp_path / "no2.pdf"], out)
        assert success is False

    def test_unsupported_file_recorded_in_skipped(self, tmp_path):
        pdf = tmp_path / "a.pdf"
        _create_pdf(pdf)
        zip_file = tmp_path / "b.zip"
        zip_file.write_bytes(b"PK\x03\x04")
        out = tmp_path / "merged.pdf"
        skipped = []
        success, pages = merge_pdfs([pdf, zip_file], out, skipped=skipped)
        assert success is True and pages == 1
        assert skipped == [zip_file]

    def test_doc_conversion_failure_recorded_in_skipped(
            self, tmp_path, monkeypatch):
        import utils.pdf_utils as pu

        pdf = tmp_path / "a.pdf"
        _create_pdf(pdf)
        doc = tmp_path / "合同.doc"
        doc.write_bytes(b"doc-bytes")
        monkeypatch.setattr(pu, "_convert_docx_to_pdf", lambda _p: None)
        out = tmp_path / "merged.pdf"
        skipped = []
        success, pages = merge_pdfs([pdf, doc], out, skipped=skipped)
        assert success is True and pages == 1
        assert skipped == [doc]


class TestExtractPagesByIndices:
    """页面提取"""

    def test_extract_specific_pages(self, tmp_path):
        src = tmp_path / "src.pdf"
        out = tmp_path / "extracted.pdf"
        _create_pdf(src, pages=5)
        result = extract_pages_by_indices(src, [0, 2, 4], out)
        assert result is True
        assert get_page_count(out) == 3

    def test_extract_empty_indices(self, tmp_path):
        src = tmp_path / "src.pdf"
        out = tmp_path / "extracted.pdf"
        _create_pdf(src)
        result = extract_pages_by_indices(src, [], out)
        assert result is False

    def test_extract_nonexistent_src(self, tmp_path):
        out = tmp_path / "extracted.pdf"
        result = extract_pages_by_indices(tmp_path / "no.pdf", [0], out)
        assert result is False

    def test_extract_creates_parent_dir(self, tmp_path):
        src = tmp_path / "src.pdf"
        out = tmp_path / "sub" / "dir" / "extracted.pdf"
        _create_pdf(src)
        result = extract_pages_by_indices(src, [0], out)
        assert result is True
        assert out.exists()


class TestExtractTextFromPage:
    """页面文本提取"""

    def test_extract_text(self, tmp_path):
        pdf_path = tmp_path / "text.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((50, 72), "Hello PDF")
        doc.save(str(pdf_path))
        doc.close()
        doc = fitz.open(str(pdf_path))
        text = extract_text_from_page(doc, 0)
        assert "Hello" in text
        doc.close()

    def test_out_of_range_page(self, tmp_path):
        pdf_path = tmp_path / "test.pdf"
        _create_pdf(pdf_path, pages=1)
        doc = fitz.open(str(pdf_path))
        # 页面超出范围返回空字符串（不抛异常）
        text = extract_text_from_page(doc, 999)
        assert text == ""
        doc.close()


class TestSplitPrintPdf:
    """打印PDF拆分"""

    def test_single_page(self, tmp_path):
        pdf_path = tmp_path / "single.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((50, 72), "审批历史")
        doc.save(str(pdf_path))
        doc.close()
        payment, approval = split_print_pdf(pdf_path, "DOC001")
        # 单页: approval = 原始文件
        assert approval is not None
