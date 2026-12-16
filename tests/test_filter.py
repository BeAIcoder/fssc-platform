"""DataFilter 集成测试 - 验证筛选模块的核心逻辑。

使用 AsyncMock 模拟 Playwright Page 和 BrowserManager 对象，
验证 DataFilter 的筛选方法是否正确调用了 Playwright API。
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from filter import DataFilter
from ui_selectors import SELECTORS


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_mock_locator(**overrides):
    """创建模拟的 Playwright Locator 对象。"""
    locator = AsyncMock()
    locator.first = locator
    locator.is_visible = AsyncMock(return_value=True)
    locator.inner_text = AsyncMock(return_value="共 100 条")
    locator.click = AsyncMock()
    locator.fill = AsyncMock()
    locator.select_option = AsyncMock()
    locator.count = AsyncMock(return_value=1)
    locator.nth = MagicMock(return_value=locator)
    locator.input_value = AsyncMock(return_value="")
    locator.get_attribute = AsyncMock(return_value=None)
    for key, val in overrides.items():
        setattr(locator, key, val)
    return locator


@pytest.fixture
def mock_page():
    """创建模拟的 Playwright Page 对象。"""
    page = AsyncMock()
    page.url = "http://fssc.example.com/payment"
    page.title = AsyncMock(return_value="付款池会计")

    mock_locator = _make_mock_locator()

    page.locator = MagicMock(return_value=mock_locator)
    page.click = AsyncMock()
    page.fill = AsyncMock()
    page.goto = AsyncMock()
    page.evaluate = AsyncMock(return_value={})
    page.wait_for_selector = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.frame = MagicMock(return_value=None)
    page.screenshot = AsyncMock()

    return page


@pytest.fixture
def mock_bm(mock_page):
    """创建模拟的 BrowserManager。"""
    bm = MagicMock()
    bm.get_page = AsyncMock(return_value=mock_page)
    bm.take_screenshot = AsyncMock()
    bm.context = MagicMock()
    return bm


@pytest.fixture
def data_filter(mock_bm):
    """创建 DataFilter 实例。"""
    return DataFilter(mock_bm)


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


class TestDataFilterSetDateRange:
    """测试 DataFilter.set_date_range() 方法。"""

    @pytest.mark.asyncio
    async def test_apply_all_filters_sets_date_range(self, data_filter, mock_page):
        """验证设置日期范围。"""
        # 模拟 _get_iframe_content 返回 mock_page
        with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe, \
             patch.object(data_filter, "set_date_range", new_callable=AsyncMock) as mock_date, \
             patch.object(data_filter, "set_business_source", new_callable=AsyncMock) as mock_source, \
             patch.object(data_filter, "apply_filter", new_callable=AsyncMock) as mock_apply:

            mock_iframe.return_value = mock_page
            mock_date.return_value = True
            mock_source.return_value = True
            mock_apply.return_value = True

            result = await data_filter.apply_all_filters(
                date_start="2026-01-01",
                date_end="2026-06-30",
            )

        assert result is True
        mock_date.assert_awaited_once_with("2026-01-01", "2026-06-30")

    @pytest.mark.asyncio
    async def test_set_date_range_fills_inputs(self, data_filter, mock_page):
        """验证日期范围填写正确调用 fill。"""
        mock_page.locator().is_visible = AsyncMock(return_value=True)

        with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
            mock_iframe.return_value = mock_page

            result = await data_filter.set_date_range("2026-01-01", "2026-06-30")

        assert result is True
        # fill 被调用了至少 2 次（起始日期 + 结束日期）
        assert mock_page.locator().fill.call_count >= 2

    @pytest.mark.asyncio
    async def test_set_date_range_no_end_date(self, data_filter, mock_page):
        """验证截止日期为空时仍然成功设置。"""
        mock_page.locator().is_visible = AsyncMock(return_value=True)

        with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
            mock_iframe.return_value = mock_page

            result = await data_filter.set_date_range("2026-01-01", "")

        assert result is True

    @pytest.mark.asyncio
    async def test_set_date_range_fails_when_inputs_not_visible(self, data_filter, mock_page):
        """验证日期输入框不可见时设置失败。"""
        mock_page.locator().is_visible = AsyncMock(return_value=False)

        with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
            mock_iframe.return_value = mock_page

            result = await data_filter.set_date_range("2026-01-01", "2026-06-30")

        assert result is False


class TestDataFilterResetFilter:
    """测试 DataFilter.reset_filter() 方法。"""

    @pytest.mark.asyncio
    async def test_reset_filter_clicks_reset(self, data_filter, mock_page):
        """验证重置按钮被点击。"""
        with patch("filter.safe_click", new_callable=AsyncMock) as mock_safe_click:
            mock_safe_click.return_value = True

            with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
                mock_iframe.return_value = mock_page

                result = await data_filter.reset_filter()

        assert result is True
        mock_safe_click.assert_awaited()
        # 验证使用的是重置按钮选择器
        first_call_selector = mock_safe_click.call_args[0][1]
        assert first_call_selector in SELECTORS["FILTER"]["reset_button"]

    @pytest.mark.asyncio
    async def test_reset_filter_fails_no_button(self, data_filter, mock_page):
        """验证重置按钮不存在时返回 False。"""
        with patch("filter.safe_click", new_callable=AsyncMock) as mock_safe_click:
            mock_safe_click.return_value = False

            with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
                mock_iframe.return_value = mock_page

                result = await data_filter.reset_filter()

        assert result is False


class TestDataFilterSetBusinessSource:
    """测试 DataFilter.set_business_source() 方法。"""

    @pytest.mark.asyncio
    async def test_set_business_source_selects_option(self, data_filter, mock_page):
        """验证业务来源下拉框选择。"""
        mock_page.locator().is_visible = AsyncMock(return_value=True)

        with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
            mock_iframe.return_value = mock_page

            result = await data_filter.set_business_source("差旅报销单")

        assert result is True
        mock_page.locator().select_option.assert_awaited()

    @pytest.mark.asyncio
    async def test_set_business_source_fails_not_visible(self, data_filter, mock_page):
        """验证下拉框不可见时返回 False。"""
        mock_page.locator().is_visible = AsyncMock(return_value=False)

        with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
            mock_iframe.return_value = mock_page

            result = await data_filter.set_business_source("差旅报销单")

        assert result is False


class TestDataFilterApplyFilter:
    """测试 DataFilter.apply_filter() 方法。"""

    @pytest.mark.asyncio
    async def test_apply_filter_clicks_query(self, data_filter, mock_page):
        """验证查询按钮被点击。"""
        with patch("filter.safe_click", new_callable=AsyncMock) as mock_safe_click, \
             patch.object(data_filter, "get_total_count", new_callable=AsyncMock) as mock_count:

            mock_safe_click.return_value = True
            mock_count.return_value = 50

            with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
                mock_iframe.return_value = mock_page

                result = await data_filter.apply_filter()

        assert result is True
        mock_safe_click.assert_awaited()

    @pytest.mark.asyncio
    async def test_apply_filter_fails_no_button(self, data_filter, mock_page):
        """验证查询按钮不存在时返回 False。"""
        with patch("filter.safe_click", new_callable=AsyncMock) as mock_safe_click:
            mock_safe_click.return_value = False

            with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
                mock_iframe.return_value = mock_page

                result = await data_filter.apply_filter()

        assert result is False


class TestDataFilterGetTotalCount:
    """测试 DataFilter.get_total_count() 方法。"""

    @pytest.mark.asyncio
    async def test_get_total_count_parses_number(self, data_filter, mock_page):
        """验证从分页信息中解析总记录数。"""
        mock_page.locator().is_visible = AsyncMock(return_value=True)
        mock_page.locator().inner_text = AsyncMock(return_value="共 123 条")

        with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
            mock_iframe.return_value = mock_page

            result = await data_filter.get_total_count()

        assert result == 123

    @pytest.mark.asyncio
    async def test_get_total_count_parses_body_text_fallback(
            self, data_filter, mock_page):
        """分页选择器隐藏时，正文「共 N 条」仍可解析。"""
        mock_page.locator().is_visible = AsyncMock(return_value=False)
        mock_page.locator().count = AsyncMock(return_value=0)
        mock_page.locator().inner_text = AsyncMock(return_value="共 65 条")

        with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
            mock_iframe.return_value = mock_page

            result = await data_filter.get_total_count()

        assert result == 65

    @pytest.mark.asyncio
    async def test_get_total_count_returns_zero_on_failure(self, data_filter, mock_page):
        """验证分页信息和表格行数均无法获取时返回 0。"""
        mock_page.locator().is_visible = AsyncMock(return_value=False)
        mock_page.locator().count = AsyncMock(return_value=0)
        # 正文也不含「共 N 条」分页文本
        mock_page.locator().inner_text = AsyncMock(return_value="无分页信息")

        with patch.object(data_filter, "_get_iframe_content", new_callable=AsyncMock) as mock_iframe:
            mock_iframe.return_value = mock_page

            result = await data_filter.get_total_count()

        assert result == 0
