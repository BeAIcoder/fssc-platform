"""receipt_matcher.py 测试 — 银行回单匹配（金额一致 + 付款人账户名称一致）。"""

import json
from pathlib import Path

import pytest

import receipt_matcher as rm
from receipt_matcher import (
    MatchOutcome,
    PaymentEntry,
    amounts_match,
    load_records_from_report,
    match_records,
    name_matches,
    normalize_name,
    ST_INSUFFICIENT,
    ST_MATCHED,
    ST_MULTI,
    ST_PAYER_MISMATCH,
    ST_PAYER_UNKNOWN,
    ST_UNMATCHED,
)
from receipt_cutter import ReceiptSlice


def _slice(amount=1000.0, payer="示例商业管理有限公司", payee="某供应商",
           date="2026-09-01", page_idx=0, receipt_no="R001",
           payer_account="", payee_account="") -> ReceiptSlice:
    """辅助：构造测试回单切片。"""
    return ReceiptSlice(
        page_idx=page_idx, y_top=0.0, y_bottom=100.0,
        title="电子回单", amount=amount, amount_raw=f"{amount:.2f}",
        payer=payer, payee=payee, date=date, receipt_no=receipt_no,
        remark="", bank_type="CCB",
        text="付款人: 示例商业管理有限公司 收款人: 某供应商 金额: 1,000.00",
        payer_account=payer_account, payee_account=payee_account,
    )


class _FakeCutter:
    """替身 cutter：记录 cut_and_save 调用。"""

    def __init__(self):
        self.saved = []

    def cut_and_save(self, slice_obj, output_path, margin=5.0):
        self.saved.append(output_path)
        Path(output_path).write_bytes(b"%PDF-fake")
        return str(output_path)


def _triples(*slices, src="bank.pdf"):
    """辅助：把切片包装成 slice_receipts 返回格式。"""
    cutter = _FakeCutter()
    return [(src, s, cutter) for s in slices]


@pytest.fixture
def patched_slices(monkeypatch):
    """monkeypatch slice_receipts，按调用参数返回预设切片。"""
    def _apply(slices):
        monkeypatch.setattr(rm, "slice_receipts", lambda pdfs: _triples(*slices))
    return _apply


class TestAccountMatches:
    """付款账号一致性（账号优先判定）"""

    def test_exact_match(self):
        assert rm.account_matches("900000067756", "900000067756")

    def test_last8_match(self):
        """银行导出可能截断，后 8 位一致视为同账户"""
        assert rm.account_matches("90000000000000000001", "4503900000354")

    def test_mismatch(self):
        assert not rm.account_matches("900000067756", "900000578158")

    def test_empty_side(self):
        assert not rm.account_matches("", "900000067756")
        assert not rm.account_matches("900000067756", "")

    def test_non_digit_stripped(self):
        assert rm.account_matches("9000 0000 000001", "900000067756")


class TestPayerIdentityMatches:
    """付款人身份：账号优先，回退户名"""

    def test_account_priority_resolves_alias(self):
        """账号一致时，即使户名是项目别名也判一致（真实场景：
        系统户名「茶溪商业街项目」vs 回单户名「示例商业管理有限公司」）"""
        entry = PaymentEntry(
            document_no="X", amount=100.0,
            outgoing_account_name="茶溪商业街项目",
            outgoing_bank_account="900000067756",
        )
        s = _slice(amount=100.0, payer="示例商业管理有限公司",
                   payer_account="900000067756")
        assert rm.payer_identity_matches(entry, s)

    def test_account_mismatch_beats_name(self):
        """账号不一致则不通过（即使户名碰巧包含）"""
        entry = PaymentEntry(
            document_no="X", amount=100.0,
            outgoing_account_name="示例",
            outgoing_bank_account="900000067756",
        )
        s = _slice(amount=100.0, payer="示例商业管理有限公司",
                   payer_account="99999999999999")
        assert not rm.payer_identity_matches(entry, s)

    def test_fallback_to_name(self):
        """账号缺失时回退户名比对"""
        entry = PaymentEntry(document_no="X", amount=100.0,
                             outgoing_account_name="示例",
                             outgoing_bank_account="")
        s = _slice(amount=100.0, payer="示例商业管理有限公司",
                   payer_account="900000067756")
        assert rm.payer_identity_matches(entry, s)


