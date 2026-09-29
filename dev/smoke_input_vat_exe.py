# -*- coding: utf-8 -*-
"""进项抵扣对账工具 EXE 冒烟验证 - dev/smoke_input_vat_exe.py
=========================================================

启动 dist 交付包内的 GUI exe，等待解压+窗口初始化，确认进程存活后清理。
PyInstaller onefile 为父 bootloader + 子进程两个进程，按 exe 名整组核对/清理。

用法：dev/run_smoke_input_vat_exe.bat
"""

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "进项抵扣对账工具" / "进项抵扣对账工具.exe"
EXE_NAME = "进项抵扣对账工具.exe"


def list_procs() -> list[str]:
    out = subprocess.run(["tasklist"], capture_output=True).stdout.decode(
        "gbk", errors="replace")
    return [ln.strip() for ln in out.splitlines() if EXE_NAME in ln]


def main() -> int:
    if not EXE.exists():
        print(f"[失败] 未找到 {EXE}")
        return 1
    print(f"[启动] {EXE}")
    proc = subprocess.Popen([str(EXE)], cwd=str(EXE.parent))
    time.sleep(20)  # onefile 解压 + tkinter 初始化
    procs = list_procs()
    print(f"[核对] {EXE_NAME} 进程 {len(procs)} 个（onefile 父+子=2 属正常）")
    for p in procs:
        print("   ", p[:90])
    ok = len(procs) >= 1
    # 清理：按 exe 名整组结束（父+子）
    subprocess.run(["taskkill", "/F", "/IM", EXE_NAME], capture_output=True)
    time.sleep(2)
    leftover = list_procs()
    print(f"[清理] 残留进程 {len(leftover)} 个")
    print("[结果]", "PASS - GUI exe 可正常启动" if ok and not leftover
          else ("PASS(带残留)" if ok else "FAIL - exe 启动后无进程（闪退）"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
