# bip_export_vouchers.py 单元测试
# 覆盖纯逻辑：API 响应解析、DOM 行解析、Excel 写出、期间参数推导、
# API 直连 payload 拼装、导出编排（失败/回退路径）、CLI 参数处理。
# 浏览器（playwright）全部以 AsyncMock/MagicMock 替换；DOWNLOAD_DIR 用
# monkeypatch 指向 tmp_path；import 期间的 mkdir 副作用被 patch 拦掉。

import asyncio
import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from openpyxl import load_workbook

# bip_print_final 模块级要求 BIP_PASSWORD 环境变量存在（与 tests/test_bip_printer_class.py 约定一致）
os.environ.setdefault("BIP_PASSWORD", "test_password_for_unit_test")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# import bip_export_vouchers 会连带 import bip_print_final / config / logger，
# 模块级存在 DOWNLOAD_DIR.mkdir、BIP_PDF_DIR.mkdir 等文件系统副作用。导入窗口期内
# 临时禁用 Path.mkdir，避免在仓库里建目录；import 本身不启动浏览器/不联网
# （与 tests/test_bip_printer_class.py 直接 import bip_print_final 的做法一致）。
with patch.object(Path, "mkdir", lambda self, *a, **k: None):
    import bip_export_vouchers as bev
    from bip_export_vouchers import BIPVoucherExporter

import config


def _make_exporter() -> BIPVoucherExporter:
    """构造不启动浏览器的导出器实例（按 tests/test_receipt_extractor_gui.py 的约定
    绕过 __init__，链路上的 BIPPrinter 生命周期方法由各测试自行替换为 AsyncMock）。"""
    with patch.object(BIPVoucherExporter, "__init__", return_value=None):
        return BIPVoucherExporter()


def _fake_context() -> MagicMock:
    """构造可用的假 playwright context：pages 为空列表，route/on 为 MagicMock。"""
    ctx = MagicMock()
    ctx.pages = []
    return ctx


async def _run_success_export(monkeypatch, tmp_path, exporter, book_full="测试账簿A",
                              book_short="A"):
    """辅助：以单账簿 + 固定期间跑通 export_voucher_list 并返回导出的 Excel 路径。

    调用方需预先给 exporter 装配好 setup/login/navigate_to_voucher_query/
    get_voucher_frame/select_account_book/teardown 及至少一条取数路径
    （api / 被动监听 / DOM）。断言文件名格式与落盘位置。
    """
    monkeypatch.setattr(bev, "BOOKS", [(book_full, book_short)])
    monkeypatch.setenv("DATE_START", "2026-01-01")
    monkeypatch.setenv("DATE_END", "2026-06-30")
    fake_asyncio = MagicMock()
    fake_asyncio.sleep = AsyncMock()
    monkeypatch.setattr(bev, "asyncio", fake_asyncio)
    monkeypatch.setattr(bev, "DOWNLOAD_DIR", tmp_path)

    result = await exporter.export_voucher_list()
    assert result is not None
    assert re.fullmatch(r"凭证列表_\d{8}_\d{6}\.xlsx", result.name)
    assert result.parent == tmp_path
    return result


# ---------------------------------------------------------------------------
# 模块级属性
# ---------------------------------------------------------------------------
class TestModuleAttributes:
    def test_download_dir_is_path(self):
        assert isinstance(bev.DOWNLOAD_DIR, Path)

    def test_books_is_config_single_source(self):
        """BOOKS 应直接引用 config 的单一数据源（同一对象）。"""
        assert bev.BOOKS is config.BOOKS
        assert len(bev.BOOKS) == 4
        assert all(isinstance(b, tuple) and len(b) == 2 for b in bev.BOOKS)

    def test_export_voucher_list_signature(self):
        """导出入口应为 async 且无必填参数。"""
        import inspect
        sig = inspect.signature(BIPVoucherExporter.export_voucher_list)
        assert inspect.iscoroutinefunction(BIPVoucherExporter.export_voucher_list)
        assert list(sig.parameters) == ["self"]


