#!/usr/bin/env python3
"""凭证PDF裁切+信息提取+台账关联器

功能:
  1. split(): 从BIP批量打印的多凭证PDF中按页裁切为单张凭证
  2. extract_info(): 从每张凭证PDF提取 凭证号/期间/核算单位/金额/摘要
  3. link_to_ledger(): 按 (交易金额, 摘要, 凭证号) 三维关联到台账

BIP凭证PDF结构 (每页1张凭证, A4纵向):
  记账凭证          ← 标题行(用于检测凭证页)
  2026/01/08        ← 凭证日期
  记5号凭证  1/1     ← 凭证号 + 分页信息
  凭证附单据数：0
  核算单位：xxx      ← 核算单位
  合计：             ← 合计行
  柒万伍仟...        ← 中文大写金额
  75,032.86          ← 数字金额
  75,032.86
  记账人/签字人/审核人/制单人
  分录号 摘要 科目 现金流量项目 借方金额 贷方金额  ← 表头
  1  摘要内容...  科目...  借方金额  贷方金额       ← 分录行
  2  摘要内容...  ...

用法:
  python voucher_cutter.py --pdf input.pdf              # 裁切+提取+关联
  python voucher_cutter.py --pdf input.pdf --split-only  # 只裁切不关联
  python voucher_cutter.py --dir downloads/batch_pdfs/   # 批量处理目录
"""

import json
import re
import sys
import shutil
from pathlib import Path
from dataclasses import dataclass, field
from utils.ledger_utils import to_float
from utils.pdf_utils import extract_text_from_page, open_pdf
from logger import log_error, log_console

try:
    import fitz  # PyMuPDF
except ImportError:
    print("需要安装 PyMuPDF: pip install PyMuPDF")
    sys.exit(1)

# ── 路径配置（统一从 config.py 读取） ──
import config as _cfg
OUTPUT_DIR = _cfg.OUTPUT_DIR
MATCH_V2_FILE = _cfg.V2_MATCH_FILE
RECORDS_DIR = _cfg.RECORDS_DIR
SPLIT_DIR = _cfg.SPLIT_DIR

# ── 账簿映射 (复用 bip_match_v2) ──
BOOK_FULL_TO_SHORT = {
    "金湾广场项目": "金湾",
    "茶溪商业街项目": "茶溪",
    "示例商业管理有限公司": "示例",
    "园洲商务中心项目": "园洲",
}
CODE_TO_BOOK = {"90001": "金湾", "90002": "茶溪", "90000": "示例", "90003": "园洲"}


# ════════════════════════════════════════════════════════════════════
#  数据结构
# ════════════════════════════════════════════════════════════════════

@dataclass
class VoucherPage:
    """从PDF提取的单张凭证信息"""
    source_pdf: str = ""          # 来源PDF文件名
    page_index: int = 0           # 在原PDF中的页码(0-based)
    voucher_no: str = ""          # 凭证号: "记-5"
    voucher_no_raw: str = ""      # 原始格式: "记5号凭证"
    period: str = ""              # 期间: "2026-01"
    voucher_date: str = ""        # 凭证日期: "2026/01/08"
    account_unit: str = ""       # 核算单位: "金湾广场项目"
    book_short: str = ""         # 账簿简称: "金湾"
    amounts: list[float] = field(default_factory=list)  # 所有借方/贷方金额
    max_amount: float = 0.0       # 最大金额(用于匹配)
    summary_lines: list[str] = field(default_factory=list)  # 摘要行
    summary_full: str = ""        # 完整摘要文本
    raw_text: str = ""            # 原始PDF文本
    is_voucher: bool = True       # 是否是有效凭证页


# ════════════════════════════════════════════════════════════════════
#  PDF裁切 + 信息提取
# ════════════════════════════════════════════════════════════════════

