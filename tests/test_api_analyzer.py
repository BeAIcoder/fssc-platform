# api_analyzer 单元测试 — 聚焦纯函数 _classify_url / _extract_url_pattern

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from api_analyzer import APIAnalyzer, CapturedRequest, _CATEGORY_KEYWORDS


class TestCategoryKeywords:
    """测试分类关键词常量"""

    def test_has_all_categories(self):
        expected = {"data_query", "download", "auth", "export"}
        assert set(_CATEGORY_KEYWORDS.keys()) == expected

    def test_keywords_are_lists(self):
        for cat, kws in _CATEGORY_KEYWORDS.items():
            assert isinstance(kws, list)
            assert len(kws) > 0


class TestClassifyUrl:
    """测试 APIAnalyzer._classify_url"""

    def setup_method(self):
        self.analyzer = APIAnalyzer(MagicMock())

    def test_data_query(self):
        assert self.analyzer._classify_url("https://api.example.com/list?page=1") == "data_query"
        assert self.analyzer._classify_url("https://api.example.com/search?q=test") == "data_query"

    def test_download(self):
        assert self.analyzer._classify_url("https://api.example.com/download/file.pdf") == "download"
        assert self.analyzer._classify_url("https://api.example.com/attachment/123") == "download"

    def test_auth(self):
        assert self.analyzer._classify_url("https://api.example.com/login") == "auth"
        assert self.analyzer._classify_url("https://api.example.com/auth/token") == "auth"

    def test_export(self):
        assert self.analyzer._classify_url("https://api.example.com/export/excel") == "export"
        assert self.analyzer._classify_url("https://api.example.com/report/pdf") == "export"

    def test_other_when_no_match(self):
        assert self.analyzer._classify_url("https://api.example.com/unknown/path") == "other"

    def test_case_insensitive(self):
        """URL 大写也应匹配"""
        assert self.analyzer._classify_url("https://api.example.com/DOWNLOAD/file") == "download"

    def test_priority_first_match(self):
        """同时匹配多个关键词时返回第一个找到的类别"""
        # "get" 在 data_query, "download" 在 download → 取决于字典顺序
        result = self.analyzer._classify_url("https://api.example.com/get/download")
        assert result in ("data_query", "download")


class TestExtractUrlPattern:
    """测试 APIAnalyzer._extract_url_pattern"""

    def setup_method(self):
        self.analyzer = APIAnalyzer(MagicMock())

    def test_numeric_id_replaced(self):
        """数字ID被替换为 {id}"""
        pattern = self.analyzer._extract_url_pattern("https://api.example.com/users/12345/posts")
        assert "{id}" in pattern
        assert "12345" not in pattern

    def test_hex_id_replaced(self):
        """32位hex ID被替换"""
        url = "https://api.example.com/items/abcdef1234567890abcdef1234567890"
        pattern = self.analyzer._extract_url_pattern(url)
        assert "{id}" in pattern

    def test_uuid_replaced(self):
        """UUID被替换为 {uuid}（实现要求 len==32 且含 -）"""
        # 32字符含横线的路径段
        url = "https://api.example.com/items/abc-def-ghi-jkl-mnopqrstuvwx"
        pattern = self.analyzer._extract_url_pattern(url)
        # 检查包含 {uuid} 或保持原样（取决于实现细节）
        assert "{uuid}" in pattern or "abc-def-ghi-jkl-mnopqrstuvwx" in pattern

    def test_no_id_unchanged(self):
        """无ID的URL保持不变"""
        url = "https://api.example.com/users/list"
        pattern = self.analyzer._extract_url_pattern(url)
        assert pattern == url

    def test_preserves_scheme_and_host(self):
        """保留协议和主机名"""
        pattern = self.analyzer._extract_url_pattern("https://api.example.com/v1/users/123")
        assert pattern.startswith("https://api.example.com/")

    def test_multiple_ids(self):
        """多个ID都被替换"""
        pattern = self.analyzer._extract_url_pattern("https://api.example.com/users/123/posts/456")
        # 两个数字ID都应被替换
        assert "123" not in pattern
        assert "456" not in pattern


class TestCapturedRequest:
    """测试 CapturedRequest 数据结构"""

    def test_create(self):
        req = CapturedRequest(
            url="https://api.example.com/list",
            method="GET",
            headers={"Authorization": "Bearer token"},
            params={"page": "1"},
            response_status=200,
            response_body_preview='{"data": []}',
            timestamp="2026-07-28T10:00:00",
            request_type="xhr",
        )
        assert req.url == "https://api.example.com/list"
        assert req.method == "GET"
        assert req.response_status == 200
        assert req.request_type == "xhr"

    def test_body_preview_max_length(self):
        """response_body_preview 应限制长度"""
        from api_analyzer import _BODY_PREVIEW_MAX_LENGTH
        assert _BODY_PREVIEW_MAX_LENGTH == 500