# ---------------------------------------------------------------------------
# _parse_api_response — API 行数据 → 凭证记录
# ---------------------------------------------------------------------------
class TestParseApiResponse:
    def setup_method(self):
        self.exporter = _make_exporter()

    def test_full_row(self):
        rows = [{
            "period": "2026-01",
            "billCode": "记-001",
            "busidate": "2026-01-08 00:00:00",
            "debit_original": "100.00",
            "credit_original": "0.00",
            "bodydescription": "差旅费报销",
            "accbook": "金湾广场项目",
        }]
        recs = self.exporter._parse_api_response(rows, "默认账簿")
        assert recs == [{
            "期间": "2026-01",
            "凭证号": "记-001",
            "凭证日期": "2026-01-08",  # 时间部分被去掉
            "借方金额": "100.00",
            "贷方金额": "0.00",
            "分录摘要": "差旅费报销",
            "账簿": "金湾广场项目",
        }]

    def test_voucher_no_fallback_to_voucher_type_sort(self):
        """billCode 为空时用 记-{voucherType_sort} 兜底。"""
        rows = [{"period": "2026-02", "voucherType_sort": "5"}]
        recs = self.exporter._parse_api_response(rows, "账簿A")
        assert len(recs) == 1
        assert recs[0]["凭证号"] == "记-5"

    def test_row_without_voucher_no_dropped(self):
        """billCode 与 voucherType_sort 都为空 → 无凭证号 → 丢弃。"""
        rows = [{"period": "2026-02", "busidate": "2026-02-01"}]
        assert self.exporter._parse_api_response(rows, "账簿A") == []

    def test_literal_none_voucher_no_dropped(self):
        """凭证号为字符串 "None" 时丢弃（防御脏数据）。"""
        rows = [{"billCode": "None"}]
        assert self.exporter._parse_api_response(rows, "账簿A") == []

    def test_non_dict_rows_skipped(self):
        rows = [None, "字符串", 123, {"billCode": "记-7"}]
        recs = self.exporter._parse_api_response(rows, "账簿A")
        assert len(recs) == 1
        assert recs[0]["凭证号"] == "记-7"

    def test_numeric_values_stringified(self):
        rows = [{"period": 202601, "billCode": "记-1", "debit_original": 100.5,
                 "credit_original": 0}]
        recs = self.exporter._parse_api_response(rows, "账簿A")
        assert recs[0]["期间"] == "202601"
        assert recs[0]["借方金额"] == "100.5"
        assert recs[0]["贷方金额"] == "0"

    def test_amount_fallback_to_org_fields(self):
        """debit/credit_original 缺失时回退 debit_org/credit_org。"""
        rows = [{"billCode": "记-1", "debit_org": "11", "credit_org": "22"}]
        recs = self.exporter._parse_api_response(rows, "账簿A")
        assert recs[0]["借方金额"] == "11"
        assert recs[0]["贷方金额"] == "22"

    def test_summary_fallback_to_srcsystem(self):
        """bodydescription 缺失时回退 srcsystem。"""
        rows = [{"billCode": "记-1", "srcsystem": "外部系统摘要"}]
        recs = self.exporter._parse_api_response(rows, "账簿A")
        assert recs[0]["分录摘要"] == "外部系统摘要"

    def test_accbook_defaults_to_book_full(self):
        """accbook 缺失时用传入的账簿全称兜底。"""
        rows = [{"billCode": "记-1"}]
        recs = self.exporter._parse_api_response(rows, "示例商业管理有限公司")
        assert recs[0]["账簿"] == "示例商业管理有限公司"

    def test_busidate_without_time_kept(self):
        rows = [{"billCode": "记-1", "busidate": "2026-03-15"}]
        recs = self.exporter._parse_api_response(rows, "账簿A")
        assert recs[0]["凭证日期"] == "2026-03-15"

    def test_empty_input(self):
        assert self.exporter._parse_api_response([], "账簿A") == []

    def test_explicit_null_amount_becomes_literal_none(self):
        """已知特性（缺陷记录）：API 返回显式 null 时 str(None) → 字符串 "None"，
        会原样写入 Excel 的借方/贷方金额列。此处固化当前行为以便回归发现。"""
        rows = [{"billCode": "记-1", "debit_original": None, "credit_original": None}]
        recs = self.exporter._parse_api_response(rows, "账簿A")
        assert recs[0]["借方金额"] == "None"
        assert recs[0]["贷方金额"] == "None"