class TestSliceDedup:
    """跨文件回单去重标识"""

    def test_same_receipt_no_same_identity(self):
        s1 = _slice(amount=100.0, payer="A", receipt_no="5227")
        s2 = _slice(amount=100.0, payer="A", page_idx=3, receipt_no="5227")
        assert rm._slice_identity("f1.pdf", s1) == rm._slice_identity("f2.pdf", s2)

    def test_no_receipt_no_uses_fingerprint(self):
        s = _slice(amount=100.0, payer="示例", receipt_no="")
        ident = rm._slice_identity("f.pdf", s)
        assert ident[0] == "fp" and ident[1] == 100.0

    def test_different_receipt_differs(self):
        s1 = _slice(amount=100.0, receipt_no="5227")
        s2 = _slice(amount=100.0, receipt_no="5228")
        assert rm._slice_identity("f.pdf", s1) != rm._slice_identity("f.pdf", s2)


class TestSalaryGroupMatch:
    """薪酬付款单分组求和匹配（总额回单拆分到四项目的场景）"""

    def _salary_entry(self, no, title, amount):
        return PaymentEntry(
            document_no=no, amount=amount, business_source="薪酬付款单",
            title=title, outgoing_bank_account="900000045971",
            outgoing_account_name="示例商业管理有限公司",
        )

    def test_category_extraction(self):
        assert rm.salary_category("关于茶溪2026年7月工资付款申请") == "工资"
        assert rm.salary_category("关于园洲2026年8月公积金付款申请") == "公积金"
        assert rm.salary_category("关于金湾2026年7月个人所得税付款申请") == "个税"
        assert rm.salary_category("关于金湾2026年8月社保付款申请") == "社保"
        assert rm.salary_category("无关标题") == ""

    def test_batch_key(self):
        assert rm.salary_batch_key("90000SA022608060005") == "90000SA02260806"
    def test_group_sum_match(self, patched_slices, tmp_path):
        """公积金 3 笔（3236+16766+18252=38254）合计命中 38254 回单"""
        patched_slices([_slice(amount=38254.0, payer="示例商业管理有限公司",
                               receipt_no="5227")])
        entries = [
            self._salary_entry("90000SA022608060013", "园洲公积金付款申请", 3236.0),
            self._salary_entry("90000SA022608060011", "茶溪公积金付款申请", 16766.0),
            self._salary_entry("90000SA022608060012", "金湾公积金付款申请", 18252.0),
        ]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert all(oc.status == ST_MATCHED for oc in outcomes)
        # 组备注一致，指向同一回单
        notes = {oc.match_note for oc in outcomes}
        assert len(notes) == 1
        assert "3 笔合计 38,254.00" in next(iter(notes))
        # 回单信息已填充
        assert outcomes[0].receipt_payer_account or outcomes[0].receipt_source_pdf

    def test_group_unmatched_keeps_unmatched(self, patched_slices, tmp_path):
        """组总额没有对应回单 → 保持未找到，备注写明组合计"""
        patched_slices([_slice(amount=999.0)])
        entries = [
            self._salary_entry("90000SA022608060005", "茶溪工资付款申请", 47383.03),
            self._salary_entry("90000SA022608060006", "金湾工资付款申请", 50095.37),
        ]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert all(oc.status == ST_UNMATCHED for oc in outcomes)
        assert "97,478.40" in outcomes[0].match_note

    def test_group_avoids_used_receipt(self, patched_slices, tmp_path):
        """回单占用：组总额命中的回单若已被占用，不再重复分配"""
        patched_slices([_slice(amount=500.0, receipt_no="A001")])
        # 前一条普通记录先占用 500 回单
        first = PaymentEntry(document_no="DOC001", amount=500.0,
                             outgoing_bank_account="900000045971",
                             outgoing_account_name="示例商业管理有限公司")
        # 薪酬组两笔合计 500（100+400），但回单已被占用
        entries = [first,
                   self._salary_entry("90000SA022608060001", "工资付款申请", 100.0),
                   self._salary_entry("90000SA022608060002", "工资付款申请", 400.0)]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert outcomes[0].status == ST_MATCHED
        assert outcomes[1].status == ST_UNMATCHED
        assert outcomes[2].status == ST_UNMATCHED

    def test_group_identity_member_account_hits(self, patched_slices, tmp_path):
        """组总额命中：只有汇出账号与回单一致的成员附回单，其余转需复核

        实测场景（2026-09-20）：工资 3 笔合计 103,970.24 是**一笔**建行
        0354 总额回单，三笔单据汇出账号分别是 5971/0354/0956——只有 0354
        那条能附这张回单，另两条不串附（否则平安/中行单据后面跟着建行回单）。
        """
        patched_slices([_slice(amount=103970.24, payer="示例商业管理有限公司",
                               payer_account="90000000000000000001",
                               receipt_no="5236")])
        entries = [
            self._salary_entry("90000SA022608060006", "金湾工资付款申请", 50095.37),
            self._salary_entry("90000SA022608060005", "茶溪工资付款申请", 47383.03),
            self._salary_entry("90000SA022608060007", "园洲工资付款申请", 6491.84),
        ]
        # 让成员账号各异（模拟三项目户）
        entries[1].outgoing_bank_account = "90000000000000000001"
        entries[2].outgoing_bank_account = "90000000000000000002"
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert [oc.status for oc in outcomes] == [
            rm.ST_GROUP_ACCOUNT_MISMATCH, ST_MATCHED, rm.ST_GROUP_ACCOUNT_MISMATCH]
        # 附回单的那条：备注写明组合计
        assert "103,970.24" in outcomes[1].match_note
        # 未附回单的两条：备注点名回单账号与本单账号，便于人工确认
        for oc in (outcomes[0], outcomes[2]):
            assert "90000000000000000001" in oc.match_note
            assert oc.entry.outgoing_bank_account in oc.match_note
            assert oc.receipt_amount == 103970.24

    def test_group_subgroup_matches_by_account(self, patched_slices, tmp_path):
        """子组匹配：各项目各从自己账号付款时，各配各的回单（不同银行不串）"""
        patched_slices([
            _slice(amount=47383.03, payer="示例商业管理有限公司",
                   payer_account="90000000000000000001", receipt_no="B0354",
                   page_idx=10),
            _slice(amount=50095.37, payer="示例商业管理有限公司",
                   payer_account="900000045971", receipt_no="B5971",
                   page_idx=11),
            _slice(amount=6491.84, payer="示例商业管理有限公司",
                   payer_account="90000000000000000002", receipt_no="B0956",
                   page_idx=12),
        ])
        entries = [
            self._salary_entry("90000SA022608060005", "茶溪工资付款申请", 47383.03),
            self._salary_entry("90000SA022608060006", "金湾工资付款申请", 50095.37),
            self._salary_entry("90000SA022608060007", "园洲工资付款申请", 6491.84),
        ]
        entries[0].outgoing_bank_account = "90000000000000000001"
        entries[1].outgoing_bank_account = "900000045971"
        entries[2].outgoing_bank_account = "90000000000000000002"
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert all(oc.status == ST_MATCHED for oc in outcomes)
        # 每条回单账号与自己的汇出账号一致（不串用他行回单）
        for oc in outcomes:
            assert oc.receipt_payer_account == oc.entry.outgoing_bank_account
        # 每张回单只被用一次
        assert len({oc.receipt_source_pdf for oc in outcomes}) == 3

    def test_group_same_account_all_attached(self, patched_slices, tmp_path):
        """组内同一账号 → 组总额回单附给全部成员（原有行为不回退）"""
        patched_slices([_slice(amount=500.0, payer="示例商业管理有限公司",
                               payer_account="900000045971", receipt_no="S001")])
        entries = [
            self._salary_entry("90000SA022608060005", "茶溪工资付款申请", 200.0),
            self._salary_entry("90000SA022608060006", "金湾工资付款申请", 300.0),
        ]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert all(oc.status == ST_MATCHED for oc in outcomes)

    def test_member_receipt_consistent_prefers_account(self):
        """账号优先：账号不一致时不因户名相同而判定可附"""
        entry = self._salary_entry("X", "工资付款申请", 100.0)
        s = _slice(amount=100.0, payer="示例商业管理有限公司",
                   payer_account="90000000000000000001")
        assert not rm.member_receipt_consistent(entry, s)
        s.payer_account = "900000045971"
        assert rm.member_receipt_consistent(entry, s)

    def test_account_group_key_last8(self):
        """分组键取末 8 位（与 account_matches 容差口径一致）"""
        assert rm._account_group_key("90000000000000000001") == "00000354"
        assert rm._account_group_key(" 900000045971 ") == "70445971"
        assert rm._account_group_key("") == ""
        assert rm._account_group_key("123") == "123"

    def test_group_identity_fallback_to_name(self, patched_slices, tmp_path):
        """组内账号都与回单付款账号不同 → 候选命中但没人可附，全部转需复核

        实测场景：03-0354 这四张薪酬回单（工资/公积金/个税/社保）都从建行
        0354 一笔付出，而公积金 3 笔单据汇出账号是中行/平安/建行0956——
        账号核不上时不许附他行回单，列出来请人工确认。
        """
        patched_slices([_slice(amount=38254.0, payer="示例商业管理有限公司",
                               payer_account="90000000000000000001",
                               receipt_no="5227")])
        entries = [
            self._salary_entry("90000SA022608060013", "园洲公积金付款申请", 3236.0),
            self._salary_entry("90000SA022608060011", "茶溪公积金付款申请", 16766.0),
            self._salary_entry("90000SA022608060012", "金湾公积金付款申请", 18252.0),
        ]
        # 成员账号改成与回单账号 90000000000000000001 都不同
        entries[0].outgoing_bank_account = "90000000000000000002"
        entries[1].outgoing_bank_account = "900000067756"
        entries[2].outgoing_bank_account = "900000045971"
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert all(oc.status == rm.ST_GROUP_ACCOUNT_MISMATCH for oc in outcomes)
        assert all(oc.matched_slice_pdf == "" for oc in outcomes)
        assert "38,254.00" in outcomes[0].match_note

    def test_category_missing_joins_by_payee(self, patched_slices, tmp_path):
        """断点跳过记录 title 兜底为来源名（类别缺失）→ 按同批次同付款对象归入组

        实测场景（2026-09-19）：0006 断点跳过 title='薪酬付款单'，掉组后单条
        未找到回单；其 payee 与同批工资组一致，归入后组总额命中。
        """
        patched_slices([_slice(amount=103970.24, payer="示例商业管理有限公司",
                               receipt_no="5236")])
        w1 = self._salary_entry("90000SA022608060005", "茶溪工资付款申请", 47383.03)
        w2 = self._salary_entry("90000SA022608060007", "园洲工资付款申请", 6491.84)
        w1.payee = "工资支出虚拟账户"
        w2.payee = "工资支出虚拟账户"
        w3 = PaymentEntry(document_no="90000SA022608060006", amount=50095.37,
                          business_source="薪酬付款单",
                          title="薪酬付款单",  # 类别缺失
                          payee="工资支出虚拟账户",
                          outgoing_bank_account="900000045971",
                          outgoing_account_name="示例商业管理有限公司")
        outcomes = match_records([w1, w2, w3], [Path("bank.pdf")])
        assert all(oc.status == ST_MATCHED for oc in outcomes)
        assert "3 笔合计 103,970.24" in outcomes[2].match_note

    def test_category_missing_no_payee_stays_single(self, patched_slices, tmp_path):
        """类别缺失且无付款对象 → 退回单笔匹配（不误凑组）"""
        patched_slices([_slice(amount=103970.24, receipt_no="5236")])
        entry = PaymentEntry(document_no="90000SA022608060006", amount=50095.37,
                             business_source="薪酬付款单", title="薪酬付款单")
        outcomes = match_records([entry], [Path("bank.pdf")])
        assert outcomes[0].status == ST_UNMATCHED

    def test_invoice_supplement_no_match_needed(self, patched_slices, tmp_path):
        """发票补录单 → 无需匹配（不再标待确认）"""
        patched_slices([_slice(amount=1500.0)])
        entries = [PaymentEntry(document_no="DOC012", amount=1500.0,
                                business_source="发票补录单")]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert outcomes[0].status == rm.ST_NO_MATCH_NEEDED


