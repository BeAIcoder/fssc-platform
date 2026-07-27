"""
回单匹配 + 自动核对 + 分类输出 - match_and_verify.py
=====================================================
全量运行匹配 → 逐条自动核对 → 核对一致的放入 verified/，未通过的放入 unverified/

核对维度（可配置）:
  1. 金额一致: 回单金额与台账金额误差 ≤ 0.5%
  2. 收款人一致: 回单收款人与台账收款人模糊匹配通过
  3. 日期接近: 回单日期与台账付款日期差 ≤ 7天

输出:
  output/BankReceiptMatch/verified/    — 核对通过的裁切回单
  output/BankReceiptMatch/unverified/  — 未通过核对的记录
  output/BankReceiptMatch/verified_report.xlsx — 核对报告
  output/BankReceiptMatch/verified_summary.md  — 核对摘要

用法:
  python match_and_verify.py
  python match_and_verify.py --strict  # 严格模式（金额误差≤0.1%，日期差≤3天）
"""

import os
import sys
import argparse
import shutil
import re
import json
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass, field
from collections import Counter

import pandas as pd

from ledger_reader import LedgerReader
from match_engine import WeightedMatchEngine, MatchResult, ScoreDetail, MATCH_DIR
from receipt_cutter import ReceiptSlice

# ── 路径 ──
PROJECT_ROOT = Path(__file__).resolve().parent
VERIFIED_DIR = MATCH_DIR / "verified"
UNVERIFIED_DIR = MATCH_DIR / "unverified"


@dataclass
class VerificationResult:
    """单条核对结果"""
    record: any  # PaymentRecord
    match_result: MatchResult
    verified: bool = False
    amount_ok: bool = False
    payee_ok: bool = False
    date_ok: bool = False
    details: str = ""

    def to_dict(self) -> dict:
        d = self.match_result.to_dict()
        d["verified"] = self.verified
        d["amount_ok"] = self.amount_ok
        d["payee_ok"] = self.payee_ok
        d["date_ok"] = self.date_ok
        d["verify_details"] = self.details
        return d


