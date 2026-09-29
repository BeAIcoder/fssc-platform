"""银行回单匹配模块 - receipt_matcher.py
=========================================

将「付款单下载工具」产出的付款记录（下载报告.json）与银行回单 PDF
进行匹配核对。匹配要求（业务确认口径）:

  1. 付款金额一致:    回单金额与记录申请付款金额相差 ≤ AMOUNT_TOLERANCE（默认0.01元）
  2. 付款人身份一致:  优先比对**付款账号**（记录汇出银行账号 vs 回单付款人账号，
     完整一致或后8位一致）——账号是账户唯一标识，可解决户名别名问题
     （如同一账号系统内叫「XX项目」、回单上叫「XX有限公司」）；
     账号缺失时回退**户名比对**（normalize_company_name 归一化后互相包含）

跨文件去重（v3.7 增补）:
  银行常把同一批交易导出成多个文件（付款回单/回单/汇总），回单号完全相同；
  切分阶段按回单号跨文件去重，避免同一笔被当成多笔导致全部落入「多候选」。

匹配结果分类:
  ✅ 一致                 金额一致 且 付款人身份一致（账号或户名）；
                          薪酬付款单按 类别+批次 分组求和后以组总额命中（备注注明构成）；
                          组内不同项目汇出账号不同时，组回单只附给**本单汇出账号
                          与回单付款账号一致**的那条，其余不串附
  ⚠️ 需复核-多候选         多笔回单同时满足金额+付款人一致，无法唯一确定
  ⚠️ 需复核-组内账号不一致  同组回单已找到，但本单汇出账号与回单付款账号不一致
                          （如中行/平安/建行回单互不相同），不附回单待人工确认
  ⚠️ 需复核-付款人待确认    金额一致，但记录缺汇出账户信息无法核对
  ⚠️ 金额一致-回单信息不全  金额一致，但回单侧付款人字段解析为空（需人工看原件）
  ❌ 金额一致-付款人不符    金额一致但付款人不符（警惕串户）
  ❌ 未找到回单            回单中不存在金额一致的记录
  ➖ 无需匹配-发票补录单    补录单无付款账号，业务上不做回单核对
  ➖ 无法比对-记录缺付款信息 记录无汇出账号/户名（非薪酬/补录单来源），金额也未命中
  ➖ 记录信息不足          旧版下载报告缺金额/账户字段，无法参与匹配

输出:
  {报告所在目录}/回单匹配/回单匹配报告.xlsx
  {报告所在目录}/回单匹配/已匹配/{单据编号}_{金额}元.pdf（命中的回单切片）

用法:
  python receipt_matcher.py --report output/download_payments/下载报告.json \
      --receipts-dir D:\\回单PDF目录
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from config import AMOUNT_TOLERANCE
from receipt_cutter import ReceiptCutter, ReceiptSlice
from utils.text_utils import normalize_company_name
from logger import log_console, log_error

# 匹配结果状态
ST_MATCHED = "一致"
ST_MULTI = "需复核-多候选"
ST_PAYER_UNKNOWN = "需复核-付款人待确认"
ST_PAYER_MISMATCH = "金额一致-付款人不符"
ST_RECEIPT_INCOMPLETE = "金额一致-回单信息不全"
ST_UNVERIFIABLE = "无法比对-记录缺付款信息"
ST_NO_MATCH_NEEDED = "无需匹配-发票补录单"
ST_UNMATCHED = "未找到回单"
ST_INSUFFICIENT = "记录信息不足"
# 薪酬组合并回单只认「本单汇出账号」，组内账号不一致的成员不附回单
ST_GROUP_ACCOUNT_MISMATCH = "需复核-组内账号不一致"


# ───────────────────────────── 数据模型 ─────────────────────────────

@dataclass
class PaymentEntry:
    """下载报告中的单条付款记录（匹配输入）。"""

    document_no: str
    project: str = ""
    business_source: str = ""
    title: str = ""
    amount: float = 0.0
    payee: str = ""
    outgoing_account_name: str = ""
    outgoing_bank_account: str = ""
    actual_pay_date: str = ""
    output_pdf: str = ""  # 付款单合并 PDF 路径（下载报告 output_pdf 字段，"匹配+合并"用）

    @classmethod
    def from_report_item(cls, item: dict) -> "PaymentEntry":
        """从下载报告条目构建。

        兼容旧版报告（v3.7 前无 amount/账户字段）：amount 缺失时从
        output_pdf 文件名兜底解析（{编号}_{来源}_{收款人}_{金额}元.pdf）。
        """
        output_pdf = str(item.get("output_pdf", "")).strip()
        amount = _to_float(item.get("amount"))
        if amount <= 0:
            amount = _amount_from_output_name(output_pdf)
        return cls(
            document_no=str(item.get("document_no", "")).strip(),
            project=str(item.get("project", "")).strip(),
            business_source=str(item.get("business_source", "")).strip(),
            title=str(item.get("title", "")).strip(),
            amount=amount,
            payee=str(item.get("payee", "")).strip(),
            outgoing_account_name=str(item.get("outgoing_account_name", "")).strip(),
            outgoing_bank_account=str(item.get("outgoing_bank_account", "")).strip(),
            actual_pay_date=str(item.get("actual_pay_date", "")).strip(),
            output_pdf=output_pdf,
        )


@dataclass
class MatchOutcome:
    """单条记录的匹配结果。"""

    entry: PaymentEntry
    status: str
    receipt_amount: float | None = None
    receipt_payer: str = ""
    receipt_payer_account: str = ""
    receipt_payee: str = ""
    receipt_date: str = ""
    receipt_source_pdf: str = ""
    matched_slice_pdf: str = ""
    match_note: str = ""
    candidates: list[dict] = field(default_factory=list)  # 金额一致的候选摘要
    # 命中切片的运行时引用（不序列化；"匹配+合并"时现场导出回单切片）
    receipt_slice: ReceiptSlice | None = None
    receipt_cutter: ReceiptCutter | None = None


# ───────────────────────────── 纯逻辑（可测试） ─────────────────────────────

def _to_float(v) -> float:
    """宽松转 float，失败返回 0.0。"""
    try:
        if v is None or v == "":
            return 0.0
        return float(str(v).replace(",", "").replace("¥", "").replace("￥", "").strip())
    except (ValueError, TypeError):
        return 0.0


def normalize_name(name: str) -> str:
    """账户名称归一化：去空白 + normalize_company_name 剥后缀/括号。"""
    return normalize_company_name(str(name or "").strip()).strip()


def name_matches(record_name: str, receipt_name: str) -> bool:
    """付款人账户名称一致性判断。

    归一化后互相包含即视为一致（银行户名常带「XX分行」等后缀差异，
    系统户名可能省略「有限公司」，互相包含是最稳的口径）。

    Args:
        record_name: 记录侧汇出账户名称。
        receipt_name: 回单侧付款人户名。

    Returns:
        是否一致；任一侧为空返回 False。
    """
    a, b = normalize_name(record_name), normalize_name(receipt_name)
    if not a or not b:
        return False
    return a in b or b in a


def account_matches(record_account: str, receipt_account: str) -> bool:
    """付款账号一致性判断（比户名更可靠）。

    完整账号一致，或后 8 位一致（银行导出常截断/补零）即视为同一账户。
    对「茶溪商业街项目」这类项目别名户名（同一账号不同户名）尤其有效。

    Args:
        record_account: 记录侧汇出银行账号。
        receipt_account: 回单侧付款人账号。

    Returns:
        是否一致；任一侧为空或长度不足返回 False。
    """
    a = "".join(ch for ch in str(record_account or "") if ch.isdigit())
    b = "".join(ch for ch in str(receipt_account or "") if ch.isdigit())
    if not a or not b:
        return False
    if a == b:
        return True
    # 尾 8 位兜底仅适用于"银行导出截断/补零"场景（两侧长度不同）：
    # 长度相同但内容不同 → 明确不是同一账户，拒绝尾号匹配
    # （同银行同批次开户的账号尾号可能碰撞，等长不同串判同户会串户误判）
    if len(a) == len(b):
        return False
    if len(a) < 8 or len(b) < 8:
        return False
    longer, shorter = (a, b) if len(a) > len(b) else (b, a)
    return longer.endswith(shorter) or a[-8:] == b[-8:]


def payer_identity_matches(entry: "PaymentEntry", slice_obj: ReceiptSlice) -> bool:
    """付款人身份一致性：账号优先，账号缺失时回退户名比对。

    账号是账户唯一标识，可解决户名别名问题（如同一账号在系统中
    叫「XX项目」、在银行回单上叫「XX有限公司」）。

    Args:
        entry: 付款记录。
        slice_obj: 回单切片。

    Returns:
        是否一致。
    """
    if entry.outgoing_bank_account and slice_obj.payer_account:
        return account_matches(entry.outgoing_bank_account, slice_obj.payer_account)
    return name_matches(entry.outgoing_account_name, slice_obj.payer)


def group_identity_matches(members: list["PaymentEntry"],
                           slice_obj: ReceiptSlice) -> bool:
    """薪酬组候选门槛：组内任一成员账号一致，否则任一户名一致。

    仅用于**筛出候选回单**——薪酬实际是一笔总额回单，系统内拆分为
    四项目 × 工资/公积金/个税/社保，单条金额在回单中不存在，须先按
    组总额圈定候选。候选是否可附到某条记录，由
    :func:`member_receipt_consistent` 按该条自己的汇出账号逐条判定
    （中行/平安/建行回单互不相同，不能串附）。

    Args:
        members: 组内付款记录列表。
        slice_obj: 回单切片。

    Returns:
        是否有任一成员的账号或户名与回单一致。
    """
    for m in members:
        if m.outgoing_bank_account and slice_obj.payer_account \
                and account_matches(m.outgoing_bank_account, slice_obj.payer_account):
            return True
    for m in members:
        if name_matches(m.outgoing_account_name, slice_obj.payer):
            return True
    return False


def member_receipt_consistent(entry: "PaymentEntry", slice_obj: ReceiptSlice) -> bool:
    """单条记录能否附这张回单：本单汇出账号优先，缺账号时回退户名。

    与单笔匹配同口径（账号是账户唯一标识）。同组内不同项目汇出账号
    不同（如中行5971 / 建行0354 / 建行0956），组回单只附给账号一致
    的那一条，避免把建行回单附到平安/中行记录的后面。

    Args:
        entry: 组内某条付款记录。
        slice_obj: 组命中的回单切片。

    Returns:
        是否可附。
    """
    if entry.outgoing_bank_account and slice_obj.payer_account:
        return account_matches(entry.outgoing_bank_account, slice_obj.payer_account)
    return name_matches(entry.outgoing_account_name, slice_obj.payer)


def _account_group_key(account: str) -> str:
    """账号分组键：取末 8 位（与 account_matches 的容差口径一致）。

    Args:
        account: 汇出账号原文。

    Returns:
        末 8 位；不足 8 位返回原文（空账号返回空串）。
    """
    acc = (account or "").strip()
    return acc[-8:] if len(acc) >= 8 else acc


def amounts_match(record_amount: float, receipt_amount: float,
                  tolerance: float = AMOUNT_TOLERANCE) -> bool:
    """金额一致性判断：差值绝对值 ≤ tolerance。"""
    return abs(record_amount - receipt_amount) <= tolerance


# ── 薪酬付款单分组求和匹配 ──
# 业务背景：薪酬实际是一笔总额回单，系统内拆分为 四个项目 × 工资/公积金/个税/社保
# 多条付款单。单条金额在回单中不存在，需按 类别+批次 分组求和后与回单总额匹配。

_SALARY_CATEGORY_PATTERNS = [
    ("公积金", re.compile(r"公积金")),
    ("个税", re.compile(r"个人所得税|个税")),
    ("社保", re.compile(r"社保")),
    ("工资", re.compile(r"工资")),
]

_SALARY_SOURCE = "薪酬付款单"
_INVOICE_SUPPLEMENT_SOURCE = "发票补录单"


def salary_category(title: str) -> str:
    """从薪酬付款单标题提取类别（公积金/个税/社保/工资）；未识别返回空串。"""
    for name, pat in _SALARY_CATEGORY_PATTERNS:
        if pat.search(str(title or "")):
            return name
    return ""


def salary_batch_key(document_no: str) -> str:
    """薪酬批次键：单据编号保留到日期段（同批申请编号前缀相同）。

    如 90000SA022608060005 / ...0006 / ...0007 同属批次 90000SA02260806。
    """
    return str(document_no or "")[:15]


def _amount_from_output_name(output_pdf: str) -> float:
    """从付款单 PDF 文件名兜底解析金额（旧版下载报告无 amount 字段）。

    文件名格式：{单据编号}_{业务来源}_{收款人}_{金额}元.pdf

    Args:
        output_pdf: 付款单 PDF 路径。

    Returns:
        金额；解析失败返回 0.0。
    """
    import re as _re
    m = _re.search(r"_([\d,]+(?:\.\d{1,2})?)元\.pdf$", str(output_pdf or ""))
    if not m:
        return 0.0
    return _to_float(m.group(1))


def load_records_from_report(report_path: Path) -> list[PaymentEntry]:
    """读取下载报告.json 为 PaymentEntry 列表。

    Args:
        report_path: 下载报告.json 路径。

    Returns:
        记录列表；文件缺失/解析失败抛异常或返回空列表（打印错误）。
    """
    report_path = Path(report_path)
    if not report_path.exists():
        log_error("回单匹配", f"下载报告不存在: {report_path}")
        return []
    try:
        items = json.loads(report_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        log_error("回单匹配", f"下载报告解析失败: {e}")
        return []
    return [PaymentEntry.from_report_item(it) for it in items if isinstance(it, dict)]


def _slice_identity(src: str, s: ReceiptSlice) -> tuple:
    """切片跨文件去重标识。

    银行常把同一批交易导出成多个文件（如「付款回单」「回单」「汇总」三份，
    回单号完全相同）。若不去重，同一笔会被当成多笔独立回单，
    导致匹配结果全部落入「多候选」。回单号为空时用
    金额+付款人+日期+付款账号 指纹兜底。
    """
    rno = (s.receipt_no or "").strip()
    if rno:
        return ("no", rno)
    return (
        "fp",
        round(s.amount, 2),
        (s.payer or "").strip(),
        (s.date or "").strip(),
        (s.payer_account or "").strip(),
    )


def slice_receipts(receipt_pdfs: list[Path]) -> list[tuple[str, ReceiptSlice, ReceiptCutter]]:
    """切分所有回单 PDF，返回 (源PDF路径, 切片, cutter) 列表。

    跨文件按回单号去重：同一回单号只保留第一次出现的文件
    （不同导出文件内容重复时不再重复计入）。

    cutter 保留引用以便后续 cut_and_save 导出切片区域。

    Args:
        receipt_pdfs: 回单 PDF 路径列表。

    Returns:
        (源PDF, ReceiptSlice, ReceiptCutter) 三元组列表。
    """
    triples: list[tuple[str, ReceiptSlice, ReceiptCutter]] = []
    seen: set[tuple] = set()
    dup_count = 0
    for pdf in receipt_pdfs:
        try:
            cutter = ReceiptCutter(str(pdf))
            slices = cutter.extract_all()
            kept = 0
            for s in slices:
                ident = _slice_identity(str(pdf), s)
                if ident in seen:
                    dup_count += 1
                    continue
                seen.add(ident)
                triples.append((str(pdf), s, cutter))
                kept += 1
            if slices:
                log_console(
                    f"  回单切分: {Path(pdf).name} → {len(slices)} 笔"
                    + (f"（去重后 {kept}）" if kept != len(slices) else ""),
                    "回单匹配",
                )
        except Exception as e:
            log_error(f"回单切分失败 ({Path(pdf).name})", e)
    if dup_count:
        log_console(f"  跨文件重复回单已去重: {dup_count} 笔", "回单匹配")
    return triples


def _find_group_receipt(
    triples: list[tuple[str, ReceiptSlice, ReceiptCutter]],
    used: set[tuple],
    amount: float,
    entry: PaymentEntry,
    tolerance: float,
) -> tuple[str, ReceiptSlice, ReceiptCutter, tuple] | None:
    """为（子）组找一张未占用的回单：金额一致 + 付款人身份一致。

    Args:
        triples: 回单切片三元组。
        used: 已占用切片 identity 集合。
        amount: （子）组合计金额。
        entry: 身份比对代表记录（同账号子组内任一条）。
        tolerance: 金额容差。

    Returns:
        (来源, 切片, 切刀, identity)；未命中返回 None。
    """
    for src, s, cutter in triples:
        ident = _slice_identity(src, s)
        if ident in used:
            continue
        if not amounts_match(amount, s.amount, tolerance):
            continue
        if not payer_identity_matches(entry, s):
            continue
        return src, s, cutter, ident
    return None


def match_records(
    entries: list[PaymentEntry],
    receipt_pdfs: list[Path],
    matched_dir: Path | None = None,
    tolerance: float = AMOUNT_TOLERANCE,
) -> list[MatchOutcome]:
    """执行匹配：逐条记录按 金额一致 + 付款人身份一致 找回单。

    分来源分流处理：
      - 发票补录单 → 无需匹配（补录单无付款账号，不做回单核对）
      - 薪酬付款单 → 按 类别+批次 分组求和，组总额与回单匹配
        （薪酬实际是一笔总额回单，系统内拆为 四项目 × 工资/公积金/个税/社保）
      - 其余来源 → 单笔匹配

    匹配命中的回单切片会被**占用**（used 集合），同一笔回单不会被
    分配给多条记录/多个分组，防止串用。

    Args:
        entries: 付款记录列表。
        receipt_pdfs: 回单 PDF 路径列表。
        matched_dir: 非 None 时将命中回单切片保存到该目录（合并匹配不导出）。
        tolerance: 金额容差。

    Returns:
        每条记录的 MatchOutcome 列表（顺序与 entries 一致）。
    """
    triples = slice_receipts(receipt_pdfs)

    if matched_dir is not None:
        matched_dir.mkdir(parents=True, exist_ok=True)

    used: set[tuple] = set()  # 已占用切片的 identity（防同一回单串用）

    outcomes: list[MatchOutcome] = []
    salary_group: dict[tuple, list[int]] = {}  # (类别, 批次) → outcomes 索引
    pending_salary: list[tuple[int, str, str]] = []  # (索引, 批次, payee) 类别待归属

    for entry in entries:
        # 发票补录单：补录单无付款账号，业务上不做回单核对
        if entry.business_source == _INVOICE_SUPPLEMENT_SOURCE:
            outcome = MatchOutcome(entry=entry, status=ST_NO_MATCH_NEEDED)
            outcomes.append(outcome)
            log_console(f"  [{outcome.status}] {entry.document_no}", "回单匹配")
            continue

        # 薪酬付款单：先占位（未匹配），组信息记录后统一分组求和
        if entry.business_source == _SALARY_SOURCE:
            cat = salary_category(entry.title)
            outcome = MatchOutcome(entry=entry, status=ST_UNMATCHED)
            outcome.match_note = "薪酬单等待分组求和"
            outcomes.append(outcome)
            batch = salary_batch_key(entry.document_no)
            if cat:
                gkey = (cat, batch)
                salary_group.setdefault(gkey, []).append(len(outcomes) - 1)
            else:
                # 类别识别失败（如断点跳过记录 title 兜底为来源名）：
                # 记录待归属，组构建完成后按「同批次同付款对象」归入
                pending_salary.append((len(outcomes) - 1, batch, entry.payee.strip()))
            continue

        outcome = _match_one(entry, triples, matched_dir, tolerance, used)
        outcomes.append(outcome)
        log_console(f"  [{outcome.status}] {entry.document_no}", "回单匹配")

    # ── 薪酬分组求和匹配 ──
    # 先把「类别识别失败」的待归属记录并入同批次同付款对象的组：
    # 同一批次（一批薪酬付款）拆分里，付款对象一致即同一类别
    # （实测：0006 断点跳过 title 兜底为来源名 → 掉组单条未找到，
    #   其 payee 与同批工资组一致，归入后正常命中组总额回单）。
    for p_idx, p_batch, p_payee in pending_salary:
        if not p_payee:
            continue
        candidates = [
            gkey for gkey, idxs in salary_group.items()
            if gkey[1] == p_batch
            and any(outcomes[i].entry.payee.strip() == p_payee for i in idxs)
        ]
        if len(candidates) == 1:
            gkey = candidates[0]
            salary_group[gkey].append(p_idx)
            outcomes[p_idx].match_note = "薪酬单等待分组求和"
            log_console(
                f"  薪酬单 {outcomes[p_idx].entry.document_no} 类别缺失，"
                f"按同批次同付款对象归入 {gkey[0]} 组", "回单匹配")

    for gkey, idxs in salary_group.items():
        category, batch = gkey
        remaining = list(idxs)

        # ① 先按「汇出账号」拆子组各配各的回单：不同项目可能各从自己的
        #    银行账号分别付款（中行/平安/建行回单互不相同），子组金额在
        #    回单中能独立找到时优先按账号精确匹配，防止组总额回单串附。
        buckets: dict[str, list[int]] = {}
        for i in remaining:
            key = _account_group_key(outcomes[i].entry.outgoing_bank_account)
            buckets.setdefault(key, []).append(i)

        for key, gidxs in buckets.items():
            if not key or len(buckets) == 1:
                continue  # 无账号信息或全组同一账号 → 交给 ② 走组总额
            subtotal = sum(outcomes[i].entry.amount for i in gidxs)
            rep = outcomes[gidxs[0]].entry
            hit = _find_group_receipt(triples, used, subtotal, rep, tolerance)
            if not hit:
                continue
            src, s, cutter, ident = hit
            used.add(ident)
            for i in gidxs:
                oc = outcomes[i]
                oc.status = ST_MATCHED
                _fill_receipt_info(oc, src, s, cutter)
                oc.match_note = (
                    f"合并匹配：{category} {len(gidxs)} 笔（汇出账号 "
                    f"{oc.entry.outgoing_bank_account}）合计 {subtotal:,.2f} 元 "
                    f"→ 回单号 {s.receipt_no or '无'}"
                    f"（{Path(src).name} P{s.page_idx + 1}）")
                oc.candidates = []
            log_console(f"  [一致-合并] {category} {len(gidxs)} 笔（账号 {key}）"
                        f"合计 {subtotal:,.2f} → {s.receipt_no or '无'}", "回单匹配")
            remaining = [i for i in remaining if i not in set(gidxs)]

        if not remaining:
            continue

        # ② 剩余记录按组总额找合并回单（薪酬实际常为「一笔总额、多单据分摊」）：
        #    回单只附给**汇出账号与回单一致**的记录，账号不同的记「需复核-组内
        #    账号不一致」并在备注写明该回单归属，不串附他行回单。
        total = sum(outcomes[i].entry.amount for i in remaining)
        members = [outcomes[i].entry for i in remaining]

        hit = None
        for src, s, c in triples:
            ident = _slice_identity(src, s)
            if ident in used:
                continue
            if not amounts_match(total, s.amount, tolerance):
                continue
            if not group_identity_matches(members, s):
                continue
            hit = (src, s, c, ident)
            break

        if hit:
            src, s, group_cutter, ident = hit
            used.add(ident)
            consistent = [i for i in remaining
                          if member_receipt_consistent(outcomes[i].entry, s)]
            inconsistent = [i for i in remaining if i not in set(consistent)]
            note_ok = (f"合并匹配：{category} {len(remaining)} 笔合计 {total:,.2f} 元 "
                       f"→ 回单号 {s.receipt_no or '无'}"
                       f"（{Path(src).name} P{s.page_idx + 1}）")
            for i in consistent:
                oc = outcomes[i]
                oc.status = ST_MATCHED
                _fill_receipt_info(oc, src, s, group_cutter)
                oc.match_note = note_ok
                oc.candidates = []
            for i in inconsistent:
                oc = outcomes[i]
                oc.status = ST_GROUP_ACCOUNT_MISMATCH
                _fill_receipt_info(oc, src, s, group_cutter)
                oc.match_note = (
                    f"同组（{category} {len(remaining)} 笔合计 {total:,.2f} 元）回单付款账号 "
                    f"{s.payer_account or '未知'}，本单汇出账号 "
                    f"{oc.entry.outgoing_bank_account or '无'} 与之不一致，未附回单；"
                    f"回单见 {Path(src).name} P{s.page_idx + 1}（回单号 "
                    f"{s.receipt_no or '无'}），请人工确认是否同一笔付款")
                oc.matched_slice_pdf = ""
                oc.candidates = []
            log_console(
                f"  [一致-合并] {category} {len(remaining)} 笔合计 {total:,.2f} → "
                f"{s.receipt_no or '无'}；其中 {len(consistent)} 条账号一致已附回单，"
                f"{len(inconsistent)} 条账号不一致转需复核", "回单匹配")
        else:
            for i in remaining:
                oc = outcomes[i]
                oc.match_note = (f"{category} 组 {len(remaining)} 笔合计 "
                                 f"{total:,.2f} 元未找到对应回单")
            log_console(f"  [未找到回单] {category} 组 {len(remaining)} 笔合计 "
                        f"{total:,.2f}", "回单匹配")

    return outcomes


def _match_one(
    entry: PaymentEntry,
    triples: list[tuple[str, ReceiptSlice, ReceiptCutter]],
    matched_dir: Path | None,
    tolerance: float,
    used: set[tuple] | None = None,
) -> MatchOutcome:
    """匹配单条记录。

    Args:
        entry: 付款记录。
        triples: 回单切片三元组。
        matched_dir: 非 None 时导出命中切片。
        tolerance: 金额容差。
        used: 已占用切片集合（防同一回单串用）；单笔命中时登记。
    """
    if not entry.document_no or entry.amount <= 0:
        return MatchOutcome(entry=entry, status=ST_INSUFFICIENT)

    # 记录侧无任何付款人线索（无汇出账号也无户名，如发票补录单）：
    # 无法核对付款人，金额命中只能提示人工确认，不应按"未找到回单"处理
    no_payer_info = not entry.outgoing_account_name and not entry.outgoing_bank_account

    # 第一层：金额一致候选（排除已被其他记录占用的切片，
    # 防两笔同金额记录命中同一张回单造成"串用"假阳性）
    amount_hits = [
        (src, s, c) for src, s, c in triples
        if amounts_match(entry.amount, s.amount, tolerance)
        and (used is None or _slice_identity(src, s) not in used)
    ]
    outcome = MatchOutcome(entry=entry, status=ST_UNMATCHED)
    outcome.candidates = [
        {"amount": s.amount, "payer": s.payer, "payee": s.payee,
         "date": s.date, "source_pdf": Path(src).name}
        for src, s, _ in amount_hits
    ]
    if not amount_hits:
        if no_payer_info:
            # 无付款人线索且金额未命中 → 无法有效比对
            outcome.status = ST_UNVERIFIABLE
        return outcome

    # 降级匹配：记录无付款人信息（旧版下载报告）时按金额命中数判定——
    # 唯一命中 → 一致（备注说明缺核对依据，建议重跑下载启用账号核对）；
    # 多命中 → 需复核-多候选（无法进一步消歧）。
    if no_payer_info:
        if len(amount_hits) == 1:
            src, s, cutter = amount_hits[0]
            if used is not None:
                used.add(_slice_identity(src, s))
            outcome.status = ST_MATCHED
            _fill_receipt_info(outcome, src, s, cutter)
            outcome.match_note = ("按金额唯一命中（该批下载报告无付款人字段，"
                                  "建议重跑下载以启用账号核对）")
            if matched_dir is not None:
                try:
                    out_pdf = matched_dir / f"{receipt_file_stem(entry)}.pdf"
                    cutter.cut_and_save(s, str(out_pdf))
                    outcome.matched_slice_pdf = str(out_pdf)
                except Exception as e:
                    log_error(f"保存回单切片失败 ({entry.document_no})", e)
            return outcome
        outcome.status = ST_MULTI
        src, s, cutter = amount_hits[0]
        _fill_receipt_info(outcome, src, s, cutter)
        outcome.match_note = "金额多命中且记录无付款人信息，无法消歧"
        return outcome

    # 第二层：付款人身份一致（账号优先，回退户名）
    name_hits = [
        (src, s, c) for src, s, c in amount_hits
        if payer_identity_matches(entry, s)
    ]

    if not name_hits:
        # 回单侧付款人信息缺失（解析不出账号与户名）：判「回单信息不全」而非「不符」，
        # 避免把"无从比对"误报成"串户"。需所有金额候选均缺付款人字段才可下此结论
        # （仅看首个候选会漏掉其余信息完整的候选）。
        all_incomplete = all(
            not s.payer.strip() and not s.payer_account.strip()
            for _, s, _ in amount_hits
        )
        if all_incomplete:
            outcome.status = ST_RECEIPT_INCOMPLETE
        elif not entry.outgoing_account_name and not entry.outgoing_bank_account:
            # 记录侧缺汇出账户信息，无法核对付款人
            outcome.status = ST_PAYER_UNKNOWN
        else:
            outcome.status = ST_PAYER_MISMATCH
        src, s, _ = amount_hits[0]
        _fill_receipt_info(outcome, src, s)
        return outcome

    if len(name_hits) > 1:
        # 多候选消歧：同一笔交易的不同银行镜像回单（一收一付，付方银行与
        # 收方银行各出一张，户名一致、账号相同、回单号不同）按
        # 「付款账号+收款账号+金额」归并——只有一组且付款账号与记录
        # 汇出账号一致时，判定为内部划转一收一付，不再标多候选。
        groups: dict[tuple, list[tuple[str, ReceiptSlice, ReceiptCutter]]] = {}
        for src, s, _c in name_hits:
            gkey = (s.payer_account.strip(), s.payee_account.strip(),
                    round(s.amount, 2))
            groups.setdefault(gkey, []).append((src, s, _c))
        if len(groups) == 1:
            (pa, pca, _amt), members = next(iter(groups.items()))
            if entry.outgoing_bank_account \
                    and account_matches(entry.outgoing_bank_account, pa):
                src, s, cutter = members[0]
                if used is not None:
                    for m_src, m_s, _mc in members:
                        used.add(_slice_identity(m_src, m_s))
                outcome.status = ST_MATCHED
                _fill_receipt_info(outcome, src, s, cutter)
                outcome.match_note = (
                    f"内部划转一收一付：付 {pa} → 收 {pca}"
                    f"（{len(members)} 张镜像回单归并）")
                log_console(f"  [一致-内部划转] {entry.document_no} "
                            f"{pa} → {pca}", "回单匹配")
                if matched_dir is not None:
                    try:
                        out_pdf = matched_dir / f"{receipt_file_stem(entry)}.pdf"
                        cutter.cut_and_save(s, str(out_pdf))
                        outcome.matched_slice_pdf = str(out_pdf)
                    except Exception as e:
                        log_error(f"保存回单切片失败 ({entry.document_no})", e)
                return outcome
        outcome.status = ST_MULTI
        src, s, _ = name_hits[0]
        _fill_receipt_info(outcome, src, s)
        return outcome

    src, s, cutter = name_hits[0]
    if used is not None:
        used.add(_slice_identity(src, s))
    outcome.status = ST_MATCHED
    _fill_receipt_info(outcome, src, s, cutter)
    if matched_dir is not None:
        try:
            out_pdf = matched_dir / f"{receipt_file_stem(entry)}.pdf"
            cutter.cut_and_save(s, str(out_pdf))
            outcome.matched_slice_pdf = str(out_pdf)
        except Exception as e:
            log_error(f"保存回单切片失败 ({entry.document_no})", e)
    return outcome


def _fill_receipt_info(outcome: MatchOutcome, src: str, s: ReceiptSlice,
                       cutter: ReceiptCutter | None = None) -> None:
    """将回单切片信息填入 outcome（含切片运行时引用，供"匹配+合并"导出）。"""
    outcome.receipt_amount = s.amount
    outcome.receipt_payer = s.payer
    outcome.receipt_payer_account = s.payer_account
    outcome.receipt_payee = s.payee
    outcome.receipt_date = s.date
    outcome.receipt_source_pdf = f"{Path(src).name}(P{s.page_idx + 1})"
    outcome.receipt_slice = s
    if cutter is not None:
        outcome.receipt_cutter = cutter


# ───────────────────────────── 匹配回单 × 付款单 合并 ─────────────────────────────


def receipt_file_stem(entry: "PaymentEntry") -> str:
    """回单切片/合并文件的名称主干：{单据编号}_{标题}_{金额}元。

    标题取自详情页权威标题（含业务主体与事项，如「…经办人乙关于茶溪
    2026年7月工资付款申请」），金额为该记录的申请付款金额——二者加上单据
    编号即可在文件夹里直接认出是哪笔业务，不必再回查报告（旧命名只有
    编号+金额，同金额多笔时分不清）。

    标题缺失时回退业务来源；仍为空则退回旧格式 {编号}_{金额}元。

    Args:
        entry: 付款记录。

    Returns:
        文件主干预（不含扩展名）。
    """
    from utils.ledger_utils import safe_filename

    no = re.sub(r'[\\/:*?"<>|]', "_", str(entry.document_no or "").strip())
    title = str(entry.title or "").strip()
    if title and title == str(entry.business_source or "").strip():
        title = ""  # 标题只是来源名（如「薪酬付款单」）时不含有效信息
    if not title:
        title = str(entry.business_source or "").strip()
    if not title:
        return f"{no}_{entry.amount:.2f}元"
    # safe_filename 契约不返回空串（空名返回 "_"），判空必须在调用之前
    title = safe_filename(title, max_len=60)
    return f"{no}_{title}_{entry.amount:.2f}元"


def export_matched_slice(outcome: MatchOutcome, out_dir: Path) -> Path | None:
    """导出 outcome 命中的回单切片为独立 PDF（"匹配+合并"用）。

    Args:
        outcome: 匹配结果（需含 receipt_slice/receipt_cutter 运行时引用）。
        out_dir: 切片输出目录。

    Returns:
        切片 PDF 路径；无切片引用或导出失败返回 None。
    """
    if outcome.receipt_slice is None or outcome.receipt_cutter is None:
        return None
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        out_pdf = out_dir / f"{receipt_file_stem(outcome.entry)}.pdf"
        outcome.receipt_cutter.cut_and_save(outcome.receipt_slice, str(out_pdf))
        return out_pdf if out_pdf.exists() else None
    except Exception as e:
        log_error(f"导出回单切片失败 ({outcome.entry.document_no})", e)
        return None


def _locate_payment_pdf(entry: PaymentEntry, download_root: Path | None) -> Path | None:
    """定位付款单合并 PDF：优先用报告 output_pdf，缺失时按单据编号回查。

    断点续跑跳过的记录 output_pdf 为空串（当时未重新下载），需在下载
    根目录按 `{单据编号}_*.pdf` 回查；排除回单匹配产物（切片/合并件）。

    Args:
        entry: 付款记录。
        download_root: 下载根目录（download_payments/）。

    Returns:
        付款单 PDF 路径；未找到返回 None。
    """
    if entry.output_pdf:
        p = Path(entry.output_pdf)
        if p.exists():
            return p
    if download_root is None or not download_root.exists():
        return None
    try:
        hits = [
            p for p in sorted(download_root.rglob(f"{entry.document_no}_*.pdf"))
            if "回单匹配" not in p.parts and "付款单+回单" not in p.name
        ]
        return hits[0] if hits else None
    except Exception as e:
        log_error(f"回查付款单 PDF 失败 ({entry.document_no})", e)
        return None


def merge_payment_with_receipt(entry: PaymentEntry, outcome: MatchOutcome,
                               out_dir: Path, slices_tmp: Path,
                               download_root: Path | None = None) -> Path | None:
    """将单条记录的付款单 PDF 与其命中回单切片按付款单号合并。

    输出：{out_dir}/{receipt_file_stem(entry)}_付款单+回单.pdf
    （付款单在前、回单附后；文件名含标题与金额，便于人工核对）。

    Args:
        entry: 付款记录（output_pdf 指向已下载合并 PDF，缺时按单据编号回查）。
        outcome: 匹配结果（需含切片引用）。
        out_dir: 合并输出目录。
        slices_tmp: 切片临时导出目录。
        download_root: 下载根目录（回查付款单用）。

    Returns:
        合并 PDF 路径；付款单缺失/无切片/合并失败返回 None。
    """
    payment_pdf = _locate_payment_pdf(entry, download_root)
    if payment_pdf is None:
        log_error("匹配合并", f"付款单 PDF 不存在: {entry.output_pdf!r} 且回查失败")
        return None
    slice_pdf = export_matched_slice(outcome, slices_tmp)
    if slice_pdf is None:
        log_error("匹配合并", f"{entry.document_no} 无回单切片可合并")
        return None
    try:
        from utils.pdf_utils import merge_pdfs as _merge_pdfs_util
        out_dir.mkdir(parents=True, exist_ok=True)
        out_pdf = out_dir / f"{receipt_file_stem(entry)}_付款单+回单.pdf"
        ok, _pages = _merge_pdfs_util([payment_pdf, slice_pdf], out_pdf)
        return out_pdf if ok else None
    except Exception as e:
        log_error(f"合并失败 ({entry.document_no})", e)
        return None


def merge_all_matched(outcomes: list[MatchOutcome], out_dir: Path,
                      download_root: Path | None = None) -> dict:
    """批量：一致记录的回单切片与付款单合并（按付款单号命名）。

    业务约定：**发票补录单不合并**（无回单核对环节，显式排除）。

    Args:
        outcomes: 匹配结果列表。
        out_dir: 合并输出目录（如 回单匹配/已合并/）。
        download_root: 下载根目录（断点续跑记录的付款单回查用）。

    Returns:
        统计 {"merged": n, "skipped": m, "files": [路径...]}。
    """
    slices_tmp = out_dir.parent / "_切片临时"
    merged: list[str] = []
    skipped: list[str] = []
    for oc in outcomes:
        entry = oc.entry
        if entry.business_source == _INVOICE_SUPPLEMENT_SOURCE:
            skipped.append(f"{entry.document_no}(发票补录单不合并)")
            continue
        if oc.status != ST_MATCHED:
            skipped.append(f"{entry.document_no}({oc.status})")
            continue
        result = merge_payment_with_receipt(entry, oc, out_dir, slices_tmp,
                                            download_root=download_root)
        if result is not None:
            merged.append(str(result))
        else:
            skipped.append(f"{entry.document_no}(合并失败)")
    # 清理切片临时目录
    try:
        import shutil
        if slices_tmp.exists():
            shutil.rmtree(slices_tmp, ignore_errors=True)
    except Exception:
        pass
    log_console(f"  付款单+回单合并完成: 成功 {len(merged)}，跳过 {len(skipped)}",
                "回单匹配")
    return {"merged": len(merged), "skipped": len(skipped), "files": merged}


# ───────────────────────────── 报告输出 ─────────────────────────────

_HEADERS = [
    "单据编号", "项目", "业务来源", "标题",
    "记录金额", "回单金额", "金额一致",
    "记录汇出账号", "回单付款账号", "账号一致",
    "记录汇出账户名称", "回单付款人", "付款人一致",
    "记录收款人", "回单收款人",
    "回单日期", "回单来源", "匹配结果", "备注", "匹配回单文件",
]

_STATUS_FILL = {
    ST_MATCHED: "C6EFCE",           # 绿
    ST_MULTI: "FFEB9C",             # 黄
    ST_PAYER_UNKNOWN: "FFEB9C",     # 黄
    ST_RECEIPT_INCOMPLETE: "FFEB9C",  # 黄（回单侧信息缺失，需人工核对）
    ST_GROUP_ACCOUNT_MISMATCH: "FFEB9C",  # 黄（组回单账号与本单不一致，不附回单）
    ST_PAYER_MISMATCH: "FFC7CE",    # 红
    ST_UNMATCHED: "FFC7CE",         # 红
    ST_UNVERIFIABLE: "D9D9D9",      # 灰（记录本身缺付款信息，无法比对）
    ST_NO_MATCH_NEEDED: "D9D9D9",   # 灰（发票补录单不做回单核对）
    ST_INSUFFICIENT: "D9D9D9",      # 灰
}


def generate_xlsx_report(outcomes: list[MatchOutcome], out_path: Path) -> bool:
    """生成回单匹配报告 xlsx。

    Args:
        outcomes: 匹配结果列表。
        out_path: 输出 xlsx 路径。

    Returns:
        是否成功。
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment
        from openpyxl.utils import get_column_letter
    except ImportError:
        log_error("回单匹配报告", "缺少 openpyxl，无法生成报告")
        return False

    wb = Workbook()
    ws = wb.active
    ws.title = "回单匹配"

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="4472C4")
    center = Alignment(horizontal="center", vertical="center")

    for col, h in enumerate(_HEADERS, 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
    ws.freeze_panes = "A2"

    for r, oc in enumerate(outcomes, 2):
        e = oc.entry
        amount_ok = amounts_match(e.amount, oc.receipt_amount) if oc.receipt_amount else False
        payer_ok = name_matches(e.outgoing_account_name, oc.receipt_payer) \
            if oc.receipt_payer else False
        acct_ok = account_matches(e.outgoing_bank_account, oc.receipt_payer_account) \
            if oc.receipt_payer_account else False
        row = [
            e.document_no, e.project, e.business_source, e.title,
            e.amount if e.amount else "",
            oc.receipt_amount if oc.receipt_amount is not None else "",
            "是" if amount_ok else "",
            e.outgoing_bank_account, oc.receipt_payer_account,
            "是" if acct_ok else "",
            e.outgoing_account_name, oc.receipt_payer,
            "是" if payer_ok else "",
            e.payee, oc.receipt_payee,
            oc.receipt_date, oc.receipt_source_pdf, oc.status,
            oc.match_note, oc.matched_slice_pdf,
        ]
        for c, v in enumerate(row, 1):
            ws.cell(row=r, column=c, value=v)
        status_cell = ws.cell(row=r, column=18)
        fill = _STATUS_FILL.get(oc.status)
        if fill:
            status_cell.fill = PatternFill("solid", fgColor=fill)

    widths = [20, 16, 14, 24, 13, 13, 9, 20, 20, 9, 30, 30, 9, 24, 24, 12, 24, 20, 36, 40]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out_path))
    return True


