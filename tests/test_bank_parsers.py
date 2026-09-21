"""tests/test_bank_parsers.py — 银行回单解析器单元测试

测试 utils/bank_parsers.py 中的 parse_boc_fields 和 parse_ccb_fields。
覆盖：金额提取、日期、账号、付款/收款人名称、备注、电子缴税凭证、空输入。
"""

import pytest

from utils.bank_parsers import parse_boc_fields, parse_ccb_fields


# ─────────────────────────── BOC 解析器 ───────────────────────────


class TestParseBocFields:
    """中国银行回单字段解析测试。"""

    def test_empty_text_returns_defaults(self):
        """空文本返回全部默认值。"""
        result = parse_boc_fields("")
        assert result['amount'] == 0.0
        assert result['amount_raw'] == ''
        assert result['payer'] == ''
        assert result['payee'] == ''
        assert result['date'] == ''
        assert result['receipt_no'] == ''
        assert result['remark'] == ''
        assert result['payer_account'] == ''
        assert result['payee_account'] == ''

    def test_amount_cny_prefix(self):
        """金额带 CNY 前缀。"""
        text = "金额：CNY13,500.00\n"
        result = parse_boc_fields(text)
        assert result['amount'] == 13500.0
        assert 'CNY13,500.00' in result['amount_raw']

    def test_amount_plain(self):
        """金额无货币前缀。"""
        text = "金额：780.00\n"
        result = parse_boc_fields(text)
        assert result['amount'] == 780.0

    def test_amount_with_commas(self):
        """金额带千分位逗号。"""
        text = "金额：1,234,567.89\n"
        result = parse_boc_fields(text)
        assert result['amount'] == 1234567.89

    def test_date_extraction(self):
        """日期提取。"""
        text = "日期：2024年03月15日\n"
        result = parse_boc_fields(text)
        assert result['date'] == '2024年03月15日'

    def test_date_without_trailing_day(self):
        """日期不带'日'字。"""
        text = "日期：2024年03月15\n"
        result = parse_boc_fields(text)
        assert result['date'] == '2024年03月15'

    def test_receipt_no_extraction(self):
        """回单编号提取。"""
        text = "回单编号：1234567890\n"
        result = parse_boc_fields(text)
        assert result['receipt_no'] == '1234567890'

    def test_payer_account_extraction(self):
        """付款人账号提取。"""
        text = "付款人账号：123456789012\n"
        result = parse_boc_fields(text)
        assert result['payer_account'] == '123456789012'

    def test_payee_account_extraction(self):
        """收款人账号提取。"""
        text = "收款人账号：987654321098\n"
        result = parse_boc_fields(text)
        assert result['payee_account'] == '987654321098'

    def test_two_name_labels_payee_first(self):
        """收款人名称在前（收款回单）。"""
        text = (
            "示例商业管理有限公司\n"
            "某付款方有限公司\n"
            "收款人名称：\n"
            "付款人名称：\n"
        )
        result = parse_boc_fields(text)
        assert result['payee'] == '示例商业管理有限公司'
        assert result['payer'] == '某付款方有限公司'

    def test_two_name_labels_payer_first(self):
        """付款人名称在前（付款回单）。"""
        text = (
            "某收款方有限公司\n"
            "示例商业管理有限公司\n"
            "付款人名称：\n"
            "收款人名称：\n"
        )
        result = parse_boc_fields(text)
        assert result['payer'] == '某收款方有限公司'
        assert result['payee'] == '示例商业管理有限公司'

    def test_single_name_label_payee(self):
        """只有一个收款人名称标签。"""
        text = (
            "示例商业管理有限公司\n"
            "收款人名称：\n"
        )
        result = parse_boc_fields(text)
        assert result['payee'] == '示例商业管理有限公司'

    def test_single_name_label_payer(self):
        """只有一个付款人名称标签。"""
        text = (
            "某供应商名称\n"
            "付款人名称：\n"
        )
        result = parse_boc_fields(text)
        assert result['payer'] == '某供应商名称'

    def test_remark_from_appendix_above(self):
        """附言上方有值。"""
        text = (
            "八九月份房租\n"
            "附言：\n"
        )
        result = parse_boc_fields(text)
        assert result['remark'] == '八九月份房租'

    def test_remark_from_appendix_below(self):
        """附言下方有值（上方无有效行时）。"""
        text = (
            "附言：\n"
            "货款\n"
        )
        result = parse_boc_fields(text)
        assert result['remark'] == '货款'

    def test_remark_cleared_if_contains_colon(self):
        """备注含冒号时清除（如'交易机构：xxx'）。"""
        text = (
            "交易机构：某支行\n"
            "附言：\n"
        )
        result = parse_boc_fields(text)
        # "交易机构：某支行" 含冒号，应被清除
        assert result['remark'] == ''

    def test_full_boc_receipt(self):
        """完整中行回单解析。"""
        text = (
            "国内支付业务收款回单\n"
            "客户号：123456789\n"
            "金额：CNY50,000.00\n"
            "日期：2024年06月20日\n"
            "收款人账号：123456789012345678\n"
            "付款人账号：987654321098765432\n"
            "示例商业管理有限公司\n"
            "某付款方有限公司\n"
            "收款人名称：\n"
            "付款人名称：\n"
            "回单编号：2024062000012345\n"
            "附言：\n"
            "货款\n"
        )
        result = parse_boc_fields(text)
        assert result['amount'] == 50000.0
        assert result['date'] == '2024年06月20日'
        assert result['receipt_no'] == '2024062000012345'
        assert result['payer_account'] == '987654321098765432'
        assert result['payee_account'] == '123456789012345678'
        assert result['payee'] == '示例商业管理有限公司'
        assert result['payer'] == '某付款方有限公司'
        assert result['remark'] == '货款'

    def test_no_fields_in_text(self):
        """无任何可识别字段的文本。"""
        text = "这是一段普通文本，没有任何回单字段。\n第二行内容。"
        result = parse_boc_fields(text)
        assert result['amount'] == 0.0
        assert result['payer'] == ''
        assert result['payee'] == ''