class TestInternalTransfer:
    """内部划转一收一付消歧（多候选镜像回单归并）"""

    def _transfer_entry(self):
        return PaymentEntry(
            document_no="90001AP0226082700001", amount=1100000.0,
            business_source="资金划拨单", payee="茶溪商业街项目",
            outgoing_bank_account="900000045971",
            outgoing_account_name="示例商业管理有限公司",
        )

    def test_mirror_receipts_merge_to_matched(self, patched_slices, tmp_path):
        """付方银行与收方银行各出一张回单（回单号不同、账号相同）→ 归并判定一致"""
        s1 = _slice(amount=1100000.0, payer="示例商业管理有限公司",
                    payee="示例商业管理有限公司", receipt_no="5252",
                    payer_account="900000045971",
                    payee_account="90000000000000000001")
        s2 = _slice(amount=1100000.0, payer="示例商业管理有限公司",
                    payee="示例商业管理有限公司", receipt_no="0831328453397588",
                    payer_account="900000045971",
                    payee_account="90000000000000000001", page_idx=50)
        patched_slices([s1, s2])
        outcomes = match_records([self._transfer_entry()], [Path("bank.pdf")])
        oc = outcomes[0]
        assert oc.status == ST_MATCHED
        assert "内部划转一收一付" in oc.match_note
        assert "2 张镜像回单" in oc.match_note

    def test_different_payee_accounts_stay_multi(self, patched_slices, tmp_path):
        """收款账号不同的两笔（真多候选，付给不同收款方）→ 保持多候选"""
        s1 = _slice(amount=1100000.0, receipt_no="5252",
                    payer_account="900000045971",
                    payee_account="90000000000000000001")
        s2 = _slice(amount=1100000.0, receipt_no="9999",
                    payer_account="900000045971",
                    payee_account="88888888888888", page_idx=50)
        patched_slices([s1, s2])
        outcomes = match_records([self._transfer_entry()], [Path("bank.pdf")])
        assert outcomes[0].status == ST_MULTI

    def test_payer_account_mismatch_stays_multi(self, patched_slices, tmp_path):
        """候选付款账号与记录汇出账号不一致 → 不消歧，保持多候选（串户保护）"""
        s1 = _slice(amount=1100000.0, receipt_no="5252",
                    payer_account="99999999999999",
                    payee_account="90000000000000000001")
        s2 = _slice(amount=1100000.0, receipt_no="9999",
                    payer_account="99999999999999",
                    payee_account="90000000000000000001", page_idx=50)
        patched_slices([s1, s2])
        # 记录账号 900000045971 与候选 9999... 不一致 → payer_identity_matches
        # 走账号分支返回 False → name_hits 为空 → 付款人不符（账号不一致优先）
        outcomes = match_records([self._transfer_entry()], [Path("bank.pdf")])
        assert outcomes[0].status == ST_PAYER_MISMATCH

    def test_single_candidate_unaffected(self, patched_slices, tmp_path):
        """单候选不受消歧逻辑影响，正常一致"""
        s1 = _slice(amount=1100000.0, receipt_no="5252",
                    payer_account="900000045971",
                    payee_account="90000000000000000001")
        patched_slices([s1])
        outcomes = match_records([self._transfer_entry()], [Path("bank.pdf")])
        assert outcomes[0].status == ST_MATCHED