class AutoVerifier:
    """自动核对器"""

    def __init__(
        self,
        amount_tolerance: float = 0.005,  # 0.5%
        date_max_gap: int = 7,            # 天
        strict: bool = False,
    ):
        self.amount_tolerance = amount_tolerance
        self.date_max_gap = date_max_gap
        if strict:
            self.amount_tolerance = 0.001  # 0.1%
            self.date_max_gap = 3

    # 国税局/税务局关键词 — 税款缴纳回单中收款人名称与台账不同
    TAX_KEYWORDS = ("国税局", "税务局", "地税局", "税务")

    def verify(self, match_result: MatchResult) -> VerificationResult:
        """逐条核对"""
        record = match_result.record
        slice_obj = match_result.best_slice
        sd = match_result.score_detail

        checks = []
        all_ok = True
        is_split = match_result.split_count > 0
        is_tax = any(kw in record.payee_name for kw in self.TAX_KEYWORDS)
        is_manual = "人工" in match_result.note

        # 1. 金额核对
        amount_ok = False
        if slice_obj and record.amount > 0:
            # 拆单匹配时用合计金额核对
            compare_amount = match_result.split_total if (is_split and match_result.split_total > 0) else slice_obj.amount
            error = abs(compare_amount - record.amount) / record.amount
            amount_ok = error <= self.amount_tolerance

            # 合并匹配（多笔台账→1笔回单）：回单金额≥台账金额即通过
            if not amount_ok and is_manual and compare_amount >= record.amount:
                amount_ok = True
                checks.append(
                    f"金额: 台账¥{record.amount:,.2f} vs 回单¥{compare_amount:,.2f} "
                    f"(合并匹配,回单≥台账) ✅"
                )
            elif is_split and match_result.split_total > 0:
                checks.append(
                    f"金额: 台账¥{record.amount:,.2f} vs 拆单{match_result.split_count}笔合计¥{compare_amount:,.2f} "
                    f"(误差{error*100:.2f}%) {'✅' if amount_ok else '❌'}"
                )
            else:
                checks.append(
                    f"金额: 台账¥{record.amount:,.2f} vs 回单¥{compare_amount:,.2f} "
                    f"(误差{error*100:.2f}%) {'✅' if amount_ok else '❌'}"
                )
        else:
            checks.append(f"金额: 无法核对")
            amount_ok = False

        if not amount_ok:
            all_ok = False

        # 2. 收款人核对（基于评分中的收款人分）
        payee_ok = False
        if sd and sd.payee_score >= 15:
            payee_ok = True
        # 国税局/税务局：税款缴纳回单中收款人名称通常不同，只要金额+日期通过即可
        if is_tax and amount_ok:
            payee_ok = True
            checks.append(
                f"收款人: 台账[{record.payee_name}] vs 回单[{slice_obj.payee if slice_obj else ''}] "
                f"(✅ 税款缴纳放宽)"
            )
        elif slice_obj:
            checks.append(
                f"收款人: 台账[{record.payee_name}] vs 回单[{slice_obj.payee}] "
                f"({'✅' if payee_ok else '❌'})"
            )
        else:
            checks.append(f"收款人: 无法核对")

        if not payee_ok:
            all_ok = False

        # 3. 日期核对（多候选放宽到45天，拆单放宽到90天，正常7天）
        date_ok = False
        if match_result.status == "multi_candidate":
            date_window = 45
        elif is_split:
            date_window = 90  # 拆单支付可能跨月，放宽到90天
        else:
            date_window = self.date_max_gap
        if record.actual_payment_date and slice_obj and slice_obj.date:
            ld = self._parse_date(record.actual_payment_date)
            rd = self._parse_date(slice_obj.date)
            if ld and rd:
                diff = abs((ld - rd).days)
                date_ok = diff <= date_window
                checks.append(
                    f"日期: 台账{record.actual_payment_date} vs 回单{slice_obj.date} "
                    f"(差{diff}天) {'✅' if date_ok else '❌'}"
                )
            else:
                checks.append(f"日期: 解析失败")
        else:
            checks.append(f"日期: 无数据")

        if not date_ok:
            all_ok = False

        # 综合判断：matched 或 multi_candidate 且三项检查都通过
        match_ok = match_result.status in ("matched", "multi_candidate")
        verified = all_ok and match_ok

        return VerificationResult(
            record=record,
            match_result=match_result,
            verified=verified,
            amount_ok=amount_ok,
            payee_ok=payee_ok,
            date_ok=date_ok,
            details=" | ".join(checks),
        )

    @staticmethod
    def _parse_date(s: str):
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y年%m月%d日"):
            try:
                return datetime.strptime(s.strip(), fmt)
            except Exception as e:
                print(f"  ⚠️ 日期解析失败 '{s.strip()}': {e}")
                continue
        return None


