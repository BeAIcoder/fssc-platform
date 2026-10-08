"""encrypt_credentials.py 单元测试 —— .env 凭据加密工具。

覆盖点：
- 模块常量：SENSITIVE_KEYS / ENV_FILE / ROOT
- 备份命名规则：<env 文件名>.bak（回归：旧实现会生成 .env.env.bak）
- check_status()：.env 缺失、密钥文件缺失、字段状态分类与预览脱敏
- encrypt_all()：.env 缺失退出、明文→ENC: 加密、注释/非键值行保留、
  空值与非清单字段不加密、回读验证成功后删除明文备份、验证失败从备份
  恢复并 exit(1)
- main()：--check / --key / --harden / --dpapi / --no-dpapi 路由、参数
  优先级、交互式确认（y/N）

隔离约定：所有用例都在临时目录构造假 .env，并用仿制的 secrets_manager
（Fernet 真加密，密钥文件只落在临时目录）+ 仿制的 dotenv.load_dotenv，
不读写仓库内真实的 .env / .secret.key。
"""

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cryptography.fernet import Fernet

import dotenv
import encrypt_credentials as ec
import secrets_manager


# ---------------------------------------------------------------------------
# 样本 .env（含注释、空行、非键值行、非敏感同名字段）
# ---------------------------------------------------------------------------

SAMPLE_ENV = """# FSSC 平台配置（注释行）
PORTAL_URL=http://example.com

BIP_PASSWORD=plain123
BIP_USERNAME=bipuser
PASSWORD=p@ssw0rd
USERNAME=alice
OTHER_PASSWORD=keepme
NO_EQUALS_LINE
"""

SECRETS = {
    "BIP_PASSWORD": "plain" + "123",
    "BIP_USERNAME": "bipuser",
    "PASSWORD": "p@" + "ssw0rd",
    "USERNAME": "alice",
}


def _parse_env_text(text: str) -> dict:
    """按 encrypt_credentials 的解析口径从 .env 文本提取键值（跳过注释/非键值行）。"""
    values = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, _, v = s.partition("=")
        values[k.strip()] = v.strip()
    return values


# ---------------------------------------------------------------------------
# 仿制 secrets_manager（Fernet 真加密，密钥落在临时目录）
# ---------------------------------------------------------------------------

