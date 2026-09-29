# print_worker.py 单元测试
# 覆盖 PrintWorker 中与浏览器/UI 解耦的纯逻辑：
# - PrintResult 数据类默认值
# - 流程标题读取与清洗（get_process_title）
# - 流水号提取：选择器策略 + 正则兜底（get_serial_numbers）
# - PDF 文件名清洗与批量打印结果汇总（print_all_serial_numbers）
# - 三种打印策略的成功/失败判定（_print_via_page_pdf/_print_via_intercept/_print_via_dialog）
# - 打开/关闭工单的多级回退策略（open_work_order/close_work_order）
# - 单条记录编排（process_record）的步骤短路、错误信息与恢复逻辑
#
# 浏览器、GUI、网络全部用假对象（FakePage/FakeLocator 等）替代；
# 文件系统副作用仅限 pytest 的 tmp_path。
# 模块 import 无重副作用（不启动浏览器），可直接导入。

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import print_worker
from print_worker import PDF_PRINTER, PrintResult, PrintWorker
from ui_selectors import SELECTORS


# ---------------------------------------------------------------------------
# 假 Playwright 对象
# ---------------------------------------------------------------------------

class FakeLocator:
    """模拟 Playwright Locator，行为由构造参数决定。"""

    def __init__(self, visible=False, texts=None, inner_text="",
                 raise_on_visible=False, raise_on_inner=False, child=None):
        self.visible = visible
        self.texts = list(texts) if texts is not None else None
        self._inner_text = inner_text
        self.raise_on_visible = raise_on_visible
        self.raise_on_inner = raise_on_inner
        self._child = child
        self.click_count = 0
        self.dblclick_count = 0
        self.child_selector_calls = []

    @property
    def first(self):
        return self

    async def is_visible(self, timeout=None):
        if self.raise_on_visible:
            raise RuntimeError("element not attached")
        return self.visible

    async def click(self):
        self.click_count += 1

    async def dblclick(self):
        self.dblclick_count += 1

    async def count(self):
        return len(self.texts) if self.texts is not None else 0

    def nth(self, index):
        # Playwright 的 Locator.nth() 是同步方法，返回新 Locator
        text = ""
        if self.texts is not None and index < len(self.texts):
            text = self.texts[index]
        return FakeLocator(inner_text=text)

    async def inner_text(self):
        if self.raise_on_inner:
            raise RuntimeError("element not found")
        return self._inner_text

    def locator(self, selector):
        self.child_selector_calls.append(selector)
        return self._child if self._child is not None else FakeLocator()


class FakeKeyboard:
    """模拟 page.keyboard。"""

    def __init__(self, raise_on_press=False):
        self.raise_on_press = raise_on_press
        self.pressed = []

    async def press(self, key):
        if self.raise_on_press:
            raise RuntimeError("keyboard unavailable")
        self.pressed.append(key)


class FakePage:
    """模拟 Playwright Page。

    mapping: 选择器字符串 -> FakeLocator（未命中时返回不可见的空定位器，
    "body" 选择器返回 body_text）。
    """

    def __init__(self, mapping=None, body_text="", pdf_fn=None,
                 evaluate_result="", keyboard=None):
        self.mapping = mapping or {}
        self._body_text = body_text
        self.pdf_fn = pdf_fn
        self.evaluate_result = evaluate_result
        self.keyboard = keyboard or FakeKeyboard()
        self.locator_calls = []
        self.load_states = []

    def locator(self, selector):
        self.locator_calls.append(selector)
        if selector in self.mapping:
            return self.mapping[selector]
        if selector == SELECTORS["COMMON"]["body"][0]:
            return FakeLocator(inner_text=self._body_text)
        return FakeLocator()

    async def wait_for_load_state(self, state="load", timeout=None):
        self.load_states.append(state)

    async def evaluate(self, script):
        return self.evaluate_result

    async def pdf(self, path=None, format=None):
        if self.pdf_fn is not None:
            self.pdf_fn(path)


class FakeTempPage:
    """模拟 context.new_page() 返回的临时页面（拦截打印策略用）。"""

    def __init__(self, pdf_fn=None, raise_on_set_content=False):
        self.pdf_fn = pdf_fn
        self.raise_on_set_content = raise_on_set_content
        self.content_set = None
        self.closed = False

    async def set_content(self, html, wait_until=None):
        if self.raise_on_set_content:
            raise RuntimeError("set_content failed")
        self.content_set = html

    async def pdf(self, path=None, format=None):
        if self.pdf_fn is not None:
            self.pdf_fn(path)

    async def close(self):
        self.closed = True


def _write_file(path):
    Path(path).write_bytes(b"%PDF-1.4 fake content")


def _write_empty_file(path):
    Path(path).write_bytes(b"")


def _raise_pdf(path):
    raise RuntimeError("pdf is not supported in this context")


# ---------------------------------------------------------------------------
# 辅助工厂 / fixtures
# ---------------------------------------------------------------------------

def _formatted(group, key, **kwargs):
    """按 ui_selectors 的定义生成带参选择器字符串列表。"""
    return [s.format(**kwargs) for s in SELECTORS[group][key]]


