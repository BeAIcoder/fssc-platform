"""将 Playwright Chromium 浏览器复制到打包输出目录。

用法：
  python scripts/bundle_browser.py dist/FsscPlatform/browsers

原理：
  Playwright 将浏览器安装在 PLAYWRIGHT_BROWSERS_PATH（默认 %LOCALAPPDATA%/ms-playwright）。
  本脚本找到已安装的 chromium 目录，整体复制到目标路径。
  打包后的 EXE 通过设置 PLAYWRIGHT_BROWSERS_PATH 环境变量指向该目录来定位浏览器。

打包完整流程：
  1. pyinstaller FsscPlatform.spec
  2. python scripts/bundle_browser.py dist/FsscPlatform/browsers
  3. 复制 .env 和 .secret.key 到 dist/FsscPlatform/
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def find_playwright_browsers_path() -> Path:
    """定位 Playwright 浏览器安装目录。"""
    # 优先使用环境变量
    env_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env_path:
        p = Path(env_path)
        if p.exists():
            return p

    # 尝试通过 playwright 内部 API 获取（当前仅用默认路径，保留try结构以备扩展）
    try:
        # playwright 1.40+ 的浏览器路径逻辑可通过 compute_driver_executable() 获取
        # 但更可靠的方式是直接查默认路径
        pass
    except Exception:
        pass

    # Windows 默认路径
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        default = Path(local_app_data) / "ms-playwright"
        if default.exists():
            return default

    # macOS 默认路径
    home = Path.home()
    mac_default = home / "Library" / "Caches" / "ms-playwright"
    if mac_default.exists():
        return mac_default

    # Linux 默认路径
    linux_default = home / ".cache" / "ms-playwright"
    if linux_default.exists():
        return linux_default

    return Path("")


def find_chromium_dir(browsers_path: Path) -> Path | None:
    """在浏览器目录中找到 chromium 子目录（取最新版本）。"""
    chromium_dirs = sorted(
        browsers_path.glob("chromium-*"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if chromium_dirs:
        return chromium_dirs[0]
    # 也可能叫 chromium_headless_shell-*
    headless_dirs = sorted(
        browsers_path.glob("chromium_headless_shell-*"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return headless_dirs[0] if headless_dirs else None


def required_revisions() -> set[str]:
    """读取 playwright 所需浏览器版本号（如 chromium-1223 的 1223）。

    无头模式使用 chromium_headless_shell-{rev}，有头模式使用 chromium-{rev}，
    版本号必须与 playwright 内置 browsers.json 一致，否则 exe 运行时报
    "Executable doesn't exist" 错误。

    Returns:
        需要的 revision 集合（如 {"1223"}），读取失败返回空集。
    """
    try:
        import json
        import playwright
        from pathlib import Path
        p = Path(playwright.__file__).parent
        for bp in (p / "driver" / "package" / "browsers.json", p / "browsers.json"):
            if bp.exists():
                data = json.loads(bp.read_text(encoding="utf-8"))
                return {
                    str(b.get("revision"))
                    for b in data.get("browsers", [])
                    if b.get("name") in ("chromium", "chromium-headless-shell")
                }
    except Exception:
        pass
    return set()


def _copy_browser_dir(browsers_path: Path, target: Path, pattern: str, rev: str | None) -> list[Path]:
    """复制符合版本要求的浏览器目录到目标 browsers/。

    优先复制指定 rev 的目录（playwright 实际需要），无匹配时取最新。

    Args:
        browsers_path: 源 ms-playwright 目录。
        target: 目标 browsers 目录。
        pattern: 目录名模式，如 "chromium-*" / "chromium_headless_shell-*"。
        rev: 需要的 revision；为 None 或未匹配时取最新。

    Returns:
        复制的目标目录列表。
    """
    candidates = sorted(
        browsers_path.glob(pattern),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return []
    chosen = candidates[0]
    if rev:
        exact = [c for c in candidates if c.name.endswith(rev)]
        if exact:
            chosen = exact[0]
    dest = target / chosen.name
    if dest.exists():
        shutil.rmtree(dest)
    target.mkdir(parents=True, exist_ok=True)
    shutil.copytree(chosen, dest)
    return [dest]


def main():
    if len(sys.argv) < 2:
        print("用法: python scripts/bundle_browser.py <目标目录>")
        print("示例: python scripts/bundle_browser.py dist/FsscPlatform/browsers")
        sys.exit(1)

    target = Path(sys.argv[1]).resolve()

    # 定位浏览器
    browsers_path = find_playwright_browsers_path()
    if not browsers_path or not browsers_path.exists():
        print("[错误] 未找到 Playwright 浏览器目录。")
        print("  请确认已执行: playwright install chromium")
        print("  或设置环境变量 PLAYWRIGHT_BROWSERS_PATH")
        sys.exit(1)

    # 确定需要复制的版本（headless shell 与 chromium 必须同版本，否则 exe 无头模式报错）
    revs = required_revisions()
    rev = sorted(revs)[-1] if revs else None
    print(f"[info] playwright 需要 revision: {revs if revs else '(未知)'}")

    # 复制 chromium（有头模式）与 chromium_headless_shell（无头模式）
    copied_dirs = []
    chromium_dirs = _copy_browser_dir(browsers_path, target, "chromium-*", rev)
    copied_dirs += chromium_dirs
    headless_dirs = _copy_browser_dir(browsers_path, target, "chromium_headless_shell-*", rev)
    copied_dirs += headless_dirs

    if not copied_dirs:
        print("[错误] 在浏览器目录中未找到 chromium / chromium_headless_shell。")
        print("  请执行: playwright install chromium")
        sys.exit(1)

    # 裁剪各 chromium 目录的 locales：只保留中文和英文（省 ~42MB）
    for dest in copied_dirs:
        for base in ("chrome-win64", "chrome-win", "chrome-linux"):
            locales_dir = dest / base / "locales"
            if locales_dir.exists():
                keep = {"zh.pak", "zh-CN.pak", "zh-TW.pak", "en.pak", "en-US.pak", "en-GB.pak"}
                removed = 0
                for pak in locales_dir.glob("*.pak"):
                    if pak.name not in keep:
                        pak.unlink()
                        removed += 1
                if removed:
                    print(f"[info] 裁剪 locales ({dest.name}): 删除 {removed} 个非中英文语言包 (省 ~{removed * 0.2:.0f}MB)")

    # 验证：至少存在一个可执行文件
    exe_candidates = []
    for dest in copied_dirs:
        exe_candidates += [
            dest / "chrome-win" / "chrome.exe",
            dest / "chrome-win64" / "chrome.exe",
            dest / "chrome-linux" / "chrome",
            dest / "chrome-mac" / "Chromium.app",
        ]
    found = any(p.exists() for p in exe_candidates)
    if found:
        size_mb = sum(f.stat().st_size for f in target.rglob("*") if f.is_file()) / 1024 / 1024
        print(f"[成功] 浏览器已复制 ({size_mb:.0f} MB)")
        for d in copied_dirs:
            print(f"  路径: {d}")
    else:
        print("[警告] 浏览器已复制但未找到可执行文件，请检查目录结构。")

    # 写入标记文件（供 EXE 启动时验证）
    marker = target / ".browsers_ready"
    names = ",".join(d.name for d in copied_dirs)
    marker.write_text(f"dirs={names}\nrevision={rev or ''}\n", encoding="utf-8")
    print(f"[info] 标记文件: {marker}")


if __name__ == "__main__":
    main()
