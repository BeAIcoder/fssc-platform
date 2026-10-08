"""分页相关方法的单元测试。

覆盖 bip_printer/printing.py 中的分页逻辑：
  1. _get_pagination_info  —— 解析 BIP 表格分页信息（totalRows/currentPageRows/totalPages）
  2. _goto_next_page       —— 点击"下一页"按钮（多选择器策略，JS 实现）
  3. _process_period_batch —— 分页批量打印主流程：
       - total_rows <= 50：单页模式，不翻页
       - total_rows > 50：多页模式，逐页打印后合并
       - _goto_next_page 中途失败：保留已获取的部分数据继续合并
       - PDF 合并遇到损坏片段：跳过损坏片段继续

所有 Playwright 交互均使用 AsyncMock；fitz/PyMuPDF 用 FakeFitz 替身，
避免依赖真实 PDF 渲染。

注意：bip_print_final.py 模块级会检查 BIP_PASSWORD 环境变量，需在 import 前设置。
"""
import os
import sys
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ── 在 import bip_print_final 前设置环境变量（否则模块级 raise RuntimeError）──
os.environ.setdefault("BIP_PASSWORD", "test_password_for_unit_test")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bip_print_final as bpf
from bip_printer import printing as printing_mod
from bip_printer.models import VoucherRecord


# ---------------------------------------------------------------------------
# 测试替身 / 辅助函数
# ---------------------------------------------------------------------------

class _FakePage:
    """fitz 页面替身：get_text 返回构造时注入的文本。"""

    def __init__(self, text):
        self._text = text

    def get_text(self):
        return self._text


class _FakePartDoc:
    """fitz.open(stream=fragment) 返回的分页片段文档（合并阶段的输入）。"""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _FakeMergeTargetDoc:
    """fitz.open() 无参返回的合并目标文档；记录 insert_pdf 调用次数。"""

    def __init__(self):
        self.inserted = 0
        self.page_count = 0
        self.closed = False

    def insert_pdf(self, *args, **kwargs):
        self.inserted += 1
        self.page_count += 1

    def tobytes(self):
        # 返回非空 bytes，使下游 pdf_bytes 判定为有效
        return b"%PDF-1.4 fake-merged-" + str(self.inserted).encode()

    def save(self, path, *args, **kwargs):
        # 写出非空文件，使 _process_period_batch 的 .exists() 检查判定为已生成，
        # 避免成功提取的凭证被误判为"批次未覆盖"而触发逐个回退打印。
        try:
            with Path(path).open("wb") as fh:
                fh.write(b"%PDF-1.4 fake-voucher-page")
        except (TypeError, OSError):
            pass

    def close(self):
        self.closed = True


class _FakeExtractionDoc:
    """fitz.open(stream=merged_bytes) 返回的文档（提取阶段）。

    暴露 page_count 与可索引页面，页面文本包含全部测试凭证的匹配信息，
    使 _process_period_batch 的 3D 匹配（期间+凭证号+账簿）全部命中。
    """

    def __init__(self, page_text):
        self._pages = [_FakePage(page_text)]
        self.page_count = len(self._pages)
        self.closed = False

    def __getitem__(self, idx):
        return self._pages[idx]

    def close(self):
        self.closed = True


# 提取阶段页面文本：覆盖 _make_vouchers 生成的 6 个凭证（记-1..记-6，期间 2026-01，账簿 金湾）
_EXTRACTION_PAGE_TEXT = (
    "记账凭证 凭证号\n"
    "2026-01 2026/01\n"
    "记1号凭证 记2号凭证 记3号凭证 记4号凭证 记5号凭证 记6号凭证\n"
    "核算单位：金湾广场项目 金湾\n"
)