def make_worker(page, context=None):
    """构造 PrintWorker，绕过 __init__ 并注入假 BrowserManager。

    返回 (worker, bm)。绕开 __init__ 以避免依赖 DetailPageHandler 构造。
    """
    bm = MagicMock()
    bm.get_page = AsyncMock(return_value=page)
    bm.take_screenshot = AsyncMock()
    bm.context = context
    with patch.object(PrintWorker, "__init__", return_value=None):
        worker = PrintWorker(bm)
    worker._bm = bm
    worker._pdf_printer = PDF_PRINTER
    worker._detail_handler = MagicMock()
    return worker, bm


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch):
    """把 print_worker 里的 asyncio.sleep 替换为立即返回，避免测试变慢。

    只替换 print_worker 模块级的 asyncio 名字，不影响全局 asyncio。
    """
    fake_asyncio = MagicMock()
    fake_asyncio.sleep = AsyncMock()
    monkeypatch.setattr(print_worker, "asyncio", fake_asyncio)


# ---------------------------------------------------------------------------
# PrintResult 数据类
# ---------------------------------------------------------------------------

class TestPrintResult:
    """PrintResult 数据类字段与默认值。"""

    def test_required_fields(self):
        result = PrintResult(
            record_id="DOC-1", document_no="DOC-1",
            pdf_path="/tmp/a.pdf", process_title="差旅报销", is_success=True,
        )
        assert result.record_id == "DOC-1"
        assert result.document_no == "DOC-1"
        assert result.pdf_path == "/tmp/a.pdf"
        assert result.process_title == "差旅报销"
        assert result.is_success is True

    def test_defaults(self):
        result = PrintResult(
            record_id="r", document_no="d", pdf_path="p",
            process_title="t", is_success=False,
        )
        assert result.error_message == ""
        assert result.printed_serial_numbers == []

    def test_printed_serial_numbers_independent_per_instance(self):
        """printed_serial_numbers 使用 default_factory，实例间不共享列表。"""
        r1 = PrintResult("r1", "d1", "", "", True)
        r2 = PrintResult("r2", "d2", "", "", True)
        r1.printed_serial_numbers.append("SN-1")
        assert r1.printed_serial_numbers == ["SN-1"]
        assert r2.printed_serial_numbers == []


# ---------------------------------------------------------------------------
# 构造函数
# ---------------------------------------------------------------------------

class TestPrintWorkerInit:
    """真实 __init__ 的属性装配。"""

    def test_init_stores_attributes(self):
        bm = MagicMock()
        worker = PrintWorker(bm)
        assert worker._bm is bm
        assert worker._pdf_printer == PDF_PRINTER
        # DetailPageHandler.__init__ 仅保存 bm，可安全构造
        assert worker._detail_handler._bm is bm


# ---------------------------------------------------------------------------
# get_process_title：标题读取与清洗
# ---------------------------------------------------------------------------

class TestGetProcessTitle:
    """get_process_title 的选择器遍历与文本清洗逻辑。"""

    async def test_returns_cleaned_title_from_selector(self):
        selectors = SELECTORS["PRINT"]["process_title"]
        raw = "  差旅费报销\n审批流程表  "
        page = FakePage(mapping={
            selectors[2]: FakeLocator(visible=True, inner_text=raw),
        })
        worker, bm = make_worker(page)

        title = await worker.get_process_title()

        # strip + 换行折叠为单空格 + 再次 strip
        assert title == "差旅费报销 审批流程表"
        assert bm.get_page.await_count == 1

    async def test_newlines_collapsed_to_single_space(self):
        selectors = SELECTORS["PRINT"]["process_title"]
        page = FakePage(mapping={
            selectors[0]: FakeLocator(visible=True, inner_text="第一行\n第二行"),
        })
        worker, _ = make_worker(page)
        assert await worker.get_process_title() == "第一行 第二行"

    async def test_blank_title_skipped_to_next_selector(self):
        selectors = SELECTORS["PRINT"]["process_title"]
        page = FakePage(mapping={
            selectors[0]: FakeLocator(visible=True, inner_text="  \n  "),
            selectors[1]: FakeLocator(visible=True, inner_text="真实标题"),
        })
        worker, _ = make_worker(page)
        assert await worker.get_process_title() == "真实标题"

    async def test_locator_exception_continues_to_next_selector(self):
        selectors = SELECTORS["PRINT"]["process_title"]
        page = FakePage(mapping={
            selectors[0]: FakeLocator(raise_on_visible=True),
            selectors[1]: FakeLocator(visible=True, inner_text="标题B"),
        })
        worker, _ = make_worker(page)
        assert await worker.get_process_title() == "标题B"

    async def test_all_selectors_fail_returns_empty_and_screenshot(self):
        page = FakePage()
        worker, bm = make_worker(page)

        title = await worker.get_process_title()

        assert title == ""
        bm.take_screenshot.assert_awaited_once_with("get_process_title_failed")

    async def test_page_exception_returns_empty_and_screenshot(self):
        bm = MagicMock()
        bm.get_page = AsyncMock(side_effect=RuntimeError("page closed"))
        bm.take_screenshot = AsyncMock()
        with patch.object(PrintWorker, "__init__", return_value=None):
            worker = PrintWorker(bm)
        worker._bm = bm
        worker._pdf_printer = PDF_PRINTER

        assert await worker.get_process_title() == ""
        bm.take_screenshot.assert_awaited_once_with("get_process_title_error")


# ---------------------------------------------------------------------------
# get_serial_numbers：选择器策略 + 正则兜底
# ---------------------------------------------------------------------------

