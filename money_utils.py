"""金额工具（Decimal 基准），2026-10-01 建立。

目的：FSSC 历史代码金额全程 float 混用（见 代码审查报告_2026-09-18.md 债务清单）。
本模块提供 Decimal 基准的标准入口，**新代码一律使用**；存量代码按模块逐步迁移
（迁移清单见本文件末尾），不在本次一次性改完以控制风险。

用法：
    from money_utils import to_money, money_eq, money_close, round_money

    amt = to_money("1,234.56")          # Decimal('1234.56')
    money_eq(a, b)                       # 按对账容差比较（默认 config.AMOUNT_TOLERANCE）
    money_close(a, b, tol)               # 指定容差比较
    round_money(x)                       # 四舍五入到分（ROUND_HALF_UP，财务口径）
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from config import AMOUNT_TOLERANCE

# 分位精度
CENT = Decimal("0.01")


def to_money(value) -> Decimal:
    """把常见输入安全转为 Decimal 金额。

    支持：int/float/Decimal/字符串（允许千分位逗号、￥符号、空白）。
    非法输入抛 ValueError（宁错勿静默，财务数据不接受猜测）。
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        # float 先 str 化，避免二进制尾数进入 Decimal
        return Decimal(str(value))
    if value is None:
        raise ValueError("金额不能为 None")
    s = str(value).strip().replace(",", "").replace("￥", "").replace("¥", "")
    if not s:
        raise ValueError("金额不能为空串")
    try:
        return Decimal(s)
    except InvalidOperation as e:
        raise ValueError(f"无法解析为金额: {value!r}") from e


def round_money(value, places: int = 2) -> Decimal:
    """四舍五入到指定位数（默认分）。财务口径：ROUND_HALF_UP（非银行家舍入）。"""
    q = Decimal(1).scaleb(-places)
    return to_money(value).quantize(q, rounding=ROUND_HALF_UP)


def money_diff(a, b) -> Decimal:
    """两金额差的绝对值（Decimal 精确差）。"""
    return abs(to_money(a) - to_money(b))


def money_close(a, b, tolerance=AMOUNT_TOLERANCE) -> bool:
    """按容差判断两金额是否一致（默认对账口径 0.01 元）。"""
    return money_diff(a, b) <= to_money(tolerance)


def money_eq(a, b) -> bool:
    """严格相等（到分）。不含容差，适合已规范化的台账数值比对。"""
    return round_money(a) == round_money(b)


# ---------------------------------------------------------------------------
# 存量 float→Decimal 迁移清单（按风险从低到高，建议逐模块做并跑全量测试）：
#   1. receipt_matcher.py（匹配主链路，容差比较密集）
#   2. reconciliation.py（对账核心）
#   3. input_vat_ledger.py（2188 行，先拆分再迁移）
#   4. owner_rent_ledger.py
#   5. invoice_pdf_parser.py（解析层，字面容差为解析内部语义，可最后动）
# 每步迁移后执行：./.venv/Scripts/python.exe -m pytest tests/ -q（基线 1193 passed）
# ---------------------------------------------------------------------------
