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

#: 本方税号集合（来自 config.OWN_TAXIDS ← local_business.json 的 own_taxids）。
#: 命中即判「本方主体」，配合版式左右分栏即可判定进项/销项方向。
KNOWN_BUYER_TAXIDS: tuple[str, ...] = tuple(
    getattr(config, "OWN_TAXIDS", ()) or ())

#: 金额数值形态：可选正负号（红字票）+ 千分位 + 最多两位小数
_MONEY_NUM = r"[-−－]?[0-9][0-9,]*(?:\.[0-9]{1,2})?"

#: 单张发票金额绝对上限。超过即判为解析异常（防止把 20 位发票号当金额）。
MAX_AMOUNT: float = 1e8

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
#: "¥\n298.77"），故允许 ¥ 与数字之间跨**一个**换行。
#: 2026-10-26 修正三处：
#:   1. 支持负号——红字票票面为 "¥-1639.98" / "¥\n-1547.15"，旧正则
#:      要求 ¥ 后紧跟数字，负数金额被整体丢弃；
#:   2. 右边界 (?![0-9.])——旧正则把单价 "¥3.40368217054" 截成 3.40；
#:   3. 位数与值域校验下放到 _money_value()：发票号码（20 位）、银行
#:      账号（16-19 位）、开票日期年份（2026年）都不再算金额。
_YEN_AMOUNT_RE = re.compile(
    r"[¥￥][ \t]{0,4}\n?[ \t]{0,4}(" + _MONEY_NUM + r")(?![0-9.])")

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


def _money_value(raw: str) -> float | None:
    """金额字符串 → float，并做位数 / 值域合理性过滤。

    过滤掉「不是金额的长数字串」：
      - 发票号码（20 位）、银行账号（16-19 位）→ 整数位超过 10 位
      - 单价（3.40368217054）→ 由正则的两位小数 + 右边界挡掉
      - 0 元（行项目里的 0.00 税费）→ 直接跳过，避免污染配对
      - 绝对值 ≥ MAX_AMOUNT（1 亿元）→ 视为解析异常
    """
    s = str(raw or "").replace(",", "").replace("−", "-").replace("－", "-")
    s = s.strip()
    if not s:
        return None
    body = s.lstrip("-")
    int_part = body.split(".")[0]
    if not int_part.isdigit() or len(int_part) > 10:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    if v == 0 or abs(v) >= MAX_AMOUNT:
        return None
    return v


def _yen_amounts_with_pos(text: str) -> list[tuple[int, float]]:
    """¥ 金额序列 [(文本位置, 金额)]，并排除日期年份。

    实测「¥\\n2026年10月15日」会被匹配成 2026.00——年份后面紧跟
    年/月/日，这里显式剔除。
    """
    out: list[tuple[int, float]] = []
    for m in _YEN_AMOUNT_RE.finditer(text):
        if text[m.end():m.end() + 1] in ("年", "月", "日"):
            continue
        v = _money_value(m.group(1))
        if v is not None:
            out.append((m.start(), v))
    return out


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


def _own_by_name(name: str, buyer_keywords) -> bool:
    return bool(name) and any(kw in name for kw in buyer_keywords)


def _own_side(tids: list[str], name: str, buyer_taxids,
              buyer_keywords) -> bool:
    """某一栏（购买方/销售方）是否本方主体。

    **税号优先**：buyer_keywords 里除本方公司外还包含关联方简称
    （如「关联方C物业」），单看名称会把关联方当成本方——2026-10-26 实测
    「关联方C物业公司」作销售方时被误判为销项发票。
    因此只要该栏取到了税号，就以税号是否命中本方税号集为准；
    该栏完全取不到税号时才退回名称关键词。
    """
    if buyer_taxids:
        if any(t in buyer_taxids for t in tids):
            return True
        if tids:
            return False
    return _own_by_name(name, buyer_keywords)