class FakeSecretsManager:
    """仿制 secrets_manager 的密钥管理接口。

    - 加解密走真 Fernet，但密钥文件只写在临时目录
    - 可注入"解密失败/解密为空"行为，覆盖 encrypt_all 的回验失败分支
    - decrypt_value 首次被调用时记录目录快照，用于断言明文备份的文件名与内容
    """

    def __init__(self, tmp_path: Path):
        self.key_file = tmp_path / ".secret.key"
        self.dpapi_key_file = tmp_path / ".secret.key.dpapi"
        self.prefix = "ENC:"
        self._key: bytes | None = None
        self.key_created = 0
        self.encrypt_calls: list[str] = []
        self.decrypt_calls: list[str] = []
        self.decrypted_plain: list[str] = []
        self.decrypt_raises = False
        self.decrypt_returns_empty = False
        self.decrypt_raise_on_calls: set[int] = set()
        self.decrypt_empty_on_calls: set[int] = set()
        self.harden_result = True
        self.hardened: list[Path] = []
        self.backup_snapshot_names: list[str] = []
        self.backup_snapshot_text = ""
        self.protect_return: Path | None = None
        self.unprotect_return: Path | None = None

    # -- 密钥管理 ---------------------------------------------------------
    def _get_or_create_key(self) -> bytes:
        self.key_created += 1
        if self._key is None:
            self._key = Fernet.generate_key()
            self.key_file.write_bytes(self._key)
        return self._key

    def _fernet(self) -> Fernet:
        key = self._key if self._key is not None else self._get_or_create_key()
        return Fernet(key)

    # -- 加解密 -----------------------------------------------------------
    def encrypt_value(self, plaintext: str) -> str:
        self.encrypt_calls.append(plaintext)
        token = self._fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
        return f"{self.prefix}{token}"

    def decrypt_value(self, raw: str) -> str:
        self.decrypt_calls.append(raw)
        call_no = len(self.decrypt_calls)
        self._snapshot_backup()
        if self.decrypt_raises or call_no in self.decrypt_raise_on_calls:
            raise RuntimeError("凭据解密失败：密钥不匹配或数据被篡改。")
        if not raw or not raw.startswith(self.prefix):
            return raw
        if self.decrypt_returns_empty or call_no in self.decrypt_empty_on_calls:
            return ""
        plain = self._fernet().decrypt(
            raw[len(self.prefix):].encode("ascii")).decode("utf-8")
        self.decrypted_plain.append(plain)
        return plain

    def _snapshot_backup(self) -> None:
        """记录首次回验时的目录快照，用于断言备份文件名与内容。"""
        if self.backup_snapshot_names:
            return
        self.backup_snapshot_names = sorted(
            p.name for p in self.key_file.parent.iterdir())
        bak = self.key_file.parent / ".env.bak"
        if bak.exists():
            self.backup_snapshot_text = bak.read_text(encoding="utf-8")

    def is_encrypted(self, var_name: str) -> bool:
        return os.getenv(var_name, "").startswith(self.prefix)

    # -- 密钥加固 / DPAPI -------------------------------------------------
    def harden_key_permissions(self, path: Path | None = None) -> bool:
        self.hardened.append(path or self.key_file)
        return self.harden_result

    def protect_key_with_dpapi(self) -> Path:
        self._get_or_create_key()
        self.dpapi_key_file.write_bytes(b"dpapi-blob")
        self.key_file.unlink(missing_ok=True)
        return self.protect_return or self.dpapi_key_file

    def unprotect_key(self) -> Path:
        self.key_file.write_bytes(b"plain-key")
        self.dpapi_key_file.unlink(missing_ok=True)
        return self.unprotect_return or self.key_file

    # -- 安装 -------------------------------------------------------------
    def install(self, monkeypatch) -> None:
        replacements = {
            "_KEY_FILE": self.key_file,
            "_DPAPI_KEY_FILE": self.dpapi_key_file,
            "_ENC_PREFIX": self.prefix,
            "_get_or_create_key": self._get_or_create_key,
            "encrypt_value": self.encrypt_value,
            "decrypt_value": self.decrypt_value,
            "is_encrypted": self.is_encrypted,
            "harden_key_permissions": self.harden_key_permissions,
            "protect_key_with_dpapi": self.protect_key_with_dpapi,
            "unprotect_key": self.unprotect_key,
        }
        for name, value in replacements.items():
            monkeypatch.setattr(secrets_manager, name, value)


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def env_file(tmp_path, monkeypatch):
    """把模块的 ENV_FILE 重定向到临时目录的假 .env。"""
    path = tmp_path / ".env"
    monkeypatch.setattr(ec, "ENV_FILE", path)
    return path


@pytest.fixture
def fake_secrets(tmp_path, monkeypatch):
    fake = FakeSecretsManager(tmp_path)
    fake.install(monkeypatch)
    return fake


@pytest.fixture
def fake_dotenv(monkeypatch):
    """仿制 dotenv.load_dotenv：只把解析结果写入 os.environ，结束后还原。"""
    calls: list[Path] = []
    original: dict[str, tuple[bool, str | None]] = {}

    def _load_dotenv(path, override=False, **kwargs):
        calls.append(Path(path))
        p = Path(path)
        if not p.exists():
            return False
        for line in p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, _, v = s.partition("=")
            k, v = k.strip(), v.strip()
            if override or k not in os.environ:
                original.setdefault(k, (k in os.environ, os.environ.get(k)))
                os.environ[k] = v
        return True

    monkeypatch.setattr(dotenv, "load_dotenv", _load_dotenv)
    yield calls
    for k, (existed, old) in original.items():
        if existed:
            os.environ[k] = old
        else:
            os.environ.pop(k, None)


@pytest.fixture
def clean_env(monkeypatch):
    """清掉可能被真实 .env 污染的环境变量。"""
    for key in list(ec.SENSITIVE_KEYS) + ["OTHER_PASSWORD", "PORTAL_URL"]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def argv(monkeypatch):
    def _set(*args):
        monkeypatch.setattr(sys, "argv", ["encrypt_credentials.py", *args])
    return _set