def print_summary(outcomes: list[MatchOutcome]) -> dict:
    """打印汇总并返回统计字典。"""
    counter: dict[str, int] = {}
    for oc in outcomes:
        counter[oc.status] = counter.get(oc.status, 0) + 1

    log_console("  回单匹配汇总:", "回单匹配")
    for status in [ST_MATCHED, ST_MULTI, ST_PAYER_UNKNOWN, ST_RECEIPT_INCOMPLETE,
                   ST_GROUP_ACCOUNT_MISMATCH, ST_PAYER_MISMATCH, ST_UNMATCHED,
                   ST_UNVERIFIABLE, ST_NO_MATCH_NEEDED, ST_INSUFFICIENT]:
        if counter.get(status):
            log_console(f"    {status}: {counter[status]} 条", "回单匹配")
    return counter


# ───────────────────────────── CLI ─────────────────────────────

def collect_receipt_pdfs(receipts_dir: Path) -> list[Path]:
    """收集回单目录下的 PDF。

    只收集顶层 PDF，**不递归子目录**：回单目录常与下载产物（download_payments/、
    payments_tmp/）同级，递归会把程序自己产出的合并 PDF 当成回单解析
    （那些 PDF 无银行回单文本层，解析出的切片字段全空，污染匹配结果）。

    Args:
        receipts_dir: 回单目录。

    Returns:
        顶层 PDF 路径列表（按名称排序）。
    """
    if not receipts_dir.exists():
        log_error("回单匹配", f"回单目录不存在: {receipts_dir}")
        return []
    return sorted(p for p in receipts_dir.glob("*.pdf") if p.is_file())


