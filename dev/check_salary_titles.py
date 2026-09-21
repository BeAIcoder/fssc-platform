"""检查新报告里薪酬条目的 title/category 提取情况。只读。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

REPORT = Path(r"D:/Desktop/附件补全/26.8/download_payments/下载报告.json")


def main() -> int:
    import json
    from receipt_matcher import salary_category, salary_batch_key

    items = json.loads(REPORT.read_text(encoding="utf-8"))
    salary = [i for i in items if i.get("business_source") == "薪酬付款单"]
    print(f"薪酬条目 {len(salary)} 条\n")
    for i in salary:
        title = str(i.get("title", ""))
        print(f"  {i.get('document_no')} | 状态={i.get('status')} | ¥{i.get('amount')}")
        print(f"      title={title[:50]!r} → 类别={salary_category(title)!r} "
              f"批次={salary_batch_key(i.get('document_no',''))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
