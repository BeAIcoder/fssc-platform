"""
回单精准切分工具 - receipt_cutter.py
=====================================
从银行多笔回单PDF中，按目标金额精准提取单笔回单。

场景：
  银行导出的A4回单PDF中，一页可能有2/3/4笔交易记录。
  实际业务中只需其中一笔（金额匹配的），多余的需要剔除。

支持银行：
  - 平安银行 (平安银行账号（见配置）)
  - 中国建设银行 (0354 / 0956)
  - 中国银行 (5971)

用法：
  1. 命令行模式（批量处理）:
     python receipt_cutter.py --pdf "回单.pdf" --amount "780.00,680.00" --output ./cut_receipts/

  2. Python API调用:
     from receipt_cutter import cut_receipt_by_amount
     result = cut_receipt_by_amount("回单.pdf", 780.00, "./output/")

输出文件名格式：
  付款人_收款人_付款单类型.pdf
  例：示例_经办人甲_招待报销单.pdf
"""

import os
import re
import argparse
from pathlib import Path
from typing import List, Dict, Optional, Tuple, Callable
from dataclasses import dataclass

import fitz  # PyMuPDF

from utils.text_utils import normalize_company_name
from utils.ledger_utils import to_float
from logger import log_console

_LOG_OP = "回单切分"


# ───────────────────────────── 常量 ─────────────────────────────

# 回单标题关键词（按优先级排列，优先匹配长标题）
RECEIPT_TITLES = [
    # 平安银行（纵向排列）
    "收费回单(付款通知)",
    "收费回单",
    "收付款业务回单",
    "协定存款利息回单",
    # 建行（横向/纵向排列）——"中国建设银行单位客户专用回单" 优先级最高
    "中国建设银行单位客户专用回单",
    "电子缴税付款凭证",
    "中国建设银行电子回单",
    # 注意：以下短关键词容易匹配到"电子回单可重复打印"等免责声明，谨慎使用
    "电子回单（转账）",
    "电子回单（收款）",
    "转账回单",
    "交易回单",
    # 中国银行（纵向排列，标签-值分行）
    "国内支付业务收款回单",
    "国内支付业务付款回单",
    "中国银行付款回单",
    "中国银行收款回单",
    "中国银行转账回单",
    "中国银行电子回单",
    "付款回单",
    "收款回单",
    # 通用
    "实时转账回单",
    "批量转账回单",
    "付款通知",
]

# ── 通用提取正则 ──
# 金额：支持 小写：780.00 和 金额：CNY13,500.00
AMOUNT_RE = re.compile(
    r'(?:小写|金额)[：:]\s*(?:CNY|USD|HKD)?\s*([\d,]+\.?\d{0,2})',
    re.IGNORECASE
)

# 付款人：支持标签同行和标签值分行两种格式
# 平安: "付款人名称：xxx"  |  中行: "付款人名称：\nxxx"
PAYER_RE = re.compile(
    r'付款人名称[：:]\s*([^\n\r]+?)(?=\s+收款人名称|收款人[：:]|付款人账号|$)',
    re.DOTALL
)

# 收款人
PAYEE_RE = re.compile(
    r'收款人名称[：:]\s*([^\n\r]+?)(?=\s+付款人账号|收款人账号|$)',
    re.DOTALL
)

# 日期：支持 2026-06-25 和 2026年01月05日
DATE_RE = re.compile(
    r'(?:记账)?日期[：:]\s*(\d{4}[-/年]\d{2}[-/月]\d{2}[日]?)'
)

# 回单号/回单编号
RECEIPT_NO_RE = re.compile(
    r'回单(?:编号|号)[：:]\s*([\w]+)'
)

# 备注/附言
REMARK_RE = re.compile(
    r'(?:备注|附言|用途)[：:]\s*([^\n\r]+)'
)

# 付款人账号（平安银行格式：标签同行或分行）
PAYER_ACCOUNT_RE = re.compile(
    r'付款人账号[：:]?\s*\n?\s*(\d{10,22})'
)

# 收款人账号（平安银行格式：标签同行或分行）
PAYEE_ACCOUNT_RE = re.compile(
    r'收款人账号[：:]?\s*\n?\s*(\d{10,22})'
)


# ───────────────────────────── 数据模型 ─────────────────────────────