# ---------------------------------------------------------------------------
# _parse_rows_to_records — DOM 原始行 → 凭证记录
# ---------------------------------------------------------------------------
class TestParseRowsToRecords:
    def setup_method(self):
        self.exporter = _make_exporter()

    def test_single_voucher(self):
        # 列顺序: 空,序号,账簿,附件,期间,凭证日期,凭证号,分录摘要,科目编码,空,科目名称,空
        rows = [["", "1", "账簿A", "2", "2026-01", "2026-01-08", "记-1",
                 "差旅费", "1001", "", "银行存款", ""]]
        recs = self.exporter._parse_rows_to_records(rows)
        assert recs == [{
            "期间": "2026-01",
            "凭证号": "记-1",
            "凭证日期": "2026-01-08",
            "借方金额": "",
            "贷方金额": "",
            "分录摘要": "差旅费",
            "凭证摘要": "差旅费",
            "账簿": "",
        }]

    def test_multiple_vouchers_in_order(self):
        rows = [
            ["", "1", "账簿A", "1", "2026-01", "2026-01-08", "记-1", "摘要一", "1001", "", "", ""],
            ["", "2", "账簿A", "1", "2026-01", "2026-01-09", "记-2", "摘要二", "1001", "", "", ""],
        ]
        recs = self.exporter._parse_rows_to_records(rows)
        assert [r["凭证号"] for r in recs] == ["记-1", "记-2"]
        assert [r["凭证日期"] for r in recs] == ["2026-01-08", "2026-01-09"]

    def test_continuation_row_fills_empty_summary(self):
        """首行摘要为空时，后续分录行补填 分录摘要/凭证摘要。"""
        rows = [
            ["", "1", "账簿A", "1", "2026-01", "2026-01-08", "记-1", "", "1001", "", "", ""],
            ["", "", "", "", "", "", "", "补填摘要", "1002", "", "", ""],
        ]
        recs = self.exporter._parse_rows_to_records(rows)
        assert len(recs) == 1
        assert recs[0]["分录摘要"] == "补填摘要"
        assert recs[0]["凭证摘要"] == "补填摘要"

    def test_continuation_row_does_not_overwrite_summary(self):
        """首行已有摘要时，后续分录行不覆盖。"""
        rows = [
            ["", "1", "账簿A", "1", "2026-01", "2026-01-08", "记-1", "原摘要", "1001", "", "", ""],
            ["", "", "", "", "", "", "", "分录摘要", "1002", "", "", ""],
        ]
        recs = self.exporter._parse_rows_to_records(rows)
        assert recs[0]["分录摘要"] == "原摘要"
        assert recs[0]["凭证摘要"] == "原摘要"

    def test_header_and_short_rows_skipped(self):
        rows = [
            ["", "序号", "账簿", "附件", "会计期间", "凭证日期", "凭证号", "分录摘要"],
            ["a", "b"],                      # 少于 3 列
            [],                              # 空行
        ]
        assert self.exporter._parse_rows_to_records(rows) == []

    def test_rows_without_voucher_no_produce_nothing(self):
        rows = [["", "1", "账簿A", "1", "2026-01", "2026-01-08", "", "只有摘要"]]
        assert self.exporter._parse_rows_to_records(rows) == []

    def test_empty_input(self):
        assert self.exporter._parse_rows_to_records([]) == []


