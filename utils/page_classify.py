#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
页面分类工具包 - utils/page_classify.py
=========================================

从 merge_abc.py 提取的页面分类纯函数（2026-08-04 第17轮拆分）。

统一 PDF 页面/文件分类逻辑，供 merge_abc.py 等模块复用：
  - is_payment_page: 付款单主体页（首行含付款单/报销单标题）
  - is_approval_page: 审批流程页（含审批关键词）
  - is_mixed_page: 混合页（同时含付款单主体和审批信息）
  - is_pure_payment_page: 纯付款单主体页（不含审批信息）
  - classify_file: 按文件名分类（VOUCHER/RECEIPT/PAYMENT 等类别）

用法:
    from utils.page_classify import classify_file, is_payment_page

作者: AI Agent
日期: 2026-08-04
版本: 1.0
"""

import config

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

# 文件分类关键词（纯数据常量）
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

# 6级排序（审批页紧随付款单，保证审批日志不与其他附件隔离）
CATEGORY_ORDER = ["VOUCHER", "RECEIPT", "PAYMENT", "APPROVAL", "INVOICE", "ATTACHMENT"]


def is_payment_page(text: str) -> bool:
    """判断页面是否为付款单主体页（首行含付款单/报销单标题）。"""
    if not text:
        return False
    first_line = text.split("\n")[0].strip()
    return any(kw in first_line for kw in PAYMENT_TITLE_KEYWORDS)


def is_approval_page(text: str) -> bool:
    """判断页面是否为审批流程页。"""
    if not text:
        return False
    if any(kw in text for kw in APPROVAL_PAGE_KEYWORDS):
        return True
    if "提交" in text and "审批" in text:
        return True
    return False


def is_mixed_page(text: str) -> bool:
    """判断页面是否同时包含付款单主体和审批信息（混合页）。"""
    if not text:
        return False
    has_payment = any(kw in text for kw in PAYMENT_TITLE_KEYWORDS)
    has_approval = any(kw in text for kw in APPROVAL_PAGE_KEYWORDS)
    if "提交" in text and "审批" in text:
        has_approval = True
    return has_payment and has_approval


def is_pure_payment_page(text: str) -> bool:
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


def classify_file(filename: str, doc_no: str, pdf_img_exts: set[str] | None = None) -> str:
    """按文件名 + 单据编号分类文件。

    与原 merge_abc.ABCMerger.classify_file 逻辑一致。

    Args:
        filename: 文件名
        doc_no: 单据编号（备用，未直接使用）
        pdf_img_exts: PDF+图片扩展名集合（如 {".pdf", ".jpg", ".png"}）

    Returns:
        分类类别: VOUCHER/RECEIPT/PAYMENT/INVOICE/APPROVAL/ATTACHMENT/OLD_MERGE/SKIP/VOUCHER_RECORDS
    """
    import re
    from pathlib import Path

    if pdf_img_exts is None:
        pdf_img_exts = {".pdf", ".jpg", ".jpeg", ".png", ".bmp", ".tiff"}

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
    # 公司代码前缀回单（代码来自业务档案 config.COMPANY_CODE_MAP，不再硬编码）
    _code_alt = "|".join(re.escape(str(c)) for c in config.COMPANY_CODE_MAP)
    if _code_alt and re.match(r"^(?:" + _code_alt + r")CE", name) and name.endswith(".pdf"):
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
    if ext in pdf_img_exts:
        return "ATTACHMENT"

    return "SKIP"
