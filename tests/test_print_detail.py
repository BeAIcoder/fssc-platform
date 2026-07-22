"""DetailPageHandler 测试 - 验证付款池会计详情页操作的核心逻辑。

重点验证 _find_detail_frame 方法正确排除列表页 iframe（fin_index），
避免误匹配列表页为详情页导致附件下载和申请单导出失败。
"""

import sys
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# conftest.py 会预先 mock attachment_manager 模块（MagicMock），但不影响 print_detail。
# 需要临时 mock print_detail 的依赖（playwright/browser_manager/config/logger/selectors），
# 导入真实模块后恢复原始状态，避免污染其他测试模块。
_mock_targets = ("playwright", "playwright.async_api", "browser_manager",
                 "config", "logger", "selectors")
_saved = {}
for _mod in _mock_targets:
    _saved[_mod] = sys.modules.pop(_mod, None)

# 注入临时 mock 依赖
_pw = MagicMock()
_pw_api = MagicMock()
_pw.async_api = _pw_api
_pw_api.Page = type("Page", (), {})
_pw_api.Frame = type("Frame", (), {})
sys.modules["playwright"] = _pw
sys.modules["playwright.async_api"] = _pw_api
for _mod in ("browser_manager", "config", "logger", "selectors"):
    sys.modules[_mod] = MagicMock()

# 提供真实标量值，避免拼接出 MagicMock 对象
sys.modules["config"].FSSC_BASE_URL = "http://fssc.REDACTED_DOMAIN.com"
# 提供真实 SELECTORS 字典，结构与 selectors.py 一致
sys.modules["selectors"].SELECTORS = {
    "COMMON": {"iframe": ["iframe"], "body": ["body"]},
    "DIALOG": {"detail_close": [".layui-layer-close"]},
}

# 导入真实模块
from print_detail import DetailPageHandler  # noqa: E402

# 恢复原始模块状态，避免污染其他测试
for _mod in _mock_targets:
    if _saved[_mod] is None:
        sys.modules.pop(_mod, None)
    else:
        sys.modules[_mod] = _saved[_mod]


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def _make_mock_frame(url: str, content: str):
    """创建模拟 Frame 对象，带指定 URL 和内容。"""
    frame = AsyncMock()
    frame.url = url
    frame.content = AsyncMock(return_value=content)
    return frame


def _make_mock_iframe_element(frame):
    """创建模拟 iframe 元素，content_frame() 返回指定 Frame。"""
    element = AsyncMock()
    element.content_frame = AsyncMock(return_value=frame)
    return element


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def handler():
    """创建 DetailPageHandler 实例，带模拟的 BrowserManager。"""
    bm = MagicMock()
    handler = DetailPageHandler(bm)
    return handler


@pytest.fixture
def mock_page():
    """创建模拟 Page 对象。"""
    page = AsyncMock()
    return page


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