# ---------------------------------------------------------------------------
# _write_excel — 数据 → Excel 文件
# ---------------------------------------------------------------------------
class TestWriteExcel:
    def setup_method(self):
        self.exporter = _make_exporter()

    def _rec(self, no="记-1", period="2026-01", date="2026-01-08"):
        return {"期间": period, "凭证号": no, "凭证日期": date,
                "借方金额": "100.00", "贷方金额": "0.00",
                "分录摘要": "摘要", "凭证摘要": "凭证摘要"}

    def test_two_books_layout(self, tmp_path, monkeypatch):
        monkeypatch.setattr(bev, "DOWNLOAD_DIR", tmp_path)
        data = {"账簿甲": [self._rec("记-1"), self._rec("记-2")],
                "账簿乙": [self._rec("记-3", period="2026-02")]}
        path = self.exporter._write_excel(data)

        assert path.parent == tmp_path
        assert re.fullmatch(r"凭证列表_\d{8}_\d{6}\.xlsx", path.name)
        assert path.exists()

        wb = load_workbook(path)
        assert wb.sheetnames == ["账簿甲", "账簿乙"]

        ws = wb["账簿甲"]
        assert ws.cell(row=1, column=1).value == "账簿甲 凭证列表"
        headers = [ws.cell(row=2, column=c).value for c in range(1, 9)]
        assert headers == ["期间", "凭证号", "凭证日期", "借方金额", "贷方金额",
                           "分录摘要", "凭证摘要", "账簿"]
        row3 = [ws.cell(row=3, column=c).value for c in range(1, 9)]
        assert row3 == ["2026-01", "记-1", "2026-01-08", "100.00", "0.00",
                        "摘要", "凭证摘要", "账簿甲"]
        row4 = [ws.cell(row=4, column=c).value for c in range(1, 9)]
        assert row4[1] == "记-2"
        assert ws.max_row == 4  # 标题 + 列名 + 2 行数据

        ws2 = wb["账簿乙"]
        assert ws2.cell(row=1, column=1).value == "账簿乙 凭证列表"
        assert ws2.cell(row=3, column=8).value == "账簿乙"  # 第 8 列恒为账簿全称
        assert ws2.max_row == 3  # 标题 + 列名 + 1 行数据

    def test_sheet_title_truncated_to_31_chars(self, tmp_path, monkeypatch):
        """Excel sheet 名上限 31 字符，超长账簿名应截断。"""
        monkeypatch.setattr(bev, "DOWNLOAD_DIR", tmp_path)
        long_name = "超长账簿名称" * 10  # 60 字符
        assert len(long_name) > 31
        path = self.exporter._write_excel({long_name: [self._rec()]})
        wb = load_workbook(path)
        assert wb.sheetnames == [long_name[:31]]

    def test_empty_data_writes_default_sheet(self, tmp_path, monkeypatch):
        """空数据也会落盘（仅剩 openpyxl 默认空 Sheet）——固化当前行为。"""
        monkeypatch.setattr(bev, "DOWNLOAD_DIR", tmp_path)
        path = self.exporter._write_excel({})
        assert path.exists()
        wb = load_workbook(path)
        assert len(wb.sheetnames) == 1

    def test_missing_record_keys_default_to_empty(self, tmp_path, monkeypatch):
        """记录缺字段时单元格为空（openpyxl 回读未写入单元格为 None）。"""
        monkeypatch.setattr(bev, "DOWNLOAD_DIR", tmp_path)
        path = self.exporter._write_excel({"账簿甲": [{}]})
        wb = load_workbook(path)
        ws = wb["账簿甲"]
        assert [ws.cell(row=3, column=c).value for c in range(1, 9)] == \
            [None, None, None, None, None, None, None, "账簿甲"]

    def test_filename_timestamp_format(self, tmp_path, monkeypatch):
        monkeypatch.setattr(bev, "DOWNLOAD_DIR", tmp_path)
        path = self.exporter._write_excel({"账簿甲": []})
        m = re.fullmatch(r"凭证列表_(\d{8}_\d{6})\.xlsx", path.name)
        assert m, f"文件名不符合 凭证列表_YYYYMMDD_HHMMSS.xlsx: {path.name}"
        from datetime import datetime
        datetime.strptime(m.group(1), "%Y%m%d_%H%M%S")  # 可解析即格式正确


