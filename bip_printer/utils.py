"""bip_printer.utils —— BIP 凭证打印的工具函数。

从 bip_print_final.py 提取（2026-07-17 阶段 3 安全清理）。
包含 PDF 内容验证、凭证数据加载、日志输出等纯函数。

注意：函数名去掉了原 bip_print_final.py 中的下划线前缀（_extract_number → extract_number），
因为它们现在是包的公开 API。bip_print_final.py 通过 import 别名保持向后兼容。
"""
from __future__ import annotations

import json
import logging as _logging
import re
from pathlib import Path
from typing import List
from utils.pdf_utils import extract_text_from_page, open_pdf

from bip_printer.models import VoucherRecord, BOOK_SHORT_MAP


def extract_number(voucher_no: str) -> str:
    """从凭证号中提取数字部分，如 '记-5' -> '5'"""
    match = re.search(r"(\d+)", voucher_no)
    return match.group(1) if match else voucher_no


def verify_pdf_content(
    pdf_path: Path,
    expected_period: str = "",
    expected_voucher_no: str = "",
    expected_book_short: str = "",
) -> dict:
    """验证PDF文件内容是否与期望的期间、凭证号、账簿一致。

    BIP凭证PDF中的实际格式:
      - 凭证号: "记3号凭证" (无连字符，数字直接跟在"记"后面)
      - 期间: "2026/01/08" (斜杠分隔)
      - 核算单位: "金湾广场项目" (账簿全称)

    Args:
        pdf_path: PDF文件路径
        expected_period: 期望期间，如 "2026-01"
        expected_voucher_no: 期望凭证号，如 "记-5"
        expected_book_short: 期望账簿简称，如 "金湾"

    Returns:
        dict: 验证结果，含 valid/has_voucher/actual_period 等字段
    """
    result = {
        "valid": False,
        "has_voucher": False,
        "actual_period": "",
        "actual_voucher_no": "",
        "actual_book_short": "",
        "actual_book_full": "",
        "period_ok": False,
        "voucher_no_ok": False,
        "book_ok": False,
        "error": "",
    }

    try:
        doc = open_pdf(pdf_path)
        all_text = ""
        for pi in range(doc.page_count):
            all_text += extract_text_from_page(doc, pi) + "\n"
        doc.close()
    except Exception as e:
        result["error"] = f"读取PDF失败: {e}"
        return result

    # 1. 检查是否包含记账凭证内容
    result["has_voucher"] = "记账凭证" in all_text or "凭证号" in all_text
    if not result["has_voucher"]:
        result["error"] = "PDF不包含记账凭证内容"
        return result

    # 2. 提取实际凭证号: BIP格式为 "记N号凭证" (N为数字，无连字符)
    vno_match = re.search(r"记(\d+)号凭证", all_text)
    if vno_match:
        actual_num = vno_match.group(1)
        result["actual_voucher_no"] = f"记-{actual_num}"
    else:
        # 回退: 尝试 "记-N" 格式
        vno_match2 = re.search(r"记[-_](\d+)", all_text)
        if vno_match2:
            result["actual_voucher_no"] = f"记-{vno_match2.group(1)}"
        else:
            result["actual_voucher_no"] = ""

    # 3. 提取实际期间: BIP格式为 "2026/01/08"
    period_match = re.search(r"(20\d{2})/(\d{2})/\d{2}", all_text)
    if period_match:
        result["actual_period"] = f"{period_match.group(1)}-{period_match.group(2)}"

    # 4. 提取实际核算单位(账簿)
    book_match = re.search(r"核算单位[：:]\s*(.+?)(?:\n|$)", all_text)
    if book_match:
        result["actual_book_full"] = book_match.group(1).strip()
        result["actual_book_short"] = BOOK_SHORT_MAP.get(
            result["actual_book_full"], result["actual_book_full"][:10]
        )

    # 5. 验证各维度
    # 期间: "2026-01" 匹配 "2026-01" 或 "2026/01" 或 "2026-1"
    if expected_period:
        period_variants = [
            expected_period,                          # 2026-01
            expected_period.replace("-", "/"),        # 2026/01
            expected_period.replace("-0", "-"),       # 2026-1
        ]
        result["period_ok"] = (
            result["actual_period"] == expected_period
            or any(pv in all_text for pv in period_variants)
        )
    else:
        result["period_ok"] = True  # 无期望期间要求

    # 凭证号: "记-5" 匹配 "记5号凭证" 或 "记-5"
    if expected_voucher_no:
        expected_num = extract_number(expected_voucher_no)  # "5"
        result["voucher_no_ok"] = (
            result["actual_voucher_no"] == expected_voucher_no
            or f"记{expected_num}号凭证" in all_text
            or f"记-{expected_num}" in all_text
        )
    else:
        result["voucher_no_ok"] = True

    # 账簿: "金湾" 匹配 "金湾广场项目"
    if expected_book_short:
        result["book_ok"] = result["actual_book_short"] == expected_book_short
        # 额外检查: 如果PDF中包含期望账簿的关键词也算通过
        if not result["book_ok"]:
            for full_name, short in BOOK_SHORT_MAP.items():
                if short == expected_book_short and full_name in all_text:
                    result["book_ok"] = True
                    break
    else:
        result["book_ok"] = True  # 无期望账簿要求

    # 综合判定
    result["valid"] = (
        result["has_voucher"]
        and result["period_ok"]
        and result["voucher_no_ok"]
        and result["book_ok"]
    )

    if not result["valid"]:
        issues = []
        if not result["period_ok"]:
            issues.append(f"期间不匹配(期望{expected_period},实际{result['actual_period']})")
        if not result["voucher_no_ok"]:
            issues.append(f"凭证号不匹配(期望{expected_voucher_no},实际{result['actual_voucher_no']})")
        if not result["book_ok"]:
            issues.append(f"账簿不匹配(期望{expected_book_short},实际{result['actual_book_short']})")
        result["error"] = "; ".join(issues)

    return result


