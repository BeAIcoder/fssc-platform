"""
统一台账读取器 - ledger_reader.py
==================================
从差旅费、招待费、合同付款单、付款单四类台账 Excel 中统一读取付款数据，
输出标准化的 PaymentRecord 列表。

支持的台账类型:
  - 差旅费报销单 (TE02)
  - 业务招待报销单 (TE06)
  - 合同付款单 (AP06)
  - 合同分摊付款单 (AP09)
  - 付款单 (AP01)

台账 Excel 格式 (多行表头):
  Row 1: 标题 (合并单元格)
  Row 2: 统计期间 / 摘要 (合并单元格)
  Row 3: 列头
  Row 4+: 数据行 (含分组小计行和总计行)

用法:
  from ledger_reader import LedgerReader
  reader = LedgerReader()
  records = reader.read_all()           # 读取所有台账
  records = reader.read_travel()        # 只读取差旅费台账
  reader.print_summary(records)         # 打印摘要
"""

from pathlib import Path
from dataclasses import dataclass
from typing import Optional

import pandas as pd

import config
from utils.ledger_utils import to_float
from logger import log_error

# 台账真实所在目录（从 config.py 统一读取）。
# 曾误指向 output/ 导致 read_all() 静默返回空、回单匹配重跑即归零（审计 0.2）。
LEDGER_DIR = config.PAYMENT_ACCOUNT_DIR

# ── 台账文件路径 ──
# 支持动态文件名（日期戳会变），优先精确匹配，回退到通配符
def _find_ledger(name_prefix: str, ext: str = ".xlsx") -> Path:
    """在 LEDGER_DIR 中动态查找台账文件，支持通配符。取最新的一份。"""
    candidates = sorted(LEDGER_DIR.glob(f"{name_prefix}*{ext}"), key=lambda p: p.stat().st_mtime, reverse=True)
    if candidates:
        return candidates[0]
    # 回退到原始硬编码路径（触发报错信息）
    return LEDGER_DIR / f"{name_prefix}_不存在.xlsx"

LEDGER_FILES = {
    "travel": _find_ledger("付款池台账_差旅费报销单"),
    "entertain": _find_ledger("付款池台账_招待费报销单"),
    "contract": _find_ledger("付款台账_合同及付款单"),
}

# ── 列名映射：(台账中的中文列名 → 标准化字段名) ──
# 注意：FSSC 导出的实际列名是「付款对象名称」「申请付款金额」「实际支付日期」
# 而非「收款人」「付款金额(元)」「实际付款日期」
COLUMN_MAP = {
    "单据编号": "document_no",
    "公司代码": "company_code",
    "项目名称": "project_name",
    "申请人": "applicant",
    "付款对象名称": "payee_name",        # FSSC 实际列名
    "收款人": "payee_name",              # 兼容旧格式
    "付款编号": "payment_no",
    "业务来源": "business_source",
    "状态": "status",
    "申请付款金额": "amount",             # FSSC 实际列名
    "付款金额(元)": "amount",            # 兼容旧格式
    "付款金额": "amount",                # 兼容旧格式
    "报账日期": "reimbursement_date",
    "计划付款日期": "planned_payment_date",
    "实际支付日期": "actual_payment_date", # FSSC 实际列名
    "实际付款日期": "actual_payment_date", # 兼容旧格式
    "入账日期": "accounting_date",
    "会计凭证号": "accounting_voucher_no",
    "付款方式": "payment_method",
    "汇出账户名称": "outgoing_account_name",
    "汇出银行账号": "outgoing_bank_account",
    "汇入账户名称": "incoming_account_name",
    "汇入银行账号": "incoming_bank_account",
    "汇入银行分行": "incoming_bank_branch",
    "经办人": "handler",
    "制单人": "document_maker",
    "备注": "remark",
}

# 反向映射：标准化字段 → 中文名（用于报告）
FIELD_CN = {v: k for k, v in COLUMN_MAP.items()}


# ───────────────────────────── 数据模型 ─────────────────────────────

