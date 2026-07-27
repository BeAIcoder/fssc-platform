# secrets_manager 单元测试

import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import secrets_manager


class TestEncryptDecrypt:
    """测试加密/解密往返"""

    def test_encrypt_then_decrypt(self):
        """加密后解密应还原原文"""
        plaintext = "my_secret_password_123"
        encrypted = secrets_manager.encrypt_value(plaintext)
        assert encrypted.startswith("ENC:")
        assert encrypted != plaintext
        decrypted = secrets_manager.decrypt_value(encrypted)
        assert decrypted == plaintext

    def test_encrypt_chinese_text(self):
        """中文字符加密解密"""
        plaintext = "密码_测试_中文"
        encrypted = secrets_manager.encrypt_value(plaintext)
        decrypted = secrets_manager.decrypt_value(encrypted)
        assert decrypted == plaintext

    def test_encrypt_empty_string(self):
        """空字符串加密解密"""
        encrypted = secrets_manager.encrypt_value("")
        assert encrypted.startswith("ENC:")
        decrypted = secrets_manager.decrypt_value(encrypted)
        assert decrypted == ""

    def test_decrypt_non_encrypted_passthrough(self):
        """非 ENC: 前缀的值应原样返回"""
        assert secrets_manager.decrypt_value("plain_password") == "plain_password"
        assert secrets_manager.decrypt_value("") == ""

    def test_decrypt_none_passthrough(self):
        """空值应原样返回"""
        assert secrets_manager.decrypt_value("") == ""

    def test_decrypt_tampered_token_raises(self):
        """篡改的加密值应抛出 RuntimeError"""
        encrypted = secrets_manager.encrypt_value("secret")
        # 篡改 token 部分
        tampered = encrypted[:-5] + "XXXXX"
        with pytest.raises(RuntimeError, match="凭据解密失败"):
            secrets_manager.decrypt_value(tampered)


class TestDecryptEnv:
    """测试 decrypt_env 环境变量读取"""

    def test_decrypt_env_plain(self):
        """普通环境变量直接返回"""
        with patch.dict(os.environ, {"TEST_PLAIN_VAR": "hello"}):
            assert secrets_manager.decrypt_env("TEST_PLAIN_VAR") == "hello"

    def test_decrypt_env_encrypted(self):
        """加密环境变量自动解密"""
        encrypted = secrets_manager.encrypt_value("secret_value")
        with patch.dict(os.environ, {"TEST_ENC_VAR": encrypted}):
            assert secrets_manager.decrypt_env("TEST_ENC_VAR") == "secret_value"

    def test_decrypt_env_default(self):
        """不存在的变量返回默认值"""
        assert secrets_manager.decrypt_env("NONEXISTENT_VAR", "fallback") == "fallback"

    def test_decrypt_env_default_empty(self):
        """不存在的变量默认返回空字符串"""
        assert secrets_manager.decrypt_env("NONEXISTENT_VAR") == ""


class TestIsEncrypted:
    """测试 is_encrypted 检查"""

    def test_is_encrypted_true(self):
        """加密变量返回 True"""
        encrypted = secrets_manager.encrypt_value("test")
        with patch.dict(os.environ, {"TEST_CHECK_ENC": encrypted}):
            assert secrets_manager.is_encrypted("TEST_CHECK_ENC") is True

    def test_is_encrypted_false(self):
        """普通变量返回 False"""
        with patch.dict(os.environ, {"TEST_CHECK_PLAIN": "plain"}):
            assert secrets_manager.is_encrypted("TEST_CHECK_PLAIN") is False

    def test_is_encrypted_nonexistent(self):
        """不存在的变量返回 False"""
        assert secrets_manager.is_encrypted("NONEXISTENT_VAR") is False
