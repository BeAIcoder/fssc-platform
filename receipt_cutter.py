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

import config

from utils.text_utils import normalize_company_name
from utils.bank_parsers import (
    parse_boc_fields as _parse_boc_fields_impl,
    parse_ccb_fields as _parse_ccb_fields_impl,
)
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

# 建行名称单元格内的终止行：名称之后出现这些行即停止拼接
_CCB_LABEL_LINE_RE = re.compile(
    r'^(付\s*款\s*人|收\s*款\s*人|账\s*号|开\s*户\s*行|金\s*额|凭\s*证|结\s*算'
    r'|用\s*途|打\s*印|No|流\s*水\s*号|币\s*别|交\s*易\s*机\s*构|下\s*载\s*次\s*数)'
)
# 竖排标签整词（拼接后比对，兼容被拆成单字行的情况）
_CCB_STOP_WORDS = (
    "付款人", "收款人", "账号", "开户行", "金额", "凭证",
    "结算", "用途", "打印", "流水号", "币别", "交易机构",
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
        name = name.replace(config.COMPANY_FULL_NAME, config.COMPANY_SHORT)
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
    def _ccb_names_by_column(region: List) -> tuple:
        """按列解析建行回单 付款人/收款人 名称（左列=付款人，右列=收款人）。

        建行「单位客户专用回单」是左右两列表格，付款人在左、收款人在右。
        但切片文本由文本块按 (y, x) 排序拼接，两列的值会交错，
        按出现顺序取名称会把付款人/收款人对调（实测 189,000 元回单：
        回单付款人显示成收款方「碧鸡街道…」）；同一单元格内换行的长名称
        （「…代管\n中心」）也只取到首行而截断。

        这里改用块几何：取含「全 称」标签的块，拼接标签后、下一个标签行
        之前的各行作为名称，再按块 x 坐标排序落位。

        Args:
            region: 该笔回单区域内的文本块列表。

        Returns:
            (payer, payee)；无法按列解析时返回 ("", "")，由调用方回退原逻辑。
        """
        cells: list = []
        for b in region:
            lines = [ln.strip() for ln in (b[4] or "").split("\n") if ln.strip()]
            label_idx = None
            for i, ln in enumerate(lines):
                if re.fullmatch(r"(付\s*款\s*人\s*|收\s*款\s*人\s*)?全\s*称", ln):
                    label_idx = i
                    break
            if label_idx is None:
                continue
            parts: list = []
            for idx in range(label_idx + 1, len(lines)):
                if _CCB_LABEL_LINE_RE.match(lines[idx]):
                    break
                # 竖排标签会被拆成单字行（"收"/"款"/"人"），
                # 用后续几行拼回整词判断，避免把标签并进名称
                tail = "".join(lines[idx:idx + 4])
                if any(tail.startswith(w) for w in _CCB_STOP_WORDS):
                    break
                parts.append(lines[idx])
            name = "".join(parts).strip()
            if name and "账" not in name and "号" not in name:
                cells.append((b[0], name))
        cells.sort(key=lambda t: t[0])
        payer = cells[0][1] if len(cells) > 0 else ""
        payee = cells[1][1] if len(cells) > 1 else ""
        return payer, payee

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
        """解析中国银行回单字段（委托给 utils.bank_parsers.parse_boc_fields）。"""
        return _parse_boc_fields_impl(text)

    @staticmethod
    def _parse_ccb_fields(text: str) -> dict:
        """解析建设银行回单字段（委托给 utils.bank_parsers.parse_ccb_fields）。"""
        return _parse_ccb_fields_impl(text)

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

    @staticmethod
    def _blocks_in_region(blocks: List, y0: float, y1: float) -> List:
        """收集中心点落在 [y0, y1] 区间内的文本块。

        用块中心点而非"块完全包含"判定：页面底部最后一张回单的长文本块
        （如平安「温馨提示」多行说明）常跨越区间边界，完全包含判定会把
        该张的金额/回单号块整块排除，导致该笔回单解析失败被过滤（实测
        丢失 90,436.41 回单）。

        Args:
            blocks: fitz 文本块列表 [(x0, y0, x1, y1, text, ...), ...]。
            y0: 区间上界 Y。
            y1: 区间下界 Y。

        Returns:
            中心点在区间内的文本块列表。
        """
        region = []
        for b in blocks:
            center = (b[1] + b[3]) / 2
            if y0 - 5 <= center <= y1 + 5:
                region.append(b)
        return region

    def _slice_page(self, page_idx: int, blocks: List) -> List[ReceiptSlice]:
        """将单页切分为多笔回单"""
        slices = []
        splits = self._find_splits(blocks)
        page_h = self.doc[page_idx].rect.height

        for i in range(len(splits)):
            y0 = splits[i]
            y1 = splits[i + 1] if (i + 1) < len(splits) else page_h

            # 收集该区域的文本块（按块中心点归属，容忍跨界长块）
            region = self._blocks_in_region(blocks, y0, y1)
            if not region:
                continue

            region.sort(key=lambda b: (b[1], b[0]))
            text = '\n'.join(b[4].strip() for b in region)

            # 判断银行类型
            bank = self._detect_bank(text)

            # 专用解析器仅在**版式确定**（标题命中）时使用。
            # _detect_bank 的银行名称兜底（收款人开户行干扰）会误判版式——
            # 如平安回单收款人为建行开户 → 误判 ccb → 建行解析器解析平安
            # 版式全空 → 该笔回单被过滤丢失（实测丢 90,436.41）。兜底检测
            # 的 bank_type 仍保留（供报告显示），解析走通用分支。
            specialized_layout = (
                '中国建设银行单位客户专用回单' in text
                or '电子缴税付款凭证' in text
                or ('国内支付业务' in text and '回单' in text)
            )
            use_specialized = bank in ('boc', 'ccb') and specialized_layout

            # 提取字段 - 中国银行用专用解析器
            if bank == 'boc' and use_specialized:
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
            elif bank == 'ccb' and use_specialized:
                ccb_data = self._parse_ccb_fields(text)
                amount = ccb_data['amount']
                amount_raw = ccb_data['amount_raw']
                payer = ccb_data['payer']
                payee = ccb_data['payee']
                # 两列表格（左付款人/右收款人）：按列几何纠偏名称与跨行截断
                col_payer, col_payee = self._ccb_names_by_column(region)
                if col_payer and col_payee:
                    payer, payee = col_payer, col_payee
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

    @staticmethod
    def _snap_clip_bounds(page, y_top: float, y_bottom: float,
                          margin: float = 5.0) -> tuple:
        """把裁切矩形吸附到本回单内容的真实边界，避免切进相邻回单。

        直接按 [y_top-margin, y_bottom+margin] 裁切会把**下一张回单的抬头**
        （红色标尺线、标题行）切进来——实测平安回单两张之间只隔 48pt 空白，
        而下一张标题行横跨边界，切片底部出现半行标题和半条标尺线，
        即「残留不完整的格式和图案」。

        做法：取中心点落在 [y_top, y_bottom] 内的**文本行**与**整体在区间内
        的图元**（印章/边框不切断），上下各留 margin；再用相邻回单的文字行
        做护栏——上界不越过上一张最后一行的底部，下界不越过下一张第一行的
        顶部，保证切片只含本回单内容。

        Args:
            page: PyMuPDF 页面对象。
            y_top: 切片区域上界（本回单标题的 y0）。
            y_bottom: 切片区域下界（下一张标题的 y0 或页底）。
            margin: 内容外边距（pt）。

        Returns:
            (top, bottom) 已夹紧到页面范围内的裁切边界。
        """
        lines: list[tuple] = []
        try:
            d = page.get_text("dict")
        except Exception:
            d = {"blocks": []}
        for blk in d.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                bbox = ln.get("bbox")
                if not bbox:
                    continue
                lines.append((bbox[1], bbox[3]))

        inside = [(y0, y1) for y0, y1 in lines
                  if y_top - 1 <= (y0 + y1) / 2 <= y_bottom + 1]
        # 图元（边框/印章/标尺线）整体落在区间内的一并算作本回单内容，
        # 否则裁切会把只露一半的印章切残
        try:
            for dr in page.get_drawings():
                r = dr["rect"]
                if r.y1 > r.y0 and r.y0 >= y_top - 1 and r.y1 <= y_bottom + 1:
                    inside.append((r.y0, r.y1))
        except Exception:
            pass

        page_h = page.rect.height
        if not inside:
            return max(0.0, y_top - margin), min(page_h, y_bottom + margin)

        top = min(y0 for y0, _ in inside) - margin
        bottom = max(y1 for _, y1 in inside) + margin

        # 护栏：不越入相邻回单的文字行
        above = [y1 for y0, y1 in lines if (y0 + y1) / 2 < y_top - 1]
        below = [y0 for y0, y1 in lines if (y0 + y1) / 2 > y_bottom + 1]
        if above:
            top = max(top, max(above) + 1)
        if below:
            bottom = min(bottom, min(below) - 1)

        return max(0.0, top), min(page_h, bottom)

    def cut_and_save(self, slice_obj: ReceiptSlice, output_path: str, margin: float = 5.0) -> str:
        """将单笔回单裁剪保存为独立PDF"""
        self._open()
        page = self.doc[slice_obj.page_idx]
        rect = page.rect

        # 裁剪区域：吸附到本回单内容边界（不切进相邻回单的抬头/标尺线）
        top, bottom = self._snap_clip_bounds(
            page, slice_obj.y_top, slice_obj.y_bottom, margin)
        clip = fitz.Rect(0, top, rect.width, bottom)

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
        try:
            new_doc.save(output_path)
        finally:
            new_doc.close()  # save 失败也必须释放句柄
        return output_path

    def preview(self, slice_obj: ReceiptSlice, png_path: str, zoom: float = 2.0) -> str:
        """生成预览PNG"""
        self._open()
        page = self.doc[slice_obj.page_idx]
        top, bottom = self._snap_clip_bounds(
            page, slice_obj.y_top, slice_obj.y_bottom, 5.0)
        clip = fitz.Rect(0, top, page.rect.width, bottom)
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