@dataclass
class ReceiptSlice:
    """识别出的一笔回单区域"""
    page_idx: int
    y_top: float
    y_bottom: float
    title: str
    amount: float
    amount_raw: str
    payer: str
    payee: str
    date: str
    receipt_no: str
    remark: str
    bank_type: str
    text: str
    payer_account: str = ""   # 付款人账号（汇出银行账号）
    payee_account: str = ""   # 收款人账号（汇入银行账号）

    def to_filename(self) -> str:
        """生成文件名：付款人_收款人_单据类型.pdf"""
        payer = self._clean_name(self.payer)
        payee = self._clean_name(self.payee)
        if not payee:
            payee = "未知收款人"
        doc_type = self._infer_doc_type()
        return f"{payer}_{payee}_{doc_type}.pdf"

    def _clean_name(self, name: str) -> str:
        if not name:
            return ""
        # 先做特定别名替换（优先于通用后缀剥离），再做通用标准化
        name = name.replace('示例商业管理有限公司', '示例')
        return normalize_company_name(name).strip().rstrip('。')

    def _infer_doc_type(self) -> str:
        remark = (self.remark or "").lower()
        title = (self.title or "").lower()
        if '差旅' in remark or '出差' in remark:
            return '差旅报销单'
        if '招待' in remark or '业务招待' in remark:
            return '招待报销单'
        if '费用' in remark and '报销' in remark:
            return '费用报销单'
        if '工资' in remark or '薪酬' in remark or '薪金' in remark:
            return '工资单'
        if '手续费' in remark or '银企直连' in remark or '手续费' in title:
            return '手续费回单'
        if '利息' in remark or '利息' in title or '协定存款' in title:
            return '利息回单'
        if '合同' in remark:
            return '合同付款单'
        if '付款单' in remark:
            return '付款单'
        if '报销' in remark:
            return '报销单'
        return '回单'

    # ── 回单方向检测 ──
    # 建行回单中"借方回单/贷方回单"等字样在PDF中可能被竖排拆分为
    # 单字换行（如"贷\n方\n回\n单"），因此用允许空白字符的正则匹配。
    _CREDIT_RE = re.compile(r'贷\s*方\s*回\s*单')
    _DEBIT_RE = re.compile(r'借\s*方\s*回\s*单')
    _RECEIPT_IN_RE = re.compile(r'收\s*款\s*人\s*回\s*单')
    _PAYMENT_OUT_RE = re.compile(r'付\s*款\s*人\s*回\s*单')

    @property
    def is_credit(self) -> bool:
        """是否为贷方回单（收款回单，示例收钱）"""
        text = self.text or ""
        if self._CREDIT_RE.search(text):
            return True
        if self._RECEIPT_IN_RE.search(text):
            return True
        return False

    @property
    def is_debit(self) -> bool:
        """是否为借方回单（付款回单，示例付钱）"""
        text = self.text or ""
        if self._DEBIT_RE.search(text):
            return True
        if self._PAYMENT_OUT_RE.search(text):
            return True
        # 电子缴税付款凭证也是付款回单
        if '电子缴税付款凭证' in text:
            return True
        # 平安银行"收费回单(付款通知)"也是付款回单
        if '收费回单' in text and '付款通知' in text:
            return True
        return False

    @property
    def direction(self) -> str:
        """回单方向: 'debit' (付款/借方) / 'credit' (收款/贷方) / 'unknown'"""
        if self.is_debit:
            return 'debit'
        if self.is_credit:
            return 'credit'
        return 'unknown'


# ───────────────────────────── 核心引擎 ─────────────────────────────

