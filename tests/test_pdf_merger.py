"""PDF 合并模块单元测试 - 测试 PDFMerger 的合并、验证和信息获取功能。"""

import os
from pathlib import Path

import pytest
from pypdf import PdfWriter

from pdf_merger import PDFMerger


# ---------------------------------------------------------------------------
# Fixture 数据
# ---------------------------------------------------------------------------

@pytest.fixture
def merger():
    """创建 PDF 合并器实例。"""
    return PDFMerger()


@pytest.fixture
def single_page_pdf(temp_dir):
    """创建单页 PDF 文件并返回路径。"""
    filepath = str(temp_dir / "single.pdf")
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    with Path(filepath).open("wb") as f:
        writer.write(f)
    return filepath


@pytest.fixture
def multi_page_pdf(temp_dir):
    """创建多页 PDF 文件并返回路径。"""
    filepath = str(temp_dir / "multi.pdf")
    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=595, height=842)
    with Path(filepath).open("wb") as f:
        writer.write(f)
    return filepath


@pytest.fixture
def three_pdfs(temp_dir):
    """创建 3 个独立的 PDF 文件，返回路径列表。"""
    paths = []
    for i in range(3):
        filepath = str(temp_dir / f"doc_{i}.pdf")
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        with Path(filepath).open("wb") as f:
            writer.write(f)
        paths.append(filepath)
    return paths


@pytest.fixture
def empty_file(temp_dir):
    """创建一个空文件（非 PDF），返回路径。"""
    filepath = str(temp_dir / "empty.bin")
    with Path(filepath).open("wb") as f:
        pass  # 写入 0 字节
    return filepath


@pytest.fixture
def invalid_pdf_file(temp_dir):
    """创建内容无效的 PDF 文件，返回路径。"""
    filepath = str(temp_dir / "invalid.pdf")
    with Path(filepath).open("wb") as f:
        f.write(b"Not a valid PDF content")
    return filepath


# ---------------------------------------------------------------------------
# merge_pdfs() 测试
# ---------------------------------------------------------------------------

class TestMergePdfs:
    """测试 PDFMerger.merge_pdfs() 方法。"""

    def test_merge_multiple_pdfs(self, merger, three_pdfs, temp_dir):
        """合并多个 PDF 文件应生成包含所有页面的输出。"""
        output_path = str(temp_dir / "merged.pdf")

        result = merger.merge_pdfs(three_pdfs, output_path)

        assert result is True
        assert os.path.exists(output_path)

        # 验证合并后页数
        from pypdf import PdfReader
        reader = PdfReader(output_path)
        assert len(reader.pages) == 3

    def test_merge_empty_list(self, merger, temp_dir):
        """空文件列表应返回 False。"""
        output_path = str(temp_dir / "merged.pdf")

        result = merger.merge_pdfs([], output_path)

        assert result is False

    def test_merge_nonexistent_file(self, merger, single_page_pdf, temp_dir):
        """包含不存在文件的列表应跳过该文件，合并其余的。"""
        output_path = str(temp_dir / "merged.pdf")
        file_list = [single_page_pdf, "/nonexistent/file.pdf"]

        result = merger.merge_pdfs(file_list, output_path)

        assert result is True
        from pypdf import PdfReader
        reader = PdfReader(output_path)
        assert len(reader.pages) == 1

    def test_merge_single_file(self, merger, single_page_pdf, temp_dir):
        """合并单个 PDF 文件应成功。"""
        output_path = str(temp_dir / "merged.pdf")

        result = merger.merge_pdfs([single_page_pdf], output_path)

        assert result is True
        from pypdf import PdfReader
        reader = PdfReader(output_path)
        assert len(reader.pages) == 1

    def test_merge_creates_output_directory(self, merger, single_page_pdf, temp_dir):
        """输出目录不存在时应自动创建。"""
        output_path = str(temp_dir / "nested" / "dir" / "merged.pdf")

        result = merger.merge_pdfs([single_page_pdf], output_path)

        assert result is True
        assert os.path.exists(output_path)


