# -*- coding: utf-8 -*-
"""input_vat_ledger 纯逻辑单元测试（窗口规则 / 明细表映射 / 台账 xlsx / 打印册）。

浏览器链路依赖实机联调，不在单测范围（同 test_owner_rent_ledger 口径）。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from input_vat_ledger import (
    LEDGER_HEADERS,
    _count_by_key,
    _is_invoice_like,
    build_ledger_xlsx,
    invoice_dedupe_key,
    is_approved_status,
    map_detail_invoice_rows,
    map_header_row,
    merge_invoice_bundle,
    merge_invoice_record,
    parse_any_invoice_file,
    within_window,
)


class TestWindowRule:
    def test_make_date_in_window(self):
        keep, _ = within_window("2026-09-03", "2026-09-04 09:26:31", "2026-09-01")
        assert keep

    def test_approval_in_window_but_make_earlier(self):
        keep, _ = within_window("2026-08-15", "2026-09-02 10:00:00", "2026-09-01")
        assert keep

    def test_both_earlier_excluded(self):
        keep, reason = within_window("2026-08-15", "", "2026-09-01")
        assert not keep
        assert "2026-09-01" in reason

    def test_both_unknown_kept(self):
        keep, _ = within_window("", "", "2026-09-01")
        assert keep

    def test_boundary_date_itself_kept(self):
        keep, _ = within_window("2026-09-01", "", "2026-09-01")
        assert keep


class TestApprovedStatus:
    @pytest.mark.parametrize("status", ["审批通过", "已入账", "已付款", "已完成", "付款成功"])
    def test_approved(self, status):
        assert is_approved_status(status)

    @pytest.mark.parametrize("status", ["已作废", "已驳回", "审批中", "待审批", "草稿", "已撤销", "已退回", "付款失败", "退票", "待支付", "未支付", ""])
    def test_rejected(self, status):
        assert not is_approved_status(status)


class TestInvoiceFileClassify:
    """发票类附件识别（9 月口径扩到旅客运输票据与图片发票）。"""

    @pytest.mark.parametrize("name", [
        "发票.pdf", "住宿发票.jpg", "电子行程单.pdf", "订单-电子行程单.pdf",
        "火车票.pdf", "汽车票.pdf", "航空运输电子客票行程单.pdf",
        "12306铁路电子客票.pdf", "invoice_2026.pdf",
    ])
    def test_invoice_like(self, name):
        assert _is_invoice_like(Path("/x") / name)

    @pytest.mark.parametrize("name", [
        "酒店水单.jpg", "合同.pdf", "会议通知.pdf", "接待方案.pdf",
        "电话抄清.doc", "住宿水单.pdf", "审批单.pdf",
        "曲靖企划活动验收单.pdf", "配送清单.pdf", "工资汇总表.pdf",
        "撤场验收单.pdf", "租赁合同终止协议书.pdf",
    ])
    def test_not_invoice_like(self, name):
        # 水单/合同/验收单/清单等即使含发票字样也不能当发票
        assert not _is_invoice_like(Path("/x") / name)

    def test_invoice_subdir_wins(self):
        p = Path("/x/invoice") / "任意名称.dat"
        assert _is_invoice_like(p)

    def test_image_requires_invoice_keyword(self, tmp_path):
        # 图片仅在文件名含发票/票据类字样时收（纯扩展名会把截图/凭证收进来）
        assert _is_invoice_like(tmp_path / "酒店住宿发票.jpg")
        assert not _is_invoice_like(tmp_path / "微信图片20260901.jpg")
        assert not _is_invoice_like(tmp_path / "付款凭证.jpg")


class TestContentBasedDetection:
    """UUID 名附件的**内容判定**（9 月补录单发票即此类，必须收）。"""

    def _mk(self, tmp_path, name, text):
        import fitz
        p = tmp_path / name
        doc = fitz.open()
        page = doc.new_page()
        y = 40.0
        for line in text.splitlines():
            try:
                page.insert_text((30, y), line, fontsize=9, fontname="china-s")
            except Exception:
                pass
            y += 12
        doc.save(str(p))
        doc.close()
        return p

    def test_uuid_named_invoice_detected(self, tmp_path):
        p = self._mk(tmp_path, "bc858913-8752-4a63-8e77-8d6337648148.pdf",
                     "电子发票（增值税专用发票）\n发票号码：\n开票日期：\n"
                     "价税合计（大写）")
        assert _is_invoice_like(p)

    def test_uuid_named_contract_rejected(self, tmp_path):
        p = self._mk(tmp_path, "28a68b12-c655-473b-ac71-5efa0f62d3e0.pdf",
                     "活动合同书\n甲方：示例\n乙方：某公司\n"
                     "双方就本次活动达成如下协议")
        assert not _is_invoice_like(p)

    def test_uuid_named_ticket_detected(self, tmp_path):
        p = self._mk(tmp_path, "9f3a1b2c-1111-2222-3333-444455556666.pdf",
                     "电子发票（铁路电子客票）\n发票号码：25000000000000000001\n"
                     "开票日期：2026年09月10日")
        assert _is_invoice_like(p)


class TestRowApprovalTime:
    """行数据审批完成时间（平台审批日志不可用时的唯一可靠来源）。"""

    def test_update_date_epoch_ms(self):
        from input_vat_ledger import row_approval_time
        assert row_approval_time({"updateDate": 1786326044000}) == \
            "2026-08-10 09:40:44"

    def test_gl_date_fallback(self):
        from input_vat_ledger import row_approval_time
        assert row_approval_time({"updateDate": None,
                                  "glDate": 1786326036000}) == \
            "2026-08-10 09:40:36"

    def test_string_form(self):
        from input_vat_ledger import row_approval_time
        assert row_approval_time({"updateDate": "2026-08-10 09:40:44"}) == \
            "2026-08-10 09:40:44"

    def test_empty(self):
        from input_vat_ledger import row_approval_time
        assert row_approval_time({}) == ""
        assert row_approval_time({"x": 1}) == ""


class TestRowMakeDateRobust:
    def test_epoch_ms(self):
        from input_vat_ledger import _row_make_date_robust
        assert _row_make_date_robust({"applyDate": 1786099657000}) == "2026-08-07"

    def test_js_date_string(self):
        from input_vat_ledger import _row_make_date_robust
        assert _row_make_date_robust(
            {"createTime": "Sep 17, 2026 5:27:43 PM"}) == "2026-09-17"

    def test_iso_string(self):
        from input_vat_ledger import _row_make_date_robust
        assert _row_make_date_robust(
            {"d": "2026-09-17T00:00:00.000Z"}) == "2026-09-17"

    def test_noise_ignored(self):
        from input_vat_ledger import _row_make_date_robust
        assert _row_make_date_robust({"x": "abc", "n": 123}) == ""


class TestCountByKey:
    def test_counts(self):
        rows = [{"reason": "a"}, {"reason": "a"}, {"reason": "b"}, {}]
        out = _count_by_key(rows, "reason")
        assert out.get("a") == 2 and out.get("b") == 1

    def test_empty(self):
        assert _count_by_key([], "reason") == {}


# ── 详情页明细表映射 ──

SUPP_TABLE = [
    ["序号", "付款单据编号", "业务类型", "发票类型", "成本中心", "费用项",
     "到票金额", "税率", "税额", "不含税金额", "备注"],
    ["1", "90000AP0626070700006", "工程物业类支", "专用发票",
     "茶溪项目-工程物业", "应付物业费用",
     "16,732.10", "9%", "1,381.55", "15,350.55", ""],
]

NOISE_TABLE = [
    ["费用项目", "金额", "占比"],
    ["工资", "100,000.00", "50%"],
]


class TestDetailTableMapping:
    def test_supp_detail_row(self):
        records = map_detail_invoice_rows([SUPP_TABLE])
        assert len(records) == 1
        rec = records[0]
        assert rec["invoice_type"] == "专用发票"
        assert rec["amount_total"] == "16,732.10"
        assert rec["tax_rate"] == "9%"
        assert rec["amount_tax"] == "1,381.55"
        assert rec["amount_no_tax"] == "15,350.55"

    def test_noise_table_ignored(self):
        assert map_detail_invoice_rows([NOISE_TABLE]) == []

    def test_header_row_variants(self):
        hit = map_header_row(SUPP_TABLE)
        assert hit is not None and hit[0] == 0
        assert set(hit[1].values()) >= {"invoice_type", "amount_total",
                                        "tax_rate", "amount_tax",
                                        "amount_no_tax"}


class TestMergeRecord:
    def test_pdf_primary_dom_fills(self):
        pdf = {"invoice_no": "26000000000000000001", "invoice_date": "2026-07-30",
               "seller_name": "某燃气有限公司",
               "amount_total": 16732.10, "amount_tax": 1381.55,
               "amount_no_tax": None, "tax_rate": "9%",
               "invoice_type": "电子发票（增值税专用发票）", "confidence": "high"}
        dom = {"amount_no_tax": "15,350.55", "invoice_type": "专用发票"}
        rec = merge_invoice_record(pdf, dom, None)
        assert rec["amount_total"] == pytest.approx(16732.10)
        assert rec["amount_no_tax"] == pytest.approx(15350.55)
        assert rec["data_source"] == "发票PDF"
        assert "专用" in rec["invoice_type"]

    def test_no_tax_derived_when_missing(self):
        rec = merge_invoice_record(
            {"amount_total": 1500.00, "amount_tax": 172.57}, None, None)
        assert rec["amount_no_tax"] == pytest.approx(1327.43)

    def test_dedupe_key(self):
        a = {"invoice_no": "123", "amount_total": 1.0}
        b = {"invoice_no": "123", "amount_total": 2.0}
        assert invoice_dedupe_key(a) == invoice_dedupe_key(b)
        c = {"invoice_no": "", "amount_total": 100.0,
             "invoice_date": "2026-09-01", "seller_name": "X公司"}
        d = {"invoice_no": "", "amount_total": 100.0,
             "invoice_date": "2026-09-01", "seller_name": "X公司"}
        assert invoice_dedupe_key(c) == invoice_dedupe_key(d)
        empty = {"invoice_no": "", "amount_total": None, "invoice_date": "",
                 "seller_name": ""}
        assert invoice_dedupe_key(empty) == "k:0.00||"


def _sample_invoices() -> list[dict]:
    rows = []
    base = {"tax_rate": "9%", "amount_tax": 1381.55, "amount_total": 16732.10,
            "amount_no_tax": 15350.55, "invoice_date": "2026-09-05",
            "invoice_type": "电子发票（增值税专用发票）", "transport": "",
            "business_source": "发票补录单", "remark": "可抵扣依据:专用发票"}
    for i, (proj, seller) in enumerate([
            ("茶溪", "某燃气有限公司"),
            ("茶溪", "某燃气有限公司"),
            ("金湾", "某劳务平台")]):
        row = dict(base)
        row.update({"seq": i + 1, "invoice_no": f"2600000000000000000{i}",
                    "seller_name": seller, "project": proj,
                    "source_doc_no": f"90000AP082609030000{i + 1}"})
        rows.append(row)
    return rows


class TestLedgerXlsx:
    def test_build_and_reload(self, tmp_path):
        from openpyxl import load_workbook
        out = tmp_path / "台账" / "进项抵扣对账台账_测试.xlsx"
        count, total = build_ledger_xlsx(
            _sample_invoices(), out, "进项抵扣对账台账", "副标题测试")
        assert count == 3
        assert total == pytest.approx(16732.10 * 3)

        wb = load_workbook(str(out))
        assert wb.sheetnames[0] == "汇总"
        assert "茶溪" in wb.sheetnames and "金湾" in wb.sheetnames

        ws = wb["汇总"]
        assert ws.cell(row=3, column=1).value == "项目"
        # 两个项目 + 合计行
        assert ws.cell(row=6, column=1).value == "合计"
        assert ws.cell(row=6, column=2).value == 3
        assert ws.cell(row=6, column=3).value == pytest.approx(16732.10 * 3)

        ps = wb["茶溪"]
        header = [ps.cell(row=3, column=c).value
                  for c, _ in enumerate(LEDGER_HEADERS, 1)]
        assert header[1] == "发票号码"
        assert header[3] == "发票可抵税额(元)"
        assert header[6] == "销售方单位名"
        assert ps.cell(row=4, column=1).value == 1  # 序号
        assert ps.cell(row=4, column=2).value == "26000000000000000000"
        # 该项目 2 张，合计行 = 第 6 行
        assert ps.cell(row=6, column=5).value == pytest.approx(16732.10 * 2)


class TestMergeBundle:
    def _one_page_pdf(self, path: Path, text: str = "x") -> Path:
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((50, 50), text or "x")
        doc.save(str(path))
        doc.close()
        return path

    def test_merge_with_cover_and_toc(self, tmp_path):
        a = self._one_page_pdf(tmp_path / "a.pdf", "invoice A")
        b = self._one_page_pdf(tmp_path / "b.pdf", "invoice B")
        out = tmp_path / "out.pdf"
        ok, pages, actual = merge_invoice_bundle(
            [("一、补录单", [("A 100元", a)]),
             ("二、付款池", [("B 200元", b)])],
            out, ["进项发票合并打印", "测试封面"])
        assert ok and pages == 5 and actual == str(out)

    def test_empty_sections(self, tmp_path):
        ok, _, actual = merge_invoice_bundle([], tmp_path / "none.pdf", ["封面"])
        assert not ok and actual == ""


# ══════════════════════════════════════════════════════════════════════
# 2026-10-26 事故回归：销项红字票混进进项台账 / 天量金额进汇总 /
#                      不可抵发票备注空白 / 打印册重复页
# ══════════════════════════════════════════════════════════════════════

from input_vat_ledger import (  # noqa: E402
    InputVatLedger,
    _ledger_row_for,
    _period_label,
)


def _inv(**kw) -> dict:
    base = {
        "invoice_no": "", "invoice_date": "2026-10-15", "seller_name": "",
        "buyer_name": "", "invoice_type": "电子发票（增值税专用发票）",
        "tax_rate": "9%", "amount_total": None, "amount_tax": None,
        "amount_no_tax": None, "direction": "in", "deductible": True,
        "deductible_reason": "专用发票", "project": "项目P",
        "business_source": "付款单", "source_doc_no": "X", "remark": "",
    }
    base.update(kw)
    return base


class TestOutputInvoiceGate:
    """销售方=本方公司（销项发票）不得进进项台账。"""

    @pytest.fixture()
    def ledger(self, tmp_path):
        return InputVatLedger(bm=None, date_start="2026-10-01", date_end="",
                              output_dir=tmp_path, include_all=True)

    def test_output_invoice_excluded(self, ledger):
        red = _inv(invoice_no="26537000000208510351",
                   seller_name="示例商业管理有限公司",
                   buyer_name="某供应商有限公司",
                   amount_total=-19310.75, amount_tax=-1594.47,
                   amount_no_tax=-17716.28, direction="out")
        rep = ledger.finalize([], [red], [])
        assert rep["invoice_count"] == 0
        assert len(rep["dropped_output_invoices"]) == 1
        assert rep["dropped_output_invoices"][0]["invoice_no"] == "26537000000208510351"
        assert rep["total_amount"] == pytest.approx(0.0)

    def test_input_invoice_kept(self, ledger):
        ok = _inv(invoice_no="26537000000000000001",
                  seller_name="某供应商有限公司",
                  amount_total=1060.00, amount_tax=60.00,
                  amount_no_tax=1000.00, direction="in")
        rep = ledger.finalize([], [ok], [])
        assert rep["invoice_count"] == 1
        assert rep["total_amount"] == pytest.approx(1060.00)

    def test_negative_input_red_invoice_kept_as_negative(self, ledger):
        """进项红字票（购方=本方）按票面负数入账，抵扣期冲减。"""
        red_in = _inv(invoice_no="26537000000000000002",
                      seller_name="某供应商有限公司",
                      amount_total=-1060.00, amount_tax=-60.00,
                      amount_no_tax=-1000.00, direction="in")
        rep = ledger.finalize([], [red_in], [])
        assert rep["invoice_count"] == 1
        assert rep["total_amount"] == pytest.approx(-1060.00)
        assert rep["deduct_tax_total"] == pytest.approx(-60.00)


class TestCrossYearInvoice:
    """窗口年度之前的发票要带跨期提示，防重复抵扣。"""

    @pytest.fixture()
    def ledger(self, tmp_path):
        return InputVatLedger(bm=None, date_start="2026-10-01", date_end="",
                              output_dir=tmp_path, include_all=True)

    def test_pre_year_invoice_gets_remark(self, ledger):
        old = _inv(invoice_no="25532000000192643643",
                   invoice_date="2025-12-29",
                   seller_name="某投资商业管理有限公司",
                   amount_total=131471.34, amount_tax=7441.77,
                   amount_no_tax=124029.57)
        rep = ledger.finalize([], [old], [])
        assert rep["invoice_count"] == 1
        assert "早于 2026 年" in rep["invoices"][0]["remark"]
        assert "以前年度" in rep["invoices"][0]["remark"]

    def test_current_year_invoice_has_no_cross_year_remark(self, ledger):
        cur = _inv(invoice_no="26532000000000000009",
                   invoice_date="2026-10-15",
                   seller_name="某供应商有限公司",
                   amount_total=1060.00, amount_tax=60.00,
                   amount_no_tax=1000.00)
        rep = ledger.finalize([], [cur], [])
        assert rep["invoice_count"] == 1
        assert "早于 2026 年" not in rep["invoices"][0]["remark"]


class TestExcludedDocSummary:
    """GUI 完成弹窗要显示窗口外/无票单据，避免误以为漏票。"""

    def test_excluded_note_contains_count_and_top_reasons(self):
        from input_vat_gui import excluded_note

        note = excluded_note({
            "excluded_docs_count": 13,
            "excluded_reasons": {
                "制单2026-09-17/审批完成2026-09-17 均早于 2026-10-25": 16,
                "无发票附件/明细（或均不可解析）": 13,
                "制单2026-10-15/审批完成2026-10-15 均早于 2026-10-25": 11,
                "制单2026-09-03/审批完成2026-09-03 均早于 2026-10-25": 7,
            },
        })
        assert "13 笔" in note
        assert "×16" in note
        # 只列前 3 条原因
        assert "×7" not in note

    def test_excluded_note_accepts_legacy_list_report(self):
        """旧报告 excluded_docs 是逐条 list，不是整数。"""
        from input_vat_gui import excluded_note

        note = excluded_note({
            "excluded_docs": [
                {"document_no": "A", "reason": "窗口外"},
                {"document_no": "B", "reason": "窗口外"},
                {"document_no": "C", "reason": "无发票附件"},
            ],
        })
        assert "3 笔" in note
        assert "窗口外×2" in note
        assert "无发票附件×1" in note

    def test_excluded_note_empty_when_no_exclusions(self):
        from input_vat_gui import excluded_note

        assert excluded_note({"excluded_docs_count": 0}) == ""
        assert excluded_note({"excluded_docs": []}) == ""
        assert excluded_note({}) == ""

    def test_finalize_report_exposes_count_and_reasons(self, tmp_path):
        ledger = InputVatLedger(
            bm=None, date_start="2026-10-01", date_end="",
            output_dir=tmp_path, include_all=True)
        rep = ledger.finalize(
            [], [],
            [{"document_no": "X", "reason": "窗口外"},
             {"document_no": "Y", "reason": "窗口外"},
             {"document_no": "Z", "reason": "无发票附件"}],
        )
        assert rep["excluded_docs_count"] == 3
        assert rep["excluded_reasons"] == {"窗口外": 2, "无发票附件": 1}


class TestInvalidAmountGate:
    """金额合理性校验不通过的记录不得进台账/汇总。"""

    @pytest.fixture()
    def ledger(self, tmp_path):
        return InputVatLedger(bm=None, date_start="2026-10-01", date_end="",
                              output_dir=tmp_path, include_all=True)

    def test_huge_amount_blocked(self, ledger):
        bad = _inv(invoice_no="1", seller_name="某供应商有限公司",
                   amount_total=2.653700000020851e19,
                   amount_tax=1.5020943396344668e18,
                   amount_no_tax=2.503490566057446e19)
        rep = ledger.finalize([], [bad], [])
        assert rep["invoice_count"] == 0
        assert len(rep["dropped_invalid_invoices"]) == 1
        assert "金额异常" in rep["dropped_invalid_invoices"][0]["reason"]

    def test_sum_mismatch_blocked(self, ledger):
        bad = _inv(invoice_no="2", seller_name="某供应商有限公司",
                   amount_total=100.0, amount_tax=10.0, amount_no_tax=50.0)
        rep = ledger.finalize([], [bad], [])
        assert rep["invoice_count"] == 0
        assert "价税合计" in rep["dropped_invalid_invoices"][0]["reason"]

    def test_missing_amount_blocked(self, ledger):
        bad = _inv(invoice_no="3", seller_name="某供应商有限公司")
        rep = ledger.finalize([], [bad], [])
        assert rep["invoice_count"] == 0
        assert "无票面金额" in rep["dropped_invalid_invoices"][0]["reason"]


class TestLedgerRowRemark:
    """备注列：不可抵要写原因，红字要写冲减，兑现 GUI 勾选项承诺。"""

    def test_non_deductible_has_reason(self):
        row = _ledger_row_for(_inv(
            invoice_no="9", amount_total=8985.00, amount_tax=88.96,
            amount_no_tax=8896.04, deductible=False,
            deductible_reason="非专用发票且非运输"), 1)
        assert "不可抵扣" in row["remark"]
        assert "非专用发票且非运输" in row["remark"]

    def test_deductible_has_basis(self):
        row = _ledger_row_for(_inv(
            invoice_no="10", amount_total=96.00, amount_tax=11.04,
            amount_no_tax=84.96), 1)
        assert "可抵扣依据" in row["remark"]

    def test_negative_marks_red_invoice(self):
        row = _ledger_row_for(_inv(
            invoice_no="11", amount_total=-1060.00, amount_tax=-60.00,
            amount_no_tax=-1000.00), 1)
        assert "红字发票" in row["remark"]

    def test_tax_free_no_tax_is_not_zero(self):
        row = _ledger_row_for(_inv(
            invoice_no="12", amount_total=8475.00, amount_tax=0.0,
            amount_no_tax=8475.00, deductible=False,
            deductible_reason="非专用发票且非运输"), 1)
        assert row["amount_no_tax"] == pytest.approx(8475.00)


class TestMergeBundlePageRange:
    """打印册按 page_no 只合并该页，避免多页合订附件重复打印。"""

    def test_single_page_selected(self, tmp_path):
        import fitz
        src = tmp_path / "two_pages.pdf"
        doc = fitz.open()
        for i in (1, 2):
            page = doc.new_page()
            page.insert_text((40, 60), f"page{i}", fontsize=10)
        doc.save(str(src))
        doc.close()

        out = tmp_path / "bundle.pdf"
        ok, pages, path = merge_invoice_bundle(
            [("节一", [("书签A", src, 1), ("书签B", src, 2)])],
            out, ["封面"])
        assert ok
        # 封面 1 页 + 分隔页 1 页 + 两张票各 1 页
        assert pages == 4
        assert Path(path).exists()

    def test_whole_file_when_no_page_no(self, tmp_path):
        import fitz
        src = tmp_path / "two_pages.pdf"
        doc = fitz.open()
        for _ in (1, 2):
            doc.new_page()
        doc.save(str(src))
        doc.close()
        out = tmp_path / "bundle2.pdf"
        ok, pages, _ = merge_invoice_bundle(
            [("节一", [("书签A", src)])], out, ["封面"])
        assert ok
        assert pages == 4


class TestMergeRecordPassthrough:
    """merge_invoice_record 必须透传 direction / page_no（旧实现丢了）。"""

    def test_direction_and_page_no(self):
        rec = merge_invoice_record(
            {"invoice_no": "1", "amount_total": -19310.75,
             "amount_tax": -1594.47, "amount_no_tax": -17716.28,
             "direction": "out", "page_no": 2, "confidence": "high"}, None, None)
        assert rec["direction"] == "out"
        assert rec["page_no"] == 2


class TestPeriodLabel:
    def test_month_label(self):
        assert _period_label("2026-10-01") == "2026年10月结账"

    def test_fallback(self):
        assert _period_label("") == "当期结账"


class TestStaticUndefinedNames:
    """静态检查：模块内不得引用未定义名字。

    2026-10-26 事故（P0-6）：`_pool_rows_fast` 里写了 `_RAW_DATE_FIELDS`
    （真实名是 `RAW_DATE_FIELDS`），NameError 被 per-source 的 except 吞掉，
    7 个业务来源全部静默失败 → 台账变成 0 张发票。
    单测跑不到浏览器链路，故用 pyflakes 兜住这类低级但致命的拼写错误。
    """

    @staticmethod
    def _undefined_names(path: Path) -> list[str]:
        pyflakes = pytest.importorskip("pyflakes.api")
        report = pytest.importorskip("pyflakes.reporter")
        import io

        out, err = io.StringIO(), io.StringIO()
        rep = report.Reporter(out, err)
        pyflakes.checkPath(str(path), rep)
        text = out.getvalue() + err.getvalue()
        return [ln for ln in text.splitlines()
                if "undefined name" in ln or "undefined local" in ln]

    @pytest.mark.parametrize("filename", [
        "input_vat_ledger.py",
        "invoice_pdf_parser.py",
        "config.py",
    ])
    def test_no_undefined_names(self, filename):
        target = Path(__file__).resolve().parent.parent / filename
        assert target.exists(), f"{filename} 不存在"
        problems = self._undefined_names(target)
        assert not problems, "存在未定义名字：\n" + "\n".join(problems)