# ─────────────────────────── CCB 解析器 ───────────────────────────


class TestParseCcbFields:
    """建设银行回单字段解析测试。"""

    def test_empty_text_returns_defaults(self):
        """空文本返回全部默认值。"""
        result = parse_ccb_fields("")
        assert result['amount'] == 0.0
        assert result['amount_raw'] == ''
        assert result['payer'] == ''
        assert result['payee'] == ''
        assert result['date'] == ''
        assert result['receipt_no'] == ''
        assert result['remark'] == ''
        assert result['payer_account'] == ''
        assert result['payee_account'] == ''

    def test_amount_parenthesized_small(self):
        """金额格式：（小写）￥780.00。"""
        text = "（小写）￥780.00\n"
        result = parse_ccb_fields(text)
        assert result['amount'] == 780.0

    def test_amount_small_total(self):
        """金额格式：小写（合计）金额：￥1,234.56。"""
        text = "小写（合计）金额：￥1,234.56\n"
        result = parse_ccb_fields(text)
        assert result['amount'] == 1234.56

    def test_amount_total_format(self):
        """金额格式：合计金额\n￥99,999.99。"""
        text = "合计金额\n￥99,999.99\n"
        result = parse_ccb_fields(text)
        assert result['amount'] == 99999.99

    def test_amount_with_commas(self):
        """金额带千分位逗号。"""
        text = "（小写）￥1,000,000.00\n"
        result = parse_ccb_fields(text)
        assert result['amount'] == 1000000.0

    def test_receipt_no_extraction(self):
        """回单编号 No：xxxx。"""
        text = "No：ABC123456789\n"
        result = parse_ccb_fields(text)
        assert result['receipt_no'] == 'ABC123456789'

    def test_date_from_serial(self):
        """从流水号后的年/月/日提取日期。"""
        text = (
            "流水号：000123456789\n"
            "年\n"
            "月\n"
            "日\n"
            "2026\n"
            "04\n"
            "10\n"
        )
        result = parse_ccb_fields(text)
        assert result['date'] == '2026-04-10'

    def test_date_from_transfer_date(self):
        """从转账日期后的年/月/日提取日期。"""
        text = (
            "转账日期：\n"
            "年\n"
            "月\n"
            "日\n"
            "2025\n"
            "12\n"
            "25\n"
        )
        result = parse_ccb_fields(text)
        assert result['date'] == '2025-12-25'

    def test_remark_from_usage(self):
        """从用途提取备注。"""
        text = "用 途\n支付货款\n打印柜员：001\n"
        result = parse_ccb_fields(text)
        assert result['remark'] == '支付货款'

    def test_remark_tax_type(self):
        """税款凭证的税种提取。"""
        text = "税（费）种名称\n增值税\n"
        result = parse_ccb_fields(text)
        assert '增值税' in result['remark']

    def test_account_extraction_two_accounts(self):
        """提取两个账号。"""
        text = (
            "账 号\n"
            "1234567890123456\n"
            "全 称\n"
            "名称一\n"
            "账 号\n"
            "9876543210987654\n"
            "全 称\n"
            "名称二\n"
        )
        result = parse_ccb_fields(text)
        assert result['payer_account'] == '1234567890123456'
        assert result['payee_account'] == '9876543210987654'

    def test_account_extraction_single_account(self):
        """只提取到一个账号（无示例账号时默认付款人）。"""
        text = "账 号\n1234567890123456\n"
        result = parse_ccb_fields(text)
        assert result['payer_account'] == '1234567890123456'

    def test_name_extraction_no_yt_account(self):
        """无示例账号时简单分配名称。"""
        text = (
            "全 称\n"
            "甲方公司\n"
            "全 称\n"
            "乙方公司\n"
        )
        result = parse_ccb_fields(text)
        assert result['payer'] == '甲方公司'
        assert result['payee'] == '乙方公司'

    def test_name_extraction_single_name(self):
        """只有一个全称。"""
        text = "全 称\n某公司\n"
        result = parse_ccb_fields(text)
        assert result['payer'] == '某公司'

    def test_tax_voucher_special(self):
        """电子缴税付款凭证特殊处理。"""
        text = (
            "电子缴税付款凭证\n"
            "小写（合计）金额：￥15,000.00\n"
            "征收机关名称（委托方）：国家税务总局\n"
        )
        result = parse_ccb_fields(text)
        assert result['payer'] == '示例商业管理有限公司'
        assert result['payee'] == '国税局'
        assert result['amount'] == 15000.0
        assert '国家税务总局' in result['remark']

    def test_tax_voucher_no_authority_name(self):
        """电子缴税凭证无征收机关名称。"""
        text = (
            "电子缴税付款凭证\n"
            "小写（合计）金额：￥3,000.00\n"
        )
        result = parse_ccb_fields(text)
        assert result['payer'] == '示例商业管理有限公司'
        assert result['payee'] == '国税局'
        assert result['amount'] == 3000.0
        assert result['remark'] == '税款缴纳'
        assert result['receipt_no'] == '税款凭证'

    def test_debit_credit_labels(self):
        """借方/贷方回单标记检测。"""
        text_debit = (
            "借方回单\n"
            "全 称\n"
            "付款方\n"
            "全 称\n"
            "收款方\n"
        )
        result = parse_ccb_fields(text_debit)
        assert result['payer'] == '付款方'
        assert result['payee'] == '收款方'

    def test_no_fields_in_text(self):
        """无任何可识别字段的文本。"""
        text = "这是一段普通文本，没有任何建行回单字段。"
        result = parse_ccb_fields(text)
        assert result['amount'] == 0.0
        assert result['payer'] == ''
        assert result['payee'] == ''

    def test_returns_all_required_keys(self):
        """返回 dict 包含所有必需的键。"""
        result = parse_ccb_fields("")
        required_keys = {
            'amount', 'amount_raw', 'payer', 'payee',
            'date', 'receipt_no', 'remark',
            'payer_account', 'payee_account',
        }
        assert set(result.keys()) == required_keys

    def test_amount_is_float(self):
        """金额返回类型为 float。"""
        text = "（小写）￥100.00\n"
        result = parse_ccb_fields(text)
        assert isinstance(result['amount'], float)


