#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
ABC三系统联动合并脚本

以 paymentAccount/ 台账为引导，逐条合并每条记录在三个系统中的文件：
  A. FSSC附件/审批（records/ 或 pdf_exports_filtered/）
  B. BIP凭证（bip_voucher_split/）
  C. 银行回单（BankReceiptMatch/verified/）

6级页面排序：凭证 → 银行回单 → 付款单(报销单审批表) → 发票 → 其他附件 → 审批流程

输出：
  output/合并PDF_{YYYYMMDD}/{项目}_{业务来源}_{收款人}_{金额}元_{单据编号}.pdf
  output/合并PDF_{YYYYMMDD}/台账_合并校验_{YYYYMMDD}.xlsx
"""

import json
import os
import re
import sys
import hashlib
from collections import defaultdict
import tempfile
from datetime import datetime
from pathlib import Path

import fitz  # PyMuPDF
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

# 复用平台共享内核（utils/*），取代下方内联副本，避免重复实现漂移
from utils.ledger_utils import to_float, load_ledger_records
from utils.pdf_utils import merge_pdfs as merge_files_to_pdf

import config

# ── 文件分类关键词（纯数据常量，无配置依赖，保留模块级） ──
INVOICE_KEYWORDS = [
    "发票", "增值税", "完税", "税收", "票据", "invoice",
    "电子发票", "销项", "进项", "纳税", "开票", "查验", "报销凭证",
    "税务", "税额", "冲红",
]

APPROVAL_KEYWORDS = [
    "审批历史", "申请单审批",
    "立项流程", "打印式合同", "合同审批",
]

PAYMENT_KEYWORDS = [
    "报销单审批表",
]

# 合同/协议/招标/清单 等业务附件关键词（不应被 SKIP）
ATTACHMENT_KEYWORDS = [
    "合同", "协议", "订单", "清单", "结算单",
    "签到表", "服务费", "刷卡", "明细",
    "请求", "申请", "退款", "方案",
    "凭证", "汇款", "收款", "截图",
    "身份证", "银行卡", "信息",
]

# 图片扩展名
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff"}
PDF_IMG_EXTS = {".pdf"} | IMAGE_EXTS

# 6级排序（审批页紧随付款单，保证审批日志不与其他附件隔离）
CATEGORY_ORDER = ["VOUCHER", "RECEIPT", "PAYMENT", "APPROVAL", "INVOICE", "ATTACHMENT"]

# 付款单标题关键词（出现在页面首行时判定为付款单主体页）
PAYMENT_TITLE_KEYWORDS = [
    "付款单", "合同付款单", "合同分摊付款单",
    "报销单", "业务招待报销单", "差旅报销单",
    "费用报销单",
]

# 审批流程关键词（出现在页面时判定为审批流程页）
APPROVAL_PAGE_KEYWORDS = [
    "审批人", "审批结果", "审批时间", "审批完成",
    "财务共享", "批准", "已通过", "初核",
]


class ABCMerger:
    """ABC三系统联动合并器。

    将台账记录在三个系统（FSSC附件、BIP凭证、银行回单）中的文件
    按统一排序规则合并为单个PDF，并生成校验台账。

    Attributes:
        output_dir: 输出根目录（对应 config.OUTPUT_DIR）
        payment_account_dir: 台账目录（对应 config.PAYMENT_ACCOUNT_DIR）
        bip_split_dir: BIP凭证拆分目录
        bip_pdf_dir: BIP凭证PDF目录
        receipt_verified_dir: 银行回单已验证目录
        receipt_matched_dir: 银行回单已匹配目录
        records_dir: FSSC附件records目录
        filtered_dir: pdf_exports_filtered目录
        exports_v5_dir: pdf_exports_v5目录
        bip_match_json: BIP匹配结果JSON路径
        receipt_match_json: 回单匹配结果JSON路径
    """

    def __init__(
        self,
        output_dir: Path | None = None,
        payment_account_dir: Path | None = None,
        bip_split_dir: Path | None = None,
        bip_pdf_dir: Path | None = None,
        receipt_verified_dir: Path | None = None,
        receipt_matched_dir: Path | None = None,
        records_dir: Path | None = None,
        filtered_dir: Path | None = None,
        exports_v5_dir: Path | None = None,
        bip_match_json: Path | None = None,
        receipt_match_json: Path | None = None,
    ) -> None:
        # 路径配置：优先使用传入参数，否则从 config 模块读取默认值
        _output_dir = output_dir or config.OUTPUT_DIR
        self.output_dir: Path = _output_dir
        self.payment_account_dir: Path = payment_account_dir or config.PAYMENT_ACCOUNT_DIR
        self.bip_split_dir: Path = bip_split_dir or (_output_dir / "bip_voucher_split")
        self.bip_pdf_dir: Path = bip_pdf_dir or config.BIP_PDF_DIR
        self.receipt_verified_dir: Path = receipt_verified_dir or (_output_dir / "BankReceiptMatch" / "verified")
        self.receipt_matched_dir: Path = receipt_matched_dir or (_output_dir / "BankReceiptMatch" / "matched")
        self.records_dir: Path = records_dir or (_output_dir / "records")
        self.filtered_dir: Path = filtered_dir or (_output_dir / "pdf_exports_filtered")
        self.exports_v5_dir: Path = exports_v5_dir or (_output_dir / "pdf_exports_v5")
        self.bip_match_json: Path = bip_match_json or config.V2_MATCH_FILE
        self.receipt_match_json: Path = receipt_match_json or (_output_dir / "BankReceiptMatch" / "_匹配结果_最终.json")

    # ── 工具方法 ──

    @staticmethod
    def safe_filename(name: str, max_len: int = 30) -> str:
        """清理文件名中的非法字符，截断超长字符串。"""
        name = re.sub(r'[\\/:*?"<>|]', '_', name)
        if len(name) > max_len:
            name = name[:max_len]
        return name

    @staticmethod
    def classify_file(filename: str, doc_no: str) -> str:
        """分类文件，返回类别代码。

        返回: VOUCHER/RECEIPT/PAYMENT/INVOICE/ATTACHMENT/APPROVAL/OLD_MERGE/SKIP/VOUCHER_RECORDS
        """
        name = filename
        name_lower = name.lower()

        # 旧合并文件跳过
        if name.endswith("_合并.pdf"):
            return "OLD_MERGE"

        # 凭证（在records目录中放置的凭证文件）
        if name.startswith("凭证_"):
            return "VOUCHER_RECORDS"

        # 银行回单
        if "回单" in name and name.endswith(".pdf"):
            return "RECEIPT"
        if re.match(r"^201(15|34|35|40)CE", name) and name.endswith(".pdf"):
            return "RECEIPT"

        # 付款单（报销单审批表）——优先于审批流程判断
        if any(kw in name for kw in PAYMENT_KEYWORDS):
            return "PAYMENT"

        # 审批流程（print_ 前缀 + 申请单审批表 + 立项流程等）
        if name.startswith("print_"):
            return "APPROVAL"
        if any(kw in name for kw in APPROVAL_KEYWORDS):
            return "APPROVAL"

        # 发票
        if any(kw in name_lower for kw in [k.lower() for k in INVOICE_KEYWORDS]):
            return "INVOICE"

        # 收据归入发票类
        if "收据" in name:
            return "INVOICE"

        # 合同/协议/清单等业务附件（显式关键词兜底，避免被 SKIP）
        if any(kw in name for kw in ATTACHMENT_KEYWORDS):
            return "ATTACHMENT"

        # 剩余为其他附件
        ext = Path(name).suffix.lower()
        if ext in PDF_IMG_EXTS:
            return "ATTACHMENT"

        return "SKIP"

    # ── 台账读取 ──

    def load_ledger_records_from_dir(self) -> list[dict]:
        """读取 paymentAccount/ 下所有台账Excel，合并为统一记录列表。"""
        return load_ledger_records(self.payment_account_dir)

    # ── 匹配索引构建 ──

    def build_bip_match_index(self) -> dict:
        """构建 BIP 凭证匹配索引: {单据编号 → match_info}"""
        if not self.bip_match_json.exists():
            print(f"⚠️ BIP匹配结果不存在: {self.bip_match_json}")
            return {}

        with open(self.bip_match_json, "r", encoding="utf-8") as f:
            data = json.load(f)

        index = {}
        for item in data.get("matched", []) + data.get("partial_match", []):
            doc_no = item.get("单据编号", "")
            if doc_no:
                index[doc_no] = {
                    "book_short": item.get("账簿简称", ""),
                    "period": item.get("期间", ""),
                    "voucher_no": item.get("BIP凭证号", ""),
                    "voucher_no_fixed": item.get("BIP凭证号_修正"),
                    "ledger_voucher_no": item.get("会计凭证号_台账"),
                    "match_level": item.get("匹配级别", ""),
                    "amount_match": item.get("金额匹配", False),
                }

        for item in data.get("unmatched", []):
            doc_no = item.get("单据编号", "")
            if doc_no:
                # unmatched 记录的 reason 字段中包含台账凭证号，如 "凭证号=记-1"
                # 这些凭证PDF实际可能已存在于 bip_voucher_split/ 或 bip_voucher_pdfs/ 中
                reason = item.get("原因", "")
                voucher_no = ""
                vn_match = re.search(r"凭证号=记-(\d+)", reason)
                if vn_match:
                    voucher_no = f"记-{vn_match.group(1)}"
                # 也尝试从台账凭证号字段构建
                if not voucher_no:
                    lv = item.get("会计凭证号_台账")
                    if lv:
                        try:
                            lv_int = int(float(lv))
                            voucher_no = f"记-{lv_int}"
                        except (ValueError, TypeError):
                            pass

                index[doc_no] = {
                    "book_short": item.get("账簿简称", ""),
                    "period": item.get("期间", ""),
                    "voucher_no": voucher_no,
                    "voucher_no_fixed": None,
                    "ledger_voucher_no": item.get("会计凭证号_台账"),
                    "match_level": "UNMATCHED",
                    "amount_match": False,
                    "reason": reason,
                }

        return index

    def build_receipt_match_index(self) -> dict:
        """构建银行回单匹配索引: {单据编号 → receipt_info}"""
        if not self.receipt_match_json.exists():
            print(f"⚠️ 回单匹配结果不存在: {self.receipt_match_json}")
            return {}

        with open(self.receipt_match_json, "r", encoding="utf-8") as f:
            data = json.load(f)

        index = {}
        for item in data:
            doc_no = item.get("document_no", "")
            if doc_no:
                index[doc_no] = {
                    "payment_no": item.get("payment_no", ""),
                    "output_pdf": item.get("output_pdf", ""),
                    "match_status": item.get("match_status", ""),
                    "matched_amount": item.get("matched_amount", 0),
                    "match_score": item.get("match_score", 0),
                }

        return index

    # ── 文件收集 ──

    @staticmethod
    def _normalize_voucher_no(raw) -> str | None:
        """将各种凭证号形式归一化为 '记-XX' 格式。

        接受: 17, 17.0, '17', '记-17', '记17', '记 17', '记_17', '记账-17' 等。
        返回归一化后的字符串（如 '记-17'），无法解析时返回 None。
        """
        if raw is None:
            return None
        s = str(raw).strip()
        if not s:
            return None
        # 提取数字部分（兼容 '17.0' 这种 float 字符串）
        m = re.search(r'(\d+)', s)
        if not m:
            return None
        return f"记-{m.group(1)}"

    @staticmethod
    def _validate_records_voucher(filename: str, bip_match: dict) -> bool:
        """校验 records/ 中的 凭证_* 文件名是否与BIP匹配数据一致。

        文件名格式: 凭证_{账簿}_{期间}_{凭证号}.pdf
        校验：账簿简称一致 && 凭证号一致（期间允许跨月偏差）。

        注意：BIP split 已有凭证时不应调用此函数。
        """
        parts = filename.replace(".pdf", "").split("_")
        if len(parts) < 4:
            return False  # 格式不对：凭证_账簿_期间_凭证号

        rec_book = parts[1]
        rec_vn = parts[3]

        bip_book = bip_match.get("book_short", "")
        bip_vn = bip_match.get("voucher_no", "")

        if not bip_book or not bip_vn:
            # 无BIP匹配数据，信任 records 文件
            return True

        # 账簿校验
        if bip_book != rec_book:
            return False

        # 凭证号校验
        norm_bip = ABCMerger._normalize_voucher_no(bip_vn)
        norm_rec = ABCMerger._normalize_voucher_no(rec_vn)
        if norm_bip and norm_rec and norm_bip != norm_rec:
            return False

        return True

    def find_voucher_pdf(self, bip_match: dict) -> Path | None:
        """从 bip_voucher_split/ 或 bip_voucher_pdfs/ 查找凭证PDF。

        2026-07-17 阶段 3 DRY 收敛：委托给 utils.voucher_utils.find_voucher_pdf（统一实现）。
        行为保持一致：SPLIT目录优先、标准命名→旧格式→台账凭证号回退。
        """
        from utils.voucher_utils import find_voucher_pdf as _find_voucher_pdf
        return _find_voucher_pdf(bip_match, self.bip_split_dir, self.bip_pdf_dir)

    def find_receipt_pdfs(self, receipt_match: dict) -> list[Path]:
        """从 BankReceiptMatch/verified/ → matched/ 查找回单PDF（去重）。"""
        if not receipt_match:
            return []

        payment_no = receipt_match.get("payment_no", "")
        output_pdf = receipt_match.get("output_pdf", "")

        results = []
        seen = set()      # 文件名去重
        seen_content = set()  # 文件内容去重（按 size + 首字节）

        for search_dir in [self.receipt_verified_dir, self.receipt_matched_dir]:
            if not search_dir.exists():
                continue
            for f in search_dir.iterdir():
                if not f.is_file() or f.suffix.lower() != ".pdf":
                    continue
                if f.stat().st_size < 100:
                    continue
                matched = False
                if payment_no and f.name.startswith(payment_no):
                    matched = True
                elif output_pdf:
                    base = output_pdf.replace(".pdf", "")
                    if f.name.startswith(base):
                        matched = True
                if matched and f.name not in seen:
                    # 内容去重：同一付款号可能 matched/ 和 verified/ 各有一份相同文件
                    size = f.stat().st_size
                    try:
                        with open(f, "rb") as fh:
                            head = fh.read(256)
                    except Exception:
                        head = b""
                    key = (size, head)
                    if key in seen_content:
                        continue
                    seen_content.add(key)
                    results.append(f)
                    seen.add(f.name)

        return sorted(results)

    def find_records_dir(self, project_name: str, doc_no: str) -> Path | None:
        """查找 records/{项目}/其他/{单据编号}/ 目录。"""
        # 直接构造路径
        path = self.records_dir / project_name / "其他" / doc_no
        if path.exists() and path.is_dir():
            return path

        # 遍历所有项目目录查找
        if self.records_dir.exists():
            for proj_dir in self.records_dir.iterdir():
                if not proj_dir.is_dir():
                    continue
                for sub_dir in proj_dir.iterdir():
                    if not sub_dir.is_dir():
                        continue
                    doc_dir = sub_dir / doc_no
                    if doc_dir.exists() and doc_dir.is_dir():
                        return doc_dir

        return None

    def find_filtered_pdf(self, doc_no: str) -> Path | None:
        """从 pdf_exports_filtered/ 查找合并PDF作为备选。"""
        if not self.filtered_dir.exists():
            return None

        for f in self.filtered_dir.rglob(f"{doc_no}*"):
            if f.is_file() and f.suffix.lower() == ".pdf" and f.stat().st_size > 1000:
                return f

        return None

    def find_v5_dir(self, doc_no: str) -> Path | None:
        """从 pdf_exports_v5/ 查找单据编号对应的记录目录。"""
        if not self.exports_v5_dir.exists():
            return None

        for sub in self.exports_v5_dir.iterdir():
            if not sub.is_dir():
                continue
            for d in sub.iterdir():
                if d.is_dir() and d.name.startswith(doc_no):
                    return d

        return None

    # ── print_ 文件拆分 ──

    @staticmethod
    def _page_text(doc: fitz.Document, page_index: int) -> str:
        """安全提取页面文本。"""
        try:
            return doc[page_index].get_text() or ""
        except Exception:
            return ""

    @staticmethod
    def _is_payment_page(text: str) -> bool:
        """判断页面是否为付款单主体页（首行含付款单/报销单标题）。"""
        if not text:
            return False
        first_line = text.split("\n")[0].strip()
        return any(kw in first_line for kw in PAYMENT_TITLE_KEYWORDS)

    @staticmethod
    def _is_approval_page(text: str) -> bool:
        """判断页面是否为审批流程页。"""
        if not text:
            return False
        if any(kw in text for kw in APPROVAL_PAGE_KEYWORDS):
            return True
        if "提交" in text and "审批" in text:
            return True
        return False

    @staticmethod
    def _is_mixed_page(text: str) -> bool:
        """判断页面是否同时包含付款单主体和审批信息（混合页）。"""
        if not text:
            return False
        has_payment = any(kw in text for kw in PAYMENT_TITLE_KEYWORDS)
        has_approval = any(kw in text for kw in APPROVAL_PAGE_KEYWORDS)
        if "提交" in text and "审批" in text:
            has_approval = True
        return has_payment and has_approval

    @staticmethod
    def _is_pure_payment_page(text: str) -> bool:
        """判断页面是否为纯付款单主体页（含付款单标题，但不含审批相关信息）。"""
        if not text:
            return False
        first_line = text.split("\n")[0].strip()
        has_payment_title = any(kw in first_line for kw in PAYMENT_TITLE_KEYWORDS)
        if not has_payment_title:
            return False
        # 必须不含审批关键词
        has_approval = any(kw in text for kw in APPROVAL_PAGE_KEYWORDS)
        if "提交" in text and "审批" in text:
            has_approval = True
        return not has_approval

    @staticmethod
    def split_print_pdf(print_pdf: Path) -> tuple[Path | None, Path | None]:
        """将 print_{doc_no}.pdf 拆分为付款单主体PDF和审批流程PDF。

        简单可靠规则：
          - P1（首页）→ PAYMENT（付款单主体）
          - P2+（后续页）→ APPROVAL（审批日志/审批流程）
          - 单页文件 → P1既是PAYMENT也是APPROVAL（返回 payment_pdf=临时P1, approval_pdf=原始文件）

        返回 (payment_pdf, approval_pdf)，任一为空则对应位置为 None。
        """
        try:
            doc = fitz.open(str(print_pdf))
        except Exception as e:
            print(f"  ⚠️ 无法打开 print_ 文件 {print_pdf.name}: {e}")
            return None, None

        if doc.page_count == 0:
            doc.close()
            return None, None

        pc = doc.page_count
        doc.close()

        stem = print_pdf.stem
        tmp_dir = Path(tempfile.gettempdir()) / "merge_abc_split"
        tmp_dir.mkdir(parents=True, exist_ok=True)

        # P1 → PAYMENT
        payment_pdf = tmp_dir / f"{stem}_payment.pdf"
        try:
            out = fitz.open()
            src = fitz.open(str(print_pdf))
            out.insert_pdf(src, from_page=0, to_page=0)
            out.save(str(payment_pdf))
            out.close()
            src.close()
        except Exception as e:
            print(f"  ⚠️ 拆分付款单失败 {print_pdf.name}: {e}")
            payment_pdf = None

        # P2+ → APPROVAL（单页时用原始文件作为APPROVAL）
        if pc > 1:
            approval_pdf = tmp_dir / f"{stem}_approval.pdf"
            try:
                out = fitz.open()
                src = fitz.open(str(print_pdf))
                for idx in range(1, pc):
                    out.insert_pdf(src, from_page=idx, to_page=idx)
                out.save(str(approval_pdf))
                out.close()
                src.close()
            except Exception as e:
                print(f"  ⚠️ 拆分审批流程失败 {print_pdf.name}: {e}")
                approval_pdf = None
        else:
            # 单页：原始文件整体也作为APPROVAL（P1同时是付款单和审批记录）
            approval_pdf = print_pdf

        return payment_pdf, approval_pdf

    def collect_record_files(self, record: dict, bip_index: dict, receipt_index: dict) -> dict:
        """为单条台账记录收集6类文件。

        搜索优先级：
        - 凭证: bip_voucher_split/ → bip_voucher_pdfs/ → records/凭证_前缀
        - 回单: BankReceiptMatch/verified/ → matched/
        - 付款单/发票/其他附件/审批流程:
          主目录1: pdf_exports_v5/{业务来源}/{doc_no}_*/  (有分类文件)
          主目录2: records/{项目}/其他/{doc_no}/
          备选: pdf_exports_filtered/{doc_no}_*_合并.pdf (整体作附件)
        """
        doc_no = str(record.get("单据编号", "")).strip()
        project_name = str(record.get("项目名称", "")).strip()

        result = {cat: [] for cat in CATEGORY_ORDER}

        # 1. 凭证 (B系统)
        bip_match = bip_index.get(doc_no, {})
        voucher_pdf = self.find_voucher_pdf(bip_match)
        if voucher_pdf:
            result["VOUCHER"].append(voucher_pdf)

        # 2. 银行回单 (C系统)
        receipt_match = receipt_index.get(doc_no, {})
        receipt_pdfs = self.find_receipt_pdfs(receipt_match)
        result["RECEIPT"].extend(receipt_pdfs)

        # 3-6. 从 pdf_exports_v5/ 和 records/ 收集
        # 优先从 v5 目录获取分类文件（递归遍历子目录 attachment/ contract/）
        v5_dir = self.find_v5_dir(doc_no)
        has_v5 = False
        if v5_dir:
            has_v5 = True
            for f in sorted(v5_dir.rglob("*")):
                if not f.is_file():
                    continue
                category = self.classify_file(f.name, doc_no)

                if category in ("SKIP", "OLD_MERGE"):
                    continue

                # 跳过 v5 生成的合并总文件（模式: {doc_no}_..._报销单.pdf 或 {doc_no}_..._差旅报销单.pdf 等）
                if f.parent == v5_dir and category == "ATTACHMENT":
                    name = f.name
                    # v5合并文件的特征：以doc_no开头 + 含报销单/付款单等业务类型词
                    is_v5_combined = (
                        name.startswith(doc_no) and
                        any(kw in name for kw in ["报销单", "付款单", "差旅报销单", "业务招待报销单"]) and
                        name.endswith(".pdf") and
                        not any(kw in name for kw in ["报销单审批表", "申请单审批表", "立项流程", "凭证_", "print_"])
                    )
                    if is_v5_combined:
                        continue

                if category in result:
                    result[category].append(f)

        # 从 records 目录补充收集
        # 🎯 v5已有类目不重复收集，避免双源重复
        records_dir = self.find_records_dir(project_name, doc_no)
        has_records = False
        print_files_in_records = []
        if records_dir:
            has_records = True
            for f in sorted(records_dir.iterdir()):
                if not f.is_file():
                    continue
                category = self.classify_file(f.name, doc_no)

                if category in ("SKIP", "OLD_MERGE"):
                    continue

                # print_ 文件总是记录（用于审批拆分）
                if category == "APPROVAL" and f.name.startswith("print_"):
                    print_files_in_records.append(f)
                    continue

                # VOUCHER_RECORDS: BIP已有时跳过
                if category == "VOUCHER_RECORDS":
                    if result["VOUCHER"]:
                        continue
                    if not self._validate_records_voucher(f.name, bip_match):
                        print(f"\n  ⚠️ records凭证文件不匹配BIP，已丢弃: {f.name}")
                        continue
                    result["VOUCHER"].append(f)
                    continue

                # 🎯 去重关键：v5已有该类目文件时，records不再重复收集
                # RECEIPT除外(records可能有独立回单文件), PAYMENT除外(v5可能没有付款单)
                if has_v5 and category not in ("RECEIPT", "PAYMENT", "VOUCHER", "VOUCHER_RECORDS") and result.get(category):
                    continue
                # PAYMENT:仅v5缺失时才从records补
                if has_v5 and category == "PAYMENT" and result.get("PAYMENT"):
                    continue

                if category in result:
                    result[category].append(f)

        # 备选: 如果 v5 和 records 都不存在，从 filtered 取合并PDF作为附件
        if not has_v5 and not has_records:
            filtered_pdf = self.find_filtered_pdf(doc_no)
            if filtered_pdf:
                result["ATTACHMENT"].append(filtered_pdf)

        # 🔧 v5去重: 立项流程打印式合同与报销单审批表首页相同，去除重复
        if has_v5 and result["PAYMENT"] and result["APPROVAL"] and result["APPROVAL"]:
            pay_hashes = set()
            for pf in result["PAYMENT"]:
                try:
                    d = fitz.open(str(pf))
                    pay_hashes.add(hashlib.sha256((d[0].get_text() or "")[:500].encode()).hexdigest())
                    d.close()
                except Exception as e: print(f"  ⚠️ 计算PAYMENT哈希失败: {e}")
            deduped = []
            for af in result["APPROVAL"]:
                keep = True
                try:
                    d = fitz.open(str(af))
                    ah = hashlib.sha256((d[0].get_text() or "")[:500].encode()).hexdigest()
                    d.close()
                    if ah in pay_hashes:
                        keep = False  # 首页与PAYMENT相同→重复
                except Exception as e: print(f"  ⚠️ 计算APPROVAL哈希失败: {e}")
                if keep:
                    deduped.append(af)
            result["APPROVAL"] = deduped

        # 🔧 records去重(无v5场景): PAYMENT拆自print_, APPROVAL也是print_ → 去跨类目重复
        # print_文件: P1拆分出 payment_pdf, P2+拆分出 approval_pdf
        # 但 approval_pdf 可能和 result["APPROVAL"] 里的其他文件重复
        if result["PAYMENT"] and result["APPROVAL"]:
            pay_hashes = set()
            for pf in result["PAYMENT"]:
                try:
                    d = fitz.open(str(pf))
                    pay_hashes.add(hashlib.sha256((d[0].get_text() or "")[:500].encode()).hexdigest())
                    d.close()
                except Exception as e: print(f"  ⚠️ 计算PAYMENT哈希失败(records): {e}")
            # 第二轮: 检查APPROVAL内部重复 + 移除与PAYMENT相同的
            deduped2 = []
            seen_app_hashes = set()
            for af in result["APPROVAL"]:
                try:
                    d = fitz.open(str(af))
                    ah = hashlib.sha256((d[0].get_text() or "")[:500].encode()).hexdigest()
                    d.close()
                except Exception:
                    ah = ""
                if ah in pay_hashes or ah in seen_app_hashes:
                    continue
                seen_app_hashes.add(ah)
                deduped2.append(af)
            result["APPROVAL"] = deduped2

        # ── 🔧 全局去重：v5 和 records 可能含相同内容的文件（回单/付款单/发票）──
        # RECEIPT: 仅合并同一 payment_no 前缀的重复回单
        # 其他: 按首页文本相似度去重，保留更大文件，每种指纹至少留1个
        for _cat in ("RECEIPT", "PAYMENT", "INVOICE", "ATTACHMENT", "APPROVAL"):
            files = result.get(_cat, [])
            if len(files) <= 1:
                continue

            if _cat == "RECEIPT":
                # 按 payment_no 前缀分组，每组保留最大的1个
                groups = defaultdict(list)
                for f in files:
                    # payment_no 取前缀: 文件名中第一个201xxCE前缀
                    prefix = f.name[:22] if len(f.name) >= 22 else f.name
                    groups[prefix].append((f.stat().st_size, f))
                result[_cat] = [max(items, key=lambda x: x[0])[1] for items in groups.values()]
            else:
                # 按首页文本指纹分组
                fingerprints = []
                for f in files:
                    try:
                        d = fitz.open(str(f))
                        text = (d[0].get_text() or "")[:400]
                        d.close()
                        fps = (hashlib.md5(text.encode()).hexdigest(), f.stat().st_size, f)
                    except Exception:
                        fps = ("", 0, f)
                    fingerprints.append(fps)
                groups = defaultdict(list)
                for h, sz, f in fingerprints:
                    groups[h].append((sz, f))
                deduped = []
                for h, items in groups.items():
                    if not h:
                        deduped.extend(f for _, f in items)
                    else:
                        best = max(items, key=lambda x: x[0])
                        deduped.append(best[1])
                result[_cat] = deduped

        # 拆分多页付款单（v5报销单审批表通常含付款主体P1+审批页P2）
        # 确保PAYMENT只有P1，审批页归APPROVAL排最后
        if result["PAYMENT"]:
            original_payment = list(result["PAYMENT"])
            result["PAYMENT"] = []
            for f in original_payment:
                try:
                    doc = fitz.open(str(f))
                    pc = doc.page_count
                    doc.close()
                except Exception:
                    pc = 1

                if pc > 1:
                    # 多页：P1→PAYMENT，P2+→APPROVAL
                    p_pdf, a_pdf = self.split_print_pdf(f)
                    if p_pdf:
                        result["PAYMENT"].append(p_pdf)
                    else:
                        result["PAYMENT"].append(f)
                    if a_pdf:
                        result["APPROVAL"].append(a_pdf)
                else:
                    result["PAYMENT"].append(f)

        # 处理 print_ 文件（付款审批表）
        # print_ = 付款单审批表，含付款主体+审批链路
        # 当无v5付款单时 → 拆分：P1→PAYMENT，P2+→APPROVAL
        # 当有v5付款单时 → print_整体归APPROVAL排最后（避免付款单重复）
        if print_files_in_records:
            for print_pdf in print_files_in_records:
                if not result["PAYMENT"]:
                    # 无v5：拆分补全
                    payment_pdf, approval_pdf = self.split_print_pdf(print_pdf)
                    if payment_pdf:
                        result["PAYMENT"].append(payment_pdf)
                    if approval_pdf:
                        # 单页print_: payment=approval=同一文件 → 仍加入APPROVAL(保证审批页存在)
                        result["APPROVAL"].append(approval_pdf)
                else:
                    # 有v5付款单 → 只取P2+审批页，丢弃P1(避免付款单重复)
                    try:
                        doc = fitz.open(str(print_pdf))
                        pc = doc.page_count
                        doc.close()
                    except Exception as e:
                        print(f"  ⚠️ 打开print_文件失败 {print_pdf}: {e}")
                        pc = 1
                    if pc > 1:
                        _, approval_pdf = self.split_print_pdf(print_pdf)
                        if approval_pdf:
                            result["APPROVAL"].append(approval_pdf)
                    else:
                        # 单页print_: P1=付款单→PAYMENT已有, 但审批信息也在这1页里
                        # 将其加入APPROVAL确保审批不缺失
                        result["APPROVAL"].append(print_pdf)

        # ── 🎯 最终去重PAYMENT→APPROVAL跨类目去重(仅去除与PAYMENT首页完全相同的APPROVAL) ──
        if result.get("PAYMENT") and result.get("APPROVAL"):
            pay_hashes = set()
            for pf in result["PAYMENT"]:
                try:
                    d = fitz.open(str(pf))
                    text = (d[0].get_text() or "")[:800]
                    d.close()
                    if text.strip():
                        pay_hashes.add(hashlib.sha256(text.encode()).hexdigest())
                except Exception as e: print(f"  ⚠️ 计算PAYMENT哈希失败(最终去重): {e}")
            deduped_app = []
            for af in result["APPROVAL"]:
                keep = True
                try:
                    d = fitz.open(str(af))
                    text = (d[0].get_text() or "")[:800]
                    d.close()
                    if text.strip() and hashlib.sha256(text.encode()).hexdigest() in pay_hashes:
                        # 只去重首页内容完全相同的(单页print_的payment+approval是同一文件→保留)
                            keep = False
                except Exception as e: print(f"  ⚠️ 计算APPROVAL哈希失败(最终去重): {e}")
                if keep:
                    deduped_app.append(af)
            if deduped_app:  # 去重后为空才不加，否则保留
                result["APPROVAL"] = deduped_app
            # 如果去重后为空且print_files用了同一文件，恢复APPROVAL
            if not result["APPROVAL"] and print_files_in_records:
                for print_pdf in print_files_in_records:
                    # 单页print_ → 付款审批合一，APPROVAL需要存在
                    result["APPROVAL"].append(print_pdf)
                    break

        # ── 🎯 INVOICE去重: 逐页SHA256，跨文件相同页面只留一份 ──
        if result.get("INVOICE") and len(result["INVOICE"]) > 1:
            seen_pages = set()
            deduped = []
            for f in result["INVOICE"]:
                keep_file = False
                try:
                    d = fitz.open(str(f))
                    for pi in range(d.page_count):
                        pt = (d[pi].get_text() or "").strip()
                        ph = hashlib.sha256(pt.encode()).hexdigest() if pt else None
                        if ph and ph not in seen_pages:
                            seen_pages.add(ph)
                            keep_file = True  # 至少有一页是新的
                    d.close()
                except Exception:
                    keep_file = True  # 损坏的文件保留
                if keep_file:
                    deduped.append(f)
            result["INVOICE"] = deduped

        return result

    # ── 校验台账生成 ──

    @staticmethod
    def generate_verification_excel(
        records: list[dict],
        results: list[dict],
        output_path: Path,
    ) -> None:
        """生成校验台账Excel。"""
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "合并校验"

        headers = [
            "单据编号", "项目名称", "业务来源", "收款人", "付款金额(元)",
            "凭证✅", "银行回单✅", "付款单✅", "发票数", "附件数", "审批流程✅",
            "合并文件名", "合并页数", "合并状态", "备注",
        ]

        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=h)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")

        result_map = {r["单据编号"]: r for r in results}

        green_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
        red_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
        yellow_fill = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")

        row_num = 2
        for record in records:
            doc_no = str(record.get("单据编号", "")).strip()
            r = result_map.get(doc_no, {})

            ws.cell(row=row_num, column=1, value=doc_no)
            ws.cell(row=row_num, column=2, value=str(record.get("项目名称", "")))
            ws.cell(row=row_num, column=3, value=str(record.get("业务来源", "")))
            ws.cell(row=row_num, column=4, value=str(record.get("收款人", "")))
            amount = to_float(record.get("付款金额(元)", record.get("付款金额", 0)))
            ws.cell(row=row_num, column=5, value=amount)

            voucher_status = r.get("voucher_status", "—")
            receipt_status = r.get("receipt_status", "—")
            payment_status = r.get("payment_status", "—")
            invoice_count = r.get("invoice_count", 0)
            attachment_count = r.get("attachment_count", 0)
            approval_status = r.get("approval_status", "—")
            merged_filename = r.get("merged_filename", "")
            merged_pages = r.get("merged_pages", 0)
            merge_status = r.get("merge_status", "")
            note = r.get("note", "")

            ws.cell(row=row_num, column=6, value=voucher_status)
            ws.cell(row=row_num, column=7, value=receipt_status)
            ws.cell(row=row_num, column=8, value=payment_status)
            ws.cell(row=row_num, column=9, value=invoice_count)
            ws.cell(row=row_num, column=10, value=attachment_count)
            ws.cell(row=row_num, column=11, value=approval_status)
            ws.cell(row=row_num, column=12, value=merged_filename)
            ws.cell(row=row_num, column=13, value=merged_pages)
            ws.cell(row=row_num, column=14, value=merge_status)
            ws.cell(row=row_num, column=15, value=note)

            for col, status in [(6, voucher_status), (7, receipt_status),
                                (8, payment_status), (11, approval_status)]:
                cell = ws.cell(row=row_num, column=col)
                if status == "✅":
                    cell.fill = green_fill
                elif status == "❌":
                    cell.fill = red_fill

            status_cell = ws.cell(row=row_num, column=14)
            if merge_status == "✅完整":
                status_cell.fill = green_fill
            elif "⚠️" in merge_status:
                status_cell.fill = yellow_fill
            elif "❌" in merge_status:
                status_cell.fill = red_fill

            row_num += 1

        col_widths = [22, 18, 16, 30, 12, 8, 10, 10, 8, 8, 10, 50, 10, 12, 40]
        for i, w in enumerate(col_widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A2"

        # 统计Sheet
        ws2 = wb.create_sheet("统计")
        total = len(records)
        complete = sum(1 for r in results if r.get("merge_status") == "✅完整")
        partial = sum(1 for r in results if "⚠️" in r.get("merge_status", ""))
        failed = sum(1 for r in results if "❌" in r.get("merge_status", ""))
        voucher_ok = sum(1 for r in results if r.get("voucher_status") == "✅")
        receipt_ok = sum(1 for r in results if r.get("receipt_status") == "✅")
        payment_ok = sum(1 for r in results if r.get("payment_status") == "✅")
        approval_ok = sum(1 for r in results if r.get("approval_status") == "✅")

        stats = [
            ["总记录数", total],
            ["✅完整合并", complete],
            ["⚠️部分缺失", partial],
            ["❌失败", failed],
            ["", ""],
            ["凭证覆盖率", f"{voucher_ok}/{total} ({voucher_ok / total * 100:.1f}%)" if total else "0"],
            ["回单覆盖率", f"{receipt_ok}/{total} ({receipt_ok / total * 100:.1f}%)" if total else "0"],
            ["付款单覆盖率", f"{payment_ok}/{total} ({payment_ok / total * 100:.1f}%)" if total else "0"],
            ["审批流程覆盖率", f"{approval_ok}/{total} ({approval_ok / total * 100:.1f}%)" if total else "0"],
        ]
        for row in stats:
            ws2.append(row)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(str(output_path))
        wb.close()

    # ── 主流程 ──

    def run(self) -> None:
        """执行ABC三系统联动合并主流程。"""
        print("=" * 60)
        print("  ABC三系统联动合并")
        print("=" * 60)

        start_time = datetime.now()
        date_str = start_time.strftime("%Y%m%d")

        # 1. 加载台账
        print("\n📋 加载台账...")
        records = self.load_ledger_records_from_dir()
        print(f"   台账记录: {len(records)} 条")

        if not records:
            print("❌ 未找到台账记录，请检查 paymentAccount/ 目录")
            sys.exit(1)

        # 2. 加载匹配索引
        print("\n🔗 加载跨系统匹配索引...")
        bip_index = self.build_bip_match_index()
        receipt_index = self.build_receipt_match_index()
        print(f"   BIP凭证匹配: {len(bip_index)} 条")
        print(f"   银行回单匹配: {len(receipt_index)} 条")

        # 3. 创建输出目录
        output_dir = self.output_dir / f"合并PDF_{date_str}"
        output_dir.mkdir(parents=True, exist_ok=True)
        print(f"\n📁 输出目录: {output_dir}")

        # 4. 逐条处理
        print(f"\n⚙️ 开始处理 {len(records)} 条记录...")
        results = []

        for i, record in enumerate(records, 1):
            doc_no = str(record.get("单据编号", "")).strip()
            project = str(record.get("项目名称", "")).strip()
            source = str(record.get("业务来源", "")).strip()
            payee = str(record.get("收款人", "")).strip()
            amount = to_float(record.get("付款金额(元)", record.get("付款金额", 0)))

            prefix = f"[{i}/{len(records)}]"
            print(f"{prefix} {doc_no} | {project} | {payee[:15]} | {amount:.2f}元", end="")

            # 收集文件
            files_by_cat = self.collect_record_files(record, bip_index, receipt_index)

            # 统计缺失
            missing = []
            for cat in ("VOUCHER", "RECEIPT", "PAYMENT", "APPROVAL"):
                if not files_by_cat.get(cat):
                    if cat == "VOUCHER":
                        bip_m = bip_index.get(doc_no, {})
                        if bip_m and bip_m.get("voucher_no"):
                            missing.append("凭证PDF缺失")
                        elif not bip_m:
                            missing.append("无BIP匹配")
                    elif cat == "RECEIPT":
                        rm = receipt_index.get(doc_no, {})
                        if rm and rm.get("match_status") == "matched":
                            missing.append("回单PDF缺失")
                        elif not rm:
                            missing.append("无回单匹配")
                    elif cat == "PAYMENT":
                        missing.append("无付款单")
                    elif cat == "APPROVAL":
                        missing.append("无审批流程")

            # 各类文件数
            invoice_count = len(files_by_cat.get("INVOICE", []))
            attachment_count = len(files_by_cat.get("ATTACHMENT", []))

            # 状态标记
            voucher_status = "✅" if files_by_cat.get("VOUCHER") else (
                "❌" if bip_index.get(doc_no, {}).get("voucher_no") else "—")
            receipt_status = "✅" if files_by_cat.get("RECEIPT") else (
                "❌" if receipt_index.get(doc_no, {}).get("match_status") == "matched" else "—")
            payment_status = "✅" if files_by_cat.get("PAYMENT") else "❌"
            approval_status = "✅" if files_by_cat.get("APPROVAL") else "❌"

            # 生成输出文件名（样本格式: {单据编号}_{业务来源}_{收款人}_{金额}元.pdf）
            safe_source = self.safe_filename(source, 20)
            safe_payee = self.safe_filename(payee, 30)
            amount_str = f"{amount:.2f}元"
            output_name = f"{doc_no}_{safe_source}_{safe_payee}_{amount_str}.pdf"
            # 按项目分子目录
            safe_project = self.safe_filename(project, 20)
            proj_dir = output_dir / safe_project
            proj_dir.mkdir(parents=True, exist_ok=True)
            output_path = proj_dir / output_name

            # 按顺序排列文件
            ordered_files = []
            for cat in CATEGORY_ORDER:
                ordered_files.extend(files_by_cat.get(cat, []))

            # 合并
            if ordered_files:
                success, pages = merge_files_to_pdf(ordered_files, output_path)
                if success:
                    merge_status = "✅完整" if not missing else "⚠️部分缺失"
                    print(f" → {pages}页 {'✅' if not missing else '⚠️'}")
                else:
                    merge_status = "❌失败"
                    pages = 0
                    print(f" → ❌ 合并失败")
            else:
                merge_status = "❌无文件"
                pages = 0
                print(f" → ❌ 无文件可合并")

            results.append({
                "单据编号": doc_no,
                "voucher_status": voucher_status,
                "receipt_status": receipt_status,
                "payment_status": payment_status,
                "invoice_count": invoice_count,
                "attachment_count": attachment_count,
                "approval_status": approval_status,
                "merged_filename": output_name if pages > 0 else "",
                "merged_pages": pages,
                "merge_status": merge_status,
                "note": "; ".join(missing) if missing else "",
            })

        # 5. 生成校验台账
        print("\n📊 生成校验台账...")
        excel_path = output_dir / f"台账_合并校验_{date_str}.xlsx"
        self.generate_verification_excel(records, results, excel_path)
        print(f"   ✅ {excel_path}")

        # 6. 汇总报告
        elapsed = (datetime.now() - start_time).total_seconds()
        total = len(records)
        complete = sum(1 for r in results if r["merge_status"] == "✅完整")
        partial = sum(1 for r in results if "⚠️" in r["merge_status"])
        failed = sum(1 for r in results if "❌" in r["merge_status"])
        voucher_ok = sum(1 for r in results if r["voucher_status"] == "✅")
        receipt_ok = sum(1 for r in results if r["receipt_status"] == "✅")
        payment_ok = sum(1 for r in results if r["payment_status"] == "✅")
        approval_ok = sum(1 for r in results if r["approval_status"] == "✅")

        print("\n" + "=" * 60)
        print("  合并完成 - 运行摘要")
        print("=" * 60)
        print(f"  总记录数:     {total}")
        print(f"  ✅ 完整合并:  {complete}")
        print(f"  ⚠️ 部分缺失:  {partial}")
        print(f"  ❌ 失败:      {failed}")
        print(f"  ────────────────────────")
        print(f"  凭证覆盖:     {voucher_ok}/{total} ({voucher_ok / total * 100:.1f}%)")
        print(f"  回单覆盖:     {receipt_ok}/{total} ({receipt_ok / total * 100:.1f}%)")
        print(f"  付款单覆盖:   {payment_ok}/{total} ({payment_ok / total * 100:.1f}%)")
        print(f"  审批流程覆盖: {approval_ok}/{total} ({approval_ok / total * 100:.1f}%)")
        print(f"  ────────────────────────")
        print(f"  输出目录: {output_dir}")
        print(f"  校验台账: {excel_path.name}")
        print(f"  耗时: {elapsed:.1f}秒")
        print("=" * 60)


# ── 向后兼容：模块级函数别名 ──
# 保留旧式 from merge_abc import classify_file 等调用方式可用

def safe_filename(name: str, max_len: int = 30) -> str:
    """向后兼容模块级函数，委托给 ABCMerger.safe_filename。"""
    return ABCMerger.safe_filename(name, max_len)


def classify_file(filename: str, doc_no: str) -> str:
    """向后兼容模块级函数，委托给 ABCMerger.classify_file。"""
    return ABCMerger.classify_file(filename, doc_no)


def main() -> None:
    """向后兼容入口点，创建默认 ABCMerger 实例并运行。"""
    merger = ABCMerger()
    merger.run()


if __name__ == "__main__":
    main()
