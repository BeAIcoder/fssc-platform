"""
文本处理工具 - text_utils.py
=============================
统一的中文公司名称标准化、文本清洗等工具函数。

本模块整合了此前分散在 match_engine.py / bip_match_v2.py / receipt_cutter.py
中的重复名称标准化逻辑。
"""

# ── 公司名称后缀列表（从长到短排列，确保先匹配长后缀） ──
_COMPANY_SUFFIXES = [
    "股份有限公司",
    "有限责任公司",
    "有限公司",
    "分公司",
]

# 括号字符，用于截断括号及之后的内容
_BRACKET_CHARS = ["（", "("]


def normalize_company_name(name: str) -> str:
    """标准化公司名称——去掉常见后缀和括号，用于模糊匹配。

    处理规则（按顺序）:
      1. 空值返回空字符串
      2. strip 首尾空白
      3. 截断括号及其之后的内容（如 "XX公司（分公司）" → "XX公司"）
      4. 按后缀从长到短依次截断（如 "XX股份有限公司" → "XX"）

    Args:
        name: 原始公司名称

    Returns:
        标准化后的名称（去后缀、去括号后缀部分）
    """
    if not name:
        return ""
    name = str(name).strip()

    # 截断括号及之后的内容
    for bracket in _BRACKET_CHARS:
        idx = name.find(bracket)
        if idx > 0:
            name = name[:idx]

    # 按后缀从长到短截断
    for suffix in _COMPANY_SUFFIXES:
        idx = name.find(suffix)
        if idx > 0:
            name = name[:idx]

    return name.strip()