@dataclass
class PaymentRecord:
    """标准化付款记录"""
    source_file: str              # 来源台账文件名
    source_type: str              # 业务来源（差旅报销单/业务招待报销单/合同付款单/…）
    document_no: str              # 单据编号
    company_code: str             # 公司代码
    project_name: str             # 项目名称
    applicant: str                # 申请人
    payee_name: str               # 收款人 / 付款对象名称
    payment_no: str               # 付款编号
    business_source: str          # 业务来源（原始值）
    status: str                   # 状态
    amount: float                 # 付款金额
    reimbursement_date: str       # 报账日期
    planned_payment_date: str     # 计划付款日期
    actual_payment_date: str      # 实际付款日期
    accounting_date: str          # 入账日期
    accounting_voucher_no: str    # 会计凭证号
    payment_method: str           # 付款方式
    outgoing_account_name: str    # 汇出账户名称
    outgoing_bank_account: str    # 汇出银行账号
    incoming_account_name: str    # 汇入账户名称
    incoming_bank_account: str    # 汇入银行账号
    incoming_bank_branch: str     # 汇入银行分行
    handler: str                  # 经办人
    document_maker: str           # 制单人
    remark: str                   # 备注

    # 衍生字段
    bank_type: str = ""           # 银行类型（BOC / CCB / PingAn）
    payment_date_dt: Optional[object] = None  # 付款日期 datetime

    def __post_init__(self):
        """衍生字段填充"""
        self._derive_bank_type()

    def _derive_bank_type(self):
        """根据汇出银行账号推断银行类型"""
        acc = self.outgoing_bank_account
        if acc.startswith("13567"):
            self.bank_type = "BOC"
        elif acc.startswith("15000") and acc.endswith("5600"):
            self.bank_type = "PingAn5600"
        elif acc.startswith("15000") and acc.endswith("8158"):
            self.bank_type = "PingAn8158"
        elif acc.endswith("0354"):
            self.bank_type = "CCB0354"
        elif acc.endswith("0956"):
            self.bank_type = "CCB0956"

    @property
    def payee_org(self) -> str:
        """收款人单位（即收款人字段，对公是公司名，对私是个人名）"""
        return self.payee_name

    @property
    def key_fields(self) -> dict:
        """返回匹配用的关键字段"""
        return {
            "amount": self.amount,
            "payment_date": self.actual_payment_date,
            "payee_name": self.payee_name,
            "incoming_account": self.incoming_bank_account,
            "outgoing_account": self.outgoing_bank_account,
        }

    def to_dict(self) -> dict:
        """转为字典"""
        return {
            "source_file": self.source_file,
            "source_type": self.source_type,
            "document_no": self.document_no,
            "company_code": self.company_code,
            "project_name": self.project_name,
            "applicant": self.applicant,
            "payee_name": self.payee_name,
            "payment_no": self.payment_no,
            "business_source": self.business_source,
            "status": self.status,
            "amount": self.amount,
            "reimbursement_date": self.reimbursement_date,
            "planned_payment_date": self.planned_payment_date,
            "actual_payment_date": self.actual_payment_date,
            "accounting_date": self.accounting_date,
            "accounting_voucher_no": self.accounting_voucher_no,
            "payment_method": self.payment_method,
            "outgoing_account_name": self.outgoing_account_name,
            "outgoing_bank_account": self.outgoing_bank_account,
            "incoming_account_name": self.incoming_account_name,
            "incoming_bank_account": self.incoming_bank_account,
            "incoming_bank_branch": self.incoming_bank_branch,
            "handler": self.handler,
            "document_maker": self.document_maker,
            "remark": self.remark,
            "bank_type": self.bank_type,
        }


# ───────────────────────────── 读取器 ─────────────────────────────

