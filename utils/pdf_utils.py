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
import os
import shutil
import subprocess
import tempfile

import fitz


def _libreoffice_candidates() -> list[str]:
    """LibreOffice 可执行文件候选（先常见安装路径，再 PATH）。"""
    cands: list[str] = []
    env_path = os.getenv("LIBREOFFICE_PATH", "").strip()
    if env_path:
        cands.append(env_path)
    if os.name == "nt":
        for base in (r"C:\Program Files\LibreOffice\program",
                     r"C:\Program Files (x86)\LibreOffice\program"):
            for exe in ("soffice.exe", "soffice.com"):
                p = Path(base) / exe
                cands.append(str(p))
    cands.extend(["libreoffice", "soffice"])
    return cands


def _convert_with_libreoffice(docx_path: Path, tmp_dir: str) -> Path | None:
    """调用 LibreOffice headless 转 PDF（不依赖 PATH）。"""
    pdf_path = Path(tmp_dir) / (docx_path.stem + ".pdf")
    for exe in _libreoffice_candidates():
        if os.path.isabs(exe) and not Path(exe).exists():
            continue
        try:
            result = subprocess.run(
                [exe, "--headless", "--convert-to", "pdf",
                 "--outdir", tmp_dir, str(docx_path)],
                capture_output=True,
                timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 0:
            return pdf_path
    return None


def _convert_with_word_com(docx_path: Path, tmp_dir: str) -> Path | None:
    """用本机 Word COM 转 PDF（支持 .doc/.docx，需 pywin32 + Word）。"""
    try:
        import pythoncom  # type: ignore
        import win32com.client  # type: ignore
    except ImportError:
        return None

    pdf_path = Path(tmp_dir) / (docx_path.stem + ".pdf")
    word = None
    doc = None
    try:
        pythoncom.CoInitialize()
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(
            str(docx_path.resolve()),
            ReadOnly=True,
            AddToRecentFiles=False,
            Visible=False,
        )
        # wdExportFormatPDF = 17
        doc.ExportAsFixedFormat(str(pdf_path), 17)
        if pdf_path.exists() and pdf_path.stat().st_size > 0:
            return pdf_path
        return None
    except Exception:
        return None
    finally:
        try:
            if doc is not None:
                doc.Close(False)
        except Exception:
            pass
        try:
            if word is not None:
                word.Quit()
        except Exception:
            pass
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass


def _convert_docx_to_pdf(docx_path: Path) -> Path | None:
    """将DOCX/DOC文件转换为PDF。

    转换链：docx2pdf（若安装）→ LibreOffice（路径探测）→ 本机 Word COM。
    2026-12 修复：原实现只认 PATH 中的 libreoffice，本机实际装在
    Program Files；docx2pdf 又未安装，导致所有 .doc/.docx 附件转换失败，
    且失败件会随中间目录清理而丢失。

    Args:
        docx_path: DOCX/DOC 文件路径

    Returns:
        转换后的临时PDF路径，失败返回 None
    """
    tmp_dir = tempfile.mkdtemp(prefix="fssc_doc2pdf_")
    success = False
    try:
        pdf_path = Path(tmp_dir) / (docx_path.stem + ".pdf")

        # 1) docx2pdf（部分环境已装；未装则跳过）
        try:
            from docx2pdf import convert  # type: ignore

            convert(str(docx_path), str(pdf_path))
            if pdf_path.exists() and pdf_path.stat().st_size > 0:
                success = True
                return pdf_path
        except Exception:
            pass

        # 2) LibreOffice（显式路径探测，避免 PATH 缺失）
        pdf = _convert_with_libreoffice(docx_path, tmp_dir)
        if pdf is not None:
            success = True
            return pdf

        # 3) Word COM（.doc/.docx 都支持）
        pdf = _convert_with_word_com(docx_path, tmp_dir)
        if pdf is not None:
            success = True
            return pdf

        return None
    except Exception:
        return None
    finally:
        # 失败时整目录清掉（可能留下半截 PDF）；成功时由调用方清理
        if not success:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def merge_pdfs(
    files: list[Path],
    output_path: Path,
    image_exts: set[str] | None = None,
    docx_exts: set[str] | None = None,
    skipped: list[Path] | None = None,
) -> tuple[bool, int]:
    """将文件列表合并为单个PDF。

    支持的文件类型:
    - .pdf: 直接插入
    - .jpg/.jpeg/.png/.bmp/.tiff: 转为PDF后插入
    - .docx/.doc: 转换为PDF后插入（docx2pdf / LibreOffice / Word COM）

    Args:
        files: 要合并的文件路径列表
        output_path: 输出PDF路径
        image_exts: 图片扩展名集合（默认: {.jpg, .jpeg, .png, .bmp, .tiff}）
        docx_exts: DOCX扩展名集合（默认: {.docx, .doc}）
        skipped: 可选输出列表；未能并入 PDF 的源文件会追加到此处，
            调用方据此把附件另存到最终目录，避免中间目录清理后丢失。

    Returns:
        (是否成功, 总页数)
    """
    if not files:
        return False, 0

    if image_exts is None:
        image_exts = {".jpg", ".jpeg", ".png", ".bmp", ".tiff"}

    if docx_exts is None:
        docx_exts = {".docx", ".doc"}

    out_doc = None
    temp_pdfs: list[Path] = []  # 记录DOCX转换产生的临时PDF
    try:
        out_doc = fitz.open()

        for f in files:
            try:
                ext = f.suffix.lower()
                if ext == ".pdf":
                    doc = fitz.open(str(f))
                    try:
                        out_doc.insert_pdf(doc)
                    finally:
                        doc.close()
                elif ext in image_exts:
                    _insert_image_as_pdf(out_doc, f)
                elif ext in docx_exts:
                    pdf_tmp = _convert_docx_to_pdf(f)
                    if pdf_tmp and pdf_tmp.exists():
                        doc = fitz.open(str(pdf_tmp))
                        try:
                            out_doc.insert_pdf(doc)
                        finally:
                            doc.close()
                        temp_pdfs.append(pdf_tmp)
                    else:
                        # 转换失败不再静默跳过：附件缺失必须可见
                        _log_merge_skip(f, "DOCX转换失败")
                        _remember_skipped(skipped, f)
                else:
                    _log_merge_skip(f, "不支持的格式")
                    _remember_skipped(skipped, f)
            except Exception as e:
                # 单文件处理失败不影响整体，但必须留痕（附件缺失无告警是
                # 历史 P1 问题：合并仍返回成功，调用方无从知晓少了附件）
                _log_merge_skip(f, f"处理异常: {e}")
                _remember_skipped(skipped, f)

        if out_doc.page_count == 0:
            return False, 0

        output_path.parent.mkdir(parents=True, exist_ok=True)
        out_doc.save(str(output_path))
        return True, out_doc.page_count

    except Exception as e:
        _log_merge_skip(output_path, f"合并保存失败: {e}")
        return False, 0
    finally:
        # 资源保障：任何路径（含异常）都释放文档句柄并清理临时文件
        if out_doc is not None:
            try:
                out_doc.close()
            except Exception:
                pass
        _cleanup_temp_pdfs(temp_pdfs)


def _remember_skipped(skipped: list[Path] | None, f: Path) -> None:
    """把未能并入 PDF 的源文件记入调用方的 skipped 列表。"""
    if skipped is None:
        return
    try:
        skipped.append(Path(f))
    except Exception:
        pass


def _log_merge_skip(f: Path, reason: str) -> None:
    """记录合并过程中被跳过的文件（附件缺失告警）。"""
    try:
        from logger import log_error
        log_error("PDF合并-文件跳过", f"{getattr(f, 'name', f)}: {reason}")
    except Exception:
        # logger 不可用时兜底打印，仍不静默
        print(f"⚠️ PDF合并跳过 {getattr(f, 'name', f)}: {reason}")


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


def _get_image_dimensions(img_path: Path) -> tuple[int, int]:
    """读取图片像素尺寸，失败返回 (0, 0)。

    优先用 fitz.Pixmap（覆盖 jpg/png/bmp 等常用格式），失败回退 PIL，
    兼容 tiff 等 fitz 不支持的格式；两者都失败时返回 (0, 0)，
    调用方按竖版处理（保持旧行为）。

    Args:
        img_path: 图片文件路径

    Returns:
        (宽, 高) 像素尺寸
    """
    try:
        pix = fitz.Pixmap(str(img_path))
        try:
            return pix.width, pix.height
        finally:
            pix = None
    except Exception:
        pass

    try:
        from PIL import Image

        with Image.open(str(img_path)) as im:
            return im.size
    except Exception:
        return 0, 0


def _insert_image_as_pdf(out_doc: fitz.Document, img_path: Path) -> None:
    """将图片转为PDF页面并插入到文档中。

    横版图片（宽>高）使用横版A4页面（842x595）整页排版；
    竖版图片保持竖版A4（595x842）。避免银行回单、横向表格截图等
    横排内容被压进竖版页面后整体缩小、文字无法辨认。

    Args:
        out_doc: 目标PDF文档
        img_path: 图片文件路径
    """
    img_doc = fitz.open()
    try:
        img_w, img_h = _get_image_dimensions(img_path)
        if img_w > img_h:
            page_w, page_h = 842, 595  # A4 横版
        else:
            page_w, page_h = 595, 842  # A4 竖版
        margin = 30
        page = img_doc.new_page(width=page_w, height=page_h)
        rect = fitz.Rect(margin, margin, page_w - margin, page_h - margin)
        page.insert_image(rect, filename=str(img_path), keep_proportion=True)
        out_doc.insert_pdf(img_doc)
    finally:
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
    out = None
    src = None
    try:
        out = fitz.open()
        src = fitz.open(str(print_pdf))
        out.insert_pdf(src, from_page=0, to_page=0)
        out.save(str(payment_pdf))
    except Exception as e:
        _log_merge_skip(print_pdf, f"拆分P1失败: {e}")
        payment_pdf = None
    finally:
        for d in (out, src):
            if d is not None:
                try:
                    d.close()
                except Exception:
                    pass

    # P2+ → APPROVAL
    if pc > 1:
        approval_pdf = tmp_dir / f"{stem}_approval.pdf"
        out = None
        src = None
        try:
            out = fitz.open()
            src = fitz.open(str(print_pdf))
            for idx in range(1, pc):
                out.insert_pdf(src, from_page=idx, to_page=idx)
            out.save(str(approval_pdf))
        except Exception as e:
            _log_merge_skip(print_pdf, f"拆分P2+失败: {e}")
            approval_pdf = None
        finally:
            for d in (out, src):
                if d is not None:
                    try:
                        d.close()
                    except Exception:
                        pass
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