#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
为现有项目合并PDF补入BIP凭证页 + 回单去重 + 中行回单筛选

1. 从 bip_voucher_pdfs/ 找到每条记录的凭证PDF，插入为第1页
2. 平安/建行回单去重：同一笔交易的重复回单页只保留1份
3. 中行回单筛选：中行回单上下2笔，只保留金额与台账一致的页面

输入: output/{项目}_合并PDF/{单据编号}_合并.pdf (198个)
输出: output/最终合并PDF_{YYYYMMDD}/{项目}_{业务来源}_{收款人}_{金额}元_{单据编号}.pdf
"""

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

import fitz
import openpyxl
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter
from utils.ledger_utils import load_ledger_records, build_doc_no_index, to_float, safe_filename
from utils.report_utils import ColorScheme
from utils.pdf_utils import extract_text_from_page, open_pdf
from logger import log_console, log_error

import config

_LOG_OP = "凭证修正"

OUTPUT_DIR = config.OUTPUT_DIR
PAYMENT_ACCOUNT_DIR = config.PAYMENT_ACCOUNT_DIR

BIP_PDFS_DIR = config.BIP_PDF_DIR
BIP_SPLIT_DIR = OUTPUT_DIR / "bip_voucher_split"
BIP_MATCH_JSON = config.V2_MATCH_FILE
RECEIPT_MATCH_JSON = OUTPUT_DIR / "BankReceiptMatch" / "_匹配结果_最终.json"

SOURCE_DIRS = {
    "示例综合项目": OUTPUT_DIR / "示例综合项目_合并PDF",
    "金湾": OUTPUT_DIR / "金湾_合并PDF",
    "园洲": OUTPUT_DIR / "园洲_合并PDF",
    "茶溪": OUTPUT_DIR / "茶溪_合并PDF",
}

GREEN = ColorScheme.GREEN
RED = ColorScheme.RED
YELLOW = ColorScheme.YELLOW
HDR = ColorScheme.HEADER_FONT
HDR_BG = ColorScheme.HEADER_BG


class VoucherFixer:
    """补凭证 + 回单去重 + 中行筛选 处理器。"""

    def __init__(
        self,
        output_dir: Path | None = None,
        payment_account_dir: Path | None = None,
        bip_pdfs_dir: Path | None = None,
        bip_split_dir: Path | None = None,
        bip_match_json: Path | None = None,
        receipt_match_json: Path | None = None,
        source_dirs: dict[str, Path] | None = None,
    ):
        self.output_dir = output_dir or OUTPUT_DIR
        self.payment_account_dir = payment_account_dir or PAYMENT_ACCOUNT_DIR
        self.bip_pdfs_dir = bip_pdfs_dir or BIP_PDFS_DIR
        self.bip_split_dir = bip_split_dir or BIP_SPLIT_DIR
        self.bip_match_json = bip_match_json or BIP_MATCH_JSON
        self.receipt_match_json = receipt_match_json or RECEIPT_MATCH_JSON
        self.source_dirs = source_dirs if source_dirs is not None else dict(SOURCE_DIRS)

    # ── 数据加载 ──

    def load_ledger(self) -> dict:
        """加载台账，返回 {单据编号 → 记录} 字典。"""
        return build_doc_no_index(load_ledger_records(self.payment_account_dir))

    def build_bip_index(self) -> dict:
        """构建 {单据编号 → (账簿, 期间, 凭证号)} 索引。"""
        if not self.bip_match_json.exists():
            return {}
        try:
            with open(self.bip_match_json, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            # 上游非原子写损坏时降级为空索引，不中断整体流程
            log_error(f"读取BIP匹配JSON失败 ({self.bip_match_json.name})", e)
            return {}
        idx = {}
        for item in data.get("matched", []) + data.get("partial_match", []):
            doc = item.get("单据编号", "")
            if doc:
                vno = item.get("BIP凭证号", "")
                fixed = item.get("BIP凭证号_修正")
                if fixed:
                    vno = fixed
                idx[doc] = {
                    "book": item.get("账簿简称", ""),
                    "period": item.get("BIP期间", item.get("期间", "")),
                    "voucher_no": vno,
                    "ledger_vn": item.get("会计凭证号_台账", ""),
                }
        for item in data.get("unmatched", []):
            doc = item.get("单据编号", "")
            if doc:
                reason = item.get("原因", "")
                vn = ""
                m = re.search(r"凭证号=记-(\d+)", reason)
                if m:
                    vn = f"记-{m.group(1)}"
                if not vn:
                    lv = item.get("会计凭证号_台账")
                    if lv:
                        try:
                            vn = f"记-{int(float(lv))}"
                        except Exception as e:
                            log_error("解析凭证号", e)
                idx[doc] = {
                    "book": item.get("账簿简称", ""),
                    "period": item.get("期间", ""),
                    "voucher_no": vn,
                    "ledger_vn": item.get("会计凭证号_台账", ""),
                }
        return idx

    def build_receipt_index(self) -> dict:
        """构建 {单据编号 → (bank_type, payment_no)} 索引。"""
        if not self.receipt_match_json.exists():
            return {}
        try:
            with open(self.receipt_match_json, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            log_error(f"读取回单匹配JSON失败 ({self.receipt_match_json.name})", e)
            return {}
        idx = {}
        for item in data:
            doc = item.get("document_no", "")
            if doc:
                idx[doc] = {
                    "bank_type": item.get("bank_type", ""),
                    "payment_no": item.get("payment_no", ""),
                    "amount": item.get("matched_amount", item.get("amount", 0)),
                }
        return idx

    # ── 凭证查找 ──

    def find_voucher_pdf(self, bip_info: dict) -> Path | None:
        """查找BIP凭证PDF。

        2026-07-17 阶段 3 DRY 收敛：委托给 utils.voucher_utils.find_voucher_pdf（统一实现）。
        统一函数兼容 fix_vouchers 的字段命名（book/ledger_vn）和 merge_abc 的命名（book_short/ledger_voucher_no）。

        注意：目录优先级从原来的 [PDF_DIR, SPLIT_DIR] 改为 [SPLIT_DIR, PDF_DIR]，
        与 merge_abc 保持一致（SPLIT 是更精确的拆分结果，应优先）。
        """
        from utils.voucher_utils import find_voucher_pdf as _find_voucher_pdf
        return _find_voucher_pdf(bip_info, self.bip_split_dir, self.bip_pdfs_dir)

    # ── 回单处理 ──

    @staticmethod
    def dedup_receipt_pages(doc: fitz.Document, bank_type: str) -> list[int]:
        """回单去重：返回应保留的页面索引列表。

        策略：
        - 平安/建行：同一回单号内容只保留第一页
        - 中行(BOC)：按金额筛选，只保留与台账金额匹配的页面
        """
        keep = []
        seen_receipt_nos = set()
        last_receipt_no = None  # 连续同号页 = 同一张跨页回单，全部保留

        for i in range(doc.page_count):
            text = extract_text_from_page(doc, i)

            # 判断是否为回单页
            is_receipt = bool(re.search(r'回单|付款回单|收付款业务回单', text))
            if not is_receipt:
                keep.append(i)
                last_receipt_no = None
                continue

            # 提取回单号
            receipt_no = ""
            m = re.search(r'回单号[：:]?\s*(\d+)', text)
            if m:
                receipt_no = m.group(1)
            if not receipt_no:
                # 兜底：标签紧邻的数字（限长防抓到无关长数字串）
                m = re.search(r'(?:验证码|回单凭证)号?[：:]?\s*(\d{6,20})', text)
                if m:
                    receipt_no = m.group(1)

            if receipt_no:
                if receipt_no == last_receipt_no:
                    # 与上一页同号：同一张回单的跨页后续页，保留（防丢页）
                    keep.append(i)
                    continue
                if receipt_no in seen_receipt_nos:
                    # 非连续再次出现同号 = 重复导出的回单，跳过去重
                    continue
                seen_receipt_nos.add(receipt_no)
            last_receipt_no = receipt_no

            # 中行特殊处理：检查页面中金额是否在多笔中
            if bank_type == "BOC":
                # 提取页面中的金额
                amounts = re.findall(r'(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)', text)
                # 中行回单常见的上下两笔格式：页面包含两个付款金额
                if len(amounts) >= 2:
                    # 保留该页面（后续用台账金额在外部筛选）
                    pass

            keep.append(i)

        return keep

    def merge_pdfs(
        self,
        source_pdf: Path,
        voucher_pdf: Path | None,
        output_path: Path,
        bank_type: str,
        ledger_amount: float,
    ) -> bool:
        """合并：凭证(选) + 源PDF(去重回单 + 全局页面去重) → 输出PDF。"""
        try:
            out = fitz.open()
            seen_hashes = set()  # 全局页面文本指纹去重

            # 1. 凭证页（如果提供）— 去重
            if voucher_pdf and voucher_pdf.exists():
                src = open_pdf(voucher_pdf)
                try:
                    for pi in range(src.page_count):
                        text = extract_text_from_page(src, pi).strip()
                        # 全文 hash 防截断碰撞（同模板页前 500 字相同、差异在
                        # 500 字之后时，截断指纹会把不同页误判为重复而丢页）
                        fp = hashlib.sha256(text.encode()).hexdigest() if text else ""
                        if fp and fp in seen_hashes:
                            continue  # 跳过重复凭证页
                        if fp:
                            seen_hashes.add(fp)
                        out.insert_pdf(src, from_page=pi, to_page=pi)
                finally:
                    src.close()

            # 2. 源PDF（去重回单）
            src = open_pdf(source_pdf)
            try:
                keep_pages = self.dedup_receipt_pages(src, bank_type)

                # 中行额外筛选：只保留金额与台账匹配的回单页
                if bank_type == "BOC" and ledger_amount > 0:
                    filtered_keep = []
                    for idx in keep_pages:
                        text = extract_text_from_page(src, idx)
                        is_receipt = bool(re.search(r'回单|付款回单|收付款业务回单', text))
                        if is_receipt:
                            amounts = re.findall(r'(?:金额|付款金额|交易金额).*?(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)', text)
                            page_amounts = [to_float(a) for a in amounts]
                            matched = any(abs(a - ledger_amount) <= ledger_amount * 0.01
                                          for a in page_amounts if a > 0)
                            if matched or not amounts:
                                filtered_keep.append(idx)
                        else:
                            filtered_keep.append(idx)
                    keep_pages = filtered_keep

                # 插入保留的页面 — 全局去重
                for idx in keep_pages:
                    text = extract_text_from_page(src, idx).strip()
                    # 全文 hash（同凭证页，防截断碰撞丢页）
                    fp = hashlib.sha256(text.encode()).hexdigest() if text else ""
                    if fp and fp in seen_hashes:
                        continue  # 跳过与已插入页面重复的页
                    if fp:
                        seen_hashes.add(fp)
                    out.insert_pdf(src, from_page=idx, to_page=idx)
            finally:
                src.close()

            if out.page_count == 0:
                out.close()
                return False

            output_path.parent.mkdir(parents=True, exist_ok=True)
            out.save(str(output_path))
            out.close()
            return True
        except Exception as e:
            log_console(f"  ❌ 合并失败: {e}", _LOG_OP)
            return False

    # ── 工具 ──

    @staticmethod
    def tof(val) -> float:
        """安全金额转换（委托给 utils.ledger_utils.to_float）"""
        return to_float(val)

    @staticmethod
    def sf(name: str, mx: int = 30) -> str:
        """清理文件名非法字符（委托给 utils.ledger_utils.safe_filename）"""
        return safe_filename(name, mx)

    # ── Excel 输出 ──

    @staticmethod
    def gen_xls(results: list[dict], path: Path, stats: dict, total: int) -> None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "最终核对"

        hdrs = ["序号", "单据编号", "项目", "业务来源", "收款人", "台账金额",
                "凭证补充", "银行类型", "输出文件名", "页数", "状态"]
        for c, h in enumerate(hdrs, 1):
            cell = ws.cell(row=1, column=c, value=h)
            cell.font = HDR
            cell.fill = HDR_BG
            cell.alignment = Alignment(horizontal="center")

        for i, r in enumerate(results, 1):
            row = i + 1
            ws.cell(row=row, column=1, value=i)
            ws.cell(row=row, column=2, value=r.get("doc", ""))
            ws.cell(row=row, column=3, value=r.get("proj", ""))
            ws.cell(row=row, column=4, value=r.get("src", ""))
            ws.cell(row=row, column=5, value=r.get("payee", ""))
            ws.cell(row=row, column=6, value=r.get("amt", 0))
            ws.cell(row=row, column=7, value=r.get("v_ok", ""))
            ws.cell(row=row, column=8, value=r.get("bt", ""))
            ws.cell(row=row, column=9, value=r.get("fn", ""))
            ws.cell(row=row, column=10, value=r.get("pc", 0))
            ws.cell(row=row, column=11, value=r.get("status", ""))

            for c in [7, 11]:
                cell = ws.cell(row=row, column=c)
                val = str(cell.value or "")
                if "✅" in val:
                    cell.fill = GREEN
                elif "❌" in val:
                    cell.fill = RED
                # else: 不设置 fill（保持默认）

        widths = [5, 22, 16, 14, 26, 11, 8, 10, 55, 6, 8]
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "B2"

        # 统计
        ws2 = wb.create_sheet("统计")
        ws2.append(["最终核对统计"])
        ws2.append(["总记录数", total])
        ws2.append(["凭证补充数", f"{stats['v_ok']}/{total}"])
        ws2.append(["回单去重(建行/中行)", stats["receipt_dedup"]])
        ws2.append(["中行金额筛选", stats["boc_filter"]])

        path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(str(path))
        wb.close()

    # ── 主流程 ──

    def run(self) -> None:
        """主处理流程。"""
        print("=" * 70)
        print("  补凭证 + 回单去重 + 中行筛选")
        print("=" * 70)

        ds = datetime.now().strftime("%Y%m%d")
        dest = self.output_dir / f"最终合并PDF_{ds}"
        dest.mkdir(parents=True, exist_ok=True)

        # 加载数据
        print("\n📋 加载台账...")
        ledger = self.load_ledger()
        print(f"   {len(ledger)} 条")

        print("🔗 加载BIP凭证索引...")
        bip_idx = self.build_bip_index()
        print(f"   {len(bip_idx)} 条")

        print("🔗 加载回单银行类型...")
        rcp_idx = self.build_receipt_index()
        print(f"   {len(rcp_idx)} 条")

        # 收集源文件 — 优先从 SOURCE_DIRS 查找，回退到 merge 输出的合并PDF_目录
        sources = {}
        for proj, d in self.source_dirs.items():
            if not d.exists():
                continue
            for f in d.glob("*_合并.pdf"):
                doc_no = f.stem.replace("_合并", "")
                sources[doc_no] = f

        # 回退: 查找 merge 输出的 合并PDF_{YYYYMMDD}/ 目录
        if not sources:
            merge_dirs = sorted(self.output_dir.glob("合并PDF_*"), reverse=True)
            for merge_dir in merge_dirs:
                if not merge_dir.is_dir():
                    continue
                # merge 输出文件名格式: {doc_no}_{业务来源}_{收款人}_{金额}.pdf
                # 用 doc_no 前缀匹配
                for f in merge_dir.rglob("*.pdf"):
                    name = f.name
                    # 提取 doc_no (文件名第一段 _ 之前的部分)
                    doc_no = name.split("_")[0] if "_" in name else name.replace(".pdf", "")
                    if doc_no and doc_no not in sources:
                        sources[doc_no] = f
                if sources:
                    print(f"  📂 从 merge 目录加载: {merge_dir.name}")
                    break

        print(f"\n📂 源PDF: {len(sources)} 个")

        results = []
        stats = {"v_ok": 0, "v_miss": 0, "receipt_dedup": 0, "boc_filter": 0}

        for doc_no, rec in ledger.items():
            proj = str(rec.get("项目名称", "")).strip()
            src_ = str(rec.get("业务来源", "")).strip()
            payee = str(rec.get("收款人", "")).strip()
            amt = self.tof(rec.get("付款金额(元)", rec.get("付款金额", 0)))

            src_pdf = sources.get(doc_no)
            if not src_pdf:
                results.append({"doc": doc_no, "status": "❌无源文件"})
                continue

            # 找凭证
            bi = bip_idx.get(doc_no, {})
            vpdf = self.find_voucher_pdf(bi)

            # 银行类型
            ri = rcp_idx.get(doc_no, {})
            bt = ri.get("bank_type", "")

            # 输出文件名
            dname = f"{self.sf(proj, 20)}_{self.sf(src_, 15)}_{self.sf(payee, 30)}_{amt:.2f}元_{doc_no}.pdf"
            dpath = dest / dname

            # 合并
            ok = self.merge_pdfs(src_pdf, vpdf, dpath, bt, amt)
            pc = 0
            if ok:
                doc = open_pdf(dpath)
                pc = doc.page_count
                doc.close()

            v_ok = "✅" if vpdf else ("—" if not bi.get("voucher_no") else "❌")
            if vpdf:
                stats["v_ok"] += 1
            else:
                stats["v_miss"] += 1

            if bt in ("BOC", "CCB0354", "CCB0956"):
                stats["receipt_dedup"] += 1
            if bt == "BOC":
                stats["boc_filter"] += 1

            status = "✅" if ok else "❌"
            results.append({
                "doc": doc_no, "proj": proj, "src": src_, "payee": payee,
                "amt": amt, "v_ok": v_ok, "bt": bt,
                "fn": dname if ok else "", "pc": pc,
                "status": status,
            })

            if len(results) % 30 == 0:
                print(f"  [{len(results)}/{len(ledger)}] {doc_no} 凭证={v_ok} 银行={bt} {pc}页")

        # 输出核对台账
        xls = dest / f"最终核对台账_{ds}.xlsx"
        self.gen_xls(results, xls, stats, len(ledger))
        print(f"\n📊 核对台账: {xls}")

        # 汇总
        t = len(ledger)
        print("\n" + "=" * 70)
        print("  最终处理报告")
        print("=" * 70)
        print(f"  总记录数:       {t}")
        print(f"  凭证补充:       {stats['v_ok']}/{t} ({stats['v_ok']/t*100:.1f}%)" if t
              else "  凭证补充:       0/0（台账为空）")
        log_console(f"  回单去重(CCB):  {stats['receipt_dedup']}条", _LOG_OP)
        print(f"  中行筛选(BOC):  {stats['boc_filter']}条")
        print(f"  输出目录:       {dest}")
        print("=" * 70)


# ── 向后兼容：模块级函数别名（委托给默认实例）──

_default = VoucherFixer()


def load_ledger() -> dict:
    return _default.load_ledger()


def build_bip_index() -> dict:
    return _default.build_bip_index()


def build_receipt_index() -> dict:
    return _default.build_receipt_index()


def find_voucher_pdf(bip_info: dict) -> Path | None:
    return _default.find_voucher_pdf(bip_info)


def dedup_receipt_pages(doc: fitz.Document, bank_type: str) -> list[int]:
    return VoucherFixer.dedup_receipt_pages(doc, bank_type)


def merge_pdfs(source_pdf: Path, voucher_pdf: Path | None,
               output_path: Path, bank_type: str, ledger_amount: float) -> bool:
    return _default.merge_pdfs(source_pdf, voucher_pdf, output_path, bank_type, ledger_amount)


def tof(val) -> float:
    return VoucherFixer.tof(val)


def sf(name: str, mx: int = 30) -> str:
    return VoucherFixer.sf(name, mx)


def gen_xls(results: list[dict], path: Path, stats: dict, total: int) -> None:
    VoucherFixer.gen_xls(results, path, stats, total)


def main() -> None:
    VoucherFixer().run()


if __name__ == "__main__":
    main()
