"""ApplicationExporter 模块测试"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from application_exporter import ApplicationExporter


def _make_exporter():
    """创建 ApplicationExporter 实例（mock browser_manager）"""
    bm = MagicMock()
    bm.get_page = AsyncMock(return_value=MagicMock())
    return ApplicationExporter(bm)


class TestGetApplicationType:
    """测试 _get_application_type 静态方法"""

    def test_reception(self):
        assert ApplicationExporter._get_application_type("业务招待报销单") == "reception"

    def test_travel(self):
        assert ApplicationExporter._get_application_type("差旅报销单") == "travel"

    def test_business_trip(self):
        assert ApplicationExporter._get_application_type("出差申请单") == "travel"

    def test_unknown(self):
        assert ApplicationExporter._get_application_type("合同付款单") == ""

    def test_empty(self):
        assert ApplicationExporter._get_application_type("") == ""

    def test_none(self):
        assert ApplicationExporter._get_application_type(None) == ""


class TestExtractUrlFromOnclick:
    """测试 _extract_url_from_onclick 静态方法"""

    def test_href_absolute(self):
        result = ApplicationExporter._extract_url_from_onclick("",
            "http://fssc.example.com/page/apply")
        assert result == "http://fssc.example.com/page/apply"

    def test_href_relative(self):
        result = ApplicationExporter._extract_url_from_onclick("", "/page/apply")
        assert result == "/page/apply"

    def test_window_open(self):
        result = ApplicationExporter._extract_url_from_onclick(
            "window.open('/page/apply?id=123')", "")
        assert result == "/page/apply?id=123"

    def test_location_href(self):
        result = ApplicationExporter._extract_url_from_onclick(
            "location.href='/page/apply'", "")
        assert result == "/page/apply"

    def test_empty(self):
        assert ApplicationExporter._extract_url_from_onclick("", "") == ""


class TestNormalizeUrl:
    """测试 _normalize_url 静态方法"""

    def test_already_absolute(self):
        result = ApplicationExporter._normalize_url("http://fssc.test.com/page")
        assert result == "http://fssc.test.com/page"

    def test_relative_with_slash(self):
        # FSSC_BASE_URL 默认为空，需 mock 设置
        import application_exporter as _ae
        orig = _ae.FSSC_BASE_URL
        _ae.FSSC_BASE_URL = "http://fssc.test.com"
        try:
            result = ApplicationExporter._normalize_url("/page/apply")
            assert "fssc" in result
            assert result.endswith("/page/apply")
        finally:
            _ae.FSSC_BASE_URL = orig

    def test_relative_path(self):
        import application_exporter as _ae
        orig = _ae.FSSC_BASE_URL
        _ae.FSSC_BASE_URL = "http://fssc.test.com"
        try:
            result = ApplicationExporter._normalize_url("page/apply")
            assert "fssc" in result
            assert result.endswith("page/apply")
        finally:
            _ae.FSSC_BASE_URL = orig

    def test_empty(self):
        from config import FSSC_BASE_URL
        assert ApplicationExporter._normalize_url("") == f"{FSSC_BASE_URL}/"


class TestExtractApplyIdFromUrl:
    """测试 _extract_apply_id_from_url 静态方法"""

    def test_query_param(self):
        id_ = ApplicationExporter._extract_apply_id_from_url(
            "http://fssc/page/apply?id=12345")
        assert id_ == "12345"

    def test_path_segment(self):
        id_ = ApplicationExporter._extract_apply_id_from_url(
            "http://fssc/page/te_entertain_apply.html?id=67890")
        assert id_ == "67890"

    def test_no_id(self):
        id_ = ApplicationExporter._extract_apply_id_from_url(
            "http://fssc/page/list")
        assert id_ == ""

    def test_empty_url(self):
        assert ApplicationExporter._extract_apply_id_from_url("") == ""


class TestExportApplicationForms:
    """测试 export_application_forms 方法"""

    @pytest.mark.asyncio
    async def test_no_application_type(self):
        """业务来源无对应申请单类型时返回空列表"""
        exporter = _make_exporter()
        mock_frame = MagicMock()

        result = await exporter.export_application_forms(
            mock_frame, "DOC001", "合同付款单", "/tmp/test_export",
        )
        assert result == []

    @pytest.mark.asyncio
    async def test_reception_application(self):
        """业务招待报销单应导出招待申请单"""
        exporter = _make_exporter()
        mock_frame = MagicMock()
        exporter._find_application_links = AsyncMock(return_value=[])
        exporter._export_application_via_url = AsyncMock(return_value={
            "is_success": True, "apply_pdf_path": "/tmp/test.pdf",
            "approval_pdf_path": "", "application_type": "reception",
        })

        result = await exporter.export_application_forms(
            mock_frame, "DOC001", "业务招待报销单", "/tmp/test_export",
        )
        assert len(result) == 1
        assert result[0]["is_success"]

    @pytest.mark.asyncio
    async def test_travel_application(self):
        """差旅报销单应导出差申请单"""
        exporter = _make_exporter()
        mock_frame = MagicMock()
        exporter._find_application_links = AsyncMock(return_value=[])
        exporter._export_application_via_url = AsyncMock(return_value={
            "is_success": True, "apply_pdf_path": "/tmp/travel.pdf",
            "approval_pdf_path": "", "application_type": "travel",
        })

        result = await exporter.export_application_forms(
            mock_frame, "DOC002", "差旅报销单", "/tmp/test_export",
        )
        assert len(result) == 1
        assert result[0]["is_success"]

    @pytest.mark.asyncio
    async def test_with_application_links(self):
        """从详情页找到链接时通过链接导出"""
        exporter = _make_exporter()
        mock_frame = MagicMock()
        exporter._find_application_links = AsyncMock(return_value=[
            {"text": "招待申请单", "onclick": "", "href": "/page/apply?id=123"},
        ])
        exporter._export_application_from_link = AsyncMock(return_value={
            "is_success": True, "apply_pdf_path": "/tmp/link.pdf",
            "approval_pdf_path": "", "application_type": "reception",
        })

        result = await exporter.export_application_forms(
            mock_frame, "DOC003", "业务招待报销单", "/tmp/test_export",
        )
        assert len(result) == 1


class TestFindApplicationLinks:
    """测试 _find_application_links 方法"""

    @pytest.mark.asyncio
    async def test_finds_reception_links(self):
        exporter = _make_exporter()
        mock_frame = MagicMock()
        mock_locator = MagicMock()
        mock_locator.count = AsyncMock(return_value=1)
        mock_element = MagicMock()
        mock_element.is_visible = AsyncMock(return_value=True)
        mock_element.inner_text = AsyncMock(return_value="业务招待申请")
        mock_element.get_attribute = AsyncMock(return_value="")
        mock_locator.nth = MagicMock(return_value=mock_element)
        mock_frame.locator = MagicMock(return_value=mock_locator)

        links = await exporter._find_application_links(mock_frame, "reception")
        assert len(links) > 0

    @pytest.mark.asyncio
    async def test_finds_travel_links(self):
        exporter = _make_exporter()
        mock_frame = MagicMock()
        mock_locator = MagicMock()
        mock_locator.count = AsyncMock(return_value=1)
        mock_element = MagicMock()
        mock_element.is_visible = AsyncMock(return_value=True)
        mock_element.inner_text = AsyncMock(return_value="出差申请")
        mock_element.get_attribute = AsyncMock(return_value="")
        mock_locator.nth = MagicMock(return_value=mock_element)
        mock_frame.locator = MagicMock(return_value=mock_locator)

        links = await exporter._find_application_links(mock_frame, "travel")
        assert len(links) > 0


class TestExtractUrlFromOnclickEdge:
    """测试 URL 提取的边界情况"""

    def test_view_apply_onclick(self):
        result = ApplicationExporter._extract_url_from_onclick(
            "viewApply('te_entertain_apply', '12345')", "")
        assert result == "12345"

    def test_http_url_in_onclick(self):
        result = ApplicationExporter._extract_url_from_onclick(
            "'http://fssc.example.com/page/apply?id=1'", "")
        assert result == "http://fssc.example.com/page/apply?id=1"

    def test_partial_url_in_onclick(self):
        result = ApplicationExporter._extract_url_from_onclick(
            "'/page/te_entertain_apply.html?id=123'", "")
        assert result == "/page/te_entertain_apply.html?id=123"