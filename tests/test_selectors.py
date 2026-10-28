"""selectors 模块结构验证测试 - 确保选择器配置的完整性和正确性。

验证 SELECTORS 字典的结构、各业务域的完整性以及参数化选择器
中的占位符是否正确，防止配置变更导致运行时错误。
"""

import pytest

from ui_selectors import SELECTORS


# ---------------------------------------------------------------------------
# 需要验证的业务域列表
# ---------------------------------------------------------------------------

REQUIRED_DOMAINS = [
    "AUTH", "NAVIGATION", "FILTER", "TABLE",
    "DIALOG", "PRINT", "ATTACHMENT", "COMMON",
]


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


class TestSelectorsStructure:
    """验证 SELECTORS 顶层结构。"""

    def test_selectors_is_dict(self):
        """验证 SELECTORS 是字典类型。"""
        assert isinstance(SELECTORS, dict)

    def test_selectors_has_required_domains(self):
        """验证包含所有必需的业务域。"""
        for domain in REQUIRED_DOMAINS:
            assert domain in SELECTORS, f"缺少业务域: {domain}"

    def test_selectors_values_are_dicts(self):
        """验证每个域的值是字典。"""
        for domain in REQUIRED_DOMAINS:
            assert isinstance(SELECTORS[domain], dict), f"{domain} 的值应为字典"

    def test_selectors_values_are_non_empty(self):
        """验证每个选择器组非空。"""
        for domain in REQUIRED_DOMAINS:
            assert len(SELECTORS[domain]) > 0, f"{domain} 选择器组不应为空"


class TestAuthDomain:
    """验证 AUTH 域的关键选择器组。"""

    def test_auth_has_required_groups(self):
        """验证 AUTH 域包含关键选择器组。"""
        required_groups = [
            "logged_in_indicators",
            "fssc_username",
            "login_button",
            "captcha_input",
        ]
        for group in required_groups:
            assert group in SELECTORS["AUTH"], f"AUTH 域缺少 {group} 组"

    def test_auth_login_button_is_list(self):
        """验证 login_button 是列表且包含选择器。"""
        login_button = SELECTORS["AUTH"]["login_button"]
        assert isinstance(login_button, list)
        assert len(login_button) > 0
        for sel in login_button:
            assert isinstance(sel, str)

    def test_success_indicator_excludes_login_page_header(self):
        """登录页自身也有可见页头，成功标识不能包含 .header/#header。"""
        indicators = SELECTORS["AUTH"]["success_indicator"]
        assert ".header" not in indicators
        assert "#header" not in indicators
        assert not any("header" in sel.lower() for sel in indicators)


class TestTableDomain:
    """验证 TABLE 域的关键选择器组和参数化占位符。"""

    def test_table_has_pagination_info(self):
        """验证 TABLE 域包含 pagination_info。"""
        assert "pagination_info" in SELECTORS["TABLE"]

    def test_table_has_next_page(self):
        """验证 TABLE 域包含 next_page。"""
        assert "next_page" in SELECTORS["TABLE"]

    def test_table_row_data_el_has_format_placeholder(self):
        """验证 row_data_el 中的选择器包含 {row_index} 占位符。"""
        row_selectors = SELECTORS["TABLE"]["row_data_el"]
        assert len(row_selectors) > 0
        for sel in row_selectors:
            assert "{row_index}" in sel, f"选择器缺少 {{row_index}} 占位符: {sel}"


class TestPrintDomain:
    """验证 PRINT 域的关键参数化选择器。"""

    def test_print_work_order_cell_has_placeholder(self):
        """验证 work_order_cell 中的选择器包含 {document_no} 占位符。"""
        selectors = SELECTORS["PRINT"]["work_order_cell"]
        assert len(selectors) > 0
        for sel in selectors:
            assert "{document_no}" in sel, f"选择器缺少 {{document_no}} 占位符: {sel}"

    def test_print_select_serial_has_placeholder(self):
        """验证 select_serial 中的选择器包含 {serial_no} 占位符。"""
        selectors = SELECTORS["PRINT"]["select_serial"]
        assert len(selectors) > 0
        for sel in selectors:
            assert "{serial_no}" in sel, f"选择器缺少 {{serial_no}} 占位符: {sel}"


class TestAttachmentDomain:
    """验证 ATTACHMENT 域的关键参数化选择器。"""

    def test_attachment_application_link_has_placeholder(self):
        """验证 application_link 中基于文本的选择器包含 {kw} 占位符。"""
        selectors = SELECTORS["ATTACHMENT"]["application_link"]
        assert len(selectors) > 0
        # 基于 has-text 的选择器需要 {kw} 占位符；onclick 属性选择器不需要
        text_selectors = [s for s in selectors if "has-text" in s]
        assert len(text_selectors) > 0
        for sel in text_selectors:
            assert "{kw}" in sel, f"选择器缺少 {{kw}} 占位符: {sel}"

    def test_attachment_download_by_name_has_placeholder(self):
        """验证 download_by_name 中的选择器包含 {name} 占位符。"""
        selectors = SELECTORS["ATTACHMENT"]["download_by_name"]
        assert len(selectors) > 0
        for sel in selectors:
            assert "{name}" in sel, f"选择器缺少 {{name}} 占位符: {sel}"