class FakeFitz:
    """fitz 模块替身。

    - open() 无 stream 参数：
        第一次调用视为合并阶段的"合并目标文档"（记入 merge_target）；
        后续调用视为提取阶段为每个凭证创建的"输出文档"（记入 output_docs）。
    - open(stream=...)：
        命中 corrupt_markers → 抛异常（模拟合并遇到损坏片段）；
        stream 为合并产物（fake-merged 前缀）→ 返回 _FakeExtractionDoc；
        其余（分页片段）→ 返回 _FakePartDoc。
    """

    def __init__(self, corrupt_markers=()):
        self.corrupt_markers = tuple(corrupt_markers)
        self.merge_target = None       # 合并阶段的合并目标文档
        self.output_docs = []          # 提取阶段每个凭证的输出文档
        self.extraction_docs = []
        self.opened_streams = []

    def open(self, stream=None, filetype=None, *args, **kwargs):
        if stream is None:
            doc = _FakeMergeTargetDoc()
            if self.merge_target is None:
                self.merge_target = doc
            else:
                self.output_docs.append(doc)
            return doc
        self.opened_streams.append(stream)
        if any(marker in stream for marker in self.corrupt_markers):
            raise ValueError("corrupted pdf stream")
        # 任何非损坏的 stream 都返回可提取文档（兼容单页直接提取和多页合并后提取）
        doc = _FakeExtractionDoc(_EXTRACTION_PAGE_TEXT)
        self.extraction_docs.append(doc)
        return doc


def _make_vouchers(n, period="2026-01", book_short="金湾"):
    """构造 n 个凭证记录。"""
    return [
        VoucherRecord(
            period=period,
            voucher_no=f"记-{i + 1}",
            book_short=book_short,
            book_full="金湾广场项目",
        )
        for i in range(n)
    ]


def _make_frame(cb_count=60):
    """构造 mock Frame：evaluate 返回 checkbox 行数，locator 链可控。"""
    frame = MagicMock()
    frame.evaluate = AsyncMock(return_value=cb_count)

    billcode = MagicMock()
    billcode.is_visible = AsyncMock(return_value=False)
    locator = MagicMock()
    locator.first = billcode
    frame.locator = MagicMock(return_value=locator)
    return frame


@pytest.fixture
def patch_pdf_dir(tmp_path):
    """将 printing 模块的 PDF_DIR 重定向到临时目录。"""
    with patch.object(printing_mod, "PDF_DIR", tmp_path):
        yield tmp_path


@pytest.fixture(autouse=True)
def _no_sleep():
    """跳过 printing 模块内的 asyncio.sleep，加速测试。"""
    async def _instant(_seconds):
        return None

    with patch.object(printing_mod.asyncio, "sleep", _instant):
        yield


# ---------------------------------------------------------------------------
# 1. _get_pagination_info
# ---------------------------------------------------------------------------

class TestGetPaginationInfo:
    @pytest.mark.asyncio
    async def test_normal_response(self):
        """正常 JS 返回值应原样透传。"""
        p = bpf.BIPPrinter()
        frame = MagicMock()
        frame.evaluate = AsyncMock(
            return_value={"totalRows": 120, "currentPageRows": 50, "totalPages": 3}
        )

        info = await p._get_pagination_info(frame)

        assert info == {"totalRows": 120, "currentPageRows": 50, "totalPages": 3}
        frame.evaluate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_none_response_returns_default(self):
        """evaluate 返回 None 时应回退到默认结构。"""
        p = bpf.BIPPrinter()
        frame = MagicMock()
        frame.evaluate = AsyncMock(return_value=None)

        info = await p._get_pagination_info(frame)

        assert info == {"totalRows": 0, "currentPageRows": 0, "totalPages": 1}

    @pytest.mark.asyncio
    async def test_exception_returns_default(self):
        """evaluate 抛异常时应被吞掉并返回默认结构（不向上抛）。"""
        p = bpf.BIPPrinter()
        frame = MagicMock()
        frame.evaluate = AsyncMock(side_effect=RuntimeError("js eval failed"))

        info = await p._get_pagination_info(frame)

        assert info == {"totalRows": 0, "currentPageRows": 0, "totalPages": 1}


