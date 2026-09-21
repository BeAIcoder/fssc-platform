# -*- coding: utf-8 -*-
"""pyflakes 检查入口（供本地/CI 复用）。

用法: .venv/Scripts/python.exe dev/run_pyflakes.py
"""
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent

targets = sorted(str(p) for p in PROJECT.glob("*.py"))
targets += sorted(str(p) for p in (PROJECT / "dev").glob("*.py"))
targets += sorted(str(p) for p in (PROJECT / "utils").glob("*.py"))
targets += sorted(str(p) for p in (PROJECT / "scripts").glob("*.py"))

r = subprocess.run(
    [sys.executable, "-m", "pyflakes", *targets],
    capture_output=True,
    text=True,
    cwd=str(PROJECT),
)
out = (r.stdout or "") + (r.stderr or "")
# 只显示前 40 行，避免刷屏
print(out[:4000] if out.strip() else "pyflakes: 无问题")
print(f"checked {len(targets)} files, exit={r.returncode}")
sys.exit(r.returncode)