class TestGetSerialNumbers:
    """get_serial_numbers 的两级提取策略。"""

    async def test_strategy_one_dedup_and_strip(self):
        selectors = SELECTORS["PRINT"]["serial_number"]
        page = FakePage(mapping={
            selectors[0]: FakeLocator(texts=[" A123 ", "A123", "   ", "B456"]),
        })
        worker, bm = make_worker(page)

        serials = await worker.get_serial_numbers()

        # strip、去重、跳过空白，命中第一个非空选择器即返回
        assert serials == ["A123", "B456"]
        bm.take_screenshot.assert_not_awaited()

    async def test_strategy_one_falls_through_when_first_selector_empty(self):
        selectors = SELECTORS["PRINT"]["serial_number"]
        page = FakePage(mapping={
            selectors[0]: FakeLocator(texts=["  ", ""]),
            selectors[1]: FakeLocator(texts=["SN-1", "SN-1"]),
        })
        worker, _ = make_worker(page)

        assert await worker.get_serial_numbers() == ["SN-1"]

    async def test_regex_fallback_when_no_selector_matches(self):
        body = (
            "工单详情\n"
            "流水号：LS12345678\n"
            "流水号：FX20260101999\n"
            "供应商编号：GY001\n"
            "大额单号：123456789012"
        )
        page = FakePage(body_text=body)
        worker, _ = make_worker(page)

        serials = await worker.get_serial_numbers()

        # 顺序：流水号 -> 编号 -> LS/SL/FX/SZ+8位数字 -> 12位以上纯数字；跨模式去重
        assert serials == ["LS12345678", "FX20260101999", "GY001", "123456789012"]

    async def test_regex_dedup_across_patterns(self):
        page = FakePage(body_text="流水号：LS12345678\n")
        worker, _ = make_worker(page)
        # 模式一与模式三都会命中 LS12345678，只保留一条
        assert await worker.get_serial_numbers() == ["LS12345678"]

    async def test_regex_strips_trailing_punctuation(self):
        page = FakePage(body_text="流水号：ABC123，\n备注：测试\n")
        worker, _ = make_worker(page)
        assert await worker.get_serial_numbers() == ["ABC123"]

    async def test_all_strategies_fail_returns_empty_and_screenshot(self):
        page = FakePage(body_text="页面没有任何流水号信息")
        worker, bm = make_worker(page)

        assert await worker.get_serial_numbers() == []
        bm.take_screenshot.assert_awaited_once_with("get_serial_numbers_failed")

    async def test_body_text_exception_returns_empty_and_screenshot(self):
        body_sel = SELECTORS["COMMON"]["body"][0]
        page = FakePage(mapping={body_sel: FakeLocator(raise_on_inner=True)})
        worker, bm = make_worker(page)

        assert await worker.get_serial_numbers() == []
        bm.take_screenshot.assert_awaited_once_with("get_serial_numbers_failed")

    async def test_page_exception_returns_empty_and_screenshot(self):
        bm = MagicMock()
        bm.get_page = AsyncMock(side_effect=RuntimeError("page closed"))
        bm.take_screenshot = AsyncMock()
        with patch.object(PrintWorker, "__init__", return_value=None):
            worker = PrintWorker(bm)
        worker._bm = bm
        worker._pdf_printer = PDF_PRINTER

        assert await worker.get_serial_numbers() == []
        bm.take_screenshot.assert_awaited_once_with("get_serial_numbers_error")


# ---------------------------------------------------------------------------
# _verify_work_order：工单打开后的校验
# ---------------------------------------------------------------------------

class TestVerifyWorkOrder:
    """_verify_work_order 的选择器校验与页面文本兜底。"""

    async def test_detail_selector_visible(self):
        selectors = _formatted("PRINT", "verify_detail", document_no="DOC1")
        page = FakePage(mapping={selectors[0]: FakeLocator(visible=True)})
        worker, _ = make_worker(page)
        assert await worker._verify_work_order(page, "DOC1") is True

    async def test_body_text_fallback(self):
        page = FakePage(body_text="详情页 DOC1 的其他信息")
        worker, _ = make_worker(page)
        assert await worker._verify_work_order(page, "DOC1") is True

    async def test_not_found_returns_false(self):
        page = FakePage(body_text="详情页 DOC2 的信息")
        worker, _ = make_worker(page)
        assert await worker._verify_work_order(page, "DOC1") is False

    async def test_body_exception_returns_false(self):
        body_sel = SELECTORS["COMMON"]["body"][0]
        page = FakePage(mapping={body_sel: FakeLocator(raise_on_inner=True)})
        worker, _ = make_worker(page)
        assert await worker._verify_work_order(page, "DOC1") is False


# ---------------------------------------------------------------------------
# open_work_order：双击打开工单的多级策略
# ---------------------------------------------------------------------------

