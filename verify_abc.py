#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
一对一核实脚本

逐条打开198个合并PDF，验证：
1. 文件存在性和大小
2. 6级页面顺序正确性（凭证→回单→付款单→发票→附件→审批）
3. 金额一致性（台账金额 vs PDF文本中的金额）
4. 收款人一致性（台账收款人 vs PDF文本中的收款人）
5. 单据编号一致性（台账单据编号 vs 文件名中的单据编号）

输出核对台账Excel：output/合并PDF_{YYYYMMDD}/核对台账_{YYYYMMDD}.xlsx
"""

import re
import sys
from datetime import datetime
from pathlib import Path

import fitz
import openpyxl
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

# 复用平台共享内核，取代下方内联 to_float / load_ledger 副本
from utils.ledger_utils import to_float, load_ledger_records
from utils.report_utils import ColorScheme
from utils.pdf_utils import extract_text_from_page, open_pdf
from logger import log_console, log_error

import config

_LOG_OP = "ABC核实"

OUTPUT_DIR = config.OUTPUT_DIR
PAYMENT_ACCOUNT_DIR = config.PAYMENT_ACCOUNT_DIR

# 颜色样式（统一引用 utils.report_utils.ColorScheme）
GREEN_FILL = ColorScheme.GREEN
RED_FILL = ColorScheme.RED
YELLOW_FILL = ColorScheme.YELLOW
HEADER_FONT = ColorScheme.HEADER_FONT
HEADER_FILL = ColorScheme.HEADER_BG


class ABCVerifier:
    """一对一核实器：逐条验证合并PDF的页面顺序、金额、收款人、单据编号一致性。"""

    def __init__(self, output_dir: Path | None = None, payment_account_dir: Path | None = None):
        self.output_dir = output_dir or OUTPUT_DIR
        self.payment_account_dir = payment_account_dir or PAYMENT_ACCOUNT_DIR

    # ── 数据加载 ──

    def load_ledger(self) -> list[dict]:
        """读取台账，返回记录列表。"""
        return load_ledger_records(self.payment_account_dir)

    # ── 页面分析（纯函数，保留为静态方法）──

    @staticmethod
    def classify_page(text: str) -> str:
        """按页面第一行文本（标题行）判定类别。

        6级顺序: 凭证(1) → 回单(2) → 付款单(3) → 发票(4) → 附件(5) → 审批流程(6)
        """
        if not text:
            return "附件"
        first_line = text.split("\n")[0].strip()
        text_lower = text.lower()

        if "记账凭证" in text or ("凭证" in text and "号凭证" in text):
            return "凭证"
        if "回单" in first_line or "收付款业务回单" in first_line:
            return "回单"
        if "国内支付业务付款回单" in text and "记账凭证" not in text:
            return "回单"

        PAYMENT_FIRST = ("合同付款单", "差旅报销单", "业务招待报销单",
                         "合同分摊付款单", "付款单")
        if any(first_line == kw or first_line.startswith(kw) for kw in PAYMENT_FIRST):
            return "付款单"

        APPROVAL_FIRST = ("审批日志", "审批历史", "财务共享")
        if any(kw in first_line for kw in APPROVAL_FIRST):
            return "审批流程"
        if "审批日志" in text or "审批历史" in text:
            return "审批流程"

        if any(kw in text_lower for kw in ("发票", "增值税", "完税", "税收",
                "invoice", "电子发票", "销项", "进项", "纳税", "开票", "冲红")):
            return "发票"
        if "收据" in text:
            return "发票"

        return "附件"

    @staticmethod
    def verify_page_order(doc: fitz.Document) -> tuple[bool, list[str]]:
        """验证页面顺序是否为 凭证→回单→付款单→发票/附件/审批。"""
        page_categories = []
        page_texts = []
        for i in range(doc.page_count):
            text = extract_text_from_page(doc, i)
            page_texts.append(text)
            cat = ABCVerifier.classify_page(text)
            page_categories.append(cat)

        # 页面优先级：凭证 > 回单 > 付款单 > 补充材料(发票/附件/审批流程)
        # 补充材料之间允许交替出现（BIP 合并 PDF 中发票/附件/审批常混排）
        # 空白页不参与顺序检查
        priority = {"凭证": 1, "回单": 2, "付款单": 3, "发票": 4, "附件": 4, "审批流程": 4, "空白页": 0}

        # 将空白页（无文本）标记为"空白页"
        checked_categories = []
        for i, cat in enumerate(page_categories):
            if cat == "附件" and not page_texts[i].strip():
                checked_categories.append("空白页")
            else:
                checked_categories.append(cat)

        # 如果没有凭证页，允许从回单或付款单开始
        has_voucher = "凭证" in checked_categories
        min_start = 1 if has_voucher else 2

        is_ordered = True
        prev_priority = min_start
        for cat in checked_categories:
            p = priority.get(cat, 4)
            if p == 0:  # 空白页跳过
                continue
            if p < prev_priority:
                is_ordered = False
                break
            prev_priority = p

        return is_ordered, page_categories

    # 金额标签（用于标签邻近提取，扩大召回同时不误抓裸整数）
    _AMOUNT_LABELS = ("金额", "小写", "合计", "总计", "价款",
                      "付款", "报销", "费用", "￥", "¥")

    @staticmethod
    def extract_amounts_from_pdf(doc: fitz.Document) -> list[float]:
        """从PDF中提取金额数字（仅带小数位的数字 + 金额标签邻近值）。

        设计说明（防误判）：裸整数（年份 2026、单据编号片段、页码、序号）
        一律不参与——旧实现抓全文所有数字，台账 1234.56 会被 PDF 里任意
        "1234"（序号/年份片段）误判为"金额一致"，校验形同虚设。
        """
        full_text = ""
        for i in range(doc.page_count):
            full_text += extract_text_from_page(doc, i)

        amounts = set()
        # 带小数位的数字（含千分位），财务单据金额几乎都打印两位小数
        for m in re.finditer(r'(\d{1,3}(?:,\d{3})+\.\d{1,2}|\d+\.\d{1,2})', full_text):
            val = to_float(m.group(1))
            if val > 0.01:
                amounts.add(val)
        # 金额标签邻近值（允许无小数，如「金额：5000」）
        labels = "|".join(ABCVerifier._AMOUNT_LABELS)
        for m in re.finditer(
                rf'(?:{labels})[^\d\n]{{0,10}}(\d[\d,]*(?:\.\d{{1,2}})?)',
                full_text):
            val = to_float(m.group(1))
            if val > 0.01:
                amounts.add(val)

        return sorted(amounts, reverse=True)

    @staticmethod
    def extract_payees_from_pdf(doc: fitz.Document) -> set[str]:
        """从PDF中提取可能的收款人名称（中文公司名/人名）。"""
        full_text = ""
        for i in range(doc.page_count):
            full_text += extract_text_from_page(doc, i)

        payees = set()
        for m in re.finditer(r'收款人名称[:：]\s*([^\n\r]{2,50})', full_text):
            payees.add(m.group(1).strip())
        for m in re.finditer(r'收款人[:：]\s*([^\n\r]{2,50})', full_text):
            payees.add(m.group(1).strip())

        return payees

    # ── Excel 输出 ──

    @staticmethod
    def generate_excel(results: list[dict], output_path: Path) -> None:
        """生成核对台账Excel。"""
        wb = openpyxl.Workbook()

        ws = wb.active
        ws.title = "核对明细"

        headers = [
            "序号", "单据编号", "项目名称", "业务来源", "收款人", "台账金额(元)",
            "文件存在", "文件名", "文件大小(KB)", "总页数",
            "页面顺序", "页面顺序详情",
            "金额一致", "金额详情",
            "收款人一致", "收款人详情",
            "单据编号一致", "综合结果",
        ]

        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=h)
            cell.font = HEADER_FONT
            cell.fill = HEADER_FILL
            cell.alignment = Alignment(horizontal="center")

        for idx, r in enumerate(results, 1):
            row = idx + 1
            ws.cell(row=row, column=1, value=idx)
            ws.cell(row=row, column=2, value=r["doc_no"])
            ws.cell(row=row, column=3, value=r["project"])
            ws.cell(row=row, column=4, value=r["source"])
            ws.cell(row=row, column=5, value=r["payee"])
            ws.cell(row=row, column=6, value=r["amount"])

            ws.cell(row=row, column=7, value="✅" if r["file_exists"] else "❌")
            ws.cell(row=row, column=8, value=r["file_name"])
            ws.cell(row=row, column=9, value=r["file_size_kb"])
            ws.cell(row=row, column=10, value=r["page_count"])

            ws.cell(row=row, column=11, value="✅" if r["page_order_ok"] else "⚠️")
            ws.cell(row=row, column=12, value=r["page_order_detail"])

            ws.cell(row=row, column=13, value="✅" if r["amount_match"] else "❌")
            ws.cell(row=row, column=14, value=r["amount_detail"])

            ws.cell(row=row, column=15, value="✅" if r["payee_match"] else "❌")
            ws.cell(row=row, column=16, value=r["payee_detail"])

            ws.cell(row=row, column=17, value="✅" if r["doc_no_match"] else "❌")
            ws.cell(row=row, column=18, value=r["overall"])

            for col, val in [(7, r["file_exists"]), (11, r["page_order_ok"]),
                             (13, r["amount_match"]), (15, r["payee_match"]),
                             (17, r["doc_no_match"])]:
                cell = ws.cell(row=row, column=col)
                if val:
                    cell.fill = GREEN_FILL
                else:
                    cell.fill = RED_FILL

            overall_cell = ws.cell(row=row, column=18)
            if r["overall"] == "✅全部通过":
                overall_cell.fill = GREEN_FILL
            else:
                overall_cell.fill = YELLOW_FILL

        col_widths = [5, 22, 18, 16, 28, 12, 8, 50, 12, 8, 8, 60, 8, 35, 8, 35, 8, 15]
        for i, w in enumerate(col_widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "B2"

        ws2 = wb.create_sheet("统计汇总")
        total = len(results)
        stats = [
            ["核对汇总", ""],
            ["总记录数", total],
            ["文件存在", f'{sum(1 for r in results if r["file_exists"])}/{total}'],
            ["✅全部通过", f'{sum(1 for r in results if r["overall"] == "✅全部通过")}/{total}'],
            ["", ""],
            ["分项检查", ""],
            ["页面顺序正确", f'{sum(1 for r in results if r["page_order_ok"])}/{total} ({sum(1 for r in results if r["page_order_ok"])/total*100:.1f}%)' if total > 0 else '0/0'],
            ["金额一致", f'{sum(1 for r in results if r["amount_match"])}/{total} ({sum(1 for r in results if r["amount_match"])/total*100:.1f}%)' if total > 0 else '0/0'],
            ["收款人一致", f'{sum(1 for r in results if r["payee_match"])}/{total} ({sum(1 for r in results if r["payee_match"])/total*100:.1f}%)' if total > 0 else '0/0'],
            ["单据编号一致", f'{sum(1 for r in results if r["doc_no_match"])}/{total} ({sum(1 for r in results if r["doc_no_match"])/total*100:.1f}%)' if total > 0 else '0/0'],
            ["", ""],
            ["页面分类统计", ""],
        ]

        from collections import Counter
        first_pages = Counter()
        for r in results:
            if r["page_order_detail"]:
                m = re.match(r"P1:(\S+)", r["page_order_detail"])
                if m:
                    first_pages[m.group(1)] += 1
        for cat, count in first_pages.most_common():
            stats.append([f"首页为{cat}", f"{count}条"])

        for row in stats:
            ws2.append(row)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(str(output_path))
        wb.close()

    # ── 主流程 ──

    def run(self) -> None:
        """主处理流程：逐条核实合并PDF。"""
        print("=" * 70)
        print("  一对一核实 — 198条记录逐条验证")
        print("=" * 70)

        start_time = datetime.now()
        date_str = start_time.strftime("%Y%m%d")

        print("\n📋 加载台账...")
        records = self.load_ledger()
        print(f"   台账记录: {len(records)} 条")

        # 优先查找 fix 阶段的输出目录 最终合并PDF_{date_str}
        merge_dir = self.output_dir / f"最终合并PDF_{date_str}"
        if not merge_dir.exists():
            # 回退: merge 阶段输出目录 合并PDF_{date_str}
            merge_dir = self.output_dir / f"合并PDF_{date_str}"
        if not merge_dir.exists():
            # 回退: 查找最新的合并PDF目录（优先最终合并）
            all_dirs = sorted(
                list(self.output_dir.glob("最终合并PDF_*")) + list(self.output_dir.glob("合并PDF_*")),
                reverse=True,
            )
            if all_dirs:
                merge_dir = all_dirs[0]
                date_str = merge_dir.name.replace("最终合并PDF_", "").replace("合并PDF_", "")
            else:
                log_error("ABC核实", "未找到合并PDF目录")
                sys.exit(1)

        print(f"   合并目录: {merge_dir}")
        log_console(f"\n🔍 开始逐条核实 {len(records)} 条记录...", _LOG_OP)

        results = []

        for i, record in enumerate(records, 1):
            doc_no = str(record.get("单据编号", "")).strip()
            project = str(record.get("项目名称", "")).strip()
            source = str(record.get("业务来源", "")).strip()
            payee = str(record.get("收款人", "")).strip()
            amount = to_float(record.get("付款金额(元)", record.get("付款金额", 0)))

            prefix = f"[{i}/{len(records)}]"

            pdf_files = list(merge_dir.glob(f"*_{doc_no}.pdf"))
            if not pdf_files:
                results.append({
                    "doc_no": doc_no, "project": project, "source": source,
                    "payee": payee, "amount": amount,
                    "file_exists": False, "file_name": "",
                    "file_size_kb": 0, "page_count": 0,
                    "page_order_ok": False, "page_order_detail": "文件未找到",
                    "amount_match": False, "amount_detail": "文件未找到",
                    "payee_match": False, "payee_detail": "文件未找到",
                    "doc_no_match": False,
                    "overall": "❌文件缺失",
                })
                if i % 20 == 0 or i <= 3:
                    log_error("ABC核实", f"{doc_no} 文件未找到")
                continue

            pdf_path = pdf_files[0]
            file_size_kb = round(pdf_path.stat().st_size / 1024, 1)

            try:
                doc = open_pdf(pdf_path)
            except Exception as e:
                results.append({
                    "doc_no": doc_no, "project": project, "source": source,
                    "payee": payee, "amount": amount,
                    "file_exists": True, "file_name": pdf_path.name,
                    "file_size_kb": file_size_kb, "page_count": 0,
                    "page_order_ok": False, "page_order_detail": f"打开失败: {e}",
                    "amount_match": False, "amount_detail": "打开失败",
                    "payee_match": False, "payee_detail": "打开失败",
                    "doc_no_match": True,
                    "overall": "❌打开失败",
                })
                log_error("ABC核实", f"{doc_no} 打开失败: {e}")
                continue

            try:
                page_count = doc.page_count

                order_ok, page_cats = self.verify_page_order(doc)
                order_detail = " | ".join(f"P{i+1}:{c}" for i, c in enumerate(page_cats[:10]))
                if page_count > 10:
                    order_detail += f" | ... (共{page_count}页)"

                pdf_amounts = self.extract_amounts_from_pdf(doc)
                amount_match = False
                amount_detail = ""
                if amount > 0:
                    for pa in pdf_amounts:
                        if abs(pa - amount) <= config.AMOUNT_TOLERANCE:
                            amount_match = True
                            break
                    if amount_match:
                        amount_detail = f"台账{amount:.2f}元 在PDF中找到"
                    else:
                        closest = min(pdf_amounts, key=lambda x: abs(x - amount)) if pdf_amounts else 0
                        amount_detail = f"台账{amount:.2f}元 PDF中最接近={closest:.2f}"
                else:
                    amount_detail = "台账金额为0"

                pdf_payees = self.extract_payees_from_pdf(doc)
                payee_match = False
                payee_detail = ""
                if payee:
                    if payee in str(pdf_payees):
                        payee_match = True
                    else:
                        short_payee = payee[:4] if len(payee) >= 4 else payee
                        full_text = ""
                        for j in range(min(doc.page_count, 5)):
                            full_text += extract_text_from_page(doc, j)
                        if short_payee in full_text:
                            payee_match = True

                    if payee_match:
                        payee_detail = f"台账[{payee[:20]}] 在PDF中找到"
                    else:
                        payee_detail = f"台账[{payee[:20]}] PDF中未找到"
                else:
                    payee_detail = "台账收款人为空"

                doc_no_match = doc_no in pdf_path.name
            finally:
                doc.close()

            all_ok = (order_ok and amount_match and payee_match and doc_no_match
                      and file_size_kb > 1 and page_count > 0)

            if all_ok:
                overall = "✅全部通过"
            else:
                issues = []
                if not order_ok:
                    issues.append("页面顺序异常")
                if not amount_match:
                    issues.append("金额不匹配")
                if not payee_match:
                    issues.append("收款人不匹配")
                if not doc_no_match:
                    issues.append("单据编号不匹配")
                if page_count == 0:
                    issues.append("空PDF")
                overall = "⚠️" + ";".join(issues) if issues else "⚠️"

            results.append({
                "doc_no": doc_no, "project": project, "source": source,
                "payee": payee, "amount": amount,
                "file_exists": True, "file_name": pdf_path.name,
                "file_size_kb": file_size_kb, "page_count": page_count,
                "page_order_ok": order_ok, "page_order_detail": order_detail,
                "amount_match": amount_match, "amount_detail": amount_detail,
                "payee_match": payee_match, "payee_detail": payee_detail,
                "doc_no_match": doc_no_match,
                "overall": overall,
            })

            if i % 20 == 0 or i <= 3 or not all_ok:
                status_icon = "✅" if all_ok else "⚠️"
                print(f"{prefix} {doc_no} {page_count}页 {file_size_kb}KB {status_icon}")

        print("\n📊 生成核对台账...")
        excel_path = merge_dir / f"核对台账_{date_str}.xlsx"
        self.generate_excel(results, excel_path)
        print(f"   ✅ {excel_path}")

        elapsed = (datetime.now() - start_time).total_seconds()
        total = len(results)
        file_exists = sum(1 for r in results if r["file_exists"])
        order_ok_cnt = sum(1 for r in results if r["page_order_ok"])
        amount_ok = sum(1 for r in results if r["amount_match"])
        payee_ok = sum(1 for r in results if r["payee_match"])
        doc_no_ok = sum(1 for r in results if r["doc_no_match"])
        all_pass = sum(1 for r in results if r["overall"] == "✅全部通过")

        print("\n" + "=" * 70)
        print("  一对一核实报告 — 运行摘要")
        print("=" * 70)
        pct = lambda n: f"{n}/{total} ({n/total*100:.1f}%)" if total > 0 else "0/0"
        print(f"  总记录数:       {total}")
        print(f"  文件存在:       {pct(file_exists)}")
        log_console(f"  ✅全部通过:     {pct(all_pass)}", _LOG_OP)
        print("  ────────────────────────")
        log_console(f"  页面顺序正确:   {pct(order_ok_cnt)}", _LOG_OP)
        log_console(f"  金额一致:       {pct(amount_ok)}", _LOG_OP)
        log_console(f"  收款人一致:     {pct(payee_ok)}", _LOG_OP)
        log_console(f"  单据编号一致:   {pct(doc_no_ok)}", _LOG_OP)
        print("  ────────────────────────")
        log_console(f"  核对台账:       {excel_path.name}", _LOG_OP)
        log_console(f"  耗时:           {elapsed:.1f}秒", _LOG_OP)
        print("=" * 70)

        failed = [r for r in results if r["overall"] != "✅全部通过"]
        if failed:
            print(f"\n⚠️ 未通过记录 ({len(failed)}条):")
            for r in failed:
                print(f"  {r['doc_no']} | {r['overall']}")
                if not r["page_order_ok"]:
                    print(f"    页面顺序: {r['page_order_detail'][:80]}")
                if not r["amount_match"]:
                    print(f"    金额: {r['amount_detail']}")
                if not r["payee_match"]:
                    print(f"    收款人: {r['payee_detail']}")


# ── 向后兼容：模块级函数别名 ──

_default = ABCVerifier()


def load_ledger() -> list[dict]:
    return _default.load_ledger()


def classify_page(text: str) -> str:
    return ABCVerifier.classify_page(text)


def verify_page_order(doc: fitz.Document) -> tuple[bool, list[str]]:
    return ABCVerifier.verify_page_order(doc)


def extract_amounts_from_pdf(doc: fitz.Document) -> list[float]:
    return ABCVerifier.extract_amounts_from_pdf(doc)


def extract_payees_from_pdf(doc: fitz.Document) -> set[str]:
    return ABCVerifier.extract_payees_from_pdf(doc)


def generate_excel(results: list[dict], output_path: Path) -> None:
    ABCVerifier.generate_excel(results, output_path)


def main() -> None:
    ABCVerifier().run()


if __name__ == "__main__":
    main()