def _resolve_buyer_seller_by_layout(
    page,
    buyer_keywords,
    buyer_taxids,
) -> tuple[str, str, str]:
    """按票面左右分栏判定 (销售方, 购买方, 方向)。

    数电票版式固定：**「购买方信息」在左栏、「销售方信息」在右栏**。
    旧实现按「名称/税号出现顺序」配对，红字票的文字块顺序被打乱
    （销方名可能先输出），必然判反。

    这里改用坐标：
      - 以竖排标签「购」「销」的 x 中点为分界（取不到则用页宽一半）；
      - 名称、税号按**所在列**归属，不再跨列配对；
      - 名称行/税号行用「名称」「统一社会信用代码」标签的 y 对齐，
        避免把备注区的公司名扫进来。

    方向 direction：
      - ``"in"``  ：购买方=本方 → 进项发票
      - ``"out"`` ：销售方=本方 → 销项发票（不得进进项抵扣台账）
      - ``"unknown"``：判不出来，按进项处理并降置信度
    """
    try:
        raw = page.get_text("words")
    except Exception:
        return "", "", "unknown"
    words = [(float(w[0]), float(w[1]), float(w[2]), float(w[3]),
              unicodedata.normalize("NFKC", str(w[4] or "")).strip())
             for w in raw]

    xs_buy = [w[0] for w in words if w[4] == "购"]
    xs_sell = [w[0] for w in words if w[4] == "销"]
    if xs_sell:
        # 分界取「销售方」竖排标签的起点：票面左栏（购买方）从 0 延伸到
        # 销售方框的左边线。实测取「购/销标签 x 中点」会偏左（购标签贴
        # 最左边、销标签在 302），把购方税号(169)误分到右栏。
        mid = min(xs_sell) - 1.0
    elif xs_buy:
        mid = min(xs_buy) + 1.0
    else:
        try:
            mid = float(page.rect.width) / 2.0
        except Exception:
            mid = 300.0

    name_ys = [w[1] for w in words if "名称" in w[4]]
    tid_ys = [w[1] for w in words
              if "统一社会信用代码" in w[4] or "纳税人识别号" in w[4]]

    def _in_band(y: float, band: list[float], tol: float = 9.0) -> bool:
        return any(abs(y - yy) <= tol for yy in band)

    left_names: list[str] = []
    right_names: list[str] = []
    left_tids: list[str] = []
    right_tids: list[str] = []
    for x0, y0, _x1, _y1, s in words:
        if not s:
            continue
        if _in_band(y0, name_ys):
            for m in _COMPANY_RE.finditer(s):
                (left_names if x0 < mid else right_names).append(m.group(0).strip())
        elif _in_band(y0, tid_ys):
            for m in _TAXID_RE.finditer(s):
                (left_tids if x0 < mid else right_tids).append(m.group(1))

    buyer = left_names[0] if left_names else ""
    seller = right_names[0] if right_names else ""

    left_own = _own_side(left_tids, buyer, buyer_taxids, buyer_keywords)
    right_own = _own_side(right_tids, seller, buyer_taxids, buyer_keywords)
    if left_own and not right_own:
        direction = "in"
    elif right_own and not left_own:
        direction = "out"
    elif not buyer and not seller:
        direction = "unknown"
    else:
        direction = "unknown"
    return seller, buyer, direction


def validate_amounts(rec: dict) -> tuple[bool, str]:
    """金额合理性校验（返回 (是否可信, 不可信原因)）。

    只做「一定错」的判定，不猜测口径：
      - 无票面金额
      - |价税合计| ≥ 1 亿元（把 20 位发票号码当金额的典型症状）
      - 不含税 + 税额 ≠ 价税合计（差 > 0.02）
      - 三个金额正负号不一致
    """
    total = rec.get("amount_total")
    tax = rec.get("amount_tax")
    no_tax = rec.get("amount_no_tax")
    if total is None:
        return False, "无票面金额"
    try:
        t = float(total)
    except (TypeError, ValueError):
        return False, "金额非数值"
    if abs(t) >= MAX_AMOUNT:
        return False, f"金额异常({t:,.2f})"
    if tax is not None and no_tax is not None:
        try:
            ta, na = float(tax), float(no_tax)
        except (TypeError, ValueError):
            return False, "金额非数值"
        if abs(round(na + ta, 2) - round(t, 2)) > 0.02:
            return False, "价税合计≠不含税+税额"
        signs = {(v > 0) - (v < 0) for v in (t, ta, na) if v}
        if len(signs) > 1:
            return False, "正负号不一致"
    return True, ""