# ---------------------------------------------------------------------------
# _setup_api_interceptor — 监听器注册（context 为 mock）
# ---------------------------------------------------------------------------
class TestSetupApiInterceptor:
    def setup_method(self):
        self.exporter = _make_exporter()

    async def test_no_context_returns_early(self):
        """context 不可用时应安全返回，不注册任何监听器（同步方法，无需 await）。"""
        self.exporter.context = None
        self.exporter._setup_api_interceptor("2026-01", "2026-06")
        assert not hasattr(self.exporter, "_api_total_count")

    async def test_registers_route_and_initializes_state(self):
        ctx = _fake_context()
        self.exporter.context = ctx
        self.exporter._setup_api_interceptor("2026-01", "2026-06")

        assert self.exporter._api_total_count == 0
        assert self.exporter._api_page_size == 10
        assert self.exporter._api_total_locked is False
        assert self.exporter._api_url == ""
        assert self.exporter._api_request_body == {}

        ctx.route.assert_called_once()
        assert ctx.route.call_args.args[0] == "**/mdf-node/uniform/bill/list**"
        ctx.on.assert_called_once()  # ("page", handler) 注册到假 context


# ---------------------------------------------------------------------------
# _fetch_vouchers_via_api — 直接 API 调用的 payload 拼装
# ---------------------------------------------------------------------------
class TestFetchVouchersViaApi:
    def setup_method(self):
        self.exporter = _make_exporter()
        self.api_url = "https://bip.example.com/mdf-node/uniform/bill/list"
        self.base_body = {
            "page": {"pageSize": 10, "pageIndex": 1},
            "condition": {"commonVOs": [
                {"itemName": "rangeperiod", "value1": "2025-01,2025-06,0"},
                {"itemName": "other", "value1": "keep"},
            ]},
        }

    def _resp(self, status=200, payload=None):
        body = json.dumps(payload if payload is not None else
                          {"data": {"recordList": [{"billCode": "记-1"}],
                                    "recordCount": 1}})
        resp = MagicMock()
        resp.status = status
        resp.text = AsyncMock(return_value=body)
        return resp

    async def test_missing_api_url_returns_empty(self):
        self.exporter._api_url = ""
        self.exporter._api_request_body = dict(self.base_body)
        page = MagicMock()
        page.request.post = AsyncMock()
        assert await self.exporter._fetch_vouchers_via_api(
            page, "账簿A", "2026-01", "2026-06") == []
        page.request.post.assert_not_awaited()

    async def test_missing_request_body_returns_empty(self):
        self.exporter._api_url = self.api_url
        self.exporter._api_request_body = {}
        page = MagicMock()
        page.request.post = AsyncMock()
        assert await self.exporter._fetch_vouchers_via_api(
            page, "账簿A", "2026-01", "2026-06") == []
        page.request.post.assert_not_awaited()

    async def test_success_returns_rows_and_rewrites_payload(self):
        self.exporter._api_url = self.api_url
        self.exporter._api_request_body = json.loads(json.dumps(self.base_body))
        page = MagicMock()
        page.request.post = AsyncMock(return_value=self._resp())

        rows = await self.exporter._fetch_vouchers_via_api(
            page, "账簿A", "2026-01", "2026-06")

        assert rows == [{"billCode": "记-1"}]
        page.request.post.assert_awaited_once()
        call = page.request.post.await_args
        assert call.args[0] == self.api_url
        payload = json.loads(call.kwargs["data"])
        assert payload["page"]["pageSize"] == "5000"
        assert payload["page"]["pageIndex"] == 1
        assert payload["condition"]["commonVOs"][0]["value1"] == "2026-01,2026-06,0"
        assert payload["condition"]["commonVOs"][1]["value1"] == "keep"

    async def test_non_200_returns_empty(self):
        self.exporter._api_url = self.api_url
        self.exporter._api_request_body = json.loads(json.dumps(self.base_body))
        page = MagicMock()
        page.request.post = AsyncMock(return_value=self._resp(status=500))
        assert await self.exporter._fetch_vouchers_via_api(
            page, "账簿A", "2026-01", "2026-06") == []

    async def test_request_exception_returns_empty(self):
        self.exporter._api_url = self.api_url
        self.exporter._api_request_body = json.loads(json.dumps(self.base_body))
        page = MagicMock()
        page.request.post = AsyncMock(side_effect=RuntimeError("网络错误"))
        assert await self.exporter._fetch_vouchers_via_api(
            page, "账簿A", "2026-01", "2026-06") == []

    async def test_data_not_dict_returns_falsy(self):
        """已知特性（缺陷记录）：data 非 dict 时隐式返回 None（非 []），
        调用方以真值判断故无害。此处固化当前行为。"""
        self.exporter._api_url = self.api_url
        self.exporter._api_request_body = json.loads(json.dumps(self.base_body))
        page = MagicMock()
        page.request.post = AsyncMock(return_value=self._resp(payload={"data": None}))
        result = await self.exporter._fetch_vouchers_via_api(
            page, "账簿A", "2026-01", "2026-06")
        assert result is None
        assert not result

    async def test_shallow_copy_mutates_captured_body(self):
        """已知特性（缺陷记录）：payload 只做浅拷贝，调用后会就地修改
        _api_request_body 的嵌套 dict（pageSize 变 "5000"、rangeperiod 被覆写），
        后续账簿复用被污染的请求体。此处固化当前行为以便回归发现。"""
        self.exporter._api_url = self.api_url
        self.exporter._api_request_body = json.loads(json.dumps(self.base_body))
        page = MagicMock()
        page.request.post = AsyncMock(return_value=self._resp())

        await self.exporter._fetch_vouchers_via_api(page, "账簿A", "2026-01", "2026-06")

        assert self.exporter._api_request_body["page"]["pageSize"] == "5000"
        assert self.exporter._api_request_body["condition"]["commonVOs"][0]["value1"] \
            == "2026-01,2026-06,0"


