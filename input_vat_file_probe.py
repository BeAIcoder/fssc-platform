"""进项台账·附件发票判定与文本提取（自 input_vat_ledger.py 拆分，2026-10-01）。

职责单一：判断一个附件文件是不是发票（名称/内容两级判定）、提取逐页文本
供发票解析。被 input_vat_ledger 导入回挂，对外接口与原模块完全一致。
"""
from __future__ import annotations

from pathlib import Path

from invoice_pdf_parser import (
    KNOWN_BUYER_TAXIDS,
    is_ticket_page_text,
    parse_invoice_pdf,
)

#: 发票类附件的文件名关键词（含旅客运输票据——原先只认「发票」会漏采
#: 行程单/火车票/汽车票附件，实测 8 月差旅单附件名为「电子行程单」）
INVOICE_FILE_KEYWORDS = ("发票", "invoice", "票据", "行程单", "火车票",
                         "汽车票", "客票", "航空", "铁路", "完税", "税收")

#: 明确的非发票附件名关键词（命中即排除，优先于发票关键词；
#: 实测 9 月误收/噪声：营业执照注销凭证、税局申报截图、银行付款回单、
#: 保证金收据、支付凭证、采购明细截图等）
_NON_INVOICE_NAME_KEYWORDS = (
    "水单", "合同", "协议", "通知", "审批单", "方案", "抄清", "小票",
    "验收单", "明细表", "申请书", "会签表", "清单", "汇总表", "简报",
    "意见表", "记录", "营业执照", "申报", "回单", "收据", "凭证",
    "截图", "对账", "认领", "情况", "运单", "发放明细", "工资表",
    "结算单", "付款申请", "借款", "报销标准", "题板",
)

#: 图片类发票扩展名（需转 PDF 后解析）
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".webp")

#: 非发票凭证特征（内容判定排除——实测 9 月误收：营业执照/申报截图/
#: **增值税及附加税费申报表**（申报表上有"增值税"字样但无价税合计）/
#: 付款回单/收据/汇款凭证/明细表等被当发票收进）
_NON_INVOICE_TEXT_MARKERS = (
    "营业执照", "统一社会信用代码证", "开户许可证", "申报截图", "申报表",
    "纳税申报", "税收缴款书", "完税凭证", "印花税", "残疾人就业保障金",
    "付款回单", "收款回单", "汇款凭证", "支付凭证", "银行回单", "对账单",
    "收据", "保证金", "认领截图", "经营主体情况", "采购明细", "运单明细",
    "计提表", "发放明细", "工资表", "考勤", "验收单", "配送清单",
)

#: 图片类发票的必要内容特征（图片仅在同时命中时收，避免截图误收）
_IMAGE_INVOICE_MARKERS = ("发票", "行程单", "客票", "增值税", "价税合计")


def _pdf_first_page_text(path: Path) -> str:
    """取 PDF 首页文本（内容判定用；失败返回空串）。"""
    try:
        import fitz
        doc = fitz.open(str(path))
        try:
            return doc[0].get_text() or "" if doc.page_count else ""
        finally:
            doc.close()
    except Exception:
        return ""


def is_invoice_like_by_content(path: Path) -> bool:
    """按**内容**判定附件是否发票（文件名不可靠时兜底）。

    实测 9 月：发票补录单的发票附件名为 UUID（bc858913-….pdf），
    文件名关键词判定必然漏采；付款单的发票也常为 UUID。故读取首页文本，
    命中发票/票据特征即认定为发票类。
    **排除非发票凭证**（营业执照/申报截图/回单/收据/明细表等——实测误收）。
    图片类（jpg/png）无文本层，返回 False（改由文件名+扩展名兜底）。
    """
    if path.suffix.lower() != ".pdf":
        return False
    text = _pdf_first_page_text(path)
    if not text:
        return False
    t = normalize_for_match(text)
    # 非发票凭证优先排除
    if any(mk in t for mk in _NON_INVOICE_TEXT_MARKERS):
        # 但确实含「价税合计/发票号码」的仍是发票（凭证附印发票的情形极少）
        if "价税合计" not in t and "发票号码" not in t:
            return False
    if "价税合计" in t or "发票号码" in t:
        return True
    if is_ticket_page_text(t):
        return True
    return any(kw in t for kw in ("增值税专用发票", "增值税普通发票",
                                  "电子发票", "数电票", "旅客运输"))


