# -*- coding: utf-8 -*-
"""旅客运输分类回归验证 - dev/verify_passenger_class.py
=================================================

对 9 月实跑中被误排除的出行服务普票（*交通运输服务*客运服务费）重跑
解析+分类，确认修复后纳入台账。只读已下载的 PDF，不联网。
"""

import glob
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from input_vat_ledger import InputVatLedger  # noqa: E402
from invoice_pdf_parser import parse_invoice_pdf  # noqa: E402

TARGETS = {"26000000000000000009", "26000000000000000006",
           "26000000000000000011", "26000000000000000008",
           "26000000000000000010", "26000000000000000007"}


def main() -> None:
    seen: dict[str, dict] = {}
    for p in glob.glob(str(ROOT / "output/input_vat_ledger/发票PDF/*/**/*.pdf"),
                       recursive=True):
        try:
            recs = parse_invoice_pdf(Path(p))
        except Exception as e:
            print("parse err", p[-40:], e)
            continue
        for r in recs:
            no = r.get("invoice_no") or ""
            if no in TARGETS and no not in seen:
                rec = {**r, "business_source": "差旅报销单",
                       "source_doc_no": "验证", "project": "", "payee": "",
                       "pdf_file": Path(p).name, "remark": ""}
                InputVatLedger._classify_invoice(rec, "出差 交通费")
                seen[no] = rec
    out = []
    for no, r in sorted(seen.items()):
        out.append(f"{no} -> {'纳入' if r['deductible'] else '排除'}"
                   f" | {r['deductible_reason']} | 税{r.get('amount_tax')}"
                   f" | 率{r.get('tax_rate')} | 运输={'是' if r.get('transport') else '否'}"
                   f" | {str(r.get('seller_name'))[:20]}")
    report = ROOT / "output" / "input_vat_ledger_dev" / "passenger_class_verify.txt"
    report.write_text("\n".join(out) or "(none)", encoding="utf-8")
    print("\n".join(out))
    missing = TARGETS - set(seen)
    if missing:
        print("未找到（本地无该PDF）:", missing)


if __name__ == "__main__":
    main()
