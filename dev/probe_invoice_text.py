# -*- coding: utf-8 -*-
"""发票 PDF 文本结构探针 - dev/probe_invoice_text.py
================================================

把指定 PDF（8 月合订产物，含真实发票页）逐页文本抽到
``output/input_vat_ledger_dev/invoice_text_dump.txt``，
用于设计「进项发票字段解析器」的表头/正则（发票号码/开票日期/
销售方/价税合计/税额/税率）。

只读操作：不修改任何源 PDF。
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SAMPLES = [
    r"D:\Desktop\附件补全\26.8\download_payments\茶溪"
    r"\示例商业云南公司茶溪财务部关于2026年8月燃气费发票的补录呈批"
    r"\90000AP0826090300003_发票补录单_示例商业云南公司茶溪财务部关于2026年8月燃气费的_26155.50元.pdf",
    r"D:\Desktop\附件补全\26.8\download_payments\茶溪"
    r"\示例商业云南公司茶溪项目2026.06燃气费发票补录"
    r"\90000AP0826070200001_发票补录单_示例商业云南公司茶溪项目2026.06燃气费发票_172508.47元.pdf",
    r"D:\Desktop\附件补全\26.8\download_payments\金湾"
    r"\示例商业云南公司2026年6月某劳务外包发票补录单"
    r"\90000AP0826070200002_发票补录单_示例商业云南公司2026年6月某劳务外包_155557.48元.pdf",
]


def dump(pdf_path: Path, out_lines: list[str]) -> None:
    import fitz
    out_lines.append("=" * 72)
    out_lines.append(f"FILE: {pdf_path.name}")
    if not pdf_path.exists():
        out_lines.append("  <不存在，跳过>")
        return
    doc = fitz.open(str(pdf_path))
    try:
        out_lines.append(f"  pages={doc.page_count}")
        for i in range(doc.page_count):
            text = doc[i].get_text() or ""
            out_lines.append("-" * 60)
            out_lines.append(f"--- page {i + 1} (chars={len(text.strip())}) ---")
            out_lines.append(text.rstrip())
    finally:
        doc.close()


def main() -> None:
    out_dir = ROOT / "output" / "input_vat_ledger_dev"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "invoice_text_dump.txt"
    lines: list[str] = []
    for raw in SAMPLES:
        dump(Path(raw), lines)
    # 兼容文件名截断差异：按前缀匹配兜底再扫一轮
    covered = {Path(r).name for r in SAMPLES}
    base = Path(r"D:\Desktop\附件补全\26.8\download_payments")
    if base.exists():
        for f in sorted(base.rglob("*发票补录单*.pdf"))[:8]:
            if f.name in covered:
                continue
            dump(f, lines)
    with Path(out_path).open("w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    print(f"dump -> {out_path} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