class TestFindDetailFrame:
    """测试 DetailPageHandler._find_detail_frame() 方法。"""

    @pytest.mark.asyncio
    async def test_excludes_list_iframe_matches_detail(self, handler, mock_page):
        """列表页 iframe（fin_index）含单据编号但不应被匹配为详情页。"""
        document_no = "90000TE0226052000001"

        # 列表页 iframe：URL 含 fin_index，内容含单据编号（表格数据）
        list_frame = _make_mock_frame(
            "http://fssc.REDACTED_DOMAIN.com/ce/payment/fin_index",
            f"<html>...{document_no}...</html>",
        )
        # 详情页 iframe：URL 含 view，内容含单据编号
        detail_frame = _make_mock_frame(
            "http://fssc.REDACTED_DOMAIN.com/te/travel/view/16019",
            f"<html>...{document_no}...</html>",
        )

        mock_page.query_selector_all = AsyncMock(
            return_value=[
                _make_mock_iframe_element(list_frame),
                _make_mock_iframe_element(detail_frame),
            ]
        )
        handler._bm.get_page = AsyncMock(return_value=mock_page)

        with patch("print_detail.asyncio.sleep", new=AsyncMock()):
            result = await handler._find_detail_frame(document_no)

        # 应返回详情页 iframe，而非列表页
        assert result is not None
        assert "fin_index" not in result.url
        assert "view" in result.url

    @pytest.mark.asyncio
    async def test_returns_none_when_only_list_iframe(self, handler, mock_page):
        """只有列表页 iframe 时应返回 None（不误匹配）。"""
        document_no = "90000TE0226052000001"

        list_frame = _make_mock_frame(
            "http://fssc.REDACTED_DOMAIN.com/ce/payment/fin_index",
            f"<html>...{document_no}...</html>",
        )

        mock_page.query_selector_all = AsyncMock(
            return_value=[_make_mock_iframe_element(list_frame)]
        )
        handler._bm.get_page = AsyncMock(return_value=mock_page)

        with patch("print_detail.asyncio.sleep", new=AsyncMock()):
            result = await handler._find_detail_frame(document_no)

        assert result is None

    @pytest.mark.asyncio
    async def test_finds_detail_frame_without_fin_index(self, handler, mock_page):
        """详情页 iframe（URL 不含 fin_index）应被正确匹配。"""
        document_no = "90000TE0226052000001"

        detail_frame = _make_mock_frame(
            "http://fssc.REDACTED_DOMAIN.com/te/travel/view/16019",
            f"<html>...{document_no}...</html>",
        )

        mock_page.query_selector_all = AsyncMock(
            return_value=[_make_mock_iframe_element(detail_frame)]
        )
        handler._bm.get_page = AsyncMock(return_value=mock_page)

        with patch("print_detail.asyncio.sleep", new=AsyncMock()):
            result = await handler._find_detail_frame(document_no)

        assert result is not None
        assert result is detail_frame

    @pytest.mark.asyncio
    async def test_retries_until_detail_frame_appears(self, handler, mock_page):
        """详情页延迟加载时应重试直到找到。"""
        document_no = "90000TE0226052000001"
        detail_frame = _make_mock_frame(
            "http://fssc.REDACTED_DOMAIN.com/te/travel/view/16019",
            f"<html>...{document_no}...</html>",
        )

        # 第一次调用：无 iframe（详情页尚未加载）
        # 第二次调用：详情页 iframe 出现
        mock_page.query_selector_all = AsyncMock(
            side_effect=[
                [],
                [_make_mock_iframe_element(detail_frame)],
            ]
        )
        handler._bm.get_page = AsyncMock(return_value=mock_page)

        with patch("print_detail.asyncio.sleep", new=AsyncMock()):
            result = await handler._find_detail_frame(document_no)

        assert result is not None
        assert result is detail_frame

    @pytest.mark.asyncio
    async def test_returns_none_for_empty_document_no(self, handler, mock_page):
        """空单据编号应直接返回 None。"""
        handler._bm.get_page = AsyncMock(return_value=mock_page)

        result = await handler._find_detail_frame("")

        assert result is None
        mock_page.query_selector_all.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_iframe_without_content_frame(self, handler, mock_page):
        """content_frame() 返回 None 的 iframe 应被跳过。"""
        document_no = "90000TE0226052000001"

        # 第一个 iframe: content_frame 返回 None
        empty_element = AsyncMock()
        empty_element.content_frame = AsyncMock(return_value=None)

        # 第二个 iframe: 正常的详情页
        detail_frame = _make_mock_frame(
            "http://fssc.REDACTED_DOMAIN.com/te/travel/view/16019",
            f"<html>...{document_no}...</html>",
        )

        mock_page.query_selector_all = AsyncMock(
            return_value=[
                empty_element,
                _make_mock_iframe_element(detail_frame),
            ]
        )
        handler._bm.get_page = AsyncMock(return_value=mock_page)

        with patch("print_detail.asyncio.sleep", new=AsyncMock()):
            result = await handler._find_detail_frame(document_no)

        assert result is not None
        assert result is detail_frame
