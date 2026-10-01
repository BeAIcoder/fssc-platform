"""
加权匹配引擎 - match_engine.py
===============================
五维度加权评分引擎，将台账付款记录与银行回单PDF切片进行智能匹配。

匹配维度与权重（可配置）:
  1. 金额精确度 (30分)  - 相对误差越小分越高
  2. 日期接近度 (25分)  - 同天满分，7天内高分，逐级衰减
  3. 收款人匹配 (25分)  - 完全匹配 > 模糊包含 > 去后缀包含 > 编辑距离
  4. 收款账号匹配 (10分) - 后4位一致即给分
  5. 汇出账号匹配 (10分) - 完全匹配给满分

用法:
  from match_engine import WeightedMatchEngine, MatchResult
  engine = WeightedMatchEngine()
  results = engine.match(records, receipt_pdfs)
"""

import os
import re
import json
from pathlib import Path
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from receipt_cutter import ReceiptCutter, ReceiptSlice
from ledger_reader import PaymentRecord
from utils.text_utils import normalize_company_name
import config
from logger import log_error, log_console


# ── 项目路径（统一从 config.py 读取） ──
RECEIPT_DIR = config.RECEIPT_DIR
TMP_EXTRACT_DIR = config.TMP_EXTRACT_DIR
MATCH_DIR = config.MATCH_DIR

