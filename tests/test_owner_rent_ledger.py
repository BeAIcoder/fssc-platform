"""业主租金台账工具 - 纯逻辑单元测试。

覆盖：
- 收款方模糊匹配（normalize/match/filter_rent_records）
- 已付款口径（is_paid_record：实际支付日期非空 + 非作废/驳回）
- 付款费用归属周期解析（多标签 + 显式期间兜底 + 未识别）
- 审批单文件命名
- 台账 Excel 生成（样式/合计/笔数）
- 审批单合订（合并 + 书签 + 封面）

浏览器链路（登录/查询/详情/打印）不在本文件覆盖，依赖实机联调。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from owner_rent_ledger import (
    DEFAULT_PAYEE,
    POOL_SOURCES,
    build_approval_name,
    build_ledger_xlsx,
    count_approval_entries,
    extract_pdf_text,
    filter_rent_records,
    is_paid_record,
    match_payee,
    merge_approval_pdfs,
    normalize_date_value,
    normalize_payee,
    parse_attribution_period,
    parse_date,
)

from utils.pdf_utils import merge_pdfs


def _rec(doc_no: str, payee: str, pay_date: str, status: str = "已入账",
         amount: str = "1000.00", source: str = "合同付款单") -> dict:
    return {
        "document_no": doc_no,
        "payment_object_name": payee,
        "actual_payment_date": pay_date,
        "status": status,
        "applied_payment_amount": amount,
        "business_source": source,
    }


class TestPayeeMatch:
    def test_normalize_strips_spaces(self) -> None:
        assert normalize_payee(" 某 业主 ") == "某业主"

    def test_match_substring(self) -> None:
        assert match_payee("云南某业主开发有限公司", "某业主")
        assert match_payee("某业主", "某业主")

    def test_match_empty(self) -> None:
        assert not match_payee("", "某业主")
        assert not match_payee("XX公司", "")

    def test_no_match(self) -> None:
        assert not match_payee("昆明XX贸易有限公司", "某业主")


class TestPaidFilter:
    def test_paid(self) -> None:
        assert is_paid_record({"actual_payment_date": "2019-03-01", "status": "已入账"})

    def test_unpaid_excluded(self) -> None:
        assert not is_paid_record({"actual_payment_date": "", "status": "审批中"})

    def test_void_excluded(self) -> None:
        assert not is_paid_record({"actual_payment_date": "2019-03-01", "status": "已作废"})
        assert not is_paid_record({"actual_payment_date": "2019-03-01", "status": "已驳回"})

    def test_filter_rent_records(self) -> None:
        records = [
            _rec("D1", "云南某业主开发有限公司", "2019-03-01"),
            _rec("D2", "云南某业主开发有限公司", ""),          # 未付款剔除
            _rec("D3", "其他公司", "2019-03-01"),                  # 非目标剔除
            _rec("D4", "某业主", "2021-06-01", "已作废"),       # 作废剔除
            _rec("D5", "某业主", "2022-01-01"),
        ]
        kept = filter_rent_records(records, DEFAULT_PAYEE)
        assert [r["document_no"] for r in kept] == ["D1", "D5"]

    def test_filter_dedupe(self) -> None:
        records = [
            _rec("D1", "某业主", "2019-03-01"),
            _rec("D1", "某业主", "2019-03-01"),
        ]
        assert len(filter_rent_records(records, DEFAULT_PAYEE)) == 1


class TestAttributionPeriod:
    """真实样本回归：14 笔某租金呈批单的事项说明（2026-09-22 实测）。"""

    REAL_BODIES: dict[str, str] = {
        "20095AP0620091400016": "根据金湾租赁合同及补充协议约定，金湾支付2020年上半年业主租金信息如下：1租金金额156万元（原上半年租金金额208万元经云南区与业主沟通暂按4 5个月支付）",
        "20095AP0621010700008": "金湾支付2020年下半年业主租金信息如下：1、租金金额：156万元（原下半年租金金额208万元，根据云南区与业主协商，本次减免租金1.5个月，全年累计减免3个月，补充协议预计4/1前签订，详见附件说明）",
        "20095AP0621072200013": "支付2021年1-6月业主租金，合同约定2021年全年租金553万元，扣除招商银行抵扣部分111万，实际全年应付租金439万。现申请支付上半年租金219.5万元。",
        "20095AP0622011000003": "支付2021年7-12月业主租金，合同约定2021年全年租金553万元，扣除未换签商户招商银行租金114万，实际全年应付租金439万。现申请支付下半年租金219.5万元。",
        "20100AP0619123100005": "尊敬的领导:根据金湾租赁合同及补充协议约定，金湾支付2019年下半年业主租金信息如下：",
        "90000AP0622072000002": "据昆明某与示例整租合同及补充协议约定，2022年度金湾项目支付业主租金为439万元，我司应于7月10前向昆明某支付上半年度租金219.5万元。因业主收回整租示例地下车位事宜涉及减扣租金金额暂未明确，故租金未按时支付。收回车位后，我司主张减扣额为120万元；向业主提出在扣减60万元后向业主支付160万元租金的方案。",
        "90000AP0623030900003": "据昆明某与示例整租合同及补充协议约定，2022年度金湾项目支付业主租金为439万元，我司于7月25日向昆明某已支付上半年度租金160万元，上次付款业主开票219.5万元。拟本次向业主方支付2022年下半年租金：219.5万元。",
        "90000AP0623072100005": "据昆明某与我司整租合同及补充协议约定，2023年度上半年应付业主租金219.5万元，经与业主方沟通后，按全年120万元收入暂扣60万元支付业主租金，故2023年上半年度实际应付租金159.5万元。拟本次向业主方支付租金159.5万元。",
        "90000AP0624010800016": "据昆明某与我司整租合同及补充协议约定，经与业主方沟通后，2023年上半年度实际已付租金159.5万元，2023年度下半年应付业主租金159.5万元，拟本次向业主方支付租金：159.5万元。",
        "90000AP0624070400015": "根据与某方合同约定2024年7月15日前应付金湾项目2024年上半年租金231.5万元，因双方就停车场事宜及招商银行到期交回暂有争议，故按原合同租金标准扣除停车场60万元后支付，实际支付171.5万元。",
        "90000AP0625011000011": "根据与某方合同约定2025年1月15日前应付金湾项目2024年下半年租金231.5万元，因双方就停车场事宜及招商银行到期交回暂有争议，故按原合同租金标准扣除停车场60万元后支付，实际支付171.5万元。",
        "90000AP0625070400004": "根据与某方合同约定2025年7月15日前应付金湾项目2025年上半年租金229.5万元，因双方就停车场事宜及招商银行到期交回暂有争议，故按原合同租金标准扣除停车场60万元后支付，实际支付169.5万元。",
        "90000AP0626010600002": "根据双方签订的《商业物业租赁管理合同》，需支付2025年下半年房租：229.5万。因双方就停车场事宜及招商银行到期交回暂有争议，故按合同租金标准扣除停车场60万元后支付，实际支付169.5万元。",
        "90000AP0626070100016": "依据双方签订的《商业物业租赁管理合同》，我方需支付2026年上半年房租共计227万元。因双方就停车场事宜及招商银行到期交回暂有争议，故按合同租金标准暂扣除停车场60万元后支付，实际应付167万元。",
    }

    EXPECTED: dict[str, str] = {
        "20095AP0620091400016": "2020年上半年",
        "20095AP0621010700008": "2020年下半年",
        "20095AP0621072200013": "2021年1-6月",
        "20095AP0622011000003": "2021年7-12月",
        "20100AP0619123100005": "2019年下半年",
        "90000AP0622072000002": "2022年上半年",
        "90000AP0623030900003": "2022年下半年",
        "90000AP0623072100005": "2023年上半年",
        "90000AP0624010800016": "2023年下半年",
        "90000AP0624070400015": "2024年上半年",
        "90000AP0625011000011": "2024年下半年",
        "90000AP0625070400004": "2025年上半年",
        "90000AP0626010600002": "2025年下半年",
        "90000AP0626070100016": "2026年上半年",
    }

    def test_all_real_samples(self) -> None:
        for doc_no, body in self.REAL_BODIES.items():
            text = (f"合同付款单\n事项说明：\n{body}\n"
                    f"归属公司：示例\n收款方：昆明某业主开发有限公司\n")
            period, _ = parse_attribution_period(text)
            assert period == self.EXPECTED[doc_no], f"{doc_no}: {period}"

    def test_bare_half_inherits_year(self) -> None:
        text = "2022年度支付业主租金为439万元，应于7月10前支付上半年度租金219.5万元。"
        period, _ = parse_attribution_period(f"事项说明：{text}\n归属公司：X")
        assert period == "2022年上半年"

    def test_label_variants(self) -> None:
        assert parse_attribution_period("付款费用归属周期：2025年1月-2025年12月")[0] \
            == "2025年1月-2025年12月"
        assert parse_attribution_period("归属周期:2024.01-2024.12")[0] == "2024.01-2024.12"

    def test_title_fallback(self) -> None:
        text = "事项说明：本次支付租金，金额见合同。\n归属公司：X"
        period, label = parse_attribution_period(
            text, title="关于申请支付2023年上半年金湾项目业主租金的付款呈批")
        assert period == "2023年上半年"
        assert label == "标题期间"

    def test_unresolved(self) -> None:
        period, label = parse_attribution_period(
            "事项说明：本次支付租金。\n收款方：XX公司")
        assert period == ""
        assert label == ""

    def test_no_false_positive_on_approval_date(self) -> None:
        # 纯审批日期（无归属上下文）不应被抓成归属周期
        period, _ = parse_attribution_period(
            "事项说明：审批时间：2025-03-01\n付款金额：10000.00\n归属公司：X")
        assert period == ""


class TestHelpers:
    def test_count_approval_entries(self) -> None:
        text = ("审批日志\n序号 审批人 审批结果 审批时间 备注\n"
                "1 刘志强 提交 2023-03-09\n2 邱丽娟 批准 2023-03-09\n"
                "3 申请人甲 批准 2023-03-09\n")
        assert count_approval_entries(text) == 3
        assert count_approval_entries("") == 0
        # 空表头（平台无审批历史）计 0
        assert count_approval_entries("审批日志\n序号\n审批人\n审批结果\n审批时间\n备注\n") == 0

    def test_parse_date_variants(self) -> None:
        assert parse_date("2019/03/01") == "2019-03-01"
        assert parse_date("2019.03.01") == "2019-03-01"
        assert parse_date("2019-03-01 10:00:00") == "2019-03-01"
        assert parse_date("") == ""

    def test_normalize_date_js_date(self) -> None:
        # bootstrapTable getData 返回 JS Date 英文 toString
        assert normalize_date_value("Sep 17, 2026 5:27:43 PM") == "2026-09-17"
        assert normalize_date_value("Jan 5, 2018 12:00:00 AM") == "2018-01-05"

    def test_normalize_date_plain(self) -> None:
        assert normalize_date_value("2019-03-01") == "2019-03-01"
        assert normalize_date_value("2019/03/01") == "2019-03-01"
        assert normalize_date_value("") == ""
        # 无法解析原样返回，不静默丢值
        assert normalize_date_value("未知日期") == "未知日期"

    def test_build_approval_name(self) -> None:
        rec = _rec("90000AP0620190300001", "云南某业主开发有限公司",
                   "2019-03-01", amount="12345.6")
        name = build_approval_name(rec, 12345.6)
        assert name.endswith(".pdf")
        assert name.startswith("90000AP0620190300001_")
        assert "12345.60元" in name

    def test_pool_sources_no_invoice_supplement(self) -> None:
        assert "发票补录单" not in POOL_SOURCES
        assert "合同付款单" in POOL_SOURCES


class TestLedgerAndMerge:
    def _rows(self) -> list[dict]:
        return [
            {
                "document_no": "D1", "title": "租金付款",
                "payment_object_name": "云南某业主开发有限公司",
                "business_source": "合同付款单", "status": "已入账",
                "applied_payment_amount": "10,000.00",
                "planned_payment_date": "2019-02-28",
                "actual_payment_date": "2019-03-01",
                "payment_no": "P1", "outgoing_account_name": "账户A",
                "outgoing_bank_account": "1234", "applicant": "张三",
                "document_maker": "李四",
                "attribution_period": "2019年1月-2019年12月",
                "approval_file": "D1_xx.pdf",
            },
            {
                "document_no": "D2", "title": "租金付款",
                "payment_object_name": "某业主",
                "business_source": "付款单", "status": "已入账",
                "applied_payment_amount": "5000",
                "planned_payment_date": "2020-02-28",
                "actual_payment_date": "2020-03-01",
                "payment_no": "P2", "outgoing_account_name": "账户A",
                "outgoing_bank_account": "1234", "applicant": "张三",
                "document_maker": "李四",
                "attribution_period": "未识别",
                "approval_file": "",
            },
        ]

    def test_build_ledger_xlsx(self, tmp_path: Path) -> None:
        out = tmp_path / "台账.xlsx"
        count, total = build_ledger_xlsx(
            self._rows(), out, "业主租金付款台账（某业主）", "测试副标题")
        assert count == 2
        assert total == pytest.approx(15000.0)
        import openpyxl
        wb = openpyxl.load_workbook(out)
        ws = wb.active
        assert ws.title == "业主租金付款台账"
        # 数据行 + 合计行
        assert ws.cell(row=4, column=2).value == "D1"
        assert ws.cell(row=5, column=2).value == "D2"
        assert ws.cell(row=4, column=15).value == "2019年1月-2019年12月"
        assert ws.cell(row=6, column=1).value == "合计"
        assert ws.cell(row=6, column=7).value == pytest.approx(15000.0)
        wb.close()

    def test_merge_approval_pdfs(self, tmp_path: Path) -> None:
        # 用 merge_pdfs 造两个单页 PDF 作为审批单
        p1 = tmp_path / "a.pdf"
        p2 = tmp_path / "b.pdf"
        ok1, _ = merge_pdfs([], p1)  # 空列表会失败，改用真实内容
        assert not ok1
        import fitz
        for p in (p1, p2):
            doc = fitz.open()
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 100), p.stem, fontsize=24)
            doc.save(str(p))
            doc.close()
        items = [("2019-03-01 D1 10,000.00元", p1),
                 ("2020-03-01 D2 5,000.00元", p2)]
        out = tmp_path / "合订.pdf"
        ok, pages = merge_approval_pdfs(items, out, ["业主租金付款流程审批单合订", "测试"])
        assert ok
        assert pages == 3  # 封面 + 2
        doc = fitz.open(str(out))
        toc = doc.get_toc()
        assert len(toc) == 2
        assert "D1" in toc[0][1]
        doc.close()

    def test_merge_empty(self, tmp_path: Path) -> None:
        ok, pages = merge_approval_pdfs([], tmp_path / "x.pdf", ["t"])
        assert not ok and pages == 0

    def test_extract_pdf_text(self, tmp_path: Path) -> None:
        p = tmp_path / "t.pdf"
        import fitz
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        # fitz insert_text 默认字体渲染不了中文，中文夹具必须显式 china-s
        page.insert_text((72, 100), "付款费用归属周期：2025年1月-2025年12月",
                         fontsize=12, fontname="china-s")
        doc.save(str(p))
        doc.close()
        text = extract_pdf_text(p)
        assert "归属周期" in text
