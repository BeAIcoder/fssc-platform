# -*- coding: utf-8 -*-
"""验证 safe_filename 对路径穿越输入的清洗效果（安全审查辅助）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from utils.ledger_utils import safe_filename  # noqa: E402

tests = [
    "../../evil.exe",
    "..\\..\\evil.pdf",
    "normal_发票.pdf",
    "a/b/c.pdf",
    "..\\..\\..\\Windows\\system32\\evil.dll",
    "con",  # Windows 保留名
]
for t in tests:
    out = safe_filename(t, max_len=500)
    # 判定：输出不得再含路径分隔符或 ..
    dangerous = ("/" in out) or ("\\" in out) or (".." in out)
    print(f"{t!r:45} -> {out!r:30} {'!! STILL DANGEROUS' if dangerous else 'OK'}")