class TestLegacyReportCompat:
    """旧版下载报告兼容（无 amount/账户字段）"""

    def test_amount_from_output_name(self):
        assert rm._amount_from_output_name(
            r"D:\x\90000TE0226082400001_差旅报销单_经办人甲_460.50元.pdf") == 460.50
        assert rm._amount_from_output_name(
            "90000AP0126080600013_付款单_某公司_3,296.98元.pdf") == 3296.98
        assert rm._amount_from_output_name("no_amount.pdf") == 0.0

    def test_from_report_item_fallback_amount(self):
        item = {
            "document_no": "DOC040", "business_source": "付款单", "status": "completed",
            "output_pdf": r"D:\x\DOC040_付款单_某公司_1,234.56元.pdf",
        }
        e = PaymentEntry.from_report_item(item)
        assert e.amount == 1234.56
        assert e.output_pdf.endswith("元.pdf")

    def test_unknown_legacy_unique_amount_marks_matched(self, patched_slices, tmp_path):
        """旧报告无付款人字段 + 金额唯一命中 → 一致（备注说明）"""
        patched_slices([_slice(amount=500.0, payer="示例商业管理有限公司")])
        entry = PaymentEntry(document_no="DOC041", amount=500.0,
                             business_source="付款单")  # 无账号无户名
        outcomes = match_records([entry], [Path("bank.pdf")])
        oc = outcomes[0]
        assert oc.status == ST_MATCHED
        assert "按金额唯一命中" in oc.match_note

    def test_unknown_legacy_multi_amount_stays_multi(self, patched_slices, tmp_path):
        """旧报告无付款人字段 + 金额多命中 → 需复核-多候选"""
        patched_slices([
            _slice(amount=500.0, receipt_no="A1"),
            _slice(amount=500.0, receipt_no="A2", page_idx=3),
        ])
        entry = PaymentEntry(document_no="DOC042", amount=500.0,
                             business_source="付款单")
        outcomes = match_records([entry], [Path("bank.pdf")])
        assert outcomes[0].status == ST_MULTI

    def test_unknown_legacy_no_amount_hit_unverifiable(self, patched_slices, tmp_path):
        """旧报告无付款人字段 + 金额未命中 → 无法比对"""
        patched_slices([_slice(amount=999.0)])
        entry = PaymentEntry(document_no="DOC043", amount=500.0,
                             business_source="付款单")
        outcomes = match_records([entry], [Path("bank.pdf")])
        assert outcomes[0].status == rm.ST_UNVERIFIABLE