class ReceiptCutter:
    """回单切分引擎"""

    def __init__(self, pdf_path: str):
        self.pdf_path = pdf_path
        self.doc: Optional[fitz.Document] = None
        self.slices: List[ReceiptSlice] = []

    def _open(self):
        if self.doc is None:
            self.doc = fitz.open(self.pdf_path)

    def close(self) -> None:
        if self.doc:
            self.doc.close()
            self.doc = None

    # ── 文本提取与解析 ──

    @staticmethod
    def _extract_amount(text: str) -> Tuple[float, str]:
        m = AMOUNT_RE.search(text)
        if m:
            raw = m.group(1).replace(',', '')
            try:
                return float(raw), m.group(0)
            except ValueError:
                pass
        return 0.0, ""

    @staticmethod
    def _extract_field(text: str, pattern: re.Pattern) -> str:
        m = pattern.search(text)
        return m.group(1).strip() if m else ""

    @staticmethod
    def _detect_bank(text: str) -> str:
        """检测银行类型。

        注意：收款人开户行可能是"中国银行"，但回单本身可能是建行的。
        因此需要以**回单标题**为第一判断依据，银行名称匹配为兜底。
        """
        # 1. 回单标题优先（最可靠）
        if '中国建设银行单位客户专用回单' in text:
            return 'ccb'
        if '电子缴税付款凭证' in text:
            return 'ccb'
        if '平安银行' in text and '收费回单' in text:
            return 'pingan'
        if '国内支付业务' in text and '回单' in text:
            return 'boc'

        # 2. 银行名称匹配兜底
        #    中行关键词不含"建设"字样，避免建行回单中的收款人开户行干扰
        if '中国银行' in text and '建设' not in text:
            return 'boc'
        if '平安银行' in text:
            return 'pingan'
        if '建设银行' in text or '中国建设银行' in text:
            return 'ccb'
        return 'unknown'

    @staticmethod
    def _parse_boc_fields(text: str) -> dict:
        """解析中国银行回单字段（值在前、标签在后的特殊格式）

        中行回单格式规律：
          收款回单（示例收钱）:
            收款人账号：<示例账号>
            付款人账号：<对方账号>
            <收款人值>           ← 收款人名称的值
            <付款人值>           ← 付款人名称的值
            收款人名称：          ← 收款人标签
            付款人名称：          ← 付款人标签

          付款回单（示例付钱）:
            付款人账号：<示例账号>
            收款人账号：<对方账号>
            <付款人值>           ← 付款人名称的值
            <收款人值>           ← 收款人名称的值
            付款人名称：          ← 付款人标签
            收款人名称：          ← 收款人标签
        """
        lines = [l.strip() for l in text.split('\n') if l.strip()]

        result = {
            'amount': 0.0, 'amount_raw': '',
            'payer': '', 'payee': '',
            'date': '', 'receipt_no': '', 'remark': '',
            'payer_account': '', 'payee_account': '',
        }

        # 金额
        m = re.search(r'金额[：:]\s*(?:CNY|USD|HKD)?\s*([\d,]+\.?\d{0,2})', text)
        if m:
            result['amount'] = to_float(m.group(1))
            result['amount_raw'] = m.group(0)

        # 日期
        m = re.search(r'日期[：:]\s*(\d{4}年\d{2}月\d{2}日?)', text)
        if m:
            result['date'] = m.group(1)

        # 回单编号
        m = re.search(r'回单编号[：:]\s*([\d]+)', text)
        if m:
            result['receipt_no'] = m.group(1)

        # 付款人账号 / 收款人账号
        m = re.search(r'付款人账号[：:]\s*(\d{8,22})', text)
        if m:
            result['payer_account'] = m.group(1)
        m = re.search(r'收款人账号[：:]\s*(\d{8,22})', text)
        if m:
            result['payee_account'] = m.group(1)

        # ── 中行标签集合 ──
        boc_labels = {
            '客户号', '日期', '收款人账号', '付款人账号',
            '收款人名称', '付款人名称', '收款人开户行', '付款人开户行',
            '金额', '人民币', '报文种类', '业务类型', '收支申报号',
            '业务标识号', '业务编号', '发起行行号', '接收行行号',
            '发起行名称', '接收行名称', '入账账号', '入账户名',
            '用途', '附言', '扣账账号', '扣账户名',
            '交易机构', '交易渠道', '交易流水号', '经办',
            '回单编号', '回单验证码', '打印时间', '打印次数',
            '本机构吸收的本外币存款依照《存款保险条例》受到保护。',
            '如您已通过银行网点取得相应纸质回单，请注意核对，勿重复记账！',
            '普通汇款业务不保证实时到账。该回单只能作为汇出银行受理汇款的依据，不能作为该笔汇款已转入收款人账户的证明。',
            '次',
        }

        def is_label(ln: str) -> bool:
            return ln.endswith('：') or ln.endswith(':') or ln in boc_labels or ln.startswith('国内支付业务')

        def is_account_or_label_line(ln: str) -> bool:
            """检测行是否是账号行或标签行（应从名称收集中排除）"""
            if not ln:
                return True
            # 显式的标签行
            if ln in boc_labels:
                return True
            # 以常见标签关键词开头且包含：
            label_starts = ['收款人账号', '付款人账号', '客户号', '日期',
                          '收款人名称', '付款人名称', '收款人开户行', '付款人开户行',
                          '发起行行号', '接收行行号', '发起行名称', '接收行名称',
                          '入账账号', '入账户名', '扣账账号', '扣账户名',
                          '业务标识号', '业务编号', '交易流水号', '交易机构',
                          '交易渠道', '回单编号', '回单验证码', '打印时间',
                          '报文种类', '业务类型', '收支申报号', '用途', '附言',
                          '人民币', '金额']
            for ls in label_starts:
                if ln.startswith(ls) and '：' in ln:
                    return True
            return False

        def is_bank_name(ln: str) -> bool:
            bank_keywords = ['银行', '支行', '营业部', '分行', '储蓄所', '分理处']
            return any(k in ln for k in bank_keywords)

        def is_account_no(ln: str) -> bool:
            return ln.replace(' ', '').isdigit() and len(ln) >= 4

        def is_valid_name(ln: str) -> bool:
            if not ln:
                return False
            if is_account_or_label_line(ln) or is_label(ln) or is_bank_name(ln) or is_account_no(ln):
                return False
            if len(ln) < 2:
                return False
            return True

        # ── 付款人/收款人解析（值在标签前，连续两行配对）──
        # 中行格式规律（两种回单统一）：
        #   <名称值1>            ← 对应第一个名称标签
        #   <名称值2>            ← 对应第二个名称标签
        #   <名称标签1>          ← 值2在标签1的上一行
        #   <名称标签2>          ← 值1在标签1的上两行
        #
        # 收款回单: 标签顺序=收款人名称, 付款人名称
        #   值1=收款人(上两行), 值2=付款人(上一行)
        # 付款回单: 标签顺序=付款人名称, 收款人名称
        #   值1=付款人(上两行), 值2=收款人(上一行)

        name_label_indices = []
        for i, line in enumerate(lines):
            if line in ('收款人名称：', '付款人名称：'):
                name_label_indices.append(i)

        if len(name_label_indices) >= 2:
            first_label_idx = name_label_indices[0]

            # ── 收集标签上方紧邻的有效名称行（限制最多取6行） ──
            # 注意：短后缀行（如"司"、"公司"）可能中断收集，需要跳过
            suffix_words = ['分公司', '支行', '营业部', '分理处', '储蓄所', '司', '公司', '部门']
            name_lines: list[str] = []
            for j in range(first_label_idx - 1, max(-1, first_label_idx - 7), -1):
                if is_valid_name(lines[j]):
                    name_lines.insert(0, lines[j])
                elif (len(lines[j]) <= 4 and not is_account_no(lines[j])
                      and not is_label(lines[j]) and not is_bank_name(lines[j])
                      and any(lines[j] == w or lines[j].endswith(w) for w in suffix_words)):
                    # 短后缀行：跳过但不中断（后续合并到前一行）
                    name_lines.insert(0, lines[j])
                elif is_account_or_label_line(lines[j]) or is_label(lines[j]) or is_bank_name(lines[j]):
                    break  # 遇到明确的非名称行才停
                # 其他行（如空行）跳过但不中断

            # ── 智能合并短后缀行（如"分公司"、"司"）到前一行 ──
            suffix_words = ['分公司', '支行', '营业部', '分理处', '储蓄所', '司', '公司', '部门']
            merged: list[str] = []
            for ln in name_lines:
                if (len(ln) <= 6 and not is_account_no(ln)
                        and any(ln == w or ln.endswith(w) for w in suffix_words)
                        and merged):
                    merged[-1] = merged[-1] + ln
                else:
                    merged.append(ln)

            # ── 按位置分配两个名称 ──
            # 通常前一半是第一个名称，后一半是第二个名称
            n = len(merged)
            if n >= 2:
                mid = n // 2
                first_value = ''.join(merged[:mid]) if n > 2 else merged[0]
                second_value = ''.join(merged[mid:]) if n > 2 else merged[1]

                first_label = lines[first_label_idx]
                if first_label == '收款人名称：':
                    result['payee'] = first_value
                    result['payer'] = second_value
                else:
                    result['payer'] = first_value
                    result['payee'] = second_value

        elif len(name_label_indices) == 1:
            idx = name_label_indices[0]
            label = lines[idx]
            # 收集标签上方的名称行
            name_lines = []
            for j in range(idx - 1, -1, -1):
                if is_valid_name(lines[j]):
                    name_lines.insert(0, lines[j])
                else:
                    break
            if name_lines:
                value = name_lines[-1]  # 取最靠近标签的那行
                if label == '收款人名称：':
                    result['payee'] = value
                else:
                    result['payer'] = value

        # ── 备注/附言（值在标签前）──
        # "仟领八九月份房租" → "附言："
        # 但"用途："前也可能有值
        for i, line in enumerate(lines):
            if line == '附言：':
                # 先向上找
                for j in range(i - 1, -1, -1):
                    if is_label(lines[j]):
                        break
                    if is_valid_name(lines[j]) and not is_account_no(lines[j]):
                        result['remark'] = lines[j]
                        break
                # 如果上面没找到，向下找
                if not result['remark']:
                    for j in range(i + 1, len(lines)):
                        if not is_label(lines[j]) and lines[j] and not is_account_no(lines[j]) and not is_bank_name(lines[j]):
                            result['remark'] = lines[j]
                            break
                break

        # 如果备注是"交易机构：xxx"这种格式，清理掉
        if result['remark'] and '：' in result['remark']:
            result['remark'] = ''

        return result

    @staticmethod
    def _parse_ccb_fields(text: str) -> dict:
        """解析建设银行回单字段。

        建行回单格式特点：
        - 每笔回单以 "No：xxxx" + "中国建设银行单位客户专用回单" 开头
        - 付款人/收款人信息以块形式排列：全称、账号、开户行
        - 金额格式：（小写）￥xx,xxx.xx
        - 日期在流水号后面：年/月/日 分别占一行
        - 用途在 "用 途" 标签后
        - 特殊类型："电子缴税付款凭证" (税款回单)

        付款/收款判断：
        - 借方回单(付款人回单)：示例是付款人(账号=示例账号)，对方是收款人
        - 贷方回单(收款人回单)：示例是收款人(账号=示例账号)，对方是付款人
        - 电子缴税凭证：示例是付款人，收款人是国税局
        """
        result = {
            'amount': 0.0, 'amount_raw': '',
            'payer': '', 'payee': '',
            'date': '', 'receipt_no': '', 'remark': '',
            'payer_account': '', 'payee_account': '',
        }

        # ── 金额提取 ──
        # 优先级: （小写）￥xxx > 合计金额 ￥xxx > 小写（合计）金额：￥xxx
        m = re.search(r'（小写）\s*￥\s*([\d,]+\.?\d{0,2})', text)
        if not m:
            m = re.search(r'合计金额\s*\n.*?￥\s*([\d,]+\.?\d{0,2})', text)
        if not m:
            m = re.search(r'小写[（(]合计[）)]金额[：:]\s*￥\s*([\d,]+\.?\d{0,2})', text)
        # 兜底: ￥xxx 靠近金额标签
        if not m:
            m = re.search(r'(?:金额|合计).*?￥\s*([\d,]+\.?\d{0,2})', text, re.DOTALL)
        if m:
            result['amount'] = to_float(m.group(1))
            result['amount_raw'] = m.group(0)

        # ── 日期提取：从流水号后面的 年/月/日 行 ──
        # 格式: 流水号：xxx\n年\n月\n日\n2026\n04\n10
        m = re.search(r'流水号[：:]\s*\S+\s*\n\s*年\s*\n\s*月\s*\n\s*日\s*\n\s*(\d{4})\s*\n\s*(\d{2})\s*\n\s*(\d{2})', text)
        if not m:
            # 备用：转账日期：\n年\n月\n日\n2026\n04\n10
            m = re.search(r'转账日期[：:]\s*\n\s*年\s*\n\s*月\s*\n\s*日\s*\n\s*(\d{4})\s*\n\s*(\d{2})\s*\n\s*(\d{2})', text)
        if m:
            result['date'] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

        # ── 回单编号：No：xxxx ──
        m = re.search(r'No[：:]\s*(\S+)', text)
        if m:
            result['receipt_no'] = m.group(1).strip()

        # ── 备注/用途 ──
        m = re.search(r'用\s*途\s*\n\s*(.+?)(?:\n|打印柜员)', text)
        if m:
            result['remark'] = m.group(1).strip()
        # 税款凭证的税种
        if not result['remark']:
            m = re.search(r'税[（(]费[）)]种名称\s*\n(.+?)(?:\n|$)', text)
            if m:
                result['remark'] = f"税款: {m.group(1).strip()}"

        # ── 示例账号识别 ──
        # 从 match_engine 的配置加载银行账号，避免硬编码真实账号
        try:
            from match_engine import BANK_TO_ACCOUNT
            yt_accounts = [v for v in (BANK_TO_ACCOUNT.get('CCB0354'), BANK_TO_ACCOUNT.get('CCB0956')) if v]
        except ImportError:
            yt_accounts = []
        yt_account_found = None
        for acc in yt_accounts:
            if acc in text:
                yt_account_found = acc
                break

        # ── 账号提取（从 "账 号" / "账\s*号" 行提取）──
        # 建行格式：账 号\n<账号1>\n... 账 号\n<账号2>
        # 第一个账号对应付款人区块，第二个对应收款人区块
        account_matches = re.findall(r'账\s*号\s*\n\s*(\d{10,22})', text)
        if len(account_matches) >= 2:
            result['payer_account'] = account_matches[0]
            result['payee_account'] = account_matches[1]
        elif len(account_matches) == 1:
            # 只找到一个账号，根据示例账号判断归属
            if yt_account_found:
                if account_matches[0] in yt_accounts:
                    result['payer_account'] = account_matches[0]
                else:
                    result['payee_account'] = account_matches[0]
            else:
                result['payer_account'] = account_matches[0]
        # 如果正则未匹配但找到了示例账号，补全付款人账号
        if yt_account_found and not result['payer_account']:
            result['payer_account'] = yt_account_found

        # ── 全称提取（从 "全 称" 块中提取名称）──
        # 建行格式：全 称\n<名称1>\n收/付 款 人\n全 称\n<名称2>
        names = re.findall(r'全\s*称\s*\n\s*(.+?)(?:\n|\s*收|\s*付)', text)
        names_clean = [n.strip() for n in names if n.strip() and '账' not in n and '号' not in n]

        # ── 电子缴税付款凭证 特殊处理 ──
        if '电子缴税付款凭证' in text:
            result['payer'] = '示例商业管理有限公司'
            result['payee'] = '国税局'
            # 从 "征收机关名称" 提取更详细的收款人信息
            m = re.search(r'征收机关名称[（(]委托方[）)][：:]\s*(.+?)(?:\n|$)', text)
            if m:
                result['remark'] = f"税款缴纳: {m.group(1).strip()}"
            else:
                result['remark'] = '税款缴纳'
            # 从小写合计金额提取
            m = re.search(r'小写[（(]合计[）)]金额[：:]\s*￥\s*([\d,]+\.?\d{0,2})', text)
            if m:
                result['amount'] = to_float(m.group(1))
                result['amount_raw'] = m.group(0)
            result['receipt_no'] = result.get('receipt_no', '') or '税款凭证'
            return result

        # ── 判断借方/贷方（付款/收款）──
        # 注意：建行PDF中"借方回单"/"贷方回单"可能被竖排拆分为单字换行
        # （如"贷\n方\n回\n单"），因此用允许空白字符的正则匹配。
        is_debit = bool(re.search(r'借\s*方\s*回\s*单', text)) or bool(re.search(r'付\s*款\s*人\s*回\s*单', text))
        is_credit = bool(re.search(r'贷\s*方\s*回\s*单', text)) or bool(re.search(r'收\s*款\s*人\s*回\s*单', text))

        if yt_account_found:
            # 找出示例账号所在位置：在"全称"块之前还是之后

            if len(names_clean) >= 2:
                # 第1个全称通常对应第1组账号（在"付款人"区块），第2个全称对应"收款人"区块
                # 借方回单：示例是付款人 → 第1个名称是示例，第2个是对方
                # 贷方回单：示例是收款人 → 第2个名称是示例，第1个是对方
                if is_debit:
                    result['payer'] = names_clean[0] if len(names_clean) > 0 else ''
                    result['payee'] = names_clean[1] if len(names_clean) > 1 else ''
                elif is_credit:
                    result['payer'] = names_clean[0] if len(names_clean) > 0 else ''
                    result['payee'] = names_clean[1] if len(names_clean) > 1 else ''
                else:
                    # 无法判断方向，按常见模式：第1个是付款人
                    result['payer'] = names_clean[0] if len(names_clean) > 0 else ''
                    result['payee'] = names_clean[1] if len(names_clean) > 1 else ''
            elif len(names_clean) == 1:
                result['payer'] = names_clean[0]
                result['payee'] = '示例商业管理有限公司'
        else:
            # 无示例账号，简单分配
            if len(names_clean) >= 2:
                result['payer'] = names_clean[0]
                result['payee'] = names_clean[1]
            elif len(names_clean) == 1:
                result['payer'] = names_clean[0]

        return result

    def _find_splits(self, blocks: List) -> List[float]:
        """
        从文本块中找到每笔回单的Y坐标分割点。
        策略：找到标题关键词且距离上一个分割点超过40pt。
        建行PDF首笔回单标题可能接近页面顶部(y≈23)，需要允许首个分割点不受40pt限制。
        """
        splits = [0.0]
        for block in blocks:
            x0, y0, x1, y1, text, *_ = block
            text_clean = text.strip()
            for title in RECEIPT_TITLES:
                if title in text_clean:
                    # 首个真实分割点不受40pt限制（页面顶部到第一个标题）
                    if len(splits) == 1 or y0 - splits[-1] > 40:
                        splits.append(y0)
                    break
        return splits

    def _slice_page(self, page_idx: int, blocks: List) -> List[ReceiptSlice]:
        """将单页切分为多笔回单"""
        slices = []
        splits = self._find_splits(blocks)
        page_h = self.doc[page_idx].rect.height

        for i in range(len(splits)):
            y0 = splits[i]
            y1 = splits[i + 1] if (i + 1) < len(splits) else page_h

            # 收集该区域的文本块
            region = [b for b in blocks if b[1] >= y0 - 5 and b[3] <= y1 + 5]
            if not region:
                continue

            region.sort(key=lambda b: (b[1], b[0]))
            text = '\n'.join(b[4].strip() for b in region)

            # 判断银行类型
            bank = self._detect_bank(text)

            # 提取字段 - 中国银行用专用解析器
            if bank == 'boc':
                boc_data = self._parse_boc_fields(text)
                amount = boc_data['amount']
                amount_raw = boc_data['amount_raw']
                payer = boc_data['payer']
                payee = boc_data['payee']
                date = boc_data['date']
                receipt_no = boc_data['receipt_no']
                remark = boc_data['remark']
                payer_account = boc_data['payer_account']
                payee_account = boc_data['payee_account']
            # 建行用专用解析器
            elif bank == 'ccb':
                ccb_data = self._parse_ccb_fields(text)
                amount = ccb_data['amount']
                amount_raw = ccb_data['amount_raw']
                payer = ccb_data['payer']
                payee = ccb_data['payee']
                date = ccb_data['date']
                receipt_no = ccb_data['receipt_no']
                remark = ccb_data['remark']
                payer_account = ccb_data['payer_account']
                payee_account = ccb_data['payee_account']
            else:
                amount, amount_raw = self._extract_amount(text)
                payer = self._extract_field(text, PAYER_RE)
                payee = self._extract_field(text, PAYEE_RE)
                date = self._extract_field(text, DATE_RE)
                receipt_no = self._extract_field(text, RECEIPT_NO_RE)
                remark = self._extract_field(text, REMARK_RE)
                payer_account = self._extract_field(text, PAYER_ACCOUNT_RE)
                payee_account = self._extract_field(text, PAYEE_ACCOUNT_RE)

            # 标题识别
            title = ""
            for t in RECEIPT_TITLES:
                if t in text:
                    title = t
                    break

            # 过滤无效项：必须有金额或回单号（排除只有"回单凭证"的空区域）
            if amount == 0.0 and not receipt_no:
                continue

            slices.append(ReceiptSlice(
                page_idx=page_idx, y_top=y0, y_bottom=y1,
                title=title, amount=amount, amount_raw=amount_raw,
                payer=payer, payee=payee, date=date,
                receipt_no=receipt_no, remark=remark,
                bank_type=bank, text=text,
                payer_account=payer_account, payee_account=payee_account,
            ))

        # 去重：同一金额+日期+回单号视为同一笔回单
        # （平安银行PDF中同一笔回单的标题关键词可能出现在多个文本块中，
        #   导致_find_splits产生多个分割点，造成重复切片）
        seen = set()
        deduped = []
        for s in slices:
            key = (round(s.amount, 2), s.date, s.receipt_no, s.page_idx)
            if key not in seen:
                seen.add(key)
                deduped.append(s)
        return deduped

    def extract_all(self) -> List[ReceiptSlice]:
        """解析PDF中所有回单"""
        self._open()
        self.slices.clear()

        for pi in range(len(self.doc)):
            blocks = self.doc[pi].get_text('blocks')
            self.slices.extend(self._slice_page(pi, blocks))

        return self.slices

    def match(self, amounts: List[float], tolerance: float = 0.01) -> Dict[float, List[ReceiptSlice]]:
        """按金额匹配回单，返回 {金额: [匹配切片]}"""
        result = {a: [] for a in amounts}
        for s in self.slices:
            for a in amounts:
                if abs(s.amount - a) <= tolerance:
                    result[a].append(s)
        return result

    # ── 裁剪保存 ──

    def cut_and_save(self, slice_obj: ReceiptSlice, output_path: str, margin: float = 5.0) -> str:
        """将单笔回单裁剪保存为独立PDF"""
        self._open()
        page = self.doc[slice_obj.page_idx]
        rect = page.rect

        # 裁剪区域（左右全宽，上下用y坐标±边距）
        clip = fitz.Rect(
            0,
            max(0, slice_obj.y_top - margin),
            rect.width,
            min(rect.height, slice_obj.y_bottom + margin)
        )

        # 创建新PDF
        new_doc = fitz.open()
        new_page = new_doc.new_page(width=rect.width, height=clip.height)

        # 把原页面内容渲染到裁剪区域
        new_page.show_pdf_page(
            fitz.Rect(0, 0, rect.width, clip.height),
            self.doc,
            slice_obj.page_idx,
            clip=clip
        )

        # 确保目录存在
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        new_doc.save(output_path)
        new_doc.close()
        return output_path

    def preview(self, slice_obj: ReceiptSlice, png_path: str, zoom: float = 2.0) -> str:
        """生成预览PNG"""
        self._open()
        page = self.doc[slice_obj.page_idx]
        clip = fitz.Rect(
            0, max(0, slice_obj.y_top - 5),
            page.rect.width, min(page.rect.height, slice_obj.y_bottom + 5)
        )
        mat = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat, clip=clip)
        pix.save(png_path)
        return png_path


