"""Orchestrator - 财务平台自动化系统的主协调器，统筹整个工作流。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Optional

from browser_manager import BrowserManager
from auth import AuthManager
from navigator import Navigator
from filter import DataFilter
from data_extractor import DataExtractor
from ledger_export import LedgerExporter
from gen_combined_payment_ledger import generate_combined_ledger
from reconciliation import ReconciliationEngine, ReconciliationReport
from print_worker import PrintWorker
from attachment_manager import AttachmentManager
from application_exporter import ApplicationExporter
from pdf_merger import PDFMerger
from status_tracker import StatusTracker
from audit_log import AuditLogger
from api_analyzer import APIAnalyzer
from api_client import APIClient
from worker_agent import WorkerAgent
from alert import AlertManager, create_notifier_from_config

import config
from config import (
    OUTPUT_DIR,
    LOG_DIR,
    DATE_START,
    DATE_END,
    BUSINESS_SOURCES,
    MAX_CONCURRENT_AGENTS,
    FSSC_URL,
)
from logger import logger, log_operation, log_error


class Orchestrator:
    """主协调器：统筹财务共享平台自动化的完整工作流。"""

    def __init__(
        self,
        headless: bool = False,
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
        sources: Optional[list[str]] = None,
        max_agents: Optional[int] = None,
        limit: Optional[int] = None,
        resume: bool = False,
        analyze_only: bool = False,
    ) -> None:
        """初始化协调器。

        Args:
            headless: 是否无头模式运行浏览器。
            date_start: 覆盖起始日期。
            date_end: 覆盖结束日期。
            sources: 覆盖业务来源列表。
            max_agents: 覆盖最大并发工作器数。
            limit: 限制处理的记录数量。
            resume: 是否从上次断点续跑。
            analyze_only: 是否仅运行API分析。
        """
        self.headless = headless
        self.date_start = date_start or DATE_START
        self.date_end = date_end or DATE_END
        self.sources = sources or BUSINESS_SOURCES
        self.max_agents = max_agents or MAX_CONCURRENT_AGENTS
        self.limit = limit
        self.resume = resume
        self.analyze_only = analyze_only

        # 核心组件（延迟初始化）
        self._browser_manager: Optional[BrowserManager] = None
        self._navigator: Optional[Navigator] = None
        self._data_filter: Optional[DataFilter] = None
        self._data_extractor: Optional[DataExtractor] = None
        self._ledger_exporter: Optional[LedgerExporter] = None
        self._reconciliation_engine: Optional[ReconciliationEngine] = None
        self._print_worker: Optional[PrintWorker] = None
        self._attachment_manager: Optional[AttachmentManager] = None
        self._pdf_merger: Optional[PDFMerger] = None
        self._status_tracker: Optional[StatusTracker] = None
        self._audit_logger: Optional[AuditLogger] = None
        self._api_analyzer: Optional[APIAnalyzer] = None
        self._api_client: Optional[APIClient] = None
        self._alert_manager: Optional[AlertManager] = None
        self._application_exporter: Optional[ApplicationExporter] = None

        # 运行时状态
        self._records: list[dict] = []
        self._ledger_path: str = ""
        self._reconciliation_report = None
        self._worker_results: list[dict] = []
        self._started_at: str = ""

    @property
    def records(self) -> list[dict]:
        """提取的记录列表。"""
        return self._records

    @property
    def ledger_path(self) -> str:
        """导出的台账文件路径。"""
        return self._ledger_path

    @property
    def reconciliation_report(self) -> Optional[ReconciliationReport]:
        """对账报告。"""
        return self._reconciliation_report

    @property
    def worker_results(self) -> list[dict]:
        """工作器处理结果。"""
        return self._worker_results

    async def setup(self) -> None:
        """初始化阶段：启动浏览器、登录、导航到目标页面。"""
        self._started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_operation("协调器", "开始初始化")
        self._audit_logger = AuditLogger(str(LOG_DIR))
        self._audit_logger.log_operation("login", "系统启动", status="success")

        # 启动浏览器
        self._browser_manager = BrowserManager(headless=self.headless)
        await self._browser_manager.start()
        log_operation("协调器", "浏览器启动完成")

        # 登录
        auth = AuthManager(self._browser_manager)
        login_ok = await auth.login()
        if not login_ok:
            raise RuntimeError("登录失败，无法继续")
        self._audit_logger.log_operation("login", "用户登录", status="success")

        # 导航到目标页面
        self._navigator = Navigator(self._browser_manager)
        nav_ok = await self._navigator.navigate_to_target()
        if not nav_ok:
            raise RuntimeError("导航到目标页面失败")

        # 初始化告警管理器
        notifier = create_notifier_from_config()
        self._alert_manager = AlertManager(notifier)

        self._audit_logger.log_operation("login", "导航到付款池会计", status="success")

        # 初始化其他组件
        self._data_filter = DataFilter(self._browser_manager)
        self._data_extractor = DataExtractor(self._browser_manager)
        self._ledger_exporter = LedgerExporter()
        self._reconciliation_engine = ReconciliationEngine()
        self._print_worker = PrintWorker(self._browser_manager)
        self._attachment_manager = AttachmentManager(self._browser_manager)
        self._application_exporter = ApplicationExporter(self._browser_manager)
        self._pdf_merger = PDFMerger()
        self._api_analyzer = APIAnalyzer(self._browser_manager)
        self._api_client = APIClient(FSSC_URL)

        log_operation("协调器", "初始化完成")

    async def filter_and_export(self) -> tuple[list[dict], str]:
        """执行筛选、数据提取、导出台账、对账。

        Returns:
            (records, ledger_path) 元组。
        """
        log_operation("协调器", "开始筛选与导出")

        # 计算每个业务来源的最大提取记录数
        # 如果设置了 limit，则每个来源提取 limit 条（便于测试/演示）
        max_per_source = self.limit if (self.limit and self.limit > 0) else 0

        # 应用筛选条件
        # 统一使用 filter_by_each_source 按每个来源分别筛选后合并。
        # 业务来源为单选 combobox，即使只有一个来源也由此方法处理，
        # 它内部会先重置筛选条件再设置，比 apply_all_filters 更稳健。
        self._records = await self._data_filter.filter_by_each_source(
            date_start=self.date_start,
            date_end=self.date_end,
            sources=self.sources,
            max_records_per_source=max_per_source,
        )
        filter_ok = bool(self._records is not None)

        if self._records is None:
            self._records = []
        if not filter_ok:
            raise RuntimeError("应用筛选条件失败")

        self._audit_logger.log_operation(
            "filter",
            f"日期: {self.date_start}~{self.date_end}, 来源: {self.sources}",
            status="success",
        )

        # 提取记录已在 filter_by_each_source / get_all_records 中完成
        if not self._records:
            logger.warning("未提取到任何记录")
            self._records = []

        log_operation("协调器", f"提取到 {len(self._records)} 条记录")

        # 导出台账
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._ledger_path = str(OUTPUT_DIR / f"待付池台账_{timestamp}.xlsx")
        export_ok = self._ledger_exporter.export_to_excel(self._records, self._ledger_path, filter_yunnan=True)
        if not export_ok:
            log_error("协调器", "台账导出失败")
        else:
            self._audit_logger.log_operation(
                "export", f"导出 {len(self._records)} 条记录至 {self._ledger_path}",
                status="success",
            )

        # 保存原始数据 JSON（供离线台账生成使用）
        import json
        raw_json_path = OUTPUT_DIR / f"原始数据_{timestamp}.json"
        try:
            with Path(raw_json_path).open("w", encoding="utf-8") as f:
                json.dump(self._records, f, ensure_ascii=False, indent=2)
            log_operation("协调器", f"原始数据已保存: {raw_json_path}")
        except Exception as e:
            log_error("协调器", f"保存原始数据失败: {e}")

        # 生成合同付款单+合同分摊付款单+付款单合并台账
        try:
            combined_path = OUTPUT_DIR / f"付款台账_合同及付款单_{timestamp}.xlsx"
            combined_count, combined_amount = generate_combined_ledger(
                raw_data_path=raw_json_path,
                output_path=combined_path,
            )
            self._audit_logger.log_operation(
                "export",
                f"付款合并台账: {combined_count}笔, ¥{combined_amount:,.2f} → {combined_path}",
                status="success",
            )
            # 同步复制到 paymentAccount/ 供后续阶段（bip-match/receipts）读取
            try:
                from config import PAYMENT_ACCOUNT_DIR
                PAYMENT_ACCOUNT_DIR.mkdir(parents=True, exist_ok=True)
                import shutil
                # 先清理旧的合并台账文件（避免 glob 匹配到多份导致记录翻倍）
                for old_file in PAYMENT_ACCOUNT_DIR.glob("付款台账_合同及付款单_*.xlsx"):
                    old_file.unlink()
                # 清理旧的独立台账文件（合并台账已包含全部来源，不再需要拆分）
                for old_file in PAYMENT_ACCOUNT_DIR.glob("付款池台账_差旅费报销单_*.xlsx"):
                    old_file.unlink()
                for old_file in PAYMENT_ACCOUNT_DIR.glob("付款池台账_招待费报销单_*.xlsx"):
                    old_file.unlink()
                # 复制合并付款台账（已包含全部5种业务来源）
                shutil.copy2(combined_path, PAYMENT_ACCOUNT_DIR / combined_path.name)
                log_operation("协调器", f"台账已同步至 {PAYMENT_ACCOUNT_DIR}")
            except Exception as e:
                log_error("协调器", f"台账同步至paymentAccount失败: {e}")
        except Exception as e:
            log_error("协调器", f"生成付款合并台账失败: {e}")

        # 执行对账
        ledger_data = self._ledger_exporter.load_ledger(self._ledger_path)
        self._reconciliation_report = self._reconciliation_engine.reconcile(
            ledger_data, self._records,
        )
        self._reconciliation_engine.save_report(
            self._reconciliation_report,
            str(OUTPUT_DIR / f"对账报告_{timestamp}.md"),
        )

        return self._records, self._ledger_path

    def _split_ledger_to_payment_account(self, ledger_path: str, target_dir) -> None:
        """将待付池台账按业务来源拆分为差旅费/招待费台账，复制到 paymentAccount/。

        Args:
            ledger_path: 待付池台账 Excel 路径
            target_dir: paymentAccount 目录 Path
        """
        import openpyxl
        wb = openpyxl.load_workbook(ledger_path, read_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
        if not rows:
            return

        headers = list(rows[0])
        # 找业务来源列
        src_idx = None
        for i, h in enumerate(headers):
            if h and "业务来源" in str(h):
                src_idx = i
                break
        if src_idx is None:
            return

        # 按业务来源分组
        groups: dict[str, list] = {}
        for row in rows[1:]:
            src = str(row[src_idx] or "")
            groups.setdefault(src, []).append(row)

        # 映射到目标文件名
        name_map = {
            "差旅报销单": "付款池台账_差旅费报销单_2026上半年.xlsx",
            "业务招待报销单": "付款池台账_招待费报销单_2026上半年.xlsx",
        }

        for src, fname in name_map.items():
            data_rows = groups.get(src, [])
            if not data_rows:
                continue
            out_wb = openpyxl.Workbook()
            out_ws = out_wb.active
            out_ws.title = "待付池台账"
            out_ws.append(headers)
            for r in data_rows:
                out_ws.append(list(r))
            out_path = target_dir / fname
            out_wb.save(out_path)
            out_wb.close()
            log_operation("协调器", f"拆分台账: {src} → {out_path} ({len(data_rows)}条)")

    async def process_records(self, records: list[dict], ledger_path: str) -> list[dict]:
        """使用多个 Worker Agent 并发处理记录。

        Args:
            records: 待处理记录列表。
            ledger_path: 台账文件路径。

        Returns:
            所有工作器的处理结果合并列表。
        """
        if not records:
            log_operation("协调器", "无记录需要处理")
            return []

        # 初始化状态追踪器
        self._status_tracker = StatusTracker(ledger_path)

        if self.resume:
            loaded = self._status_tracker.load_progress()
            if loaded:
                pending = self._status_tracker.get_pending_records()
                pending_ids = {s.record_id for s in pending}
                records = [r for r in records if r.get("document_no", "") in pending_ids]
                log_operation(
                    "协调器",
                    f"断点续跑: 待处理 {len(records)} 条记录",
                )
            else:
                self._status_tracker.initialize_statuses(records)
        else:
            self._status_tracker.initialize_statuses(records)

        if not records:
            log_operation("协调器", "所有记录已处理完毕，无需继续")
            return []

        # 确定并发工作器数量
        # 平台架构约束：viewDocDetail 全局函数绑定在主 Page 的列表 iframe 中，
        # 调用后会在主 Page 弹出详情弹窗。Worker 通过 page_operation 锁互斥访问。
        # MAX_CONCURRENT_AGENTS 控制工作器数量，实际并发受限于共享 Page 的互斥锁。
        num_agents = min(self.max_agents, len(records))
        if num_agents < 1:
            num_agents = 1
        log_operation("协调器", f"创建 {num_agents} 个 Worker Agent 处理 {len(records)} 条记录")

        # 按 round-robin 分配记录给各工作器
        worker_records: list[list[dict]] = [[] for _ in range(num_agents)]
        for idx, record in enumerate(records):
            worker_records[idx % num_agents].append(record)

        # 创建保存目录
        save_dir = str(OUTPUT_DIR / "records")
        Path(save_dir).mkdir(parents=True, exist_ok=True)

        # 创建 Worker Agent
        workers: list[WorkerAgent] = []
        for i in range(num_agents):
            worker = WorkerAgent(
                agent_id=i + 1,
                browser_manager=self._browser_manager,
                print_worker=self._print_worker,
                attachment_manager=self._attachment_manager,
                application_exporter=self._application_exporter,
                pdf_merger=self._pdf_merger,
                status_tracker=self._status_tracker,
                audit_logger=self._audit_logger,
            )
            workers.append(worker)

        # 并发运行工作器
        log_operation("协调器", f"启动 {num_agents} 个 Worker Agent 并发处理")
        try:
            results = await asyncio.gather(
                *(
                    worker.run(worker_records[i], save_dir)
                    for i, worker in enumerate(workers)
                ),
                return_exceptions=True,
            )
        except Exception as e:
            log_error("协调器", f"Worker 并发执行异常: {e}")
            raise

        # 收集结果
        all_results: list[dict] = []
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                log_error(
                    f"协调器 Worker-{i + 1}",
                    f"执行失败: {result}",
                )
                # 为该工作器分配的所有记录标记失败
                for record in worker_records[i]:
                    record_id = record.get("document_no", "")
                    all_results.append({
                        "record_id": record_id,
                        "document_no": record_id,
                        "overall_status": "failed",
                        "error_messages": [f"Worker异常: {result}"],
                    })
                    if self._status_tracker:
                        self._status_tracker.update_status(
                            record_id, "overall_status", "failed",
                            error=str(result),
                        )
            elif isinstance(result, list):
                all_results.extend(result)
            else:
                log_error(f"协调器 Worker-{i + 1}", f"未知返回类型: {type(result)}")

        # 清理 Worker 页面资源
        for worker in workers:
            try:
                await worker.close()
            except Exception as e:
                log_error("协调器", f"关闭 Worker 页面失败: {e}")

        self._worker_results = all_results

        # 汇总统计
        completed = sum(1 for r in all_results if r.get("overall_status") == "completed")
        failed = sum(1 for r in all_results if r.get("overall_status") == "failed")
        partial = sum(1 for r in all_results if r.get("overall_status") == "partial")

        log_operation(
            "协调器",
            f"记录处理完成: 共 {len(all_results)} 条, "
            f"完成: {completed}, 部分完成: {partial}, 失败: {failed}",
        )
        self._audit_logger.log_operation(
            "status_update",
            f"批量处理完成: 完成{completed}/部分{partial}/失败{failed}/{len(all_results)}",
            status="success" if failed == 0 else "warning",
        )

        return all_results

    async def analyze_apis(self) -> None:
        """运行 API 分析，生成发现报告。

        使用页面操作锁保护，避免与 Worker Agent 并发访问主 Page。
        """
        log_operation("协调器", "开始 API 分析")

        try:
            # 使用页面操作锁保护，确保 API 分析与 Worker 不会同时操作主 Page
            async with self._browser_manager.page_operation("API分析"):
                await self._api_analyzer.start_capture()

                # 执行一系列操作以触发网络请求
                page = await self._browser_manager.get_page()

                # 刷新页面触发请求
                await page.reload(wait_until="domcontentloaded")
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

                # 应用筛选触发查询请求
                await self._data_filter.apply_all_filters(
                    date_start=self.date_start,
                    date_end=self.date_end,
                    sources=self.sources,
                )
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

                # 停止捕获并分析
                await self._api_analyzer.stop_capture()
                await self._api_analyzer.analyze_endpoints()

            # 生成并保存报告（不需要页面锁，仅文件操作）
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            report_path = str(OUTPUT_DIR / f"api_analysis_{timestamp}.md")
            self._api_analyzer.save_report(report_path)

            self._audit_logger.log_operation(
                "export", f"API分析报告已保存: {report_path}",
                status="success",
            )

            # 将API发现结果传递给APIClient
            if self._api_client and self._api_analyzer:
                self._api_client.update_endpoints(self._api_analyzer._categorized)
                log_operation("协调器", "API发现结果已同步至APIClient")

        except Exception as e:
            log_error("协调器 API分析", e)
            self._audit_logger.log_operation(
                "export", f"API分析失败: {e}", status="failure", error=str(e),
            )

    async def generate_final_report(self) -> str:
        """生成最终汇总报告。

        编排进度报告、审计摘要、对账报告等内容。

        Returns:
            报告文件路径。
        """
        log_operation("协调器", "生成最终报告")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_path = str(OUTPUT_DIR / f"最终报告_{timestamp}.md")

        lines: list[str] = []
        lines.append("# 财务共享平台自动化处理 - 最终报告")
        lines.append("")
        lines.append(f"**生成时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"**开始时间**: {self._started_at or '未知'}")
        lines.append(f"**筛选日期范围**: {self.date_start} ~ {self.date_end}")
        lines.append(f"**业务来源**: {', '.join(self.sources)}")
        lines.append("")

        # 进度报告
        if self._status_tracker:
            lines.append(self._status_tracker.generate_progress_report())
            lines.append("")
        else:
            lines.append("## 处理进度")
            lines.append("")
            lines.append("状态追踪器未初始化")
            lines.append("")

        # 审计摘要
        if self._audit_logger:
            summary = self._audit_logger.get_summary()
            lines.append("## 审计摘要")
            lines.append("")
            lines.append("| 指标 | 数值 |")
            lines.append("|------|------|")
            lines.append(f"| 总操作数 | {summary.get('total', 0)} |")
            lines.append(f"| 成功 | {summary.get('success_count', 0)} |")
            lines.append(f"| 失败 | {summary.get('failure_count', 0)} |")
            lines.append(f"| 警告 | {summary.get('warning_count', 0)} |")
            lines.append("")

            # 按类型统计
            by_type = summary.get("by_type", {})
            if by_type:
                lines.append("### 按操作类型统计")
                lines.append("")
                lines.append("| 操作类型 | 总数 | 成功 | 失败 | 警告 |")
                lines.append("|----------|------|------|------|------|")
                for op_type, counts in sorted(by_type.items()):
                    lines.append(
                        f"| {op_type} | {counts['total']} | {counts['success']} "
                        f"| {counts['failure']} | {counts['warning']} |"
                    )
                lines.append("")

        # 对账报告
        if self._reconciliation_report:
            lines.append("## 对账结果")
            lines.append("")
            report = self._reconciliation_report
            lines.append("| 指标 | 数值 |")
            lines.append("|------|------|")
            lines.append(f"| 总记录数 | {report.total_records} |")
            lines.append(f"| 匹配 | {report.matched_count} |")
            lines.append(f"| 差异 | {report.mismatched_count} |")
            lines.append(f"| 匹配率 | {report.match_rate}% |")
            lines.append("")

        # 处理结果汇总
        if self._worker_results:
            completed = sum(1 for r in self._worker_results if r.get("overall_status") == "completed")
            failed = sum(1 for r in self._worker_results if r.get("overall_status") == "failed")
            partial = sum(1 for r in self._worker_results if r.get("overall_status") == "partial")
            total = len(self._worker_results)

            lines.append("## 记录处理汇总")
            lines.append("")
            lines.append("| 指标 | 数值 |")
            lines.append("|------|------|")
            lines.append(f"| 总记录数 | {total} |")
            lines.append(f"| 完成 | {completed} |")
            lines.append(f"| 部分完成 | {partial} |")
            lines.append(f"| 失败 | {failed} |")
            lines.append("")

            # 失败记录详情
            failed_results = [r for r in self._worker_results if r.get("overall_status") == "failed"]
            if failed_results:
                lines.append("### 失败记录")
                lines.append("")
                for r in failed_results:
                    doc_no = r.get("document_no", r.get("record_id", "未知"))
                    errors = r.get("error_messages", [])
                    error_text = "; ".join(errors) if errors else "无详情"
                    lines.append(f"- **{doc_no}**: {error_text}")
                lines.append("")

        # 台账路径
        if self._ledger_path:
            lines.append("## 输出文件")
            lines.append("")
            lines.append(f"- 台账文件: `{self._ledger_path}`")
            lines.append("")

        # 保存报告
        try:
            Path(report_path).parent.mkdir(parents=True, exist_ok=True)
            Path(report_path).write_text("\n".join(lines), encoding="utf-8")
            log_operation("协调器", f"最终报告已保存: {report_path}")
        except Exception as e:
            log_error("协调器", f"保存最终报告失败: {e}")

        return report_path

    async def cleanup(self) -> None:
        """清理资源：关闭浏览器、保存状态、导出审计报告。"""
        log_operation("协调器", "开始清理资源")

        # 保存状态追踪进度
        if self._status_tracker:
            self._status_tracker.save_progress()
            log_operation("协调器", "状态进度已保存")

        # 导出审计报告
        if self._audit_logger:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            audit_report_path = str(OUTPUT_DIR / f"审计报告_{timestamp}.md")
            try:
                self._audit_logger.export_audit_report(audit_report_path)
                log_operation("协调器", f"审计报告已导出: {audit_report_path}")
            except Exception as e:
                log_error("协调器", f"导出审计报告失败: {e}")

        # 关闭浏览器
        if self._browser_manager:
            try:
                await self._browser_manager.close()
                log_operation("协调器", "浏览器已关闭")
            except Exception as e:
                log_error("协调器", f"关闭浏览器异常: {e}")

        log_operation("协调器", "资源清理完成")

    async def run(self) -> None:
        """主入口：执行完整的自动化工作流。"""
        log_operation("协调器", "=" * 60)
        log_operation("协调器", "财务共享平台自动化系统启动")
        log_operation("协调器", "=" * 60)

        try:
            # 第一步：初始化
            await self.setup()

            # 仅 API 分析模式
            if self.analyze_only:
                log_operation("协调器", "仅运行 API 分析模式")
                await self.analyze_apis()
                await self.generate_final_report()
                await self.cleanup()
                return

            # 第二步：筛选与导出
            records, ledger_path = await self.filter_and_export()
            log_operation("协调器", f"筛选完成: {len(records)} 条记录, 台账: {ledger_path}")

            # 限制处理记录数量（便于测试/演示）
            if self.limit and self.limit > 0:
                records = records[:self.limit]
                log_operation("协调器", f"限制处理前 {self.limit} 条记录")

            # 第三步：对账检查
            if self._reconciliation_report:
                passed = self._reconciliation_engine.is_reconciliation_passed(
                    self._reconciliation_report, threshold=config.RECONCILIATION_THRESHOLD,
                )
                if not passed:
                    logger.warning(
                        f"对账匹配率 {self._reconciliation_report.match_rate}% 低于阈值 {config.RECONCILIATION_THRESHOLD}%，"
                        f"请检查数据一致性"
                    )

            # 第四步：API 分析（改为顺序执行，避免与记录处理并行访问同一 Page 导致冲突）
            # 原先使用 asyncio.create_task 并行运行，但多协程同时操作主 Page 会产生数据错乱

            # 第五步：处理记录
            if records:
                await self.process_records(records, ledger_path)
            else:
                log_operation("协调器", "无记录需处理，跳过")

            # 记录处理完成后再执行 API 分析（顺序执行，避免并发冲突）
            try:
                await self.analyze_apis()
            except Exception as e:
                log_error("协调器", f"API 分析任务异常: {e}")

            # 第六步：生成最终报告
            await self.generate_final_report()

        except RuntimeError as e:
            log_error("协调器", f"运行时错误: {e}")
            self._audit_logger.log_operation(
                "status_update", f"流程中断: {e}", status="failure", error=str(e),
            )
            raise
        except Exception as e:
            log_error("协调器", f"未预期异常: {e}")
            if self._audit_logger:
                self._audit_logger.log_operation(
                    "status_update", f"系统异常: {e}", status="failure", error=str(e),
                )
            raise
        finally:
            await self.cleanup()

        log_operation("协调器", "=" * 60)
        log_operation("协调器", "自动化流程执行完毕")
        log_operation("协调器", "=" * 60)
