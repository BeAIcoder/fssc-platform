# -*- coding: utf-8 -*-
"""exe 黑盒冒烟测试：启动 -> 验证窗口存在 -> 验证进程存活 -> 关闭。

用法: .venv/Scripts/python.exe dev/smoke_test_exe.py
"""
import subprocess
import sys
import time
import ctypes
from ctypes import wintypes
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
EXE = PROJECT / "dist" / "付款单下载工具" / "付款单下载工具.exe"
WINDOW_TITLE = "待付池会计付款单下载工具"


def find_windows_by_title(title_prefix: str) -> list[int]:
    """枚举顶层可见窗口，返回标题以 title_prefix 开头的句柄列表。"""
    user32 = ctypes.windll.user32
    result: list[int] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def on_enum(hwnd: int, _lparam: int) -> bool:
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value.startswith(title_prefix):
                    result.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(on_enum), 0)
    return result


def list_exes_by_name(name: str) -> list[int]:
    """用 tasklist 找指定 exe 名的进程（tasklist 输出 GBK）。"""
    out = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
        capture_output=True,
    ).stdout.decode("gbk", errors="replace")
    pids = []
    for line in out.splitlines():
        if name.lower() in line.lower():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[1].isdigit():
                pids.append(int(parts[1]))
    return pids


def main() -> int:
    if not EXE.exists():
        print(f"[FAIL] exe 不存在: {EXE}")
        return 1
    print(f"[info] 启动: {EXE}")
    proc = subprocess.Popen([str(EXE)], cwd=str(EXE.parent))

    # onefile exe 要先解压 ~142MB 到临时目录；新机/杀毒软件实时扫描未签名
    # exe 时启动可能显著变慢（实测偶发 40s+），等待上限放宽到 90 秒
    found_hwnd = []
    for i in range(90):
        time.sleep(1)
        found_hwnd = find_windows_by_title(WINDOW_TITLE)
        if found_hwnd:
            print(f"[OK] GUI 窗口已出现（{i + 1}s 后），句柄: {found_hwnd}")
            break
    if not found_hwnd:
        print("[FAIL] 90 秒内未见 GUI 窗口")
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        return 1

    # 进程检查：onefile 模式正常应有父 bootloader + 子进程
    pids = list_exes_by_name(EXE.name)
    print(f"[info] exe 进程 PID: {pids}（onefile 双进程属正常）")
    if not pids:
        print("[FAIL] exe 进程不存在")
        return 1

    # 窗口再保持 3 秒确认稳定（没有启动即崩溃）
    time.sleep(3)
    still = find_windows_by_title(WINDOW_TITLE)
    if not still:
        print("[FAIL] 窗口出现后又消失（疑似启动崩溃）")
        return 1
    print("[OK] 窗口存活稳定，冒烟通过")

    # 收尾：taskkill /T 连子进程一起清理（p.terminate 会残留子进程）
    subprocess.run(["taskkill", "/F", "/T", "/IM", EXE.name], capture_output=True)
    time.sleep(1)
    left = list_exes_by_name(EXE.name)
    print("[OK] 已清理" if not left else f"[WARN] 残留进程: {left}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