def main() -> None:
    parser = argparse.ArgumentParser(
        description="银行回单匹配（金额一致 + 付款人账户名称一致）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--report", required=True,
                        help="下载报告.json 路径（付款单下载工具产出）")
    parser.add_argument("--receipts-dir", required=True,
                        help="银行回单 PDF 目录（递归收集）")
    parser.add_argument("--tolerance", type=float, default=AMOUNT_TOLERANCE,
                        help=f"金额容差（默认 {AMOUNT_TOLERANCE}）")
    parser.add_argument("--merge", action="store_true", default=False,
                        help="匹配后把回单与付款单 PDF 按付款单号合并"
                             "（发票补录单不合并，输出到 回单匹配/已合并/）")
    args = parser.parse_args()

    report_path = Path(args.report)
    out_root = report_path.parent / "回单匹配"
    matched_dir = out_root / "已匹配"

    entries = load_records_from_report(report_path)
    if not entries:
        log_console("下载报告为空或不存在，无记录可匹配", "回单匹配")
        return

    receipt_pdfs = collect_receipt_pdfs(Path(args.receipts_dir))
    log_console(f"记录 {len(entries)} 条，回单 PDF {len(receipt_pdfs)} 个", "回单匹配")
    if not receipt_pdfs:
        log_console("回单目录无 PDF，退出", "回单匹配")
        return

    outcomes = match_records(entries, receipt_pdfs, matched_dir=matched_dir,
                             tolerance=args.tolerance)
    report_xlsx = out_root / "回单匹配报告.xlsx"
    ok = generate_xlsx_report(outcomes, report_xlsx)
    print_summary(outcomes)
    if ok:
        log_console(f"报告已生成: {report_xlsx}", "回单匹配")
        log_console(f"已匹配回单切片: {matched_dir}", "回单匹配")

    if args.merge:
        merge_stats = merge_all_matched(
            outcomes, out_root / "已合并",
            download_root=report_path.parent,
        )
        log_console(f"付款单+回单已合并 {merge_stats['merged']} 条 → "
                    f"{out_root / '已合并'}", "回单匹配")


if __name__ == "__main__":
    main()
