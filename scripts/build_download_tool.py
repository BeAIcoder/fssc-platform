"""一键打包「待付池会计付款单下载工具」为 瘦身 exe + 整合浏览器。

交付形态：
  dist/付款单下载工具/
  ├── 付款单下载工具.exe     # 单文件 exe（代码+依赖内嵌，~160MB）
  └── browsers/              # Playwright Chromium（已整合，~640MB，离线可用）

浏览器直接复制进交付物（避免首次运行联网下载受网络限制）。
若 browsers/ 缺失（如只分发 exe），GUI 仍会尝试从国内镜像自动下载作为兜底。

用法：
  python scripts/build_download_tool.py

前置条件：
  - pip install pyinstaller
  - playwright install chromium（打包机已装，供复制）
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPEC = PROJECT_ROOT / "DownloadTool.spec"
DIST_DIR = PROJECT_ROOT / "dist" / "付款单下载工具"


def run_step(desc: str, cmd: list[str]) -> bool:
    print(f"\n{'=' * 60}")
    print(f"  {desc}")
    print(f"  命令: {' '.join(cmd)}")
    print(f"{'=' * 60}")
    result = subprocess.run(cmd, cwd=PROJECT_ROOT)
    if result.returncode != 0:
        print(f"\n[失败] {desc} (code={result.returncode})")
        return False
    return True


def main() -> int:
    print("=" * 60)
    print("  待付池会计付款单下载工具 - 瘦身单 exe 打包")
    print("=" * 60)

    # Step 0: 检查依赖
    try:
        import PyInstaller  # type: ignore[import-unused]
        assert PyInstaller  # 确保引用，避免pyflakes误报
    except ImportError:
        print("[错误] 未安装 pyinstaller。请执行: pip install pyinstaller")
        return 1

    # Step 1: PyInstaller onefile（exe 输出到 dist/ 根目录）
    if not run_step("PyInstaller 打包（onefile）", [sys.executable, "-m", "PyInstaller", str(SPEC)]):
        return 1

    # Step 1.5: 将 exe 移动到交付目录
    exe_name = "付款单下载工具.exe"
    src_exe = PROJECT_ROOT / "dist" / exe_name
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    if src_exe.exists():
        try:
            shutil.move(str(src_exe), str(DIST_DIR / exe_name))
            print(f"[info] exe 已移动到 {DIST_DIR / exe_name}")
        except Exception as e:
            print(f"[错误] 移动 exe 失败: {e}")
            return 1
    else:
        print(f"[错误] 未找到打包产物 {src_exe}")
        return 1

    # Step 2: 复制浏览器到 exe 同级 browsers/（整合进交付物，避免首次运行联网下载）
    # 使用 bundle_browser.py（已修复：同时复制 chromium + headless shell 且版本匹配）
    browsers_dir = DIST_DIR / "browsers"
    if not run_step(
        "复制 Playwright Chromium 到 browsers/",
        [sys.executable, str(PROJECT_ROOT / "scripts" / "bundle_browser.py"), str(browsers_dir)],
    ):
        # 浏览器复制失败不影响 exe 生成，但给出提示（GUI 有镜像下载兜底）
        print("[警告] 浏览器复制失败，exe 启动时将尝试从国内镜像自动下载")

    # Step 3: 复制 .env 与 .secret.key（如存在）
    for fname in [".env", ".secret.key"]:
        src = PROJECT_ROOT / fname
        if src.exists():
            try:
                shutil.copy2(src, DIST_DIR / fname)
                print(f"[info] 已复制 {fname} → {DIST_DIR / fname}")
            except Exception as e:
                print(f"[警告] 复制 {fname} 失败: {e}")

    # Step 4: 摘要
    print("\n" + "=" * 60)
    print("  打包完成（浏览器已整合到 browsers/，无需联网下载）")
    print(f"  输出目录: {DIST_DIR}")
    if DIST_DIR.exists():
        exe = list(DIST_DIR.glob("*.exe"))
        if exe:
            size_mb = exe[0].stat().st_size / 1024 / 1024
            print(f"  exe: {exe[0].name} ({size_mb:.0f} MB)")
        browsers = DIST_DIR / "browsers"
        if browsers.exists():
            size_mb = sum(f.stat().st_size for f in browsers.rglob("*") if f.is_file()) / 1024 / 1024
            print(f"  browsers/: {size_mb:.0f} MB（已整合，离线可用）")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
