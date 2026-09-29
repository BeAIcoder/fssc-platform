"""凭据加密管理器。

方案：Fernet 对称加密（AES-128-CBC + HMAC-SHA256）。
- 密钥存储在 .secret.key（已 gitignore）；可选升级为 DPAPI 保护
  （.secret.key.dpapi，绑定本机+当前用户，整目录拷走也无法解密）
- .env 中敏感值以 ENC:<token> 格式存储
- 运行时透明解密，对上层代码无感

用法：
    from secrets_manager import decrypt_env
    password = decrypt_env("BIP_PASSWORD")  # 自动判断是否需要解密

密钥加固（开发机推荐）：
    python encrypt_credentials.py --dpapi      # 明文密钥 → DPAPI 保护
    python encrypt_credentials.py --no-dpapi   # 解除 DPAPI（换机/交付前必须执行）
    python encrypt_credentials.py --harden     # 收紧密钥文件 ACL（仅当前用户可读）

注意：交付给同事的 dist 包保持 .secret.key 明文模式（DPAPI 绑定机器，
打包前若启用了 DPAPI 需先 --no-dpapi 还原，否则对方机器无法解密）。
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
_DPAPI_KEY_FILE = _BASE_DIR / ".secret.key.dpapi"
_ENC_PREFIX = "ENC:"


def _warn(msg: str) -> None:
    """安全告警：优先写日志系统，失败退化为 stderr——加固失败不静默。"""
    try:
        from logger import log_error
        log_error("凭据安全", msg)
    except Exception:
        print(f"[secrets_manager] {msg}", file=sys.stderr)


def harden_key_permissions(path: Path | None = None) -> bool:
    """收紧密钥文件权限为仅当前用户可读，返回是否成功。

    POSIX 用 chmod 0o600；Windows 的 os.chmod 对 NTFS ACL 实际无效
    （返回成功但不生效），改用 icacls 关闭继承并只授权当前用户读取。
    加固失败不影响加解密主流程，但会留告警。
    """
    path = path or _KEY_FILE
    if not path.exists():
        return False
    try:
        if sys.platform == "win32":
            import getpass
            import subprocess

            result = subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r",
                 f"{getpass.getuser()}:R"],
                capture_output=True, timeout=15,
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or b"").decode(
                    "gbk", errors="replace").strip()
                _warn(f"icacls 收紧密钥权限失败({path.name}): {detail}")
                return False
            return True
        os.chmod(path, 0o600)
        return True
    except Exception as e:
        _warn(f"收紧密钥权限失败({path.name}): {e}")
        return False


def _load_dpapi_key() -> bytes:
    """读取 DPAPI 保护的密钥（绑定本机+当前用户）。"""
    if sys.platform != "win32":
        raise RuntimeError(
            f"发现 {_DPAPI_KEY_FILE.name}（DPAPI 保护密钥），但当前不是 Windows。"
            "DPAPI 绑定原机器+账户，无法跨机解密——请在原机器执行 "
            "encrypt_credentials.py --no-dpapi 解除保护后再迁移。"
        )
    try:
        import win32crypt
    except ImportError:
        raise RuntimeError(
            f"发现 {_DPAPI_KEY_FILE.name} 但缺少 pywin32，请执行: pip install pywin32"
        )
    import base64

    try:
        blob = base64.b64decode(_DPAPI_KEY_FILE.read_bytes())
        _desc, key = win32crypt.CryptUnprotectData(blob)
    except Exception as e:
        raise RuntimeError(
            f"DPAPI 密钥解包失败（密钥绑定原机器+原账户）: {e}"
        )
    return key


def protect_key_with_dpapi() -> Path:
    """将明文密钥文件升级为 DPAPI 保护，返回 DPAPI 密钥文件路径。

    生成 .secret.key.dpapi 后删除明文 .secret.key。之后整目录拷贝到
    其他机器/账户均无法解密——仅用于固定开发机加固；换机/交付前
    必须先 unprotect_key()（或 encrypt_credentials.py --no-dpapi）。
    已是 DPAPI 模式时幂等返回。
    """
    if sys.platform != "win32":
        raise RuntimeError("DPAPI 仅 Windows 可用")
    import base64

    key = _get_or_create_key()  # 已是 DPAPI 模式时直接读到解包后的 key
    if _DPAPI_KEY_FILE.exists() and not _KEY_FILE.exists():
        return _DPAPI_KEY_FILE

    import win32crypt
    blob = win32crypt.CryptProtectData(key, "fssc-secret-key")
    _DPAPI_KEY_FILE.write_bytes(base64.b64encode(blob))
    harden_key_permissions(_DPAPI_KEY_FILE)
    if _KEY_FILE.exists():
        _KEY_FILE.unlink()
    return _DPAPI_KEY_FILE


def unprotect_key() -> Path:
    """解除 DPAPI 保护，恢复明文 .secret.key（换机/交付前调用）。"""
    if not _DPAPI_KEY_FILE.exists():
        return _KEY_FILE  # 非 DPAPI 模式，幂等
    key = _load_dpapi_key()
    _KEY_FILE.write_bytes(key)
    harden_key_permissions(_KEY_FILE)
    _DPAPI_KEY_FILE.unlink()
    return _KEY_FILE


def _get_or_create_key() -> bytes:
    """读取或首次生成 Fernet 密钥。

    来源优先级：.secret.key.dpapi（DPAPI 保护）> .secret.key（明文便携）>
    均不存在时首次生成明文密钥并收紧权限。
    """
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise RuntimeError(
            "缺少 cryptography 库，请执行: pip install cryptography"
        )

    if _DPAPI_KEY_FILE.exists():
        return _load_dpapi_key()
    if _KEY_FILE.exists():
        return _KEY_FILE.read_bytes().strip()

    # 首次运行：生成密钥并写入文件
    key = Fernet.generate_key()
    _KEY_FILE.write_bytes(key)
    harden_key_permissions()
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
