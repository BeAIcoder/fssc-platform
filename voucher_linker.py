#!/usr/bin/env python3
"""凭证验证+输出+台账更新器

功能:
  1. verify(): 验证凭证PDF的金额/核算单位/摘要分类是否与台账一致
  2. export_summary(): 导出Excel汇总报告 (匹配结果+摘要分类+验证状态)
  3. update_ledger(): 更新台账Excel的"会计凭证"列✅标记

验证维度:
  - 金额验证: PDF内最大金额 = 台账付款金额 (误差≤1.0)
  - 账簿验证: PDF内核算单位 = 台账公司代码对应账簿
  - 摘要验证: 摘要分类(出差/接待/付款/扣缴) 与台账业务来源一致
  - 凭证号验证: PDF内凭证号 = 匹配结果中的BIP凭证号

用法:
  python voucher_linker.py                    # 验证+导出报告
  python voucher_linker.py --update-ledger    # 验证+更新台账Excel
  python voucher_linker.py --verbose         # 显示每条详情
"""

import json
import re
import sys
from pathlib import Path
from collections import defaultdict
from utils.ledger_utils import to_float
from utils.report_utils import ColorScheme
from utils.pdf_utils import extract_text_from_page, open_pdf
from logger import log_error

try:
    import openpyxl
    from openpyxl.styles import Font
except ImportError:
    print("需要安装 openpyxl: pip install openpyxl")
    sys.exit(1)

import config

# ── 路径配置（统一从 config.py 读取） ──
OUTPUT_DIR = config.OUTPUT_DIR
MATCH_V2_FILE = config.V2_MATCH_FILE
LINK_REPORT_FILE = OUTPUT_DIR / "voucher_link_report.json"
RECORDS_DIR = config.RECORDS_DIR
BIP_PDF_DIR = config.BIP_PDF_DIR
PAYMENT_ACCOUNT_DIR = config.PAYMENT_ACCOUNT_DIR

# ── 账簿映射 ──
CODE_TO_BOOK = {"90001": "金湾", "90002": "茶溪", "90000": "示例", "90003": "园洲"}
BOOK_FULL = {
    "金湾": "金湾广场项目",
    "茶溪": "茶溪商业街项目",
    "示例": "示例商业管理有限公司",
    "园洲": "园洲商务中心项目",
}

# ── 摘要关键词分类 (复用 bip_match_v2) ──
SUMMARY_KEYWORDS = {
    "出差": ["出差", "差旅"],
    "接待": ["接待", "招待"],
    "付款": ["付款", "支付", "申请"],
    "扣缴": ["扣缴", "代扣", "个税", "社保", "公积金",
             "工会费", "缴税", "缴款", "税款", "代缴", "缴纳"],
}

# 业务来源→摘要分类映射
SOURCE_TO_CATEGORY = {
    "合同付款单": "付款",
    "合同分摊付款单": "付款",
    "付款单": "付款",
    "差旅报销单": "出差",
    "业务招待报销单": "接待",
}


def classify_summary(summary: str) -> str:
    if not summary:
        return "其他"
    for cat, kws in SUMMARY_KEYWORDS.items():
        for kw in kws:
            if kw in summary:
                return cat
    return "其他"


# ════════════════════════════════════════════════════════════════════
#  验证器
# ════════════════════════════════════════════════════════════════════