# ---------------------------------------------------------------------------
# 2. _goto_next_page
# ---------------------------------------------------------------------------

class TestGotoNextPage:
    @pytest.mark.asyncio
    async def test_button_found_returns_true(self):
        """找到下一页按钮（clicked=True）应返回 'success'。"""
        p = bpf.BIPPrinter()
        frame = MagicMock()
        frame.evaluate = AsyncMock(return_value={"clicked": True, "method": "text"})

        result = await p._goto_next_page(frame)

        assert result == "success"
        frame.evaluate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_button_not_found_returns_false(self):
        """未找到按钮（clicked=False）应返回 'last_page'。"""
        p = bpf.BIPPrinter()
        frame = MagicMock()
        frame.evaluate = AsyncMock(return_value={"clicked": False})

        result = await p._goto_next_page(frame)

        assert result == "last_page"

    @pytest.mark.asyncio
    async def test_none_result_returns_false(self):
        """evaluate 返回 None 应返回 'last_page'。"""
        p = bpf.BIPPrinter()
        frame = MagicMock()
        frame.evaluate = AsyncMock(return_value=None)

        result = await p._goto_next_page(frame)

        assert result == "last_page"

    @pytest.mark.asyncio
    async def test_exception_returns_false(self):
        """evaluate 抛异常应被吞掉并返回 'failed'。"""
        p = bpf.BIPPrinter()
        frame = MagicMock()
        frame.evaluate = AsyncMock(side_effect=RuntimeError("nav failed"))

        result = await p._goto_next_page(frame)

        assert result == "failed"


# ---------------------------------------------------------------------------
# 3. _process_period_batch —— 分页循环逻辑
# ---------------------------------------------------------------------------