# ---------------------------------------------------------------------------
# export_voucher_list — 编排逻辑（浏览器依赖全部 mock）
# ---------------------------------------------------------------------------
class TestExportVoucherList:
    def _base_mocks(self, exporter):
        """装配默认成功的浏览器依赖 mock。"""
        exporter.setup = AsyncMock()
        exporter.login = AsyncMock(return_value=True)
        exporter.navigate_to_voucher_query = AsyncMock(return_value=True)
        exporter.teardown = AsyncMock()
        frame = MagicMock()
        page = MagicMock()
        exporter.get_voucher_frame = AsyncMock(return_value=(frame, page))
        exporter.select_account_book = AsyncMock(return_value=True)
        exporter.context = _fake_context()
        return frame, page

    async def test_setup_exception_returns_none_and_tears_down(self):
        exporter = _make_exporter()
        exporter.setup = AsyncMock(side_effect=RuntimeError("浏览器启动失败"))
        exporter.teardown = AsyncMock()
        assert await exporter.export_voucher_list() is None
        exporter.teardown.assert_awaited_once()

    async def test_login_failure_returns_none(self):
        exporter = _make_exporter()
        exporter.setup = AsyncMock()
        exporter.login = AsyncMock(return_value=False)
        exporter.teardown = AsyncMock()
        assert await exporter.export_voucher_list() is None
        exporter.teardown.assert_awaited_once()

    async def test_navigate_failure_returns_none(self):
        exporter = _make_exporter()
        exporter.setup = AsyncMock()
        exporter.login = AsyncMock(return_value=True)
        exporter.navigate_to_voucher_query = AsyncMock(return_value=False)
        exporter.teardown = AsyncMock()
        assert await exporter.export_voucher_list() is None
        exporter.teardown.assert_awaited_once()

    async def test_initial_frame_missing_returns_none(self):
        exporter = _make_exporter()
        exporter.setup = AsyncMock()
        exporter.login = AsyncMock(return_value=True)
        exporter.navigate_to_voucher_query = AsyncMock(return_value=True)
        exporter.get_voucher_frame = AsyncMock(return_value=(None, None))
        exporter.teardown = AsyncMock()
        exporter.context = _fake_context()
        assert await exporter.export_voucher_list() is None
        exporter.teardown.assert_awaited_once()

    async def test_in_loop_frame_loss_degrades_to_empty_sheet(
            self, tmp_path, monkeypatch):
        """循环内 frame 丢失不终止导出：该账簿记空列表，仍产出 Excel。"""
        exporter = _make_exporter()
        frame, page = self._base_mocks(exporter)
        exporter.get_voucher_frame = AsyncMock(side_effect=[
            (frame, page),      # 初次获取
            (None, None),       # 循环内重新获取失败
        ])

        path = await _run_success_export(monkeypatch, tmp_path, exporter)
        wb = load_workbook(path)
        assert wb.sheetnames == ["测试账簿A"]
        assert wb["测试账簿A"].max_row == 2  # 只有标题 + 列名
        exporter.select_account_book.assert_not_awaited()

    async def test_success_via_direct_api(self, tmp_path, monkeypatch):
        exporter = _make_exporter()
        frame, page = self._base_mocks(exporter)
        exporter._fetch_vouchers_via_api = AsyncMock(return_value=[{
            "period": "2026-01", "billCode": "记-1",
            "busidate": "2026-01-08 09:30:00",
            "debit_original": "100.00", "credit_original": "0.00",
            "bodydescription": "差旅费报销",
        }])

        path = await _run_success_export(monkeypatch, tmp_path, exporter)

        exporter._fetch_vouchers_via_api.assert_awaited_once_with(
            page, "测试账簿A", "2026-01", "2026-06")
        exporter.select_account_book.assert_awaited_once_with(frame, "测试账簿A", "A")

        wb = load_workbook(path)
        ws = wb["测试账簿A"]
        assert ws.cell(row=1, column=1).value == "测试账簿A 凭证列表"
        # 注意：记录缺 凭证摘要 → 写 "" → openpyxl 回读为 None
        row3 = [ws.cell(row=3, column=c).value for c in range(1, 9)]
        assert row3 == ["2026-01", "记-1", "2026-01-08", "100.00", "0.00",
                        "差旅费报销", None, "测试账簿A"]

    async def test_success_via_passive_listener_fallback(
            self, tmp_path, monkeypatch):
        """API 直连为空时回退 UI 搜索 + 被动监听捕获的数据。"""
        exporter = _make_exporter()
        frame, page = self._base_mocks(exporter)
        exporter._fetch_vouchers_via_api = AsyncMock(return_value=[])

        # _setup_api_interceptor 是同步方法（导出流程第 89 行无 await 调用），
        # 这里用同步假实现注入被动监听捕获的数据。
        def fake_interceptor(ps, pe):
            exporter._api_response_data = [
                {"period": "2026-02", "billCode": "记-2",
                 "busidate": "2026-02-11", "debit_original": "50.00",
                 "credit_original": "0.00", "bodydescription": "办公费"},
            ]
        exporter._setup_api_interceptor = fake_interceptor
        exporter._search_via_ui = AsyncMock()
        exporter._read_table_data_with_scroll = AsyncMock()

        path = await _run_success_export(monkeypatch, tmp_path, exporter)

        exporter._search_via_ui.assert_awaited_once()
        exporter._read_table_data_with_scroll.assert_not_awaited()
        assert exporter._api_response_data == []  # 用完后重置

        wb = load_workbook(path)
        ws = wb["测试账簿A"]
        assert ws.cell(row=3, column=2).value == "记-2"
        assert ws.cell(row=3, column=1).value == "2026-02"

    async def test_success_via_dom_fallback(self, tmp_path, monkeypatch):
        """API 与被动监听都为空时回退 DOM 滚动读取（返回已解析的凭证记录）。"""
        exporter = _make_exporter()
        frame, page = self._base_mocks(exporter)
        exporter._fetch_vouchers_via_api = AsyncMock(return_value=[])
        exporter._search_via_ui = AsyncMock()
        # _read_table_data_with_scroll 的契约是返回解析后的记录（list[dict]，
        # 见其签名与末尾 _parse_rows_to_records 调用）
        exporter._read_table_data_with_scroll = AsyncMock(return_value=[
            {"期间": "2026-03", "凭证号": "记-3", "凭证日期": "2026-03-05",
             "借方金额": "", "贷方金额": "", "分录摘要": "业务招待",
             "凭证摘要": "业务招待", "账簿": ""},
        ])

        path = await _run_success_export(monkeypatch, tmp_path, exporter)

        exporter._read_table_data_with_scroll.assert_awaited_once()
        wb = load_workbook(path)
        ws = wb["测试账簿A"]
        assert ws.cell(row=3, column=2).value == "记-3"
        assert ws.cell(row=3, column=6).value == "业务招待"

    async def test_default_period_end_is_current_month(self, tmp_path, monkeypatch):
        """DATE_END 缺省时期间上限取当天所在月。"""
        exporter = _make_exporter()
        frame, page = self._base_mocks(exporter)
        exporter._fetch_vouchers_via_api = AsyncMock(return_value=[])
        exporter._search_via_ui = AsyncMock()
        exporter._read_table_data_with_scroll = AsyncMock(return_value=[])

        monkeypatch.delenv("DATE_START", raising=False)
        monkeypatch.delenv("DATE_END", raising=False)
        monkeypatch.setattr(bev, "BOOKS", [("测试账簿A", "A")])
        monkeypatch.setattr(bev, "DOWNLOAD_DIR", tmp_path)
        fake_asyncio = MagicMock()
        fake_asyncio.sleep = AsyncMock()
        monkeypatch.setattr(bev, "asyncio", fake_asyncio)

        from datetime import datetime
        await exporter.export_voucher_list()

        exporter._fetch_vouchers_via_api.assert_awaited_once_with(
            page, "测试账簿A", "2026-01", datetime.now().strftime("%Y-%m"))