class TestMergePaymentWithReceipt:
    """匹配+合并：付款单 × 回单切片 按付款单号合并"""

    def _real_pdf(self, path: Path, text: str) -> None:
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((50, 72), text)
        doc.save(str(path))
        doc.close()

    def _real_cutter(self, src_pdf: Path):
        """真实切片导出器（src 为真实 PDF，导出整页为切片）。"""
        import fitz

        class _Cutter:
            def cut_and_save(self, slice_obj, output_path, margin=5.0):
                d = fitz.open(str(src_pdf))
                out = fitz.open()
                out.insert_pdf(d, from_page=0, to_page=0)
                out.save(output_path)
                out.close()
                d.close()
                return output_path
        return _Cutter()

    def test_merge_creates_named_file(self, tmp_path):
        """合并输出 {编号}_{标题}_{金额}元_付款单+回单.pdf（付款单在前）"""
        payment = tmp_path / "payment.pdf"
        receipt = tmp_path / "receipt.pdf"
        self._real_pdf(payment, "PAYMENT")
        self._real_pdf(receipt, "RECEIPT")

        entry = PaymentEntry(document_no="DOC020", amount=100.0,
                             output_pdf=str(payment),
                             business_source="付款单", title="某公司关于办公用品的付款申请")
        s = _slice(amount=100.0)
        oc = MatchOutcome(entry=entry, status=ST_MATCHED, receipt_amount=100.0,
                          receipt_slice=s, receipt_cutter=self._real_cutter(receipt))

        out_dir = tmp_path / "merged"
        result = rm.merge_payment_with_receipt(entry, oc, out_dir, tmp_path / "tmp")
        assert result is not None and result.exists()
        # 文件名含标题与金额，便于人工核对
        assert result.name == "DOC020_某公司关于办公用品的付款申请_100.00元_付款单+回单.pdf"

        # 合并后应含 2 页（付款单 + 回单）
        import fitz
        doc = fitz.open(str(result))
        assert doc.page_count == 2
        assert "PAYMENT" in doc[0].get_text()
        assert "RECEIPT" in doc[1].get_text()
        doc.close()

    def test_missing_payment_pdf_returns_none(self, tmp_path):
        entry = PaymentEntry(document_no="DOC021", amount=100.0,
                             output_pdf=str(tmp_path / "nonexistent.pdf"))
        oc = MatchOutcome(entry=entry, status=ST_MATCHED,
                          receipt_slice=_slice(amount=100.0), receipt_cutter=None)
        assert rm.merge_payment_with_receipt(
            entry, oc, tmp_path / "m", tmp_path / "t") is None

    def test_no_slice_returns_none(self, tmp_path):
        payment = tmp_path / "payment.pdf"
        self._real_pdf(payment, "PAYMENT")
        entry = PaymentEntry(document_no="DOC022", amount=100.0,
                             output_pdf=str(payment))
        oc = MatchOutcome(entry=entry, status=ST_MATCHED)  # 无切片引用
        assert rm.merge_payment_with_receipt(
            entry, oc, tmp_path / "m", tmp_path / "t") is None

    def test_fallback_lookup_by_document_no(self, tmp_path):
        """断点续跑记录 output_pdf 为空 → 按单据编号在下载根目录回查"""
        dl_root = tmp_path / "download_payments"
        sub = dl_root / "示例综合项目" / "某标题"
        sub.mkdir(parents=True)
        payment = sub / "DOC023_付款单_收款人_100.00元.pdf"
        self._real_pdf(payment, "PAY")
        receipt = tmp_path / "r.pdf"
        self._real_pdf(receipt, "REC")

        # 模拟回单匹配产物（不应被回查误选）
        junk = dl_root / "回单匹配" / "已匹配"
        junk.mkdir(parents=True)
        (junk / "DOC023_100.00元.pdf").write_bytes(b"%PDF-1")

        entry = PaymentEntry(document_no="DOC023", amount=100.0, output_pdf="")
        oc = MatchOutcome(entry=entry, status=ST_MATCHED, receipt_amount=100.0,
                          receipt_slice=_slice(amount=100.0),
                          receipt_cutter=self._real_cutter(receipt))
        result = rm.merge_payment_with_receipt(
            entry, oc, tmp_path / "merged", tmp_path / "t", download_root=dl_root)
        assert result is not None and result.exists()
        # 标题缺失 → 回退业务来源名
        assert result.name == "DOC023_100.00元_付款单+回单.pdf"


