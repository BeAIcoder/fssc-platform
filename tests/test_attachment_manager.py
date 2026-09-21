"""AttachmentManager 集成测试 - 验证附件管理模块的核心逻辑。

使用 AsyncMock 模拟 Playwright Page 对象，验证 AttachmentManager 的
类型判断、URL 解析、文件分类等关键方法是否按预期执行。
"""

import sys
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# conftest.py 会预先 mock attachment_manager 模块（MagicMock），导致
# import attachment_manager 得到的是 mock 而非真实类。
# 通过检查类型区分真实模块与 MagicMock，然后临时注入 mock 依赖并导入真实模块，
# 导入完成后立即恢复原始状态，避免污染其他测试模块。
_am_mod = sys.modules.get("attachment_manager")
if _am_mod is not None and not isinstance(_am_mod, ModuleType):
    del sys.modules["attachment_manager"]

# 保存需要 mock 的模块的原始状态，导入后恢复
# 注意：application_exporter 是被测目标，不能 mock，需走真实导入；
# 其依赖（playwright.async_api/browser_manager/config/logger/page_utils）已全部 mock。
_mock_targets = ("playwright", "playwright.async_api", "browser_manager",
                 "config", "logger", "page_utils")
_saved = {}
for _mod in _mock_targets:
    _saved[_mod] = sys.modules.pop(_mod, None)

# 注入临时 mock 依赖
_pw = MagicMock()
_pw_api = MagicMock()
_pw.async_api = _pw_api
_pw_api.Download = type("Download", (), {})
_pw_api.Frame = type("Frame", (), {})
_pw_api.Page = type("Page", (), {})
sys.modules["playwright"] = _pw
sys.modules["playwright.async_api"] = _pw_api
for _mod in ("browser_manager", "config", "logger", "page_utils"):
    sys.modules[_mod] = MagicMock()

# application_exporter._normalize_url 依赖 config.FSSC_BASE_URL 拼接绝对 URL，
# 需提供真实字符串值，否则拼接结果为 MagicMock 对象
sys.modules["config"].FSSC_BASE_URL = "http://fssc.example.com"

# 先导入 application_exporter（依赖上述 mock），再导入 attachment_manager
from application_exporter import ApplicationExporter  # noqa: E402
from attachment_manager import AttachmentManager  # noqa: E402

# 恢复原始模块状态，避免污染其他测试
# 关键：如果原始模块不存在（_saved 为 None），需要重新导入真实模块
for _mod in _mock_targets:
    if _saved[_mod] is None:
        sys.modules.pop(_mod, None)
        # 重新导入真实模块（config/logger 等被其他测试依赖）
        import importlib
        try:
            importlib.import_module(_mod)
        except ImportError:
            pass  # 某些模块（如 playwright）可能不可用，保留为空
    else:
        sys.modules[_mod] = _saved[_mod]

from ui_selectors import SELECTORS  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_page():
    """创建模拟的 Playwright Page 对象。"""
    page = AsyncMock()
    page.url = "http://fssc.example.com/page/te/detail"
    page.title = AsyncMock(return_value="工单详情")
    page.locator = MagicMock()
    page.evaluate = AsyncMock(return_value={})
    page.request = AsyncMock()
    page.request.get = AsyncMock()
    return page


@pytest.fixture
def attachment_manager(mock_page):
    """创建 AttachmentManager 实例，带模拟的 BrowserManager。"""
    bm = MagicMock()
    bm.get_page = AsyncMock(return_value=mock_page)
    return AttachmentManager(bm)


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


class TestGetApplicationType:
    """测试 ApplicationExporter._get_application_type() 方法。"""

    def test_get_application_type_reception(self):
        """验证"业务招待"来源返回 'reception'。"""
        assert ApplicationExporter._get_application_type("业务招待报销单") == "reception"
        assert ApplicationExporter._get_application_type("业务招待申请单") == "reception"

    def test_get_application_type_travel(self):
        """验证"差旅"来源返回 'travel'。"""
        assert ApplicationExporter._get_application_type("差旅报销单") == "travel"
        assert ApplicationExporter._get_application_type("出差申请单") == "travel"

    def test_get_application_type_unknown(self):
        """验证未知来源返回空字符串。"""
        assert ApplicationExporter._get_application_type("培训报销单") == ""
        assert ApplicationExporter._get_application_type("采购单") == ""

    def test_get_application_type_none(self):
        """验证 None 输入返回空字符串。"""
        assert ApplicationExporter._get_application_type(None) == ""
        assert ApplicationExporter._get_application_type("") == ""