# ---------------------------------------------------------------------------
# main — CLI 入口（stage 执行 mock 掉）
# ---------------------------------------------------------------------------
class TestMain:
    def _patch_cls(self, monkeypatch, export_result):
        mock_cls = MagicMock()
        inst = mock_cls.return_value
        inst.export_voucher_list = AsyncMock(return_value=export_result)
        monkeypatch.setattr(bev, "BIPVoucherExporter", mock_cls)
        return mock_cls, inst

    def test_main_default_headless_false(self, monkeypatch):
        mock_cls, inst = self._patch_cls(monkeypatch, Path("out.xlsx"))
        monkeypatch.setattr(sys, "argv", ["bip_export_vouchers.py"])
        asyncio.run(bev.main())
        mock_cls.assert_called_once_with(headless=False)
        inst.export_voucher_list.assert_awaited_once()

    def test_main_headless_flag(self, monkeypatch):
        mock_cls, _ = self._patch_cls(monkeypatch, Path("out.xlsx"))
        monkeypatch.setattr(sys, "argv", ["bip_export_vouchers.py", "--headless"])
        asyncio.run(bev.main())
        mock_cls.assert_called_once_with(headless=True)

    def test_main_failure_exits_1(self, monkeypatch):
        mock_cls, _ = self._patch_cls(monkeypatch, None)
        monkeypatch.setattr(sys, "argv", ["bip_export_vouchers.py"])
        with pytest.raises(SystemExit) as exc_info:
            asyncio.run(bev.main())
        assert exc_info.value.code == 1