def _apply_tax_free_rule(rec: dict) -> None:
    """不征税 / 免税发票：税额记 0、不含税 = 含税合计。

    票面只有一个金额、没有税额列，旧实现留 None，写表时被
    ``to_float(...) or 0.0`` 落成 0，导致「含税 8475 / 不含税 0」的矛盾行。
    """
    total = rec.get("amount_total")
    rate = str(rec.get("tax_rate") or "")
    if total is None:
        return
    if (rec.get("amount_tax") is None and rec.get("amount_no_tax") is None
            and any(kw in rate for kw in ("不征税", "免税", "0%"))):
        rec["amount_tax"] = 0.0
        rec["amount_no_tax"] = total


def _direction_from_text(seller: str, buyer: str,
                         buyer_keywords) -> str:
    """文本兜底方向判定（无坐标时用；销方含本方关键词即判销项）。"""
    if _own_by_name(seller, buyer_keywords):
        return "out"
    if _own_by_name(buyer, buyer_keywords):
        return "in"
    return "unknown"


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
    """「价税合计/（小写）」标记附近的金额 → 含税合计的**候选提示**。

    旧实现取标记后 260 字符内「第一个」金额，一旦版式是「¥ 单独成行」，
    会先撞上税额/单价。改为在窗口内取绝对值最大者，且只作为候选提示
    （真正的判定在 _amount_trio 里靠「两数之和=合计」验证）。
    """
    best: float | None = None
    for mk in re.finditer(r"价税合计|[（(]小写[)）]", text):
        for pos, v in matches:
            if not (0 <= pos - mk.start() <= 300):
                continue
            if best is None or abs(v) > abs(best):
                best = v
    return best


def _tax_like(value: float, total: float | None,
              rates: list[float]) -> bool:
    """value 是否像「税额」：|value| ≈ |total|×r/(1+r)。红字票取绝对值比较。"""
    if total is None or not rates:
        return False
    base = abs(float(total))
    for r in rates:
        if abs(abs(float(value)) - base * r / (1 + r)) <= 0.05:
            return True
    return False


def _pair_by_rate(total: float, other: float,
                  rates: list[float]) -> tuple[float, float] | None:
    """由含税合计与另一个金额 + 票面税率，推断 (不含税, 税额)。

    other 既可能是不含税金额（差额=税额），也可能是税额（差额=不含税），
    按票面税率校验：税额 ≈ 合计×r/(1+r)。红字票（负数）按绝对值比较，
    差额沿用 total 的符号。
    """
    if _tax_like(other, total, rates):
        return round(total - other, 2), other
    for r in rates:
        if abs(abs(float(other)) - abs(float(total)) / (1 + r)) <= 0.05:
            return other, round(total - other, 2)
    return None


