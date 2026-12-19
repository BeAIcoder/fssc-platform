"""审计按付款单号匹配合并后的回单切片：回单内容 vs 付款记录（金额/付款账号/收款人）。

只读审计，不改文件。输出每笔一致性与可疑点。

回单侧字段用生产解析器（receipt_cutter，兼容中行「标签在值之后」版式，
自写正则会把中行开户行当成收款人造成假阳），记录侧仍从下载报告独立读取——
审计的是**配对关系**：附上的回单是否真属于这条付款记录。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from receipt_matcher import account_matches, name_matches, slice_receipts  # noqa: E402

MERGED = Path(r"D:/Desktop/附件补全/26.8/download_payments/回单匹配/已合并")
REPORT = Path(r"D:/Desktop/附件补全/26.8/download_payments/下载报告.json")
XLSX = Path(r"D:/Desktop/附件补全/26.8/download_payments/回单匹配/回单匹配报告.xlsx")


def _load_report_amounts() -> dict:
    """从匹配报告读取每条记录的回单金额（薪酬组总额回单 ≠ 记录金额）。"""
    out: dict = {}
    if not XLSX.exists():
        return out
    try:
        from openpyxl import load_workbook
    except ImportError:
        return out
    ws = load_workbook(XLSX).active
    rows = list(ws.iter_rows(values_only=True))
    head = {h: i for i, h in enumerate(rows[0])}
    for r in rows[1:]:
        no = r[head["单据编号"]]
        if not no:
            continue
        out[str(no)] = {
            "receipt_amount": r[head["回单金额"]],
            "receipt_payer_account": str(r[head["回单付款账号"]] or ""),
            "status": str(r[head["匹配结果"]] or ""),
        }
    return out


def main() -> int:
    if not MERGED.exists():
        print("已合并目录不存在")
        return 0

    report: dict = {}
    if REPORT.exists():
        for item in json.loads(REPORT.read_text(encoding="utf-8")):
            if item.get("document_no"):
                report[item["document_no"]] = item
    xl = _load_report_amounts()

    pdfs = sorted(MERGED.glob("*_付款单+回单.pdf"))
    print(f"待审计: {len(pdfs)} 个合并文件\n")

    issues = 0
    for p in pdfs:
        doc_no = p.name.split("_")[0]
        rec = report.get(doc_no, {})
        rec_amount = float(rec.get("amount") or 0)
        rec_out_acc = str(rec.get("outgoing_bank_account", "") or "")

        # 回单侧：用生产解析器切片（含付款人的切片即回单页）
        slices = [
            s for _src, s, _c in slice_receipts([p])
            if (s.payer_account or s.payer) and s.amount > 0
        ]
        flags = []
        if not slices:
            flags.append("合并文件中未解析出回单页")
        else:
            # 金额口径：薪酬组回单是组总额（报告里已登记），单笔即记录金额
            expect = xl.get(doc_no, {}).get("receipt_amount")
            expect = float(expect) if expect else rec_amount
            hit = [s for s in slices if abs(s.amount - expect) <= 0.01]
            if not hit:
                near = min(slices, key=lambda s: abs(s.amount - expect))
                flags.append(f"回单无该金额(期望{expect:,.2f}，最近{near.amount:,.2f})")
            acct_slices = [s for s in slices if s.payer_account]
            if rec_out_acc and acct_slices and not any(
                account_matches(rec_out_acc, s.payer_account) for s in acct_slices
            ):
                flags.append(
                    f"付方账号不同(记录{rec_out_acc} vs 回单"
                    f"{'/'.join(s.payer_account for s in acct_slices[:2])})")
            rec_payee = str(rec.get("payee", "") or "")
            named = [s.payee for s in (hit or slices) if s.payee]
            # 内部划转（资金划拨）：公司两个自有账户间转账，回单收款人就是本公司，
            # 与记录的「收款项目/对方」天然不同名，不算异常
            internal = str(rec.get("business_source", "") or "") == "资金划拨单"
            if rec_payee and named and not internal and not any(
                name_matches(rec_payee, n) for n in named
            ):
                flags.append(f"收款人不同(记录{rec_payee[:12]} vs 回单{named[0][:12]})")

        if flags:
            issues += 1
            print(f"  ⛔ {doc_no} ¥{rec_amount:,.2f}")
            for f in flags:
                print(f"       - {f}")
        else:
            print(f"  ✅ {doc_no} ¥{rec_amount:,.2f}")

    print(f"\n可疑: {issues}/{len(pdfs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
