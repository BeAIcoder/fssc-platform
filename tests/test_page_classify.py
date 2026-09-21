# utils/page_classify 单元测试

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from utils.page_classify import (
    classify_file,
    is_payment_page,
    is_approval_page,
    is_mixed_page,
    is_pure_payment_page,
    CATEGORY_ORDER,
    PAYMENT_TITLE_KEYWORDS,
    APPROVAL_PAGE_KEYWORDS,
)


class TestIsPaymentPage:
    """测试 is_payment_page"""

    def test_empty_text(self):
        assert is_payment_page("") is False
        assert is_payment_page(None) is False

    def test_payment_title_first_line(self):
        assert is_payment_page("合同付款单\n明细内容") is True
        assert is_payment_page("差旅报销单\n内容") is True
        assert is_payment_page("业务招待报销单\n内容") is True

    def test_approval_page_not_payment(self):
        assert is_payment_page("审批人：张三\n审批结果：通过") is False

    def test_keyword_not_first_line(self):
        assert is_payment_page("摘要\n合同付款单在第二行") is False


class TestIsApprovalPage:
    """测试 is_approval_page"""

    def test_empty_text(self):
        assert is_approval_page("") is False

    def test_approval_keywords(self):
        assert is_approval_page("审批人：张三") is True
        assert is_approval_page("审批结果：通过") is True

    def test_submit_and_approve(self):
        assert is_approval_page("提交审批\n同意") is True

    def test_plain_text(self):
        assert is_approval_page("普通发票内容") is False


class TestIsMixedPage:
    """测试 is_mixed_page"""

    def test_both_payment_and_approval(self):
        assert is_mixed_page("合同付款单\n审批人：张三") is True

    def test_payment_only(self):
        assert is_mixed_page("合同付款单\n明细") is False

    def test_approval_only(self):
        assert is_mixed_page("审批人：张三") is False

    def test_empty(self):
        assert is_mixed_page("") is False


class TestIsPurePaymentPage:
    """测试 is_pure_payment_page"""

    def test_pure_payment(self):
        assert is_pure_payment_page("合同付款单\n金额：1000元") is True

    def test_mixed_not_pure(self):
        assert is_pure_payment_page("合同付款单\n审批人：张三") is False

    def test_non_payment_first_line(self):
        assert is_pure_payment_page("审批人：张三\n合同付款单") is False

    def test_empty(self):
        assert is_pure_payment_page("") is False


class TestClassifyFile:
    """测试 classify_file"""

    def test_old_merge_skipped(self):
        assert classify_file("some_doc_合并.pdf", "DOC001") == "OLD_MERGE"

    def test_voucher_records(self):
        assert classify_file("凭证_2026-01_记-17.pdf", "DOC001") == "VOUCHER_RECORDS"

    def test_receipt_by_name(self):
        assert classify_file("银行回单.pdf", "DOC001") == "RECEIPT"
        assert classify_file("付款回单.pdf", "DOC001") == "RECEIPT"

    def test_receipt_by_company_code(self):
        assert classify_file("90001CE001.pdf", "DOC001") == "RECEIPT"
        assert classify_file("90003CE002.pdf", "DOC001") == "RECEIPT"

    def test_payment_keywords(self):
        assert classify_file("报销单审批表.pdf", "DOC001") == "PAYMENT"

    def test_approval_print_prefix(self):
        assert classify_file("print_202601_记5.pdf", "DOC001") == "APPROVAL"

    def test_approval_keywords(self):
        assert classify_file("立项流程审批表.pdf", "DOC001") == "APPROVAL"

    def test_invoice(self):
        assert classify_file("增值税发票.pdf", "DOC001") == "INVOICE"
        assert classify_file("电子发票.pdf", "DOC001") == "INVOICE"

    def test_invoice_receipt(self):
        assert classify_file("收据.pdf", "DOC001") == "INVOICE"

    def test_attachment_keywords(self):
        assert classify_file("合同.pdf", "DOC001") == "ATTACHMENT"
        assert classify_file("结算单.pdf", "DOC001") == "ATTACHMENT"

    def test_generic_pdf(self):
        assert classify_file("附件1.pdf", "DOC001") == "ATTACHMENT"

    def test_skip_unknown(self):
        assert classify_file("readme.txt", "DOC001") == "SKIP"


class TestConstants:
    """测试分类常量"""

    def test_category_order(self):
        expected = ["VOUCHER", "RECEIPT", "PAYMENT", "APPROVAL", "INVOICE", "ATTACHMENT"]
        assert CATEGORY_ORDER == expected

    def test_payment_title_keywords(self):
        assert "付款单" in PAYMENT_TITLE_KEYWORDS
        assert "差旅报销单" in PAYMENT_TITLE_KEYWORDS

    def test_approval_page_keywords(self):
        assert "审批人" in APPROVAL_PAGE_KEYWORDS
        assert "审批结果" in APPROVAL_PAGE_KEYWORDS
