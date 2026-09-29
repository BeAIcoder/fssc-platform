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