# ─────────────────────── 返回结构一致性 ───────────────────────


class TestParserResultStructure:
    """两个解析器返回结构一致性测试。"""

    def test_boc_and_ccb_same_keys(self):
        """BOC 和 CCB 解析器返回相同的键集合。"""
        boc_result = parse_boc_fields("")
        ccb_result = parse_ccb_fields("")
        assert set(boc_result.keys()) == set(ccb_result.keys())

    def test_boc_default_values(self):
        """BOC 默认值正确。"""
        result = parse_boc_fields("")
        assert result['amount'] == 0.0
        assert result['amount_raw'] == ''
        assert result['payer'] == ''
        assert result['payee'] == ''
        assert result['date'] == ''
        assert result['receipt_no'] == ''
        assert result['remark'] == ''
        assert result['payer_account'] == ''
        assert result['payee_account'] == ''

    def test_ccb_default_values(self):
        """CCB 默认值正确。"""
        result = parse_ccb_fields("")
        assert result['amount'] == 0.0
        assert result['amount_raw'] == ''
        assert result['payer'] == ''
        assert result['payee'] == ''
        assert result['date'] == ''
        assert result['receipt_no'] == ''
        assert result['remark'] == ''
        assert result['payer_account'] == ''
        assert result['payee_account'] == ''

    def test_boc_amount_is_float(self):
        """BOC 金额返回类型为 float。"""
        text = "金额：100.00\n"
        result = parse_boc_fields(text)
        assert isinstance(result['amount'], float)
