# -*- coding: utf-8 -*-
"""逐页对比新旧同名 PDF，定位缺失的附件页。

用法: .venv/Scripts/python.exe dev/compare_pdf_pages_detail.py \
      <旧pdf> <新pdf>
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from utils.pdf_utils import extract_text_from_page  # noqa: E402


def page_signature(path: Path) -> list[str]:
    """每页文本：取非空行拼接成摘要（最多前 60 字符），用于区分页类型。"""
    sigs = []
    with __import__("fitz").open(str(path)) as doc:
        for i in range(doc.page_count):
            text = extract_text_from_page(doc, i)
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            summary = " | ".join(lines[:3])[:70]
            sigs.append(summary)
    return sigs


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 1
    old_p, new_p = Path(sys.argv[1]), Path(sys.argv[2])
    old_sigs = page_signature(old_p)
    new_sigs = page_signature(new_p)

    print(f"旧: {old_p.name}  {len(old_sigs)} 页")
    print(f"新: {new_p.name}  {len(new_sigs)} 页")
    print()

    # 匹配新旧页：旧页按序找在新里是否存在（精确/包含匹配），记录缺失页
    print("【旧版每页 -> 新版对应】")
    unmatched_old = []
    new_used = [False] * len(new_sigs)
    for i, sig in enumerate(old_sigs):
        # 找新中未用的、最匹配的页（先精确相等，再包含）
        match_idx = -1
        for j, ns in enumerate(new_sigs):
            if new_used[j]:
                continue
            if ns == sig:
                match_idx = j
                break
        if match_idx == -1:
            for j, ns in enumerate(new_sigs):
                if new_used[j]:
                    continue
                # 允许一方为空的情况
                if not sig or not ns:
                    continue
                short = min(len(sig), len(ns))
                if short >= 10 and (sig[:short] == ns[:short] or sig in ns or ns in sig):
                    match_idx = j
                    break
        if match_idx >= 0:
            new_used[match_idx] = True
            print(f"  旧P{i+1:<2} -> 新P{match_idx+1}  {sig}")
        else:
            unmatched_old.append((i, sig))
            print(f"  旧P{i+1:<2} -> (缺失)     {sig}")

    print()
    print("【新版中未匹配上的页（可能是新加的/打乱）】")
    for j, ns in enumerate(new_sigs):
        if not new_used[j]:
            print(f"  新P{j+1:<2} -> (新版独有)  {ns}")

    print()
    print("=== 旧版缺失页汇总 ===")
    if not unmatched_old:
        print("（无缺失页，仅文本顺序差异）")
    for i, sig in unmatched_old:
        print(f"  旧P{i+1}: {sig}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