def _answer(monkeypatch, text: str):
    monkeypatch.setattr("builtins.input", lambda prompt="": text)


# ---------------------------------------------------------------------------
# 模块常量与备份命名规则
# ---------------------------------------------------------------------------

class TestModuleConstants:
    """模块级常量。"""

    def test_sensitive_keys(self):
        assert ec.SENSITIVE_KEYS == [
            "BIP_PASSWORD", "BIP_USERNAME", "PASSWORD", "USERNAME"]

    def test_sensitive_keys_unique_strings(self):
        assert len(set(ec.SENSITIVE_KEYS)) == len(ec.SENSITIVE_KEYS)
        assert all(isinstance(k, str) for k in ec.SENSITIVE_KEYS)

    def test_env_file_points_to_repo_root(self):
        assert ec.ENV_FILE.name == ".env"
        assert ec.ENV_FILE.parent == ec.ROOT
        assert ec.ROOT == ROOT

    def test_import_triggers_no_key_management(self):
        """密钥管理依赖全部函数内延迟导入，import 本模块不会创建密钥或读 .env。"""
        for name in ("secrets_manager", "load_dotenv", "Fernet", "os", "dotenv"):
            assert name not in ec.__dict__, name
        assert callable(ec.check_status)
        assert callable(ec.encrypt_all)
        assert callable(ec.main)


class TestBackupNaming:
    """备份文件名规则（<env 文件名>.bak）。"""

    @pytest.mark.parametrize("name", [".env", "config.env", ".env.dev"])
    def test_single_bak_suffix(self, name):
        env = Path("D:/tmp") / name
        backup = env.with_name(env.name + ".bak")
        assert backup.name == f"{name}.bak"
        assert backup.parent == env.parent

    def test_dotenv_backup_name_regression(self):
        """回归：.env 的备份必须是 .env.bak，不能是旧的 .env.env.bak。"""
        env = Path("D:/repo/.env")
        assert env.with_name(env.name + ".bak").name == ".env.bak"
        assert ".env.env.bak" not in env.with_name(env.name + ".bak").name


# ---------------------------------------------------------------------------
# check_status()
# ---------------------------------------------------------------------------

class TestCheckStatus:
    """--check / 无参引导前的状态检查输出。"""

    def test_missing_env_file(self, env_file, fake_secrets, fake_dotenv,
                              clean_env, capsys):
        assert not env_file.exists()
        ec.check_status()  # 不退出、不抛异常

        out = capsys.readouterr().out
        assert "  不存在！" in out
        assert str(env_file) in out
        assert "密钥文件" in out
        assert fake_dotenv == []          # 没有尝试加载 .env
        assert not env_file.exists()      # 检查本身不写文件

    def test_key_file_missing_hint(self, env_file, fake_secrets, fake_dotenv,
                                   clean_env, capsys):
        env_file.write_text("BIP_PASSWORD=plain123\n", encoding="utf-8")
        ec.check_status()
        assert "否（首次加密时自动创建）" in capsys.readouterr().out

    def test_key_file_present(self, env_file, fake_secrets, fake_dotenv,
                              clean_env, capsys):
        fake_secrets.key_file.write_bytes(b"key-bytes")
        env_file.write_text("BIP_PASSWORD=plain123\n", encoding="utf-8")
        ec.check_status()
        out = capsys.readouterr().out
        assert "存在: 是" in out
        assert ".secret.key" in out

    def test_status_classification_and_preview(self, env_file, fake_secrets,
                                               fake_dotenv, clean_env, capsys):
        env_file.write_text(
            "# 凭据\n"
            "BIP_PASSWORD=ENC:gAAAAABfake-token-value\n"
            "PASSWORD=plain123\n"
            "USERNAME=ab\n",
            encoding="utf-8")
        ec.check_status()

        out = capsys.readouterr().out
        rows = {}
        for line in out.splitlines():
            for key in ec.SENSITIVE_KEYS:
                if line.startswith(f"  {key}"):
                    rows[key] = line
        assert set(rows) == set(ec.SENSITIVE_KEYS)
        # 已加密：显示 token 前 20 字符 + 省略号
        assert "已加密" in rows["BIP_PASSWORD"]
        assert "ENC:gAAAAABfake-toke..." in rows["BIP_PASSWORD"]
        # 明文长值：只泄露前 3 字符
        assert "明文!" in rows["PASSWORD"]
        assert "pla***" in rows["PASSWORD"]
        # 明文短值（<=3 字符）：整体打码
        assert "明文!" in rows["USERNAME"]
        assert "***" in rows["USERNAME"]
        assert "ab" not in rows["USERNAME"]
        # 未设置
        assert "未设置" in rows["BIP_USERNAME"]
        # check_status 每个字段都重新 load_dotenv 一次（每键一次，共 4 次）
        assert fake_dotenv == [env_file] * len(ec.SENSITIVE_KEYS)

    def test_check_status_leaves_env_file_untouched(self, env_file, fake_secrets,
                                                    fake_dotenv, clean_env):
        content = "BIP_PASSWORD=plain123\n"
        env_file.write_text(content, encoding="utf-8")
        ec.check_status()
        assert env_file.read_text(encoding="utf-8") == content