def load_matched_vouchers(match_file: Path) -> List[VoucherRecord]:
    """加载匹配的凭证数据（含未匹配记录——用台帐凭证号回退），去重。

    Args:
        match_file: V2 匹配文件路径（config.V2_MATCH_FILE）。
    """
    if not match_file.exists():
        raise FileNotFoundError(f"匹配文件不存在: {match_file}")

    with open(match_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    seen = set()
    records = []

    def _add(period, voucher_no, book_short, m):
        key = (period, voucher_no, book_short)
        if not book_short:
            key = (period, voucher_no, "")
        if key not in seen and period and voucher_no:
            seen.add(key)
            records.append(VoucherRecord(
                period=period,
                voucher_no=voucher_no,
                bill_no=m.get("单据编号", ""),
                payee=m.get("收款人", ""),
                amount=m.get("付款金额", 0.0),
                entry_date=m.get("入账日期", ""),
                book_short=book_short,
                book_full=m.get("BIP账簿", m.get("账簿简称", "")),
            ))

    # 已匹配记录
    for m in data.get("matched", []):
        _add(m.get("BIP期间", ""), m.get("BIP凭证号", ""),
             m.get("BIP账簿简称", ""), m)

    # 未匹配记录：用台帐凭证号回退（格式：记-N）
    import re
    for m in data.get("unmatched", []):
        book = m.get("账簿简称", "")
        period = m.get("期间", "")
        vn = ""
        # 尝试从原因字段提取凭证号
        reason = m.get("原因", "")
        vn_match = re.search(r"凭证号=记-(\d+)", reason)
        if vn_match:
            vn = f"记-{vn_match.group(1)}"
        # 其次从台帐凭证号构建
        if not vn:
            lv = m.get("会计凭证号_台账")
            if lv:
                try:
                    lv_int = int(float(lv))
                    vn = f"记-{lv_int}"
                except (ValueError, TypeError):
                    pass
        if vn:
            _add(period, vn, book, m)

    return records


_LOG_PREFIXES = {
    "INFO": "  ",
    "OK": "✅ ",
    "WARN": "⚠️  ",
    "ERROR": "❌ ",
    "SKIP": "⏭️  ",
}

# Map custom level names to standard logging levels
_LEVEL_MAP = {
    "INFO": _logging.INFO,
    "OK": _logging.INFO,
    "WARN": _logging.WARNING,
    "ERROR": _logging.ERROR,
    "SKIP": _logging.INFO,
}


class _EmojiFormatter(_logging.Formatter):
    """Console formatter that uses emoji prefixes instead of level names."""

    def format(self, record: _logging.LogRecord) -> str:
        prefix = getattr(record, "_emoji_prefix", "  ")
        return f"{prefix}{record.getMessage()}"


def _setup_logger() -> _logging.Logger:
    """Create and configure the 'bip_printer' logger (idempotent)."""
    logger = _logging.getLogger("bip_printer")
    if logger.handlers:
        return logger  # already configured

    logger.setLevel(_logging.DEBUG)

    # Console handler with emoji prefixes
    console_handler = _logging.StreamHandler()
    console_handler.setLevel(_logging.DEBUG)
    console_handler.setFormatter(_EmojiFormatter())
    logger.addHandler(console_handler)

    # File handler with standard format
    # 日志目录统一走 config.LOG_DIR（支持 .env 覆盖；2026-10-01 修复：
    # 原 Path(__file__).../"logs" 硬编码绕过 config，导致测试隔离失效）
    from config import LOG_DIR as _LOG_DIR
    log_dir = _LOG_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = _logging.FileHandler(
        log_dir / "bip_printer.log", encoding="utf-8"
    )
    file_handler.setLevel(_logging.DEBUG)
    file_handler.setFormatter(
        _logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    )
    logger.addHandler(file_handler)

    return logger


_logger = _setup_logger()


def log(msg: str, level: str = "INFO") -> None:
    """统一日志输出（console + file）"""
    prefix = _LOG_PREFIXES.get(level, "  ")
    log_level = _LEVEL_MAP.get(level, _logging.INFO)
    _logger.log(log_level, msg, extra={"_emoji_prefix": prefix})
