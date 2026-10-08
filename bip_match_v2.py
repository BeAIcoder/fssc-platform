#!/usr/bin/env python3
"""BIP凭证匹配引擎 V2 — 4级递进匹配 + 摘要分类

替代旧的 bip_voucher_tool.py / bip_fix_rematch.py / bip_rematch.py 三套互为补丁的匹配逻辑。

核心改进:
  - Level 1: 凭证号+金额 双重验证 (旧代码只验证凭证号，不验证金额 → 52/198错误)
  - Level 2: 精确金额匹配 (凭证号错误时，用金额找到正确凭证)
  - Level 3: 金额+摘要消歧 (同金额多条，用收款人名/业务来源消歧)
  - Level 4: 拆单/计提+付款配对 (一笔台账对应BIP中"计提"+"付款"两笔)

输入:
  - 台账Excel: paymentAccount/ 下3个文件
  - BIP导出Excel: downloads/凭证列表_*.xlsx (4个Sheet, 含分录摘要/借方金额/贷方金额)

输出:
  - output/bip_voucher_match_v2.json

用法:
  python bip_match_v2.py              # 全量匹配
  python bip_match_v2.py --test-one   # 每个项目只处理1条(验证用)
  python bip_match_v2.py --book 金湾   # 只处理指定账簿
  python bip_match_v2.py --diff       # 与旧match.json对比差异
"""

import json
import os
import sys
from pathlib import Path
from datetime import datetime
from itertools import combinations

import pandas as pd

import config
from config import (
    CODE_TO_BOOK_SHORT as _CODE_TO_BOOK,
    PROJECT_TO_BOOK_SHORT as _PROJECT_TO_BOOK,
    BOOK_SHORT_TO_FULL as _BOOK_SHORT_TO_FULL,
    BOOK_FULL_TO_SHORT as _BOOK_FULL_TO_SHORT,
)
from utils.text_utils import normalize_company_name
from utils.ledger_utils import to_float
from logger import log_console, log_error

_LOG_OP = "BIP匹配"