class TestMergeAllMatched:
    """批量合并：状态过滤 + 发票补录单显式排除"""

    def _real_pdf(self, path: Path, text: str) -> None:
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((50, 72), text)
        doc.save(str(path))
        doc.close()

    def _cutter(self, src_pdf: Path):
        import fitz

        class _Cutter:
            def cut_and_save(self, slice_obj, output_path, margin=5.0):
                d = fitz.open(str(src_pdf))
                out = fitz.open()
                out.insert_pdf(d, from_page=0, to_page=0)
                out.save(output_path)
                out.close()
                d.close()
                return output_path
        return _Cutter()

    def test_skips_non_matched_and_invoice_supplement(self, tmp_path):
        payment = tmp_path / "p.pdf"
        receipt = tmp_path / "r.pdf"
        self._real_pdf(payment, "PAY")
        self._real_pdf(receipt, "REC")

        def make_oc(doc_no, status, source="付款单", with_slice=True):
            e = PaymentEntry(document_no=doc_no, amount=100.0,
                             business_source=source, output_pdf=str(payment))
            oc = MatchOutcome(entry=e, status=status, receipt_amount=100.0)
            if with_slice:
                oc.receipt_slice = _slice(amount=100.0)
                oc.receipt_cutter = self._cutter(receipt)
            return oc

        outcomes = [
            make_oc("DOC030", ST_MATCHED),                       # 合并
            make_oc("DOC031", "未找到回单"),                      # 跳过（非一致）
            make_oc("DOC032", rm.ST_NO_MATCH_NEEDED,
                    source="发票补录单"),                          # 显式排除
            make_oc("DOC033", ST_MATCHED),                       # 合并
        ]
        stats = rm.merge_all_matched(outcomes, tmp_path / "已合并")
        assert stats["merged"] == 2
        assert stats["skipped"] == 2
        names = {Path(f).name for f in stats["files"]}
        # 无标题 → 回退业务来源名
        assert names == {"DOC030_付款单_100.00元_付款单+回单.pdf",
                         "DOC033_付款单_100.00元_付款单+回单.pdf"}