class VoucherVerifier:
    """验证凭证PDF与台账的一致性"""

    AMOUNT_TOLERANCE = config.VOUCHER_AMOUNT_TOLERANCE  # 统一口径见 config.py（凭证验证宽松容差）

    def __init__(self):
        self.match_data = self._load_match()
        self.ledger_data = self._load_ledger()

    def _load_match(self) -> dict:
        if not MATCH_V2_FILE.exists():
            log_error("凭证验证", f"匹配文件不存在: {MATCH_V2_FILE}")
            return {"matched": [], "partial_match": [], "unmatched": []}
        with open(MATCH_V2_FILE, "r", encoding="utf-8") as f:
            return json.load(f)

    def _load_ledger(self) -> dict:
        """加载台账数据 {单据编号: {字段: 值}}"""
        all_records = {}
        files = (
            list(PAYMENT_ACCOUNT_DIR.glob("付款台账_合同及付款单_*.xlsx"))
            + list(PAYMENT_ACCOUNT_DIR.glob("付款池台账_差旅费报销单_*.xlsx"))
            + list(PAYMENT_ACCOUNT_DIR.glob("付款池台账_招待费报销单_*.xlsx"))
        )
        for fpath in files:
            if not fpath.exists():
                continue
            wb = openpyxl.load_workbook(str(fpath), data_only=True)
            ws = wb.active
            headers = [ws.cell(3, c).value for c in range(1, ws.max_column + 1)]
            for r in range(4, ws.max_row + 1):
                row = {}
                for c in range(len(headers)):
                    val = ws.cell(r, c + 1).value
                    row[headers[c]] = val
                bid = row.get("单据编号")
                if not bid or str(bid).strip() in ("", "None"):
                    continue
                bid_str = str(bid).strip()
                if "小计" in bid_str or "合计" in bid_str:
                    continue
                amount = row.get("付款金额(元)", row.get("付款金额", 0)) or 0
                try:
                    amount = float(amount)
                except (ValueError, TypeError):
                    amount = 0
                all_records[bid_str] = {
                    "公司代码": str(row.get("公司代码", "")),
                    "项目名称": row.get("项目名称", ""),
                    "收款人": row.get("收款人", ""),
                    "付款金额": amount,
                    "入账日期": str(row.get("入账日期", "")),
                    "会计凭证号": row.get("会计凭证号", 0),
                    "业务来源": row.get("业务来源", ""),
                }
            wb.close()
        print(f"  台账记录: {len(all_records)} 条")
        return all_records

    def _extract_pdf_info(self, pdf_path: Path) -> dict:
        """从凭证PDF提取关键信息"""
        info = {"amounts": [], "account_unit": "", "voucher_no": "",
                "period": "", "summary": "", "raw_text": ""}

        if not pdf_path.exists():
            info["error"] = "文件不存在"
            return info

        try:
            doc = open_pdf(pdf_path)
            all_text = ""
            for i in range(doc.page_count):
                all_text += extract_text_from_page(doc, i) + "\n"
            doc.close()
            info["raw_text"] = all_text[:3000]

            # 核算单位
            m = re.search(r"核算单位[：:]\s*(.+)", all_text)
            if m:
                info["account_unit"] = m.group(1).strip()

            # 凭证号
            m = re.search(r"记[-]?(\d+)号凭证", all_text)
            if m:
                info["voucher_no"] = f"记-{m.group(1)}"

            # 期间 (从日期推断)
            m = re.search(r"(\d{4}/\d{2}/\d{2})", all_text)
            if m:
                parts = m.group(1).split("/")
                info["period"] = f"{parts[0]}-{parts[1]}"

            # 金额 (合计行)
            in_total = False
            for line in all_text.split("\n"):
                if "合计" in line:
                    in_total = True
                    continue
                if in_total:
                    amounts = re.findall(r"(-?[\d,]+\.\d{2})", line)
                    for a in amounts:
                        val = to_float(a)
                        if val != 0:
                            info["amounts"].append(abs(val))
                    if info["amounts"]:
                        break

            # 分录区金额
            entry_start = -1
            lines = all_text.split("\n")
            for i, line in enumerate(lines):
                if "贷方金额" in line.strip():
                    entry_start = i + 1
                    break
            if entry_start > 0:
                for i in range(entry_start, len(lines)):
                    amounts = re.findall(r"(-?[\d,]+\.\d{2})", lines[i])
                    for a in amounts:
                        val = to_float(a)
                        if val != 0:
                            info["amounts"].append(abs(val))

            info["amounts"] = sorted(set(info["amounts"]), reverse=True)

            # 摘要 (简化提取: 找分录区中非金额/非科目行)
            if entry_start > 0:
                entry_lines = []
                for i in range(entry_start, len(lines)):
                    line = lines[i].strip()
                    if line and not re.match(r"^-?[\d,]+\.\d{2}$", line):
                        entry_lines.append(line)
                # 拼接前5行作为摘要
                info["summary"] = " ".join(entry_lines[:5])[:200]

        except Exception as e:
            info["error"] = str(e)

        return info

    def verify_all(self, verbose: bool = False) -> tuple[dict, int]:
        """全量验证"""
        matched = self.match_data.get("matched", [])
        partial = self.match_data.get("partial_match", [])
        all_matched = matched + partial

        results = {
            "ok": [],               # 全部验证通过
            "amount_mismatch": [],  # 金额不匹配
            "book_mismatch": [],    # 账簿不匹配
            "no_pdf": [],          # 凭证PDF不存在
            "no_ledger": [],       # 台账中无此记录
        }

        checked = 0
        for m in all_matched:
            doc_no = m["单据编号"]
            book_short = m.get("BIP账簿简称", m.get("账簿简称", ""))
            period = m.get("BIP期间", m.get("期间", ""))
            bip_vno = m.get("BIP凭证号", "")
            ledger_amount = m.get("付款金额", 0)

            # 台账数据
            led = self.ledger_data.get(doc_no, {})
            if not led:
                results["no_ledger"].append({"单据编号": doc_no, "原因": "台账中无此记录"})
                continue

            # 找凭证PDF
            pdf_name = f"凭证_{book_short}_{period}_{bip_vno}".replace("/", "_") + ".pdf"
            pdf_path = None

            # 在records目录找
            for d in RECORDS_DIR.rglob(doc_no):
                if d.is_dir():
                    p = d / pdf_name
                    if p.exists():
                        pdf_path = p
                        break
                    # 找任意凭证PDF
                    vps = list(d.glob("凭证_*.pdf"))
                    if vps:
                        pdf_path = vps[0]
                        break

            # 在bip_voucher_pdfs目录找
            if not pdf_path:
                # 按文件名模式查找
                pattern = f"{book_short}_{period}_{bip_vno}".replace("/", "_")
                candidates = list(BIP_PDF_DIR.glob(f"{pattern}*.pdf"))
                if candidates:
                    pdf_path = candidates[0]

            if not pdf_path:
                # 在split目录找
                split_dir = config.SPLIT_DIR
                if split_dir.exists():
                    candidates = list(split_dir.glob(f"{book_short}_{period}_{bip_vno}.pdf"))
                    if candidates:
                        pdf_path = candidates[0]

            if not pdf_path:
                results["no_pdf"].append({
                    "单据编号": doc_no, "账簿": book_short,
                    "期间": period, "凭证号": bip_vno,
                    "台账金额": ledger_amount,
                })
                continue

            # 提取PDF信息
            pdf_info = self._extract_pdf_info(pdf_path)
            if "error" in pdf_info:
                results["no_pdf"].append({
                    "单据编号": doc_no, "原因": f"PDF读取错误: {pdf_info['error']}"})
                continue

            checked += 1
            issues = []

            # 1. 金额验证
            pdf_max_amount = max(pdf_info["amounts"]) if pdf_info["amounts"] else 0
            if pdf_max_amount > 0 and abs(pdf_max_amount - ledger_amount) > self.AMOUNT_TOLERANCE:
                any_match = any(abs(a - ledger_amount) <= self.AMOUNT_TOLERANCE
                                for a in pdf_info["amounts"])
                if not any_match:
                    issues.append(f"金额不匹配: PDF={pdf_info['amounts'][:3]} vs 台账={ledger_amount}")

            # 2. 账簿验证
            expected_book = BOOK_FULL.get(book_short, "")
            if expected_book and pdf_info["account_unit"] and expected_book not in pdf_info["account_unit"]:
                issues.append(f"账簿不匹配: PDF={pdf_info['account_unit']} vs 期望={expected_book}")

            # 3. 凭证号验证
            if pdf_info["voucher_no"] and pdf_info["voucher_no"] != bip_vno:
                issues.append(f"凭证号不匹配: PDF={pdf_info['voucher_no']} vs 匹配={bip_vno}")

            # 4. 摘要分类验证
            pdf_category = classify_summary(pdf_info.get("summary", ""))
            expected_category = SOURCE_TO_CATEGORY.get(led.get("业务来源", ""), "")
            if expected_category and pdf_category != "其他" and pdf_category != expected_category:
                issues.append(f"摘要分类不匹配: PDF={pdf_category} vs 台账来源={expected_category}")

            record = {
                "单据编号": doc_no, "账簿": book_short, "期间": period,
                "凭证号": bip_vno, "台账金额": ledger_amount,
                "PDF金额": pdf_info["amounts"][:3],
                "核算单位": pdf_info["account_unit"],
                "摘要分类": pdf_category,
                "PDF路径": str(pdf_path.name) if pdf_path else "",
                "issues": issues,
            }

            if not issues:
                results["ok"].append(record)
            elif any("账簿" in i for i in issues):
                results["book_mismatch"].append(record)
            else:
                results["amount_mismatch"].append(record)

            if verbose or (issues and len(results["amount_mismatch"]) +
                           len(results["book_mismatch"]) <= 30):
                status = "✅" if not issues else "❌"
                print(f"  {status} {doc_no} | {book_short}/{period}/{bip_vno} "
                      f"| 台账¥{ledger_amount:,.2f} PDF¥{pdf_max_amount:,.2f} "
                      f"| {'; '.join(issues) if issues else 'OK'}")

        return results, checked

    def export_excel(self, results: dict, checked: int) -> None:
        """导出Excel汇总报告"""
        wb = openpyxl.Workbook()

        # Sheet1: 匹配汇总
        ws1 = wb.active
        ws1.title = "匹配汇总"
        headers = ["单据编号", "账簿", "期间", "凭证号", "台账金额",
                    "PDF金额", "核算单位", "摘要分类", "验证状态", "问题"]
        ws1.append(headers)
        for cell in ws1[1]:
            cell.font = Font(bold=True)
            cell.fill = ColorScheme.HEADER_BG
            cell.font = ColorScheme.HEADER_FONT

        for cat, records in results.items():
            for r in records:
                row = [
                    r.get("单据编号", ""),
                    r.get("账簿", ""),
                    r.get("期间", ""),
                    r.get("凭证号", ""),
                    r.get("台账金额", 0),
                    str(r.get("PDF金额", [])),
                    r.get("核算单位", ""),
                    r.get("摘要分类", ""),
                    cat,
                    "; ".join(r.get("issues", [])),
                ]
                ws1.append(row)

        # 列宽
        for col, width in [(1, 25), (2, 8), (3, 10), (4, 10), (5, 14),
                           (6, 30), (7, 30), (8, 10), (9, 14), (10, 50)]:
            ws1.column_dimensions[openpyxl.utils.get_column_letter(col)].width = width

        # Sheet2: 统计
        ws2 = wb.create_sheet("统计")
        ws2.append(["指标", "数值"])
        ws2["A1"].font = Font(bold=True)
        ws2["B1"].font = Font(bold=True)

        stats = [
            ("总记录数", self.match_data.get("stats", {}).get("total", 0)),
            ("L1 凭证号+金额", self.match_data.get("stats", {}).get("L1_exact", 0)),
            ("L2 金额修正", self.match_data.get("stats", {}).get("L2_amount_fix", 0)),
            ("L3 摘要消歧", self.match_data.get("stats", {}).get("L3_summary_disambig", 0)),
            ("L4 拆单配对", self.match_data.get("stats", {}).get("L4_partial", 0)),
            ("未匹配", self.match_data.get("stats", {}).get("unmatched", 0)),
            ("", ""),
            ("PDF验证通过", len(results.get("ok", []))),
            ("金额不匹配", len(results.get("amount_mismatch", []))),
            ("账簿不匹配", len(results.get("book_mismatch", []))),
            ("无凭证PDF", len(results.get("no_pdf", []))),
            ("无台账记录", len(results.get("no_ledger", []))),
            ("", ""),
        ]
        # 摘要分类统计
        cat_counts = defaultdict(int)
        for r in results.get("ok", []) + results.get("amount_mismatch", []):
            cat_counts[r.get("摘要分类", "其他")] += 1
        for cat, cnt in sorted(cat_counts.items(), key=lambda x: -x[1]):
            stats.append((f"摘要分类-{cat}", cnt))

        for row in stats:
            ws2.append(row)

        out_path = OUTPUT_DIR / "voucher_verify_report.xlsx"
        wb.save(str(out_path))
        print(f"  📊 Excel报告: {out_path}")
        return out_path

    def update_ledger(self, results: dict) -> None:
        """更新台账Excel的"会计凭证"列✅标记"""
        # 找台账文件
        candidates = list(PAYMENT_ACCOUNT_DIR.glob("付款台账_合同及付款单_*.xlsx"))
        if not candidates:
            print("  ⚠️ 未找到台账文件")
            return

        # 使用最新的台账文件
        ledger_path = max(candidates, key=lambda p: p.stat().st_mtime)
        print(f"  📝 更新台账: {ledger_path.name}")

        wb = openpyxl.load_workbook(str(ledger_path))
        ws = wb.active

        # 找"会计凭证"列
        headers = [ws.cell(3, c).value for c in range(1, ws.max_column + 1)]
        voucher_col = None
        for c in range(1, ws.max_column + 1):
            if headers[c - 1] and "会计凭证" in str(headers[c - 1]):
                voucher_col = c
                break

        if not voucher_col:
            # 创建新列
            voucher_col = ws.max_column + 1
            ws.cell(3, voucher_col).value = "会计凭证"
            ws.cell(3, voucher_col).font = Font(bold=True)

        # 建立 单据编号 → 验证状态 映射
        verified_docs = {r["单据编号"] for r in results.get("ok", [])}
        mismatch_docs = {r["单据编号"] for r in results.get("amount_mismatch", []) +
                         results.get("book_mismatch", [])}

        # 找单据编号列
        doc_col = None
        for c in range(1, ws.max_column + 1):
            if headers[c - 1] and "单据编号" in str(headers[c - 1]):
                doc_col = c
                break

        if not doc_col:
            print("  ⚠️ 未找到单据编号列")
            return

        updated = 0
        for r in range(4, ws.max_row + 1):
            doc_no = str(ws.cell(r, doc_col).value or "").strip()
            if not doc_no or "小计" in doc_no or "合计" in doc_no:
                continue

            if doc_no in verified_docs:
                ws.cell(r, voucher_col).value = "✅"
                ws.cell(r, voucher_col).fill = ColorScheme.GREEN
                updated += 1
            elif doc_no in mismatch_docs:
                ws.cell(r, voucher_col).value = "❌"
                ws.cell(r, voucher_col).fill = ColorScheme.RED

        wb.save(str(ledger_path))
        wb.close()
        print(f"  ✅ 已更新 {updated} 条标记")