def run_full_pipeline(strict: bool = False):
    """执行完整流水线：匹配 → 核对 → 分类"""
    print()
    print("=" * 70)
    print("   回单匹配 + 自动核对 + 分类输出")
    print("   模式:", "严格" if strict else "标准")
    print("=" * 70)

    # ── 步骤0: 清空输出目录（避免多次运行产生递增编号的重复文件） ──
    for clean_dir in [MATCH_DIR / "matched", VERIFIED_DIR, UNVERIFIED_DIR]:
        if clean_dir.exists():
            for f in clean_dir.glob("*.pdf"):
                f.unlink()
            count = len(list(clean_dir.glob("*.pdf")))
            if count == 0:
                print(f"  🧹 已清空 {clean_dir.name}/")

    # ── 步骤1: 读取台账 ──
    print("\n📂 [1/5] 读取台账...")
    reader = LedgerReader()
    records = reader.read_all()
    reader.print_summary(records)

    # ── 步骤2: 执行匹配 ──
    print("\n🔍 [2/5] 执行匹配...")
    engine = WeightedMatchEngine(threshold=60)
    pdfs = engine.collect_all_pdfs()
    engine.build_index(pdfs, verbose=False)
    results = engine.match(records, pdfs, verbose=True)

    # ── 步骤2.5: 加载人工匹配结果补充 ──
    manual_match_file = MATCH_DIR / "_匹配结果_最终.json"
    if manual_match_file.exists():
        print(f"\n📋 [2.5/5] 加载人工匹配结果...")
        manual_data = json.loads(manual_match_file.read_text(encoding="utf-8"))
        # 构建人工匹配索引: payment_no -> match_info
        manual_index = {}
        for r in manual_data:
            pno = r.get("payment_no", "")
            ms = r.get("match_status", "")
            if pno and ms == "matched" and "人工" in str(r.get("match_note", "")):
                manual_index[pno] = r

        if manual_index:
            # 补充自动匹配未命中的记录
            auto_matched_pnos = {r.record.payment_no for r in results if r.status in ("matched", "multi_candidate")}
            supplemented = 0
            for i, mr in enumerate(results):
                if mr.record.payment_no in manual_index and mr.status not in ("matched", "multi_candidate"):
                    info = manual_index[mr.record.payment_no]
                    # 更新匹配结果
                    mr.status = "matched"
                    mr.best_score = info.get("match_score", 100.0)
                    mr.note = info.get("match_note", "人工匹配")
                    mr.output_pdf = info.get("output_pdf", "")
                    # 设置核对用的分数详情
                    mr.score_detail = ScoreDetail(
                        amount_score=30.0, date_score=25.0, payee_score=25.0,
                        account_score=10.0, bank_score=10.0, total=100.0,
                    )
                    # 为人工匹配创建合成的 ReceiptSlice（用于核对）
                    matched_amt_str = str(info.get("matched_amount", ""))
                    amt_match = re.search(r'([\d,]+\.?\d*)', matched_amt_str)
                    slice_amount = 0.0
                    if amt_match:
                        extracted_amt = float(amt_match.group(1).replace(',', ''))
                        if "拆单" in matched_amt_str:
                            # 拆单：台账金额=总额，回单金额=首笔金额
                            mr.split_total = mr.record.amount
                            mr.split_count = 2  # 标记为拆单
                            slice_amount = extracted_amt
                        elif "合计" in matched_amt_str:
                            # 合并：多笔台账→1笔回单，回单金额=合计
                            mr.split_total = extracted_amt
                            mr.split_count = 1  # 标记为合并匹配
                            slice_amount = extracted_amt
                        else:
                            slice_amount = extracted_amt
                    else:
                        slice_amount = mr.record.amount

                    mr.best_slice = ReceiptSlice(
                        page_idx=0, y_top=0, y_bottom=0,
                        title="", amount=slice_amount, amount_raw="",
                        payer=str(info.get("matched_payer", mr.record.outgoing_account_name or "")),
                        payee=str(info.get("matched_payee", mr.record.payee_name)),
                        date=str(info.get("matched_date", mr.record.actual_payment_date)),
                        receipt_no="", remark="",
                        bank_type=mr.record.bank_type or "", text="",
                    )
                    supplemented += 1
            print(f"   人工匹配补充: {supplemented} 条")

    # ── 步骤3: 自动核对 ──
    print(f"\n🔬 [3/5] 自动核对...")
    verifier = AutoVerifier(strict=strict)
    verifications = []

    matched_results = [r for r in results if r.status in ("matched", "multi_candidate")]
    print(f"   待核对: {len(matched_results)} 条匹配记录 (含 {sum(1 for r in results if r.status == 'multi_candidate')} 条多候选)")

    for i, mr in enumerate(matched_results):
        vr = verifier.verify(mr)
        verifications.append(vr)
        if (i + 1) % 50 == 0:
            verified_count = sum(1 for v in verifications if v.verified)
            print(f"      进度 {i + 1}/{len(matched_results)} (通过 {verified_count})")

    # 未匹配的也记录（直接标记未通过）
    for mr in results:
        if mr.status not in ("matched", "multi_candidate"):
            vr = VerificationResult(
                record=mr.record,
                match_result=mr,
                verified=False,
                details=f"匹配状态: {mr.status}",
            )
            verifications.append(vr)

    # ── 步骤4: 分类输出 ──
    print(f"\n📁 [4/5] 分类输出...")
    VERIFIED_DIR.mkdir(parents=True, exist_ok=True)
    UNVERIFIED_DIR.mkdir(parents=True, exist_ok=True)

    verified_list = []
    unverified_list = []

    for vr in verifications:
        if vr.verified:
            verified_list.append(vr)
        else:
            unverified_list.append(vr)

    # 复制已验证的回单到 verified/
    verified_pdfs = []
    for vr in verified_list:
        mr = vr.match_result
        if mr.output_pdf:
            src = MATCH_DIR / "matched" / mr.output_pdf
            if src.exists():
                dst = VERIFIED_DIR / mr.output_pdf
                shutil.copy2(str(src), str(dst))
                verified_pdfs.append(mr.output_pdf)

    # 复制未验证的记录到 unverified/
    for vr in unverified_list:
        mr = vr.match_result
        if mr.output_pdf:
            src = MATCH_DIR / "matched" / mr.output_pdf
            if src.exists():
                dst = UNVERIFIED_DIR / mr.output_pdf
                shutil.copy2(str(src), str(dst))

    print(f"   ✅ 已验证: {len(verified_list)} 条 → verified/ ({len(verified_pdfs)} 文件)")
    print(f"   ❌ 未通过: {len(unverified_list)} 条 → unverified/")

    # ── 步骤5: 生成报告 ──
    print(f"\n📊 [5/5] 生成核对报告...")
    # 2.3 幂等改进：时间戳精度降至日期级（%Y%m%d），同天重跑 overwrite 而非累积新文件
    timestamp = datetime.now().strftime("%Y%m%d")

    # Excel 报告
    report_file = MATCH_DIR / f"verified_report_{timestamp}.xlsx"
    rows = [vr.to_dict() for vr in verifications]
    df = pd.DataFrame(rows)

    with pd.ExcelWriter(report_file, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="全部核对", index=False)
        df_v = df[df["verified"] == True]
        df_u = df[df["verified"] == False]
        if len(df_v) > 0:
            df_v.to_excel(writer, sheet_name="已验证", index=False)
        if len(df_u) > 0:
            df_u.to_excel(writer, sheet_name="未通过", index=False)

    # Markdown 摘要
    summary = generate_verification_summary(verifications, strict)
    summary_file = MATCH_DIR / f"verified_summary_{timestamp}.md"
    summary_file.write_text(summary, encoding="utf-8")

    # 终端摘要
    print_verification_summary(verifications, verified_list, unverified_list)

    # 列出未通过的详细原因
    if unverified_list:
        print(f"\n{'─' * 70}")
        print(f"  未通过明细 ({len(unverified_list)} 条):")
        for vr in unverified_list:
            icon = "⚠️" if vr.match_result.status == "multi_candidate" else "❌"
            reason = []
            if not vr.amount_ok and vr.match_result.status == "matched":
                reason.append("金额不符")
            if not vr.payee_ok and vr.match_result.status == "matched":
                reason.append("收款人不符")
            if not vr.date_ok and vr.match_result.status == "matched":
                reason.append("日期偏差大")
            if vr.match_result.status != "matched":
                reason.append(f"匹配状态:{vr.match_result.status}")
            reason_str = ", ".join(reason) if reason else vr.details[:60]
            print(f"  {icon} {vr.record.payment_no} | {vr.record.payee_name} | ¥{vr.record.amount:,.2f} | {reason_str}")

    print(f"\n{'=' * 70}")
    print(f"  完成！")
    print(f"  📁 已验证回单: {VERIFIED_DIR} ({len(verified_pdfs)} 个文件)")
    print(f"  📁 未通过记录: {UNVERIFIED_DIR}")
    print(f"  📊 Excel报告:  {report_file}")
    print(f"  📝 摘要报告:  {summary_file}")
    print(f"{'=' * 70}")

    # ── 步骤6: 完整性自检 ──
    check_completeness(verifications)

    return verifications


