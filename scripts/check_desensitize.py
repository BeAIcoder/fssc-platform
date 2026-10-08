# -*- coding: utf-8 -*-
"""提交前脱敏扫描：检查 git 跟踪文件中是否残留真实业务名称。

真实名称来源：local_business.json（不入库）。该文件缺失时跳过（示例仓库/CI 无此文件），
因此本脚本自身不含任何真实名称，可安全入库。

用法：
    python scripts/check_desensitize.py     # 扫描；有命中则退出码 1
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILE = ROOT / "local_business.json"

# 参与扫描的档案字段（刻意排除 yunnan_keywords：云南各地名属公开信息、会大量误报）
PATTERN_KEYS = (
    "company_full", "company_short", "company_prefix", "owner_payee",
    "buyer_keywords", "books", "code_to_short", "project_to_short",
    "company_code_map", "project_names", "project_keywords", "project_options",
)

SKIP_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".zip", ".xlsx", ".xls",
            ".docx", ".doc", ".pptx", ".woff", ".woff2", ".ttf", ".otf", ".so", ".pyd",
            ".dll", ".exe", ".bin", ".enc", ".pyc"}


def real_patterns() -> list[str]:
    if not PROFILE.exists():
        return []
    data = json.loads(PROFILE.read_text(encoding="utf-8"))
    pats: set[str] = set()

    def add(v) -> None:
        if isinstance(v, str) and len(v) >= 2:
            pats.add(v)

    def walk(v) -> None:
        if isinstance(v, str):
            add(v)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, dict):
            for k, x in v.items():
                add(k)
                walk(x)

    for key in PATTERN_KEYS:
        walk(data.get(key))
    return sorted(pats)


def tracked_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=str(ROOT),
                         capture_output=True, check=True)
    return [ROOT / n for n in out.stdout.decode("utf-8").split("\0") if n]


def main() -> int:
    pats = real_patterns()
    if not pats:
        print("[脱敏扫描] 未发现 local_business.json，跳过（示例仓库无真实值）。")
        return 0
    hits: list[tuple[str, list[str]]] = []
    for f in tracked_files():
        if f.suffix.lower() in SKIP_EXT:
            continue
        try:
            text = f.read_bytes().decode("utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        found = sorted({p for p in pats if p in text})
        if found:
            hits.append((str(f.relative_to(ROOT)), found))
    if hits:
        print("[脱敏扫描] 发现真实业务名称残留（提交被拒绝）：")
        for name, found in hits:
            print(f"  {name}: {', '.join(found)}")
        return 1
    print(f"[脱敏扫描] 通过：{len(pats)} 个真实名称模式，跟踪文件无残留。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
