# config 单元测试

import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


class TestConfigPaths:
    """测试 config.py 路径配置"""

    def test_base_dir_exists(self):
        import config
        assert config.BASE_DIR.exists()

    def test_output_dir_is_path(self):
        import config
        assert isinstance(config.OUTPUT_DIR, Path)

    def test_download_dir_is_path(self):
        import config
        assert isinstance(config.DOWNLOAD_DIR, Path)

    def test_log_dir_is_path(self):
        import config
        assert isinstance(config.LOG_DIR, Path)

    def test_bip_pdf_dir_under_output(self):
        import config
        assert config.BIP_PDF_DIR == config.OUTPUT_DIR / "bip_voucher_pdfs"

    def test_v2_match_file_under_output(self):
        import config
        assert config.V2_MATCH_FILE == config.OUTPUT_DIR / "bip_voucher_match_v2.json"

    def test_payment_account_dir_is_path(self):
        import config
        assert isinstance(config.PAYMENT_ACCOUNT_DIR, Path)


class TestConfigUrls:
    """测试 config.py URL 配置"""

    def test_portal_url_is_http(self):
        import config
        # PORTAL_URL 默认为空（需 .env 配置），仅当有值时验证格式
        if config.PORTAL_URL:
            assert config.PORTAL_URL.startswith("http://") or config.PORTAL_URL.startswith("https://")

    def test_fssc_base_url_is_http(self):
        import config
        # FSSC_BASE_URL 默认为空（需 .env 配置），仅当有值时验证格式
        if config.FSSC_BASE_URL:
            assert config.FSSC_BASE_URL.startswith("http://") or config.FSSC_BASE_URL.startswith("https://")

    def test_fssc_url_equals_fssc_base_url(self):
        import config
        assert config.FSSC_URL == config.FSSC_BASE_URL

    def test_fssc_login_url_contains_login(self):
        import config
        assert "/login" in config.FSSC_LOGIN_URL


class TestConfigBusiness:
    """测试 config.py 业务配置"""

    def test_business_sources_is_list(self):
        import config
        assert isinstance(config.BUSINESS_SOURCES, list)
        assert len(config.BUSINESS_SOURCES) > 0

    def test_business_sources_contains_expected(self):
        import config
        expected = {"差旅报销单", "业务招待报销单", "合同付款单"}
        assert expected.issubset(set(config.BUSINESS_SOURCES))

    def test_yunnan_keywords_is_list(self):
        import config
        assert isinstance(config.YUNNAN_KEYWORDS, list)
        assert "云南" in config.YUNNAN_KEYWORDS

    def test_company_code_map_is_dict(self):
        import config
        assert isinstance(config.COMPANY_CODE_MAP, dict)


class TestConfigNumeric:
    """测试 config.py 数值配置"""

    def test_max_concurrent_agents_in_range(self):
        import config
        assert 1 <= config.MAX_CONCURRENT_AGENTS <= 10

    def test_max_pages_limit_positive(self):
        import config
        assert config.MAX_PAGES_LIMIT > 0

    def test_download_timeout_positive(self):
        import config
        assert config.DOWNLOAD_TIMEOUT_MS > 0

    def test_default_timeout_positive(self):
        import config
        assert config.DEFAULT_TIMEOUT_MS > 0

    def test_viewport_dimensions_positive(self):
        import config
        assert config.VIEWPORT_WIDTH > 0
        assert config.VIEWPORT_HEIGHT > 0

    def test_api_timeout_positive(self):
        import config
        assert config.API_TIMEOUT_SECONDS > 0

    def test_api_retries_non_negative(self):
        import config
        assert config.API_MAX_RETRIES >= 0

    def test_amount_tolerance_positive(self):
        import config
        assert config.AMOUNT_TOLERANCE > 0


class TestValidateConfig:
    """测试 validate_config 函数"""

    def test_validate_config_missing_username_raises(self):
        import config
        with patch.object(config, "USERNAME", ""):
            with patch.object(config, "PASSWORD", "test"):
                with pytest.raises(EnvironmentError, match="USERNAME"):
                    config.validate_config()

    def test_validate_config_missing_password_raises(self):
        import config
        with patch.object(config, "USERNAME", "test"):
            with patch.object(config, "PASSWORD", ""):
                with pytest.raises(EnvironmentError, match="PASSWORD"):
                    config.validate_config()

    def test_validate_config_bad_date_format_raises(self):
        import config
        with patch.object(config, "USERNAME", "test"):
            with patch.object(config, "PASSWORD", "test"):
                with patch.object(config, "DATE_START", "invalid-date"):
                    with pytest.raises(EnvironmentError, match="DATE_START"):
                        config.validate_config()

    def test_validate_config_bad_concurrency_raises(self):
        import config
        with patch.object(config, "USERNAME", "test"):
            with patch.object(config, "PASSWORD", "test"):
                with patch.object(config, "MAX_CONCURRENT_AGENTS", 99):
                    with pytest.raises(EnvironmentError, match="MAX_CONCURRENT_AGENTS"):
                        config.validate_config()

    def test_validate_config_valid_passes(self):
        import config
        with patch.object(config, "USERNAME", "test"):
            with patch.object(config, "PASSWORD", "test"):
                with patch.object(config, "DATE_START", "2026-01-01"):
                    with patch.object(config, "DATE_END", "2026-06-30"):
                        with patch.object(config, "MAX_CONCURRENT_AGENTS", 3):
                            config.validate_config()  # 不抛异常即可


class TestIsYunnanRecord:
    """测试 is_yunnan_record 函数"""

    def test_yunnan_by_keyword(self):
        import config
        record = {"项目名称": "示例商业管理有限公司"}
        assert config.is_yunnan_record(record) is True

    def test_kunming_by_keyword(self):
        import config
        record = {"项目名称": "昆明某项目"}
        assert config.is_yunnan_record(record) is True

    def test_non_yunnan(self):
        import config
        record = {"项目名称": "北京某项目"}
        assert config.is_yunnan_record(record) is False

    def test_yunnan_by_company_code(self):
        import config
        record = {"company_code": "90000", "项目名称": "其他"}
        assert config.is_yunnan_record(record) is True

    def test_empty_record(self):
        import config
        record = {}
        assert config.is_yunnan_record(record) is False


class TestEnsureDirectories:
    """测试 ensure_directories 函数"""

    def test_ensure_directories_creates_dirs(self, tmp_path):
        import config
        with patch.object(config, "OUTPUT_DIR", tmp_path / "output"):
            with patch.object(config, "DOWNLOAD_DIR", tmp_path / "downloads"):
                with patch.object(config, "LOG_DIR", tmp_path / "logs"):
                    config.ensure_directories()
                    assert (tmp_path / "output").exists()
                    assert (tmp_path / "downloads").exists()
                    assert (tmp_path / "logs").exists()