# ───────────────────────────── 对外API ─────────────────────────────

def cut_receipt_by_amount(
    pdf_path: str,
    target_amount: float,
    output_dir: str = "./cut_receipts/",
    tolerance: float = 0.01,
    on_match: Optional[Callable] = None,
    on_skip: Optional[Callable] = None,
) -> List[str]:
    """
    从银行回单PDF中按金额提取匹配的回单。

    Args:
        pdf_path: 回单PDF文件路径
        target_amount: 目标金额
        output_dir: 输出目录
        tolerance: 金额容差（默认0.01）
        on_match: 回调函数(slice_obj, output_path)
        on_skip: 回调函数(slice_obj, reason)

    Returns:
        保存成功的文件路径列表
    """
    cutter = ReceiptCutter(pdf_path)
    slices = cutter.extract_all()

    results = []
    matched = False
    for s in slices:
        if abs(s.amount - target_amount) <= tolerance:
            matched = True
            filename = s.to_filename()
            out_path = os.path.join(output_dir, filename)

            # 避免覆盖
            counter = 1
            base, extn = os.path.splitext(out_path)
            while os.path.exists(out_path):
                out_path = f"{base}_{counter}{extn}"
                counter += 1

            cutter.cut_and_save(s, out_path)
            results.append(out_path)

            if on_match:
                on_match(s, out_path)
        else:
            if on_skip:
                on_skip(s, f"金额不匹配 (¥{s.amount:,.2f} ≠ ¥{target_amount:,.2f})")

    if not matched:
        log_console(f"⚠️ {os.path.basename(pdf_path)}: 未找到金额 ¥{target_amount:,.2f} 的回单", _LOG_OP)

    cutter.close()
    return results


