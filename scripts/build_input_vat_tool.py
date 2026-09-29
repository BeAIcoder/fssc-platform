"""一键打包「进项抵扣对账工具」为 瘦身 exe + 整合浏览器。

交付形态：
  dist/进项抵扣对账工具/
  ├── 进项抵扣对账工具.exe     # 单文件 exe（代码+依赖内嵌）
  ├── browsers/                # Playwright Chromium（已整合，离线可用）
  ├── .env                     # 登录凭据（ENC: 自项目 .env 带出）+ 门户/FSSC 地址
  └── 启动进项抵扣对账工具.bat  # 双击启动（与源码模式一致的入口）

浏览器直接复制进交付物（避免首次运行联网下载受网络限制）。
若 browsers/ 缺失，GUI 仍会尝试从国内镜像自动下载作为兜底。

用法：
  python scripts/build_input_vat_tool.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPEC = PROJECT_ROOT / "InputVatTool.spec"
DIST_DIR = PROJECT_ROOT / "dist" / "进项抵扣对账工具"

EXE_NAME = "进项抵扣对账工具.exe"

# 交付 .env 内容（凭据以 ENC: 加密形式从项目 .env 原样带出；地址取自项目 .env）
DIST_ENV_TEMPLATE = (
    "PORTAL_URL={portal}\n"
    "FSSC_BASE_URL={fssc}\n"
    "USERNAME={user}\n"
    "PASSWORD={pwd}\n"
)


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


def _read_project_env_value(key: str) -> str:
    """从项目 .env 读取非敏感配置值（URL 等），凭据字段跳过。"""
    env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        return ""
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return ""


def main() -> int:
    print("=" * 60)
    print("  进项抵扣对账工具 - 瘦身单 exe 打包")
    print("=" * 60)

    try:
        import PyInstaller  # type: ignore[import-unused]
        assert PyInstaller
    except ImportError:
        print("[错误] 未安装 pyinstaller。请执行: pip install pyinstaller")
        return 1

    # Step 0: 停掉可能占用 dist 文件的旧 exe（文件锁）
    subprocess.run(["taskkill", "/F", "/IM", EXE_NAME],
                   capture_output=True)

    # Step 1: PyInstaller onefile
    if not run_step("PyInstaller 打包（onefile）",
                    [sys.executable, "-m", "PyInstaller", str(SPEC)]):
        return 1

    # Step 1.5: 移动 exe 到交付目录
    src_exe = PROJECT_ROOT / "dist" / EXE_NAME
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    if src_exe.exists():
        shutil.move(str(src_exe), str(DIST_DIR / EXE_NAME))
        print(f"[info] exe 已移动到 {DIST_DIR / EXE_NAME}")
    else:
        print(f"[错误] 未找到打包产物 {src_exe}")
        return 1

    # Step 2: 复制浏览器到 exe 同级 browsers/
    browsers_dir = DIST_DIR / "browsers"
    if not run_step(
        "复制 Playwright Chromium 到 browsers/",
        [sys.executable, str(PROJECT_ROOT / "scripts" / "bundle_browser.py"),
         str(browsers_dir)],
    ):
        print("[警告] 浏览器复制失败，exe 启动时将尝试从国内镜像自动下载")

    # Step 3: 生成交付 .env（凭据以 ENC: 形式从项目 .env 带出，地址同）
    portal = _read_project_env_value("PORTAL_URL")
    fssc = _read_project_env_value("FSSC_BASE_URL")
    user = _read_project_env_value("USERNAME")
    pwd = _read_project_env_value("PASSWORD")
    if portal and fssc and user and pwd:
        (DIST_DIR / ".env").write_text(
            DIST_ENV_TEMPLATE.format(portal=portal, fssc=fssc, user=user,
                                     pwd=pwd),
            encoding="utf-8")
        print("[info] 已生成交付 .env（凭据 ENC: 自项目 .env 带出，"
              "需与 .secret.key 成对携带）")
    else:
        print("[警告] 项目 .env 缺少 PORTAL_URL/FSSC_BASE_URL/USERNAME/PASSWORD，"
              "未生成交付 .env（请在 exe 界面手动填写）")

    # Step 3.5: .secret.key 成对携带（ENC: 凭据解密必需）
    secret_key = PROJECT_ROOT / ".secret.key"
    if secret_key.exists():
        shutil.copy2(str(secret_key), str(DIST_DIR / ".secret.key"))
        print("[info] 已复制 .secret.key（与交付 .env 成对）")
    else:
        print("[警告] 项目根未找到 .secret.key——交付包凭据将无法解密，"
              "请在界面手动输入账号密码")

    # Step 4: 复制一键启动 bat（ASCII 内容，通配启动目录内唯一 exe，
    # 避免中文 exe 名写入 GBK 控制台 bat 出现乱码）
    launcher = DIST_DIR / "启动进项抵扣对账工具.bat"
    launcher.write_text(
        "@echo off\n"
        "cd /d \"%~dp0\"\n"
        "for %%F in (\"%~dp0*.exe\") do start \"\" \"%%F\"\n",
        encoding="ascii",
    )
    print(f"[info] 已生成 {launcher}")

    # Step 5: 摘要
    print("\n" + "=" * 60)
    print("  打包完成（浏览器已整合到 browsers/，无需联网下载）")
    print(f"  输出目录: {DIST_DIR}")
    if DIST_DIR.exists():
        exe = DIST_DIR / EXE_NAME
        if exe.exists():
            print(f"  exe: {exe.name} ({exe.stat().st_size / 1024 / 1024:.0f} MB)")
        if browsers_dir.exists():
            size = sum(f.stat().st_size for f in browsers_dir.rglob("*")
                       if f.is_file())
            print(f"  browsers/: {size / 1024 / 1024:.0f} MB（已整合，离线可用）")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