# ---------------------------------------------------------------------------
# encrypt_all()
# ---------------------------------------------------------------------------

class TestEncryptAllMissingFile:
    """.env 不存在时的快速失败。"""

    def test_missing_env_exits_1(self, env_file, fake_secrets, fake_dotenv,
                                 clean_env, capsys):
        with pytest.raises(SystemExit) as exc:
            ec.encrypt_all()

        assert exc.value.code == 1
        assert "不存在" in capsys.readouterr().out
        assert fake_secrets.key_created == 0
        assert not fake_secrets.key_file.exists()
        assert sorted(p.name for p in env_file.parent.iterdir()) == []


class TestEncryptAll:
    """明文 → ENC: 主流程。"""

    def test_encrypts_only_sensitive_keys(self, env_file, fake_secrets,
                                          fake_dotenv, clean_env, capsys):
        env_file.write_text(SAMPLE_ENV, encoding="utf-8")

        ec.encrypt_all()  # 成功路径不得退出

        text = env_file.read_text(encoding="utf-8")
        values = _parse_env_text(text)
        for key, secret in SECRETS.items():
            assert values[key].startswith("ENC:"), key
            assert values[key] != secret
        # 非清单字段/注释/空行/非键值行原样保留
        assert values["OTHER_PASSWORD"] == "keepme"
        assert "PORTAL_URL=http://example.com" in text
        assert text.startswith("# FSSC 平台配置（注释行）\n")
        assert "NO_EQUALS_LINE" in text
        assert "\n\n" in text                      # 空行保留
        # 结尾恰好一个换行
        assert text.endswith("\n") and not text.endswith("\n\n")
        # 明文备份在回验通过后删除，临时目录不残留文件
        assert not (env_file.parent / ".env.bak").exists()
        assert sorted(p.name for p in env_file.parent.iterdir()) == [
            ".env", ".secret.key"]
        # 加密/解密往返：写入前加密一次、回验时解密还原原明文
        assert fake_secrets.encrypt_calls == list(SECRETS.values())
        assert fake_secrets.decrypted_plain == list(SECRETS.values())
        assert fake_secrets.key_created == 1       # 进入流程前确保密钥存在
        # 回读验证：写盘后重新 load_dotenv 一次
        assert fake_dotenv == [env_file, env_file]
        out = capsys.readouterr().out
        assert "已加密 4 个字段 → .env" in out
        assert "回验通过，明文备份已删除" in out
        assert "请妥善保管 .secret.key" in out

    def test_backup_is_named_env_bak(self, env_file, fake_secrets, fake_dotenv,
                                     clean_env):
        """回验期间必须存在 <文件名>.bak 明文备份，且不含旧的 .env.env.bak。"""
        env_file.write_text(SAMPLE_ENV, encoding="utf-8")

        ec.encrypt_all()

        names = fake_secrets.backup_snapshot_names
        assert ".env.bak" in names
        assert ".env" in names
        assert not any(name == ".env.env.bak" for name in names)
        assert not any(name.startswith(".env.env") for name in names)
        # 备份内容是加密前的明文
        assert "BIP_PASSWORD=plain123" in fake_secrets.backup_snapshot_text

    def test_no_plaintext_left_short_circuits(self, env_file, fake_secrets,
                                              fake_dotenv, clean_env, capsys):
        encrypted_lines = [f"{k}={fake_secrets.encrypt_value('s-' + k)}"
                           for k in ec.SENSITIVE_KEYS]
        content = "# 全部已加密\n" + "\n".join(encrypted_lines) + "\n"
        env_file.write_text(content, encoding="utf-8")
        fake_secrets.encrypt_calls.clear()

        ec.encrypt_all()

        # 文件一个字节都没动，也不生成备份
        assert env_file.read_text(encoding="utf-8") == content
        assert not (env_file.parent / ".env.bak").exists()
        assert fake_secrets.encrypt_calls == []
        assert fake_secrets.decrypt_calls == []   # 未进入回验
        assert fake_dotenv == [env_file]          # 只加载过一次
        assert "所有敏感字段已处于加密状态，无需操作。" in capsys.readouterr().out

    def test_empty_sensitive_value_skipped(self, env_file, fake_secrets,
                                           fake_dotenv, clean_env, capsys):
        env_file.write_text(
            "BIP_USERNAME=bob\nPASSWORD=\nUSERNAME=   \n", encoding="utf-8")

        ec.encrypt_all()

        text = env_file.read_text(encoding="utf-8")
        values = _parse_env_text(text)
        assert values["BIP_USERNAME"].startswith("ENC:")
        assert values["PASSWORD"] == ""
        assert values["USERNAME"] == ""          # 纯空白等价于空值
        assert fake_secrets.encrypt_calls == ["bob"]
        assert fake_secrets.decrypted_plain == ["bob"]
        assert "已加密 1 个字段" in capsys.readouterr().out

    def test_whitespace_normalized(self, env_file, fake_secrets, fake_dotenv,
                                   clean_env):
        env_file.write_text("  PASSWORD =  spacey  \n", encoding="utf-8")

        ec.encrypt_all()

        lines = env_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        assert lines[0].startswith("PASSWORD=ENC:")
        assert " " not in lines[0]
        # 加密用的是 strip 之后的原值
        assert fake_secrets.encrypt_calls == ["spacey"]
        assert fake_secrets.decrypted_plain == ["spacey"]

    def test_commented_key_and_invalid_lines_preserved(self, env_file,
                                                       fake_secrets, fake_dotenv,
                                                       clean_env):
        env_file.write_text(
            "# PASSWORD=commented-out\n"
            "JUST_A_FLAG\n"
            "PASSWORD=real\n"
            "\t\n",
            encoding="utf-8")

        ec.encrypt_all()

        text = env_file.read_text(encoding="utf-8")
        assert text.startswith("# PASSWORD=commented-out\n")
        assert "JUST_A_FLAG\n" in text
        assert "PASSWORD=ENC:" in text
        assert fake_secrets.encrypt_calls == ["real"]

    def test_already_encrypted_key_not_reencrypted(self, env_file, fake_secrets,
                                                   fake_dotenv, clean_env):
        existing = fake_secrets.encrypt_value("old")
        env_file.write_text(
            f"BIP_PASSWORD={existing}\nPASSWORD=plain2\n", encoding="utf-8")
        fake_secrets.encrypt_calls.clear()

        ec.encrypt_all()

        text = env_file.read_text(encoding="utf-8")
        assert f"BIP_PASSWORD={existing}\n" in text   # 原样保留
        assert "PASSWORD=ENC:" in text
        assert fake_secrets.encrypt_calls == ["plain2"]
        assert not (env_file.parent / ".env.bak").exists()

    def test_case_sensitive_key_match(self, env_file, fake_secrets, fake_dotenv,
                                      clean_env):
        """键名匹配大小写敏感：小写 password 不在清单内，保持明文。"""
        env_file.write_text("password=lower\nPASSWORD=upper\n", encoding="utf-8")

        ec.encrypt_all()

        text = env_file.read_text(encoding="utf-8")
        assert "password=lower\n" in text
        assert "PASSWORD=ENC:" in text
        assert fake_secrets.encrypt_calls == ["upper"]

    def test_key_file_written_in_tmp_only(self, env_file, fake_secrets,
                                          fake_dotenv, clean_env):
        """密钥绝不能写进仓库根目录。"""
        env_file.write_text("PASSWORD=plain123\n", encoding="utf-8")
        ec.encrypt_all()
        assert fake_secrets.key_file.parent == env_file.parent
        assert not (ROOT / ".secret.key.bak").exists()