class VoucherCutter:
    """从BIP批量打印的多凭证PDF中提取单张凭证"""

    # 凭证号正则: "记5号凭证" / "记-5号凭证" / "记5号凭证 1/1"
    RE_VOUCHER_NO = re.compile(r"记[-]?(\d+)号凭证")
    # 凭证号正则(备选): "凭证号：记-5"
    RE_VOUCHER_NO_ALT = re.compile(r"凭证号[：:]\s*记-(\d+)")
    # 日期: 2026/01/08
    RE_DATE = re.compile(r"(\d{4}/\d{2}/\d{2})")
    # 期间: 2026-01
    RE_PERIOD = re.compile(r"期间[：:]\s*(\d{4}-\d{2})")
    # 核算单位
    RE_ACCOUNT_UNIT = re.compile(r"核算单位[：:]\s*(.+)")
    # 金额: 借方/贷方金额列中的数字
    RE_AMOUNT = re.compile(r"([\d,]+\.\d{2})")
    # 摘要行: "摘要" 关键词后的内容
    RE_SUMMARY_HEADER = re.compile(r"摘要")

    def split(self, pdf_path: Path, save: bool = True,
              output_dir: Path = None) -> list[VoucherPage]:
        """裁切多凭证PDF为单页，并提取每页信息

        Args:
            pdf_path: PDF文件路径
            save: 是否同时保存单页PDF到output_dir
            output_dir: 输出目录，默认SPLIT_DIR

        Returns:
            VoucherPage列表，每页一个
        """
        if not pdf_path.exists():
            log_error("凭证裁切", f"文件不存在: {pdf_path}")
            return []

        if save and output_dir is None:
            output_dir = SPLIT_DIR
        if save:
            output_dir.mkdir(parents=True, exist_ok=True)

        doc = open_pdf(pdf_path)
        pages = []

        for pi in range(doc.page_count):
            text = extract_text_from_page(doc, pi)
            vp = self.extract_info(text, pdf_path.name, pi)
            pages.append(vp)

            # 保存单页PDF (在doc打开的状态下，页码pi是正确的)
            if save and vp.is_voucher:
                if vp.book_short and vp.period and vp.voucher_no:
                    fname = f"{vp.book_short}_{vp.period}_{vp.voucher_no}.pdf"
                else:
                    fname = f"{pdf_path.stem}_page{pi + 1}.pdf"
                out_path = output_dir / fname

                # 覆盖写入 (不跳过已存在，因为可能内容不同)
                new_doc = fitz.open()
                new_doc.insert_pdf(doc, from_page=pi, to_page=pi)
                new_doc.save(str(out_path))
                new_doc.close()

        doc.close()
        n_voucher = sum(1 for p in pages if p.is_voucher)
        print(f"  📄 {pdf_path.name}: {len(pages)} 页, 凭证 {n_voucher} 张")

        return pages

    def extract_info(self, text: str, source_name: str = "",
                     page_index: int = 0) -> VoucherPage:
        """从单页PDF文本提取凭证信息

        提取字段:
        - 凭证号: "记5号凭证" → "记-5"
        - 期间: 从凭证日期推断 YYYY-MM
        - 核算单位: "核算单位：xxx"
        - 金额: 借方/贷方金额列
        - 摘要: 分录行中的摘要内容
        """
        vp = VoucherPage(
            source_pdf=source_name,
            page_index=page_index,
            raw_text=text[:3000],  # 保留前3000字符
        )

        # 检测是否是凭证页
        if "记账凭证" not in text and "凭证号" not in text:
            vp.is_voucher = False
            return vp

        # ── 提取凭证号 ──
        m = self.RE_VOUCHER_NO.search(text)
        if not m:
            m = self.RE_VOUCHER_NO_ALT.search(text)
        if m:
            num = m.group(1)
            vp.voucher_no_raw = m.group(0).strip()
            vp.voucher_no = f"记-{num}"
        else:
            # 无法提取凭证号，标记为非凭证页
            vp.is_voucher = False
            return vp

        # ── 提取凭证日期 ──
        m = self.RE_DATE.search(text)
        if m:
            vp.voucher_date = m.group(1)
            # 从日期推断期间: 2026/01/08 → 2026-01
            parts = vp.voucher_date.split("/")
            if len(parts) == 3:
                vp.period = f"{parts[0]}-{parts[1]}"

        # 也尝试直接匹配期间
        m = self.RE_PERIOD.search(text)
        if m:
            vp.period = m.group(1)

        # ── 提取核算单位 ──
        m = self.RE_ACCOUNT_UNIT.search(text)
        if m:
            vp.account_unit = m.group(1).strip()
            # 映射到账簿简称
            for full, short in BOOK_FULL_TO_SHORT.items():
                if full in vp.account_unit:
                    vp.book_short = short
                    break

        # ── 提取金额 ──
        # BIP凭证PDF的金额在"合计"行和分录行中
        # PyMuPDF按行输出，表头"借方金额"/"贷方金额"可能在不同行
        lines = text.split("\n")

        # 方法1: 找"合计"后的金额
        in_total = False
        for i, line in enumerate(lines):
            if "合计" in line:
                in_total = True
                continue
            if in_total:
                # 合计行后的金额(跳过中文大写)
                amounts = re.findall(r"(-?[\d,]+\.\d{2})", line)
                for a in amounts:
                    val = to_float(a)
                    if val != 0:
                        vp.amounts.append(abs(val))
                if vp.amounts:
                    break

        # 方法2: 找所有分录行中的金额 (在"贷方金额"表头之后)
        # 定位"贷方金额"表头行号
        entry_start = -1
        for i, line in enumerate(lines):
            if "贷方金额" in line.strip():
                entry_start = i + 1
                break
        if entry_start > 0:
            for i in range(entry_start, len(lines)):
                line = lines[i].strip()
                amounts = re.findall(r"(-?[\d,]+\.\d{2})", line)
                for a in amounts:
                    val = to_float(a)
                    if val != 0:
                        vp.amounts.append(abs(val))

        # 去重并取最大值
        vp.amounts = sorted(set(vp.amounts), reverse=True)
        vp.max_amount = vp.amounts[0] if vp.amounts else 0.0

        # ── 提取摘要 ──
        # BIP PDF结构: 表头行("分录号"/"摘要"/"科目"/"借方金额"/"贷方金额")分属不同行
        # 分录数据区在"贷方金额"表头之后:
        #   分录号(1) → 摘要(多行) → 科目(多行) → 现金流量(多行) → 借方金额 → 贷方金额
        # 策略: 找到"贷方金额"表头后的分录区，按分录号分割，提取每段的摘要文本
        if entry_start > 0:
            # 收集分录区所有行
            entry_lines = []
            for i in range(entry_start, len(lines)):
                line = lines[i].strip()
                if not line:
                    continue
                entry_lines.append(line)

            # 按分录号(纯数字行)分割
            entries = []
            current_entry = []
            for line in entry_lines:
                if re.match(r"^\d+$", line):
                    # 新分录号
                    if current_entry:
                        entries.append(current_entry)
                    current_entry = []
                else:
                    current_entry.append(line)
            if current_entry:
                entries.append(current_entry)

            # 从每个分录中提取摘要
            for entry in entries:
                summary_parts = []
                for line in entry:
                    # 跳过纯金额行
                    if re.match(r"^-?[\d,]+\.\d{2}$", line):
                        continue
                    # 跳过科目编码行 (以数字开头包含/)
                    if re.match(r"^\d", line) and "/" in line:
                        continue
                    # 跳过现金流量项目行 (含"的现金"关键词)
                    if "的现金" in line and "支付" in line:
                        continue
                    if "销售商品" in line or "提供劳务" in line:
                        continue
                    # 跳过含银行账号的长行
                    if "银行账户:" in line or "银行账户:" in line:
                        continue
                    summary_parts.append(line)

                if summary_parts:
                    summary_text = "".join(summary_parts).strip()
                    if summary_text:
                        vp.summary_lines.append(summary_text)
                vp.summary_lines.append(summary_text)

        vp.summary_full = " | ".join(vp.summary_lines)

        return vp

    def save_split_pdfs(self, pages: list[VoucherPage], source_pdf: Path,
                       output_dir: Path = None) -> list[Path]:
        """[已弃用] split()方法已内置保存逻辑，保留向后兼容"""
        # 此方法已弃用，split()方法中直接保存单页PDF
        return []