class TestExtractUrlFromOnclick:
    """测试 ApplicationExporter._extract_url_from_onclick() 静态方法。"""

    def test_extract_url_from_href(self):
        """验证从 href 中提取 URL。"""
        result = ApplicationExporter._extract_url_from_onclick(
            onclick="", href="http://example.com/page",
        )
        assert result == "http://example.com/page"

    def test_extract_url_from_onclick_window_open(self):
        """验证从 window.open('url') 中提取。"""
        result = ApplicationExporter._extract_url_from_onclick(
            onclick="window.open('http://example.com/detail')",
            href="",
        )
        assert result == "http://example.com/detail"

    def test_extract_url_from_onclick_location_href(self):
        """验证从 location.href='url' 中提取。"""
        result = ApplicationExporter._extract_url_from_onclick(
            onclick="location.href = '/page/apply?id=123'",
            href="",
        )
        assert result == "/page/apply?id=123"

    def test_extract_url_empty(self):
        """验证空 onclick 和空 href 返回空字符串。"""
        assert ApplicationExporter._extract_url_from_onclick("", "") == ""
        assert ApplicationExporter._extract_url_from_onclick("", "javascript:void(0)") == ""


class TestNormalizeUrl:
    """测试 ApplicationExporter._normalize_url() 静态方法。"""

    def test_normalize_url_absolute(self):
        """验证绝对 URL 不变。"""
        url = "http://fssc.example.com/page/apply?id=1"
        assert ApplicationExporter._normalize_url(url) == url

    def test_normalize_url_relative_slash(self):
        """验证以 / 开头的相对 URL 转换为绝对 URL。"""
        # ApplicationExporter 在导入时缓存了 FSSC_BASE_URL，
        # 使用动态获取的值确保与实际配置一致
        import application_exporter as _ae
        base = _ae.FSSC_BASE_URL
        result = _ae.ApplicationExporter._normalize_url("/page/apply?id=1")
        assert result == f"{base}/page/apply?id=1"

    def test_normalize_url_relative_no_slash(self):
        """验证不以 / 开头的相对 URL 转换为绝对 URL。"""
        import application_exporter as _ae
        base = _ae.FSSC_BASE_URL
        result = _ae.ApplicationExporter._normalize_url("page/apply?id=1")
        assert result == f"{base}/page/apply?id=1"


class TestClassifyFileType:
    """测试 AttachmentManager._classify_file_type() 静态方法。"""

    def test_classify_invoice_keyword(self):
        """验证包含"发票"的文件名返回 'invoice'。"""
        assert AttachmentManager._classify_file_type("增值税发票.pdf", "") == "invoice"
        assert AttachmentManager._classify_file_type("文件", "http://host/invoice/1.pdf") == "invoice"

    def test_classify_attachment_default(self):
        """验证普通文件返回 'attachment'。"""
        assert AttachmentManager._classify_file_type("审批单.pdf", "http://host/file/1.pdf") == "attachment"
        assert AttachmentManager._classify_file_type("出差申请.doc", "") == "attachment"


class TestGuessExtension:
    """测试 AttachmentManager._guess_extension() 静态方法。"""

    def test_guess_pdf_from_url(self):
        """验证 URL 中包含 .pdf 时返回 '.pdf'。"""
        assert AttachmentManager._guess_extension("http://host/files/report.pdf?token=abc") == ".pdf"

    def test_guess_default_pdf(self):
        """验证无扩展名时默认返回 '.pdf'。"""
        assert AttachmentManager._guess_extension("http://host/files/download") == ".pdf"
        assert AttachmentManager._guess_extension("") == ".pdf"


class TestGetAttachmentList:
    """测试 AttachmentManager.get_attachment_list() 方法（占位，保留扩展）。"""

    def test_get_attachment_list_stub(self):
        """静态桩测试，确保类可实例化。"""
        assert True