class TestEncryptAllVerificationFailure:
    """回读验证失败：从备份恢复明文并 exit(1)。"""

    def test_decrypt_exception_restores_and_exits(self, env_file, fake_secrets,
                                                  fake_dotenv, clean_env, capsys):
        env_file.write_text(SAMPLE_ENV, encoding="utf-8")
        fake_secrets.decrypt_raises = True

        with pytest.raises(SystemExit) as exc:
            ec.encrypt_all()

        assert exc.value.code == 1
        # .env 被完整恢复为加密前的明文
        assert env_file.read_text(encoding="utf-8") == SAMPLE_ENV
        # 明文备份保留，便于人工排查
        backup = env_file.parent / ".env.bak"
        assert backup.exists()
        assert backup.read_text(encoding="utf-8") == SAMPLE_ENV
        out = capsys.readouterr().out
        assert "回验解密失败" in out
        assert "已从备份恢复原文件" in out

    def test_empty_decrypt_restores_and_exits(self, env_file, fake_secrets,
                                              fake_dotenv, clean_env, capsys):
        env_file.write_text(SAMPLE_ENV, encoding="utf-8")
        fake_secrets.decrypt_returns_empty = True

        with pytest.raises(SystemExit) as exc:
            ec.encrypt_all()

        assert exc.value.code == 1
        assert env_file.read_text(encoding="utf-8") == SAMPLE_ENV
        assert (env_file.parent / ".env.bak").exists()
        assert "回验解密失败" in capsys.readouterr().out

    def test_partial_failure_identifies_bad_key(self, env_file, fake_secrets,
                                                fake_dotenv, clean_env, capsys):
        """只有第 2 个敏感字段解密失败时，错误信息要指出具体字段。"""
        env_file.write_text(SAMPLE_ENV, encoding="utf-8")
        fake_secrets.decrypt_raise_on_calls = {2}   # BIP_USERNAME

        with pytest.raises(SystemExit) as exc:
            ec.encrypt_all()

        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "BIP_USERNAME" in out
        assert "PASSWORD" not in out.split("回验解密失败")[1]
        # 其余字段也一并回滚，避免留下半加密状态
        assert env_file.read_text(encoding="utf-8") == SAMPLE_ENV
        assert (env_file.parent / ".env.bak").exists()

    def test_failure_keeps_backup_in_same_dir(self, env_file, fake_secrets,
                                              fake_dotenv, clean_env):
        """恢复失败路径下备份仍在 .env 同目录，命名仍是 .env.bak。"""
        env_file.write_text(SAMPLE_ENV, encoding="utf-8")
        fake_secrets.decrypt_raises = True
        with pytest.raises(SystemExit):
            ec.encrypt_all()
        assert (env_file.parent / ".env.bak").exists()
        assert not any(p.name.startswith(".env.env")
                       for p in env_file.parent.iterdir())


