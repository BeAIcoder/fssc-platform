# -*- coding: utf-8 -*-
"""票据解析器回归验证 - dev/verify_ticket_parse.py
=============================================

对 8 月真实差旅合订件跑 invoice_pdf_parser，核对机票行程单/住宿专票/
餐饮普票的解析结果与金额口径，并打印表格供人工比对。

只读操作。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from invoice_pdf_parser import (  # noqa: E402
    is_ticket_page_text,
    parse_invoice_pdf,
    parse_ticket_text,
)
import fitz  # noqa: E402

BASE = Path(r"D:\Desktop\附件补全\26.8\download_payments")

# 合成版式用例：铁路电子客票 / 公路客运票（9 月实跑前的解析口径验证）
RAIL_SAMPLE = """电子发票（铁路电子客票）
发票号码：25000000000000000001
开票日期：2026年09月10日
购买方名称：示例商业管理有限公司
统一社会信用代码/纳税人识别号：9100000000000000QB
某铁路集团
出发站 昆明南 到达站 曲靖北
2026年09月09日 08:32
票价 ¥ 59.50
身份证号 530102********2113
乘车人 旅客甲
某铁路集团
"""

ROAD_SAMPLE = """电子发票（公路旅客运输）
发票号码：26000000000000000005
开票日期：2026年09月12日
购买方名称：示例商业管理有限公司
某运输公司
票价 ¥ 32.00
2026年09月12日
"""


def main() -> None:
    out_lines: list[str] = []

    def p(s: str = "") -> None:
        out_lines.append(s)
        print(s)

    print("=== 合成票据用例 ===")
    for name, sample, expect_kind, expect_total in (
            ("铁路电子客票", RAIL_SAMPLE, "rail", 59.50),
            ("公路客运票", ROAD_SAMPLE, "road", 32.00)):
        assert is_ticket_page_text(sample), f"{name} 未识别为票据页"
        rec = parse_ticket_text(sample)
        p(f"[{name}] total={rec['amount_total']} no_tax={rec['amount_no_tax']} "
          f"tax={rec['amount_tax']} rate={rec['tax_rate']} "
          f"kind={rec['ticket_kind']} seller={rec['seller_name'][:20]}")
        assert rec["ticket_kind"] == expect_kind
        assert rec["amount_total"] == expect_total, rec
        assert rec["amount_tax"] > 0

    p("\n=== 真实差旅合订件解析（机票行程单/住宿专票） ===")
    for f in sorted(BASE.rglob("*差旅报销单*.pdf")):
        recs = parse_invoice_pdf(f)
        if not recs:
            continue
        p(f"\n{f.name[:60]}")
        for r in recs:
            kind = r.get("invoice_type", "")
            p(f"  p{r.get('page_no')} {kind[:26]:26s} "
              f"号码={r.get('invoice_no','')[:22]:22s} "
              f"日期={r.get('invoice_date','')} "
              f"含税={r.get('amount_total')} 税={r.get('amount_tax')} "
              f"不含税={r.get('amount_no_tax')} 率={r.get('tax_rate')} "
              f"票种={r.get('ticket_kind','-')} 销方={str(r.get('seller_name',''))[:16]}")

    dump = ROOT / "output" / "input_vat_ledger_dev" / "ticket_parse_verify.txt"
    dump.parent.mkdir(parents=True, exist_ok=True)
    dump.write_text("\n".join(out_lines), encoding="utf-8")
    print(f"\n-> {dump}")


if __name__ == "__main__":
    main()