class TestOpenWorkOrder:
    """open_work_order 的策略一/二、失败截图与异常兜底。"""

    async def test_strategy_one_double_clicks_cell(self):
        cells = _formatted("PRINT", "work_order_cell", document_no="DOC1")
        cell = FakeLocator(visible=True)
        page = FakePage(mapping={cells[0]: cell})
        worker, bm = make_worker(page)
        worker._verify_work_order = AsyncMock(return_value=True)

        ok = await worker.open_work_order("DOC1")

        assert ok is True
        assert cell.dblclick_count == 1
        assert page.load_states == ["domcontentloaded"]
        worker._verify_work_order.assert_awaited_once()
        bm.take_screenshot.assert_not_awaited()

    async def test_strategy_two_double_clicks_row_first_cell(self):
        rows = _formatted("PRINT", "work_order_row", document_no="DOC1")
        row_sel = ", ".join(rows)
        first_cell_sel = SELECTORS["PRINT"]["row_first_cell"][0]
        first_cell = FakeLocator(visible=True)
        row = FakeLocator(visible=True, child=first_cell)
        page = FakePage(mapping={row_sel: row})
        worker, _ = make_worker(page)
        worker._verify_work_order = AsyncMock(return_value=True)

        ok = await worker.open_work_order("DOC1")

        assert ok is True
        assert first_cell.dblclick_count == 1
        assert first_cell_sel in row.child_selector_calls

    async def test_not_found_takes_screenshot_and_returns_false(self):
        page = FakePage()
        worker, bm = make_worker(page)

        assert await worker.open_work_order("DOC1") is False
        bm.take_screenshot.assert_awaited_once_with(
            "open_work_order_not_found_DOC1"
        )

    async def test_verify_failed_takes_screenshot_and_returns_false(self):
        cells = _formatted("PRINT", "work_order_cell", document_no="DOC1")
        page = FakePage(mapping={cells[0]: FakeLocator(visible=True)})
        worker, bm = make_worker(page)
        worker._verify_work_order = AsyncMock(return_value=False)

        assert await worker.open_work_order("DOC1") is False
        bm.take_screenshot.assert_awaited_once_with(
            "open_work_order_verify_failed_DOC1"
        )

    async def test_load_state_timeout_is_tolerated(self):
        cells = _formatted("PRINT", "work_order_cell", document_no="DOC1")

        class TimeoutPage(FakePage):
            async def wait_for_load_state(self, state="load", timeout=None):
                raise print_worker.PlaywrightTimeout("timeout")

        page = TimeoutPage(mapping={cells[0]: FakeLocator(visible=True)})
        worker, _ = make_worker(page)
        worker._verify_work_order = AsyncMock(return_value=True)

        assert await worker.open_work_order("DOC1") is True

    async def test_page_exception_takes_screenshot_and_returns_false(self):
        bm = MagicMock()
        bm.get_page = AsyncMock(side_effect=RuntimeError("browser crashed"))
        bm.take_screenshot = AsyncMock()
        with patch.object(PrintWorker, "__init__", return_value=None):
            worker = PrintWorker(bm)
        worker._bm = bm
        worker._pdf_printer = PDF_PRINTER

        assert await worker.open_work_order("DOC1") is False
        bm.take_screenshot.assert_awaited_once_with("open_work_order_error_DOC1")


# ---------------------------------------------------------------------------
# close_work_order：关闭工单的多级策略
# ---------------------------------------------------------------------------

class TestCloseWorkOrder:
    """close_work_order 的关闭按钮/Escape/遮罩/恢复四级回退。"""

    async def test_close_button_success(self):
        close_sel = SELECTORS["DIALOG"]["close_button"][0]
        btn = FakeLocator(visible=True)
        page = FakePage(mapping={close_sel: btn})
        worker, bm = make_worker(page)
        worker._verify_list_page = AsyncMock(return_value=True)

        assert await worker.close_work_order() is True
        assert btn.click_count == 1
        assert page.keyboard.pressed == []
        bm.take_screenshot.assert_not_awaited()

    async def test_escape_fallback(self):
        page = FakePage()
        worker, _ = make_worker(page)
        worker._verify_list_page = AsyncMock(return_value=True)

        assert await worker.close_work_order() is True
        assert page.keyboard.pressed == ["Escape"]

    async def test_overlay_fallback(self):
        overlay_sel = ", ".join(SELECTORS["DIALOG"]["overlay"])
        overlay = FakeLocator(visible=True)
        page = FakePage(mapping={overlay_sel: overlay},
                        keyboard=FakeKeyboard(raise_on_press=True))
        worker, _ = make_worker(page)
        worker._verify_list_page = AsyncMock(return_value=True)

        assert await worker.close_work_order() is True
        assert overlay.click_count == 1

    async def test_recover_from_error_fallback(self):
        overlay_sel = ", ".join(SELECTORS["DIALOG"]["overlay"])
        page = FakePage(mapping={overlay_sel: FakeLocator()},
                        keyboard=FakeKeyboard(raise_on_press=True))
        worker, _ = make_worker(page)
        worker._verify_list_page = AsyncMock(return_value=True)

        with patch("print_worker.recover_from_error", new=AsyncMock(return_value=True)) as rec:
            assert await worker.close_work_order() is True
        rec.assert_awaited_once()

    async def test_all_strategies_fail(self):
        overlay_sel = ", ".join(SELECTORS["DIALOG"]["overlay"])
        page = FakePage(mapping={overlay_sel: FakeLocator()},
                        keyboard=FakeKeyboard(raise_on_press=True))
        worker, bm = make_worker(page)

        with patch("print_worker.recover_from_error", new=AsyncMock(return_value=False)):
            assert await worker.close_work_order() is False
        bm.take_screenshot.assert_awaited_once_with("close_work_order_failed")

    async def test_close_ok_but_list_verify_failed(self):
        close_sel = SELECTORS["DIALOG"]["close_button"][0]
        page = FakePage(mapping={close_sel: FakeLocator(visible=True)})
        worker, bm = make_worker(page)
        worker._verify_list_page = AsyncMock(return_value=False)

        assert await worker.close_work_order() is False
        bm.take_screenshot.assert_awaited_once_with(
            "close_work_order_list_verify_failed"
        )

    async def test_page_exception_returns_false_and_screenshot(self):
        bm = MagicMock()
        bm.get_page = AsyncMock(side_effect=RuntimeError("page gone"))
        bm.take_screenshot = AsyncMock()
        with patch.object(PrintWorker, "__init__", return_value=None):
            worker = PrintWorker(bm)
        worker._bm = bm
        worker._pdf_printer = PDF_PRINTER

        assert await worker.close_work_order() is False
        bm.take_screenshot.assert_awaited_once_with("close_work_order_error")