class BipMatchEngine:
    """BIP凭证4级递进匹配引擎

    将12个顶层函数封装为类方法，match_one_voucher 拆分为 L1-L4b 子方法。
    """

    # ── 账簿映射（统一引用 config 单一数据源） ──
    CODE_TO_BOOK = _CODE_TO_BOOK
    PROJECT_TO_BOOK = _PROJECT_TO_BOOK
    BOOK_SHORT_TO_FULL = _BOOK_SHORT_TO_FULL
    BOOK_FULL_TO_SHORT = _BOOK_FULL_TO_SHORT

    # ── 摘要关键词分类 ──
    SUMMARY_KEYWORDS = {
        "出差": ["出差", "差旅"],
        "接待": ["接待", "招待"],
        "付款": ["付款", "支付", "申请"],
        "扣缴": [
            "扣缴", "代扣", "个税", "社保", "公积金",
            "工会费", "缴税", "缴款", "税款", "代缴", "缴纳",
        ],
    }

    def __init__(
        self,
        payment_account_dir: Path = None,
        downloads_dir: Path = None,
        output_dir: Path = None,
        match_file: Path = None,
        amount_tolerance: float = None,
    ):
        # 路径配置（统一从 config.py 读取，不再硬编码）
        self.project_root = Path(__file__).parent
        self.payment_account_dir = payment_account_dir or config.PAYMENT_ACCOUNT_DIR
        self.downloads_dir = downloads_dir or config.DOWNLOAD_DIR
        self.output_dir = output_dir or config.OUTPUT_DIR
        self.v2_match_file = match_file or config.V2_MATCH_FILE
        self.old_match_file = self.v2_match_file  # [2026-07-17] V1已废弃归档，旧基线现为V2自身(自比对)
        self.new_match_file = self.v2_match_file

        # 金额匹配容差（默认与全局对账口径一致：config.AMOUNT_TOLERANCE=0.01 元。
        # 旧默认 1.0 元过宽：凭证号+金额双重验证下，差 0.5 元的不同凭证会被判一致）
        self.amount_tolerance = amount_tolerance if amount_tolerance is not None \
            else config.AMOUNT_TOLERANCE

    # ════════════════════════════════════════════════════════════════════
    #  金额与文本工具
    # ════════════════════════════════════════════════════════════════════

    def classify_summary(self, summary: str) -> str:
        """根据摘要文本分类为 出差/接待/付款/扣缴/其他"""
        if not summary:
            return "其他"
        for category, keywords in self.SUMMARY_KEYWORDS.items():
            for kw in keywords:
                if kw in summary:
                    return category
        return "其他"

    @staticmethod
    def parse_amount(val) -> float:
        """安全解析金额字符串（委托给 utils.ledger_utils.to_float）"""
        return to_float(val)

    def bip_row_amount(self, row) -> float:
        """取BIP行的金额 = max(abs(借方), abs(贷方))"""
        debit = self.parse_amount(row.get("借方金额", 0))
        credit = self.parse_amount(row.get("贷方金额", 0))
        return max(abs(debit), abs(credit))

    def amount_match(self, a: float, b: float, tolerance: float = None) -> bool:
        """金额匹配判断"""
        tol = tolerance if tolerance is not None else self.amount_tolerance
        if a == 0 or b == 0:
            return False
        return abs(a - b) <= tol

    @staticmethod
    def _normalize_payee(payee: str) -> str:
        """清洗收款人名称用于摘要匹配——委托给统一的 normalize_company_name"""
        return normalize_company_name(payee)

    def _summary_similarity(self, bip_summary: str, ledger_payee: str,
                            ledger_source: str, bip_voucher_summary: str = "") -> float:
        """摘要相似度评分: 收款人名(+50) + 业务来源(+30) + 凭证摘要(+20)"""
        score = 0.0
        combined = f"{bip_summary} {bip_voucher_summary}"

        # 收款人名出现在摘要中 → +50 (唯一性最强)
        payee = self._normalize_payee(ledger_payee)
        if payee and len(payee) >= 2:
            if payee in bip_summary or payee in bip_voucher_summary:
                score += 50
            # 部分匹配: 收款人名的前4字
            elif len(payee) >= 4 and payee[:4] in combined:
                score += 35
            elif len(payee) >= 2 and payee[:2] in combined:
                score += 20

        # 业务来源关键词匹配 → +30
        if ledger_source:
            source_map = {
                "合同付款单": ["付款", "支付", "合同"],
                "合同分摊付款单": ["分摊", "付款", "支付"],
                "付款单": ["付款", "支付"],
                "差旅报销单": ["差旅", "出差", "报销"],
                "业务招待报销单": ["招待", "接待", "报销"],
            }
            source_kws = source_map.get(ledger_source, [])
            for kw in source_kws:
                if kw in combined:
                    score += 30
                    break  # 只加一次

        # 凭证摘要非空且有内容 → +20 (补充信息)
        if bip_voucher_summary and bip_voucher_summary.strip():
            # 凭证摘要含收款人名额外加分
            if payee and payee in bip_voucher_summary:
                score += 20

        return score

    # ════════════════════════════════════════════════════════════════════
    #  数据读取
    # ════════════════════════════════════════════════════════════════════

    def read_ledger_records(self) -> list[dict]:
        """从paymentAccount目录读取所有台账记录"""
        # 动态查找AP台账
        ap_candidates = list(self.payment_account_dir.glob("付款台账_合同及付款单_*.xlsx"))
        ap_file = max(ap_candidates, key=lambda p: p.stat().st_mtime) if ap_candidates else None

        files = [
            (ap_file, "合同及付款单"),
            (self.payment_account_dir / "付款池台账_差旅费报销单_2026上半年.xlsx", "差旅费报销单"),
            (self.payment_account_dir / "付款池台账_招待费报销单_2026上半年.xlsx", "招待费报销单"),
        ]

        all_records = []
        for fpath, source_label in files:
            if not fpath or not fpath.exists():
                log_error("BIP台账读取", f"文件不存在: {fpath}")
                continue

            raw = pd.read_excel(fpath, header=None, dtype=str)

            # 动态查找表头行 (扫描前10行找"单据编号")
            header_row = 2
            for r in range(min(10, len(raw))):
                for c in range(min(30, len(raw.columns))):
                    v = str(raw.iloc[r, c]).strip() if pd.notna(raw.iloc[r, c]) else ""
                    if "单据编号" in v:
                        header_row = r
                        break
                else:
                    continue
                break

            headers = [str(h).strip() if pd.notna(h) else "" for h in raw.iloc[header_row].tolist()]

            # 列名→索引映射
            col_map = {}
            for i, h in enumerate(headers):
                if h and h not in col_map:
                    col_map[h] = i

            for idx in range(header_row + 1, len(raw)):
                doc_no_cell = raw.iloc[idx, col_map.get("单据编号", -1)] if "单据编号" in col_map else None
                if pd.isna(doc_no_cell) or not str(doc_no_cell).strip():
                    continue
                doc_no = str(doc_no_cell).strip()
                if "小计" in doc_no or "合计" in doc_no:
                    continue

                def get_cell(col_name) -> str:
                    ci = col_map.get(col_name, -1)
                    if ci < 0:
                        return ""
                    v = raw.iloc[idx, ci]
                    return str(v).strip() if pd.notna(v) else ""

                voucher_no_str = get_cell("会计凭证号")
                if not voucher_no_str or voucher_no_str == "nan":
                    continue
                try:
                    voucher_f = float(voucher_no_str)
                    if not voucher_f.is_integer():
                        # "17.5" 之类非整数凭证号不允许静默截断为 17（会错配凭证）
                        log_error("解析台账凭证号", f"非整数凭证号: {voucher_no_str}")
                        continue
                    voucher_int = int(voucher_f)
                except (ValueError, TypeError):
                    continue

                entry_date = get_cell("入账日期")[:10]
                period = entry_date[:7] if entry_date else ""

                company_code = get_cell("公司代码")
                project_name = get_cell("项目名称")
                book_short = self.CODE_TO_BOOK.get(company_code, "")
                if not book_short:
                    for proj_key, bs in self.PROJECT_TO_BOOK.items():
                        if proj_key in project_name:
                            book_short = bs
                            break

                amount = self.parse_amount(get_cell("申请付款金额") or get_cell("付款金额(元)") or get_cell("付款金额"))

                all_records.append({
                    "单据编号": doc_no,
                    "收款人": get_cell("付款对象名称") or get_cell("收款人"),
                    "付款金额": amount,
                    "入账日期": entry_date,
                    "会计凭证号": voucher_int,
                    "期间": period,
                    "业务来源": get_cell("业务来源") or source_label,
                    "项目名称": project_name,
                    "公司代码": company_code,
                    "账簿简称": book_short,
                })

        print(f"  paymentAccount台账记录: {len(all_records)} 条")
        return all_records

    def read_bip_export(self) -> dict[str, pd.DataFrame]:
        """读取BIP导出Excel的所有Sheet"""
        candidates = (
            list(self.downloads_dir.glob("凭证列表_*.xlsx"))
            + list(self.downloads_dir.glob("BIP*.xlsx"))
            + list(self.downloads_dir.glob("凭证*.xls"))
        )
        if not candidates:
            raise FileNotFoundError(f"在 {self.downloads_dir} 中未找到BIP导出文件")

        export_path = max(candidates, key=lambda p: p.stat().st_mtime)
        print(f"  BIP导出文件: {export_path.name}")

        xls = pd.ExcelFile(export_path)
        sheets = {}
        for sn in xls.sheet_names:
            df = pd.read_excel(xls, sheet_name=sn, header=1, dtype=str).fillna("")
            sheets[sn] = df
            print(f"    Sheet: {sn} ({len(df)} rows)")

        return sheets

    # ════════════════════════════════════════════════════════════════════
    #  4级递进匹配引擎
    # ════════════════════════════════════════════════════════════════════

    def match_one_voucher(self, record: dict, sheets: dict) -> dict:
        """对单条台账记录执行4级递进匹配

        Returns: dict with 匹配级别/置信度/BIP信息, or None if unmatched
        """
        book_short = record.get("账簿简称", "")
        book_full = self.BOOK_SHORT_TO_FULL.get(book_short, "")
        period = record.get("期间", "")
        ledger_voucher_no = f"记-{record['会计凭证号']}"
        ledger_amount = record.get("付款金额", 0)

        if not book_full or book_full not in sheets:
            return {"匹配级别": "UNMATCHED", "原因": f"账簿'{book_full}'不在BIP导出中"}

        df = sheets[book_full]

        # 同期间行 (减少搜索范围)
        period_rows = df[df["期间"] == period] if period else df

        # 构建匹配上下文，供各子方法使用
        ctx = {
            "book_short": book_short,
            "book_full": book_full,
            "period": period,
            "ledger_voucher_no": ledger_voucher_no,
            "ledger_amount": ledger_amount,
            "df": df,
            "period_rows": period_rows,
        }

        # 逐级递进匹配
        for level_fn in (self._match_L1, self._match_L2, self._match_L3,
                         self._match_L4, self._match_L4b):
            result = level_fn(record, ctx)
            if result is not None:
                return result

        return {
            "匹配级别": "UNMATCHED",
            "原因": f"4级匹配均未命中 (账簿={book_short}, 期间={period}, 凭证号={ledger_voucher_no}, 金额={ledger_amount})",
        }

    def _match_L1(self, record: dict, ctx: dict) -> dict | None:
        """Level 1: 凭证号 + 金额 双重验证

        先在同期间行中搜索，未命中则跨期间搜索全表（兼容 BIP 导出期间与台账不一致的情况）。
        """
        period_rows = ctx["period_rows"]
        df = ctx["df"]
        ledger_voucher_no = ctx["ledger_voucher_no"]
        ledger_amount = ctx["ledger_amount"]
        book_full = ctx["book_full"]
        book_short = ctx["book_short"]
        period = ctx["period"]

        # 先在同期间行中搜索
        candidates_l1 = period_rows[period_rows["凭证号"] == ledger_voucher_no]
        # 同期间未命中 → 跨期间搜索全表
        if candidates_l1.empty:
            candidates_l1 = df[df["凭证号"] == ledger_voucher_no]

        for _, row in candidates_l1.iterrows():
            bip_amt = self.bip_row_amount(row)
            if self.amount_match(bip_amt, ledger_amount):
                bip_period = str(row.get("期间", period))
                return {
                    "匹配级别": "L1_凭证号+金额",
                    "置信度": "高",
                    "BIP凭证号": ledger_voucher_no,
                    "BIP凭证号_修正": None,
                    "BIP期间": bip_period,
                    "BIP凭证日期": str(row.get("凭证日期", "")),
                    "BIP账簿": book_full,
                    "BIP账簿简称": book_short,
                    "BIP借方金额": self.parse_amount(row.get("借方金额", 0)),
                    "BIP贷方金额": self.parse_amount(row.get("贷方金额", 0)),
                    "BIP分录摘要": str(row.get("分录摘要", "")),
                    "BIP凭证摘要": str(row.get("凭证摘要", "")),
                    "金额匹配": True,
                }
        return None

    def _match_L2(self, record: dict, ctx: dict) -> dict | None:
        """Level 2: 精确金额匹配 (凭证号可能错误)

        先在同期间行中搜索，未命中则跨期间搜索全表。
        """
        period_rows = ctx["period_rows"]
        df = ctx["df"]
        ledger_voucher_no = ctx["ledger_voucher_no"]
        ledger_amount = ctx["ledger_amount"]
        book_full = ctx["book_full"]
        book_short = ctx["book_short"]
        period = ctx["period"]

        amount_hits = []
        # 先在同期间搜索
        search_rows = period_rows
        for _, row in search_rows.iterrows():
            bip_amt = self.bip_row_amount(row)
            if self.amount_match(bip_amt, ledger_amount):
                amount_hits.append(row)
        # 同期间未命中 → 跨期间搜索全表
        if not amount_hits:
            search_rows = df
            for _, row in search_rows.iterrows():
                bip_amt = self.bip_row_amount(row)
                if self.amount_match(bip_amt, ledger_amount):
                    amount_hits.append(row)

        if len(amount_hits) == 1:
            row = amount_hits[0]
            bip_vno = str(row.get("凭证号", ""))
            return {
                "匹配级别": "L2_金额修正",
                "置信度": "中",
                "BIP凭证号": bip_vno,
                "BIP凭证号_修正": bip_vno if bip_vno != ledger_voucher_no else None,
                "BIP期间": period,
                "BIP凭证日期": str(row.get("凭证日期", "")),
                "BIP账簿": book_full,
                "BIP账簿简称": book_short,
                "BIP借方金额": self.parse_amount(row.get("借方金额", 0)),
                "BIP贷方金额": self.parse_amount(row.get("贷方金额", 0)),
                "BIP分录摘要": str(row.get("分录摘要", "")),
                "BIP凭证摘要": str(row.get("凭证摘要", "")),
                "金额匹配": True,
            }

        # 将 amount_hits 存入 ctx 供 L3 使用
        ctx["_amount_hits"] = amount_hits
        return None

    def _match_L3(self, record: dict, ctx: dict) -> dict | None:
        """Level 3: 金额+摘要消歧 (同金额多条)"""
        amount_hits = ctx.get("_amount_hits", [])
        if len(amount_hits) <= 1:
            # 没有歧义需要消解，重新搜索
            period_rows = ctx["period_rows"]
            ledger_amount = ctx["ledger_amount"]
            amount_hits = []
            for _, row in period_rows.iterrows():
                bip_amt = self.bip_row_amount(row)
                if self.amount_match(bip_amt, ledger_amount):
                    amount_hits.append(row)

        if len(amount_hits) > 1:
            scored = []
            for row in amount_hits:
                bip_summary = str(row.get("分录摘要", ""))
                bip_vsummary = str(row.get("凭证摘要", ""))
                score = self._summary_similarity(
                    bip_summary, record.get("收款人", ""),
                    record.get("业务来源", ""), bip_vsummary
                )
                scored.append((score, row))

            scored.sort(key=lambda x: x[0], reverse=True)
            best_score, best_row = scored[0]

            if best_score >= 50:
                ledger_voucher_no = ctx["ledger_voucher_no"]
                book_full = ctx["book_full"]
                book_short = ctx["book_short"]
                period = ctx["period"]
                bip_vno = str(best_row.get("凭证号", ""))
                return {
                    "匹配级别": "L3_摘要消歧",
                    "置信度": "中",
                    "BIP凭证号": bip_vno,
                    "BIP凭证号_修正": bip_vno if bip_vno != ledger_voucher_no else None,
                    "BIP期间": period,
                    "BIP凭证日期": str(best_row.get("凭证日期", "")),
                    "BIP账簿": book_full,
                    "BIP账簿简称": book_short,
                    "BIP借方金额": self.parse_amount(best_row.get("借方金额", 0)),
                    "BIP贷方金额": self.parse_amount(best_row.get("贷方金额", 0)),
                    "BIP分录摘要": str(best_row.get("分录摘要", "")),
                    "BIP凭证摘要": str(best_row.get("凭证摘要", "")),
                    "金额匹配": True,
                    "消歧得分": best_score,
                    "候选数": len(amount_hits),
                }

        return None

    def _match_L4(self, record: dict, ctx: dict) -> dict | None:
        """Level 4: 拆单/计提+付款配对

        场景: 台账一笔¥X，BIP中有"计提"¥Y + "付款"¥Z，且 Y≈Z≈X 或 Y+Z=X
        或者: BIP中有同摘要关键词的两笔，金额接近台账金额

        策略改进: 不再仅依赖收款人名，而是用两种搜索路径:
          4c) 台账凭证号对应的BIP行 + 另一笔行 金额之和=台账 (计提+付款)
          4a) 收款人名在摘要中 (精确关联)
          4b) 任意两笔金额之和=台账金额 (金额驱动配对)
        """
        period_rows = ctx["period_rows"]
        ledger_voucher_no = ctx["ledger_voucher_no"]
        ledger_amount = ctx["ledger_amount"]
        book_full = ctx["book_full"]
        book_short = ctx["book_short"]
        period = ctx["period"]
        payee = self._normalize_payee(record.get("收款人", ""))

        # 4c: 先尝试台账凭证号行 + 同期间其他行 的组合
        # 这处理最常见场景: 记-XX是"计提"，记-YY是"付款"，台账记的是付款
        original_voucher_rows = period_rows[period_rows["凭证号"] == ledger_voucher_no]
        if len(original_voucher_rows) > 0:
            orig_row = original_voucher_rows.iloc[0]
            orig_amt = self.bip_row_amount(orig_row)
            orig_summary = str(orig_row.get("分录摘要", ""))
            # 找另一行: orig + other = ledger_amount
            for _, other_row in period_rows.iterrows():
                other_vno = str(other_row.get("凭证号", ""))
                if other_vno == ledger_voucher_no:
                    continue
                other_amt = self.bip_row_amount(other_row)
                other_summary = str(other_row.get("分录摘要", ""))
                # 金额之和匹配
                if self.amount_match(orig_amt + other_amt, ledger_amount):
                    # 优先: 另一笔摘要含收款人名
                    confidence = "中" if (payee and payee in other_summary) else "低"
                    return {
                        "匹配级别": "L4_计提付款配对",
                        "置信度": confidence,
                        "BIP凭证号": other_vno,
                        "BIP凭证号_配对": ledger_voucher_no,
                        "BIP凭证号_修正": other_vno,
                        "BIP期间": period,
                        "BIP凭证日期": str(other_row.get("凭证日期", "")),
                        "BIP账簿": book_full,
                        "BIP账簿简称": book_short,
                        "BIP借方金额": self.parse_amount(other_row.get("借方金额", 0)),
                        "BIP贷方金额": self.parse_amount(other_row.get("贷方金额", 0)),
                        "BIP配对金额": orig_amt,
                        "BIP分录摘要": other_summary,
                        "BIP配对摘要": orig_summary,
                        "BIP凭证摘要": str(other_row.get("凭证摘要", "")),
                        "金额匹配": self.amount_match(other_amt, ledger_amount),
                        "配对说明": (
                            f"台账凭证{ledger_voucher_no}¥{orig_amt:,.2f}"
                            f" + {other_vno}¥{other_amt:,.2f}"
                            f" = ¥{orig_amt+other_amt:,.2f} ≈ 台账¥{ledger_amount:,.2f}"
                        ),
                    }

        # 4a/4b: 收款人名匹配 或 金额配对
        if payee and len(payee) >= 2:
            # 找同期间、摘要含收款人名的行
            payee_rows = []
            for _, row in period_rows.iterrows():
                bip_summary = str(row.get("分录摘要", ""))
                if payee in bip_summary:
                    payee_rows.append(row)

            if len(payee_rows) >= 2:
                # 尝试两两组合，看金额之和是否匹配台账金额
                for r1, r2 in combinations(payee_rows, 2):
                    amt1 = self.bip_row_amount(r1)
                    amt2 = self.bip_row_amount(r2)
                    # 情况A: 两笔之和 = 台账金额
                    if self.amount_match(amt1 + amt2, ledger_amount):
                        return {
                            "匹配级别": "L4_拆单配对",
                            "置信度": "低",
                            "BIP凭证号": str(r1.get("凭证号", "")),
                            "BIP凭证号_配对": str(r2.get("凭证号", "")),
                            "BIP凭证号_修正": str(r1.get("凭证号", "")),
                            "BIP期间": period,
                            "BIP凭证日期": str(r1.get("凭证日期", "")),
                            "BIP账簿": book_full,
                            "BIP账簿简称": book_short,
                            "BIP借方金额": self.parse_amount(r1.get("借方金额", 0)),
                            "BIP贷方金额": self.parse_amount(r1.get("贷方金额", 0)),
                            "BIP配对金额": amt2,
                            "BIP分录摘要": str(r1.get("分录摘要", "")),
                            "BIP配对摘要": str(r2.get("分录摘要", "")),
                            "BIP凭证摘要": str(r1.get("凭证摘要", "")),
                            "金额匹配": False,
                            "配对说明": f"两笔合计¥{amt1+amt2:.2f}=台账¥{ledger_amount:.2f}",
                        }
                    # 情况B: 其中一笔金额≈台账金额 (可能是"付款"行，另一笔是"计提")
                    if self.amount_match(amt1, ledger_amount) or self.amount_match(amt2, ledger_amount):
                        primary = r1 if self.amount_match(amt1, ledger_amount) else r2
                        secondary = r2 if primary is r1 else r1
                        return {
                            "匹配级别": "L4_计提付款配对",
                            "置信度": "低",
                            "BIP凭证号": str(primary.get("凭证号", "")),
                            "BIP凭证号_配对": str(secondary.get("凭证号", "")),
                            "BIP凭证号_修正": str(primary.get("凭证号", "")),
                            "BIP期间": period,
                            "BIP凭证日期": str(primary.get("凭证日期", "")),
                            "BIP账簿": book_full,
                            "BIP账簿简称": book_short,
                            "BIP借方金额": self.parse_amount(primary.get("借方金额", 0)),
                            "BIP贷方金额": self.parse_amount(primary.get("贷方金额", 0)),
                            "BIP配对金额": self.bip_row_amount(secondary),
                            "BIP分录摘要": str(primary.get("分录摘要", "")),
                            "BIP配对摘要": str(secondary.get("分录摘要", "")),
                            "BIP凭证摘要": str(primary.get("凭证摘要", "")),
                            "金额匹配": True,
                            "配对说明": f"主笔¥{self.bip_row_amount(primary):,.2f}=台账, 配对笔¥{self.bip_row_amount(secondary):,.2f}",
                        }

        # 4b: 金额驱动配对 — 不依赖收款人名，纯金额两两组合
        # 只在台账金额 > 1000 时执行 (避免小额误配)
        if ledger_amount > 1000:
            amount_rows = []
            for _, row in period_rows.iterrows():
                bip_amt = self.bip_row_amount(row)
                if bip_amt > 100:  # 跳过金额太小的行
                    amount_rows.append((row, bip_amt))
            # 两两组合
            for i in range(len(amount_rows)):
                for j in range(i + 1, len(amount_rows)):
                    r1, a1 = amount_rows[i]
                    r2, a2 = amount_rows[j]
                    if self.amount_match(a1 + a2, ledger_amount):
                        # 至少一笔摘要含业务来源关键词才可信
                        s1 = str(r1.get("分录摘要", ""))
                        s2 = str(r2.get("分录摘要", ""))
                        combined_summary = f"{s1} {s2}"
                        has_keyword = any(
                            kw in combined_summary
                            for kws in self.SUMMARY_KEYWORDS.values()
                            for kw in kws
                        )
                        if not has_keyword:
                            continue
                        return {
                            "匹配级别": "L4_金额配对",
                            "置信度": "低",
                            "BIP凭证号": str(r1.get("凭证号", "")),
                            "BIP凭证号_配对": str(r2.get("凭证号", "")),
                            "BIP凭证号_修正": str(r1.get("凭证号", "")),
                            "BIP期间": period,
                            "BIP凭证日期": str(r1.get("凭证日期", "")),
                            "BIP账簿": book_full,
                            "BIP账簿简称": book_short,
                            "BIP借方金额": self.parse_amount(r1.get("借方金额", 0)),
                            "BIP贷方金额": self.parse_amount(r1.get("贷方金额", 0)),
                            "BIP配对金额": a2,
                            "BIP分录摘要": s1,
                            "BIP配对摘要": s2,
                            "BIP凭证摘要": str(r1.get("凭证摘要", "")),
                            "金额匹配": self.amount_match(a1, ledger_amount) or self.amount_match(a2, ledger_amount),
                            "配对说明": f"{r1.get('凭证号','')}¥{a1:,.2f}+{r2.get('凭证号','')}¥{a2:,.2f}=¥{a1+a2:,.2f}≈台账¥{ledger_amount:,.2f}",
                        }

        return None

    def _match_L4b(self, record: dict, ctx: dict) -> dict | None:
        """Level 4b: 跨期间搜索 (台账入账日期跨月时)"""
        df = ctx["df"]
        period = ctx["period"]
        ledger_voucher_no = ctx["ledger_voucher_no"]
        ledger_amount = ctx["ledger_amount"]
        book_full = ctx["book_full"]
        book_short = ctx["book_short"]

        # 如果同账簿其他期间有凭证号+金额都匹配的
        other_period_rows = df[df["期间"] != period] if period else pd.DataFrame()
        if len(other_period_rows) > 0:
            candidates = other_period_rows[
                (other_period_rows["凭证号"] == ledger_voucher_no)
            ]
            for _, row in candidates.iterrows():
                bip_amt = self.bip_row_amount(row)
                if self.amount_match(bip_amt, ledger_amount):
                    actual_period = str(row.get("期间", ""))
                    return {
                        "匹配级别": "L4b_跨期间匹配",
                        "置信度": "中",
                        "BIP凭证号": ledger_voucher_no,
                        "BIP凭证号_修正": None,
                        "BIP期间": actual_period,
                        "BIP凭证日期": str(row.get("凭证日期", "")),
                        "BIP账簿": book_full,
                        "BIP账簿简称": book_short,
                        "BIP借方金额": self.parse_amount(row.get("借方金额", 0)),
                        "BIP贷方金额": self.parse_amount(row.get("贷方金额", 0)),
                        "BIP分录摘要": str(row.get("分录摘要", "")),
                        "BIP凭证摘要": str(row.get("凭证摘要", "")),
                        "金额匹配": True,
                    }

        return None

    # ════════════════════════════════════════════════════════════════════
    #  批量匹配与对比
    # ════════════════════════════════════════════════════════════════════

    def match_all(self, records: list[dict], sheets: dict,
                  test_one: bool = False, book_filter: str = None) -> dict:
        """全量匹配"""
        matched = []
        partial = []
        unmatched = []

        # 按账簿分组
        by_book = {}
        for r in records:
            bs = r.get("账簿简称", "")
            if bs not in by_book:
                by_book[bs] = []
            by_book[bs].append(r)

        for book_short, book_records in sorted(by_book.items()):
            if book_filter and book_short != book_filter:
                continue
            limit = 1 if test_one else len(book_records)
            count = 0

            for record in book_records[:limit]:
                result = self.match_one_voucher(record, sheets)
                level = result.get("匹配级别", "UNMATCHED")

                # 合并台账记录信息
                entry = {
                    "单据编号": record["单据编号"],
                    "收款人": record["收款人"],
                    "付款金额": record["付款金额"],
                    "入账日期": record["入账日期"],
                    "业务来源": record["业务来源"],
                    "公司代码": record["公司代码"],
                    "会计凭证号_台账": record["会计凭证号"],
                    "期间": record.get("期间", ""),
                    "账簿简称": record.get("账簿简称", ""),
                    "项目名称": record.get("项目名称", ""),
                    **result,
                }

                # 摘要分类
                summary = result.get("BIP分录摘要", "") + result.get("BIP凭证摘要", "")
                entry["摘要分类"] = self.classify_summary(summary)

                if level == "UNMATCHED":
                    unmatched.append(entry)
                elif level.startswith("L4"):
                    partial.append(entry)
                else:
                    matched.append(entry)

                count += 1
                # 打印每条结果
                status_icon = {"L1_凭证号+金额": "✅", "L2_金额修正": "🔧",
                               "L3_摘要消歧": "🔎", "L4_拆单配对": "📦",
                               "L4_计提付款配对": "📦", "L4_金额配对": "📦",
                               "L4b_跨期间匹配": "🔄",
                               "UNMATCHED": "❌"}.get(level, "?")
                bip_vno = result.get("BIP凭证号", "")
                bip_amt = result.get("BIP借方金额", 0)
                print(f"  {status_icon} {record['单据编号']} | {book_short}/{record['期间']}/{record['会计凭证号']} "
                      f"→ {bip_vno} | 台账¥{record['付款金额']:,.2f} BIP¥{bip_amt:,.2f} | {level} | {entry['摘要分类']}")

            log_console(f"  [{book_short}] 处理 {count} 条", _LOG_OP)

        # 统计
        stats = {
            "total": len(matched) + len(partial) + len(unmatched),
            "L1_exact": sum(1 for m in matched if m["匹配级别"] == "L1_凭证号+金额"),
            "L2_amount_fix": sum(1 for m in matched if m["匹配级别"] == "L2_金额修正"),
            "L3_summary_disambig": sum(1 for m in matched if m["匹配级别"] == "L3_摘要消歧"),
            "L4_partial": len(partial),
            "L4b_cross_period": sum(1 for m in matched if m["匹配级别"] == "L4b_跨期间匹配"),
            "unmatched": len(unmatched),
        }
        stats["matched_total"] = len(matched)

        # 摘要分类统计
        cat_stats = {}
        for m in matched + partial:
            cat = m.get("摘要分类", "其他")
            cat_stats[cat] = cat_stats.get(cat, 0) + 1
        stats["by_category"] = cat_stats

        return {
            "matched": matched,
            "partial_match": partial,
            "unmatched": unmatched,
            "stats": stats,
            "match_time": datetime.now().isoformat(),
        }

    def diff_with_old_match(self, new_result: dict) -> dict:
        """与旧match.json对比差异"""
        if not self.old_match_file.exists():
            print("  旧match.json不存在，跳过对比")
            return

        with open(self.old_match_file, "r", encoding="utf-8") as f:
            old_data = json.load(f)
        old_matched = old_data.get("matched", [])

        old_by_doc = {m["单据编号"]: m for m in old_matched}
        new_by_doc = {m["单据编号"]: m for m in new_result["matched"] + new_result["partial_match"]}

        changes = []
        for doc_no, new_m in new_by_doc.items():
            old_m = old_by_doc.get(doc_no)
            if not old_m:
                changes.append({"单据编号": doc_no, "类型": "新增", "新凭证号": new_m.get("BIP凭证号", "")})
                continue
            old_vno = old_m.get("BIP凭证号", "")
            new_vno = new_m.get("BIP凭证号", "")
            if old_vno != new_vno:
                changes.append({
                    "单据编号": doc_no,
                    "类型": "凭证号变更",
                    "旧凭证号": old_vno,
                    "新凭证号": new_vno,
                    "匹配级别": new_m.get("匹配级别", ""),
                    "台账金额": new_m.get("付款金额", 0),
                    "BIP金额": new_m.get("BIP借方金额", 0),
                })

        print(f"\n{'='*70}")
        print("  与旧match.json对比")
        print(f"{'='*70}")
        print(f"  旧匹配数: {len(old_matched)}")
        print(f"  新匹配数: {len(new_by_doc)}")
        print(f"  凭证号变更: {len([c for c in changes if c['类型'] == '凭证号变更'])}")
        print(f"  新增: {len([c for c in changes if c['类型'] == '新增'])}")

        if changes:
            print("\n  变更明细:")
            for c in changes[:30]:
                if c["类型"] == "凭证号变更":
                    print(f"    {c['单据编号']} | {c['旧凭证号']} → {c['新凭证号']} "
                          f"| {c['匹配级别']} | 台账¥{c['台账金额']:,.2f} BIP¥{c['BIP金额']:,.2f}")
                else:
                    print(f"    {c['单据编号']} | {c['类型']} | {c.get('新凭证号','')}")

        return changes

    # ════════════════════════════════════════════════════════════════════
    #  主函数
    # ════════════════════════════════════════════════════════════════════

    def main(self) -> None:
        test_one = "--test-one" in sys.argv
        book_filter = None
        do_diff = "--diff" in sys.argv
        for i, arg in enumerate(sys.argv):
            if arg == "--book" and i + 1 < len(sys.argv):
                book_filter = sys.argv[i + 1]

        print("=" * 70)
        print("  BIP凭证匹配引擎 V2 — 4级递进匹配 + 摘要分类")
        print("=" * 70)

        print("\n📂 读取台账...")
        records = self.read_ledger_records()

        print("\n📂 读取BIP导出...")
        sheets = self.read_bip_export()

        print(f"\n🔍 开始匹配 (test_one={test_one}, book_filter={book_filter})...\n")
        result = self.match_all(records, sheets, test_one=test_one, book_filter=book_filter)

        # 保存（原子写入：先写临时文件再替换，防中途崩溃留下半截 JSON
        # 导致下游 build_bip_index 等读取崩溃）
        self.output_dir.mkdir(exist_ok=True)
        tmp_match = self.new_match_file.with_name(self.new_match_file.name + ".tmp")
        with Path(tmp_match).open("w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        os.replace(str(tmp_match), str(self.new_match_file))
        print(f"\n💾 已保存: {self.new_match_file}")

        # 汇总
        s = result["stats"]
        print(f"\n{'='*70}")
        log_console("  匹配结果汇总", _LOG_OP)
        print(f"{'='*70}")
        log_console(f"  总记录数:   {s['total']}", _LOG_OP)
        log_console(f"  ✅ L1 凭证号+金额:  {s['L1_exact']}", _LOG_OP)
        log_console(f"  🔧 L2 金额修正:    {s['L2_amount_fix']}", _LOG_OP)
        log_console(f"  🔎 L3 摘要消歧:    {s['L3_summary_disambig']}", _LOG_OP)
        log_console(f"  📦 L4 拆单配对:    {s['L4_partial']}", _LOG_OP)
        log_console(f"  🔄 L4b 跨期间:     {s['L4b_cross_period']}", _LOG_OP)
        log_console(f"  ❌ 未匹配:         {s['unmatched']}", _LOG_OP)
        print("\n  摘要分类分布:")
        for cat, cnt in sorted(s.get("by_category", {}).items(), key=lambda x: -x[1]):
            print(f"    {cat}: {cnt}")

        if do_diff:
            self.diff_with_old_match(result)

        print(f"\n{'='*70}")
        print("  匹配完成!")
        print(f"{'='*70}")


# ── 模块级便捷函数 (保持向后兼容) ──
# run_platform.py 通过 importlib.import_module("bip_match_v2") + getattr(mod, "main") 调用
# 保留模块级 main() 以确保兼容

def main():
    """模块级入口 — 委托给 BipMatchEngine"""
    engine = BipMatchEngine()
    engine.main()


if __name__ == "__main__":
    main()
