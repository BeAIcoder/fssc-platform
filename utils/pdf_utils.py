#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
PDF操作工具包 - utils/pdf_utils.py
====================================

统一PDF合并、拆分、裁切等操作。

依赖: PyMuPDF (fitz), pathlib

用法:
    from utils.pdf_utils import merge_pdfs, split_print_pdf

作者: AI Agent
日期: 2026-07-17
版本: 1.0
"""

from pathlib import Path
import subprocess
import tempfile

import fitz


def _convert_docx_to_pdf(docx_path: Path) -> Path | None:
    """将DOCX/DOC文件转换为PDF。

    优先使用 docx2pdf，回退到 libreoffice --headless。

    Args:
        docx_path: DOCX/DOC 文件路径

    Returns:
        转换后的临时PDF路径，失败返回 None
    """
    tmp_dir = tempfile.mkdtemp()
    try:
        # 尝试 docx2pdf (Windows: 需要 Word)
        try:
            from docx2pdf import convert

            pdf_path = Path(tmp_dir) / (docx_path.stem + ".pdf")
            convert(str(docx_path), str(pdf_path))
            if pdf_path.exists():
                return pdf_path
        except ImportError:
            pass

        # 尝试 LibreOffice
        try:
            result = subprocess.run(
                [
                    "libreoffice",
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    tmp_dir,
                    str(docx_path),
                ],
                capture_output=True,
                timeout=60,
            )
            if result.returncode == 0:
                pdf_path = Path(tmp_dir) / (docx_path.stem + ".pdf")
                if pdf_path.exists():
                    return pdf_path
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass

        return None
    except Exception:
        return None


def merge_pdfs(
    files: list[Path],
    output_path: Path,
    image_exts: set[str] | None = None,
    docx_exts: set[str] | None = None,
) -> tuple[bool, int]:
    """将文件列表合并为单个PDF。

    支持的文件类型:
    - .pdf: 直接插入
    - .jpg/.jpeg/.png/.bmp/.tiff: 转为PDF后插入
    - .docx/.doc: 转换为PDF后插入（需安装 docx2pdf 或 libreoffice）

    Args:
        files: 要合并的文件路径列表
        output_path: 输出PDF路径
        image_exts: 图片扩展名集合（默认: {.jpg, .jpeg, .png, .bmp, .tiff}）
        docx_exts: DOCX扩展名集合（默认: {.docx, .doc}）

    Returns:
        (是否成功, 总页数)
    """
    if not files:
        return False, 0

    if image_exts is None:
        image_exts = {".jpg", ".jpeg", ".png", ".bmp", ".tiff"}

    if docx_exts is None:
        docx_exts = {".docx", ".doc"}

    try:
        out_doc = fitz.open()
        temp_pdfs: list[Path] = []  # 记录DOCX转换产生的临时PDF

        for f in files:
            try:
                ext = f.suffix.lower()
                if ext == ".pdf":
                    doc = fitz.open(str(f))
                    out_doc.insert_pdf(doc)
                    doc.close()
                elif ext in image_exts:
                    _insert_image_as_pdf(out_doc, f)
                elif ext in docx_exts:
                    pdf_tmp = _convert_docx_to_pdf(f)
                    if pdf_tmp and pdf_tmp.exists():
                        doc = fitz.open(str(pdf_tmp))
                        out_doc.insert_pdf(doc)
                        doc.close()
                        temp_pdfs.append(pdf_tmp)
                    # 转换失败则跳过
                else:
                    # 跳过不支持的格式
                    continue
            except Exception:
                # 单文件处理失败不影响整体
                continue

        if out_doc.page_count == 0:
            out_doc.close()
            _cleanup_temp_pdfs(temp_pdfs)
            return False, 0

        output_path.parent.mkdir(parents=True, exist_ok=True)
        out_doc.save(str(output_path))
        total_pages = out_doc.page_count
        out_doc.close()
        _cleanup_temp_pdfs(temp_pdfs)
        return True, total_pages

    except Exception:
        return False, 0


def _cleanup_temp_pdfs(temp_pdfs: list[Path]) -> None:
    """清理DOCX转换产生的临时PDF文件及其父目录。"""
    for pdf_path in temp_pdfs:
        try:
            if pdf_path.exists():
                pdf_path.unlink()
            # 尝试删除临时目录（仅当为空时）
            parent = pdf_path.parent
            if parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
        except Exception:
            pass


def _insert_image_as_pdf(out_doc: fitz.Document, img_path: Path) -> None:
    """将图片转为PDF页面并插入到文档中。"""
    img_doc = fitz.open()
    page = img_doc.new_page(width=595, height=842)  # A4尺寸
    rect = fitz.Rect(30, 30, 565, 812)
    page.insert_image(rect, filename=str(img_path))
    out_doc.insert_pdf(img_doc)
    img_doc.close()


def split_print_pdf(
    print_pdf: Path,
    payment_keywords: list[str] | None = None,
) -> tuple[Path | None, Path | None]:
    """将 print_{doc_no}.pdf 拆分为付款单主体PDF和审批流程PDF。

    规则:
    - P1（首页）→ PAYMENT（付款单主体）
    - P2+（后续页）→ APPROVAL（审批日志/审批流程）
    - 单页文件 → P1既是PAYMENT也是APPROVAL

    Args:
        print_pdf: print_文件路径
        payment_keywords: 付款单标题关键词（默认内置）

    Returns:
        (payment_pdf, approval_pdf)，任一为空则为None
    """
    if payment_keywords is None:
        payment_keywords = [
            "付款单", "合同付款单", "合同分摊付款单",
            "报销单", "业务招待报销单", "差旅报销单",
            "费用报销单",
        ]

    try:
        doc = fitz.open(str(print_pdf))
    except Exception:
        return None, None

    if doc.page_count == 0:
        doc.close()
        return None, None

    pc = doc.page_count
    doc.close()

    tmp_dir = Path(tempfile.gettempdir()) / "pdf_utils_split"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    stem = print_pdf.stem

    # P1 → PAYMENT
    payment_pdf = tmp_dir / f"{stem}_payment.pdf"
    try:
        out = fitz.open()
        src = fitz.open(str(print_pdf))
        out.insert_pdf(src, from_page=0, to_page=0)
        out.save(str(payment_pdf))
        out.close()
        src.close()
    except Exception:
        payment_pdf = None

    # P2+ → APPROVAL
    if pc > 1:
        approval_pdf = tmp_dir / f"{stem}_approval.pdf"
        try:
            out = fitz.open()
            src = fitz.open(str(print_pdf))
            for idx in range(1, pc):
                out.insert_pdf(src, from_page=idx, to_page=idx)
            out.save(str(approval_pdf))
            out.close()
            src.close()
        except Exception:
            approval_pdf = None
    else:
        # 单页: 原始文件整体也作为APPROVAL
        approval_pdf = print_pdf

    return payment_pdf, approval_pdf


def extract_pages_by_indices(
    src_pdf: Path,
    keep_indices: list[int],
    output_path: Path,
) -> bool:
    """从PDF中提取指定页面，生成新PDF。

    Args:
        src_pdf: 源PDF路径
        keep_indices: 要保留的页面索引列表
        output_path: 输出路径

    Returns:
        是否成功
    """
    if not keep_indices:
        return False

    try:
        out = fitz.open()
        src = fitz.open(str(src_pdf))
        for idx in keep_indices:
            out.insert_pdf(src, from_page=idx, to_page=idx)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        out.save(str(output_path))
        out.close()
        src.close()
        return True
    except Exception:
        return False


def extract_text_from_page(doc: fitz.Document, page_index: int) -> str:
    """安全提取页面文本。"""
    try:
        return doc[page_index].get_text() or ""
    except Exception:
        return ""


def get_page_count(pdf_path: Path) -> int:
    """获取PDF页数，失败返回0。"""
    try:
        doc = fitz.open(str(pdf_path))
        count = doc.page_count
        doc.close()
        return count
    except Exception:
        return 0


def is_receipt_page(text: str) -> bool:
    """判断页面是否为回单页。"""
    return bool(
        re.search(r'回单|付款回单|收付款业务回单', text)
    ) if text else False


def open_pdf(pdf_path: Path | str) -> fitz.Document:
    """安全打开PDF文件，返回 fitz.Document 对象。

    统一封装 fitz.open(str(path)) 模式，避免各处重复 str() 转换。
    调用方负责在 finally 块中 doc.close()。

    Args:
        pdf_path: PDF文件路径（Path 或 str）

    Returns:
        打开的 fitz.Document 对象

    Raises:
        Exception: 文件无法打开时抛出
    """
    return fitz.open(str(pdf_path))


# 导入re供is_receipt_page使用
import re