"""Worker Agent - 处理单条记录的完整流水线（打印、附件下载、PDF合并）。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from ledger_export import COMPANY_CODE_MAP, get_project_name
from logger import log_operation, log_error, log_audit
from page_utils import recover_from_error
from utils.ledger_utils import resolve_under
import config
from print_detail import DetailPageHandler

if TYPE_CHECKING:
    from browser_manager import BrowserManager
    from print_worker import PrintWorker
    from attachment_manager import AttachmentManager, AttachmentInfo
    from application_exporter import ApplicationExporter
    from pdf_merger import PDFMerger
    from status_tracker import StatusTracker
    from audit_log import AuditLogger


def get_project_dir_name(company_code: str) -> str:
    """根据公司代码获取项目目录名。

    优先使用项目名称，未匹配时使用公司代码原值。

    Args:
        company_code: 公司代码。

    Returns:
        项目目录名（如"金湾"或公司代码原值）。
    """
    code_str = str(company_code or "").strip()
    project_name = COMPANY_CODE_MAP.get(code_str)
    return project_name if project_name else code_str


def get_fee_category_dir_name(business_source: str) -> str:
    """根据业务来源获取费用类别目录名。

    - 业务招待报销单 -> 招待费
    - 差旅报销单 -> 差旅费
    - 其他 -> 其他

    Args:
        business_source: 业务来源名称。

    Returns:
        费用类别目录名。
    """
    source = str(business_source or "").strip()
    if "招待" in source:
        return "招待费"
    if "差旅" in source or "出差" in source:
        return "差旅费"
    return "其他"


def build_record_save_dir(
    save_root: str, company_code: str, business_source: str, document_no: str,
) -> str:
    """构建按项目归属和费用类别组织的记录保存目录。

    目录结构：{save_root}/{项目名}/{费用类别}/{单据编号}/

    Args:
        save_root: 保存根目录。
        company_code: 公司代码。
        business_source: 业务来源。
        document_no: 单据编号。

    Returns:
        完整的记录保存目录路径。
    """
    project_dir = get_project_dir_name(company_code)
    fee_category_dir = get_fee_category_dir_name(business_source)
    # document_no 为服务端数据，resolve_under 清洗并校验不逃逸 save_root
    return str(resolve_under(save_root, project_dir, fee_category_dir, document_no))


class WorkerAgent:
    """Worker Agent：处理单条记录的打印、附件下载、PDF合并完整流水线。"""

    def __init__(
        self,
        agent_id: int,
        browser_manager: BrowserManager,
        print_worker: PrintWorker,
        attachment_manager: AttachmentManager,
        application_exporter: ApplicationExporter,
        pdf_merger: PDFMerger,
        status_tracker: StatusTracker,
        audit_logger: AuditLogger,
    ) -> None:
        """初始化 Worker Agent。

        Args:
            agent_id: 工作器编号，用于日志标识。
            browser_manager: 浏览器管理器实例。
            print_worker: 打印工作器实例。
            attachment_manager: 附件管理器实例。
            application_exporter: 申请单导出器实例。
            pdf_merger: PDF合并器实例。
            status_tracker: 状态追踪器实例。
            audit_logger: 审计日志记录器实例。
        """
        self.agent_id = agent_id
        self._bm = browser_manager
        self._print_worker = print_worker
        self._detail_handler = DetailPageHandler(browser_manager)
        self._attachment_manager = attachment_manager
        self._application_exporter = application_exporter
        self._pdf_merger = pdf_merger
        self._status_tracker = status_tracker
        self._audit_logger = audit_logger

    # ── 步骤子方法 ──

    def _init_record_result(self, record: dict, save_dir: str) -> tuple[str, str, str]:
        """提取记录字段、构建保存目录、创建初始结果字典。

        Args:
            record: 工单记录字典。
            save_dir: 文件保存根目录。

        Returns:
            (record_id, record_save_dir, result) 三元组。
        """
        document_no = record.get("document_no", "")
        record_id = document_no
        company_code = record.get("company_code", "")
        business_source = record.get("business_source", "")

        # 按项目归属和费用类别构建保存目录
        record_save_dir = build_record_save_dir(
            save_dir, company_code, business_source, document_no,
        )
        Path(record_save_dir).mkdir(parents=True, exist_ok=True)

        result: dict = {
            "record_id": record_id,
            "document_no": document_no,
            "company_code": company_code,
            "business_source": business_source,
            "project_name": get_project_name(company_code),
            "fee_category": get_fee_category_dir_name(business_source),
            "save_dir": record_save_dir,
            "print_status": "pending",
            "attachment_status": "pending",
            "application_status": "pending",
            "merge_status": "pending",
            "overall_status": "pending",
            "pdf_path": "",
            "merged_pdf_path": "",
            "application_results": [],
            "error_messages": [],
        }

        log_operation(
            f"Worker-{self.agent_id}",
            f"开始处理记录: {document_no} (项目: {result['project_name']}, "
            f"类别: {result['fee_category']})",
        )

        return record_id, record_save_dir, result

    async def _open_detail_page(self, record: dict, document_no: str, record_id: str, result: dict):
        """打开工单详情页（含重试）。

        Args:
            record: 工单记录字典。
            document_no: 单据编号。
            record_id: 记录标识（用于状态追踪）。
            result: 结果字典（将更新 document_no）。

        Returns:
            详情页 frame 对象。

        Raises:
            RuntimeError: 详情页打开失败。
        """
        detail_frame = None
        opened_doc_no = None
        for detail_attempt in range(2):
            try:
                self._status_tracker.update_status(record_id, "print_status", "in_progress")
                self._audit_logger.log_operation("print", "开始打开详情页", record_id, "success")

                detail_frame, opened_doc_no = await self._detail_handler.open_detail_by_record(record)
                if detail_frame:
                    result["document_no"] = opened_doc_no or document_no
                    log_operation(f"Worker-{self.agent_id}", "详情页打开成功")
                    break
            except Exception as e:
                if detail_attempt < 1:
                    log_operation(f"Worker-{self.agent_id}", f"详情页打开失败，等待重试: {e}")
                    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                    continue
                else:
                    raise
        else:
            if not detail_frame:
                raise RuntimeError("打开工单详情页失败: 详情页未加载")

        if not detail_frame:
            raise RuntimeError("打开工单详情页失败")

        return detail_frame

    async def _print_approval(self, detail_frame, document_no: str, save_dir: str, record_id: str, result: dict) -> None:
        """打印审批历史表单为 PDF 并更新结果。

        Args:
            detail_frame: 详情页 frame。
            document_no: 单据编号。
            save_dir: 记录保存目录。
            record_id: 记录标识。
            result: 结果字典。
        """
        print_pdf_path = str(Path(save_dir) / f"print_{document_no}.pdf")
        try:
            print_ok = await self._detail_handler.print_approval_history(
                detail_frame, document_no, print_pdf_path,
            )
            if print_ok:
                result["print_status"] = "completed"
                result["pdf_path"] = print_pdf_path
                self._status_tracker.update_status(record_id, "print_status", "completed")
                self._audit_logger.log_operation("print", "审批历史打印成功", record_id, "success")
            else:
                raise RuntimeError("打印审批历史表单失败")
        except Exception as e:
            result["print_status"] = "failed"
            result["error_messages"].append(f"打印审批历史失败: {e}")
            self._status_tracker.update_status(record_id, "print_status", "failed", error=str(e))
            self._audit_logger.log_operation("print", f"打印审批历史失败: {e}", record_id, "failure", error=str(e))

    async def _download_attachments(self, detail_frame, document_no: str, save_dir: str, record_id: str, result: dict) -> None:
        """下载详情页中的所有附件/发票并更新结果。

        Args:
            detail_frame: 详情页 frame。
            document_no: 单据编号。
            save_dir: 记录保存目录。
            record_id: 记录标识。
            result: 结果字典。
        """
        attachments: list[AttachmentInfo] = []
        try:
            self._status_tracker.update_status(record_id, "attachment_status", "in_progress")
            self._audit_logger.log_operation("download", "开始下载附件", record_id, "success")

            attachments = await self._attachment_manager.download_detail_attachments(
                detail_frame, document_no, save_dir,
            )

            if attachments:
                success_count = sum(1 for a in attachments if a.is_success)
                fail_count = len(attachments) - success_count

                if fail_count == 0:
                    result["attachment_status"] = "completed"
                    self._status_tracker.update_status(record_id, "attachment_status", "completed")
                elif success_count > 0:
                    result["attachment_status"] = "completed"
                    result["error_messages"].append(f"部分附件下载失败({fail_count}/{len(attachments)})")
                    self._status_tracker.update_status(
                        record_id, "attachment_status", "completed",
                        error=f"部分失败({fail_count}/{len(attachments)})",
                    )
                else:
                    result["attachment_status"] = "failed"
                    result["error_messages"].append("所有附件下载失败")
                    self._status_tracker.update_status(
                        record_id, "attachment_status", "failed",
                        error="所有附件下载失败",
                    )

                self._audit_logger.log_operation(
                    "download",
                    f"附件下载完成: 成功{success_count}/{len(attachments)}",
                    record_id,
                    "success" if fail_count == 0 else "warning",
                )
            else:
                result["attachment_status"] = "completed"
                self._status_tracker.update_status(record_id, "attachment_status", "completed")
                self._audit_logger.log_operation("download", "无附件需下载", record_id, "success")

        except Exception as e:
            result["attachment_status"] = "failed"
            result["error_messages"].append(f"附件下载异常: {e}")
            self._status_tracker.update_status(record_id, "attachment_status", "failed", error=str(e))
            self._audit_logger.log_operation("download", f"附件下载异常: {e}", record_id, "failure", error=str(e))

    async def _export_applications(self, detail_frame, document_no: str, business_source: str, save_dir: str, record_id: str, result: dict) -> None:
        """导出关联的申请单及审批表并更新结果。

        Args:
            detail_frame: 详情页 frame。
            document_no: 单据编号。
            business_source: 业务来源。
            save_dir: 记录保存目录。
            record_id: 记录标识。
            result: 结果字典。
        """
        try:
            self._status_tracker.update_status(record_id, "application_status", "in_progress")
            self._audit_logger.log_operation("application", "开始导出申请单", record_id, "success")

            application_results = await self._application_exporter.export_application_forms(
                detail_frame, document_no, business_source, save_dir,
            )

            result["application_results"] = application_results
            if application_results:
                success_count = sum(1 for r in application_results if r.get("is_success"))
                fail_count = len(application_results) - success_count

                if fail_count == 0:
                    result["application_status"] = "completed"
                    self._status_tracker.update_status(record_id, "application_status", "completed")
                elif success_count > 0:
                    result["application_status"] = "completed"
                    result["error_messages"].append(f"部分申请单导出失败({fail_count}/{len(application_results)})")
                    self._status_tracker.update_status(
                        record_id, "application_status", "completed",
                        error=f"部分失败({fail_count}/{len(application_results)})",
                    )
                else:
                    result["application_status"] = "failed"
                    result["error_messages"].append("所有申请单导出失败")
                    self._status_tracker.update_status(
                        record_id, "application_status", "failed",
                        error="所有申请单导出失败",
                    )

                self._audit_logger.log_operation(
                    "application",
                    f"申请单导出完成: 成功{success_count}/{len(application_results)}",
                    record_id,
                    "success" if fail_count == 0 else "warning",
                )
            else:
                result["application_status"] = "completed"
                self._status_tracker.update_status(record_id, "application_status", "completed")
                self._audit_logger.log_operation("application", "无申请单需导出", record_id, "success")

        except Exception as e:
            result["application_status"] = "failed"
            result["error_messages"].append(f"申请单导出异常: {e}")
            self._status_tracker.update_status(record_id, "application_status", "failed", error=str(e))
            self._audit_logger.log_operation("application", f"申请单导出异常: {e}", record_id, "failure", error=str(e))

    def _merge_record_files(self, record_id: str, save_dir: str, result: dict) -> None:
        """合并打印 PDF 与附件为单个 PDF 并更新结果。

        Args:
            record_id: 记录标识。
            save_dir: 记录保存目录。
            result: 结果字典。
        """
        if result["attachment_status"] in ("completed",) and Path(save_dir).exists():
            try:
                self._status_tracker.update_status(record_id, "merge_status", "in_progress")
                self._audit_logger.log_operation("merge", "开始合并PDF", record_id, "success")

                merge_result = self._pdf_merger.merge_record_files(
                    record_id, save_dir, save_dir,
                )

                if merge_result.is_success:
                    result["merge_status"] = "completed"
                    result["merged_pdf_path"] = merge_result.merged_pdf_path
                    self._status_tracker.update_status(record_id, "merge_status", "completed")
                    self._audit_logger.log_operation(
                        "merge", f"合并成功: {merge_result.merged_pdf_path}",
                        record_id, "success",
                    )
                else:
                    result["merge_status"] = "failed"
                    result["error_messages"].append(merge_result.error_message)
                    self._status_tracker.update_status(
                        record_id, "merge_status", "failed",
                        error=merge_result.error_message,
                    )
                    self._audit_logger.log_operation(
                        "merge", f"合并失败: {merge_result.error_message}",
                        record_id, "failure", error=merge_result.error_message,
                    )

            except Exception as e:
                result["merge_status"] = "failed"
                result["error_messages"].append(f"合并异常: {e}")
                self._status_tracker.update_status(record_id, "merge_status", "failed", error=str(e))
                self._audit_logger.log_operation("merge", f"合并异常: {e}", record_id, "failure", error=str(e))
        else:
            result["merge_status"] = "completed"
            self._status_tracker.update_status(record_id, "merge_status", "completed")

    def _compute_overall_status(self, record_id: str, result: dict) -> None:
        """根据各步骤状态确定整体状态。

        Args:
            record_id: 记录标识。
            result: 结果字典。
        """
        current_status = self._status_tracker.get_status(record_id)
        if current_status is not None:
            result["overall_status"] = current_status.overall_status
        else:
            statuses = [
                result["print_status"],
                result["attachment_status"],
                result["application_status"],
                result["merge_status"],
            ]
            if all(s == "completed" for s in statuses):
                result["overall_status"] = "completed"
            elif any(s == "failed" for s in statuses):
                result["overall_status"] = "partial" if any(s == "completed" for s in statuses) else "failed"
            else:
                result["overall_status"] = "processing"

    # ── 主入口 ──

    async def process_record(self, record: dict, save_dir: str) -> dict:
        """处理付款池会计单条记录的完整流水线。

        步骤：
        1. 通过 viewDocDetail 打开工单详情页
        2. 打印完整审批历史表单为 PDF
        3. 下载详情页中的所有附件/发票
        4. 导出关联的申请单（业务招待申请单/出差申请单）及审批表为 PDF
        5. 关闭详情页
        6. 合并打印 PDF 与附件为单个 PDF
        7. 更新整体状态

        文件按项目归属和费用类别组织：
        {save_dir}/{项目名}/{招待费|差旅费}/{单据编号}/

        Args:
            record: 工单记录字典，需包含 document_no、source_document_type、
                    source_document_id、company_code、business_source 字段。
            save_dir: 文件保存根目录。

        Returns:
            处理结果字典，包含各步骤状态和路径。
        """
        # 步骤 0：提取字段、构建目录、初始化结果
        record_id, record_save_dir, result = self._init_record_result(record, save_dir)
        document_no = record.get("document_no", "")
        business_source = record.get("business_source", "")

        # 使用页面操作锁保护整个记录处理流程，确保同一时间只有一个 Worker 操作主 Page
        # 当前架构下所有组件（DetailPageHandler、AttachmentManager 等）共享主 Page，
        # 必须互斥访问以避免并发冲突
        async with self._bm.page_operation(f"Worker-{self.agent_id} 处理 {document_no}"):

            # 步骤 1：打开工单详情页
            detail_frame = await self._open_detail_page(record, document_no, record_id, result)

            # 步骤 2：打印审批历史表单
            await self._print_approval(detail_frame, document_no, record_save_dir, record_id, result)

            # 步骤 3：下载附件和发票
            await self._download_attachments(detail_frame, document_no, record_save_dir, record_id, result)

            # 步骤 4：导出申请单（业务招待申请单/出差申请单）及审批表
            await self._export_applications(detail_frame, document_no, business_source, record_save_dir, record_id, result)

            # 步骤 5：关闭详情页
            try:
                await self._detail_handler.close_detail()
            except Exception as e:
                log_error(f"Worker-{self.agent_id} 关闭详情页失败", e)

        # 步骤 6：合并打印 PDF 与附件为单个 PDF
        self._merge_record_files(record_id, record_save_dir, result)

        # 步骤 7：更新整体状态
        self._compute_overall_status(record_id, result)

        log_operation(
            f"Worker-{self.agent_id}",
            f"记录处理完成: {document_no}, 整体状态: {result['overall_status']}",
        )
        log_audit(
            "记录处理", document_no,
            f"完成({result['overall_status']})",
        )

        return result

    async def run(self, records: list[dict], save_dir: str) -> list[dict]:
        """顺序处理一批记录，单条失败不影响后续。

        Args:
            records: 记录字典列表。
            save_dir: 文件保存根目录。

        Returns:
            处理结果列表，每条记录对应一个结果字典。
        """
        results: list[dict] = []
        total = len(records)

        log_operation(
            f"Worker-{self.agent_id}",
            f"开始处理批次: 共 {total} 条记录",
        )

        for idx, record in enumerate(records, 1):
            document_no = record.get("document_no", f"record_{idx}")
            log_operation(
                f"Worker-{self.agent_id}",
                f"处理进度: {idx}/{total} | 当前: {document_no}",
            )

            try:
                result = await self.process_record(record, save_dir)
                results.append(result)
            except Exception as e:
                log_error(
                    f"Worker-{self.agent_id} 记录处理异常",
                    f"单据编号: {document_no}, 错误: {e}",
                )
                results.append({
                    "record_id": document_no,
                    "document_no": document_no,
                    "print_status": "failed",
                    "attachment_status": "pending",
                    "merge_status": "pending",
                    "overall_status": "failed",
                    "pdf_path": "",
                    "merged_pdf_path": "",
                    "error_messages": [f"处理异常: {e}"],
                })

        # 汇总统计
        completed = sum(1 for r in results if r["overall_status"] == "completed")
        failed = sum(1 for r in results if r["overall_status"] == "failed")
        partial = sum(1 for r in results if r["overall_status"] == "partial")

        log_operation(
            f"Worker-{self.agent_id}",
            f"批次处理完成: 共 {total}, 完成: {completed}, "
            f"部分完成: {partial}, 失败: {failed}",
        )

        return results

    async def _recover_browser(self) -> None:
        """尝试恢复浏览器到可用状态。"""
        try:
            page = await self._bm.get_page()
            await recover_from_error(page)
        except Exception as e:
            log_error(f"Worker-{self.agent_id} 浏览器恢复失败", e)

    async def close(self) -> None:
        """清理 Worker 资源：关闭该 Worker 专属的浏览器页面（若已创建）。

        Worker Page 采用懒创建策略，若处理过程中未创建则无需关闭。
        应在 Worker 处理完所有记录后由协调器调用。
        """
        try:
            await self._bm.close_worker_page(self.agent_id)
            log_operation(f"Worker-{self.agent_id}", "Worker 页面资源已清理")
        except Exception as e:
            log_error(f"Worker-{self.agent_id} 关闭页面资源失败", e)
