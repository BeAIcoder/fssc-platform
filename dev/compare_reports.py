# -*- coding: utf-8 -*-
"""对比新旧 download_payments 下载报告.json 的每页数据。

重点：8月11（原项目 v3.5 exe 生成）vs 8月20（新打包 exe 生成）。
对比每条记录的 pages 页数 与 errors，找出页数变少（附件缺失）的记录。

用法: .venv/Scripts/python.exe dev/compare_reports.py
"""
import json
from pathlib import Path

OLD = Path(r"D:\Documents\AICode\Trae\zhaodaifei\output\download_payments\下载报告.json")
NEW = Path(r"D:\资产库\01-财税自动化\FSSC财务自动化平台\dist\付款单下载工具\output\download_payments\下载报告.json")


def load(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    old = load(OLD)
    new = load(NEW)
    print(f"旧记录数: {len(old)} / 新记录数: {len(new)}\n")

    # 以 document_no 为键
    old_map = {r.get("document_no"): r for r in old}
    new_map = {r.get("document_no"): r for r in new}

    # 1) 只存在于旧/新
    only_old = set(old_map) - set(new_map)
    only_new = set(new_map) - set(old_map)
    if only_old:
        print(f"【仅旧有（新缺）】 {len(only_old)} 条: {sorted(only_old)}")
    if only_new:
        print(f"【仅新有（旧缺）】 {len(only_new)} 条: {sorted(only_new)}")

    # 2) 页数对比
    print("\n【页数对比（旧 -> 新，页数减少 = 附件缺失）】")
    print(f"{'单据编号':<26} {'项目':<8} {'来源':<10} {'旧页':>4} {'新页':>4} {'差异':>5}")
    reduced = []
    for doc in sorted(set(old_map) & set(new_map)):
        or_ = old_map[doc]
        nr = new_map[doc]
        op, np_ = or_.get("pages"), nr.get("pages")
        if op != np_:
            proj = or_.get("project", "")[:8]
            src = or_.get("business_source", "")[:10]
            mark = "  <- 少了" if np_ < op else "  <- 多了"
            print(f"{doc:<26} {proj:<8} {src:<10} {op:>4} {np_:>4} {np_ - op:>+5}{mark}")
            if np_ < op:
                reduced.append((doc, or_.get("title", "")[:30], op, np_))

    # 3) errors 对比
    print("\n【errors 对比（旧->新）】")
    err_changed = 0
    for doc in sorted(set(old_map) & set(new_map)):
        oe = old_map[doc].get("errors") or []
        ne = new_map[doc].get("errors") or []
        if oe != ne:
            err_changed += 1
            print(f"  {doc}: 旧={oe} 新={ne}")
    if not err_changed:
        print("（errors 一致）")

    print("\n=== 页数减少汇总 ===")
    if not reduced:
        print("（无页数减少）")
    for doc, title, op, np_ in reduced:
        print(f"  {doc} [{title}] : {op} -> {np_} 页 (少 {op - np_} 页)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