def normalize_for_match(text: str) -> str:
    """轻量归一（NFKC）——与解析器口径一致，避免康熙部首漏判。"""
    import unicodedata
    return unicodedata.normalize("NFKC", str(text or ""))


def _is_invoice_like(path: Path) -> bool:
    """附件是否发票类（含旅客运输票据与图片发票）。

    判定顺序（**名称排除优先于 invoice 子目录放行**——实测
    「增值税及附加税费申报表.pdf」因文件名含「增值税」被分类进
    invoice/ 目录，子目录放行先行会把申报表当发票收进）：
    ①明确非发票关键词排除（水单/合同/**申报表**/验收单/回单/收据…）
    ②invoice 子目录放行（BatchExporterV5 分类结果）
    ③文件名关键词（发票/行程单/火车票/汽车票/客票…）
    ④内容判定（UUID 名 PDF 的关键兜底，含非发票凭证再排除）
    ⑤图片仅在文件名含发票/票据字样时收
    """
    name = path.name.lower()
    if any(kw in name for kw in _NON_INVOICE_NAME_KEYWORDS):
        return False
    if path.parent.name == "invoice":
        return True
    if any(kw.lower() in name for kw in INVOICE_FILE_KEYWORDS):
        return True
    if path.suffix.lower() == ".pdf":
        return is_invoice_like_by_content(path)
    # 图片：仅在文件名含发票类字样时收（纯扩展名兜底会把截图/凭证收进来）
    return False


def extract_file_text_for_parse(path: Path) -> list[str]:
    """取文件逐页文本用于发票解析（图片发票无文本层返回空列表）。

    图片类文件先转 PDF 再读文本层；纯扫描图（无文本层）返回空列表，
    由调用方按「需人工核对」保留进台账与打印册。
    """
    import fitz
    texts: list[str] = []
    try:
        if path.suffix.lower() in _IMAGE_EXTS:
            # 图片发票：先用 fitz 打开图片看有无内嵌文本（多数纯扫描图没有）
            try:
                img_doc = fitz.open(str(path))
                try:
                    for i in range(img_doc.page_count):
                        texts.append(img_doc[i].get_text() or "")
                finally:
                    img_doc.close()
            except Exception:
                return []
            return texts
        doc = fitz.open(str(path))
        try:
            for i in range(doc.page_count):
                texts.append(doc[i].get_text() or "")
        finally:
            doc.close()
    except Exception:
        return []
    return texts


def parse_any_invoice_file(path: Path,
                           buyer_taxids=KNOWN_BUYER_TAXIDS) -> list[dict]:
    """解析任意发票类文件（PDF 或图片），返回记录列表。

    PDF 走逐页文本解析；图片/扫描件无文本层时返回空列表（调用方兜底）。
    """
    if path.suffix.lower() in _IMAGE_EXTS:
        records: list[dict] = []
        for i, text in enumerate(extract_file_text_for_parse(path)):
            if not text or not (("价税合计" in text) or is_ticket_page_text(text)
                                or ("发票号码" in text)):
                continue
            from invoice_pdf_parser import parse_invoice_text, parse_ticket_text
            rec = (parse_ticket_text(text) if is_ticket_page_text(text)
                   else parse_invoice_text(text, buyer_taxids=buyer_taxids))
            if rec:
                rec["page_no"] = i + 1
                rec["source_file"] = path.name
                rec.setdefault("confidence", "medium")
                records.append(rec)
        return records
    return parse_invoice_pdf(path, buyer_taxids=buyer_taxids)
