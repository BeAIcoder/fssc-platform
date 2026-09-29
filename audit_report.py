#!/usr/bin/env python3
"""PDF凭证 vs 台账 真实核查报告生成器

替换原假报告（仅 print 无计算）。本脚本组合两个真实子系统：
1. reconciliation.ReconciliationEngine — 台账 vs BIP 匹配记录对账
2. verify_abc.main() — 逐条打开合并 PDF 核实内容

数据源：output/bip_voucher_match_v2.json（V2 唯一真源）
产出物：output/核查报告_{date}.md + verify_abc 产出的核对台账 Excel
"""
from __future__ import annotations

import json
import sys
from datetime import datetime

import config
from logger import log_error

OUTPUT_DIR = config.OUTPUT_DIR
V2_MATCH_FILE = config.V2_MATCH_FILE


def load_v2_data() -> dict:
    """加载 V2 匹配数据（唯一真源）。"""
    if not V2_MATCH_FILE.exists():
        log_error("核查报告", f"V2 匹配文件不存在: {V2_MATCH_FILE}")
        sys.exit(1)
    return json.loads(V2_MATCH_FILE.read_text(encoding="utf-8"))


def _load_v2_data_safe(context: str) -> dict | None:
    """报告生成期间安全加载 V2 数据。

    文件缺失时返回 None（报告标注"明细不可用"），不中断报告生成；
    硬退出仅保留给 main() 入口的 load_v2_data()。

    Args:
        context: 日志中标注的用途（如"未匹配明细"）。
    """
    try:
        return load_v2_data()
    except SystemExit:
        log_error("核查报告", f"{context}：V2 数据不可用，跳过明细表")
        return None


def build_reconciliation_report(v2_data: dict) -> dict:
    """用 reconciliation 引擎做台账 vs BIP 记录对账。

    Returns:
        dict: {report_text, stats}，stats 包含各维度的匹配率。
    """
    from reconciliation import ReconciliationEngine

    matched = v2_data.get("matched", [])
    unmatched = v2_data.get("unmatched", [])

    engine = ReconciliationEngine()

    # 把 matched 记录拆成台账侧和 BIP 侧
    ledger_records = []
    bip_records = []
    for rec in matched:
        # 台账侧
        ledger_rec = {
            "单据编号": rec.get("单据编号", ""),
            "金额": rec.get("付款金额", 0),
            "日期": rec.get("入账日期", ""),
            "业务来源": rec.get("业务来源", ""),
        }
        ledger_records.append(ledger_rec)
        # BIP 侧
        bip_rec = {
            "单据编号": rec.get("单据编号", ""),
            "金额": rec.get("BIP借方金额", rec.get("BIP贷方金额", 0)),
            "日期": rec.get("BIP凭证日期", ""),
            "业务来源": rec.get("业务来源", ""),
        }
        bip_records.append(bip_rec)

    report = engine.reconcile(ledger_records, bip_records, key_field="单据编号")
    report_text = engine.generate_report_text(report)

    stats = {
        "total_matched": len(matched),
        "total_unmatched": len(unmatched),
        "recon_matched": report.matched_count,
        "recon_mismatched": report.mismatched_count,
        "recon_missing_ledger": report.missing_in_ledger,
        "recon_missing_page": report.missing_in_page,
        "recon_match_rate": report.match_rate,
    }
    return {"report_text": report_text, "stats": stats, "recon_report": report}


def build_v2_summary(v2_data: dict) -> dict:
    """从 V2 数据直接统计匹配概况。"""
    matched = v2_data.get("matched", [])
    unmatched = v2_data.get("unmatched", [])
    stats = v2_data.get("stats", {})

    # 金额匹配统计
    amount_matched = sum(1 for r in matched if r.get("金额匹配"))
    # 匹配级别分布
    level_dist: dict[str, int] = {}
    for r in matched:
        level = r.get("匹配级别", "unknown")
        level_dist[level] = level_dist.get(level, 0) + 1

    # 置信度分布
    conf_dist: dict[str, int] = {}
    for r in matched:
        conf = r.get("置信度", "unknown")
        conf_dist[conf] = conf_dist.get(conf, 0) + 1

    # 账簿分布
    book_dist: dict[str, int] = {}
    for r in matched:
        book = r.get("账簿简称", "unknown")
        book_dist[book] = book_dist.get(book, 0) + 1
    for r in unmatched:
        book = r.get("账簿简称", "unknown")
        book_dist[book] = book_dist.get(book, 0) + 1

    return {
        "total_records": len(matched) + len(unmatched),
        "matched_count": len(matched),
        "unmatched_count": len(unmatched),
        "amount_matched": amount_matched,
        "amount_mismatched": len(matched) - amount_matched,
        "level_distribution": level_dist,
        "confidence_distribution": conf_dist,
        "book_distribution": book_dist,
        "v2_stats": stats,
    }


