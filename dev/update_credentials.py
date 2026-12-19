r"""交互式更新 .env 登录凭据（密码不回显）- dev/update_credentials.py

用户自己运行（双击 dev\update_credentials.bat），输入新的用户名/密码，
自动以 ENC: 加密写入 .env。脚本不会显示密码，也不会记录到任何日志。

注意：本文件含 Windows 路径的 docstring 必须用 r-string（\u 会被当 Unicode 转义解析）。
"""
from __future__ import annotations

import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ENV_FILE = ROOT / ".env"
SENSITIVE = ["USERNAME", "PASSWORD"]


def main() -> int:
    from secrets_manager import encrypt_value, _get_or_create_key

    print("=" * 50)
    print("  更新 .env 登录凭据（加密保存）")
    print("=" * 50)
    print(f"目标文件: {ENV_FILE}")
    print("说明: 输入的密码不会回显到屏幕，也不会写入任何日志。\n")

    username = input("新用户名（直接回车=保持不变）: ").strip()
    password = getpass.getpass("新密码（直接回车=保持不变）: ")

    if not username and not password:
        print("未输入任何内容，退出。")
        return 0

    _get_or_create_key()

    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if "=" in stripped and not stripped.startswith("#"):
            key = stripped.split("=", 1)[0].strip()
            if key == "USERNAME" and username:
                new_lines.append(f"USERNAME={encrypt_value(username)}")
                print(f"  已更新并加密: USERNAME")
                continue
            if key == "PASSWORD" and password:
                new_lines.append(f"PASSWORD={encrypt_value(password)}")
                print("  已更新并加密: PASSWORD")
                continue
        new_lines.append(line)

    backup = ENV_FILE.with_suffix(".env.bak")
    backup.write_text(ENV_FILE.read_text(encoding="utf-8"), encoding="utf-8")
    ENV_FILE.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    print(f"\n完成。原文件已备份为 {backup.name}（确认程序可登录后可删除）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
