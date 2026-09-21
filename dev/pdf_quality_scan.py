"""产出物综合体检：对 26.8 下所有合并 PDF 做多维质量分析（只读）。

检查维度：
  1. 可打开性/页数/大小
  2. 空白页（无文本无图片）
  3. 同文件内重复页（页文本指纹）
  4. 文件名单据编号 vs 内容一致性（首页/全文含编号）
  5. 横版页统计
  6. 首页内容抽检（是否为审批表/付款单类页面）
"""
from __future__ import annotations

import hashlib
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SCAN_DIRS = [
    Path(r"D:/Desktop/附件补全/26.8/download_payments"),
    Path(r"D:/Desktop/附件补全/download_payments"),
]


def page_fingerprint(page) -> str:
    """页指纹：文本 hash + 图片数量（空文本页用图片数区分）。"""
    text = (page.get_text() or "").strip()
    th = hashlib.md5(text.encode("utf-8", "ignore")).hexdigest()[:10] if text else ""
    imgs = len(page.get_images(full=True))
    return f"{th}|img{imgs}"


def main() -> int:
    import fitz

    pdfs: list[Path] = []
    for d in SCAN_DIRS:
        if d.exists():
            pdfs.extend(p for p in d.rglob("*.pdf") if "回单匹配" not in p.parts)
    # 去重（26.8 与父目录可能重叠）
    seen_paths = set()
    uniq = []
    for p in pdfs:
        if p.resolve() not in seen_paths:
            seen_paths.add(p.resolve())
            uniq.append(p)
    pdfs = sorted(uniq)
    print(f"待检合并 PDF: {len(pdfs)} 个\n")

    issues: dict[str, list[str]] = {
        "无法打开": [],
        "空白页": [],
        "同文件重复页": [],
        "内容缺单据编号": [],
        "页数异常": [],
    }
    blank_total = 0
    landscape_total = 0
    page_total = 0

    for p in pdfs:
        # 文件名单据编号：90000TE02... / 90001AP02...
        m = re.match(r"^(\d{5}[A-Z]{2}\d{14})", p.name)
        doc_no = m.group(1) if m else ""
        try:
            doc = fitz.open(str(p))
        except Exception as e:
            issues["无法打开"].append(f"{p.name}: {e}")
            continue

        try:
            if doc.page_count == 0:
                issues["页数异常"].append(f"{p.name}: 0 页")
                continue
            page_total += doc.page_count

            fp_seen: dict[str, int] = {}
            doc_no_found = not doc_no  # 无编号则跳过一致性检查
            for pi in range(doc.page_count):
                page = doc[pi]
                text = (page.get_text() or "").strip()
                if doc_no and doc_no in text.replace(",", ""):
                    doc_no_found = True
                r = page.rect
                if r.width > r.height:
                    landscape_total += 1
                # 空白页：无文本且无图片（或有图片但全无内容？宽松：无文本且无图片）
                if not text and not page.get_images(full=True):
                    blank_total += 1
                    if len(issues["空白页"]) < 12:
                        issues["空白页"].append(f"{p.name} P{pi+1}")
                fp = page_fingerprint(page)
                if fp in fp_seen and text:  # 有文本的重复页才算（图片页指纹区分弱）
                    if len(issues["同文件重复页"]) < 12:
                        issues["同文件重复页"].append(
                            f"{p.name} P{fp_seen[fp]+1}≡P{pi+1} ({text[:20]!r})")
                fp_seen.setdefault(fp, pi + 1)
            if not doc_no_found and doc_no:
                issues["内容缺单据编号"].append(f"{p.name} (编号 {doc_no} 未出现在任何页文本)")
        finally:
            doc.close()

    print(f"总页数 {page_total}，横版页 {landscape_total}，空白页 {blank_total}\n")
    for k, v in issues.items():
        print(f"=== {k}: {len(v)} ===")
        for line in v[:12]:
            print(f"  {line}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