# ════════════════════════════════════════════════════════════════════
#  台账关联器
# ════════════════════════════════════════════════════════════════════

class VoucherLinker:
    """按 (交易金额, 摘要, 凭证号) 三维关联PDF到台账"""

    AMOUNT_TOLERANCE = _cfg.VOUCHER_AMOUNT_TOLERANCE  # 统一口径见 config.py（凭证验证宽松容差）

    def __init__(self):
        self.match_data = self._load_match_v2()

    def _load_match_v2(self) -> dict:
        """加载V2匹配结果"""
        if not MATCH_V2_FILE.exists():
            log_error("凭证裁切", f"匹配文件不存在: {MATCH_V2_FILE}")
            return {"matched": [], "partial_match": [], "unmatched": []}

        with open(MATCH_V2_FILE, "r", encoding="utf-8") as f:
            return json.load(f)

    def link(self, voucher_pages: list[VoucherPage]) -> dict:
        """将裁切出的凭证PDF关联到台账记录

        关联策略 (三维):
          1. 主键: (BIP凭证号, BIP期间, 账簿简称) → 精确关联
          2. 金额: max_amount = 台账付款金额 → 金额关联
          3. 摘要: 摘要含收款人名 → 模糊关联

        Returns:
            {
              "linked": [{pdf信息, 台账信息, 关联级别}],
              "ambiguous": [{pdf信息, 多个候选台账记录}],
              "orphan": [{pdf信息, 无匹配台账}]
            }
        """
        matched_records = self.match_data.get("matched", [])
        partial_records = self.match_data.get("partial_match", [])
        all_records = matched_records + partial_records

        # 建立查找索引
        # 索引1: (凭证号, 期间, 账簿简称) → 台账记录
        idx_voucher = {}
        # 索引2: 金额 → [台账记录]
        idx_amount = {}
        # 索引3: 收款人名 → [台账记录]
        idx_payee = {}

        for r in all_records:
            vno = r.get("BIP凭证号", "")
            period = r.get("BIP期间", r.get("期间", ""))
            book = r.get("BIP账簿简称", r.get("账簿简称", ""))
            amount = r.get("付款金额", 0)
            payee = r.get("收款人", "")

            key1 = (vno, period, book)
            idx_voucher.setdefault(key1, []).append(r)

            if amount > 0:
                idx_amount.setdefault(round(amount, 2), []).append(r)
            if payee:
                idx_payee.setdefault(payee[:4], []).append(r)

        linked = []
        ambiguous = []
        orphan = []

        for vp in voucher_pages:
            if not vp.is_voucher:
                continue

            result = {"pdf_voucher_no": vp.voucher_no, "pdf_period": vp.period,
                      "pdf_book": vp.book_short, "pdf_amount": vp.max_amount,
                      "pdf_summary": vp.summary_full[:80],
                      "pdf_source": vp.source_pdf, "pdf_page": vp.page_index}

            # ── 关联1: 凭证号+期间+账簿 精确匹配 ──
            key = (vp.voucher_no, vp.period, vp.book_short)
            if key in idx_voucher:
                records = idx_voucher[key]
                if len(records) == 1:
                    r = records[0]
                    result.update({
                        "台账单据编号": r["单据编号"],
                        "台账收款人": r["收款人"],
                        "台账付款金额": r["付款金额"],
                        "台账业务来源": r["业务来源"],
                        "关联级别": "L1_精确匹配",
                        "金额验证": abs(vp.max_amount - r["付款金额"]) <= self.AMOUNT_TOLERANCE,
                    })
                    linked.append(result)
                    continue
                else:
                    result["候选记录数"] = len(records)
                    result["关联级别"] = "ambiguous_voucher"
                    ambiguous.append(result)
                    continue

            # ── 关联2: 金额精确匹配 ──
            amt_key = round(vp.max_amount, 2)
            if amt_key in idx_amount:
                candidates = idx_amount[amt_key]
                if len(candidates) == 1:
                    r = candidates[0]
                    result.update({
                        "台账单据编号": r["单据编号"],
                        "台账收款人": r["收款人"],
                        "台账付款金额": r["付款金额"],
                        "台账业务来源": r["业务来源"],
                        "关联级别": "L2_金额匹配",
                        "金额验证": True,
                    })
                    linked.append(result)
                    continue
                else:
                    # ── 关联3: 金额+摘要消歧 ──
                    best = None
                    best_score = 0
                    for r in candidates:
                        score = self._score_summary(vp.summary_full, r.get("收款人", ""),
                                                    r.get("业务来源", ""))
                        if score > best_score:
                            best_score = score
                            best = r
                    if best and best_score >= 50:
                        result.update({
                            "台账单据编号": best["单据编号"],
                            "台账收款人": best["收款人"],
                            "台账付款金额": best["付款金额"],
                            "台账业务来源": best["业务来源"],
                            "关联级别": "L3_摘要消歧",
                            "金额验证": True,
                            "消歧得分": best_score,
                        })
                        linked.append(result)
                        continue
                    else:
                        result["候选记录数"] = len(candidates)
                        result["关联级别"] = "ambiguous_amount"
                        ambiguous.append(result)
                        continue

            # ── 关联4: 账簿+期间范围内模糊搜索 ──
            # 同账簿同期间，金额接近(±10%)
            book_period_matches = []
            for r in all_records:
                r_book = r.get("BIP账簿简称", r.get("账簿简称", ""))
                r_period = r.get("BIP期间", r.get("期间", ""))
                if r_book == vp.book_short and r_period == vp.period:
                    r_amt = r.get("付款金额", 0)
                    if r_amt > 0 and vp.max_amount > 0:
                        ratio = abs(vp.max_amount - r_amt) / max(vp.max_amount, r_amt)
                        if ratio < 0.1:  # 10%容差
                            book_period_matches.append(r)

            if len(book_period_matches) == 1:
                r = book_period_matches[0]
                result.update({
                    "台账单据编号": r["单据编号"],
                    "台账收款人": r["收款人"],
                    "台账付款金额": r["付款金额"],
                    "台账业务来源": r["业务来源"],
                    "关联级别": "L4_模糊匹配",
                    "金额验证": abs(vp.max_amount - r["付款金额"]) <= self.AMOUNT_TOLERANCE,
                })
                linked.append(result)
                continue

            # 无匹配
            result["关联级别"] = "orphan"
            orphan.append(result)

        return {"linked": linked, "ambiguous": ambiguous, "orphan": orphan}

    def _score_summary(self, pdf_summary: str, ledger_payee: str,
                       ledger_source: str) -> float:
        """摘要相似度评分 (复用 bip_match_v2 的逻辑)"""
        score = 0.0
        if not pdf_summary:
            return 0.0

        # 收款人名
        payee = ledger_payee or ""
        for suffix in ["有限公司", "有限责任公司", "股份有限公司", "分公司"]:
            payee = payee.replace(suffix, "")
        payee = payee.strip()

        if payee and len(payee) >= 2:
            if payee in pdf_summary:
                score += 50
            elif len(payee) >= 4 and payee[:4] in pdf_summary:
                score += 35
            elif payee[:2] in pdf_summary:
                score += 20

        # 业务来源关键词
        source_map = {
            "合同付款单": ["付款", "支付", "合同"],
            "付款单": ["付款", "支付"],
            "差旅报销单": ["差旅", "出差", "报销"],
            "业务招待报销单": ["招待", "接待", "报销"],
        }
        source_kws = source_map.get(ledger_source, [])
        for kw in source_kws:
            if kw in pdf_summary:
                score += 30
                break

        return score

    def place_voucher_pdfs(self, linked_results: list[dict],
                           split_dir: Path = None) -> dict:
        """将已关联的凭证PDF放置到records目录

        目标: records/<项目>/<sub>/<单据编号>/凭证_<账簿>_<期间>_<凭证号>.pdf
        """
        if split_dir is None:
            split_dir = SPLIT_DIR

        placed = 0
        skipped = 0
        errors = 0

        for lr in linked_results:
            doc_no = lr.get("台账单据编号", "")
            book = lr.get("pdf_book", "")
            period = lr.get("pdf_period", "")
            vno = lr.get("pdf_voucher_no", "")

            if not doc_no:
                errors += 1
                continue

            # 找records目录
            rec_dir = None
            for d in RECORDS_DIR.rglob(doc_no):
                if d.is_dir():
                    rec_dir = d
                    break

            if not rec_dir:
                errors += 1
                continue

            # 源PDF
            source_name = lr.get("pdf_source", "")
            # 在split_dir中找对应文件
            pattern = f"{book}_{period}_{vno}.pdf" if book and period and vno else None
            src_pdf = None
            if pattern:
                src_pdf = split_dir / pattern
            if not src_pdf or not src_pdf.exists():
                # 按page index找
                src_pdf = split_dir / f"{source_name}_page{lr.get('pdf_page', 0) + 1}.pdf"

            if not src_pdf or not src_pdf.exists():
                errors += 1
                continue

            # 目标文件
            target_name = f"凭证_{book}_{period}_{vno}".replace("/", "_") + ".pdf"
            target_path = rec_dir / target_name

            if target_path.exists():
                skipped += 1
                continue

            shutil.copy2(str(src_pdf), str(target_path))
            placed += 1

        return {"placed": placed, "skipped": skipped, "errors": errors}