def batch_cut_receipts(
    pdf_paths: List[str],
    amount_map: Dict[str, float],
    output_dir: str = "./cut_receipts/",
    tolerance: float = 0.01,
) -> Dict[str, List[str]]:
    """
    批量处理多个回单PDF。

    Args:
        pdf_paths: PDF文件路径列表
        amount_map: {pdf文件名关键词: 目标金额}，用于匹配对应的PDF
        output_dir: 输出目录
        tolerance: 金额容差

    Returns:
        {pdf路径: [输出文件路径列表]}
    """
    results = {}
    for pdf_path in pdf_paths:
        basename = os.path.basename(pdf_path)
        target = None
        for keyword, amount in amount_map.items():
            if keyword in basename or keyword in pdf_path:
                target = amount
                break

        if target is None:
            log_console(f"⏭️ 跳过 {basename}: 未找到对应的目标金额", _LOG_OP)
            continue

        log_console(f"\n📄 处理: {basename}", _LOG_OP)
        print(f"   目标金额: ¥{target:,.2f}")

        out_list = cut_receipt_by_amount(pdf_path, target, output_dir, tolerance)
        results[pdf_path] = out_list

    return results


# ───────────────────────────── CLI ─────────────────────────────

def parse_amounts(text: str) -> List[float]:
    """解析用户输入的金额字符串"""
    amounts = []
    for part in re.split(r'[,，;；\s]+', text.strip()):
        if not part:
            continue
        clean = part.replace(',', '').replace('，', '').strip()
        try:
            amounts.append(float(clean))
        except ValueError:
            continue
    return amounts


