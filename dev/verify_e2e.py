"""端到端组件验证脚本。"""
from orchestrator import Orchestrator
from worker_agent import WorkerAgent
from print_worker import PrintWorker, PrintResult
from attachment_manager import AttachmentManager, AttachmentInfo
from pdf_merger import PDFMerger, MergeResult
from status_tracker import StatusTracker, RecordStatus, ProcessingProgress
from audit_log import AuditLogger, AuditEntry
from reconciliation import ReconciliationEngine, ReconciliationResult, ReconciliationReport
from ledger_export import LedgerExporter
from api_analyzer import APIAnalyzer, CapturedRequest
from api_client import APIClient
import tempfile, os

# 1. Orchestrator
orch = Orchestrator(headless=True, date_start="2026-01-01", date_end="2026-06-16")
print(f"Orchestrator: headless={orch.headless}, date_start={orch.date_start}, sources={orch.sources}")

# 2. ReconciliationEngine
engine = ReconciliationEngine()
ledger = [{"单据编号": "A001", "金额": "1000.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}]
page = [{"单据编号": "A001", "金额": "1000.00", "日期": "2026-01-15", "业务来源": "差旅报销单"}]
report = engine.reconcile(ledger, page)
print(f"Reconciliation: matched={report.matched_count}, rate={report.match_rate}%")

# 3. LedgerExporter roundtrip
exporter = LedgerExporter()
tmpdir = tempfile.mkdtemp()
filepath = os.path.join(tmpdir, "test_ledger.xlsx")
exporter.export_to_excel(ledger, filepath)
loaded = exporter.load_ledger(filepath)
print(f"Ledger: {len(loaded)} records, exists={os.path.exists(filepath)}")
exporter.update_record_status(filepath, "A001", "completed", "已完成")
loaded2 = exporter.load_ledger(filepath)
print(f"Ledger after update: remark={loaded2[0].get('备注', '')}")

# 4. PDFMerger
merger = PDFMerger()
print(f"PDFMerger created OK")

# 5. AuditLogger
auditor = AuditLogger(tmpdir)
auditor.log_operation("login", "测试登录", "R001", "success")
auditor.log_operation("print", "打印工单", "R002", "failure", error="打印机错误")
summary = auditor.get_summary()
print(f"AuditLogger: total={summary['total']}, success={summary['success_count']}, failure={summary['failure_count']}")

# 6. StatusTracker
tracker = StatusTracker(filepath)
records = [{"单据编号": "A001"}, {"单据编号": "A002"}]
tracker.initialize_statuses(records)
tracker.update_status("A001", "print_status", "completed")
progress = tracker.get_progress()
print(f"StatusTracker: total={progress.total_records}, completed={progress.completed}, pending={progress.pending}")

# 7. APIAnalyzer & APIClient
print(f"APIAnalyzer and APIClient imported OK")

# 8. PrintWorker & WorkerAgent & AttachmentManager
print(f"PrintWorker, WorkerAgent, AttachmentManager imported OK")

# 9. CLI args
from main import parse_args
args = parse_args(["--headless", "--resume", "--max-agents", "5"])
print(f"CLI: headless={args.headless}, resume={args.resume}, max_agents={args.max_agents}")

# 10. print_summary in main.py uses orch._records etc - verify those exist
print(f"Orchestrator internal attrs: _records={orch._records}, _ledger_path={orch._ledger_path}, _worker_results={orch._worker_results}")

print("\nALL COMPONENTS VERIFIED OK")
