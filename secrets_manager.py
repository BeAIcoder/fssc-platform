"""凭据加密管理器。

方案：Fernet 对称加密（AES-128-CBC + HMAC-SHA256）。
- 密钥存储在 .secret.key（已 gitignore）
- .env 中敏感值以 ENC:<token> 格式存储
- 运行时透明解密，对上层代码无感

用法：
    from secrets_manager import decrypt_env
    password = decrypt_env("BIP_PASSWORD")  # 自动判断是否需要解密
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# ── 密钥文件定位（与 config.py 一致的 EXE 兼容逻辑）──
if getattr(sys, "frozen", False):
    _BASE_DIR = Path(sys.executable).resolve().parent
else:
    _BASE_DIR = Path(__file__).resolve().parent

_KEY_FILE = _BASE_DIR / ".secret.key"
_ENC_PREFIX = "ENC:"


def _get_or_create_key() -> bytes:
    """读取或首次生成 Fernet 密钥。"""
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise RuntimeError(
            "缺少 cryptography 库，请执行: pip install cryptography"
        )

    if _KEY_FILE.exists():
        return _KEY_FILE.read_bytes().strip()

    # 首次运行：生成密钥并写入文件
    key = Fernet.generate_key()
    _KEY_FILE.write_bytes(key)
    # 设置文件权限（仅当前用户可读）—— Windows 下忽略权限设置
    try:
        os.chmod(_KEY_FILE, 0o600)
    except (OSError, AttributeError):
        pass
    return key


def encrypt_value(plaintext: str) -> str:
    """将明文加密为 ENC:<token> 格式。"""
    from cryptography.fernet import Fernet

    key = _get_or_create_key()
    f = Fernet(key)
    token = f.encrypt(plaintext.encode("utf-8")).decode("ascii")
    return f"{_ENC_PREFIX}{token}"


def decrypt_value(raw: str) -> str:
    """解密 ENC:<token> 格式的值；非加密值原样返回。"""
    if not raw or not raw.startswith(_ENC_PREFIX):
        return raw

    from cryptography.fernet import Fernet, InvalidToken

    token = raw[len(_ENC_PREFIX):]
    key = _get_or_create_key()
    f = Fernet(key)
    try:
        return f.decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise RuntimeError(
            "凭据解密失败：密钥不匹配或数据被篡改。"
            f"请确认 {_KEY_FILE.name} 与加密时一致。"
        )


def decrypt_env(var_name: str, default: str = "") -> str:
    """从环境变量读取并透明解密。

    等价于 os.getenv(var_name, default)，但如果值以 ENC: 开头则自动解密。
    """
    raw = os.getenv(var_name, default)
    if not raw:
        return default
    return decrypt_value(raw)


def is_encrypted(var_name: str) -> bool:
    """检查某环境变量是否已加密。"""
    raw = os.getenv(var_name, "")
    return raw.startswith(_ENC_PREFIX)
