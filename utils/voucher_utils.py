#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
凭证号工具包 - utils/voucher_utils.py
=======================================

BIP凭证号归一化、查找等工具函数。

用法:
    from utils.voucher_utils import normalize_voucher_no, find_voucher_pdf

作者: AI Agent
日期: 2026-07-17
版本: 1.0
"""

from pathlib import Path

import config


# ── 凭证号搜索目录（从 config 统一读取，不硬编码） ──
BIP_SPLIT_DIR = config.OUTPUT_DIR / "bip_voucher_split"
BIP_PDF_DIR = config.BIP_PDF_DIR


def normalize_voucher_no(raw) -> str | None:
    """将各种凭证号形式归一化为 '记-XX' 格式。

    接受格式:
    - 17, 17.0, '17', '记-17', '记17', '记 17', '记_17', '记账-17'

    Args:
        raw: 原始凭证号

    Returns:
        归一化后的字符串（如 '记-17'），无法解析时返回 None
    """
    if raw is None:
        return None
    
    s = str(raw).strip()
    if not s:
        return None
    
    # 提取数字部分（兼容 '17.0' 这种 float 字符串）
    m = __import__('re').search(r'(\d+)', s)
    if not m:
        return None
    
    return f"记-{m.group(1)}"


def find_voucher_pdf(
    bip_match: dict,
    bip_split_dir: Path | None = None,
    bip_pdf_dir: Path | None = None,
) -> Path | None:
    """从 BIP 凭证目录查找凭证PDF（统一实现，2026-07-17 阶段 3 DRY 收敛）。

    被 fix_vouchers_and_receipts.py 和 merge_abc.py 共同复用。
    兼容两种字段命名约定：
      - merge_abc 风格: book_short / voucher_no_fixed / ledger_voucher_no
      - fix_vouchers 风格: book / voucher_no(已修正) / ledger_vn

    查找顺序（目录优先级: SPLIT > PDF，2:1 投票确定）:
    1. 标准命名: {账簿简称}_{期间}_{凭证号}.pdf
    2. 旧格式: {期间}_{凭证号}.pdf
    3. 台账原始凭证号回退: 使用 ledger_voucher_no / ledger_vn 查找

    Args:
        bip_match: BIP匹配信息字典
        bip_split_dir: bip_voucher_split 目录（默认 output/bip_voucher_split）
        bip_pdf_dir: bip_voucher_pdfs 目录（默认 output/bip_voucher_pdfs）

    Returns:
        找到的PDF路径，未找到返回 None
    """
    if not bip_match or not bip_match.get("voucher_no"):
        return None

    if bip_split_dir is None:
        bip_split_dir = BIP_SPLIT_DIR
    if bip_pdf_dir is None:
        bip_pdf_dir = BIP_PDF_DIR

    # 兼容两种字段名：book_short（merge_abc）或 book（fix_vouchers）
    book = bip_match.get("book_short") or bip_match.get("book", "")
    period = bip_match.get("period", "")
    voucher_no = bip_match.get("voucher_no", "")

    # 处理凭证号修正：优先用 voucher_no_fixed 字段，没有则用 normalize_voucher_no 归一化
    fixed = bip_match.get("voucher_no_fixed")
    if fixed:
        voucher_no = fixed
    else:
        normalized = normalize_voucher_no(voucher_no)
        if normalized:
            voucher_no = normalized

    # 尝试用 BIP 凭证号查找
    result = _try_find_voucher_pdf(voucher_no, book, period, bip_split_dir, bip_pdf_dir)
    if result:
        return result

    # 台账原始凭证号回退（L2金额修正场景）
    # 兼容两种字段名：ledger_voucher_no（merge_abc）或 ledger_vn（fix_vouchers）
    ledger_vn_raw = bip_match.get("ledger_voucher_no") or bip_match.get("ledger_vn")
    ledger_vn = normalize_voucher_no(ledger_vn_raw)
    if ledger_vn and ledger_vn != voucher_no:
        result = _try_find_voucher_pdf(ledger_vn, book, period, bip_split_dir, bip_pdf_dir)
        if result:
            return result

    return None


def _try_find_voucher_pdf(
    vn: str,
    book: str,
    period: str,
    bip_split_dir: Path,
    bip_pdf_dir: Path,
) -> Path | None:
    """尝试用特定凭证号查找PDF。"""
    if not vn:
        return None

    for search_dir in [bip_split_dir, bip_pdf_dir]:
        if not search_dir.exists():
            continue
        
        # 标准命名
        path = search_dir / f"{book}_{period}_{vn}.pdf"
        if path.exists() and path.stat().st_size > 100:
            return path
        
        # 旧格式（无账簿前缀）
        legacy = search_dir / f"{period}_{vn}.pdf"
        if legacy.exists() and legacy.stat().st_size > 100:
            return legacy

    return None


def build_voucher_filename(book: str, period: str, voucher_no: str) -> str:
    """构建标准凭证PDF文件名。

    Args:
        book: 账簿简称
        period: 期间
        voucher_no: 凭证号

    Returns:
        标准文件名（如 "金湾_2026-01_记-17.pdf"）
    """
    return f"{book}_{period}_{voucher_no}.pdf"