# ════════════════════════════════════════════════════════════════════
#  主函数
# ════════════════════════════════════════════════════════════════════

def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="凭证PDF裁切+关联器")
    parser.add_argument("--pdf", help="单个PDF文件路径")
    parser.add_argument("--dir", help="批量处理目录")
    parser.add_argument("--split-only", action="store_true", help="只裁切不关联")
    parser.add_argument("--place", action="store_true", help="将已关联PDF放到records目录")
    args = parser.parse_args()

    print("=" * 70)
    print("  凭证PDF裁切+关联器")
    print("=" * 70)

    cutter = VoucherCutter()
    all_pages = []

    # 处理PDF文件
    pdf_files = []
    if args.pdf:
        pdf_files.append(Path(args.pdf))
    elif args.dir:
        pdf_dir = Path(args.dir)
        pdf_files = sorted(pdf_dir.glob("*.pdf"))
    else:
        # 默认检查已有凭证PDF目录
        default_dir = _cfg.BIP_PDF_DIR
        if default_dir.exists():
            pdf_files = sorted(default_dir.glob("*.pdf"))
            print(f"\n📂 使用默认目录: {default_dir} ({len(pdf_files)} 个PDF)")
        else:
            print("  请指定 --pdf 或 --dir 参数")
            return

    if not pdf_files:
        print("  ⚠️ 未找到PDF文件")
        return

    # 裁切+提取+保存 (split方法已内置保存逻辑)
    log_console(f"\n📄 处理 {len(pdf_files)} 个PDF文件...", "凭证裁切")
    for pdf_path in pdf_files:
        pages = cutter.split(pdf_path, save=True)
        all_pages.extend(pages)

    # 信息提取汇总
    vouchers = [p for p in all_pages if p.is_voucher]
    print("\n📊 信息提取汇总:")
    print(f"  总页数: {len(all_pages)}")
    print(f"  有效凭证: {len(vouchers)}")
    print(f"  非凭证页: {len(all_pages) - len(vouchers)}")

    if vouchers:
        print("\n  凭证详情:")
        for vp in vouchers[:10]:
            print(f"    {vp.book_short or '?'} | {vp.period or '?'} | {vp.voucher_no} "
                  f"| ¥{vp.max_amount:,.2f} | {vp.summary_full[:40]}")
        if len(vouchers) > 10:
            print(f"    ... 还有 {len(vouchers) - 10} 张")

    # 关联到台账
    if not args.split_only and vouchers:
        print("\n🔗 关联到台账...")
        linker = VoucherLinker()
        results = linker.link(vouchers)

        print("\n  关联结果:")
        print(f"    ✅ 已关联: {len(results['linked'])}")
        print(f"    ❓ 歧义:   {len(results['ambiguous'])}")
        print(f"    ❌ 孤立:   {len(results['orphan'])}")

        if results["linked"]:
            print("\n  关联详情:")
            by_level = {}
            for r in results["linked"]:
                lvl = r.get("关联级别", "?")
                by_level.setdefault(lvl, 0)
                by_level[lvl] += 1
            for lvl, cnt in sorted(by_level.items()):
                print(f"    {lvl}: {cnt}")

            for r in results["linked"][:5]:
                print(f"    {r.get('pdf_book','')}_{r.get('pdf_period','')}_{r.get('pdf_voucher_no','')} "
                      f"→ {r.get('台账单据编号','')} | ¥{r.get('台账付款金额',0):,.2f} | {r.get('关联级别','')}")

        if results["orphan"]:
            print("\n  孤立凭证 (无匹配台账):")
            for r in results["orphan"][:5]:
                print(f"    {r.get('pdf_book','')}_{r.get('pdf_period','')}_{r.get('pdf_voucher_no','')} "
                      f"| ¥{r.get('pdf_amount',0):,.2f} | {r.get('pdf_summary','')[:40]}")

        # 放置PDF到records
        if args.place and results["linked"]:
            print("\n📁 放置凭证PDF到records目录...")
            place_result = linker.place_voucher_pdfs(results["linked"])
            print(f"  放置: {place_result['placed']}, 跳过: {place_result['skipped']}, "
                  f"错误: {place_result['errors']}")

        # 保存关联报告
        report_path = OUTPUT_DIR / "voucher_link_report.json"
        with Path(report_path).open("w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"\n💾 关联报告: {report_path}")

    print(f"\n{'='*70}")
    print("  完成!")
    print(f"{'='*70}")


if __name__ == "__main__":
    main()