# ── 中行/建行回单文件名清单（从 receipt_files.json 加载，避免硬编码真实文件名；
#    两组均不在 _tmp_extract 里）──
def _load_receipt_files() -> dict:
    """从 receipt_files.json 加载回单文件名清单，文件不存在则返回空字典。"""
    _cfg_path = Path(__file__).resolve().parent / "receipt_files.json"
    if _cfg_path.exists():
        try:
            with open(_cfg_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            log_error("加载回单文件配置失败", e)
            pass
    return {}

_receipt_cfg = _load_receipt_files()
# 中行回单
BOC_RECEIPT_FILES = [RECEIPT_DIR / n
                     for n in _receipt_cfg.get("boc_receipt_files", [])]
# 建行回单
CCB_RECEIPT_FILES = [RECEIPT_DIR / n
                     for n in _receipt_cfg.get("ccb_receipt_files", [])]

# ── 银行账号到收款银行标识映射（从 bank_accounts.json 加载，避免硬编码真实账号）──
import json as _json

def _load_bank_accounts():
    """从 bank_accounts.json 加载银行账号映射，文件不存在则返回空映射。"""
    _cfg_path = Path(__file__).resolve().parent / "bank_accounts.json"
    if _cfg_path.exists():
        try:
            with open(_cfg_path, "r", encoding="utf-8") as f:
                return _json.load(f)
        except Exception as e:
            log_error("加载银行账号配置失败", e)
            pass
    return {}

_bank_cfg = _load_bank_accounts()
ACCOUNT_TO_BANK = _bank_cfg.get("account_to_bank", {})
BANK_TO_ACCOUNT = _bank_cfg.get("bank_to_account", {})

# ───────────────────────────── 数据模型 ─────────────────────────────

@dataclass
class ScoreDetail:
    """评分明细"""
    amount_score: float = 0.0       # 金额分 (满分30)
    date_score: float = 0.0         # 日期分 (满分25)
    payee_score: float = 0.0        # 收款人分 (满分25)
    account_score: float = 0.0      # 收款账号分 (满分10)
    bank_score: float = 0.0         # 汇出账号分 (满分10)
    total: float = 0.0              # 总分 (满分100)

    def to_dict(self) -> dict:
        return {
            "amount_score": round(self.amount_score, 1),
            "date_score": round(self.date_score, 1),
            "payee_score": round(self.payee_score, 1),
            "account_score": round(self.account_score, 1),
            "bank_score": round(self.bank_score, 1),
            "total": round(self.total, 1),
        }


@dataclass
class CandidateMatch:
    """候选匹配项"""
    slice_obj: ReceiptSlice
    source_pdf: str
    score: ScoreDetail


@dataclass
class MatchResult:
    """单条记录的匹配结果"""
    record: PaymentRecord
    status: str                          # matched / multi_candidate / unmatched / no_pdf
    best_score: float = 0.0
    best_slice: Optional[ReceiptSlice] = None
    best_source_pdf: str = ""
    score_detail: Optional[ScoreDetail] = None
    candidates: list[CandidateMatch] = field(default_factory=list)
    output_pdf: str = ""
    note: str = ""
    split_total: float = 0.0             # 拆单匹配时多笔回单合计金额
    split_count: int = 0                 # 拆单匹配时回单笔数

    def to_dict(self) -> dict:
        result = {
            **self.record.to_dict(),
            "match_status": self.status,
            "match_score": round(self.best_score, 1),
            "match_note": self.note,
            "output_pdf": self.output_pdf,
            "source_pdf": self.best_source_pdf,
        }
        if self.score_detail:
            result.update({
                f"score_{k}": v for k, v in self.score_detail.to_dict().items()
            })
        if self.best_slice:
            # 拆单匹配时用合计金额替代首笔金额
            display_amount = self.split_total if self.split_total > 0 else self.best_slice.amount
            result.update({
                "matched_amount": display_amount,
                "matched_payer": self.best_slice.payer,
                "matched_payee": self.best_slice.payee,
                "matched_date": self.best_slice.date,
                "matched_receipt_no": self.best_slice.receipt_no,
                "matched_remark": self.best_slice.remark,
            })
        if self.split_count > 0:
            result["split_count"] = self.split_count
            result["split_total"] = self.split_total
        return result


# ───────────────────────────── 匹配引擎 ─────────────────────────────

class WeightedMatchEngine:
    """加权匹配引擎"""

    # 默认权重
    DEFAULT_WEIGHTS = {
        "amount": 30,
        "date": 25,
        "payee": 25,
        "account": 10,
        "bank": 10,
    }

    # 匹配阈值
    DEFAULT_THRESHOLD = 60.0
    # 多候选判定：次高分与最高分差距在此范围内视为多候选
    MULTI_CANDIDATE_GAP = 10.0

    def __init__(
        self,
        weights: dict | None = None,
        threshold: float | None = None,
        date_window: int = 45,
        amount_tolerance_ratio: float = 0.05,
    ):
        """
        Args:
            weights: 各维度权重字典 {"amount":30, "date":25, ...}
            threshold: 匹配成功的最低总分（0-100），默认60
            date_window: 日期匹配的最大窗口（天），默认45
            amount_tolerance_ratio: 金额宽容差比例，默认5%
        """
        self.weights = weights or self.DEFAULT_WEIGHTS
        self.threshold = threshold or self.DEFAULT_THRESHOLD
        self.date_window = date_window
        self.amount_tolerance_ratio = amount_tolerance_ratio

        # 回单金额索引: {account: {amount_key: [(pdf_path, slice), ...]}}
        self.amount_index: dict[str, dict[str, list[tuple[str, ReceiptSlice]]]] = {}
        # 反向索引: {id(slice): pdf_path}（P2-11，build_index 末构建，O(1) 反查来源PDF）
        self._slice_source: dict[int, str] = {}
        self._built = False

    # ── 收集回单PDF ──

    @staticmethod
    def collect_all_pdfs() -> dict[str, list[str]]:
        """
        收集所有银行回单PDF，按账号分组。

        Returns:
            {account_number: [pdf_path, ...]}
        """
        pdfs: dict[str, list[str]] = {}

        # 平安银行 PDF（在 _tmp_extract 子目录中）
        if TMP_EXTRACT_DIR.exists():
            for d in TMP_EXTRACT_DIR.iterdir():
                if not d.is_dir():
                    continue
                # 目录名格式: 账号_xxx 或类似
                parts = d.name.split("_")
                account = parts[0] if parts else d.name
                for f in d.iterdir():
                    if f.suffix.lower() == ".pdf":
                        pdfs.setdefault(account, []).append(str(f))

        # 中行回单
        for f in BOC_RECEIPT_FILES:
            if f.exists():
                pdfs.setdefault(BANK_TO_ACCOUNT.get("BOC", ""), []).append(str(f))

        # 建行回单
        for f in CCB_RECEIPT_FILES:
            if f.exists():
                # 从文件名提取账号
                basename = f.name
                if "0354" in basename:
                    pdfs.setdefault(BANK_TO_ACCOUNT.get("CCB0354", ""), []).append(str(f))
                elif "0956" in basename:
                    pdfs.setdefault(BANK_TO_ACCOUNT.get("CCB0956", ""), []).append(str(f))

        return pdfs

    # ── 建索引 ──

    def build_index(self, pdfs: dict[str, list[str]] | None = None, verbose: bool = True) -> None:
        """
        解析所有回单PDF并建立金额索引。

        ⚠️ 关键：只索引付款回单（借方/付款人回单），排除收款回单（贷方/收款人回单）。
        台账记录的是"示例付款给别人"，对应的银行回单应该是"借方回单"（付款人回单）。
        收款回单（贷方回单）是"别人付款给示例"，与付款台账无关，混入索引会导致错误匹配。

        Args:
            pdfs: {account: [pdf_paths]}，如果为None则自动收集
            verbose: 是否打印进度
        """
        if pdfs is None:
            pdfs = self.collect_all_pdfs()

        if verbose:
            print(f"\n  📚 建立回单金额索引 ({len(pdfs)} 个账号)...")

        self.amount_index.clear()

        # 统计过滤情况
        total_slices = 0
        credit_filtered = 0
        debit_indexed = 0
        unknown_indexed = 0

        for account, pdf_list in pdfs.items():
            account_index: dict[str, list[tuple[str, ReceiptSlice]]] = {}
            for pdf_path in pdf_list:
                try:
                    cutter = ReceiptCutter(pdf_path)
                    slices = cutter.extract_all()
                    pdf_credit = 0
                    pdf_debit = 0
                    pdf_unknown = 0
                    for s in slices:
                        total_slices += 1
                        if s.amount <= 0:
                            continue

                        # 方向过滤：排除收款回单（贷方/收款人回单）
                        if s.is_credit:
                            credit_filtered += 1
                            pdf_credit += 1
                            continue

                        key = f"{s.amount:.2f}"
                        account_index.setdefault(key, []).append((pdf_path, s))

                        if s.is_debit:
                            debit_indexed += 1
                            pdf_debit += 1
                        else:
                            unknown_indexed += 1
                            pdf_unknown += 1

                    cutter.close()
                    if verbose:
                        print(f"      账号 {account}: {os.path.basename(pdf_path)} → "
                              f"{len(slices)} 笔 (付款{pdf_debit}/收款{pdf_credit}/未知{pdf_unknown})")
                except Exception as e:
                    log_error("回单PDF读取", f"{os.path.basename(pdf_path)}: {e}")

            self.amount_index[account] = account_index
            total_items = sum(len(v) for v in account_index.values())
            if verbose:
                print(f"      📊 账号 {account}: 合计 {total_items} 笔付款回单, {len(account_index)} 个不同金额")

        if verbose:
            print(f"\n  📊 索引统计: 总回单{total_slices}笔 → "
                  f"付款{debit_indexed}笔(已索引) / 收款{credit_filtered}笔(已排除) / 未知{unknown_indexed}笔(已索引)")

        # 反向索引：切片对象 → 来源PDF（P2-11，替代匹配后处理的四层嵌套遍历）
        self._slice_source = {
            id(s): pdf_path
            for acc_idx in self.amount_index.values()
            for entries in acc_idx.values()
            for pdf_path, s in entries
        }

        self._built = True

    # ── 名称清理 ──

    @staticmethod
    def _clean_name(name: str) -> str:
        """清理名称用于模糊匹配——委托给统一的 normalize_company_name"""
        return normalize_company_name(name)

    # ── 评分方法 ──

    def _score_amount(self, ledger_amount: float, receipt_amount: float) -> float:
        """
        金额评分 (满分30)。
        相对误差：1 - min(|差值| / 台账金额, 1.0)
        """
        if ledger_amount <= 0:
            return 30.0 if receipt_amount == 0 else 0.0

        error_ratio = min(abs(ledger_amount - receipt_amount) / ledger_amount, 1.0)
        return max(0.0, (1.0 - error_ratio) * self.weights["amount"])

    def _score_date(self, ledger_date_str: str, receipt_date_str: str) -> float:
        """
        日期接近度评分 (满分25)。
        ≤1天 = 满分, ≤3天 = 80%, ≤7天 = 60%, ≤15天 = 30%, ≤45天 = 10%, >45天 = 0
        """
        max_score = self.weights["date"]

        ld = self._parse_date(ledger_date_str)
        rd = self._parse_date(receipt_date_str)
        if ld is None or rd is None:
            # 有一方无日期，给一半分
            return max_score * 0.3

        diff_days = abs((ld - rd).days)

        if diff_days <= 1:
            return max_score
        elif diff_days <= 3:
            return max_score * 0.8
        elif diff_days <= 7:
            return max_score * 0.6
        elif diff_days <= 15:
            return max_score * 0.3
        elif diff_days <= self.date_window:
            return max_score * 0.1
        else:
            return 0.0

    def _score_payee(self, ledger_name: str, receipt_name: str) -> float:
        """
        收款人名称匹配评分 (满分25)。
        完全一致 → 25
        清理后完全一致 → 22
        清理后互相包含 → 18
        原始互相包含 → 15
        编辑距离高相似 → 8
        不匹配 → 0
        """
        max_score = self.weights["payee"]

        if not ledger_name or not receipt_name:
            return 0.0

        ln = ledger_name.strip()
        rn = receipt_name.strip()

        # 完全一致
        if ln == rn:
            return max_score

        # 清理后完全一致
        cln = self._clean_name(ln)
        crn = self._clean_name(rn)
        if cln and crn and cln == crn:
            return max_score * 0.88  # 22分

        # 清理后互相包含
        if cln and crn:
            if cln in crn or crn in cln:
                return max_score * 0.72  # 18分

        # 原始互相包含
        if ln in rn or rn in ln:
            return max_score * 0.6  # 15分

        # 编辑距离相似度（针对拼写差异）
        similarity = self._edit_distance_similarity(cln, crn)
        if similarity > 0.6:
            return max_score * 0.32  # 8分

        return 0.0

    def _score_account(self, ledger_account: str, receipt_account: str) -> float:
        """
        收款账号匹配评分 (满分10)。
        完全匹配 → 10
        后6位匹配（仅两侧等长时）→ 8
        后4位匹配已移除：尾4位碰撞概率高（同银行同批次开户），
        6分足以把错误候选推过及格阈值，造成误配。
        不匹配 → 0
        """
        max_score = self.weights["account"]

        if not ledger_account or not receipt_account:
            return 0.0

        la = str(ledger_account).strip().replace(" ", "")
        ra = str(receipt_account).strip().replace(" ", "")

        if la == ra:
            return max_score

        # 尾号匹配仅允许两侧等长（截断/补零场景已由完全匹配外的
        # endswith 兜底覆盖不到此处，等长不同串的尾号相同大概率是碰撞）
        if len(la) == len(ra) and len(la) >= 6:
            if la[-6:] == ra[-6:]:
                return max_score * 0.8

        return 0.0

    def _score_bank(self, ledger_account: str, receipt_account: str) -> float:
        """汇出银行账号匹配评分 (满分10)"""
        max_score = self.weights["bank"]

        if not ledger_account:
            return 0.0

        # 如果 receipt_account 是 PDF 记录的账号（即汇出银行账号），完全匹配给满分
        la = str(ledger_account).strip()
        ra = str(receipt_account).strip() if receipt_account else ""

        if la == ra:
            return max_score

        return 0.0

    # ── 综合评分 ──

    def _score_pdf_date_proximity(self, ledger_date_str: str, pdf_path: str) -> float:
        """
        P3: 计算回单所属PDF文件的日期与台账付款日期的接近度，返回额外加分。

        PDF文件名格式: YYYYMMDD_HHMM_xxx_<账号>.pdf
        如: 20260306_2101_001_账号.pdf

        加分策略: ≤7天→+3, ≤15天→+2, ≤30天→+1, >30天→0
        跨月重叠的PDF通常差30-60天，日期更接近的+3分自动胜出。
        """
        if not ledger_date_str:
            return 0.0
        basename = os.path.basename(pdf_path)
        match = re.match(r"(\d{8})", basename)
        if not match:
            return 0.0
        pdf_date = self._parse_date(match.group(1))
        ledger_date = self._parse_date(ledger_date_str)
        if not pdf_date or not ledger_date:
            return 0.0
        diff = abs((ledger_date - pdf_date).days)
        if diff <= 7:
            return 3.0
        elif diff <= 15:
            return 2.0
        elif diff <= 30:
            return 1.0
        return 0.0

    def _score(self, record: PaymentRecord, slice_obj: ReceiptSlice,
               source_pdf: str = "") -> ScoreDetail:
        """对一条台账记录和一个回单切片进行综合评分。

        P3: source_pdf 用于 PDF 日期权重，辅助消歧跨月重复回单。
        """
        sd = ScoreDetail()

        sd.amount_score = self._score_amount(record.amount, slice_obj.amount)
        sd.date_score = self._score_date(record.actual_payment_date, slice_obj.date)
        sd.payee_score = self._score_payee(record.payee_name, slice_obj.payee)
        sd.account_score = self._score_account(
            record.incoming_bank_account,
            slice_obj.payee_account or extract_account_from_slice(slice_obj),
        )
        sd.bank_score = self._score_bank(record.outgoing_bank_account, slice_obj.payer_account)

        # P3: PDF 日期权重 — 回单所属 PDF 的日期越接近台账付款日期，额外加分
        if source_pdf:
            pdf_bonus = self._score_pdf_date_proximity(
                record.actual_payment_date, source_pdf
            )
            sd.payee_score = min(sd.payee_score + pdf_bonus, self.weights["payee"])

        sd.total = sd.amount_score + sd.date_score + sd.payee_score + sd.account_score + sd.bank_score
        return sd

    def _try_split_match(
        self, record: PaymentRecord,
        account_index: dict[str, list[tuple[str, ReceiptSlice]]],
        account: str,
        max_splits: int = 10,
    ) -> Optional[MatchResult]:
        """
        P2 拆单匹配：尝试用多笔回单金额之和匹配台账金额。

        适用场景：一笔付款在银行侧拆为多笔回单（如大额分多次转账）。
        策略：
          1. 收集该账号中所有 ≤ 台账金额 的回单切片
          2. 按金额降序排列
          3. 贪心搜索：从最大金额开始，尝试用 2-5 笔回单金额之和逼近目标
          4. 如果和数误差 ≤ 台账金额 × 0.5%，认为匹配成功
        """
        target = record.amount
        if target <= 0 or len(account_index) < 2:
            return None

        # 按金额收集所有 ≤target 的切片
        all_candidates: list[ReceiptSlice] = []
        for amt_key, entries in account_index.items():
            for pdf_path, s in entries:
                if 0 < s.amount <= target:
                    all_candidates.append(s)

        if len(all_candidates) < 2:
            return None

        # 🔒 严格收款人过滤：拆单组合中每笔回单都必须与台账收款人匹配
        #    防止把无关回单拼凑在一起
        payee_filtered = [
            s for s in all_candidates
            if self._score_payee(record.payee_name, s.payee) >= 15
        ]
        # 也尝试用申请人名匹配（个人报销场景）
        if not payee_filtered and record.applicant:
            payee_filtered = [
                s for s in all_candidates
                if self._score_payee(record.applicant, s.payee) >= 15
            ]

        # 如果没有匹配收款人的回单，放弃拆单匹配
        if not payee_filtered:
            return None

        all_candidates = payee_filtered

        # 按金额降序
        all_candidates.sort(key=lambda s: s.amount, reverse=True)

        # 限制候选人数量，避免回溯爆炸（最多取30个最大金额的）
        if len(all_candidates) > 30:
            all_candidates = all_candidates[:30]

        # 贪心回溯搜索：限制每笔组合 ≤ 5 笔，总共尝试 ≤ 5000 次
        best_combo: list[ReceiptSlice] = []
        best_error = float('inf')
        trials = [0]  # 用列表避免 nonlocal 作用域问题

        def backtrack(start: int, selected: list[ReceiptSlice], cur_sum: float) -> bool:
            nonlocal best_combo, best_error
            n = len(selected)

            error = abs(cur_sum - target) / target
            # 找到近似匹配：误差 ≤ 0.5%
            if error < 0.005:
                best_combo = list(selected)
                best_error = error
                return True  # 找到就停
            # 记录最优结果
            if error < best_error and n >= 2:
                best_combo = list(selected)
                best_error = error

            if n >= max_splits or trials[0] >= 5000:
                return False
            trials[0] += 1

            for i in range(start, len(all_candidates)):
                s = all_candidates[i]
                new_sum = cur_sum + s.amount
                if new_sum > target * 1.01:  # 允许1%超额
                    continue
                # 跳跃重复（同一金额可能有多个）
                selected.append(s)
                if backtrack(i + 1, selected, new_sum):
                    return True
                selected.pop()
                # 注：原"同金额跳过"（while i+1 ... i+=1）为无效死代码——
                # Python for 循环变量由迭代器控制，循环内修改不生效，已移除。
            return False

        found = backtrack(0, [], 0.0)

        if found or (best_combo and best_error < 0.01):  # 1%误差也可接受
            total = sum(s.amount for s in best_combo)
            # 🔒 严格校验：组合中每笔回单都必须与台账收款人匹配
            all_payee_ok = all(
                self._score_payee(record.payee_name, s.payee) >= 15
                for s in best_combo
            )
            if not all_payee_ok:
                return None  # 存在不匹配收款人的回单，拒绝

            # 创建组合回单（取第一个切片的日期/来源等）
            first = best_combo[0]
            return MatchResult(
                record=record,
                status="matched",
                best_score=70.0,  # 拆单匹配默认70分
                best_slice=first,
                best_source_pdf="",
                score_detail=ScoreDetail(
                    amount_score=27.0, date_score=20.0, payee_score=18.0,
                    account_score=0.0, bank_score=5.0, total=70.0,
                ),
                candidates=[],
                note=f"拆单匹配: {len(best_combo)}笔回单合计 ¥{total:,.2f} ≈ ¥{target:,.2f}",
                split_total=total,
                split_count=len(best_combo),
            )

        return None

    # ── 匹配主流程 ──

    def match_one(
        self, record: PaymentRecord
    ) -> MatchResult:
        """
        对单条台账记录进行匹配。

        Args:
            record: 台账付款记录

        Returns:
            MatchResult 含匹配状态和评分明细
        """
        # 1. 确定银行账号
        account = record.outgoing_bank_account
        if not account:
            return MatchResult(
                record=record, status="no_account",
                note="台账记录中无汇出银行账号",
            )

        # 2. 在该账号的索引中按金额查找（宽容差范围）
        account_index = self.amount_index.get(account, {})
        if not account_index:
            # 尝试其他映射（备选账号格式）：
            # 仅当账号满 8 位时才做尾号归并——account 不足 8 位时
            # account[-8:] 退化为全串后缀匹配，可能映射到错误账号
            if len(account) >= 8:
                for acc_key in self.amount_index:
                    if acc_key.endswith(account[-8:]) or account.endswith(acc_key[-8:]):
                        account_index = self.amount_index[acc_key]
                        account = acc_key
                        break

        if not account_index:
            return MatchResult(
                record=record, status="no_pdf",
                note=f"账号 {account} 无回单PDF索引",
            )

        # 金额宽容差：在 [amount * (1-tol), amount * (1+tol)] 范围内搜索
        candidates: list[CandidateMatch] = []
        search_amounts = set()
        if record.amount > 0:
            lo = record.amount * (1 - self.amount_tolerance_ratio)
            hi = record.amount * (1 + self.amount_tolerance_ratio)
            for amt_key in account_index:
                try:
                    amt_val = float(amt_key)
                    if lo <= amt_val <= hi:
                        search_amounts.add(amt_key)
                except ValueError:
                    continue

        if not search_amounts:
            # P2: 拆单匹配 — 尝试用多笔回单金额之和来匹配
            split_result = self._try_split_match(record, account_index, account)
            if split_result:
                return split_result

            return MatchResult(
                record=record, status="no_match",
                note=f"回单中无金额 ¥{record.amount:,.2f} ±{self.amount_tolerance_ratio*100:.0f}% 的记录",
            )

        # 3. 评分所有候选（P3: 传入pdf_path用于PDF日期权重消歧）
        for amt_key in search_amounts:
            for pdf_path, slice_obj in account_index[amt_key]:
                if slice_obj.is_credit:
                    continue
                score = self._score(record, slice_obj, source_pdf=pdf_path)
                candidates.append(CandidateMatch(
                    slice_obj=slice_obj,
                    source_pdf=pdf_path,
                    score=score,
                ))

        if not candidates:
            return MatchResult(
                record=record, status="no_match",
                note="无有效候选",
            )

        # 4. 按总分排序
        candidates.sort(key=lambda c: c.score.total, reverse=True)
        best = candidates[0]

        # 5. 判断（国税局税款记录降低阈值到55）
        effective_threshold = self.threshold
        if '国税' in (record.payee_name or ''):
            effective_threshold = min(effective_threshold, 55.0)

        if best.score.total < effective_threshold:
            return MatchResult(
                record=record, status="unmatched",
                best_score=best.score.total,
                candidates=candidates,
                note=f"最高分 {best.score.total:.1f} < 阈值 {effective_threshold}",
            )

        # 多候选检查
        if len(candidates) > 1:
            second_best = candidates[1]
            if (best.score.total - second_best.score.total) < self.MULTI_CANDIDATE_GAP:
                # 列出所有接近的候选
                close_candidates = [
                    c for c in candidates
                    if (best.score.total - c.score.total) < self.MULTI_CANDIDATE_GAP
                ]
                return MatchResult(
                    record=record, status="multi_candidate",
                    best_score=best.score.total,
                    best_slice=best.slice_obj,
                    best_source_pdf=best.source_pdf,
                    score_detail=best.score,
                    candidates=close_candidates,
                    note=f"有 {len(close_candidates)} 个候选分数接近 (差距≤{self.MULTI_CANDIDATE_GAP})",
                )

        return MatchResult(
            record=record, status="matched",
            best_score=best.score.total,
            best_slice=best.slice_obj,
            best_source_pdf=best.source_pdf,
            score_detail=best.score,
            candidates=[best],
        )

    def match(
        self,
        records: list[PaymentRecord],
        pdfs: dict[str, list[str]] | None = None,
        verbose: bool = True,
    ) -> list[MatchResult]:
        """
        批量匹配。

        Args:
            records: 台账付款记录列表
            pdfs: {account: [pdf_paths]}，None则自动收集
            verbose: 是否打印进度

        Returns:
            匹配结果列表
        """
        if not self._built:
            self.build_index(pdfs, verbose)

        results: list[MatchResult] = []
        total = len(records)

        if verbose:
            log_console(f"\n  🔍 开始匹配 {total} 条记录...", "回单匹配")

        matched_count = 0
        for i, record in enumerate(records):
            result = self.match_one(record)

            if result.status in ("matched", "multi_candidate"):
                # 裁切保存（多候选也保存最优匹配）
                try:
                    # 尝试从索引中找到来源PDF
                    source_pdf = result.best_source_pdf
                    if not source_pdf and result.best_slice:
                        # 反向索引 O(1) 反查（P2-11，原为四层嵌套遍历）
                        source_pdf = self._slice_source.get(id(result.best_slice))

                    if source_pdf:
                        filename = self._generate_filename(record, result.best_slice)
                        out_path = MATCH_DIR / "matched" / filename
                        out_path.parent.mkdir(parents=True, exist_ok=True)

                        # 直接覆盖已有文件（避免多次运行产生 _1, _2... 递增编号的重复文件）
                        cutter = ReceiptCutter(source_pdf)
                        try:
                            cutter.cut_and_save(result.best_slice, str(out_path))
                        finally:
                            cutter.close()  # 裁切异常也必须释放 PDF 句柄
                        result.output_pdf = out_path.name
                        if result.status == "multi_candidate":
                            result.note += f" | 已保存最佳候选: {out_path.name}"
                except Exception as e:
                    if result.status == "matched":
                        result.status = "cut_error"
                    result.note += f" | 裁切失败: {e}"

            results.append(result)
            if result.status == "matched":
                matched_count += 1

            if verbose and (i + 1) % 50 == 0:
                print(f"      进度 {i + 1}/{total}  (已匹配 {matched_count})")

        return results

    # ── 辅助 ──

    @staticmethod
    def _generate_filename(record: PaymentRecord, slice_obj: ReceiptSlice) -> str:
        """生成输出文件名: 付款单号_发起人_收款人_流程标题关键字_付款金额.pdf

        命名规范（按用户要求）:
          付款单号 + 发起人 + 收款人 + 流程标题关键字 + 付款金额

        其中"流程标题关键字"使用业务来源(source_type)作为关键字，
        如: 差旅报销单、业务招待报销单、合同付款单、合同分摊付款单、付款单。
        """
        parts = [record.payment_no]

        # 发起人（申请人）
        applicant = record.applicant or ""
        if applicant:
            parts.append(applicant)

        # 收款人
        payee = record.payee_name or ""
        if payee:
            # 截断过长的名称（避免文件名超长）
            if len(payee) > 30:
                payee = payee[:30]
            parts.append(payee)

        # 流程标题关键字（使用业务来源作为关键字）
        doc_type = record.source_type or ""
        if doc_type:
            parts.append(doc_type)

        # 付款金额
        if record.amount > 0:
            parts.append(f"{record.amount:.2f}元")

        # 回单标识
        parts.append("回单")

        filename = "_".join(parts) + ".pdf"
        # 清理非法字符
        filename = re.sub(r'[\\/:*?"<>|]', '_', filename)
        return filename

    @staticmethod
    def _parse_date(date_str: str) -> Optional[datetime]:
        """解析日期字符串"""
        if not date_str:
            return None
        s = str(date_str).strip()
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y年%m月%d日"):
            try:
                return datetime.strptime(s, fmt)
            except ValueError:
                continue
        return None

    @staticmethod
    def _edit_distance_similarity(s1: str, s2: str) -> float:
        """计算两个字符串的编辑距离相似度 (0-1)"""
        if not s1 or not s2:
            return 0.0
        len1, len2 = len(s1), len(s2)

        # 动态规划 Levenshtein 距离
        dp = [[0] * (len2 + 1) for _ in range(len1 + 1)]
        for i in range(len1 + 1):
            dp[i][0] = i
        for j in range(len2 + 1):
            dp[0][j] = j

        for i in range(1, len1 + 1):
            for j in range(1, len2 + 1):
                if s1[i - 1] == s2[j - 1]:
                    dp[i][j] = dp[i - 1][j - 1]
                else:
                    dp[i][j] = 1 + min(dp[i - 1][j], dp[i][j - 1], dp[i - 1][j - 1])

        max_len = max(len1, len2)
        return 1.0 - (dp[len1][len2] / max_len)


def extract_account_from_slice(slice_obj: ReceiptSlice) -> str:
    """尝试从回单切片文本中提取收款账号"""
    text = slice_obj.text or ""
    # 常见账号模式：16-19位数字
    match = re.search(r'(?:\d{4}\s?){3,5}\d+', text)
    if match:
        return match.group(0).replace(" ", "")
    return ""


# ───────────────────────────── CLI ─────────────────────────────

def main():
    """测试入口：构建索引并展示信息"""
    print("📚 收集回单PDF...")
    engine = WeightedMatchEngine()
    pdfs = engine.collect_all_pdfs()

    total_pdf = sum(len(v) for v in pdfs.values())
    print(f"  共 {len(pdfs)} 个账号, {total_pdf} 个PDF文件")
    for acc, plist in pdfs.items():
        bank_name = ACCOUNT_TO_BANK.get(acc, "?")
        print(f"    {acc} ({bank_name}): {len(plist)} 个PDF")

    engine.build_index(pdfs)

    total_slices = sum(
        len(vv) for av in engine.amount_index.values() for vv in av.values()
    )
    print(f"\n  📊 总计 {total_slices} 笔回单 (已建立索引)")


if __name__ == "__main__":
    main()