# ---------------------------------------------------------------------------
# _verify_list_page：列表页校验
# ---------------------------------------------------------------------------

class TestVerifyListPage:
    """_verify_list_page 的表格选择器与关键词兜底。"""

    async def test_table_selector_visible(self):
        table_sel = SELECTORS["PRINT"]["list_page_table"][1]
        page = FakePage(mapping={table_sel: FakeLocator(visible=True)})
        worker, _ = make_worker(page)
        assert await worker._verify_list_page(page) is True

    @pytest.mark.parametrize("keyword", ["待付池", "查询", "单据编号"])
    async def test_body_keyword_fallback(self, keyword):
        page = FakePage(body_text=f"当前页面包含 {keyword} 字样")
        worker, _ = make_worker(page)
        assert await worker._verify_list_page(page) is True

    async def test_no_match_returns_false(self):
        page = FakePage(body_text="与列表页无关的内容")
        worker, _ = make_worker(page)
        assert await worker._verify_list_page(page) is False

    async def test_body_exception_returns_false(self):
        body_sel = SELECTORS["COMMON"]["body"][0]
        page = FakePage(mapping={body_sel: FakeLocator(raise_on_inner=True)})
        worker, _ = make_worker(page)
        assert await worker._verify_list_page(page) is False


# ---------------------------------------------------------------------------
# _select_serial_number / _click_print_button
# ---------------------------------------------------------------------------

class TestSelectSerialNumber:
    """_select_serial_number 的选择器遍历。"""

    async def test_first_selector_clicked(self):
        selectors = _formatted("PRINT", "select_serial", serial_no="SN-1")
        locator = FakeLocator(visible=True)
        page = FakePage(mapping={selectors[0]: locator})
        worker, _ = make_worker(page)

        assert await worker._select_serial_number(page, "SN-1") is True
        assert locator.click_count == 1

    async def test_fallback_to_later_selector(self):
        selectors = _formatted("PRINT", "select_serial", serial_no="SN-1")
        locator = FakeLocator(visible=True)
        page = FakePage(mapping={selectors[2]: locator})
        worker, _ = make_worker(page)

        assert await worker._select_serial_number(page, "SN-1") is True
        assert locator.click_count == 1

    async def test_not_found_returns_false(self):
        page = FakePage()
        worker, _ = make_worker(page)
        assert await worker._select_serial_number(page, "SN-1") is False


class TestClickPrintButton:
    """_click_print_button 对 page_utils.safe_click 的遍历。"""

    async def test_returns_true_on_first_success(self):
        selectors = SELECTORS["PRINT"]["print_button"]
        page = FakePage()
        worker, _ = make_worker(page)
        with patch("print_worker.safe_click",
                   new=AsyncMock(side_effect=[False, True])) as safe_click:
            assert await worker._click_print_button(page) is True
        assert safe_click.await_args_list == [
            call(page, selectors[0]), call(page, selectors[1]),
        ]

    async def test_all_fail_returns_false(self):
        selectors = SELECTORS["PRINT"]["print_button"]
        page = FakePage()
        worker, _ = make_worker(page)
        with patch("print_worker.safe_click",
                   new=AsyncMock(return_value=False)) as safe_click:
            assert await worker._click_print_button(page) is False
        assert safe_click.await_count == len(selectors)


# ---------------------------------------------------------------------------
# 三种打印策略
# ---------------------------------------------------------------------------

