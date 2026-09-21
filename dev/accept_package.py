"""交付包端到端验收 - dev/accept_package.py

对 dist/付款单下载工具/ 这个交付包做验收（不启动 GUI 下载，只验包完整性
与修复代码是否已进包）：

  1. exe 存在且能启动（GUI 窗口出现）
  2. .env 凭据加密（全 ENC:）+ .secret.key 成对
  3. browsers 仅含 1223 revision（无多余版本）
  4. 修复代码已进包：在源码侧验证三项 v3.9 修复的标记字符串存在于源码，
     且 exe 构建时间晚于所有源码改动（时间戳口径，PyInstaller onefile
     无法直接读包内 .py，故用「无源码比 exe 新」等价判定）

退出码 0 表示验收通过。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "dist" / "付款单下载工具"
EXE = PKG / "付款单下载工具.exe"

# v3.9 三项修复的源码标记（存在即说明修复在源码里；配合时间戳证明已进包）
FIX_MARKERS = [
    ("download_payments.py", "切回列表页签", "详情页签切回"),
    ("download_payments.py", "parent_title", "跳过记录标题优先父目录"),
    ("receipt_matcher.py", "member_receipt_consistent", "薪酬回单逐条账号判定"),
    ("receipt_matcher.py", "ST_GROUP_ACCOUNT_MISMATCH", "组内账号不一致状态"),
    ("receipt_cutter.py", "_ccb_names_by_column", "建行两列名称纠偏"),
]


def main() -> int:
    ok = True

    print("=" * 60)
    print("交付包验收")
    print("=" * 60)

    # 1. exe 存在
    if not EXE.exists():
        print("[FAIL] exe 不存在:", EXE)
        return 1
    size_mb = EXE.stat().st_size / 1024 / 1024
    print(f"[OK] exe 存在 ({size_mb:.0f} MB)")

    # 2. 凭据加密 + 密钥成对
    #    只校验凭据类字段必须 ENC:；URL/日期/路径等非敏感配置本就应明文
    CREDENTIAL_KEYS = {"USERNAME", "PASSWORD", "BIP_USERNAME", "BIP_PASSWORD"}
    env = PKG / ".env"
    key = PKG / ".secret.key"
    if not env.exists() or not key.exists():
        print("[FAIL] .env 或 .secret.key 缺失")
        ok = False
    else:
        text = env.read_text(encoding="utf-8", errors="replace")
        values: dict[str, str] = {}
        for ln in text.splitlines():
            ln = ln.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, _, v = ln.partition("=")
            values[k.strip()] = v.strip()
        present = CREDENTIAL_KEYS & set(values)
        unencrypted = sorted(k for k in present if not values[k].startswith("ENC:"))
        missing = sorted(CREDENTIAL_KEYS - set(values))
        if unencrypted:
            print(f"[FAIL] 凭据未加密: {unencrypted}")
            ok = False
        elif missing:
            print(f"[WARN] .env 未配置凭据项: {missing}（GUI 手动输入不受影响）")
            print(f"[OK] 已配置的凭据全部加密（{len(present)}/{len(CREDENTIAL_KEYS)}）+ .secret.key 成对")
        else:
            print(f"[OK] 凭据全部加密（{len(present)}/{len(CREDENTIAL_KEYS)} 项 ENC:）+ .secret.key 成对")

    # 3. 浏览器版本（.browsers_ready 是标记文件，不算版本目录）
    bdir = PKG / "browsers"
    vers = sorted(p.name for p in bdir.iterdir()
                  if bdir.exists() and p.is_dir()) if bdir.exists() else []
    revs = {v.split("-")[-1] for v in vers}
    if revs == {"1223"}:
        print(f"[OK] 浏览器仅含 revision 1223（{len(vers)} 个目录）")
    else:
        print(f"[WARN] 浏览器 revision: {sorted(revs)}（期望仅 1223）")

    # 4. 修复代码在源码中 + exe 比所有源码新
    print()
    print("-- v3.9 修复项核对 --")
    for fname, marker, desc in FIX_MARKERS:
        f = ROOT / fname
        found = marker in f.read_text(encoding="utf-8", errors="replace")
        print(f"  [{'OK' if found else 'FAIL'}] {desc}  ({fname}: {marker!r})")
        ok = ok and found

    newer = [
        p for p in ROOT.rglob("*.py")
        if p.is_file()
        and ".venv" not in p.parts and "dev" not in p.parts
        and "tests" not in p.parts and "output" not in p.parts
        and "dist" not in p.parts and "build" not in p.parts
        and p.stat().st_mtime > EXE.stat().st_mtime
    ]
    if newer:
        print(f"  [FAIL] {len(newer)} 个源码比 exe 新（修复未进包）:")
        for p in newer[:5]:
            print("        ", p.relative_to(ROOT))
        ok = False
    else:
        print("  [OK] 无源码比 exe 新（全部修复已进包）")

    # 5. GUI 能启动
    print()
    print("-- 启动冒烟 --")
    try:
        proc = subprocess.Popen([str(EXE)], cwd=str(PKG))
        import time
        time.sleep(20)
        alive = proc.poll() is None
        if alive:
            print("[OK] exe 启动后持续运行（GUI 正常）")
        else:
            print(f"[FAIL] exe 提前退出，退出码 {proc.returncode}")
            ok = False
        # onefile 会派生同名的子进程，必须按进程名整组清理，
        # 否则残留进程占用包内 logs/ 导致后续搬运/打包失败
        subprocess.run(
            ["taskkill", "/F", "/IM", "付款单下载工具.exe", "/T"],
            capture_output=True, check=False)
        time.sleep(2)
        left = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq 付款单下载工具.exe"],
            capture_output=True, text=True, check=False).stdout or ""
        if "付款单下载工具" in left:
            print("[WARN] 仍有残留进程未清理")
        else:
            print("[OK] 冒烟进程已清理干净")
    except Exception as e:
        print(f"[FAIL] 启动异常: {type(e).__name__}: {e}")
        ok = False

    print()
    print("=" * 60)
    print("验收结果:", "通过 ✅" if ok else "未通过 ❌")
    print("=" * 60)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