class TestProcessPeriodBatchPagination:
    async def _run(self, tmp_path, *, total_rows, print_side_effect, goto_side_effect,
             cb_count=60, n_vouchers=6, corrupt_markers=()):
        """在统一打桩下运行 _process_period_batch，返回 (result, printer, fake_fitz)。"""
        printer = bpf.BIPPrinter()
        frame = _make_frame(cb_count=cb_count)
        page = MagicMock()
        vouchers = _make_vouchers(n_vouchers)
        fake_fitz = FakeFitz(corrupt_markers=corrupt_markers)

        pagination_info = {"totalRows": total_rows, "currentPageRows": 50, "totalPages": 1}

        with patch.object(printing_mod, "PDF_DIR", tmp_path), \
             patch.object(printing_mod, "_verify_pdf_content",
                          return_value={"valid": True}), \
             patch.object(printer, "search_voucher", AsyncMock(return_value=True)), \
             patch.object(printer, "_close_all_popups", AsyncMock(return_value=None)), \
             patch.object(printer, "process_single_voucher",
                          AsyncMock(return_value=False)) as mock_single, \
             patch.object(printer, "_get_pagination_info",
                          AsyncMock(return_value=pagination_info)), \
             patch.object(printer, "_print_and_download_batch",
                          AsyncMock(side_effect=print_side_effect)) as mock_print, \
             patch.object(printer, "_goto_next_page",
                          AsyncMock(side_effect=goto_side_effect)) as mock_goto, \
             patch.object(printing_mod, "fitz", fake_fitz):
            result = await printer._process_period_batch(
                frame, page, vouchers, "2026-01", "金湾"
            )

        return result, mock_print, mock_goto, mock_single, fake_fitz

    @pytest.mark.asyncio
    async def test_single_page_no_pagination(self, tmp_path):
        """total_rows <= 50：单页模式，只打印一次、不翻页、不合并。"""
        result, mock_print, mock_goto, mock_single, fake_fitz = await self._run(
            tmp_path,
            total_rows=30,
            print_side_effect=[b"%PDF-1.4 single-page"],
            goto_side_effect=[],  # 单页模式不应调用翻页
        )

        mock_print.assert_awaited_once()
        mock_goto.assert_not_awaited()
        # 6 个凭证全部成功提取（FakeFitz 不报错，走 success 分支）
        assert result["success"] == 6
        assert result["failed"] == 0
        mock_single.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_multi_page_merges(self, tmp_path):
        """total_rows > 50：多页模式，逐页打印后调用合并。"""
        # 120 行 → max_pages = ceil(120/50)+1 = 4；翻 3 页后到末页
        result, mock_print, mock_goto, mock_single, fake_fitz = await self._run(
            tmp_path,
            total_rows=120,
            print_side_effect=[b"%PDF-1.4 p1", b"%PDF-1.4 p2", b"%PDF-1.4 p3"],
            goto_side_effect=["success", "success", "last_page"],
        )

        # 打印了 3 页
        assert mock_print.await_count == 3
        # 翻页 3 次（第 3 次返回 "last_page" 表示到末页）
        assert mock_goto.await_count == 3
        # 触发了合并：合并目标文档插入了 3 个片段
        assert fake_fitz.merge_target is not None
        assert fake_fitz.merge_target.inserted == 3
        assert result["success"] == 6
        assert result["failed"] == 0
        mock_single.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_goto_fails_midway_partial_data(self, tmp_path):
        """_goto_next_page 中途失败：保留已获取的部分页面并继续合并。"""
        # 第 2 页打印返回 None（失败）→ 循环 break，仅保留第 1 页
        result, mock_print, mock_goto, mock_single, fake_fitz = await self._run(
            tmp_path,
            total_rows=120,
            print_side_effect=[b"%PDF-1.4 p1", None],
            goto_side_effect=["success", "last_page"],
        )

        # 打印尝试了 2 次（第 2 次失败）
        assert mock_print.await_count == 2
        # 第 1 页成功后翻了 1 次页；第 2 页失败直接 break，不再翻页
        assert mock_goto.await_count == 1
        # 部分数据（1 个片段）仍被合并
        assert fake_fitz.merge_target is not None
        assert fake_fitz.merge_target.inserted == 1
        # 流程未崩溃，凭证仍被处理
        assert result["success"] == 6
        mock_single.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_merge_skips_corrupted_fragment(self, tmp_path):
        """PDF 合并遇到损坏片段：跳过损坏片段，继续合并其余片段。"""
        result, mock_print, mock_goto, mock_single, fake_fitz = await self._run(
            tmp_path,
            total_rows=120,
            print_side_effect=[b"%PDF-1.4 good1", b"CORRUPT-data", b"%PDF-1.4 good2"],
            goto_side_effect=["success", "success", "last_page"],
            corrupt_markers=(b"CORRUPT",),
        )

        # 3 个片段都被尝试打开，但损坏的那个抛异常被跳过
        assert mock_print.await_count == 3
        # 合并文档只插入了 2 个有效片段（损坏片段被跳过）
        assert fake_fitz.merge_target is not None
        assert fake_fitz.merge_target.inserted == 2
        # 流程继续完成，未因损坏数据中断
        assert result["success"] == 6
        assert result["failed"] == 0
        mock_single.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_all_fragments_corrupted_falls_back(self, tmp_path):
        """所有片段都损坏：合并结果为空 → pdf_bytes 为 None → 回退到逐个打印。"""
        result, mock_print, mock_goto, mock_single, fake_fitz = await self._run(
            tmp_path,
            total_rows=120,
            print_side_effect=[b"CORRUPT-1", b"CORRUPT-2"],
            goto_side_effect=["success", "last_page"],
            corrupt_markers=(b"CORRUPT",),
        )

        # 合并文档创建了但没有有效片段插入 → page_count=0 → pdf_bytes=None
        assert fake_fitz.merge_target is not None
        assert fake_fitz.merge_target.inserted == 0
        # 回退到逐个打印（process_single_voucher 对每个凭证调用一次）
        assert mock_single.await_count == 6
        # 本例中 process_single_voucher 返回 False → 全部计为失败
        assert result["failed"] == 6
        assert result["success"] == 0