class TestNameMatches:
    """付款人账户名称一致性"""

    def test_exact(self):
        assert name_matches("示例商业管理有限公司", "示例商业管理有限公司")

    def test_normalized_containment(self):
        """归一化剥后缀后互相包含"""
        assert name_matches("示例商业管理有限公司", "示例商业管理有限公司昆明分行")
        assert name_matches("示例商业管理有限公司", "示例")

    def test_reversed_containment(self):
        """回单侧是简称也能匹配"""
        assert name_matches("示例", "示例商业管理有限公司")

    def test_different_company(self):
        assert not name_matches("示例商业管理有限公司", "云南某达物业管理有限公司")

    def test_empty_side(self):
        assert not name_matches("", "示例")
        assert not name_matches("示例", "")


class TestNormalizeName:
    def test_strips_whitespace(self):
        assert normalize_name("  示例  ") == "示例"

    def test_empty(self):
        assert normalize_name("") == ""
        assert normalize_name(None) == ""


class TestAmountsMatch:
    def test_exact(self):
        assert amounts_match(1000.0, 1000.0)

    def test_within_tolerance(self):
        assert amounts_match(1000.0, 1000.009)
        assert amounts_match(1000.0, 999.99)

    def test_outside_tolerance(self):
        assert not amounts_match(1000.0, 1000.02)
        assert not amounts_match(1000.0, 999.0)


class TestLoadRecords:
    def test_loads_and_maps_fields(self, tmp_path):
        report = tmp_path / "下载报告.json"
        report.write_text(json.dumps([
            {
                "document_no": "90002AP0226072200001",
                "project": "茶溪",
                "business_source": "资金划拨单",
                "title": "7月划拨",
                "amount": 30000.0,
                "payee": "示例商业管理有限公司",
                "outgoing_account_name": "茶溪管理有限公司",
                "outgoing_bank_account": "4301010100",
                "actual_pay_date": "2026-07-22",
            },
            {"document_no": "NOAMOUNT"},  # 缺字段 → amount=0 → 信息不足
        ], ensure_ascii=False), encoding="utf-8")

        entries = load_records_from_report(report)
        assert len(entries) == 2
        assert entries[0].amount == 30000.0
        assert entries[0].outgoing_account_name == "茶溪管理有限公司"
        assert entries[1].amount == 0.0

    def test_missing_file(self, tmp_path):
        assert load_records_from_report(tmp_path / "none.json") == []