def _amount_trio(text: str) -> tuple[float | None, float | None, float | None]:
    """从 ¥ 金额序列解析 (不含税, 税额, 价税合计)。

    优先级（2026-10-26 调整，原顺序会把错误组合先命中）：
      1) 算术配对「不含税 + 税额 = 合计」——按**合计绝对值由大到小**枚举，
         合计越大越可能是价税合计；若「价税合计/小写」标记定位到的值
         也在候选里，优先选它；
      2) 标记定位合计 + 税率反推；
      3) 两值 / 单值启发。

    注意：红字数电票的 ¥ 符号与数字在文字层里是分离的（"¥" 单独成行、
    数字块在别处），**文本层根本取不到金额**，必须由
    _amount_trio_from_layout() 走坐标解析；本函数只是兜底。
    """
    matches = _yen_amounts_with_pos(text)
    values = [v for _, v in matches]
    if not values:
        return None, None, None
    rates = _rates_from_text(text)
    if len(values) == 1:
        return None, None, values[0]

    marker_total = _total_near_marker(text, matches)

    # 1) 算术配对：合计绝对值由大到小，优先与标记值一致的
    cands: list[tuple[int, float, float, float, float]] = []
    for ti, t in enumerate(values):
        for ai in range(len(values)):
            if ai == ti:
                continue
            for bi in range(ai + 1, len(values)):
                if bi == ti:
                    continue
                if abs(round(values[ai] + values[bi], 2) - round(t, 2)) <= 0.02:
                    hit_marker = (marker_total is not None
                                  and abs(t - marker_total) < 0.005)
                    cands.append((0 if hit_marker else 1, -abs(t), t,
                                  values[ai], values[bi]))
    if cands:
        cands.sort(key=lambda c: (c[0], c[1]))
        _, _, total, a, b = cands[0]
        if _tax_like(a, total, rates) and not _tax_like(b, total, rates):
            return b, a, total          # 文内顺序是「税额在前」
        return a, b, total

    # 2) 标记定位合计 + 税率反推
    if marker_total is not None:
        for v in values:
            if abs(v - marker_total) < 0.005:
                continue
            pair = _pair_by_rate(marker_total, v, rates)
            if pair:
                return pair[0], pair[1], marker_total
        return None, None, marker_total

    # 3) 两值启发（无标记时保守：大数为合计，税额留空待人工）
    if len(values) == 2:
        lo, hi = (values[0], values[1]) if abs(values[0]) <= abs(values[1]) \
            else (values[1], values[0])
        pair = _pair_by_rate(hi, lo, rates)
        if pair:
            return pair[0], pair[1], hi
        return lo, None, hi
    return None, None, max(values, key=abs)


# ── 版式（坐标）解析：红字票 / 值顺序打散版式的唯一可靠路径 ──

_CURRENCY_HEADS = ("¥", "￥")


def _money_tokens(page) -> list[tuple[float, float, float]]:
    """带坐标的金额序列 [(x0, y0, value)]。

    覆盖两种实测形态：
      - 「¥15350.55」符号与数字同属一个 word
      - 「¥」与「-19310.75」分属两个 word（红字数电票：¥ 是独立定位的
        字形，数字块在别处，所以纯文本顺序解析必然失败）
    """
    try:
        words = page.get_text("words")
    except Exception:
        return []
    nums: list[tuple[float, float, float]] = []
    syms: list[tuple[float, float, float, float]] = []
    for w in words:
        x0, y0, x1, y1 = float(w[0]), float(w[1]), float(w[2]), float(w[3])
        s = unicodedata.normalize("NFKC", str(w[4] or "")).strip()
        if not s:
            continue
        if s[0] in _CURRENCY_HEADS or s.upper().startswith("CNY"):
            rest = s[1:] if s[0] in _CURRENCY_HEADS else s[3:]
            rest = rest.strip()
            if rest and re.fullmatch(_MONEY_NUM, rest):
                v = _money_value(rest)
                if v is not None:
                    nums.append((x0, y0, v))
                continue
            syms.append((x0, y0, x1, y1))
    if not syms:
        return nums
    for w in words:
        x0, y0 = float(w[0]), float(w[1])
        s = unicodedata.normalize("NFKC", str(w[4] or "")).strip()
        if not s or not re.fullmatch(_MONEY_NUM, s):
            continue
        v = _money_value(s)
        if v is None:
            continue
        best_gap = None
        for sx0, sy0, sx1, sy1 in syms:
            if abs(sy0 - y0) > 6:
                continue
            # 允许小幅重叠：不同字体的「¥」字宽差异很大（实测 5.5pt～9pt），
            # 用 insert_text 生成的票面 ¥ 包围盒会压到数字左边
            gap = x0 - sx1
            if -10 <= gap <= 14 and (best_gap is None or abs(gap) < abs(best_gap)):
                best_gap = gap
        if best_gap is not None:
            nums.append((x0, y0, v))
    uniq: list[tuple[float, float, float]] = []
    seen: set[tuple] = set()
    for x, y, v in nums:
        key = (round(x, 1), round(y, 1), round(v, 2))
        if key in seen:
            continue
        seen.add(key)
        uniq.append((x, y, v))
    return uniq


