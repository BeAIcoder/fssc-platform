"""共享 pytest fixtures - 为所有测试模块提供通用 fixture 数据。"""

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# 确保项目根目录在 sys.path 中，以便直接 import 模块
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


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
        with open(filepath, "wb") as f:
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