class TestMatchRecords:
    """端到端匹配分类"""

    def test_matched(self, patched_slices, tmp_path):
        patched_slices([_slice(amount=30000.0, payer="示例商业管理有限公司")])
        entries = [PaymentEntry(
            document_no="DOC001", amount=30000.0,
            outgoing_account_name="示例商业管理有限公司",
        )]
        matched_dir = tmp_path / "matched"
        outcomes = match_records(entries, [Path("bank.pdf")], matched_dir=matched_dir)
        assert outcomes[0].status == ST_MATCHED
        assert outcomes[0].receipt_amount == 30000.0
        assert outcomes[0].matched_slice_pdf  # 切片已保存
        assert matched_dir.exists()

    def test_unmatched_no_amount_hit(self, patched_slices, tmp_path):
        patched_slices([_slice(amount=100.0)])
        entries = [PaymentEntry(document_no="DOC002", amount=30000.0,
                                outgoing_account_name="示例")]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert outcomes[0].status == ST_UNMATCHED

    def test_payer_mismatch(self, patched_slices, tmp_path):
        """金额一致但付款人不同 → 警示"""
        patched_slices([_slice(amount=500.0, payer="别的公司有限公司")])
        entries = [PaymentEntry(document_no="DOC003", amount=500.0,
                                outgoing_account_name="示例商业管理有限公司")]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert outcomes[0].status == ST_PAYER_MISMATCH

    def test_payer_unknown_when_record_account_empty(self, patched_slices, tmp_path):
        """记录缺汇出账户信息（旧版报告）：金额唯一命中 → 降级判一致（含备注说明）

        行为变更（v3.7⑩）：旧行为判「需复核-付款人待确认」，导致旧报告全部记录
        进复核列表失去意义；现按金额唯一命中判一致，备注提示缺核对依据。
        金额未命中时仍判「无法比对」（见 test_unknown_legacy_no_amount_hit_unverifiable）。
        """
        patched_slices([_slice(amount=500.0)])
        entries = [PaymentEntry(document_no="DOC004", amount=500.0,
                                outgoing_account_name="")]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert outcomes[0].status == ST_MATCHED
        assert "按金额唯一命中" in outcomes[0].match_note

    def test_multi_candidates(self, patched_slices, tmp_path):
        """两笔同额同付款人回单 → 需复核"""
        patched_slices([
            _slice(amount=500.0, payer="示例", page_idx=0),
            _slice(amount=500.0, payer="示例", page_idx=1),
        ])
        entries = [PaymentEntry(document_no="DOC005", amount=500.0,
                                outgoing_account_name="示例")]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert outcomes[0].status == ST_MULTI
        assert len(outcomes[0].candidates) == 2

    def test_insufficient_record(self, patched_slices, tmp_path):
        patched_slices([_slice()])
        entries = [PaymentEntry(document_no="", amount=0.0)]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert outcomes[0].status == ST_INSUFFICIENT

    def test_receipt_incomplete_when_fields_empty(self, patched_slices, tmp_path):
        """回单侧付款人字段解析为空 → 判「回单信息不全」，不误报串户"""
        s = _slice(amount=500.0, payer="")
        patched_slices([s])
        entries = [PaymentEntry(document_no="DOC010", amount=500.0,
                                outgoing_account_name="示例商业管理有限公司")]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert outcomes[0].status == rm.ST_RECEIPT_INCOMPLETE

    def test_unverifiable_when_record_lacks_payer_info(self, patched_slices, tmp_path):
        """记录无汇出账号/户名且金额未命中 → 判「无法比对」"""
        patched_slices([_slice(amount=999.0)])
        entries = [PaymentEntry(document_no="DOC011", amount=500.0,
                                outgoing_account_name="", outgoing_bank_account="")]
        outcomes = match_records(entries, [Path("bank.pdf")])
        assert outcomes[0].status == rm.ST_UNVERIFIABLE


class TestXlsxReport:
    def test_generate_report(self, tmp_path):
        entry = PaymentEntry(document_no="DOC001", amount=100.0,
                             outgoing_account_name="示例")
        oc = MatchOutcome(entry=entry, status=ST_MATCHED,
                          receipt_amount=100.0, receipt_payer="示例",
                          receipt_payee="某供应商", receipt_date="2026-09-01")
        out = tmp_path / "报告.xlsx"
        assert rm.generate_xlsx_report([oc], out)
        assert out.exists() and out.stat().st_size > 0


class TestCollectReceiptPdfs:
    def test_top_level_only(self, tmp_path):
        """只收顶层 PDF，不递归子目录（避免把下载产物当回单解析）"""
        (tmp_path / "a.pdf").write_bytes(b"%PDF-1")
        sub = tmp_path / "download_payments"
        sub.mkdir()
        (sub / "b.pdf").write_bytes(b"%PDF-2")  # 程序产物，不应收集
        (tmp_path / "c.txt").write_text("not pdf")

        pdfs = rm.collect_receipt_pdfs(tmp_path)
        assert {p.name for p in pdfs} == {"a.pdf"}

    def test_missing_dir(self, tmp_path):
        assert rm.collect_receipt_pdfs(tmp_path / "none") == []
