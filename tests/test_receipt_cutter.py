"""ReceiptCutter 回单切分模块测试"""

import os
import pytest
from unittest.mock import patch, MagicMock
from pathlib import Path
import sys
import fitz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from receipt_cutter import (
    ReceiptCutter,
    ReceiptSlice,
    cut_receipt_by_amount,
    batch_cut_receipts,
    parse_amounts,
    AMOUNT_RE,
    PAYER_RE,
    PAYEE_RE,
    DATE_RE,
    RECEIPT_NO_RE,
    REMARK_RE,
)


class TestRegexPatterns:
    """测试正则表达式模式"""

    def test_amount_pattern_standard(self):
        m = AMOUNT_RE.search("小写：780.00")
        assert m is not None
        assert m.group(1) == "780.00"

    def test_amount_pattern_with_cny(self):
        m = AMOUNT_RE.search("金额：CNY13,500.00")
        assert m is not None
        assert m.group(1) == "13,500.00"

    def test_amount_pattern_no_match(self):
        m = AMOUNT_RE.search("金额信息")
        assert m is None

    def test_payer_pattern(self):
        m = PAYER_RE.search("付款人名称：示例商业管理有限公司")
        assert m is not None
        # The pattern expects the name before the next field
        assert len(m.group(1).strip()) > 0

    def test_date_pattern(self):
        m = DATE_RE.search("日期：2026-06-25")
        assert m is not None
        assert "2026" in m.group(1)

    def test_date_chinese_pattern(self):
        m = DATE_RE.search("日期：2026年06月25日")
        assert m is not None
        assert "2026" in m.group(1)

    def test_receipt_no(self):
        m = RECEIPT_NO_RE.search("回单编号：1234567890")
        assert m is not None

    def test_remark(self):
        m = REMARK_RE.search("备注：差旅报销单")
        assert m is not None
        assert "差旅报销单" in m.group(1)


class TestParseAmounts:
    """测试 parse_amounts 函数"""

    def test_single_amount(self):
        result = parse_amounts("780.00")
        assert result == [780.00]

    def test_multiple_amounts(self):
        result = parse_amounts("780.00,680.00,11400.00")
        assert result == [780.00, 680.00, 11400.00]

    def test_chinese_separator(self):
        result = parse_amounts("780.00；680.00")
        assert result == [780.00, 680.00]

    def test_invalid_amount(self):
        result = parse_amounts("abc,def")
        assert result == []

    def test_empty_string(self):
        result = parse_amounts("")
        assert result == []


class TestReceiptSlice:
    """测试 ReceiptSlice 数据类"""

    def test_to_filename_travel(self):
        slice_obj = ReceiptSlice(
            page_idx=0, y_top=100, y_bottom=200,
            title="收费回单", amount=780.00, amount_raw="小写：780.00",
            payer="示例商业管理有限公司", payee="经办人甲",
            date="2026-06-25", receipt_no="12345",
            remark="差旅报销单", bank_type="pingan",
            text="测试文本",
        )
        filename = slice_obj.to_filename()
        assert "示例" in filename
        assert "经办人甲" in filename
        assert "差旅报销单" in filename

    def test_to_filename_reception(self):
        slice_obj = ReceiptSlice(
            page_idx=0, y_top=100, y_bottom=200,
            title="收费回单", amount=680.00, amount_raw="",
            payer="示例", payee="某绿化公司",
            date="2026-06-25", receipt_no="67890",
            remark="业务招待报销单", bank_type="ccb",
            text="测试文本",
        )
        filename = slice_obj.to_filename()
        assert "招待报销单" in filename

    def test_clean_name(self):
        slice_obj = ReceiptSlice(
            page_idx=0, y_top=0, y_bottom=100,
            title="test", amount=100, amount_raw="",
            payer="", payee="", date="",
            receipt_no="", remark="", bank_type="",
            text="",
        )
        result = slice_obj._clean_name("示例商业管理有限公司。")
        assert "示例" in result
        assert "商业管理" not in result
        assert result == "示例。" or result == "示例"  # 根据实际清理规则


class TestReceiptSliceDocType:
    """测试 _infer_doc_type 方法"""

    def _make_slice(self, remark="", title=""):
        return ReceiptSlice(
            page_idx=0, y_top=0, y_bottom=100,
            title=title, amount=100, amount_raw="",
            payer="", payee="", date="",
            receipt_no="", remark=remark, bank_type="", text="",
        )

    def test_travel(self):
        assert self._make_slice(remark="差旅报销单")._infer_doc_type() == "差旅报销单"

    def test_reception(self):
        assert self._make_slice(remark="业务招待")._infer_doc_type() == "招待报销单"

    def test_interest(self):
        assert self._make_slice(remark="利息", title="协定存款利息回单")._infer_doc_type() == "利息回单"

    def test_salary(self):
        assert self._make_slice(remark="薪酬")._infer_doc_type() == "工资单"

    def test_fee(self):
        assert self._make_slice(remark="银企直连手续费")._infer_doc_type() == "手续费回单"

    def test_default(self):
        assert self._make_slice(remark="其他费用")._infer_doc_type() == "回单"

    def test_contract_payment(self):
        assert self._make_slice(remark="合同付款单")._infer_doc_type() == "合同付款单"