def check_completeness(verifications: list) -> dict:
    """附件/回单/凭证三项完整性自检。

    检查内容:
      1. 附件完整性: 每条AP类记录是否有 print_*.pdf 和 *合并*.pdf
      2. 回单完整性: verified/ 目录PDF数量与核对通过数一致
      3. 凭证完整性: 每条有会计凭证号的记录在BIP中有匹配且PDF已打印

    输出终端报告 + completeness_report.md
    """
    from pathlib import Path as _P
    import config

    PROJECT_ROOT = _P(__file__).resolve().parent
    OUTPUT_DIR = config.OUTPUT_DIR
    RECORDS_DIR = OUTPUT_DIR / "records"
    VERIFIED_DIR = MATCH_DIR / "verified"
    BIP_PDF_DIR = config.BIP_PDF_DIR
    BIP_MATCH_FILE = config.V2_MATCH_FILE  # [2026-07-17] 统一真源=V2；V1已废弃归档

    print(f"\n{'─' * 70}")
    print(f"  📋 完整性自检")
    print(f"{'─' * 70}")

    issues = []

    # ── 1. 附件完整性 ──
    print(f"\n  [1/3] 附件完整性检查...")
    ap_records = [v for v in verifications if "AP" in v.record.document_no]
    missing_print = []
    missing_merge = []
    missing_folder = []

    for vr in ap_records:
        doc_no = vr.record.document_no
        # 搜索 records/ 目录下的文件夹
        folder_found = False
        for project_dir in RECORDS_DIR.iterdir() if RECORDS_DIR.exists() else []:
            if not project_dir.is_dir():
                continue
            for fee_dir in project_dir.iterdir():
                if not fee_dir.is_dir():
                    continue
                doc_dir = fee_dir / doc_no
                if doc_dir.is_dir():
                    folder_found = True
                    has_print = any(doc_dir.glob("print_*.pdf"))
                    has_merge = any(doc_dir.glob("*合并*.pdf"))
                    if not has_print:
                        missing_print.append(doc_no)
                    if not has_merge:
                        missing_merge.append(doc_no)
                    break
            if folder_found:
                break

        if not folder_found:
            missing_folder.append(doc_no)

    attach_ok = len(missing_folder) == 0 and len(missing_print) == 0 and len(missing_merge) == 0
    print(f"     AP类记录: {len(ap_records)} 条")
    print(f"     缺文件夹: {len(missing_folder)}")
    print(f"     缺打印PDF: {len(missing_print)}")
    print(f"     缺合并PDF: {len(missing_merge)}")
    if attach_ok:
        print(f"     ✅ 附件完整性通过")
    else:
        for dno in (missing_folder + missing_print + missing_merge)[:5]:
            issues.append(f"附件: {dno}")
            print(f"     ❌ {dno}")

    # ── 2. 回单完整性 ──
    print(f"\n  [2/3] 回单完整性检查...")
    verified_count = sum(1 for v in verifications if v.verified)
    verified_pdf_count = len(list(VERIFIED_DIR.glob("*.pdf"))) if VERIFIED_DIR.exists() else 0
    receipt_ok = verified_pdf_count >= verified_count
    print(f"     核对通过: {verified_count} 条")
    print(f"     verified/ PDF: {verified_pdf_count} 个")
    if receipt_ok:
        print(f"     ✅ 回单完整性通过")
    else:
        issues.append(f"回单: verified PDF {verified_pdf_count} < 通过数 {verified_count}")
        print(f"     ⚠️ verified PDF数({verified_pdf_count}) < 通过数({verified_count})")

    # ── 3. 凭证完整性 ──
    print(f"\n  [3/3] 凭证完整性检查...")
    bip_matched = []
    if BIP_MATCH_FILE.exists():
        bip_data = json.loads(BIP_MATCH_FILE.read_text(encoding="utf-8"))
        bip_matched = bip_data.get("matched", [])

    bip_index = {}
    for r in bip_matched:
        pno = r.get("单据编号", "")
        if pno:
            bip_index[pno] = r

    existing_pdfs = set(f.stem for f in BIP_PDF_DIR.glob("*.pdf")) if BIP_PDF_DIR.exists() else set()

    voucher_missing_match = []
    voucher_missing_pdf = []

    for vr in verifications:
        if not vr.record.accounting_voucher_no:
            continue
        doc_no = vr.record.document_no
        if doc_no in bip_index:
            info = bip_index[doc_no]
            book = info.get("BIP账簿简称", "")
            period = info.get("BIP期间", "")
            voucher = info.get("BIP凭证号", "")
            pdf_key = f"{book}_{period}_{voucher}"
            if pdf_key not in existing_pdfs:
                voucher_missing_pdf.append((doc_no, pdf_key))
        else:
            voucher_missing_match.append(doc_no)

    voucher_ok = len(voucher_missing_match) == 0 and len(voucher_missing_pdf) == 0
    print(f"     BIP匹配总数: {len(bip_matched)} 条")
    print(f"     缺BIP匹配: {len(voucher_missing_match)} 条")
    print(f"     缺凭证PDF: {len(voucher_missing_pdf)} 条")
    if voucher_ok:
        print(f"     ✅ 凭证完整性通过")
    else:
        for dno in voucher_missing_match[:5]:
            issues.append(f"凭证匹配: {dno}")
            print(f"     ❌ 缺匹配: {dno}")
        for dno, key in voucher_missing_pdf[:10]:
            issues.append(f"凭证PDF: {dno} → {key}.pdf")
            print(f"     ❌ 缺PDF: {dno} → {key}.pdf")
        if len(voucher_missing_pdf) > 10:
            print(f"     ... 还有 {len(voucher_missing_pdf) - 10} 条缺PDF")

    # ── 汇总 ──
    all_ok = attach_ok and receipt_ok and voucher_ok
    print(f"\n{'─' * 70}")
    if all_ok:
        print(f"  ✅ 完整性自检全部通过")
    else:
        print(f"  ⚠️ 完整性自检发现 {len(issues)} 项问题")
    print(f"{'─' * 70}")

    # 保存报告
    report_lines = [
        "# 完整性自检报告",
        f"\n**生成时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"\n## 检查结果",
        f"| 检查项 | 状态 |",
        f"|--------|------|",
        f"| 附件完整性 | {'✅ 通过' if attach_ok else '❌ 有问题'} |",
        f"| 回单完整性 | {'✅ 通过' if receipt_ok else '⚠️ 注意'} |",
        f"| 凭证完整性 | {'✅ 通过' if voucher_ok else '❌ 有问题'} |",
        f"\n## 详细数据",
        f"- AP类记录: {len(ap_records)} 条",
        f"- 缺文件夹: {len(missing_folder)}",
        f"- 缺打印PDF: {len(missing_print)}",
        f"- 缺合并PDF: {len(missing_merge)}",
        f"- 核对通过: {verified_count} 条",
        f"- verified/ PDF: {verified_pdf_count} 个",
        f"- BIP匹配总数: {len(bip_matched)} 条",
        f"- 缺BIP匹配: {len(voucher_missing_match)} 条",
        f"- 缺凭证PDF: {len(voucher_missing_pdf)} 条",
    ]
    if issues:
        report_lines.append(f"\n## 问题清单")
        for issue in issues:
            report_lines.append(f"- {issue}")

    report_file = MATCH_DIR / "completeness_report.md"
    report_file.write_text("\n".join(report_lines), encoding="utf-8")
    print(f"  📝 完整性报告: {report_file}")

    return {
        "attach_ok": attach_ok,
        "receipt_ok": receipt_ok,
        "voucher_ok": voucher_ok,
        "all_ok": all_ok,
        "issues": issues,
    }