def _total_from_layout(page, toks: list[tuple[float, float, float]]) -> float | None:
    """「（小写）」/「价税合计」锚点定位含税合计（按 y 行对齐取右侧金额）。"""
    anchors: list[tuple[float, float]] = []
    try:
        for w in page.get_text("words"):
            s = unicodedata.normalize("NFKC", str(w[4] or ""))
            if "小写" in s or "价税合计" in s:
                anchors.append((float(w[0]), float(w[1])))
    except Exception:
        anchors = []
    best: tuple[float, float] | None = None
    for ax, ay in anchors:
        for x, y, v in toks:
            if abs(y - ay) > 10 or x + 2 < ax:
                continue
            if best is None or abs(y - ay) < best[0]:
                best = (abs(y - ay), v)
    if best is not None:
        return best[1]
    return max(toks, key=lambda t: abs(t[2]))[2] if toks else None


def _amount_trio_from_layout(
        page) -> tuple[float | None, float | None, float | None] | None:
    """坐标解析 (不含税, 税额, 价税合计)；取不到返回 None 走文本兜底。

    算法：
      1. 由「（小写）」锚点行取含税合计 total；
      2. 在其余金额里找一对 a+b = total（优先同一 y 行，即「合计」行）；
      3. 用票面税率判定左右哪个是税额（金额列在税额列左侧，一般 a=不含税）。
    """
    toks = _money_tokens(page)
    if not toks:
        return None
    total = _total_from_layout(page, toks)
    if total is None:
        return None
    others = [t for t in toks if abs(t[2] - total) > 0.005]
    best: tuple[float, tuple[float, float, float],
                tuple[float, float, float]] | None = None
    for i in range(len(others)):
        for j in range(i + 1, len(others)):
            a, b = others[i], others[j]
            if abs(round(a[2] + b[2], 2) - round(total, 2)) > 0.02:
                continue
            score = abs(a[1] - b[1])          # 同一行优先
            if best is None or score < best[0]:
                best = (score, a, b)
    if best is None:
        return None, None, total
    _, a, b = best
    lo, hi = (a, b) if a[0] <= b[0] else (b, a)
    try:
        rates = _rates_from_text(page.get_text() or "")
    except Exception:
        rates = []
    if _tax_like(lo[2], total, rates) and not _tax_like(hi[2], total, rates):
        return hi[2], lo[2], total
    return lo[2], hi[2], total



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
    yen_amounts = [v for _, v in _yen_amounts_with_pos(t)]
    total = None
    tax = None
    no_tax = None

    m = re.search(r"合计\s*\n?\s*(?:CNY|[¥￥])?\s*(" + _MONEY_NUM + r")(?![0-9.])", t)
    if m:
        total = _money_value(m.group(1))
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
                # 票面未列增值税税额时按含税价倒算：税额 = 含税 ÷ 1.09 × 9%
                # （旧实现写 (fare+fuel)*0.09，未除以 1.09，虚增 9%）
                tax_v = round((fare + (fuel or 0.0)) / 1.09 * 0.09, 2)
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
    """取「标签 [CNY|¥] 金额」的金额值（标签与值可能跨行，支持负数）。"""
    m = re.search(re.escape(label) + r"[ \t]{0,4}\n?[ \t]{0,4}(?:CNY|[¥￥])?"
                  r"[ \t]{0,4}(" + _MONEY_NUM + r")(?![0-9.])", text)
    if m:
        return _money_value(m.group(1))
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
    tax_rate = _tax_rates(t)
    # 品目行（* 开头的行项目）——旅客运输判定只看品目，
    # 不看全文（地址「民航路」等会误命中关键词）
    goods_lines = "\n".join(ln for ln in t.splitlines()
                            if ln.strip().startswith("*"))
    rec = {
        "invoice_no": _invoice_number(t),
        "invoice_date": _invoice_date(t),
        "seller_name": seller,
        "buyer_name": buyer,
        "amount_no_tax": no_tax,
        "amount_tax": tax,
        "amount_total": total,
        "tax_rate": tax_rate,
        "invoice_type": invoice_type,
        "goods_lines": goods_lines,
        # 页面级行项目运输/旅客运输标记（票面行项目含「*交通运输服务*
        # 客运服务费」等字样时，仅看发票类型会漏判——9 月网约车票实测）
        "transport": is_transport_text(goods_lines) or is_transport_text(t),
        "passenger": is_passenger_text(goods_lines),
        # 进项/销项方向（文本兜底；有坐标时由 _resolve_buyer_seller_by_layout 覆盖）
        "direction": _direction_from_text(seller, buyer, buyer_keywords),
    }
    _apply_tax_free_rule(rec)
    return rec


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


