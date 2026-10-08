# -*- coding: utf-8 -*-
"""进项发票 PDF 字段解析器 - invoice_pdf_parser.py
=================================================

从电子发票 PDF（数电票/增值税发票）文本层解析台账所需字段：
发票号码 / 开票日期 / 销售方名称 / 含税金额（价税合计）/ 不含税金额 /
税额 / 税率 / 发票类型，并做「可抵扣 / 运输发票」分类。

纯函数模块（只依赖 fitz 读 PDF），便于单元测试。

版式实测（2026-09-28，8 月合订产物 output/input_vat_ledger_dev/
invoice_text_dump.txt 校准）：
  - 版式 A「标签与值分离」：get_text 先输出全部标签块（发票号码：/
    开票日期：/名称：…），后输出值块（号码 / 日期 / 购方名 / 购方税号 /
    销方名 / 销方税号 / ¥不含税 / ¥税额 / 大写 / ¥价税合计）
  - 版式 B「标签与值同行」：发票号码：26537…、开票日期：2026年08月30日、
    名称：xxx 同行出现
  - 个别字符为康熙部首（电⼦），统一 NFKC 归一后再匹配
  - 合计三元组一律带 ¥ 前缀：¥不含税 / ¥税额 / ¥价税合计（小写）
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from pathlib import Path

import config

#: 本方购买方名称关键词（销售方 = 公司名中不含这些关键词的那一个），来自 config（业务档案）
DEFAULT_BUYER_KEYWORDS: tuple[str, ...] = config.BUYER_KEYWORDS


def _is_own_company(name: str) -> bool:
    """名称是否含本方（购方）公司关键词——用于区分销售方/购方。"""
    return any(kw in name for kw in DEFAULT_BUYER_KEYWORDS)

#: 行内含这些词的行不参与「孤立发票号码 / 公司名 / 日期」扫描
_NOISE_LINE_RE = re.compile(
    r"银行|账号|电话|地址|统一社会|纳税人识别|信用代码|开户行|下载次数"
    r"|监制|税务机关|复核人|收款人|开票人|密码|数量|单价|规格"
)

#: 公司名称特征（行内 search，贪婪取至最后一个单位后缀——
#: 「某燃气有限公司」不能截断成「…有限公司」）
_COMPANY_RE = re.compile(
    r"[\u4e00-\u9fa5A-Za-z0-9()\-·]{4,48}"
    r"(?:有限公司|有限责任公司|股份有限公司|集团公司|公司|中心|研究院|研究所"
    r"|事务所|合作社|经营部|事业部|服务部|门市部|工作站|厂|店|商行|医院|学校)"
)

#: 统一社会信用代码/纳税人识别号（18 位大写数字字母）
_TAXID_RE = re.compile(r"\b([0-9A-Z]{18})\b")

#: 本方购买方税号（购销方按「名称+税号」顺序配对后，税号命中即购买方）
KNOWN_BUYER_TAXIDS: tuple[str, ...] = ("9100000000000000QB",)

#: 发票号码：20 位纯数字（数电票）
_INVOICE_NO_20_INLINE_RE = re.compile(r"发票号码[：:]\s*(\d{20})")
_INVOICE_NO_20_BARE_RE = re.compile(r"^\d{20}$")
#: 老版式 8 位号码（退路）
_INVOICE_NO_8_INLINE_RE = re.compile(r"发票号码[：:]\s*(\d{8})(?!\d)")

#: 开票日期
_DATE_CN_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_DATE_CN_INLINE_RE = re.compile(r"开票日期[：:]?\s*(\d{4}年\d{1,2}月\d{1,2}日)")

#: ¥ 金额序列（合计三元组：不含税 / 税额 / 价税合计）。
#: 实测存在「¥ 与数字分行」版式（某些开票软件把 ¥ 单独成行：
#: "¥\n298.77"），故允许 ¥ 与数字之间跨行，但不得跨越其它数字。
_YEN_AMOUNT_RE = re.compile(r"[¥￥]\s*\n?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)")

#: CNY 金额序列（航空行程单；实测存在「CNY 642. 20」数字内空格版式）
_CNY_AMOUNT_RE = re.compile(r"CNY\s*([0-9][0-9,\s]*(?:\.\s*[0-9]{1,2})?)")

#: 票据（旅客运输）类型关键词 → 类型名，按优先级排列
_TICKET_KINDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("航空运输电子客票行程单", "客票行程单", "航空运输"), "电子发票（航空运输电子客票行程单）"),
    (("铁路电子客票", "火车票", "中国铁路"), "电子发票（铁路电子客票）"),
    (("公路旅客运输", "公路客运", "汽车客票", "汽车票", "长途客运"),
     "电子发票（公路旅客运输）"),
)

#: 税率 token（行项目）
_TAX_RATE_RE = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*%")
_TAX_RATE_EXEMPT_RE = re.compile(r"不征税|免税")

#: 发票类型（NFKC 后匹配）
_TYPE_EXPLICIT_RE = re.compile(
    r"(电子发票|增值税电子专用发票|增值税专用发票|增值税普通发票|纸质发票|"
    r"增值税电子普通发票|货物运输业增值税专用发票|数电票|数电纸票)"
    r"[（(]([^）)\n]{2,24})[)）]"
)

#: 补录单「到票明细」行值序列：到票金额 / 税率 / 税额 / 不含税金额
#: （税额存在 10,250.9 一位小数的平台录入值）
_SUPP_ROW_RE = re.compile(
    r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*\n\s*"
    r"(\d{1,2}(?:\.\d+)?%|不征税|免税|0%)\s*\n\s*"
    r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*\n\s*"
    r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)"
)

#: 平台单据编号（补录单页内的付款单据编号）：5 位数字 + 2 位大写 + 13 位数字
_FSSC_DOC_RE = re.compile(r"\b(\d{5}[A-Z]{2}\d{13})\b")

#: 时间戳（审批日志）
_TIMESTAMP_RE = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")

#: 运输发票判定词（含旅客运输票种）
_TRANSPORT_KEYWORDS = ("运输", "货运", "航空", "民航", "铁路", "火车",
                       "客票", "长途客运", "公路客运", "汽车票")

#: 旅客运输判定词（普票可计算抵扣的范围；货物运输普票不可抵）。
#: 实测 2026-09：网约车/出行服务数电普票票面为
#: 「*交通运输服务*客运服务费」「*交通运输服务*其他旅客运输服务」，
#: 仅看发票类型（电子发票（普通发票））会漏掉。
#: 注意：判定只作用于**品目行**（* 开头的行项目），不做全文匹配——
#: 实测「民航路869号」地址会误命中"民航"。
_PASSENGER_KEYWORDS = ("旅客运输", "客运", "客票", "行程单", "火车票",
                       "汽车票", "机票", "航空运输", "铁路旅客", "网约车",
                       "出行服务", "乘机", "乘车")


def is_passenger_text(*texts: str) -> bool:
    """任一文本片段命中旅客运输特征（普票可抵扣的运输范围）。"""
    for t in texts:
        if any(kw in str(t or "") for kw in _PASSENGER_KEYWORDS):
            return True
    return False


def normalize_text(text: str) -> str:
    """NFKC 归一（康熙部首/全角字符）+ 空白清理，保留换行。"""
    t = unicodedata.normalize("NFKC", str(text or ""))
    t = t.replace("\u3000", " ")
    t = "\n".join(ln.strip() for ln in t.splitlines())
    return t


def _to_float(s: str) -> float | None:
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _norm_date_cn(m: re.Match) -> str:
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).strftime(
            "%Y-%m-%d")
    except ValueError:
        return ""


def _company_names(text: str) -> list[str]:
    """按行扫描公司名称（剔除噪声行与标签前缀）。"""
    names: list[str] = []
    for ln in text.splitlines():
        if _NOISE_LINE_RE.search(ln):
            continue
        if "名称" in ln:
            ln = ln.split("名称")[-1].lstrip("：: ")
        for m in _COMPANY_RE.finditer(ln):
            name = m.group(0).strip()
            if name and name not in names:
                names.append(name)
    return names


def _resolve_buyer_seller(
    names: list[str],
    taxids: list[str],
    buyer_keywords,
    buyer_taxids,
) -> tuple[str, str]:
    """返回 (销售方名称, 购买方名称)。

    名称与税号按出现顺序配对（两种实测版式均为 购方名→购方税号→
    销方名→销方税号 或四个值块连续），税号命中本方税号集或名称命中
    本方关键词者判为购买方，另一家即销售方。无法配对时按关键词兜底。
    """
    pairs = list(zip(names, taxids)) if len(names) == len(taxids) \
        and len(names) >= 2 else []
    buyer_idx = None
    for i, (name, tid) in enumerate(pairs):
        if tid in buyer_taxids or any(kw in name for kw in buyer_keywords):
            buyer_idx = i
            break
    if buyer_idx is not None:
        seller = next((n for j, (n, _) in enumerate(pairs) if j != buyer_idx), "")
        return seller, pairs[buyer_idx][0]
    seller = next((n for n in names
                   if not any(kw in n for kw in buyer_keywords)),
                  names[0] if names else "")
    buyer = next((n for n in names if any(kw in n for kw in buyer_keywords)), "")
    return seller, buyer


def _rates_from_text(text: str) -> list[float]:
    """页内税率（小数形式，如 [0.13]），用于金额配对推断。"""
    rates: list[float] = []
    for m in _TAX_RATE_RE.finditer(text):
        v = float(m.group(1))
        if 0 < v <= 20:
            r = round(v / 100.0, 4)
            if r not in rates:
                rates.append(r)
    return rates


def _total_near_marker(text: str,
                       matches: list[tuple[int, float]]) -> float | None:
    """「价税合计/（小写）」标记附近的首个金额 = 含税合计。

    实测「¥ 与数字分行」版式下（金额前置 ¥ 单独成行、且顺序被打散），
    算术配对可能失效，需靠标记定位合计。
    """
    for mk in re.finditer(r"价税合计|[（(]小写[)）]", text):
        for pos, v in matches:
            if 0 <= pos - mk.start() <= 260:
                return v
    return None


def _pair_by_rate(total: float, other: float,
                  rates: list[float]) -> tuple[float, float] | None:
    """由含税合计与另一个金额 + 票面税率，推断 (不含税, 税额)。

    other 既可能是不含税金额（差额=税额），也可能是税额（差额=不含税），
    按票面税率校验：税额 ≈ 合计×r/(1+r)。
    """
    for r in rates:
        if abs(other - total * r / (1 + r)) <= 0.05:
            tax = other
            return round(total - tax, 2), tax
    for r in rates:
        if abs(other - total / (1 + r)) <= 0.05:
            no_tax = other
            return no_tax, round(total - no_tax, 2)
    return None


def _amount_trio(text: str) -> tuple[float | None, float | None, float | None]:
    """从 ¥ 金额序列解析 (不含税, 税额, 价税合计)。

    三种实测版式：
      A) 标签与值分离（数电票）：¥不含税 / ¥税额 / ¥价税合计 顺序排列
      B) 值顺序打散 + 「¥」单独成行：需按「价税合计/小写」标记定位合计，
         再用票面税率反推税额（2026-09-28 采购专票实测：
         2596.90 = 2298.13 + 298.77，文内顺序为 合计/税额 交错）
      C) 仅两个 ¥：按标记定位合计 + 税率推断；仍不确定则只给合计
    """
    matches = [(m.start(), _to_float(m.group(1)))
               for m in _YEN_AMOUNT_RE.finditer(text)]
    matches = [(p, v) for p, v in matches if v is not None]
    values = [v for _, v in matches]
    if not values:
        return None, None, None
    rates = _rates_from_text(text)

    def ok(a: float | None, b: float | None, c: float | None) -> bool:
        return None not in (a, b, c) and abs(round(a + b, 2) - round(c, 2)) <= 0.02

    # A) 算术配对（含税=不含税+税额）
    if len(values) >= 3:
        a, b, c = values[0], values[1], values[-1]
        if ok(a, b, c):
            return a, b, c
        last = values[-1]
        for i in range(len(values) - 1):
            for j in range(i + 1, len(values)):
                if ok(values[i], values[j], last):
                    return values[i], values[j], last
        # 全体两两组合（合计未必在末位）
        for i in range(len(values)):
            for j in range(len(values)):
                for k in range(len(values)):
                    if len({i, j, k}) == 3 and ok(values[i], values[j],
                                                  values[k]):
                        return values[i], values[j], values[k]

    # B) 标记定位合计 + 税率反推
    total = _total_near_marker(text, matches)
    if total is not None:
        for _, v in matches:
            if abs(v - total) < 0.005:
                continue
            pair = _pair_by_rate(total, v, rates)
            if pair:
                return pair[0], pair[1], total
        return None, None, total

    # C) 两值启发（无标记时保守：大数为合计，税额留空待人工）
    if len(values) == 2:
        lo, hi = min(values), max(values)
        pair = _pair_by_rate(hi, lo, rates)
        if pair:
            return pair[0], pair[1], hi
        return lo, None, hi
    return None, None, values[-1]


def _cny_amounts(text: str) -> list[float]:
    """CNY 金额序列（航空行程单版式：CNY 587.16 / CNY 91.74 / …）。

    实测存在把「642. 20」拆成「642.」「20」的 PDF 字符间距（数字内空格），
    先把数字内部的空格（不含换行）去掉再匹配。
    """
    compact = re.sub(r"(?<=[.,])[ \t]+(?=\d)", "", text)
    compact = re.sub(r"(?<=\d)[ \t]+(?=\d)", "", compact)
    out: list[float] = []
    for raw in _CNY_AMOUNT_RE.findall(compact):
        v = _to_float(re.sub(r"\s+", "", raw))
        if v is not None:
            out.append(v)
    return out


def _air_fields_from_sequence(amounts: list[float]) -> dict | None:
    """航空行程单金额：票价/燃油/增值税/基金/其他 → 合计 的序列校验。

    行程单两种实测版式（标签值与值可能分离）：
      1100.92 + 91.74 + 107.34 + 50.00 + 0.00 = 1350.00
      587.16 + 91.74 + 61.10 + 50.00 + 0.00 = 790.00
    连续 5 个金额之和等于其后某个金额时即认定为该结构（不依赖标签位置）。
    """
    for i in range(max(0, len(amounts) - 4)):
        fare, fuel, tax, fund, other = amounts[i:i + 5]
        base = round(fare + fuel + tax + fund + other, 2)
        for j in range(i + 5, min(i + 8, len(amounts))):
            if abs(base - amounts[j]) <= 0.02:
                return {"fare": fare, "fuel": fuel, "tax": tax,
                        "fund": fund, "other": other, "total": amounts[j]}
    return None


def parse_ticket_text(text: str) -> dict | None:
    """解析旅客运输票据（航空行程单 / 铁路客票 / 公路客运票）。

    航空行程单实测金额语义（2026-09-28，8 月真实行程单校准）：
      「票价 CNY 587.16 / 燃油附加费 CNY 91.74 / 增值税税率 9% /
        增值税税额 CNY 61.10 / 民航发展基金 CNY 50.00 / 其他税费 0 /
        合计 CNY 790.00」
    进项抵扣口径（财税 2019 年第 39 号 + 财政部公告 2019 年 39 号）：
      航空：不含税 = 票价+燃油附加费，税额 = 增值税税额，合计 = 票价+燃油+税+基金；
            票价与燃油附加费按 9%/（1+9%）折算不含税，基金不可抵扣。
      铁路（火车票）：可抵扣进项 = 票面金额 ÷ 1.09 × 9%（本函数按票面 9%/1.09 折算）
      公路水路（汽车票）：可抵扣进项 = 票面金额 ÷ 1.03 × 3%

    Returns:
        解析记录；非运输票据页返回 None（字段口径与发票记录一致）。
    """
    t = normalize_text(text)
    kind = ""
    for kws, label in _TICKET_KINDS:
        if any(kw in t for kw in kws):
            kind = label
            break
    if not kind:
        return None

    # 金额来源：CNY 版式（行程单）与 ¥ 版式（铁路/公路票）并存
    amounts = _cny_amounts(t)
    yen_amounts = [_to_float(v) for v in _YEN_AMOUNT_RE.findall(t)]
    yen_amounts = [v for v in yen_amounts if v is not None]
    total = None
    tax = None
    no_tax = None

    m = re.search(r"合计\s*\n?\s*(?:CNY|[¥￥])?\s*([0-9][0-9,.]*)", t)
    if m:
        total = _to_float(m.group(1))
    if total is None and amounts:
        total = max(amounts)
    if total is None and yen_amounts:
        total = max(yen_amounts)

    if "航空" in kind:
        # 含税合计 = 票价+燃油+增值税+基金+其他税费；税额=票面增值税税额；
        # 不含税 = 合计 - 税额（与平台「报销详情」口径一致，基金随不含税列示）。
        fields = _air_fields_from_sequence(amounts)
        if fields:
            total = fields["total"]
            tax = fields["tax"]
            no_tax = round(total - tax, 2)
        else:
            fare = _label_amount(t, "票价")
            fuel = _label_amount(t, "燃油附加费")
            tax_v = _label_amount(t, "增值税税额")
            fund = _label_amount(t, "民航发展基金")
            if total is None and fare is not None:
                total = round(fare + (fuel or 0.0) + (tax_v or 0.0)
                              + (fund or 0.0), 2)
            if tax_v is None and fare is not None:
                tax_v = round((fare + (fuel or 0.0)) * 0.09, 2)
            tax = tax_v
            if total is not None and tax is not None:
                no_tax = round(total - tax, 2)
            elif fare is not None:
                no_tax = round(fare + (fuel or 0.0), 2)
    else:
        # 铁路 9% / 公路 3%：票面金额含税，按税法公式倒算可抵进项
        rate = 0.09 if "铁路" in kind else 0.03
        if total is None:
            fare = _label_amount(t, "票价")
            if fare is not None:
                total = fare
        if total is not None:
            tax = round(total / (1 + rate) * rate, 2)
            no_tax = round(total - tax, 2)

    seller = _resolve_seller_from_text(t)
    ticket_kind = ("air" if "航空" in kind else
                   "rail" if "铁路" in kind else "road")
    rate_text = {"air": "9%", "rail": "9%", "road": "3%"}[ticket_kind]
    return {
        "invoice_no": _invoice_number(t) or _ticket_no(t),
        "invoice_date": _ticket_date(t),
        "seller_name": seller,
        "buyer_name": next(
            (n for n in _company_names(t) if _is_own_company(n)), ""),
        "amount_no_tax": no_tax,
        "amount_tax": tax,
        "amount_total": total,
        "tax_rate": rate_text,
        "invoice_type": kind,
        "is_ticket": True,
        "ticket_kind": ticket_kind,
    }


def _label_amount(text: str, label: str) -> float | None:
    """取「标签 [CNY|¥] 金额」的金额值（标签与值可能跨行）。"""
    m = re.search(re.escape(label) + r"\s*\n?\s*(?:CNY|[¥￥])?\s*"
                  r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)", text)
    if m:
        return _to_float(m.group(1))
    return None


def _resolve_seller_from_text(text: str) -> str:
    """票据销售方：数电发票取非本方公司名；行程单取填开单位/承运人。"""
    names = _company_names(text)
    for n in names:
        if not _is_own_company(n):
            return n
    # 铁路票无销售方时记「中国铁路」
    if "中国铁路" in text or "铁路" in text:
        return "中国铁路"
    return names[0] if names else ""


def _ticket_no(text: str) -> str:
    """票据号码：优先电子客票号/行程单号/发票号码，退路取长数字串。"""
    for label in ("电子客票号码", "客票号码", "行程单号", "票号"):
        m = re.search(re.escape(label) + r"[：:]?\s*\n?\s*([0-9]{8,20})", text)
        if m:
            return m.group(1)
    return ""


def _ticket_date(text: str) -> str:
    """票据日期：填开日期优先，其次票面首个「YYYY年MM月DD日」。"""
    m = re.search(r"填开日期[：:]?\s*\n?\s*(\d{4}年\d{1,2}月\d{1,2}日)", text)
    if m:
        d = _norm_date_cn(re.match(_DATE_CN_RE, m.group(1)))
        if d:
            return d
    m = _DATE_CN_RE.search(text)
    if m:
        d = _norm_date_cn(m)
        if d:
            return d
    return ""


def _tax_rates(text: str) -> str:
    """行项目税率聚合：「9%」「13%/9%」，含不征税/免税标注。"""
    rates: list[str] = []
    for m in _TAX_RATE_RE.finditer(text):
        v = float(m.group(1))
        if 0 < v <= 20:
            label = f"{m.group(1)}%"
            if label not in rates:
                rates.append(label)
    for m in _TAX_RATE_EXEMPT_RE.finditer(text):
        if m.group(0) not in rates:
            rates.append(m.group(0))
    return "/".join(rates)


def _invoice_type(text: str) -> str:
    m = _TYPE_EXPLICIT_RE.search(text)
    if m:
        kind, sub = m.group(1), m.group(2)
        return f"{kind}（{sub}）" if sub else kind
    if "专用发票" in text:
        return "增值税专用发票"
    if "普通发票" in text:
        return "增值税普通发票"
    if "发票" in text:
        return "发票"
    return ""


def _invoice_number(text: str) -> str:
    m = _INVOICE_NO_20_INLINE_RE.search(text)
    if m:
        return m.group(1)
    for ln in text.splitlines():
        if _NOISE_LINE_RE.search(ln):
            continue
        m = _INVOICE_NO_20_BARE_RE.match(ln.strip())
        if m:
            return m.group(0)
    m = _INVOICE_NO_8_INLINE_RE.search(text)
    return m.group(1) if m else ""


def _invoice_date(text: str) -> str:
    m = _DATE_CN_INLINE_RE.search(text)
    if m:
        d = _norm_date_cn(re.match(_DATE_CN_RE, m.group(1)))
        if d:
            return d
    for ln in text.splitlines():
        if _NOISE_LINE_RE.search(ln):
            continue
        m = _DATE_CN_RE.search(ln)
        if m:
            d = _norm_date_cn(m)
            if d:
                return d
    return ""


def is_transport_text(*texts: str) -> bool:
    """任一文本片段含运输/货运字样即视为运输发票。"""
    for t in texts:
        if any(kw in str(t or "") for kw in _TRANSPORT_KEYWORDS):
            return True
    return False


def classify_deductible(invoice_type: str, transport: bool) -> tuple[bool, str]:
    """可抵扣判定（v1 口径，未纳入的写明原因供人工复核）。

    - 发票类型含「专用」→ 可抵扣
    - 运输/货运发票（含旅客运输普票）→ 可抵扣
    - 其余（普票等）→ 不可抵扣，理由为「非专用发票且非运输」
    """
    if "专用" in str(invoice_type or ""):
        return True, "专用发票"
    if transport:
        return True, "运输发票"
    return False, "非专用发票且非运输"


def parse_invoice_text(text: str,
                       buyer_keywords=DEFAULT_BUYER_KEYWORDS,
                       buyer_taxids=KNOWN_BUYER_TAXIDS) -> dict:
    """解析单页发票文本为字段字典（不含来源文件信息）。"""
    t = normalize_text(text)
    no_tax, tax, total = _amount_trio(t)
    names = _company_names(t)
    taxids = _TAXID_RE.findall(t)
    seller, buyer = _resolve_buyer_seller(names, taxids, buyer_keywords,
                                          buyer_taxids)
    invoice_type = _invoice_type(t)
    # 品目行（* 开头的行项目）——旅客运输判定只看品目，
    # 不看全文（地址「民航路」等会误命中关键词）
    goods_lines = "\n".join(ln for ln in t.splitlines()
                            if ln.strip().startswith("*"))
    return {
        "invoice_no": _invoice_number(t),
        "invoice_date": _invoice_date(t),
        "seller_name": seller,
        "buyer_name": buyer,
        "amount_no_tax": no_tax,
        "amount_tax": tax,
        "amount_total": total,
        "tax_rate": _tax_rates(t),
        "invoice_type": invoice_type,
        "goods_lines": goods_lines,
        # 页面级行项目运输/旅客运输标记（票面行项目含「*交通运输服务*
        # 客运服务费」等字样时，仅看发票类型会漏判——9 月网约车票实测）
        "transport": is_transport_text(goods_lines) or is_transport_text(t),
        "passenger": is_passenger_text(goods_lines),
    }


def is_invoice_page_text(text: str) -> bool:
    """页文本是否为发票页（区别于审批表/补录单表单页）。"""
    t = normalize_text(text)
    if "价税合计" in t:
        return True
    if "发票号码" in t and ("税额" in t or "税率" in t):
        return True
    # 旅客运输票据（航空行程单/铁路客票/公路客运票）无「价税合计」
    return is_ticket_page_text(t)


def is_ticket_page_text(text: str) -> bool:
    """页文本是否为旅客运输票据页（航空行程单/火车票/汽车票）。"""
    t = normalize_text(text)
    if not t:
        return False
    if "客票行程单" in t or "航空运输电子客票" in t:
        return True
    if "铁路电子客票" in t or ("中国铁路" in t and "客票" in t):
        return True
    if any(kw in t for kw in ("公路旅客运输", "公路客运", "长途客运",
                              "汽车客票", "汽车票")):
        return True
    return False


def parse_invoice_pdf(pdf_path: Path,
                      buyer_keywords=DEFAULT_BUYER_KEYWORDS,
                      buyer_taxids=KNOWN_BUYER_TAXIDS) -> list[dict]:
    """逐页解析发票 PDF，返回发票页记录列表。

    一页一张发票（数电票/票据常态）；识别不出发票页时返回空列表。
    每条记录附 page_no / source_file / confidence。票据记录额外带
    is_ticket / ticket_kind 标记与按税法折算的可抵税额。
    """
    import fitz

    records: list[dict] = []
    try:
        doc = fitz.open(str(pdf_path))
    except Exception:
        return records
    try:
        for i in range(doc.page_count):
            text = doc[i].get_text() or ""
            if not is_invoice_page_text(text):
                continue
            rec = None
            if is_ticket_page_text(text):
                rec = parse_ticket_text(text)
            if rec is None:
                rec = parse_invoice_text(text, buyer_keywords, buyer_taxids)
            rec["page_no"] = i + 1
            rec["source_file"] = Path(pdf_path).name
            filled = sum(1 for k in ("invoice_no", "invoice_date", "seller_name",
                                     "amount_total", "amount_tax")
                         if rec.get(k))
            rec["confidence"] = "high" if filled >= 4 else (
                "medium" if filled >= 2 else "low")
            records.append(rec)
    finally:
        doc.close()
    return records


def parse_supplement_form_text(text: str) -> dict:
    """解析发票补录单表单页文本（详情页 DOM 解析失败时的 PDF 退路）。

    提取：到票明细首行（到票金额/税率/税额/不含税金额）、发票类型、
    关联付款单据编号、制单日期、审批完成时间（审批日志最大时间戳）。
    """
    t = normalize_text(text)
    out: dict = {
        "amount_total": None, "tax_rate": "", "amount_tax": None,
        "amount_no_tax": None, "invoice_type": "", "related_doc_no": "",
        "make_date": "", "approval_time": "",
    }
    m = _SUPP_ROW_RE.search(t)
    if m:
        out["amount_total"] = _to_float(m.group(1))
        out["tax_rate"] = m.group(2)
        out["amount_tax"] = _to_float(m.group(3))
        out["amount_no_tax"] = _to_float(m.group(4))
    if "专用发票" in t:
        out["invoice_type"] = "专用发票"
    elif "普通发票" in t:
        out["invoice_type"] = "普通发票"
    # 关联付款单据编号：优先取「整行就是一个编号」的裸行（表单自编号
    # 带在「*单据编号：」标签行上，先排除）
    doc_matches = _FSSC_DOC_RE.findall(t)
    bare = [m for m in doc_matches
            if any(ln.strip() == m for ln in t.splitlines())]
    if bare:
        out["related_doc_no"] = bare[0]
    elif doc_matches:
        out["related_doc_no"] = doc_matches[0]
    m = re.search(r"制单日期[：:]?\s*[^\d\n]{0,4}\s*(\d{4}-\d{2}-\d{2})", t)
    if m:
        out["make_date"] = m.group(1)
    stamps = _TIMESTAMP_RE.findall(t)
    out["approval_time"] = max(stamps) if stamps else ""
    return out