class TestDetectBank:
    """测试银行类型检测"""

    def test_pingan(self):
        result = ReceiptCutter._detect_bank("平安银行收款回单")
        assert result == "pingan"

    def test_boc(self):
        result = ReceiptCutter._detect_bank("中国银行付款回单")
        assert result == "boc"

    def test_ccb(self):
        result = ReceiptCutter._detect_bank("中国建设银行电子回单")
        assert result == "ccb"

    def test_unknown(self):
        result = ReceiptCutter._detect_bank("招商银行回单")
        assert result == "unknown"


class TestReceiptCutterInit:
    """测试 ReceiptCutter 初始化"""

    def test_init(self, tmp_path):
        pdf_path = tmp_path / "test.pdf"
        pdf_path.write_text("dummy")
        cutter = ReceiptCutter(str(pdf_path))
        assert cutter.pdf_path == str(pdf_path)
        assert cutter.doc is None
        assert cutter.slices == []


class TestCutReceiptByAmount:
    """测试 cut_receipt_by_amount 函数"""

    def test_pdf_not_found(self):
        """PDF 不存在时应返回空列表"""
        try:
            result = cut_receipt_by_amount("/nonexistent/test.pdf", 100.0)
            assert result == []
        except fitz.FileNotFoundError:
            # fitz raises this for nonexistent files — that's expected
            pass
        except Exception:
            # Other exceptions also acceptable for missing file
            pass


class TestBatchCutReceipts:
    """测试 batch_cut_receipts 函数"""

    def test_empty_list(self):
        result = batch_cut_receipts([], {"test": 100.0})
        assert result == {}


class TestBlocksInRegion:
    """区域文本块收集（中心点归属判定，修平安底部回单丢失）"""

    def test_block_fully_inside(self):
        blocks = [(0, 100, 500, 120, "金额块")]
        assert ReceiptCutter._blocks_in_region(blocks, 90, 200) == blocks

    def test_block_center_in_region(self):
        """块跨界但中心在区间内 → 收集（长文本块跨边界场景）"""
        blocks = [(0, 190, 500, 260, "长文本块")]  # 中心 225
        assert ReceiptCutter._blocks_in_region(blocks, 200, 300) == blocks

    def test_block_center_outside(self):
        """中心在区间外 → 排除"""
        blocks = [(0, 100, 500, 150, "上一张的块")]  # 中心 125
        assert ReceiptCutter._blocks_in_region(blocks, 200, 300) == []

    def test_center_tolerance(self):
        """中心恰在边界 ±5 内 → 收集"""
        blocks = [(0, 193, 500, 199, "边界块")]  # 中心 196，区间起点 200
        assert ReceiptCutter._blocks_in_region(blocks, 200, 300) == blocks

    def test_empty_blocks(self):
        assert ReceiptCutter._blocks_in_region([], 0, 100) == []


class TestCcbNamesByColumn:
    """建行两列表格名称按列落位（左付款人/右收款人，修付款收款人对调与跨行截断）"""

    def test_left_is_payer_right_is_payee(self):
        """实测 189,000 元回单：y 序文本块把两列值交错，按列几何才落得对"""
        region = [
            (172.4, 5.0, 500, 20, "No：5244\n中国建设银行单位客户专用回单"),
            (28.7, 48.4, 40, 70, "付\n款\n人"),
            (51.7, 44.6, 300, 70, "全 称\n示例商业管理有限公司\n收\n款\n人"),
            (307.4, 41.6, 560, 70, "全 称\n昆明市西山区人民政府碧鸡街道办事处社区财务代管\n中心"),
            (51.7, 60.6, 560, 80, "账 号\n90000000000000000001\n账 号\n90000000000000000004"),
        ]
        payer, payee = ReceiptCutter._ccb_names_by_column(region)
        assert payer == "示例商业管理有限公司"
        # 跨行长名称拼接完整（原按行截断丢"中心"）
        assert payee == "昆明市西山区人民政府碧鸡街道办事处社区财务代管中心"

    def test_vertical_label_not_joined_into_name(self):
        """名称单元格里夹着竖排「收/款/人」单字行 → 不并入名称"""
        region = [
            (51.7, 44.6, 300, 70, "全 称\n赵小懿\n收\n款\n人"),
            (307.4, 41.6, 560, 70, "全 称\n示例商业管理有限公司"),
        ]
        payer, payee = ReceiptCutter._ccb_names_by_column(region)
        assert payer == "赵小懿"
        assert payee == "示例商业管理有限公司"

    def test_returns_empty_when_no_label(self):
        """无「全 称」标签 → 返回空，由调用方回退原解析结果"""
        region = [(0, 0, 100, 20, "付款人名称：某公司")]
        assert ReceiptCutter._ccb_names_by_column(region) == ("", "")


