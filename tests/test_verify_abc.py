# verify_abc 单元测试 — 聚焦 classify_page / verify_page_order 纯函数

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import verify_abc


class TestClassifyPage:
    """测试 classify_page 页面分类"""

    def test_empty_text(self):
        assert verify_abc.classify_page("") == "附件"

    def test_voucher(self):
        assert verify_abc.classify_page("记账凭证\n摘要信息") == "凭证"
        assert verify_abc.classify_page("记-1234号凭证\n摘要") == "凭证"

    def test_receipt(self):
        assert verify_abc.classify_page("银行回单\n付款信息") == "回单"
        assert verify_abc.classify_page("收付款业务回单\n详情") == "回单"
        assert verify_abc.classify_page("国内支付业务付款回单\n详情") == "回单"

    def test_payment(self):
        assert verify_abc.classify_page("合同付款单\n编号:001") == "付款单"
        assert verify_abc.classify_page("差旅报销单\n金额:100") == "付款单"
        assert verify_abc.classify_page("业务招待报销单\n明细") == "付款单"
        assert verify_abc.classify_page("付款单\n编号:002") == "付款单"

    def test_approval(self):
        assert verify_abc.classify_page("审批日志\n通过") == "审批流程"
        assert verify_abc.classify_page("审批历史\n时间") == "审批流程"
        assert verify_abc.classify_page("财务共享\n流程") == "审批流程"

    def test_invoice(self):
        assert verify_abc.classify_page("增值税电子发票\n金额") == "发票"
        assert verify_abc.classify_page("电子发票\n税额") == "发票"
        assert verify_abc.classify_page("收据\n金额:100") == "发票"

    def test_attachment_default(self):
        assert verify_abc.classify_page("其他内容\n无关键词") == "附件"

    def test_payment_over_approval(self):
        """付款单优先于审批流程"""
        text = "合同付款单审批日志"
        assert verify_abc.classify_page(text) == "付款单"


class TestVerifyPageOrder:
    """测试 verify_page_order"""

    def test_ordered_correctly(self):
        """凭证→回单→付款单→发票→附件→审批 有序"""
        doc = MagicMock()
        doc.page_count = 6
        pages = ["记账凭证\n", "银行回单\n", "付款单\n", "增值税发票\n", "其他附件\n", "审批日志\n"]
        doc.__getitem__ = MagicMock(side_effect=lambda i: MagicMock(get_text=lambda: pages[i]))
        ok, cats = verify_abc.verify_page_order(doc)
        assert ok is True
        assert cats == ["凭证", "回单", "付款单", "发票", "附件", "审批流程"]

    def test_ordered_wrong(self):
        """付款单在凭证前面应返回无序"""
        doc = MagicMock()
        doc.page_count = 2
        pages = ["付款单\n", "记账凭证\n"]
        doc.__getitem__ = MagicMock(side_effect=lambda i: MagicMock(get_text=lambda: pages[i]))
        ok, cats = verify_abc.verify_page_order(doc)
        assert ok is False

    def test_single_page(self):
        """单页文档总是有序"""
        doc = MagicMock()
        doc.page_count = 1
        doc.__getitem__ = MagicMock(side_effect=lambda i: MagicMock(get_text=lambda: "记账凭证\n"))
        ok, cats = verify_abc.verify_page_order(doc)
        assert ok is True
        assert cats == ["凭证"]

    def test_empty_doc(self):
        """空文档总是有序"""
        doc = MagicMock()
        doc.page_count = 0
        ok, cats = verify_abc.verify_page_order(doc)
        assert ok is True
        assert cats == []


class TestExtractAmountsFromPdf:
    """测试 extract_amounts_from_pdf"""

    def test_simple_amount(self):
        doc = MagicMock()
        doc.page_count = 1
        doc.__getitem__ = MagicMock(side_effect=lambda i: MagicMock(get_text=lambda: "金额: 1,700.00 元"))
        amounts = verify_abc.extract_amounts_from_pdf(doc)
        assert 1700.0 in amounts

    def test_multiple_amounts(self):
        doc = MagicMock()
        doc.page_count = 1
        doc.__getitem__ = MagicMock(side_effect=lambda i: MagicMock(get_text=lambda: "申请:1,000.00 实付:2,000.50"))
        amounts = verify_abc.extract_amounts_from_pdf(doc)
        assert 1000.0 in amounts
        assert 2000.5 in amounts

    def test_no_amounts(self):
        doc = MagicMock()
        doc.page_count = 1
        doc.__getitem__ = MagicMock(side_effect=lambda i: MagicMock(get_text=lambda: "无金额文本"))
        amounts = verify_abc.extract_amounts_from_pdf(doc)
        # 可能提取到纯数字，但应 > 0.01
        for a in amounts:
            assert a > 0.01


class TestExtractPayeesFromPdf:
    """测试 extract_payees_from_pdf"""

    def test_extract_payee(self):
        doc = MagicMock()
        doc.page_count = 1
        doc.__getitem__ = MagicMock(side_effect=lambda i: MagicMock(get_text=lambda: "收款人名称:示例商业管理有限公司"))
        payees = verify_abc.extract_payees_from_pdf(doc)
        assert "示例商业管理有限公司" in payees

    def test_extract_multiple_payees(self):
        doc = MagicMock()
        doc.page_count = 1
        doc.__getitem__ = MagicMock(side_effect=lambda i: MagicMock(get_text=lambda: "收款人:张三\n收款人名称:李四"))
        payees = verify_abc.extract_payees_from_pdf(doc)
        assert "张三" in payees
        assert "李四" in payees

    def test_no_payees(self):
        doc = MagicMock()
        doc.page_count = 1
        doc.__getitem__ = MagicMock(side_effect=lambda i: MagicMock(get_text=lambda: "无收款人信息"))
        payees = verify_abc.extract_payees_from_pdf(doc)
        assert len(payees) == 0


class TestLoadLedger:
    """测试 load_ledger 委托"""

    def test_load_ledger_delegates(self):
        """load_ledger 应委托给 utils.ledger_utils.load_ledger_records"""
        mock_records = [{"单据编号": "DOC001"}]
        with patch("verify_abc.load_ledger_records", return_value=mock_records):
            result = verify_abc.load_ledger()
        assert result == mock_records
