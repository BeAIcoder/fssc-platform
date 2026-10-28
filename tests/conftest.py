"""共享 pytest fixtures - 为所有测试模块提供通用 fixture 数据。"""

import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# 确保项目根目录在 sys.path 中，以便直接 import 模块
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 业务档案：单元测试一律走示例值（真实业务名称不入库、不参与断言）。
# 必须在任何 import config 之前设置（conftest 先于测试模块被导入）。
os.environ["FSSC_BUSINESS_EXAMPLE"] = "1"

# ── 测试隔离：产出物重定向到会话临时目录（T3，2026-10-01） ──
# 背景：被测代码按 config.OUTPUT_DIR / LOG_DIR 向项目树 output/、logs/ 写文件；
# 残留会被"取最新文件"逻辑（如 batch_export_v5.py 的 原始数据_*.json 匹配）
# 读到，导致复跑结果非确定。
# 关键坑（2026-10-01 定位）：项目 .env 内 OUTPUT_DIR=./output，且 config.py
# 以 load_dotenv(..., override=True) 加载——.env 会覆盖进程环境变量，直接设
# os.environ["OUTPUT_DIR"] 无效。必须走 config.py 支持的 ENV_FILE 通道：
# 该通道最后加载且同样 override=True，写入测试临时目录即可最终生效。
# 确需对真实目录调试时设 FSSC_TEST_NO_ISOLATION=1 退出隔离。
if not os.environ.get("FSSC_TEST_NO_ISOLATION"):
    _SESSION_TMP = Path(tempfile.mkdtemp(prefix="fssc_test_out_"))
    (_SESSION_TMP / "output").mkdir(parents=True, exist_ok=True)
    (_SESSION_TMP / "logs").mkdir(parents=True, exist_ok=True)
    _test_env = _SESSION_TMP / "test_isolation.env"
    _test_env.write_text(
        f"OUTPUT_DIR={_SESSION_TMP / 'output'}\n"
        f"LOG_DIR={_SESSION_TMP / 'logs'}\n",
        encoding="utf-8",
    )
    os.environ["ENV_FILE"] = str(_test_env)
    os.environ["OUTPUT_DIR"] = str(_SESSION_TMP / "output")
    os.environ["LOG_DIR"] = str(_SESSION_TMP / "logs")
    # 样例回单 fixtures（tests/fixtures/sample_receipts，掩码合成数据）复制进
    # 会话临时目录——2026-10-01 加隔离后 TestCollectPdfs/TestBuildIndex 因
    # RECEIPT_DIR 指向临时目录而一直静默跳过；复制后恢复实跑。
    # 缺失时相应测试按 skipif 门禁自动跳过（可用 dev/make_sample_receipts.py 重建）。
    _SRC_RECEIPTS = PROJECT_ROOT / "tests" / "fixtures" / "sample_receipts"
    if _SRC_RECEIPTS.exists():
        shutil.copytree(
            _SRC_RECEIPTS,
            _SESSION_TMP / "output" / "BankReceipt" / "_tmp_extract",
            dirs_exist_ok=True,
        )
else:  # 调试模式：保留真实目录，不做会话清理
    _SESSION_TMP = None


@pytest.fixture(scope="session", autouse=True)
def _cleanup_session_tmp():
    """会话结束清理测试临时产出目录（项目树自此零测试残留）。"""
    yield
    if _SESSION_TMP is not None:
        shutil.rmtree(_SESSION_TMP, ignore_errors=True)


# ---------------------------------------------------------------------------
# Mock 依赖项（在导入项目模块前执行）
# ---------------------------------------------------------------------------

# attachment_manager 依赖 playwright（浏览器自动化），测试环境不需要
# 提供 MergeResult 数据类的 mock 替代，使 pdf_merger 可正常导入
# 注意：只在模块未加载时注入，且保留真实模块的 MergeResult 数据类
if "attachment_manager" not in sys.modules:
    _mock_am = MagicMock()

    @dataclass
    class _MockMergeResult:
        record_id: str
        merged_pdf_path: str
        total_pages: int
        total_size: int
        source_files: list
        is_success: bool
        error_message: str = ""
        missing_attachments: list = field(default_factory=list)

    _mock_am.MergeResult = _MockMergeResult
    # 标记为 mock 模块（test_attachment_manager.py 检查此属性以决定是否重新导入）
    _mock_am._is_conftest_mock = True
    sys.modules["attachment_manager"] = _mock_am


# ---------------------------------------------------------------------------
# 临时目录 fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def temp_dir(tmp_path):
    """创建并返回一个临时目录，测试结束后自动清理。"""
    return tmp_path


# ---------------------------------------------------------------------------
# 样本财务记录 fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_records():
    """提供样本财务记录列表，用于对账、台账等测试。"""
    return [
        {
            "document_no": "DOC-2026-001",
            "amount": "15000.50",
            "date": "2026-03-15",
            "business_source": "差旅报销单",
            "status": "待处理",
            "serial_no": "SN-001",
            "remark": "",
        },
        {
            "document_no": "DOC-2026-002",
            "amount": "3200.00",
            "date": "2026-04-01",
            "business_source": "业务招待报销单",
            "status": "待处理",
            "serial_no": "SN-002",
            "remark": "",
        },
        {
            "document_no": "DOC-2026-003",
            "amount": "8600.75",
            "date": "2026-05-20",
            "business_source": "差旅报销单",
            "status": "已审批",
            "serial_no": "SN-003",
            "remark": "加急",
        },
    ]


# ---------------------------------------------------------------------------
# 样本 PDF 文件 fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_pdf_files(temp_dir):
    """使用 pypdf 创建测试用的 PDF 文件，返回文件路径列表。"""
    from pypdf import PdfWriter

    pdf_paths = []

    for i in range(3):
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)

        filepath = str(temp_dir / f"test_{i}.pdf")
        with Path(filepath).open("wb") as f:
            writer.write(f)
        pdf_paths.append(filepath)

    return pdf_paths


# ---------------------------------------------------------------------------
# 样本台账 Excel fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_ledger(temp_dir, sample_records):
    """创建样本台账 Excel 文件，返回文件路径。"""
    from ledger_export import LedgerExporter

    filepath = str(temp_dir / "test_ledger.xlsx")
    exporter = LedgerExporter()
    exporter.export_to_excel(sample_records, filepath)
    return filepath
