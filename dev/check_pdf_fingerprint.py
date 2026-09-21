# -*- coding: utf-8 -*-
"""检查 PDF 逐页文本指纹，验证空文本页指纹碰撞问题。

用法: .venv/Scripts/python.exe dev/check_pdf_fingerprint.py <pdf路径>
"""
import hashlib
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    pdf_path = Path(sys.argv[1])
    import fitz

    doc = fitz.open(str(pdf_path))
    print(f"=== {pdf_path.name} ({doc.page_count} 页) 每页文本指纹 ===")
    empty_pages = []
    for i in range(doc.page_count):
        t = doc[i].get_text()
        h = hashlib.md5(t.encode("utf-8", "ignore")).hexdigest()[:8]
        empty = len(t.strip()) == 0
        if empty:
            empty_pages.append(i + 1)
        mark = "  <-- 空页!" if empty else ""
        print(f"P{i+1}: 文本len={len(t):4d} 指纹={h}{mark}")
    doc.close()

    print()
    if empty_pages:
        print(f"空页共 {len(empty_pages)} 个: P{empty_pages}")
        print("-> 若去重逻辑把含空页的附件误判为相同，会导致附件被删。")
    else:
        print("无空页")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
