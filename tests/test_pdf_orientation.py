"""图片转PDF横竖排测试 — 横版图片应使用横版A4页面（v3.7 修复）。"""

from pathlib import Path

import fitz
import pytest

from utils.pdf_utils import merge_pdfs, _get_image_dimensions, _insert_image_as_pdf
from pdf_merger import PDFMerger


def _create_image(path: Path, width: int, height: int, color=(200, 60, 60)) -> None:
    """辅助：用 PIL 生成纯色测试图片。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(img)
    # 画几条线模拟内容，确保非纯色
    for i in range(0, width, 100):
        draw.line([(i, 0), (i, height)], fill=(255, 255, 255))
    img.save(str(path))


class TestGetImageDimensions:
    """图片尺寸读取"""

    def test_landscape(self, tmp_path):
        p = tmp_path / "land.png"
        _create_image(p, 2000, 1000)
        assert _get_image_dimensions(p) == (2000, 1000)

    def test_portrait(self, tmp_path):
        p = tmp_path / "port.png"
        _create_image(p, 1000, 2000)
        assert _get_image_dimensions(p) == (1000, 2000)

    def test_invalid_file_returns_zero(self, tmp_path):
        p = tmp_path / "bad.png"
        p.write_bytes(b"not-an-image")
        assert _get_image_dimensions(p) == (0, 0)


class TestInsertImageAsPdf:
    """_insert_image_as_pdf 页面方向"""

    def test_landscape_image_gets_landscape_page(self, tmp_path):
        """横版图片 → 横版A4页面 (842x595)"""
        img = tmp_path / "land.png"
        _create_image(img, 2000, 1000)
        doc = fitz.open()
        try:
            _insert_image_as_pdf(doc, img)
            assert doc.page_count == 1
            rect = doc[0].rect
            assert rect.width == 842
            assert rect.height == 595
        finally:
            doc.close()

    def test_portrait_image_keeps_portrait_page(self, tmp_path):
        """竖版图片 → 竖版A4页面 (595x842)，保持旧行为"""
        img = tmp_path / "port.png"
        _create_image(img, 1000, 2000)
        doc = fitz.open()
        try:
            _insert_image_as_pdf(doc, img)
            rect = doc[0].rect
            assert rect.width == 595
            assert rect.height == 842
        finally:
            doc.close()

    def test_square_image_portrait_default(self, tmp_path):
        """正方形图片 → 竖版页面（宽不大于高）"""
        img = tmp_path / "square.png"
        _create_image(img, 800, 800)
        doc = fitz.open()
        try:
            _insert_image_as_pdf(doc, img)
            rect = doc[0].rect
            assert (rect.width, rect.height) == (595, 842)
        finally:
            doc.close()


class TestMergePdfsOrientation:
    """merge_pdfs 混合横竖图片端到端"""

    def test_mixed_orientation_pages(self, tmp_path):
        land = tmp_path / "land.png"
        port = tmp_path / "port.png"
        _create_image(land, 2000, 1000)
        _create_image(port, 1000, 2000)
        out = tmp_path / "merged.pdf"

        ok, pages = merge_pdfs([land, port], out)
        assert ok
        assert pages == 2

        doc = fitz.open(str(out))
        try:
            p0, p1 = doc[0].rect, doc[1].rect
            assert (p0.width, p0.height) == (842, 595)  # 横图 → 横页
            assert (p1.width, p1.height) == (595, 842)  # 竖图 → 竖页
        finally:
            doc.close()

    def test_landscape_image_fills_page_width(self, tmp_path):
        """横版图片在横版页面上应基本占满可用宽度（此前被压进竖页会缩小一半）"""
        img = tmp_path / "land.png"
        _create_image(img, 2000, 1000)
        out = tmp_path / "land.pdf"
        ok, _ = merge_pdfs([img], out)
        assert ok

        doc = fitz.open(str(out))
        try:
            images = doc[0].get_images(full=True)
            assert images
            rects = doc[0].get_image_rects(images[0][0])
            assert rects
            # 图片宽度 ≥ 页面宽度的 85%（边距 30pt × 2 ≈ 7% 余量）
            assert rects[0].width >= 842 * 0.85
        finally:
            doc.close()


class TestPDFMergerImageToPdf:
    """pdf_merger._image_to_pdf（reportlab 路径）"""

    def test_landscape_reportlab(self, tmp_path):
        pytest.importorskip("reportlab")
        img = tmp_path / "land.jpg"
        _create_image(img, 2000, 1000)
        merger = PDFMerger()
        pdf_path = merger._image_to_pdf(str(img))
        assert pdf_path is not None

        doc = fitz.open(pdf_path)
        try:
            rect = doc[0].rect
            assert rect.width > rect.height  # 横版页面
        finally:
            doc.close()

    def test_portrait_reportlab(self, tmp_path):
        pytest.importorskip("reportlab")
        img = tmp_path / "port.jpg"
        _create_image(img, 1000, 2000)
        merger = PDFMerger()
        pdf_path = merger._image_to_pdf(str(img))
        assert pdf_path is not None

        doc = fitz.open(pdf_path)
        try:
            rect = doc[0].rect
            assert rect.height > rect.width  # 竖版页面
        finally:
            doc.close()
