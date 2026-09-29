# -*- coding: utf-8 -*-
"""从 DEBUG dump 离线重算台账 - dev/rebuild_input_vat_ledger.py
===========================================================

不联网、不开浏览器：读取最近一次（或指定）run 目录的
``dump/invoices_*.json``（每单发票解析原始记录），按最新分类/口径
规则重新分类并重建 台账 xlsx + 打印册 PDF + 台账报告.json。

用途：口径/分类规则调整后快速刷新产物（发票 PDF 附件已缓存），
无需重跑 35 分钟的实机采集。

用法：
    python dev/rebuild_input_vat_ledger.py [--include-passenger-einvoice]
        [--run-dir <run目录>] [--date-start 2026-09-01]
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from input_vat_ledger import InputVatLedger  # noqa: E402

DEV_ROOT = ROOT / "output" / "input_vat_ledger_dev"


def latest_run() -> Path | None:
    # 按目录名字典序取最新（run_YYYYMMDD_HHMMSS），比 mtime 稳——
    # 旧 run 目录可能被后续触碰导致 mtime 倒挂；
    # 再选 dump 最全的前几名（限流冒烟 run 的 dump 很少）
    runs = sorted([d for d in DEV_ROOT.glob("run_*") if d.is_dir()],
                  key=lambda p: p.name, reverse=True)
    best: Path | None = None
    best_n = -1
    for d in runs[:5]:
        n = len(list((d / "dump").glob("invoices_*.json"))) \
            if (d / "dump").exists() else 0
        if n > best_n:
            best, best_n = d, n
    return best


def main() -> None:
    ap = argparse.ArgumentParser(description="离线重算进项抵扣台账")
    ap.add_argument("--run-dir", type=str, default=None)
    ap.add_argument("--date-start", type=str, default="2026-09-01")
    ap.add_argument("--include-passenger-einvoice", action="store_true",
                    default=False)
    args = ap.parse_args()

    run_dir = Path(args.run_dir) if args.run_dir else latest_run()
    dumps = sorted((run_dir / "dump").glob("invoices_*.json")) \
        if run_dir and (run_dir / "dump").exists() else []
    if not dumps:
        print(f"未找到 invoices_*.json（run_dir={run_dir}）")
        return

    supp: list[dict] = []
    pool: list[dict] = []
    base = ROOT / "output" / "input_vat_ledger" / "发票PDF"
    for f in dumps:
        try:
            recs = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  读取失败 {f.name}: {e}")
            continue
        for rec in recs or []:
            # 用缓存 PDF **重新解析**（规则实时生效，不信任历史 dump 字段
            # ——dump 可能混有多轮旧版判定）
            doc_dir = base / str(rec.get("source_doc_no", "") or "_")
            pdf_file = str(rec.get("pdf_file") or "")
            if pdf_file and doc_dir.exists():
                found = [p for p in doc_dir.rglob(pdf_file) if p.is_file()]
                if found:
                    try:
                        from invoice_pdf_parser import parse_invoice_pdf
                        fresh = parse_invoice_pdf(found[0])
                        match = next((x for x in fresh
                                      if x.get("invoice_no")
                                      and x.get("invoice_no") == rec.get("invoice_no")),
                                     fresh[0] if fresh else None)
                        if match:
                            for k in ("invoice_no", "invoice_date",
                                      "seller_name", "amount_total",
                                      "amount_tax", "amount_no_tax",
                                      "tax_rate", "invoice_type",
                                      "transport", "passenger",
                                      "ticket_kind"):
                                if match.get(k) is not None:
                                    rec[k] = match[k]
                    except Exception as e:
                        print(f"  重解析失败 {pdf_file[:40]}: {e}")
            # 重分类（口径调整后重算可抵扣/待定标记）
            try:
                InputVatLedger._classify_invoice(rec, "")
            except Exception as e:
                print(f"  分类失败 {f.name}: {e}")
            if rec.get("business_source") == "发票补录单":
                supp.append(rec)
            else:
                pool.append(rec)

    ledger = InputVatLedger(
        bm=None,
        date_start=args.date_start,
        output_dir=ROOT / "output",
        include_passenger_einvoice=args.include_passenger_einvoice,
    )
    report = ledger.finalize(supp, pool, [])
    print(f"重算完成: {report['invoice_count']} 张 / 含税 "
          f"{report['total_amount']:,.2f} / 可抵 {report['deduct_tax_total']:,.2f}"
          f" | 打印册 {report.get('merged_pages', 0)} 页")
    pend = report.get("passenger_einvoice_pending") or {}
    if pend.get("count"):
        print(f"待定-旅客运输电子普票: {pend['count']} 张 / "
              f"含税 {pend['amount_total']:,.2f} / 税额 {pend['amount_tax']:,.2f}"
              f"（未计入主台账）")


if __name__ == "__main__":
    main()
