"""PDF 合并与验证模块 - 多文件合并、图片转 PDF、批量处理。"""

from pathlib import Path

from pypdf import PdfReader, PdfWriter

from attachment_manager import MergeResult
from logger import log_operation, log_error, log_audit

# 支持的图片扩展名
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif"}

# 支持的文件扩展名（PDF + 图片）
_SUPPORTED_EXTENSIONS = {".pdf"} | _IMAGE_EXTENSIONS


class PDFMerger:
    """PDF 文件合并与验证工具，支持图片转 PDF 和批量处理。"""

    def __init__(self) -> None:
        """初始化 PDF 合并器。"""
        self._reportlab_available = self._check_reportlab()

    @staticmethod
    def _check_reportlab() -> bool:
        """检查 reportlab 是否可用。

        Returns:
            reportlab 是否已安装。
        """
        try:
            import reportlab  # noqa: F401

            return True
        except ImportError:
            return False

    def merge_pdfs(self, file_paths: list[str], output_path: str) -> bool:
        """将多个文件合并为一个 PDF。

        对于 PDF 文件直接合并；对于图片文件尝试转换为 PDF 后合并；
        不支持的格式跳过并记录警告。

        Args:
            file_paths: 待合并文件路径列表。
            output_path: 合并后 PDF 的输出路径。

        Returns:
            合并是否成功。
        """
        log_operation("合并PDF", f"文件数: {len(file_paths)}, 输出: {output_path}")

        if not file_paths:
            log_error("合并PDF", "文件列表为空")
            return False

        writer = PdfWriter()
        merged_count = 0
        skipped_files: list[str] = []

        for file_path in file_paths:
            path = Path(file_path)
            if not path.exists():
                log_error("合并PDF", f"文件不存在: {file_path}")
                skipped_files.append(file_path)
                continue

            ext = path.suffix.lower()

            if ext == ".pdf":
                # 直接合并 PDF
                if self._append_pdf(writer, file_path):
                    merged_count += 1
                else:
                    skipped_files.append(file_path)

            elif ext in _IMAGE_EXTENSIONS:
                # 图片转 PDF 后合并
                pdf_path = self._image_to_pdf(file_path)
                if pdf_path and self._append_pdf(writer, pdf_path):
                    merged_count += 1
                else:
                    skipped_files.append(file_path)

            else:
                log_error(
                    "合并PDF",
                    f"不支持的文件格式: {ext}，跳过 {file_path}",
                )
                skipped_files.append(file_path)

        if merged_count == 0:
            log_error("合并PDF", "没有成功合并任何文件")
            return False

        # 写入合并后的 PDF
        try:
            output = Path(output_path)
            output.parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, "wb") as f:
                writer.write(f)
            log_operation(
                "合并PDF完成",
                f"成功合并 {merged_count} 个文件"
                + (f"，跳过 {len(skipped_files)} 个" if skipped_files else ""),
            )
            return True
        except Exception as e:
            log_error("写入合并PDF失败", e)
            return False

    def validate_pdf(self, filepath: str) -> bool:
        """验证 PDF 文件是否有效。

        检查文件存在、非空、且可被 pypdf 正常读取。

        Args:
            filepath: PDF 文件路径。

        Returns:
            PDF 是否有效。
        """
        path = Path(filepath)

        if not path.exists():
            log_error("验证PDF", f"文件不存在: {filepath}")
            return False

        if path.stat().st_size == 0:
            log_error("验证PDF", f"文件为空: {filepath}")
            return False

        reader = None
        try:
            reader = PdfReader(filepath)
            _ = len(reader.pages)
            return True
        except Exception as e:
            log_error(f"验证PDF失败 ({filepath})", e)
            return False
        finally:
            if reader is not None:
                reader.close()

    def get_pdf_info(self, filepath: str) -> dict:
        """获取 PDF 文件信息。

        Args:
            filepath: PDF 文件路径。

        Returns:
            包含 page_count, file_size, is_valid 的字典。
        """
        info: dict = {
            "page_count": 0,
            "file_size": 0,
            "is_valid": False,
        }

        path = Path(filepath)
        if not path.exists():
            return info

        info["file_size"] = path.stat().st_size

        reader = None
        try:
            reader = PdfReader(filepath)
            info["page_count"] = len(reader.pages)
            info["is_valid"] = True
        except Exception as e:
            log_error(f"读取PDF信息失败 ({filepath})", e)
        finally:
            if reader is not None:
                reader.close()

        return info

    def merge_record_files(
        self, record_id: str, file_dir: str, output_dir: str
    ) -> MergeResult:
        """合并单个工单的所有下载文件。

        在 file_dir 中查找所有已下载文件，按附件优先、发票在后的
        顺序排列，合并为单个 PDF。

        Args:
            record_id: 工单记录 ID。
            file_dir: 下载文件所在目录。
            output_dir: 合并 PDF 输出目录。

        Returns:
            合并结果。
        """
        log_operation("合并工单文件", f"工单: {record_id}")

        result = MergeResult(
            record_id=record_id,
            merged_pdf_path="",
            total_pages=0,
            total_size=0,
            source_files=[],
            is_success=False,
        )

        # 递归查找目录中的所有文件
        dir_path = Path(file_dir)
        if not dir_path.exists():
            result.error_message = f"目录不存在: {file_dir}"
            log_error("合并工单文件", result.error_message)
            return result

        all_files = [
            str(f) for f in dir_path.rglob("*") if f.is_file()
        ]

        if not all_files:
            result.error_message = f"目录中无文件: {file_dir}"
            log_error("合并工单文件", result.error_message)
            return result

        # 按类型排序：附件在前，发票在后
        sorted_files = self._sort_files_by_type(all_files)

        # 合并输出路径
        output_path = str(Path(output_dir) / f"{record_id}_合并.pdf")
        Path(output_dir).mkdir(parents=True, exist_ok=True)

        # 执行合并
        success = self.merge_pdfs(sorted_files, output_path)

        if success:
            # 验证合并结果
            pdf_info = self.get_pdf_info(output_path)
            is_valid = self.validate_pdf(output_path)

            result.merged_pdf_path = output_path
            result.total_pages = pdf_info["page_count"]
            result.total_size = pdf_info["file_size"]
            result.source_files = sorted_files
            result.is_success = is_valid

            if not is_valid:
                result.error_message = "合并后的 PDF 验证失败"
                log_error("合并工单文件", result.error_message)
            else:
                log_operation(
                    "工单文件合并成功",
                    f"工单: {record_id}, 页数: {result.total_pages}, "
                    f"大小: {result.total_size} bytes",
                )

            # 记录缺失的附件（下载失败的）
            result.missing_attachments = [
                f for f in all_files if f not in sorted_files
            ]

            log_audit("合并工单文件", record_id, "成功" if is_valid else "验证失败")
        else:
            result.error_message = "PDF 合并操作失败"
            result.source_files = all_files
            log_audit("合并工单文件", record_id, "失败")

        return result

    def batch_merge(
        self, record_dirs: dict[str, str], output_dir: str
    ) -> list[MergeResult]:
        """批量合并多个工单的文件。

        Args:
            record_dirs: 工单 ID 到下载目录的映射。
            output_dir: 合并 PDF 输出目录。

        Returns:
            每个工单的合并结果列表。
        """
        log_operation("批量合并", f"工单数: {len(record_dirs)}")
        results: list[MergeResult] = []

        for record_id, file_dir in record_dirs.items():
            result = self.merge_record_files(record_id, file_dir, output_dir)
            results.append(result)

        success_count = sum(1 for r in results if r.is_success)
        log_operation(
            "批量合并完成",
            f"成功: {success_count}/{len(results)}",
        )

        return results

    # ---- 内部辅助方法 ----

    @staticmethod
    def _append_pdf(writer: PdfWriter, pdf_path: str) -> bool:
        """将单个 PDF 追加到 PdfWriter。

        Args:
            writer: PdfWriter 实例。
            pdf_path: 待追加的 PDF 文件路径。

        Returns:
            追加是否成功。
        """
        reader = None
        try:
            reader = PdfReader(pdf_path)
            for page in reader.pages:
                writer.add_page(page)
            return True
        except Exception as e:
            log_error(f"追加PDF失败 ({pdf_path})", e)
            return False
        finally:
            if reader is not None:
                reader.close()

    def _image_to_pdf(self, image_path: str) -> str | None:
        """将图片文件转换为 PDF。

        优先使用 reportlab 进行转换；如果 reportlab 不可用则返回 None。

        Args:
            image_path: 图片文件路径。

        Returns:
            转换后的 PDF 文件路径，失败返回 None。
        """
        if not self._reportlab_available:
            log_error(
                "图片转PDF",
                "reportlab 未安装，无法转换图片。请运行: pip install reportlab",
            )
            return None

        try:
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.utils import ImageReader
            from reportlab.pdfgen import canvas

            img_path = Path(image_path)
            pdf_path = str(img_path.with_suffix(".pdf"))

            # 读取图片尺寸
            img_reader = ImageReader(image_path)
            img_width, img_height = img_reader.getSize()

            # 计算缩放以适应 A4 页面
            page_width, page_height = A4
            margin = 36  # 0.5 inch margin
            available_w = page_width - 2 * margin
            available_h = page_height - 2 * margin

            scale = min(available_w / img_width, available_h / img_height)
            draw_w = img_width * scale
            draw_h = img_height * scale
            x = (page_width - draw_w) / 2
            y = (page_height - draw_h) / 2

            c = canvas.Canvas(pdf_path, pagesize=A4)
            c.drawImage(
                ImageReader(image_path),
                x, y,
                draw_w, draw_h,
            )
            c.save()

            log_operation("图片转PDF成功", f"{image_path} -> {pdf_path}")
            return pdf_path

        except Exception as e:
            log_error(f"图片转PDF失败 ({image_path})", e)
            return None

    @staticmethod
    def _sort_files_by_type(file_paths: list[str]) -> list[str]:
        """按文件类型排序：附件在前，发票在后。

        根据文件名中的关键词判断类型，同类型内按文件名排序。

        Args:
            file_paths: 文件路径列表。

        Returns:
            排序后的文件路径列表。
        """
        invoice_keywords = ["发票", "invoice", "receipt", "票据"]

        def sort_key(path_str: str) -> tuple[int, str]:
            name_lower = Path(path_str).name.lower()
            is_invoice = any(kw in name_lower for kw in invoice_keywords)
            # 附件 (0) 在前，发票 (1) 在后
            return (1 if is_invoice else 0, name_lower)

        return sorted(file_paths, key=sort_key)