def _apply_layout_fields(rec: dict, page, buyer_keywords,
                         buyer_taxids) -> None:
    """用页面坐标覆盖文本解析结果（金额三元组 / 购销方 / 方向）。

    这是红字票的**唯一**可行路径：数电红字票的文字层把「¥」符号单独
    定位、数字块散落在别处，纯文本顺序里既取不到负号也取不到配对，
    只能靠坐标。坐标结果只在通过「不含税+税额=合计」校验后才采用。
    """
    trio = _amount_trio_from_layout(page)
    if trio and trio[2] is not None:
        no_tax, tax, total = trio
        ok, _ = validate_amounts(
            {"amount_total": total, "amount_tax": tax,
             "amount_no_tax": no_tax})
        if ok:
            rec["amount_total"], rec["amount_tax"], rec["amount_no_tax"] = (
                total, tax, no_tax)
            rec["amount_source"] = "坐标"
    seller, buyer, direction = _resolve_buyer_seller_by_layout(
        page, buyer_keywords, buyer_taxids)
    if seller or buyer:
        if seller:
            rec["seller_name"] = seller
        if buyer:
            rec["buyer_name"] = buyer
        rec["direction"] = direction
        rec["party_source"] = "坐标"
    else:
        rec.setdefault("direction", "unknown")


def parse_invoice_pdf(pdf_path: Path,
                      buyer_keywords=DEFAULT_BUYER_KEYWORDS,
                      buyer_taxids=KNOWN_BUYER_TAXIDS) -> list[dict]:
    """逐页解析发票 PDF，返回发票页记录列表。

    一页一张发票（数电票/票据常态）；识别不出发票页时返回空列表。
    每条记录附 page_no / source_file / confidence / direction。
    票据记录额外带 is_ticket / ticket_kind 标记与按税法折算的可抵税额。

    confidence 判定（2026-10-26 修正）：旧实现只数「字段是否非空」，
    把 2026.00（日期年份）和 2.65e19（20 位发票号）都判成 high。
    现在先跑 validate_amounts()，不通过一律降为 low 并写 amount_check。
    """
    import fitz

    records: list[dict] = []
    try:
        doc = fitz.open(str(pdf_path))
    except Exception:
        return records
    try:
        for i in range(doc.page_count):
            page = doc[i]
            text = page.get_text() or ""
            if not is_invoice_page_text(text):
                continue
            rec = None
            is_ticket = is_ticket_page_text(text)
            if is_ticket:
                rec = parse_ticket_text(text)
            if rec is None:
                rec = parse_invoice_text(text, buyer_keywords, buyer_taxids)
                _apply_layout_fields(rec, page, buyer_keywords, buyer_taxids)
            else:
                seller, buyer, direction = _resolve_buyer_seller_by_layout(
                    page, buyer_keywords, buyer_taxids)
                if seller:
                    rec["seller_name"] = seller
                if buyer:
                    rec["buyer_name"] = buyer
                rec["direction"] = direction if direction != "unknown" else "in"
            rec.setdefault("direction", "unknown")
            _apply_tax_free_rule(rec)
            rec["page_no"] = i + 1
            rec["source_file"] = Path(pdf_path).name
            filled = sum(1 for k in ("invoice_no", "invoice_date", "seller_name",
                                     "amount_total", "amount_tax")
                         if rec.get(k))
            rec["confidence"] = "high" if filled >= 4 else (
                "medium" if filled >= 2 else "low")
            ok, reason = validate_amounts(rec)
            rec["amount_check"] = "" if ok else reason
            if not ok:
                rec["confidence"] = "low"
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
