"""回单匹配功能实跑测试 - dev/test_receipt_match_live.py

用 8 月真实数据验证：
  1. 下载报告（48 条记录）vs 回单 PDF 目录（21 个文件）匹配
  2. 分类统计（一致/多候选/付款人待确认/不符/未找到/信息不足）
  3. 检查输出的 xlsx 报告与已匹配切片

注意：发票补录单无汇出账户名称（expected: 付款人待确认）；
      付款池类单据有汇出账户名称，应能真正比对。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA_DIR = Path(r"D:/Desktop/附件补全/26.8")
REPORT = DATA_DIR / "download_payments" / "下载报告.json"


def main() -> int:
    from collections import Counter

    from logger import enable_debug_logging
    print(f"DEBUG 日志: {enable_debug_logging()}")

    from receipt_matcher import (
        collect_receipt_pdfs,
        generate_xlsx_report,
        load_records_from_report,
        match_records,
        print_summary,
        ST_MATCHED,
    )

    print(f"下载报告: {REPORT}")
    entries = load_records_from_report(REPORT)
    print(f"记录 {len(entries)} 条")

    receipt_pdfs = collect_receipt_pdfs(DATA_DIR)
    print(f"回单 PDF {len(receipt_pdfs)} 个")
    if not receipt_pdfs:
        print("RESULT: 回单目录无 PDF")
        return 1

    out_root = REPORT.parent / "回单匹配"
    matched_dir = out_root / "已匹配"

    outcomes = match_records(entries, receipt_pdfs, matched_dir=matched_dir)
    counter = print_summary(outcomes)

    report_xlsx = out_root / "回单匹配报告.xlsx"
    ok = generate_xlsx_report(outcomes, report_xlsx)

    print()
    print("=== 分类统计 ===")
    for k, v in sorted(counter.items(), key=lambda x: -x[1]):
        print(f"  {k}: {v}")

    # 抽样展示匹配细节
    print()
    print("=== 抽样（一致的前 5 条）===")
    shown = 0
    for oc in outcomes:
        if oc.status == ST_MATCHED and shown < 5:
            e = oc.entry
            print(f"  {e.document_no} | {e.business_source} | 记录 {e.amount} → "
                  f"回单 {oc.receipt_amount} | 户名 {oc.receipt_payer[:20]}")
            shown += 1

    print()
    print("=== 抽样（未匹配类型，各 2 条）===")
    for status in [k for k in counter if k != ST_MATCHED]:
        n = 0
        for oc in outcomes:
            if oc.status == status and n < 2:
                e = oc.entry
                print(f"  [{status}] {e.document_no} | {e.business_source} | "
                      f"金额 {e.amount} | 汇出户名 {e.outgoing_account_name[:20] or '(空)'}")
                n += 1

    print()
    print(f"xlsx 报告: {'已生成' if ok else '失败'} -> {report_xlsx}")
    matched_n = counter.get(ST_MATCHED, 0)
    print(f"RESULT: 一致 {matched_n}/{len(outcomes)}, 报告={ok}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