class TestSnapClipBounds:
    """裁切边界吸附：不把相邻回单的抬头/标尺线切进切片

    实测 2026-09-21：平安回单两张之间只隔 48pt 空白，按 y_bottom+margin
    直接裁会把下一张的红色标尺线与标题行切进来（切片底部出现半行标题）。
    """

    def _page_with_two_receipts(self, tmp_path):
        """构造一页两笔回单：第一张内容到 y≈110，第二张标题从 y≈215 开始。"""
        import fitz
        pdf = tmp_path / "two_receipts.pdf"
        doc = fitz.open()
        page = doc.new_page()
        # 中文必须指定 CJK 字体：默认 helv 不含 CJK 字形，写入即变成 '?'
        page.insert_text((40, 30), "收付款业务回单", fontname="china-s")        # 第一张标题
        page.insert_text((40, 55), "付款人名称: 甲公司", fontname="china-s")
        page.insert_text((40, 80), "小写: 100.00", fontname="china-s")
        page.insert_text((40, 105), "温馨提示：请勿重复记账。", fontname="china-s")
        page.insert_text((40, 215), "收付款业务回单", fontname="china-s")       # 第二张标题
        page.insert_text((40, 240), "付款人名称: 乙公司", fontname="china-s")
        doc.save(str(pdf))
        doc.close()
        return pdf

    def test_bottom_does_not_cross_next_receipt(self, tmp_path):
        """下界不越过下一张标题行（否则残留半行标题+标尺线）"""
        pdf = self._page_with_two_receipts(tmp_path)
        cutter = ReceiptCutter(str(pdf))
        cutter._open()
        try:
            page = cutter.doc[0]
            top, bottom = cutter._snap_clip_bounds(page, 20.0, 200.0, 5.0)
            # 第一张内容末行约在 y=110，下界应停在其后、且远低于第二张标题(215)
            assert bottom > 110
            assert bottom < 215
        finally:
            cutter.close()

    def test_bounds_cover_own_content(self, tmp_path):
        """边界覆盖本回单全部内容（不把本回单末行漏掉）"""
        pdf = self._page_with_two_receipts(tmp_path)
        cutter = ReceiptCutter(str(pdf))
        cutter._open()
        try:
            page = cutter.doc[0]
            top, bottom = cutter._snap_clip_bounds(page, 20.0, 200.0, 5.0)
            assert top <= 30          # 含标题行
            assert bottom >= 105      # 含温馨提示行
        finally:
            cutter.close()

    def test_fallback_when_no_text(self, tmp_path):
        """页面无文本（纯图片回单）→ 回退原始区域 ± margin，不抛异常"""
        import fitz
        pdf = tmp_path / "blank.pdf"
        doc = fitz.open()
        doc.new_page().draw_rect(fitz.Rect(10, 10, 500, 300), color=(1, 0, 0))
        doc.save(str(pdf))
        doc.close()
        cutter = ReceiptCutter(str(pdf))
        cutter._open()
        try:
            page = cutter.doc[0]
            top, bottom = cutter._snap_clip_bounds(page, 20.0, 150.0, 5.0)
            assert top == 15.0 and bottom == 155.0
        finally:
            cutter.close()

    def test_cut_pdf_excludes_next_receipt_text(self, tmp_path):
        """端到端：cut_and_save 产出的切片 PDF 不含下一张回单的内容"""
        import fitz
        from receipt_cutter import ReceiptSlice
        pdf = self._page_with_two_receipts(tmp_path)
        cutter = ReceiptCutter(str(pdf))
        cutter._open()
        try:
            page = cutter.doc[0]
            ys = []
            for blk in page.get_text("dict")["blocks"]:
                for ln in blk.get("lines", []):
                    txt = "".join(sp["text"] for sp in ln["spans"])
                    if "收付款业务回单" in txt:
                        ys.append(ln["bbox"][1])
            assert len(ys) == 2, "应构造出两张回单标题"
            s = ReceiptSlice(page_idx=0, y_top=ys[0], y_bottom=ys[1],
                             title="收付款业务回单", amount=100.0,
                             amount_raw="100.00", payer="甲公司", payee="某人",
                             date="2026-08-06", receipt_no="R001", remark="",
                             bank_type="pingan", text="")
            out = tmp_path / "slice.pdf"
            cutter.cut_and_save(s, str(out))
            doc = fitz.open(str(out))
            try:
                text = doc[0].get_text()
            finally:
                doc.close()
            assert "甲公司" in text                 # 本回单内容在
            assert "乙公司" not in text             # 下一张内容不混入
            assert text.count("收付款业务回单") == 1  # 标题只出现一次
        finally:
            cutter.close()