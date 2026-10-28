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


# ══════════════════════════════════════════════════════════════════════
# 2026-10-26 事故回归：项目P两张销项红字专票被当成进项、金额放大到 2.65e19
#   1. 金额正则不认负号 → 红字票金额全丢
#   2. 金额正则无位数上限 → 20 位发票号被当金额
#   3. 「¥」与数字分属两个 word → 纯文本顺序解析必然失败，只能靠坐标
#   4. 购销方按出现顺序配对 → 红字票判反，销项票混进进项台账
# ══════════════════════════════════════════════════════════════════════

from invoice_pdf_parser import validate_amounts  # noqa: E402

#: 「¥ 与数字分离」的坏版式：文本顺序里 ¥ 后面跟的是日期年份和发票号码
BROKEN_AMOUNT_TEXT = """电子发票（增值税专用发票）
发票号码：26537000000208510352
开票日期：2026年10月15日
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
名称：某供应商有限公司
统一社会信用代码/纳税人识别号：91000000000000009X
合
计
价税合计（大写）
（小写）
¥
2026年10月15日
¥
26537000000208510352
"""

#: 不征税普票：票面只有一个金额、没有税额列
TAX_FREE_TEXT = """电子发票（普通发票）
发票号码：26327000001751748641
开票日期：2026年10月09日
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
名称：某超市有限公司
统一社会信用代码/纳税人识别号：91321111MA1Q37PU25
项目名称
*生产生活服务*工作餐费
8475.00
不征税
合
计
¥8475.00
价税合计（大写）
（小写）
¥8475.00
"""


def _build_red_invoice_pdf(path):
    """构造一张数电「红字专票」版式 PDF（坐标取自 2026-10-26 真实票）。

    关键点：三个「¥」先插入（因此文本顺序里它们挤在最前面，后面跟的是
    标签文字而不是数字），金额数字块随后单独插入。这与真实红字票的文字
    层顺序一致——纯文本解析取不到任何金额，必须靠坐标。
    """
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=700, height=400)

    def put(x, y, s, size=9):
        page.insert_text((x, y), s, fontsize=size, fontname="china-s")

    # 1) 先放「¥」符号（脱离数字，制造真实票的文字顺序）
    for x, y in ((398, 260), (540, 260), (441, 277)):
        put(x, y, "¥")
    # 2) 再放其余内容
    put(160, 30, "电子发票（增值税专用发票）", 12)
    put(400, 30, "发票号码：")
    put(400, 48, "开票日期：")
    put(470, 30, "26537000000208510351")
    put(470, 48, "2026年10月15日")
    for i, ch in enumerate("购买方信息"):
        put(17, 95 + i * 10, ch)
    for i, ch in enumerate("销售方信息"):
        put(302, 95 + i * 10, ch)
    put(33, 96, "名称：")
    put(318, 96, "名称：")
    # 购买方（左栏）= 供应商；销售方（右栏）= 本方公司 → 销项
    put(57, 96, "某供应商有限公司")
    put(340, 96, "示例商业管理有限公司")
    put(33, 126, "统一社会信用代码/纳税人识别号：")
    put(317, 126, "统一社会信用代码/纳税人识别号：")
    put(153, 123, "91000000000000009X")
    put(438, 123, "9100000000000000QB")
    put(58, 262, "合")
    put(104, 262, "计")
    put(48, 280, "价税合计（大写）")
    put(407, 280, "（小写）")
    # 合计行：金额列在左、税额列在右；两值均为负数
    put(404, 260, "-17716.28")
    put(546, 260, "-1594.47")
    put(447, 277, "-19310.75")
    put(13, 162, "*经营租赁*固定租金")
    put(473, 162, "9%")
    put(340, 162, "388125.58")     # 单价：不得被当成金额
    doc.save(str(path))
    doc.close()


class TestRedInvoiceLayout:
    """红字专票：坐标解析金额 + 版式判定购销方方向。"""

    def test_amounts_are_negative(self, tmp_path):
        p = tmp_path / "red.pdf"
        _build_red_invoice_pdf(p)
        rec = parse_invoice_pdf(p)[0]
        assert rec["amount_total"] == pytest.approx(-19310.75)
        assert rec["amount_tax"] == pytest.approx(-1594.47)
        assert rec["amount_no_tax"] == pytest.approx(-17716.28)

    def test_seller_is_own_company_so_direction_out(self, tmp_path):
        p = tmp_path / "red.pdf"
        _build_red_invoice_pdf(p)
        rec = parse_invoice_pdf(p)[0]
        assert rec["seller_name"] == "示例商业管理有限公司"
        assert rec["buyer_name"] == "某供应商有限公司"
        assert rec["direction"] == "out"

    def test_unit_price_not_taken_as_amount(self, tmp_path):
        p = tmp_path / "red.pdf"
        _build_red_invoice_pdf(p)
        rec = parse_invoice_pdf(p)[0]
        assert rec["amount_total"] != pytest.approx(388125.58)


class TestAmountGuards:
    """20 位发票号码 / 开票日期年份 不得被识别为金额。"""

    def test_invoice_no_not_amount(self):
        rec = parse_invoice_text(BROKEN_AMOUNT_TEXT)
        assert rec["amount_total"] is None

    def test_date_year_not_amount(self):
        rec = parse_invoice_text(BROKEN_AMOUNT_TEXT)
        assert rec["amount_total"] != pytest.approx(2026.00)

    def test_validate_rejects_huge_amount(self):
        ok, reason = validate_amounts({
            "amount_total": 2.653700000020851e19,
            "amount_tax": 1.5020943396344668e18,
            "amount_no_tax": 2.503490566057446e19,
        })
        assert not ok
        assert "金额异常" in reason

    def test_validate_rejects_sum_mismatch(self):
        ok, reason = validate_amounts({
            "amount_total": 100.0, "amount_tax": 10.0, "amount_no_tax": 50.0})
        assert not ok
        assert "价税合计" in reason

    def test_validate_rejects_sign_mismatch(self):
        ok, reason = validate_amounts({
            "amount_total": 100.0, "amount_tax": -10.0, "amount_no_tax": 110.0})
        assert not ok
        assert "正负号" in reason

    def test_validate_accepts_normal(self):
        ok, _ = validate_amounts({
            "amount_total": 16732.10, "amount_tax": 1381.55,
            "amount_no_tax": 15350.55})
        assert ok

    def test_validate_rejects_missing_amount(self):
        ok, reason = validate_amounts({"amount_total": None})
        assert not ok
        assert "无票面金额" in reason


class TestTaxFreeInvoice:
    """不征税/免税发票：税额 0、不含税 = 含税合计（旧实现落成 0）。"""

    def test_amounts(self):
        rec = parse_invoice_text(TAX_FREE_TEXT)
        assert rec["amount_total"] == pytest.approx(8475.00)
        assert rec["amount_tax"] == pytest.approx(0.0)
        assert rec["amount_no_tax"] == pytest.approx(8475.00)
        assert rec["tax_rate"] == "不征税"

    def test_validate_accepts(self):
        rec = parse_invoice_text(TAX_FREE_TEXT)
        ok, _ = validate_amounts(rec)
        assert ok