# ---------------------------------------------------------------------------
# validate_pdf() 测试
# ---------------------------------------------------------------------------

class TestValidatePdf:
    """测试 PDFMerger.validate_pdf() 方法。"""

    def test_valid_pdf(self, merger, single_page_pdf):
        """有效的 PDF 文件应通过验证。"""
        assert merger.validate_pdf(single_page_pdf) is True

    def test_nonexistent_file(self, merger):
        """不存在的文件应验证失败。"""
        assert merger.validate_pdf("/nonexistent/file.pdf") is False

    def test_empty_file(self, merger, empty_file):
        """空文件应验证失败。"""
        assert merger.validate_pdf(empty_file) is False

    def test_invalid_pdf_content(self, merger, invalid_pdf_file):
        """内容无效的 PDF 文件应验证失败。"""
        assert merger.validate_pdf(invalid_pdf_file) is False


# ---------------------------------------------------------------------------
# get_pdf_info() 测试
# ---------------------------------------------------------------------------

class TestGetPdfInfo:
    """测试 PDFMerger.get_pdf_info() 方法。"""

    def test_single_page_pdf_info(self, merger, single_page_pdf):
        """单页 PDF 应返回正确的页数和文件大小。"""
        info = merger.get_pdf_info(single_page_pdf)

        assert info["page_count"] == 1
        assert info["file_size"] > 0
        assert info["is_valid"] is True

    def test_multi_page_pdf_info(self, merger, multi_page_pdf):
        """多页 PDF 应返回正确的页数。"""
        info = merger.get_pdf_info(multi_page_pdf)

        assert info["page_count"] == 3
        assert info["is_valid"] is True

    def test_nonexistent_pdf_info(self, merger):
        """不存在的文件应返回默认空信息。"""
        info = merger.get_pdf_info("/nonexistent/file.pdf")

        assert info["page_count"] == 0
        assert info["file_size"] == 0
        assert info["is_valid"] is False

    def test_invalid_pdf_info(self, merger, invalid_pdf_file):
        """无效 PDF 文件应返回 file_size 但 is_valid 为 False。"""
        info = merger.get_pdf_info(invalid_pdf_file)

        assert info["file_size"] > 0
        assert info["is_valid"] is False
        assert info["page_count"] == 0


# ---------------------------------------------------------------------------
# merge_record_files() 测试
# ---------------------------------------------------------------------------

class TestMergeRecordFiles:
    """测试 PDFMerger.merge_record_files() 端到端方法。"""

    def test_merge_record_files_success(self, merger, three_pdfs, temp_dir):
        """合并工单文件应成功并返回正确的 MergeResult。"""
        # 将文件放在工单目录中
        record_dir = str(temp_dir / "record_DOC-001")
        os.makedirs(record_dir, exist_ok=True)

        # 移动/复制文件到工单目录
        import shutil
        file_dir = temp_dir / "record_DOC-001"
        for pdf in three_pdfs:
            dest = str(file_dir / os.path.basename(pdf))
            shutil.copy2(pdf, dest)

        output_dir = str(temp_dir / "output")

        result = merger.merge_record_files("DOC-001", str(file_dir), output_dir)

        assert result.is_success is True
        assert result.record_id == "DOC-001"
        assert result.total_pages == 3
        assert result.merged_pdf_path != ""
        assert os.path.exists(result.merged_pdf_path)

    def test_merge_record_files_empty_dir(self, merger, temp_dir):
        """空目录应返回失败结果。"""
        empty_dir = str(temp_dir / "empty_record")
        os.makedirs(empty_dir, exist_ok=True)
        output_dir = str(temp_dir / "output")

        result = merger.merge_record_files("DOC-EMPTY", empty_dir, output_dir)

        assert result.is_success is False
        assert result.error_message != ""

    def test_merge_record_files_nonexistent_dir(self, merger, temp_dir):
        """不存在的目录应返回失败结果。"""
        output_dir = str(temp_dir / "output")

        result = merger.merge_record_files("DOC-NODIR", "/nonexistent/dir", output_dir)

        assert result.is_success is False
        assert "目录不存在" in result.error_message
