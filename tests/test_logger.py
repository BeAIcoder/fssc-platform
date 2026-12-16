# logger 单元测试

import logging
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))

from logger import setup_logger, log_operation, log_error, log_console, mask_username, mask_url_credentials


class TestSetupLogger:
    """测试 setup_logger 幂等性"""

    def test_returns_logger_instance(self):
        lg = setup_logger()
        assert isinstance(lg, logging.Logger)

    def test_idempotent_no_duplicate_handlers(self):
        lg1 = setup_logger("automation")
        handler_count = len(lg1.handlers)
        lg2 = setup_logger("automation")
        assert lg1 is lg2
        assert len(lg2.handlers) == handler_count


class TestLogOperation:
    """测试 log_operation"""

    def test_calls_info(self):
        with patch.object(setup_logger(), "info") as mock_info:
            log_operation("测试操作")
            mock_info.assert_called_once()
            assert "测试操作" in mock_info.call_args[0][0]

    def test_with_detail(self):
        with patch.object(setup_logger(), "info") as mock_info:
            log_operation("测试操作", "详细信息")
            mock_info.assert_called_once()
            msg = mock_info.call_args[0][0]
            assert "测试操作" in msg
            assert "详细信息" in msg


class TestLogError:
    """测试 log_error"""

    def test_calls_error(self):
        with patch.object(setup_logger(), "error") as mock_error:
            log_error("测试错误", "错误信息")
            mock_error.assert_called_once()
            assert "测试错误" in mock_error.call_args[0][0]

    def test_with_exception_instance(self):
        exc = ValueError("测试异常")
        with patch.object(setup_logger(), "error") as mock_error:
            log_error("测试错误", exc)
            mock_error.assert_called_once()
            assert mock_error.call_args[1].get("exc_info") is True

    def test_with_string_error(self):
        with patch.object(setup_logger(), "error") as mock_error:
            log_error("测试错误", "字符串错误")
            mock_error.assert_called_once()
            assert mock_error.call_args[1].get("exc_info") is False


class TestLogConsole:
    """测试 log_console"""

    def test_non_empty_msg_calls_print_and_log(self):
        with patch("builtins.print") as mock_print, \
             patch("logger.log_operation") as mock_log_op:
            log_console("测试消息", "测试操作")
            mock_print.assert_called_once_with("测试消息")
            mock_log_op.assert_called_once_with("测试操作", "测试消息")

    def test_empty_msg_only_prints_blank_line(self):
        with patch("builtins.print") as mock_print, \
             patch("logger.log_operation") as mock_log_op:
            log_console("")
            mock_print.assert_called_once_with()
            mock_log_op.assert_not_called()

    def test_default_operation_is_empty(self):
        with patch("builtins.print") as mock_print, \
             patch("logger.log_operation") as mock_log_op:
            log_console("消息")
            mock_print.assert_called_once_with("消息")
            mock_log_op.assert_called_once_with("", "消息")


class TestCredentialMasking:
    def test_username_is_masked(self):
        assert mask_username("testuser123") == "tes***23"
        assert mask_username("abc") == "a***"
        assert mask_username("") == ""

    def test_url_credentials_are_masked(self):
        text = "URL=http://example.test/?userName=testuser123&password=secret#top"
        masked = mask_url_credentials(text)
        assert "testuser123" not in masked
        assert "secret" not in masked
        assert "userName=***" in masked
        assert "password=***" in masked
