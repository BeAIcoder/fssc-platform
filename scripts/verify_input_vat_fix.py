# -*- coding: utf-8 -*-
"""进项抵扣对账工具 —— 离线复算 / 修复前后对照（不登录 FSSC 平台）
==================================================================

背景
----
2026-10-26 那次运行把两张**销项红字专票**当成进项入账，并把 20 位发票号码
解析成金额，导致「项目P」合计被放大到 2.65e19。修复后需要在不重新登录
平台的前提下验证：复用本次已下载的 PDF 与 DEBUG dump（103 个单据）重算台账。

用法
----
    python scripts/verify_input_vat_fix.py
    python scripts/verify_input_vat_fix.py --dump-dir <dump目录> --pdf-root <发票PDF目录>

默认路径指向 2026-10-26 那次运行留下的产物；输出写到
``output/input_vat_ledger_verify/``，**不覆盖**生产 output 目录。

判定口径与 input_vat_ledger.finalize 保持一致：
  1. within_window：制单日期 ≥ 窗口起点 或 审批完成 ≥ 窗口起点
  2. invoice_dedupe_key 跨单据去重（先到先得）
  3. direction == "out" → 销项发票，剔除
  4. validate_amounts 不通过 → 待复核，剔除
  5. include_all=True 时不可抵票仍入台账（备注标注）
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

import input_vat_ledger as L  # noqa: E402
from invoice_pdf_parser import parse_invoice_pdf, validate_amounts  # noqa: E402

DEFAULT_DUMP = (PROJECT / "dist" / "进项抵扣对账工具" / "output"
                / "input_vat_ledger_dev" / "run_20261026_133556_input_vat"
                / "dump")
DEFAULT_PDF_ROOT = (PROJECT / "dist" / "进项抵扣对账工具" / "output"
                    / "input_vat_ledger" / "发票PDF")
DEFAULT_OUT = (PROJECT / "dist" / "进项抵扣对账工具" / "output"
               / "input_vat_ledger_verify")


def _find_file(doc_dir: Path, name: str) -> Path | None:
    """在单据目录里递归找附件（附件按 invoice/attachment/contract 分目录）。"""
    if not doc_dir.exists():
        return None
    for cand in doc_dir.rglob(name):
        if cand.is_file():
            return cand
    stem = Path(name).stem
    cands = sorted(p for p in doc_dir.rglob(f"{stem}*") if p.is_file())
    return cands[0] if cands else None


def rebuild(dump_dir: Path, pdf_root: Path, date_start: str,
            include_all: bool,
            include_passenger_einvoice: bool = False) -> dict:
    """按修复后的规则重算台账，返回统计与记录。"""
    kept: list[dict] = []
    dropped_output: list[dict] = []
    dropped_invalid: list[dict] = []
    dropped_window: list[dict] = []
    pending_einvoice: list[dict] = []
    missing_files: list[str] = []
    seen: dict[str, dict] = {}
    dup = 0

    docs = sorted(dump_dir.glob("doc_*.json"))
    for f in docs:
        doc = json.loads(f.read_text(encoding="utf-8"))
        doc_no = doc.get("document_no", "")
        make_date = str(doc.get("apply_date") or "")[:10]
        approval = str(doc.get("approval_time") or "")[:10]
        keep_doc, reason = L.within_window(make_date, approval, date_start)
        if not keep_doc:
            dropped_window.append({"document_no": doc_no, "reason": reason})
            continue
        doc_dir = pdf_root / L.safe_filename(doc_no, 60)
        for name in doc.get("invoice_files") or []:
            path = _find_file(doc_dir, name)
            if path is None:
                missing_files.append(f"{doc_no}/{name}")
                continue
            for pr in parse_invoice_pdf(path):
                rec = L.merge_invoice_record(pr, None, None)
                rec.update({
                    "business_source": doc.get("business_source", ""),
                    "source_doc_no": doc_no,
                    "project": doc.get("project", ""),
                    "payee": doc.get("payee", ""),
                    "pdf_file": pr.get("source_file", ""),
                    "remark": "",
                    "apply_date": doc.get("apply_date", ""),
                    "pay_date": doc.get("pay_date", ""),
                })
                L.InputVatLedger._classify_invoice(rec, "")
                key = L.invoice_dedupe_key(rec)
                if key != "k:0.00||" and key in seen:
                    dup += 1
                    continue
                seen[key] = rec
                if str(rec.get("direction") or "") == "out":
                    L._append_remark(rec, "销售方为本方公司，属销项发票，不计入进项抵扣")
                    dropped_output.append(rec)
                    continue
                ok, why = validate_amounts(rec)
                if not ok:
                    rec["amount_check"] = why
                    L._append_remark(rec, f"金额校验不通过：{why}")
                    dropped_invalid.append(rec)
                    continue
                if not include_all and not rec.get("deductible"):
                    continue
                # 与 finalize 一致：旅客运输电子普票默认分离到「待定」页
                is_pass_einvoice = (
                    not include_passenger_einvoice
                    and not rec.get("ticket_kind")
                    and "专用" not in str(rec.get("invoice_type", ""))
                    and rec.get("passenger"))
                if is_pass_einvoice:
                    pending_einvoice.append(rec)
                    continue
                kept.append(rec)
    return {
        "docs": len(docs), "kept": kept, "dup": dup,
        "dropped_window": dropped_window,
        "dropped_output": dropped_output,
        "dropped_invalid": dropped_invalid,
        "pending_einvoice": pending_einvoice,
        "missing_files": missing_files,
    }


def _project_totals(records: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in records:
        p = str(r.get("project") or "未归属")
        d = out.setdefault(p, {"count": 0, "total": 0.0, "tax": 0.0,
                               "no_tax": 0.0})
        d["count"] += 1
        d["total"] += L.to_float(r.get("amount_total")) or 0.0
        d["tax"] += L.to_float(r.get("amount_tax")) or 0.0
        d["no_tax"] += L.to_float(r.get("amount_no_tax")) or 0.0
    for d in out.values():
        for k in ("total", "tax", "no_tax"):
            d[k] = round(d[k], 2)
    return out


def _load_before(report_path: Path) -> dict[str, dict]:
    """读取修复前的 台账报告.json，按项目汇总。"""
    if not report_path.exists():
        return {}
    data = json.loads(report_path.read_text(encoding="utf-8"))
    return _project_totals(data.get("invoices") or [])


def _pad(text: str, width: int, align: str = "left") -> str:
    """按显示宽度补空格（中文按 2 列算，避免表格错位）。"""
    import unicodedata
    w = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
            for c in str(text))
    fill = " " * max(0, width - w)
    return fill + str(text) if align == "right" else str(text) + fill


def main() -> int:
    ap = argparse.ArgumentParser(description="进项抵扣台账离线复算（修复前后对照）")
    ap.add_argument("--dump-dir", default=str(DEFAULT_DUMP))
    ap.add_argument("--pdf-root", default=str(DEFAULT_PDF_ROOT))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--date-start", default="2026-10-01")
    ap.add_argument("--date-end", default="")
    ap.add_argument("--no-include-all", action="store_true",
                    help="不含不可抵普票（默认按本次运行 include_all=True）")
    ap.add_argument("--include-passenger-einvoice", action="store_true",
                    help="旅客运输电子普票计入主台账（默认与 GUI 一致：分离到待定页）")
    args = ap.parse_args()

    dump_dir = Path(args.dump_dir)
    pdf_root = Path(args.pdf_root)
    out_dir = Path(args.out_dir)
    if not dump_dir.exists():
        print(f"[ERROR] dump 目录不存在: {dump_dir}")
        return 2

    before = _load_before(pdf_root.parent / "台账报告.json")
    res = rebuild(dump_dir, pdf_root, args.date_start,
                  include_all=not args.no_include_all,
                  include_passenger_einvoice=args.include_passenger_einvoice)
    kept = res["kept"]
    after = _project_totals(kept)

    print("=" * 78)
    print("进项抵扣台账 —— 离线复算（修复前 vs 修复后）")
    print("=" * 78)
    print(f"dump 单据数        : {res['docs']}")
    print(f"窗口外剔除单据     : {len(res['dropped_window'])}")
    print(f"跨单据重复         : {res['dup']}")
    print(f"销项发票剔除       : {len(res['dropped_output'])}")
    print(f"金额校验不通过剔除 : {len(res['dropped_invalid'])}")
    print(f"附件缺失（跳过）   : {len(res['missing_files'])}")
    print(f"入账发票           : {len(kept)}")
    print(f"待定-旅客运输电子普票: {len(res['pending_einvoice'])}")
    print()

    header = (_pad("项目", 20) + _pad("修复前张数", 12, "right")
              + _pad("修复后张数", 12, "right")
              + _pad("修复前含税(元)", 32, "right")
              + _pad("修复后含税(元)", 20, "right"))
    print(header)
    print("-" * 96)
    for p in sorted(set(before) | set(after)):
        b = before.get(p, {"count": 0, "total": 0.0})
        a = after.get(p, {"count": 0, "total": 0.0})
        print(_pad(p, 20) + _pad(b["count"], 12, "right")
              + _pad(a["count"], 12, "right")
              + _pad(f"{b['total']:,.2f}", 32, "right")
              + _pad(f"{a['total']:,.2f}", 20, "right"))
    bt = sum(v["total"] for v in before.values())
    at = sum(v["total"] for v in after.values())
    bc = sum(v["count"] for v in before.values())
    ac = sum(v["count"] for v in after.values())
    print("-" * 96)
    print(_pad("合计", 20) + _pad(bc, 12, "right") + _pad(ac, 12, "right")
          + _pad(f"{bt:,.2f}", 32, "right") + _pad(f"{at:,.2f}", 20, "right"))
    print()

    if res["dropped_output"]:
        print("【销项发票剔除明细】")
        for r in res["dropped_output"]:
            print(f"  {r.get('invoice_no'):<22} {r.get('invoice_date')} "
                  f"含税 {L.to_float(r.get('amount_total')) or 0:>14,.2f} "
                  f"税额 {L.to_float(r.get('amount_tax')) or 0:>12,.2f} "
                  f"销售方={r.get('seller_name')} 单据={r.get('source_doc_no')}")
        print()
    if res["dropped_invalid"]:
        print("【金额校验不通过】")
        for r in res["dropped_invalid"]:
            print(f"  {r.get('invoice_no') or '(无号码)':<22} "
                  f"{r.get('amount_check')} 单据={r.get('source_doc_no')} "
                  f"文件={r.get('pdf_file')}")
        print()

    out_dir.mkdir(parents=True, exist_ok=True)
    rows = [L._ledger_row_for(r, i) for i, r in enumerate(kept, 1)]
    xlsx = out_dir / f"进项抵扣对账台账_复算_{args.date_start}_{args.date_end or '至今'}.xlsx"
    L.build_ledger_xlsx(
        rows, xlsx,
        "进项抵扣对账台账（离线复算）",
        f"离线复算：复用 2026-10-26 已下载 PDF 与 DEBUG dump，"
        f"窗口 {args.date_start} — {args.date_end or '至今'}｜共 {len(kept)} 张",
        extra_sheets=[(
            "已排除-销项发票",
            [L._ledger_row_for(r, i) for i, r in enumerate(res["dropped_output"], 1)],
            "销售方为本方公司，属销项发票，不计入进项抵扣。",
        )] if res["dropped_output"] else None)
    report = out_dir / "复算报告.json"
    report.write_text(json.dumps({
        "date_start": args.date_start,
        "date_end": args.date_end or "至今",
        "docs": res["docs"],
        "invoice_count": len(kept),
        "duplicate_skipped": res["dup"],
        "dropped_window_docs": res["dropped_window"],
        "dropped_output_invoices": res["dropped_output"],
        "dropped_invalid_invoices": res["dropped_invalid"],
        "pending_passenger_einvoice": res["pending_einvoice"],
        "missing_files": res["missing_files"],
        "before_by_project": before,
        "after_by_project": after,
        "invoices": kept,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"台账: {xlsx}")
    print(f"报告: {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