class TestPrintViaPagePdf:
    """策略一 page.pdf() 的成功判定（文件存在且非空）。"""

    async def test_pdf_written_success(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage(pdf_fn=_write_file)
        worker, _ = make_worker(page)
        assert await worker._print_via_page_pdf(page, str(pdf)) is True
        assert pdf.exists()

    async def test_empty_file_is_failure(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage(pdf_fn=_write_empty_file)
        worker, _ = make_worker(page)
        assert await worker._print_via_page_pdf(page, str(pdf)) is False

    async def test_exception_is_failure(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage(pdf_fn=_raise_pdf)
        worker, _ = make_worker(page)
        assert await worker._print_via_page_pdf(page, str(pdf)) is False
        assert not pdf.exists()


class TestPrintViaIntercept:
    """策略二 拦截 window.print()：HTML 捕获、上下文检查、临时页生成。"""

    async def test_context_none_returns_false(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage(evaluate_result="<html>ok</html>")
        worker, bm = make_worker(page, context=None)
        assert await worker._print_via_intercept(page, str(pdf)) is False

    async def test_empty_html_returns_false(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        context = MagicMock()
        context.new_page = AsyncMock()
        page = FakePage(evaluate_result="")
        worker, _ = make_worker(page, context=context)
        assert await worker._print_via_intercept(page, str(pdf)) is False
        context.new_page.assert_not_awaited()

    async def test_success(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        temp_page = FakeTempPage(pdf_fn=_write_file)
        context = MagicMock()
        context.new_page = AsyncMock(return_value=temp_page)
        page = FakePage(evaluate_result="<html>captured</html>")
        worker, _ = make_worker(page, context=context)

        assert await worker._print_via_intercept(page, str(pdf)) is True
        assert temp_page.content_set == "<html>captured</html>"
        assert temp_page.closed is True
        context.new_page.assert_awaited_once()

    async def test_empty_pdf_returns_false(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        temp_page = FakeTempPage(pdf_fn=_write_empty_file)
        context = MagicMock()
        context.new_page = AsyncMock(return_value=temp_page)
        page = FakePage(evaluate_result="<html>x</html>")
        worker, _ = make_worker(page, context=context)
        assert await worker._print_via_intercept(page, str(pdf)) is False
        assert temp_page.closed is True

    async def test_set_content_exception_returns_false(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        temp_page = FakeTempPage(pdf_fn=_write_file, raise_on_set_content=True)
        context = MagicMock()
        context.new_page = AsyncMock(return_value=temp_page)
        page = FakePage(evaluate_result="<html>x</html>")
        worker, _ = make_worker(page, context=context)
        assert await worker._print_via_intercept(page, str(pdf)) is False
        assert temp_page.closed is True


class TestPrintViaDialog:
    """策略三 Ctrl+P 打印对话框：等待文件、打印机/保存按钮、pdf 兜底。"""

    async def test_existing_file_success(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        _write_file(pdf)
        page = FakePage(pdf_fn=_raise_pdf)
        worker, _ = make_worker(page)
        assert await worker._print_via_dialog(page, str(pdf)) is True
        assert page.keyboard.pressed == ["Control+p"]

    async def test_printer_option_clicked(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        _write_file(pdf)
        printer_sel = _formatted("PRINT", "printer_option", printer=PDF_PRINTER)[0]
        option = FakeLocator(visible=True)
        page = FakePage(mapping={printer_sel: option})
        worker, _ = make_worker(page)
        assert await worker._print_via_dialog(page, str(pdf)) is True
        assert option.click_count == 1

    async def test_save_button_clicked(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        _write_file(pdf)
        save_sel = SELECTORS["PRINT"]["save_button"][0]
        btn = FakeLocator(visible=True)
        page = FakePage(mapping={save_sel: btn})
        worker, _ = make_worker(page)
        assert await worker._print_via_dialog(page, str(pdf)) is True
        assert btn.click_count == 1

    async def test_pdf_fallback_after_dialog(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage(pdf_fn=_write_file)
        worker, _ = make_worker(page)
        assert await worker._print_via_dialog(page, str(pdf)) is True
        assert pdf.exists()

    async def test_all_fail_returns_false(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage(pdf_fn=_raise_pdf)
        worker, _ = make_worker(page)
        assert await worker._print_via_dialog(page, str(pdf)) is False
        assert not pdf.exists()

    async def test_keyboard_exception_returns_false(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage(keyboard=FakeKeyboard(raise_on_press=True))
        worker, _ = make_worker(page)
        assert await worker._print_via_dialog(page, str(pdf)) is False


# ---------------------------------------------------------------------------
# print_approval_form：主流程与重试
# ---------------------------------------------------------------------------

def _patch_print_steps(worker, *, select=True, click=True,
                       page_pdf=False, intercept=False, dialog=False):
    """把 print_approval_form 依赖的子步骤全部替换为 AsyncMock。"""
    worker._select_serial_number = AsyncMock(return_value=select)
    worker._click_print_button = AsyncMock(return_value=click)
    worker._print_via_page_pdf = AsyncMock(return_value=page_pdf)
    worker._print_via_intercept = AsyncMock(return_value=intercept)
    worker._print_via_dialog = AsyncMock(return_value=dialog)


class TestPrintApprovalForm:
    """print_approval_form 的策略顺序、重试与截图。"""

    async def test_creates_parent_dirs_before_printing(self, tmp_path):
        pdf = tmp_path / "nested" / "dir" / "out.pdf"
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_print_steps(worker, select=False)

        assert await worker.print_approval_form("S1", str(pdf), max_retries=1) is False
        assert (tmp_path / "nested" / "dir").is_dir()

    async def test_success_via_page_pdf_first(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_print_steps(worker, page_pdf=True)

        with patch("print_worker.log_audit") as audit:
            assert await worker.print_approval_form("S1", str(pdf)) is True
        audit.assert_called_once_with("打印审批表", "S1", "成功(page.pdf)")
        worker._print_via_intercept.assert_not_awaited()
        worker._print_via_dialog.assert_not_awaited()

    async def test_success_via_intercept_second(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_print_steps(worker, intercept=True)

        with patch("print_worker.log_audit") as audit:
            assert await worker.print_approval_form("S1", str(pdf)) is True
        audit.assert_called_once_with("打印审批表", "S1", "成功(拦截)")

    async def test_success_via_dialog_third(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_print_steps(worker, dialog=True)

        with patch("print_worker.log_audit") as audit:
            assert await worker.print_approval_form("S1", str(pdf)) is True
        audit.assert_called_once_with("打印审批表", "S1", "成功(对话框)")

    async def test_retry_until_success(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_print_steps(worker)
        # 第一次三策略全败，第二次 page.pdf 成功
        worker._print_via_page_pdf = AsyncMock(side_effect=[False, True])

        assert await worker.print_approval_form("S1", str(pdf), max_retries=2) is True
        assert worker._select_serial_number.await_count == 2

    async def test_select_failed_retries_then_false(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage()
        worker, bm = make_worker(page)
        _patch_print_steps(worker, select=False)

        assert await worker.print_approval_form("S1", str(pdf), max_retries=2) is False
        assert worker._select_serial_number.await_count == 2
        assert bm.take_screenshot.await_count == 2
        bm.take_screenshot.assert_awaited_with("select_serial_failed_S1")

    async def test_click_failed_retries_then_false(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage()
        worker, bm = make_worker(page)
        _patch_print_steps(worker, click=False)

        assert await worker.print_approval_form("S1", str(pdf), max_retries=2) is False
        bm.take_screenshot.assert_awaited_with("print_button_failed_S1")

    async def test_all_strategies_fail_final_screenshot(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage()
        worker, bm = make_worker(page)
        _patch_print_steps(worker)

        assert await worker.print_approval_form("S1", str(pdf), max_retries=2) is False
        bm.take_screenshot.assert_awaited_once_with(
            "print_all_strategies_failed_S1"
        )

    async def test_exception_in_step_retries_then_false(self, tmp_path):
        pdf = tmp_path / "out.pdf"
        page = FakePage()
        worker, bm = make_worker(page)
        _patch_print_steps(worker)
        worker._select_serial_number = AsyncMock(side_effect=RuntimeError("boom"))

        assert await worker.print_approval_form("S1", str(pdf), max_retries=2) is False
        # 每次 attempt 异常截图 + 循环结束后的最终失败截图
        assert bm.take_screenshot.await_count == 3
        bm.take_screenshot.assert_any_await("print_approval_error_S1")


# ---------------------------------------------------------------------------
# print_all_serial_numbers：文件名清洗与结果汇总
# ---------------------------------------------------------------------------

class TestPrintAllSerialNumbers:
    """print_all_serial_numbers 的文件名生成、单条失败不中断、结果结构。"""

    async def test_sanitizes_illegal_chars_in_filename(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        worker.get_serial_numbers = AsyncMock(return_value=["S/1", "S:2*?"])
        worker.print_approval_form = AsyncMock(return_value=True)

        results = await worker.print_all_serial_numbers(
            str(tmp_path), '报销/单:2026*?"<>|'
        )

        expected_first = str(tmp_path / "报销单2026_S1.pdf")
        expected_second = str(tmp_path / "报销单2026_S2.pdf")
        assert results[0]["pdf_path"] == expected_first
        assert results[1]["pdf_path"] == expected_second
        assert worker.print_approval_form.await_args_list == [
            call("S/1", expected_first), call("S:2*?", expected_second),
        ]

    async def test_success_result_structure(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        worker.get_serial_numbers = AsyncMock(return_value=["S1"])
        worker.print_approval_form = AsyncMock(return_value=True)

        results = await worker.print_all_serial_numbers(str(tmp_path), "标题")

        assert len(results) == 1
        assert set(results[0].keys()) == {
            "serial_no", "pdf_path", "is_success", "error_message",
        }
        assert results[0] == {
            "serial_no": "S1",
            "pdf_path": str(tmp_path / "标题_S1.pdf"),
            "is_success": True,
            "error_message": "",
        }

    async def test_failure_result_structure(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        worker.get_serial_numbers = AsyncMock(return_value=["S1"])
        worker.print_approval_form = AsyncMock(return_value=False)

        results = await worker.print_all_serial_numbers(str(tmp_path), "标题")

        assert results[0]["pdf_path"] == ""
        assert results[0]["is_success"] is False
        assert results[0]["error_message"] == "流水号 S1 打印失败"

    async def test_single_failure_does_not_stop_others(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        worker.get_serial_numbers = AsyncMock(return_value=["S1", "S2", "S3"])
        worker.print_approval_form = AsyncMock(side_effect=[True, False, True])

        results = await worker.print_all_serial_numbers(str(tmp_path), "标题")

        assert [r["is_success"] for r in results] == [True, False, True]
        assert [r["serial_no"] for r in results] == ["S1", "S2", "S3"]
        assert worker.print_approval_form.await_count == 3

    async def test_empty_serial_list_returns_empty(self, tmp_path):
        page = FakePage()
        worker, bm = make_worker(page)
        worker.get_serial_numbers = AsyncMock(return_value=[])

        with patch("print_worker.log_error") as log_error:
            results = await worker.print_all_serial_numbers(str(tmp_path), "标题")

        assert results == []
        log_error.assert_called_once_with("打印所有流水号", "未获取到流水号列表")

    async def test_creates_base_dir(self, tmp_path):
        base = tmp_path / "deep" / "pdfs"
        page = FakePage()
        worker, _ = make_worker(page)
        worker.get_serial_numbers = AsyncMock(return_value=[])
        await worker.print_all_serial_numbers(str(base), "标题")
        assert base.is_dir()

    async def test_audit_log_summary(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        worker.get_serial_numbers = AsyncMock(return_value=["S1", "S2", "S3"])
        worker.print_approval_form = AsyncMock(side_effect=[True, False, True])

        with patch("print_worker.log_audit") as audit:
            await worker.print_all_serial_numbers(str(tmp_path), "标题A")

        audit.assert_called_once_with("批量打印", "标题A", "成功2/3")


# ---------------------------------------------------------------------------
# process_record：单条记录编排
# ---------------------------------------------------------------------------

def _ok_print_result(serial="S1"):
    return {
        "serial_no": serial,
        "pdf_path": f"/tmp/{serial}.pdf",
        "is_success": True,
        "error_message": "",
    }


def _fail_print_result(serial="S1"):
    return {
        "serial_no": serial,
        "pdf_path": "",
        "is_success": False,
        "error_message": f"流水号 {serial} 打印失败",
    }


def _patch_record_steps(worker, *, open_ok=True, title="标题A",
                        serials=("S1",), print_results=None, close_ok=True):
    """替换 process_record 调用的各异步子方法。"""
    if print_results is None:
        print_results = [_ok_print_result()]
    worker.open_work_order = AsyncMock(return_value=open_ok)
    worker.get_process_title = AsyncMock(return_value=title)
    worker.get_serial_numbers = AsyncMock(return_value=list(serials))
    worker.print_all_serial_numbers = AsyncMock(return_value=print_results)
    worker.close_work_order = AsyncMock(return_value=close_ok)


class TestProcessRecord:
    """process_record 的编排逻辑：短路、默认标题、汇总、恢复。"""

    async def test_record_id_prefers_document_no(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(worker)

        result = await worker.process_record(
            {"document_no": "D1", "serial_no": "S9"}, str(tmp_path)
        )
        assert result.record_id == "D1"
        assert result.document_no == "D1"

    async def test_record_id_falls_back_to_serial_no(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(worker)

        result = await worker.process_record({"serial_no": "S9"}, str(tmp_path))
        assert result.record_id == "S9"
        assert result.document_no == ""

    async def test_record_id_empty_when_both_missing(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(worker)

        result = await worker.process_record({}, str(tmp_path))
        assert result.record_id == ""
        assert result.document_no == ""

    async def test_open_fail_short_circuits(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(worker, open_ok=False)

        result = await worker.process_record({"document_no": "D1"}, str(tmp_path))

        assert result.is_success is False
        assert result.error_message == "打开工单失败: D1"
        worker.print_all_serial_numbers.assert_not_awaited()
        worker.close_work_order.assert_not_awaited()

    async def test_empty_title_uses_default_filename_title(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(worker, title="")

        result = await worker.process_record({"document_no": "D1"}, str(tmp_path))

        assert result.process_title == ""
        worker.print_all_serial_numbers.assert_awaited_once_with(
            str(tmp_path), "工单_D1"
        )

    async def test_no_serials_short_circuits_but_closes(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(worker, serials=())

        result = await worker.process_record({"document_no": "D1"}, str(tmp_path))

        assert result.is_success is False
        assert result.error_message == "未找到流水号: D1"
        worker.print_all_serial_numbers.assert_not_awaited()
        worker.close_work_order.assert_awaited_once()

    async def test_all_print_fail(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(
            worker,
            serials=("S1", "S2"),
            print_results=[_fail_print_result("S1"), _fail_print_result("S2")],
        )

        result = await worker.process_record({"document_no": "D1"}, str(tmp_path))

        assert result.is_success is False
        assert result.error_message == "所有流水号打印失败: D1"
        assert result.printed_serial_numbers == []
        assert result.pdf_path == ""

    async def test_partial_fail_marks_success_with_message(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(
            worker,
            serials=("S1", "S2"),
            print_results=[_ok_print_result("S1"), _fail_print_result("S2")],
        )

        result = await worker.process_record({"document_no": "D1"}, str(tmp_path))

        assert result.is_success is True
        assert result.error_message == "部分流水号打印失败(1/2)"
        assert result.printed_serial_numbers == ["S1"]
        assert result.pdf_path == "/tmp/S1.pdf"

    async def test_all_success(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(
            worker,
            serials=("S1", "S2"),
            print_results=[_ok_print_result("S1"), _ok_print_result("S2")],
        )

        result = await worker.process_record({"document_no": "D1"}, str(tmp_path))

        assert result.is_success is True
        assert result.error_message == ""
        assert result.printed_serial_numbers == ["S1", "S2"]
        assert result.pdf_path == "/tmp/S1.pdf"

    async def test_pdf_path_takes_first_successful(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(
            worker,
            serials=("S1", "S2"),
            print_results=[_fail_print_result("S1"), _ok_print_result("S2")],
        )

        result = await worker.process_record({"document_no": "D1"}, str(tmp_path))

        assert result.pdf_path == "/tmp/S2.pdf"
        assert result.printed_serial_numbers == ["S2"]

    async def test_close_fail_triggers_recover_from_error(self, tmp_path):
        page = FakePage()
        worker, bm = make_worker(page)
        _patch_record_steps(worker, close_ok=False)

        with patch("print_worker.recover_from_error", new=AsyncMock()) as rec:
            await worker.process_record({"document_no": "D1"}, str(tmp_path))

        rec.assert_awaited_once_with(page)

    async def test_exception_sets_message_screenshot_and_recovers(self, tmp_path):
        page = FakePage()
        worker, bm = make_worker(page)
        _patch_record_steps(worker)
        worker.open_work_order = AsyncMock(side_effect=RuntimeError("boom"))

        with patch("print_worker.recover_from_error", new=AsyncMock()) as rec:
            result = await worker.process_record(
                {"document_no": "D1"}, str(tmp_path)
            )

        assert result.is_success is False
        assert result.error_message.startswith("处理工单异常:")
        assert "boom" in result.error_message
        bm.take_screenshot.assert_awaited_once_with("process_record_error_D1")
        rec.assert_awaited_once_with(page)

    async def test_final_audit_log(self, tmp_path):
        page = FakePage()
        worker, _ = make_worker(page)
        _patch_record_steps(worker)

        with patch("print_worker.log_audit") as audit:
            await worker.process_record({"document_no": "D1"}, str(tmp_path))

        audit.assert_called_once_with("工单打印", "D1", "成功")