# ---------------------------------------------------------------------------
# main() 命令行路由
# ---------------------------------------------------------------------------

class TestMainRouting:
    """--check / --key / --harden / --dpapi / --no-dpapi 路由。"""

    def test_no_args_shows_banner_and_cancels(self, argv, monkeypatch, capsys):
        argv()
        _answer(monkeypatch, "n")
        check, encrypt = MagicMock(), MagicMock()
        monkeypatch.setattr(ec, "check_status", check)
        monkeypatch.setattr(ec, "encrypt_all", encrypt)

        ec.main()

        out = capsys.readouterr().out
        assert "凭据加密工具" in out
        assert "=" * 50 in out
        assert "已取消。" in out
        check.assert_called_once()
        encrypt.assert_not_called()

    @pytest.mark.parametrize("answer", ["y", "Y", " y "])
    def test_confirm_encrypts(self, argv, monkeypatch, answer):
        argv()
        _answer(monkeypatch, answer)
        check, encrypt = MagicMock(), MagicMock()
        monkeypatch.setattr(ec, "check_status", check)
        monkeypatch.setattr(ec, "encrypt_all", encrypt)

        ec.main()

        check.assert_called_once()
        encrypt.assert_called_once()

    @pytest.mark.parametrize("answer", ["", "n", "N", "no"])
    def test_decline_or_empty_cancels(self, argv, monkeypatch, answer, capsys):
        argv()
        _answer(monkeypatch, answer)
        monkeypatch.setattr(ec, "check_status", MagicMock())
        encrypt = MagicMock()
        monkeypatch.setattr(ec, "encrypt_all", encrypt)

        ec.main()

        assert "已取消。" in capsys.readouterr().out
        encrypt.assert_not_called()

    def test_check_flag(self, argv, monkeypatch):
        argv("--check")
        check, encrypt = MagicMock(), MagicMock()
        monkeypatch.setattr(ec, "check_status", check)
        monkeypatch.setattr(ec, "encrypt_all", encrypt)

        ec.main()

        check.assert_called_once()
        encrypt.assert_not_called()

    def test_check_flag_wins_over_key(self, argv, monkeypatch, fake_secrets):
        """--check 优先级最高，且不应触发密钥创建。"""
        argv("--check", "--key")
        monkeypatch.setattr(ec, "check_status", MagicMock())

        ec.main()

        assert fake_secrets.key_created == 0

    def test_key_flag(self, argv, monkeypatch, fake_secrets, capsys):
        argv("--key")

        ec.main()

        out = capsys.readouterr().out
        assert f"密钥文件: {fake_secrets.key_file}" in out
        assert out.strip().endswith(".secret.key")
        assert fake_secrets.key_created == 1
        assert fake_secrets.key_file.exists()

    def test_harden_flag_all_targets(self, argv, monkeypatch, fake_secrets,
                                     capsys):
        fake_secrets.key_file.write_bytes(b"k")
        fake_secrets.dpapi_key_file.write_bytes(b"d")
        argv("--harden")

        ec.main()

        out = capsys.readouterr().out
        assert fake_secrets.key_created == 1
        assert fake_secrets.hardened == [
            fake_secrets.dpapi_key_file, fake_secrets.key_file]
        assert "权限收紧 .secret.key.dpapi: 成功（仅当前用户可读）" in out
        assert "权限收紧 .secret.key: 成功（仅当前用户可读）" in out

    def test_harden_flag_failure_message(self, argv, monkeypatch, fake_secrets,
                                         capsys):
        fake_secrets.key_file.write_bytes(b"k")
        fake_secrets.harden_result = False
        argv("--harden")

        ec.main()

        out = capsys.readouterr().out
        assert "权限收紧 .secret.key: 失败，见日志" in out
        assert ".secret.key.dpapi" not in out

    def test_harden_skips_missing_dpapi_key(self, argv, monkeypatch,
                                            fake_secrets, capsys):
        """只有明文密钥存在时，只收紧这一个文件。"""
        fake_secrets.key_file.write_bytes(b"k")
        argv("--harden")

        ec.main()

        out = capsys.readouterr().out
        assert "权限收紧 .secret.key: 成功（仅当前用户可读）" in out
        assert ".dpapi" not in out
        assert fake_secrets.hardened == [fake_secrets.key_file]

    def test_dpapi_flag(self, argv, monkeypatch, fake_secrets, capsys):
        argv("--dpapi")

        ec.main()

        out = capsys.readouterr().out
        assert "密钥已升级为 DPAPI 保护: .secret.key.dpapi" in out
        assert "已绑定本机+当前账户" in out
        assert fake_secrets.key_created == 1
        assert fake_secrets.dpapi_key_file.exists()
        assert not fake_secrets.key_file.exists()

    def test_no_dpapi_flag(self, argv, monkeypatch, fake_secrets, capsys):
        argv("--no-dpapi")

        ec.main()

        out = capsys.readouterr().out
        assert "已恢复明文密钥文件: .secret.key" in out
        assert fake_secrets.key_file.exists()
        assert not fake_secrets.dpapi_key_file.exists()

    def test_harden_wins_over_dpapi(self, argv, monkeypatch, fake_secrets,
                                    capsys):
        fake_secrets.key_file.write_bytes(b"k")
        argv("--harden", "--dpapi")

        ec.main()

        out = capsys.readouterr().out
        assert "权限收紧" in out
        assert "DPAPI 保护" not in out
        assert not fake_secrets.dpapi_key_file.exists()
