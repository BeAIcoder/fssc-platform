# -*- coding: utf-8 -*-
"""差旅票据版式探针 - dev/probe_ticket_text.py
==========================================

把 8 月差旅报销单合订件（含机票行程单/火车票/汽车票/住宿发票）逐页文本
dump 到 ``output/input_vat_ledger_dev/ticket_text_dump.txt``，用于扩展
invoice_pdf_parser 的票据版式覆盖（计税金额/税额/购买方/销售方版式）。

只读操作。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BASE = Path(r"D:\Desktop\附件补全\26.8\download_payments")


def main() -> None:
    out_dir = ROOT / "output" / "input_vat_ledger_dev"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "ticket_text_dump.txt"
    lines: list[str] = []
    pdfs = sorted(BASE.rglob("*差旅报销单*.pdf"))
    print(f"found {len(pdfs)} travel PDFs")
    import fitz
    for f in pdfs:
        lines.append("=" * 72)
        lines.append(f"FILE: {f.name}")
        try:
            doc = fitz.open(str(f))
        except Exception as e:
            lines.append(f"  <open fail: {e}>")
            continue
        try:
            lines.append(f"  pages={doc.page_count}")
            for i in range(doc.page_count):
                text = doc[i].get_text() or ""
                lines.append("-" * 60)
                lines.append(f"--- page {i + 1} (chars={len(text.strip())}) ---")
                lines.append(text.rstrip())
        finally:
            doc.close()
    # 招待单也扫（可能含住宿/餐饮专票）
    for f in sorted(BASE.rglob("*招待*.pdf"))[:4]:
        lines.append("=" * 72)
        lines.append(f"FILE: {f.name}")
        try:
            doc = fitz.open(str(f))
        except Exception as e:
            lines.append(f"  <open fail: {e}>")
            continue
        try:
            for i in range(doc.page_count):
                text = doc[i].get_text() or ""
                lines.append(f"--- page {i + 1} (chars={len(text.strip())}) ---")
                lines.append(text.rstrip())
        finally:
            doc.close()
    with Path(out_path).open("w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    print(f"dump -> {out_path} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