def generate_verification_summary(verifications: list, strict: bool) -> str:
    """生成核对摘要 Markdown"""
    total = len(verifications)
    verified = [v for v in verifications if v.verified]
    unverified = [v for v in verifications if not v.verified]

    lines = []
    lines.append(f"# 回单匹配核对报告")
    lines.append(f"\n**生成时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"**模式**: {'严格' if strict else '标准'}")
    lines.append(f"\n## 总体统计")
    lines.append(f"\n| 指标 | 数值 |")
    lines.append(f"|------|------|")
    lines.append(f"| 台账总数 | {total} |")
    lines.append(f"| 核对通过 | {len(verified)} |")
    lines.append(f"| 未通过 | {len(unverified)} |")
    lines.append(f"| 通过率 | {len(verified)/total*100:.1f}% |" if total > 0 else "")

    # 按台账类型
    source_stats = {}
    for v in verifications:
        st = v.record.source_type
        if st not in source_stats:
            source_stats[st] = {"total": 0, "verified": 0}
        source_stats[st]["total"] += 1
        if v.verified:
            source_stats[st]["verified"] += 1

    lines.append(f"\n## 按台账类型")
    lines.append(f"\n| 台账类型 | 总数 | 通过 | 通过率 |")
    lines.append(f"|----------|------|------|--------|")
    for st, stats in sorted(source_stats.items()):
        rate = stats["verified"] / stats["total"] * 100 if stats["total"] > 0 else 0
        lines.append(f"| {st} | {stats['total']} | {stats['verified']} | {rate:.1f}% |")

    # 按银行
    bank_stats = {}
    for v in verifications:
        bk = v.record.bank_type or "?"
        if bk not in bank_stats:
            bank_stats[bk] = {"total": 0, "verified": 0}
        bank_stats[bk]["total"] += 1
        if v.verified:
            bank_stats[bk]["verified"] += 1

    lines.append(f"\n## 按银行")
    lines.append(f"\n| 银行 | 总数 | 通过 | 通过率 |")
    lines.append(f"|------|------|------|--------|")
    for bk, stats in sorted(bank_stats.items()):
        rate = stats["verified"] / stats["total"] * 100 if stats["total"] > 0 else 0
        lines.append(f"| {bk} | {stats['total']} | {stats['verified']} | {rate:.1f}% |")

    # 未通过原因分类
    reason_counts = Counter()
    for v in unverified:
        if v.match_result.status == "matched":
            if not v.amount_ok:
                reason_counts["金额不符"] += 1
            if not v.payee_ok:
                reason_counts["收款人不符"] += 1
            if not v.date_ok:
                reason_counts["日期偏差"] += 1
        else:
            reason_counts[f"匹配状态:{v.match_result.status}"] += 1

    if reason_counts:
        lines.append(f"\n## 未通过原因")
        lines.append(f"\n| 原因 | 数量 |")
        lines.append(f"|------|------|")
        for reason, cnt in reason_counts.most_common():
            lines.append(f"| {reason} | {cnt} |")

    # 未通过明细
    if unverified:
        lines.append(f"\n## 未通过明细")
        lines.append(f"\n| 付款编号 | 收款人 | 金额 | 原因 |")
        lines.append(f"|----------|--------|------|------|")
        for v in unverified:
            reasons = []
            if v.match_result.status == "matched":
                if not v.amount_ok:
                    reasons.append("金额不符")
                if not v.payee_ok:
                    reasons.append("收款人不符")
                if not v.date_ok:
                    reasons.append("日期偏差")
            else:
                reasons.append(v.match_result.status)
            lines.append(f"| {v.record.payment_no} | {v.record.payee_name} | ¥{v.record.amount:,.2f} | {', '.join(reasons)} |")

    return "\n".join(lines) + "\n"


def print_verification_summary(verifications, verified_list, unverified_list):
    """打印终端摘要"""
    total = len(verifications)
    print(f"\n{'=' * 70}")
    print(f"  📊 核对结果")
    print(f"{'=' * 70}")
    print(f"  台账总数:   {total}")
    print(f"  ✅ 核对通过: {len(verified_list)} ({len(verified_list)/total*100:.1f}%)" if total > 0 else "")
    print(f"  ❌ 未通过:   {len(unverified_list)} ({len(unverified_list)/total*100:.1f}%)" if total > 0 else "")

    # 未通过中的分类
    multi_candidate = [v for v in unverified_list if v.match_result.status == "multi_candidate"]
    unmatched = [v for v in unverified_list if v.match_result.status == "unmatched"]
    other = [v for v in unverified_list if v.match_result.status not in ("matched", "multi_candidate", "unmatched")]

    if multi_candidate:
        print(f"     其中多候选: {len(multi_candidate)} (匹配成功但需人工选择)")
    if unmatched:
        print(f"     其中未匹配: {len(unmatched)}")


# ───────────────────────────── CLI ─────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="回单匹配 + 自动核对 + 分类输出")
    parser.add_argument("--strict", action="store_true",
                        help="严格模式: 金额误差≤0.1%, 日期差≤3天")
    args = parser.parse_args()

    run_full_pipeline(strict=args.strict)


if __name__ == "__main__":
    main()
