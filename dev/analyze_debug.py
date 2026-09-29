# -*- coding: utf-8 -*-
"""DEBUG 结果分析器 - dev/analyze_debug.py
=======================================

读取最近一次（或指定）DEBUG 采集目录，输出问题清单：
  1. 解析失败文件（parse_miss）——附件下载了但没解析出字段
  2. 无发票单据（no_invoice_on_doc）——查了但没采到发票
  3. 窗口排除（window_excluded）
  4. 状态/未付款剔除
  5. 异常（error）
  6. 字段缺失明细（低置信/无号码/无金额的发票记录）
  7. 附件被丢弃清单（非发票类）

用法：
    python dev/analyze_debug.py                # 最近一次 run
    python dev/analyze_debug.py <run_dir>      # 指定目录
"""

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEV_ROOT = ROOT / "output" / "input_vat_ledger_dev"


def latest_run() -> Path | None:
    if not DEV_ROOT.exists():
        return None
    runs = sorted([d for d in DEV_ROOT.glob("run_*") if d.is_dir()],
                  key=lambda p: p.stat().st_mtime, reverse=True)
    return runs[0] if runs else None


def load_events(run_dir: Path) -> list[dict]:
    trace = run_dir / "trace.jsonl"
    if not trace.exists():
        return []
    out = []
    for line in trace.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def main() -> None:
    run_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else latest_run()
    if run_dir is None or not run_dir.exists():
        print("未找到 DEBUG 采集目录（先用 --debug-run 跑一次）")
        return
    print(f"分析目录: {run_dir}")
    events = load_events(run_dir)
    print(f"事件总数: {len(events)}")
    kinds = Counter(e.get("kind", "?") for e in events)
    print("\n== 事件种类 ==")
    for k, n in kinds.most_common():
        print(f"  {k}: {n}")

    summary = run_dir / "summary.json"
    if summary.exists():
        try:
            s = json.loads(summary.read_text(encoding="utf-8"))
            print("\n== 运行汇总 ==")
            print(json.dumps(s.get("summary", s), ensure_ascii=False, indent=2))
        except Exception as e:
            print(f"  summary 读取失败: {e}")

    def dump_kind(kind: str, title: str, limit: int = 40) -> None:
        rows = [e for e in events if e.get("kind") == kind]
        if not rows:
            return
        print(f"\n== {title}（{len(rows)}）==")
        for e in rows[:limit]:
            detail = {k: v for k, v in e.items() if k not in ("ts", "kind")}
            print(f"  {e.get('ts','')} {json.dumps(detail, ensure_ascii=False)[:260]}")
        if len(rows) > limit:
            print(f"  … 另 {len(rows) - limit} 条见 trace.jsonl")

    dump_kind("error", "异常")
    dump_kind("parse_miss", "解析失败文件（下载了但无字段）")
    dump_kind("no_invoice_on_doc", "无发票单据")
    dump_kind("window_excluded", "窗口排除")
    dump_kind("open_detail_failed", "详情打开失败")
    dump_kind("attachments_empty", "无附件")
    dump_kind("date_filter_failed", "日期筛选失败")
    dump_kind("pool_unpaid_dropped", "未付款剔除")

    # 字段缺失扫描（从 dump/invoices_*.json）
    print("\n== 字段缺失扫描（dump/invoices_*.json）==")
    missing = []
    for f in sorted((run_dir / "dump").glob("invoices_*.json")) if \
            (run_dir / "dump").exists() else []:
        try:
            recs = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for r in recs or []:
            gaps = [k for k in ("invoice_no", "invoice_date", "seller_name",
                                "amount_total", "amount_tax")
                    if not r.get(k)]
            if gaps:
                missing.append((f.stem.replace("invoices_", ""),
                                r.get("invoice_type", ""), gaps,
                                r.get("data_source", ""), r.get("remark", "")))
    if not missing:
        print("  无缺失（全部 5 个关键字段齐全）")
    for doc, itype, gaps, src, remark in missing[:50]:
        print(f"  {doc} | {itype} | 缺{','.join(gaps)} | {src} | {remark[:40]}")

    print(f"\n采集目录: {run_dir}")
    print("（逐事件明细见 trace.jsonl；单据原始数据见 dump/）")


if __name__ == "__main__":
    main()
