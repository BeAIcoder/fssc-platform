"""DataExtractor 集成测试 - 验证数据提取模块的核心逻辑。

使用 AsyncMock 模拟 Playwright Page 对象，验证 DataExtractor 的方法
是否正确调用了 Playwright API 并按预期逻辑执行。
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from data_extractor import DataExtractor, COLUMN_MAPPING
from selectors import SELECTORS


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_mock_locator(**overrides):
    """创建模拟的 Playwright Locator 对象，支持链式调用。"""
    locator = AsyncMock()
    locator.first = locator
    locator.is_visible = AsyncMock(return_value=True)
    locator.inner_text = AsyncMock(return_value="测试文本")
    locator.input_value = AsyncMock(return_value="")
    locator.click = AsyncMock()
    locator.dblclick = AsyncMock()
    locator.fill = AsyncMock()
    locator.count = AsyncMock(return_value=1)
    locator.nth = MagicMock(return_value=locator)
    locator.wait_for = AsyncMock()
    locator.get_attribute = AsyncMock(return_value=None)
    locator.type = AsyncMock()
    for key, val in overrides.items():
        setattr(locator, key, val)
    return locator


@pytest.fixture
def mock_page():
    """创建模拟的 Playwright Page 对象。"""
    page = AsyncMock()
    page.url = "http://portal.REDACTED_DOMAIN.com:8080/signup/login"
    page.title = AsyncMock(return_value="登录页面")

    mock_locator = _make_mock_locator()

    page.locator = MagicMock(return_value=mock_locator)
    page.click = AsyncMock()
    page.fill = AsyncMock()
    page.goto = AsyncMock()
    page.keyboard = MagicMock()
    page.keyboard.press = AsyncMock()
    page.evaluate = AsyncMock(return_value={})
    page.wait_for_selector = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.screenshot = AsyncMock()
    page.request = AsyncMock()
    page.request.get = AsyncMock()
    page.request.post = AsyncMock()

    return page


@pytest.fixture
def mock_bm(mock_page):
    """创建模拟的 BrowserManager。"""
    bm = MagicMock()
    bm.get_page = AsyncMock(return_value=mock_page)
    bm.new_page = AsyncMock(return_value=mock_page)
    bm.take_screenshot = AsyncMock()
    bm.context = MagicMock()
    bm.context.new_page = AsyncMock(return_value=mock_page)
    bm.page_operation = MagicMock()
    bm.page_operation.return_value.__aenter__ = AsyncMock(return_value=None)
    bm.page_operation.return_value.__aexit__ = AsyncMock(return_value=None)
    return bm


@pytest.fixture
def extractor(mock_bm):
    """创建 DataExtractor 实例。"""
    return DataExtractor(mock_bm)


# ---------------------------------------------------------------------------
# 测试用例 - _get_table_headers
# ---------------------------------------------------------------------------


class TestDataExtractorGetTableHeaders:
    """测试 DataExtractor._get_table_headers() 方法。"""

    @pytest.mark.asyncio
    async def test_get_table_headers_returns_texts(self, extractor, mock_page):
        """验证从表头获取列名文本列表。"""
        # 模拟第一个选择器命中，返回3列表头
        header_texts = ["序号", "单据编号", "公司代码"]
        headers_locator = AsyncMock()
        headers_locator.count = AsyncMock(return_value=3)

        def make_nth(text):
            loc = AsyncMock()
            loc.inner_text = AsyncMock(return_value=text)
            return loc

        headers_locator.nth = MagicMock(side_effect=[make_nth(t) for t in header_texts])

        mock_page.locator = MagicMock(return_value=headers_locator)

        result = await extractor._get_table_headers(mock_page)

        assert result == header_texts
        assert len(result) == 3

    @pytest.mark.asyncio
    async def test_get_table_headers_returns_empty_on_failure(self, extractor, mock_page):
        """验证所有选择器均未命中时返回空列表。"""
        # 模拟所有选择器返回 count=0
        empty_locator = AsyncMock()
        empty_locator.count = AsyncMock(return_value=0)
        mock_page.locator = MagicMock(return_value=empty_locator)

        result = await extractor._get_table_headers(mock_page)

        assert result == []


# ---------------------------------------------------------------------------
# 测试用例 - _map_header_to_field
# ---------------------------------------------------------------------------


class TestDataExtractorMapHeaderToField:
    """测试 DataExtractor._map_header_to_field() 方法。"""

    @pytest.mark.asyncio
    async def test_map_header_exact_match(self, extractor):
        """验证精确匹配 COLUMN_MAPPING 中的表头。"""
        result = await extractor._map_header_to_field("单据编号")
        assert result == "document_no"

    @pytest.mark.asyncio
    async def test_map_header_fuzzy_match(self, extractor):
        """验证模糊匹配（表头包含映射键）。"""
        # "付款对象名称" 是精确映射键，用前缀/后缀触发模糊匹配
        result = await extractor._map_header_to_field("付款对象名称(新)")
        assert result == "payment_object_name"

    @pytest.mark.asyncio
    async def test_map_header_unknown(self, extractor):
        """验证未匹配时返回清理后的表头文本。"""
        result = await extractor._map_header_to_field("自定义列")
        assert result == "自定义列"

    @pytest.mark.asyncio
    async def test_map_header_unknown_with_special_chars(self, extractor):
        """验证未匹配且含特殊字符时返回清理后的文本。"""
        result = await extractor._map_header_to_field("备注/说明")
        assert result == "备注_说明"


# ---------------------------------------------------------------------------
# 测试用例 - get_page_records
# ---------------------------------------------------------------------------


class TestDataExtractorGetPageRecords:
    """测试 DataExtractor.get_page_records() 方法。"""

    @pytest.mark.asyncio
    async def test_get_page_records_extracts_rows(self, extractor, mock_bm):
        """验证正确提取当前页记录。"""
        mock_page = AsyncMock()

        # 模拟 _get_iframe_content 返回 mock_page
        with patch.object(extractor, "_get_iframe_content", new_callable=AsyncMock, return_value=mock_page):
            # 模拟表头
            with patch.object(extractor, "_get_table_headers", new_callable=AsyncMock) as mock_headers:
                mock_headers.return_value = ["单据编号", "状态"]

                # 模拟数据行 locator
                rows_locator = AsyncMock()
                rows_locator.count = AsyncMock(return_value=2)
                mock_page.locator = MagicMock(return_value=rows_locator)

                # 模拟 _extract_row_data 返回记录
                with patch.object(extractor, "_extract_row_data", new_callable=AsyncMock) as mock_extract:
                    mock_extract.side_effect = [
                        {"document_no": "DOC-001", "status": "待处理"},
                        {"document_no": "DOC-002", "status": "已审批"},
                    ]
                    # 模拟 evaluate 返回空列表（bootstrap-table 原始数据）
                    mock_page.evaluate = AsyncMock(return_value=[])

                    result = await extractor.get_page_records()

        assert len(result) == 2
        assert result[0]["document_no"] == "DOC-001"
        assert result[1]["document_no"] == "DOC-002"

    @pytest.mark.asyncio
    async def test_get_page_records_returns_empty_when_no_rows(self, extractor, mock_bm):
        """验证无数据行时返回空列表。"""
        mock_page = AsyncMock()

        with patch.object(extractor, "_get_iframe_content", new_callable=AsyncMock, return_value=mock_page):
            with patch.object(extractor, "_get_table_headers", new_callable=AsyncMock) as mock_headers:
                mock_headers.return_value = ["单据编号", "状态"]

                # 模拟所有行选择器返回 count=0
                empty_locator = AsyncMock()
                empty_locator.count = AsyncMock(return_value=0)
                mock_page.locator = MagicMock(return_value=empty_locator)

                result = await extractor.get_page_records()

        assert result == []

    @pytest.mark.asyncio
    async def test_get_page_records_returns_empty_when_no_headers(self, extractor, mock_bm):
        """验证无表头时返回空列表。"""
        mock_page = AsyncMock()

        with patch.object(extractor, "_get_iframe_content", new_callable=AsyncMock, return_value=mock_page):
            with patch.object(extractor, "_get_table_headers", new_callable=AsyncMock) as mock_headers:
                mock_headers.return_value = []

                result = await extractor.get_page_records()

        assert result == []


# ---------------------------------------------------------------------------
# 测试用例 - get_record_by_index
# ---------------------------------------------------------------------------


class TestDataExtractorGetRecordByIndex:
    """测试 DataExtractor.get_record_by_index() 方法。"""

    @pytest.mark.asyncio
    async def test_get_record_by_index_valid(self, extractor):
        """验证按索引提取单条记录。"""
        mock_page = AsyncMock()

        with patch.object(extractor, "_get_iframe_content", new_callable=AsyncMock, return_value=mock_page):
            with patch.object(extractor, "_get_table_headers", new_callable=AsyncMock) as mock_headers:
                mock_headers.return_value = ["单据编号", "状态"]

                with patch.object(extractor, "_extract_row_data", new_callable=AsyncMock) as mock_extract:
                    mock_extract.return_value = {"document_no": "DOC-003", "status": "待处理"}

                    result = await extractor.get_record_by_index(2)

        assert result == {"document_no": "DOC-003", "status": "待处理"}
        mock_extract.assert_awaited_once_with(mock_page, 2, ["单据编号", "状态"])

    @pytest.mark.asyncio
    async def test_get_record_by_index_invalid(self, extractor):
        """验证无效索引返回空字典。"""
        mock_page = AsyncMock()

        with patch.object(extractor, "_get_iframe_content", new_callable=AsyncMock, return_value=mock_page):
            with patch.object(extractor, "_get_table_headers", new_callable=AsyncMock) as mock_headers:
                mock_headers.return_value = ["单据编号", "状态"]

                with patch.object(extractor, "_extract_row_data", new_callable=AsyncMock) as mock_extract:
                    mock_extract.return_value = {}

                    result = await extractor.get_record_by_index(999)

        assert result == {}
