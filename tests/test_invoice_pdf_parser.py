# -*- coding: utf-8 -*-
"""invoice_pdf_parser 单元测试。

夹具文本取自 2026-08 真实发票（output/input_vat_ledger_dev/
invoice_text_dump.txt 校准样本）的简化重现：数电专票「标签分离」版式、
「标签同行」版式、购销方含本方关键词的电费发票、发票补录单表单页。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from invoice_pdf_parser import (
    classify_deductible,
    is_invoice_page_text,
    is_ticket_page_text,
    is_transport_text,
    parse_invoice_pdf,
    parse_invoice_text,
    parse_supplement_form_text,
    parse_ticket_text,
)

# ── 航空行程单（真实 8 月样本版式：标签块在前、CNY 金额块在后） ──

AIR_TICKET = """电子发票（航空运输电子客票行程单）
国内国际标识:
开票状态:
发票号码:
旅客姓名
有效身份证件号码
签注
承运人
航班号
座位等级
日期
时间
客票级别/客票类别
客票生效日期有效截止日期免费行李
票价
燃油附加费
增值税税率增值税税额
民航发展基金
其他税费
合计
电子客票号码:
验证码:
提示信息:
保险费:
销售网点代号:
填开单位:
填开日期:
购买方名称:
统一社会信用代码/纳税人识别号:
国内
正常
26000000000000000003
经办人甲
513426********3539
不得自愿签转SXYJ
CNY 1100.92
CNY 91.74
9%
CNY 107.34
CNY 50.00
CNY 0.00
CNY 1350.00
8592178208892
9713
0.00
LKE305/10010041
上海华程西南国际旅行社有限公司
2026年07月18日
示例商业管理有限公司
9100000000000000QB
昆明 长水
祥鹏
8L9559
V
2026年07月14日
16:00
杭州 萧山"""

#: 行程单「数字内空格」版式（CNY 642. 20）
AIR_TICKET_SPACED = AIR_TICKET.replace(
    "CNY 1100.92", "CNY 642. 20").replace("CNY 91.74", "CNY 91. 74").replace(
    "CNY 107.34", "CNY 66. 06").replace("CNY 50.00", "CNY 50. 00").replace(
    "CNY 0.00", "CNY 0. 00").replace("CNY 1350.00", "CNY 850. 00")

RAIL_TICKET = """电子发票（铁路电子客票）
发票号码：25000000000000000001
开票日期：2026年09月10日
购买方名称：示例商业管理有限公司
统一社会信用代码/纳税人识别号：9100000000000000QB
出发站 昆明南 到达站 曲靖北
2026年09月09日 08:32
票价 ¥ 59.50
乘车人 旅客甲
某铁路集团"""

ROAD_TICKET = """电子发票（公路旅客运输）
发票号码：26000000000000000005
开票日期：2026年09月12日
购买方名称：示例商业管理有限公司
某运输公司
票价 ¥ 32.00
2026年09月12日"""

# ── 版式 A：标签块在前、值块在后（燃气数电专票） ──

LAYOUT_A = """合
计
价税合计（大写）
（小写）
备
注
开票人：
电子发票（增值税专用发票）
发票号码：
开票日期：
购
买
方
信
息
统一社会信用代码/纳税人识别号：
销
售
方
信
息
统一社会信用代码/纳税人识别号：
名称：
名称：
项目名称
规格型号
单 位
数 量
单 价
金 额
税率/征收率
税 额
26000000000000000001
2026年07月30日
示例商业管理有限公司
9100000000000000QB
某燃气有限公司
91000000000000001
¥15350.55
¥1381.55
壹万陆仟柒佰叁拾贰圆壹角整
¥16732.10
经办人丙
*天然气*天然气(方)
9%
方
3.40368217054
258
878.15
79.03
购买方地址:某市某区某路1号;    电话:0000-00000000;
购方开户银行:某银行某支行;    银行账号:90000000000000000001;
收款人:经办人丙;    复核人:复核人甲
下载次数：1"""

# ── 版式 B：标签与值同行（燃气数电专票 8 月） ──

LAYOUT_B = """开票人: 经办人丙
电子发票（增值税专用发票）
发票号码：26000000000000000002
开票日期：2026年08月30日
购
买
方
信
息
名称：示例商业管理有限公司
统一社会信用代码/纳税人识别号：9100000000000000QB
销
售
方
信
息
名称：某燃气有限公司
统一社会信用代码/纳税人识别号：91000000000000001
项目名称
规格型号
单  位
数  量
单  价
金  额
税率/征收率
税  额
*天然气*天然气(方)
方
188
3.40367021277
639.89
9%
57.59
合        计
¥23995.87
¥2159.63
价税合计（大写）
贰万陆仟壹佰伍拾伍圆伍角整
（小写）¥26155.50
备注
购方地址:某市某区某路1号;    电话:0000-00000000;"""

# ── 电费发票：销售方「云南某物业」名称也含本方关键词（须靠税号配对） ──

LAYOUT_ELEC = """电⼦发票（增值税专用发票）
项目名称
规格型号
单  位
数  量
单  价
金  额
税率/征收率
税  额
发票号码：
开票日期：
购
买
方
信
息统一社会信用代码/纳税人识别号：
名称：
销
售
方
信
息
统一社会信用代码/纳税人识别号：
名称：
下载次数：1
合
计
价税合计（大写）
（小写）
备
注
开票人：
¥1327.43
¥172.57
壹仟伍佰圆整
¥ 1500.00
吴霞
26000000000000000004
2026年09月02日
示例商业管理有限公司
云南某物业服务有限公司
9100000000000000QB
91000000000000002P
*供电*售电
1327.43
13%
172.57"""

# ── 发票补录单表单页（含 \\uf073 复选框字形干扰） ──

SUPP_FORM = (
    "发票补录单\n选择附件\n"
    "*标题：示例商业云南公司茶溪2026年7月燃气费发票补录\n"
    "*事项说明：茶溪2026年7月燃气费付款16732.10元，含税专票金额与付款一致。\n"
    "归属公司：示例\n归属部门：云南区财务部\n申请人：申请人甲\n"
    "*单据编号：90000AP0826080700003\n*单据状态：\n审批通过\n"
    "制单日期：\n\uf073\n2026-08-07\n归属成本中心：茶溪项目-工程物业部\n"
    "联系方式：13800000000\n到票明细\n工程物业类支\n专用发票\n"
    "茶溪项目-工程物业\n应付物业费用\n"
    "16,732.10\n9%\n1,381.55\n15,350.55\n16,732.10\n1,381.55\n15,350.55\n"
    "序号\n付款单据编号\n业务类型\n发票类型\n成本中心\n费用项\n"
    "到票金额\n税率\n税额\n不含税金额\n备注\n1\n90000AP0626070700006\n"
    "合计\n发票编号\n操作\n90000AP0IMG82608070000301\n查看\n审批日志\n"
    "申请人甲\n提交\n2026-08-07 18:48:07\n共享[共享人甲]\n已通过\n"
    "2026-08-10 09:40:34\n财务共享\n批准\n2026-08-10 09:40:35\n共享人甲 审批完成"
)


class TestLayoutA:
    def test_fields(self):
        rec = parse_invoice_text(LAYOUT_A)
        assert rec["invoice_no"] == "26000000000000000001"
        assert rec["invoice_date"] == "2026-07-30"
        assert rec["seller_name"] == "某燃气有限公司"
        assert rec["buyer_name"] == "示例商业管理有限公司"
        assert rec["amount_no_tax"] == pytest.approx(15350.55)
        assert rec["amount_tax"] == pytest.approx(1381.55)
        assert rec["amount_total"] == pytest.approx(16732.10)
        assert rec["tax_rate"] == "9%"
        assert "专用" in rec["invoice_type"]

    def test_bank_account_not_mistaken_as_invoice_no(self):
        rec = parse_invoice_text(LAYOUT_A)
        assert rec["invoice_no"] != "90000000000000000001"


class TestLayoutB:
    def test_fields(self):
        rec = parse_invoice_text(LAYOUT_B)
        assert rec["invoice_no"] == "26000000000000000002"
        assert rec["invoice_date"] == "2026-08-30"
        assert rec["seller_name"] == "某燃气有限公司"
        assert rec["amount_total"] == pytest.approx(26155.50)
        assert rec["tax_rate"] == "9%"


class TestBuyerSellerPairing:
    def test_elec_invoice_seller_by_taxid(self):
        rec = parse_invoice_text(LAYOUT_ELEC)
        assert rec["seller_name"] == "云南某物业服务有限公司"
        assert rec["buyer_name"] == "示例商业管理有限公司"
        assert rec["invoice_no"] == "26000000000000000004"
        assert rec["invoice_date"] == "2026-09-02"
        assert rec["amount_total"] == pytest.approx(1500.00)
        assert rec["amount_tax"] == pytest.approx(172.57)
        assert rec["tax_rate"] == "13%"

    def test_nfkc_radical_normalized(self):
        # 电⼦（康熙部首）归一后仍识别出发票类型
        rec = parse_invoice_text(LAYOUT_ELEC)
        assert "专用" in rec["invoice_type"]


class TestSupplementForm:
    def test_fields(self):
        rec = parse_supplement_form_text(SUPP_FORM)
        assert rec["amount_total"] == pytest.approx(16732.10)
        assert rec["tax_rate"] == "9%"
        assert rec["amount_tax"] == pytest.approx(1381.55)
        assert rec["amount_no_tax"] == pytest.approx(15350.55)
        assert rec["invoice_type"] == "专用发票"
        # 关联付款单据编号取裸行值，而非单据自身的编号
        assert rec["related_doc_no"] == "90000AP0626070700006"
        assert rec["make_date"] == "2026-08-07"
        assert rec["approval_time"] == "2026-08-10 09:40:35"


class TestAirTicket:
    def test_fields(self):
        rec = parse_ticket_text(AIR_TICKET)
        assert rec is not None
        assert rec["ticket_kind"] == "air"
        assert rec["invoice_no"] == "26000000000000000003"
        assert rec["invoice_date"] == "2026-07-18"
        assert rec["amount_total"] == pytest.approx(1350.00)
        assert rec["amount_tax"] == pytest.approx(107.34)
        assert rec["amount_no_tax"] == pytest.approx(1242.66)
        assert rec["tax_rate"] == "9%"
        assert "航空" in rec["invoice_type"]

    def test_spaced_number_layout(self):
        rec = parse_ticket_text(AIR_TICKET_SPACED)
        assert rec is not None
        assert rec["amount_total"] == pytest.approx(850.00)
        assert rec["amount_tax"] == pytest.approx(66.06)
        assert rec["amount_no_tax"] == pytest.approx(783.94)

    def test_page_detect(self):
        assert is_ticket_page_text(AIR_TICKET)
        assert is_invoice_page_text(AIR_TICKET)


class TestRailTicket:
    def test_fields(self):
        rec = parse_ticket_text(RAIL_TICKET)
        assert rec is not None
        assert rec["ticket_kind"] == "rail"
        assert rec["amount_total"] == pytest.approx(59.50)
        assert rec["amount_tax"] == pytest.approx(4.91)   # 59.5/1.09*9%
        assert rec["tax_rate"] == "9%"
        assert rec["invoice_date"] == "2026-09-10"
        assert "铁路" in rec["invoice_type"]

    def test_page_detect(self):
        assert is_ticket_page_text(RAIL_TICKET)
        assert is_invoice_page_text(RAIL_TICKET)


class TestRoadTicket:
    def test_fields(self):
        rec = parse_ticket_text(ROAD_TICKET)
        assert rec is not None
        assert rec["ticket_kind"] == "road"
        assert rec["amount_total"] == pytest.approx(32.00)
        assert rec["amount_tax"] == pytest.approx(0.93)   # 32/1.03*3%
        assert rec["tax_rate"] == "3%"

    def test_page_detect(self):
        assert is_ticket_page_text(ROAD_TICKET)
        assert is_invoice_page_text(ROAD_TICKET)


class TestTicketClassification:
    def test_tickets_are_transport_and_deductible(self):
        for sample in (AIR_TICKET, RAIL_TICKET, ROAD_TICKET):
            rec = parse_ticket_text(sample)
            assert is_transport_text(rec["invoice_type"], rec["seller_name"])
            ok, reason = classify_deductible(rec["invoice_type"], True)
            assert ok and "运输" in reason

    def test_parse_invoice_pdf_includes_ticket(self, tmp_path):
        import fitz
        p = tmp_path / "t.pdf"
        doc = fitz.open()
        page = doc.new_page()
        y = 40.0
        for line in RAIL_TICKET.splitlines():
            try:
                page.insert_text((30, y), line, fontsize=8, fontname="china-s")
            except Exception:
                pass
            y += 12
        doc.save(str(p))
        doc.close()
        records = parse_invoice_pdf(p)
        assert records and records[0]["ticket_kind"] == "rail"


class TestHelpers:
    def test_is_invoice_page(self):
        assert is_invoice_page_text(LAYOUT_A)
        assert not is_invoice_page_text("发票补录单\n到票明细\n税率\n税额\n合计")

    def test_transport(self):
        assert is_transport_text("支付运输费", "", "")
        assert is_transport_text("", "*运输服务*客运费", "")
        assert not is_transport_text("燃气费", "天然气", "")

    def test_classify(self):
        assert classify_deductible("专用发票", False)[0] is True
        assert classify_deductible("增值税普通发票", False)[0] is False
        assert classify_deductible("增值税普通发票", True)[0] is True

    def test_parse_invoice_pdf_skips_non_invoice(self, tmp_path):
        import fitz
        p = tmp_path / "plain.pdf"
        doc = fitz.open()
        doc.new_page()
        doc.save(str(p))
        doc.close()
        assert parse_invoice_pdf(p) == []

    def test_parse_invoice_pdf_layout_b(self, tmp_path):
        import fitz
        p = tmp_path / "inv.pdf"
        doc = fitz.open()
        page = doc.new_page()
        y = 40.0
        for line in LAYOUT_B.splitlines():
            try:
                page.insert_text((30, y), line, fontsize=8, fontname="china-s")
            except Exception:
                pass
            y += 12
        doc.save(str(p))
        doc.close()
        records = parse_invoice_pdf(p)
        assert records and records[0]["invoice_no"] == "26000000000000000002"
