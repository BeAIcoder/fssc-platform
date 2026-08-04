"""一键打包脚本：构建 FsscPlatform onedir 分发包。

用法：
  python scripts/build_exe.py

流程：
  1. 运行 pytest 确认代码健康
  2. pyinstaller FsscPlatform.spec（onedir 模式）
  3. 复制 Playwright Chromium 到 dist/FsscPlatform/browsers/
  4. 复制 .env 和 .secret.key（如存在）
  5. 输出打包摘要

前置条件：
  - pip install pyinstaller
  - playwright install chromium
  - .env 中凭据已加密（python encrypt_credentials.py）
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = PROJECT_ROOT / "dist" / "FsscPlatform"


def run_step(desc: str, cmd: list[str], **kwargs) -> bool:
    """执行一个步骤，返回是否成功。"""
    print(f"\n{'='*60}")
    print(f"  {desc}")
    print(f"  命令: {' '.join(cmd)}")
    print(f"{'='*60}")
    result = subprocess.run(cmd, cwd=PROJECT_ROOT, **kwargs)
    if result.returncode != 0:
        print(f"\n[失败] {desc} (code={result.returncode})")
        return False
    return True


def main():
    print("=" * 60)
    print("  FSSC 财务自动化平台 - onedir 打包")
    print("=" * 60)

    # Step 0: 检查 pyinstaller
    try:
        import PyInstaller  # type: ignore[import-unused] — 检查是否安装
        assert PyInstaller  # 确保引用，避免pyflakes误报
    except ImportError:
        print("[错误] 未安装 PyInstaller。请执行: pip install pyinstaller")
        sys.exit(1)

    # Step 1: 运行测试
    if not run_step("Step 1/5: 运行测试", [sys.executable, "-m", "pytest", "-q", "-x"]):
        print("\n[中止] 测试未通过，不继续打包。")
        sys.exit(1)

    # Step 2: PyInstaller 打包
    if not run_step("Step 2/5: PyInstaller 打包", [sys.executable, "-m", "PyInstaller", "FsscPlatform.spec", "--noconfirm"]):
        print("\n[中止] PyInstaller 打包失败。")
        sys.exit(1)

    # Step 3: 复制浏览器
    if not run_step("Step 3/5: 复制 Playwright Chromium",
                    [sys.executable, str(PROJECT_ROOT / "scripts" / "bundle_browser.py"),
                     str(DIST_DIR / "browsers")]):
        print("\n[警告] 浏览器复制失败。BIP 打印阶段将不可用，但其余 stage 正常。")

    # Step 4: 复制配置文件
    print(f"\n{'='*60}")
    print("  Step 4/5: 复制配置文件")
    print(f"{'='*60}")
    env_file = PROJECT_ROOT / ".env"
    key_file = PROJECT_ROOT / ".secret.key"
    if env_file.exists():
        shutil.copy2(env_file, DIST_DIR / ".env")
        print(f"  [ok] .env -> {DIST_DIR / '.env'}")
    else:
        print("  [skip] .env 不存在（需手动创建）")
    if key_file.exists():
        shutil.copy2(key_file, DIST_DIR / ".secret.key")
        print(f"  [ok] .secret.key -> {DIST_DIR / '.secret.key'}")
    else:
        print("  [skip] .secret.key 不存在（凭据未加密或密钥丢失）")

    # Step 5: 摘要
    print(f"\n{'='*60}")
    print("  Step 5/5: 打包摘要")
    print(f"{'='*60}")
    if DIST_DIR.exists():
        total_size = sum(f.stat().st_size for f in DIST_DIR.rglob("*") if f.is_file())
        print(f"  输出目录: {DIST_DIR}")
        print(f"  总大小:   {total_size / 1024 / 1024:.0f} MB")
        exe_path = DIST_DIR / "FsscPlatform.exe"
        if exe_path.exists():
            print(f"  可执行文件: {exe_path}")
        print("\n  使用方式:")
        print(f"    cd {DIST_DIR}")
        print("    FsscPlatform.exe --list")
        print("    FsscPlatform.exe --stage all")
        print("    FsscPlatform.exe --stage all --resume")
    else:
        print(f"  [错误] 输出目录不存在: {DIST_DIR}")
        sys.exit(1)

    print(f"\n{'='*60}")
    print("  打包完成！")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