# ════════════════════════════════════════════════════════════════════
#  主函数
# ════════════════════════════════════════════════════════════════════

def main() -> None:
    verbose = "--verbose" in sys.argv
    update = "--update-ledger" in sys.argv

    print("=" * 70)
    print("  凭证验证+输出+台账更新")
    print("=" * 70)

    verifier = VoucherVerifier()

    print("\n🔍 开始验证...")
    results, checked = verifier.verify_all(verbose=verbose)

    # 汇总
    print(f"\n{'='*70}")
    print("  验证结果汇总")
    print(f"{'='*70}")
    print(f"  已验证(有PDF): {checked}")
    print(f"  ✅ 全部通过:   {len(results['ok'])}")
    print(f"  ❌ 金额不匹配: {len(results['amount_mismatch'])}")
    print(f"  ❌ 账簿不匹配: {len(results['book_mismatch'])}")
    print(f"  ⏳ 无凭证PDF:  {len(results['no_pdf'])}")
    print(f"  ⚠️ 无台账记录: {len(results['no_ledger'])}")

    # 金额不匹配详情
    if results["amount_mismatch"]:
        print(f"\n{'─'*70}")
        print(f"  ❌ 金额不匹配 ({len(results['amount_mismatch'])} 条):")
        for r in results["amount_mismatch"][:10]:
            print(f"    {r['单据编号']} | {r['账簿']}/{r['期间']}/{r['凭证号']}")
            print(f"      台账: ¥{r['台账金额']:,.2f}  PDF: {r['PDF金额']}")
            for i in r["issues"]:
                print(f"      ⚠️ {i}")

    # 无凭证PDF列表
    if results["no_pdf"]:
        print(f"\n{'─'*70}")
        print(f"  ⏳ 无凭证PDF ({len(results['no_pdf'])} 条, 需BIP打印):")
        by_book = defaultdict(list)
        for r in results["no_pdf"]:
            by_book[r.get("账簿", "")].append(r)
        for book, items in sorted(by_book.items()):
            print(f"    {book}: {len(items)} 条")

    # 导出Excel
    print("\n📊 导出报告...")
    verifier.export_excel(results, checked)

    # 更新台账
    if update:
        print("\n📝 更新台账Excel...")
        verifier.update_ledger(results)

    print(f"\n{'='*70}")
    print("  验证完成!")
    print(f"{'='*70}")


if __name__ == "__main__":
    main()