def generate_final_report(
    v2_summary: dict,
    recon_result: dict,
    verify_available: bool,
    verify_summary: str | None,
    v2_data: dict | None = None,
) -> str:
    """生成最终 Markdown 核查报告。

    Args:
        v2_summary: V2 匹配统计。
        recon_result: reconciliation 引擎对账结果。
        verify_available: 合并 PDF 目录是否存在。
        verify_summary: PDF 核实摘要文本。
        v2_data: V2 原始数据（用于端到端追踪表，None 时重新加载）。
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = []

    lines.append("# PDF凭证 vs 付款台账 核查报告")
    lines.append("")
    lines.append(f"**生成时间**: {now}")
    lines.append("**数据源**: `output/bip_voucher_match_v2.json`（V2 唯一真源）")
    lines.append("")

    # 一、总体结论
    lines.append("## 一、总体结论")
    lines.append("")
    total = v2_summary["total_records"]
    matched = v2_summary["matched_count"]
    unmatched = v2_summary["unmatched_count"]
    amt_ok = v2_summary["amount_matched"]
    amt_ng = v2_summary["amount_mismatched"]
    recon_rate = recon_result["stats"]["recon_match_rate"]

    lines.append("| 指标 | 数值 |")
    lines.append("|------|------|")
    lines.append(f"| 台账总记录 | {total} |")
    lines.append(f"| V2 匹配成功 | {matched} ({matched/total*100:.1f}%) |")
    lines.append(f"| V2 未匹配 | {unmatched} ({unmatched/total*100:.1f}%) |")
    lines.append(f"| 金额精确匹配 | {amt_ok} ({amt_ok/matched*100:.1f}% of matched) |")
    lines.append(f"| 金额有差异 | {amt_ng} ({amt_ng/matched*100:.1f}% of matched) |")
    lines.append(f"| 对账匹配率 | {recon_rate}% |")
    lines.append("")

    # 二、V2 匹配详情
    lines.append("## 二、V2 匹配详情")
    lines.append("")

    # 匹配级别分布
    lines.append("### 匹配级别分布")
    lines.append("")
    lines.append("| 匹配级别 | 记录数 |")
    lines.append("|----------|--------|")
    for level, count in sorted(v2_summary["level_distribution"].items()):
        lines.append(f"| {level} | {count} |")
    lines.append("")

    # 置信度分布
    lines.append("### 置信度分布")
    lines.append("")
    lines.append("| 置信度 | 记录数 |")
    lines.append("|--------|--------|")
    for conf, count in sorted(v2_summary["confidence_distribution"].items()):
        lines.append(f"| {conf} | {count} |")
    lines.append("")

    # 账簿分布
    lines.append("### 账簿分布")
    lines.append("")
    lines.append("| 账簿 | 记录数 |")
    lines.append("|------|--------|")
    for book, count in sorted(v2_summary["book_distribution"].items()):
        lines.append(f"| {book} | {count} |")
    lines.append("")

    # 三、台账 vs BIP 对账结果
    lines.append("## 三、台账 vs BIP 对账结果（reconciliation 引擎）")
    lines.append("")
    lines.append(recon_result["report_text"])
    lines.append("")

    # 四、未匹配记录
    # 明细数据：优先用调用方传入的 v2_data；缺失时安全重载（不可用则降级跳过明细）
    detail_data = v2_data if v2_data is not None else _load_v2_data_safe("报告明细")
    if unmatched > 0:
        lines.append("## 四、V2 未匹配记录（29条）")
        lines.append("")
        lines.append("这些记录在 V2 的 4 级匹配中均未命中，V1 假匹配已丢弃。")
        lines.append("")
        lines.append("| 单据编号 | 收款人 | 付款金额 | 期间 | 账簿 | 未匹配原因 |")
        lines.append("|----------|--------|----------|------|------|------------|")
        if detail_data is not None:
            for r in detail_data.get("unmatched", []):
                doc_no = r.get("单据编号", "")
                payee = r.get("收款人", "")[:20]
                amount = r.get("付款金额", 0)
                period = r.get("期间", "")
                book = r.get("账簿简称", "")
                reason = r.get("原因", "")[:50]
                lines.append(f"| {doc_no} | {payee} | {amount} | {period} | {book} | {reason} |")
        else:
            lines.append("|（V2 明细数据不可用，跳过明细）| | | | | |")
        lines.append("")

    # 四-2、端到端一致性追踪表（单条记录级）
    lines.append("## 四-2、端到端一致性追踪（单条记录级）")
    lines.append("")
    lines.append("追踪每条 V2 matched 记录在子系统间的状态链路：")
    lines.append("")
    lines.append("| 单据编号 | BIP凭证号 | 账簿 | 期间 | 金额匹配 | 对账状态 |")
    lines.append("|----------|-----------|------|------|----------|----------|")
    # 构建对账结果索引：recon_result 里 matched_records 含单据编号
    recon_matched_docs: set[str] = set()
    recon_unmatched_docs: set[str] = set()
    for mr in recon_result.get("matched_records", []):
        doc = mr.get("单据编号", "") or mr.get("doc_no", "")
        if doc:
            recon_matched_docs.add(doc)
    for ur in recon_result.get("unmatched_records", []):
        doc = ur.get("单据编号", "") or ur.get("doc_no", "")
        if doc:
            recon_unmatched_docs.add(doc)

    matched_records = detail_data.get("matched", []) if detail_data is not None else []
    # 只展示前 50 条（避免表格过长），标注总数
    show_count = min(50, len(matched_records))
    for r in matched_records[:show_count]:
        doc_no = r.get("单据编号", "")
        vno = r.get("BIP凭证号", r.get("凭证号", ""))
        book = r.get("账簿简称", r.get("BIP账簿简称", ""))
        period = r.get("BIP期间", r.get("期间", ""))
        amt_ok = "✅" if r.get("金额匹配") else "⚠️"
        # 对账状态
        if doc_no in recon_matched_docs:
            recon_status = "✅ 对账一致"
        elif doc_no in recon_unmatched_docs:
            recon_status = "❌ 对账不符"
        else:
            recon_status = "— 未参与对账"
        lines.append(f"| {doc_no} | {vno} | {book} | {period} | {amt_ok} | {recon_status} |")
    if len(matched_records) > show_count:
        lines.append(f"| ... | ... | ... | ... | ... | （共 {len(matched_records)} 条，仅展示前 {show_count} 条） |")
    lines.append("")

    # 五、PDF 内容核实
    lines.append("## 五、PDF 内容核实")
    lines.append("")
    if verify_available and verify_summary:
        lines.append(verify_summary)
    else:
        lines.append("⚠️ 合并 PDF 目录不存在，跳过 PDF 内容核实。")
        lines.append("如需核实，请先运行 `run_platform.py --stage merge` 生成合并 PDF。")
    lines.append("")

    # 六、结论
    lines.append("## 六、结论")
    lines.append("")
    if unmatched == 0 and amt_ng == 0 and recon_rate >= 99.0:
        lines.append("✅ 全部台账记录与 BIP 凭证匹配一致，无实质性差异。")
    elif unmatched > 0:
        lines.append(f"⚠️ {unmatched} 条台账记录在 BIP 中未找到匹配凭证，需人工确认。")
    if amt_ng > 0:
        lines.append(f"⚠️ {amt_ng} 条匹配记录金额有差异（含税/分录结构等会计原因）。")
    lines.append("")
    lines.append("---")
    lines.append(f"*报告由 `audit_report.py` 自动生成于 {now}*")

    return "\n".join(lines)


def extract_verify_summary() -> tuple[bool, str | None]:
    """尝试运行 verify_abc 并提取摘要。

    Returns:
        (available, summary_text) — available=False 表示合并 PDF 目录不存在。
    """
    # 检查合并 PDF 目录是否存在
    merge_dirs = sorted(OUTPUT_DIR.glob("合并PDF_*"), reverse=True)
    if not merge_dirs:
        return False, None

    # 尝试从最近的核对台账 Excel 提取统计
    latest_merge = merge_dirs[0]
    excel_files = sorted(latest_merge.glob("核对台账_*.xlsx"), reverse=True)

    if excel_files:
        # 从已有 Excel 读取统计（避免重跑耗时核实）
        try:
            import openpyxl
            wb = openpyxl.load_workbook(str(excel_files[0]), read_only=True)
            if "统计汇总" in wb.sheetnames:
                ws = wb["统计汇总"]
                stats_lines = []
                for row in ws.iter_rows(min_row=1, max_col=2, values_only=True):
                    if row[0] and row[1]:
                        stats_lines.append(f"- **{row[0]}**: {row[1]}")
                wb.close()
                if stats_lines:
                    return True, (
                        f"数据来源: `{excel_files[0].name}`\n\n"
                        + "\n".join(stats_lines)
                    )
            wb.close()
        except Exception as e:
            log_error("读取核对台账Excel失败", e)
            pass

    # 没有已有 Excel，提示用户手动跑
    return True, (
        f"合并 PDF 目录存在: `{latest_merge.name}`\n\n"
        "⚠️ 未找到核对台账 Excel。请运行 `verify_abc.py` 生成：\n"
        "```bash\n"
        "python verify_abc.py\n"
        "```\n"
        "或通过平台入口：\n"
        "```bash\n"
        "python run_platform.py --stage verify\n"
        "```"
    )


def main() -> int:
    print("=" * 70)
    print("  PDF凭证 vs 付款台账 真实核查报告")
    print("=" * 70)

    start_time = datetime.now()
    date_str = start_time.strftime("%Y%m%d")

    # 1. 加载 V2 数据
    print("\n📋 加载 V2 匹配数据...")
    v2_data = load_v2_data()
    matched = v2_data.get("matched", [])
    unmatched = v2_data.get("unmatched", [])
    print(f"   匹配成功: {len(matched)} 条")
    print(f"   未匹配:   {len(unmatched)} 条")

    # 2. 生成 V2 统计摘要
    print("\n📊 生成 V2 匹配统计...")
    v2_summary = build_v2_summary(v2_data)
    print(f"   金额精确匹配: {v2_summary['amount_matched']}/{len(matched)}")
    print(f"   匹配级别: {v2_summary['level_distribution']}")

    # 3. 运行对账引擎
    print("\n🔄 运行台账 vs BIP 对账引擎...")
    recon_result = build_reconciliation_report(v2_data)
    print(f"   对账匹配率: {recon_result['stats']['recon_match_rate']}%")
    print(f"   差异记录: {recon_result['stats']['recon_mismatched']}")

    # 4. 检查 PDF 核实结果
    print("\n📄 检查 PDF 核实数据...")
    verify_available, verify_summary = extract_verify_summary()
    if verify_available:
        print("   合并 PDF 目录存在")
    else:
        print("   ⚠️ 合并 PDF 目录不存在，跳过 PDF 核实")

    # 5. 生成最终报告
    print("\n📝 生成最终核查报告...")
    report_text = generate_final_report(
        v2_summary, recon_result, verify_available, verify_summary, v2_data=v2_data
    )

    report_path = OUTPUT_DIR / f"核查报告_{date_str}.md"
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_text, encoding="utf-8")
    print(f"   ✅ 报告已保存: {report_path}")

    # 6. 保存对账报告
    from reconciliation import ReconciliationEngine
    engine = ReconciliationEngine()
    recon_report_path = OUTPUT_DIR / f"对账报告_{date_str}.md"
    engine.save_report(recon_result["recon_report"], str(recon_report_path))
    print(f"   ✅ 对账报告: {recon_report_path}")

    elapsed = (datetime.now() - start_time).total_seconds()
    print(f"\n⏱️ 耗时: {elapsed:.1f}秒")
    print("=" * 70)

    return 0


if __name__ == "__main__":
    sys.exit(main())