def main() -> None:
    parser = argparse.ArgumentParser(
        description="银行回单精准切分工具 - 从多笔回单PDF中提取匹配金额的单笔回单",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 切分单笔PDF，匹配780元
  python receipt_cutter.py -p "回单.pdf" -a 780.00

  # 批量处理，匹配多个金额
  python receipt_cutter.py -p "回单.pdf" -a "780.00,680.00,11400.00"

  # 指定输出目录
  python receipt_cutter.py -p "回单.pdf" -a 780.00 -o ./output/

  # 处理整个文件夹
  python receipt_cutter.py -d "./回单目录/" -a 780.00 -o ./output/
        """
    )
    parser.add_argument("-p", "--pdf", help="输入PDF文件路径")
    parser.add_argument("-d", "--dir", help="输入PDF文件夹（批量处理）")
    parser.add_argument("-a", "--amount", required=True, help="目标金额（支持多值，逗号分隔）")
    parser.add_argument("-o", "--output", default="./cut_receipts/", help="输出目录（默认: ./cut_receipts/）")
    parser.add_argument("--tolerance", type=float, default=0.01, help="金额匹配容差（默认: 0.01）")
    parser.add_argument("--preview", action="store_true", help="同时生成预览图")
    args = parser.parse_args()

    if not args.pdf and not args.dir:
        parser.error("请指定 --pdf 或 --dir 参数")

    target_amounts = parse_amounts(args.amount)
    if not target_amounts:
        parser.error("无法解析目标金额")

    # 收集PDF文件
    pdf_files = []
    if args.pdf:
        pdf_files = [args.pdf]
    elif args.dir:
        for root, _, files in os.walk(args.dir):
            for f in files:
                if f.lower().endswith('.pdf'):
                    pdf_files.append(os.path.join(root, f))
        print(f"📂 从目录中找到 {len(pdf_files)} 个PDF文件")

    # 处理
    os.makedirs(args.output, exist_ok=True)
    total_saved = 0
    total_skipped = 0

    for pdf_path in pdf_files:
        cutter = ReceiptCutter(pdf_path)
        slices = cutter.extract_all()
        print(f"\n📄 {os.path.basename(pdf_path)}: 识别到 {len(slices)} 笔回单")
        for s in slices:
            print(f"   • {s.title:20s} ¥{s.amount:>12,.2f}  {s.date}  {s.payer}→{s.payee}  {s.remark}")

        matched_any = False
        for target in target_amounts:
            for s in slices:
                if abs(s.amount - target) <= args.tolerance:
                    matched_any = True
                    filename = s.to_filename()
                    out_path = os.path.join(args.output, filename)

                    counter = 1
                    base, extn = os.path.splitext(out_path)
                    while os.path.exists(out_path):
                        out_path = f"{base}_{counter}{extn}"
                        counter += 1

                    cutter.cut_and_save(s, out_path)
                    total_saved += 1
                    print(f"   ✅ 匹配 ¥{target:,.2f} → 保存: {os.path.basename(out_path)}")

                    # 生成预览图
                    if args.preview:
                        preview_path = out_path.replace('.pdf', '.png')
                        cutter.preview(s, preview_path)
                        print(f"      🖼️  预览: {os.path.basename(preview_path)}")

        if not matched_any:
            total_skipped += 1
            log_console("   ❌ 未匹配任何金额", _LOG_OP)

        cutter.close()

    print(f"\n{'='*60}")
    log_console(f"✅ 处理完成: 保存 {total_saved} 笔，跳过 {total_skipped} 个文件", _LOG_OP)
    print(f"📁 输出目录: {os.path.abspath(args.output)}")


if __name__ == "__main__":
    main()
