# -*- coding: utf-8 -*-
"""发票字段解析器校准探针 - dev/probe_invoice_parse.py
=================================================

对 8 月真实合订 PDF 跑 invoice_pdf_parser，把每页解析结果写到
``output/input_vat_ledger_dev/invoice_parse_result.json``，
人工核对解析质量（发票号码/日期/销售方/金额三元组/税率）。
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from invoice_pdf_parser import parse_invoice_pdf, parse_supplement_form_text  # noqa: E402

import fitz  # noqa: E402

BASE = Path(r"D:\Desktop\附件补全\26.8\download_payments")
OUT = ROOT / "output" / "input_vat_ledger_dev" / "invoice_parse_result.json"


def main() -> None:
    results = []
    pdfs = sorted(BASE.rglob("*发票补录单*.pdf"))
    print(f"found {len(pdfs)} merged supplement PDFs")
    for f in pdfs:
        entry = {"file": f.name, "pages": []}
        try:
            doc = fitz.open(str(f))
            page_texts = [doc[i].get_text() or "" for i in range(doc.page_count)]
            doc.close()
        except Exception as e:
            entry["error"] = str(e)
            results.append(entry)
            continue
        parsed = parse_invoice_pdf(f)
        entry["parsed"] = parsed
        # 表单页（第 1 页）退路解析对照
        if page_texts:
            entry["form_fallback"] = parse_supplement_form_text(page_texts[0])
        results.append(entry)
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"results -> {OUT} ({len(results)} files)")


if __name__ == "__main__":
    main()