class LedgerReader:
    """统一台账读取器"""

    def __init__(self, base_dir: Path | None = None):
        """
        Args:
            base_dir: 台账文件所在目录，默认 LEDGER_DIR（paymentAccount/）
        """
        self.base_dir = base_dir or LEDGER_DIR

    def _file_path(self, category: str) -> Path:
        """获取台账文件路径"""
        path = LEDGER_FILES.get(category)
        if path is None:
            path = self.base_dir / category
        return path

    # ── 核心读取逻辑 ──

    def read_ledger(self, file_path: Path, source_label: str) -> list[PaymentRecord]:
        """
        读取单个台账 Excel 文件，返回标准化记录列表。

        Args:
            file_path: Excel 文件路径
            source_label: 来源标签（如 "差旅费台账"）

        Returns:
            PaymentRecord 列表
        """
        if not file_path.exists():
            raise FileNotFoundError(
                f"台账文件不存在: {file_path}\n"
                f"请确认 LEDGER_DIR 指向正确的台账目录（当前={LEDGER_DIR}），"
                f"勿改回 output/——真实台账在 paymentAccount/ 下。"
            )

        try:
            # 尝试读取：跳过前3行（标题+副标题+列头）
            # 如果第一行不是列头，则需要跳过更多行
            raw = pd.read_excel(file_path, header=None, dtype=str)

            # ── 定位表头行 ──
            header_row = self._find_header_row(raw)
            if header_row is None:
                log_error("台账读取", f"无法找到表头行: {file_path}")
                return []

            # ── 解析列名 ──
            headers = raw.iloc[header_row].tolist()
            col_map = {}  # col_index → standard_field_name
            for i, h in enumerate(headers):
                h_clean = str(h).strip() if pd.notna(h) else ""
                if h_clean in COLUMN_MAP:
                    col_map[i] = COLUMN_MAP[h_clean]

            # ── 读取数据行（从表头下一行开始） ──
            records = []
            for row_idx in range(header_row + 1, len(raw)):
                row = raw.iloc[row_idx]

                # 安全检查：索引范围
                doc_no_col = self._find_col_index(headers, "单据编号")
                if doc_no_col is not None:
                    doc_no = str(row.iloc[doc_no_col]).strip() if pd.notna(row.iloc[doc_no_col]) else ""
                else:
                    doc_no = ""

                # 跳过空行、小计行、合计行
                if not doc_no or doc_no in ("nan", ""):
                    continue
                if "小计" in doc_no or "合计" in doc_no:
                    continue

                # 检查是否有金额列（额外验证）
                amount_col = self._find_col_index(headers, "付款金额(元)")
                if amount_col is not None:
                    amt_str = str(row.iloc[amount_col]).strip() if pd.notna(row.iloc[amount_col]) else ""
                    if not amt_str or amt_str in ("nan", "", "0", "0.0", "0.00"):
                        # 可能是小计/空行，但单据编号非空
                        pass

                # ── 构建记录 ──
                record_data = {}
                for col_idx, field_name in col_map.items():
                    val = row.iloc[col_idx] if col_idx < len(row) else ""
                    record_data[field_name] = str(val).strip() if pd.notna(val) else ""

                # 金额特殊处理
                if "amount" in record_data:
                    record_data["amount"] = self._parse_amount(record_data["amount"])

                # 状态字段特殊处理
                status = record_data.get("status", "")
                if "已入账" not in status and "已付款" not in status:
                    # 允许未入账记录也通过（用户可能需要匹配所有记录）
                    pass

                # 业务来源：优先用台账自带的，缺失时用 source_label 推断
                bs = record_data.get("business_source", "")
                if not bs or bs == "":
                    bs = self._guess_source(source_label)

                records.append(PaymentRecord(
                    source_file=file_path.name,
                    source_type=bs,
                    document_no=record_data.get("document_no", ""),
                    company_code=record_data.get("company_code", ""),
                    project_name=record_data.get("project_name", ""),
                    applicant=record_data.get("applicant", ""),
                    payee_name=record_data.get("payee_name", ""),
                    payment_no=record_data.get("payment_no", ""),
                    business_source=bs,
                    status=record_data.get("status", ""),
                    amount=record_data.get("amount", 0.0),
                    reimbursement_date=record_data.get("reimbursement_date", ""),
                    planned_payment_date=record_data.get("planned_payment_date", ""),
                    actual_payment_date=record_data.get("actual_payment_date", ""),
                    accounting_date=record_data.get("accounting_date", ""),
                    accounting_voucher_no=record_data.get("accounting_voucher_no", ""),
                    payment_method=record_data.get("payment_method", ""),
                    outgoing_account_name=record_data.get("outgoing_account_name", ""),
                    outgoing_bank_account=record_data.get("outgoing_bank_account", ""),
                    incoming_account_name=record_data.get("incoming_account_name", ""),
                    incoming_bank_account=record_data.get("incoming_bank_account", ""),
                    incoming_bank_branch=record_data.get("incoming_bank_branch", ""),
                    handler=record_data.get("handler", ""),
                    document_maker=record_data.get("document_maker", ""),
                    remark=record_data.get("remark", ""),
                ))

            print(f"  ✅ {source_label}: {len(records)} 条记录")
            return records

        except Exception as e:
            log_error("台账读取", e)
            import traceback
            traceback.print_exc()
            return []

    def _find_header_row(self, raw: pd.DataFrame) -> int | None:
        """
        定位表头行——包含"单据编号"的行。

        搜索前 10 行内的第一个含有"单据编号"的行。
        """
        for row_idx in range(min(10, len(raw))):
            for col_idx in range(min(30, len(raw.columns))):
                val = str(raw.iloc[row_idx, col_idx]).strip() if pd.notna(raw.iloc[row_idx, col_idx]) else ""
                if "单据编号" in val:
                    return row_idx
        # 兜底：假设第 2 行（0-based index）是表头
        return 2

    def _find_col_index(self, headers: list, target: str) -> int | None:
        """在表头中查找目标列名"""
        for i, h in enumerate(headers):
            h_str = str(h).strip() if pd.notna(h) else ""
            if target in h_str:
                return i
        return None

    @staticmethod
    def _parse_amount(val) -> float:
        """解析金额字符串（委托给 utils.ledger_utils.to_float）"""
        return to_float(val)

    @staticmethod
    def _guess_source(label: str) -> str:
        """根据来源标签推断业务来源"""
        if "差旅" in label:
            return "差旅报销单"
        if "招待" in label or "业务招待" in label:
            return "业务招待报销单"
        if "合同" in label:
            return "合同付款单"
        return "未知"

    # ── 便捷方法 ──

    def read_travel(self) -> list[PaymentRecord]:
        """读取差旅费报销单台账"""
        path = self._file_path("travel")
        return self.read_ledger(path, "差旅费台账")

    def read_entertain(self) -> list[PaymentRecord]:
        """读取招待费报销单台账"""
        path = self._file_path("entertain")
        return self.read_ledger(path, "招待费台账")

    def read_contract(self) -> list[PaymentRecord]:
        """读取合同付款单/分摊/付款单合并台账"""
        path = self._file_path("contract")
        return self.read_ledger(path, "合同付款台账")

    def read_all(self, sources: list[str] | None = None) -> list[PaymentRecord]:
        """
        读取所有/指定台账。

        Args:
            sources: 台账类型列表，可选 ["travel", "entertain", "contract"]，
                     默认全部。

        Returns:
            合并后的 PaymentRecord 列表（去重 by payment_no）。
        """
        if sources is None:
            sources = ["travel", "entertain", "contract"]

        all_records: list[PaymentRecord] = []
        seen_payment_nos: set[str] = set()

        for src in sources:
            if src == "travel":
                records = self.read_travel()
            elif src == "entertain":
                records = self.read_entertain()
            elif src == "contract":
                records = self.read_contract()
            else:
                # 尝试作为文件路径
                path = self._file_path(src)
                records = self.read_ledger(path, src)

            for r in records:
                if r.payment_no and r.payment_no not in seen_payment_nos:
                    seen_payment_nos.add(r.payment_no)
                    all_records.append(r)

        return all_records

    # ── 摘要与统计 ──

    @staticmethod
    def print_summary(records: list[PaymentRecord]) -> None:
        """打印台账摘要"""
        if not records:
            print("📋 无记录")
            return

        # 按来源类型统计
        from collections import Counter
        source_counts = Counter(r.source_type for r in records)
        bank_counts = Counter(r.bank_type for r in records)

        total_amount = sum(r.amount for r in records)

        print()
        print("=" * 60)
        print("  台账读取摘要")
        print("-" * 60)
        print(f"  总记录数: {len(records)}")
        print(f"  总金额:   ¥{total_amount:,.2f}")
        print()
        print("  按业务来源:")
        for st, cnt in source_counts.most_common():
            amt = sum(r.amount for r in records if r.source_type == st)
            print(f"    {st}: {cnt} 笔 / ¥{amt:,.2f}")
        print()
        print("  按银行:")
        for bk, cnt in bank_counts.most_common():
            amt = sum(r.amount for r in records if r.bank_type == bk)
            print(f"    {bk}: {cnt} 笔 / ¥{amt:,.2f}")
        print("=" * 60)
        print()

    @staticmethod
    def to_dataframe(records: list[PaymentRecord]) -> pd.DataFrame:
        """转为 DataFrame"""
        return pd.DataFrame([r.to_dict() for r in records])


# ───────────────────────────── CLI ─────────────────────────────

def main() -> None:
    """测试入口：读取所有台账并打印摘要"""
    print("📂 读取台账...")
    reader = LedgerReader()
    records = reader.read_all()
    reader.print_summary(records)

    # 打印前几条
    if records:
        print("\n示例记录（前5条）:")
        for r in records[:5]:
            print(f"  {r.payment_no} | {r.source_type} | {r.payee_name} | ¥{r.amount:,.2f} | {r.actual_payment_date} | {r.bank_type}")


if __name__ == "__main__":
    main()
