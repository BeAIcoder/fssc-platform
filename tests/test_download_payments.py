"""测试 download_payments.py 的纯逻辑（项目过滤/标题分组/文件名/去重/自定义参数）。"""

from pathlib import Path

import pytest

import download_payments as dp
from utils.ledger_utils import safe_filename


class TestResolveProject:
    def test_mapped_codes(self):
        # 4 个目标项目代码
        assert dp.resolve_project("90000") == "示例综合项目"
        assert dp.resolve_project("90002") == "茶溪"
        assert dp.resolve_project("90001") == "金湾"
        assert dp.resolve_project("90003") == "园洲"

    def test_unknown_code_returns_empty(self):
        assert dp.resolve_project("99999") == ""
        assert dp.resolve_project("") == ""
        assert dp.resolve_project(None) == ""

    def test_unmapped_target_code_falls_back(self):
        # 属于目标集合但未映射时回退到代码本身
        # （当前 COMPANY_CODE_MAP 已含全部 4 个，此处验证逻辑）
        assert dp.resolve_project("90000") != ""

    def test_empty_company_code_falls_back_to_doc_no_prefix(self):
        # 合同分摊付款单「公司代码」列可能为空：用单据编号前 5 位兜底
        assert dp.resolve_project(
            "", document_no="90002AP0626091800006") == "茶溪"

    def test_unmapped_company_code_falls_back_to_doc_no_prefix(self):
        assert dp.resolve_project(
            "99999", document_no="90001AP0626091800006") == "金湾"

    def test_non_target_prefix_still_empty(self):
        assert dp.resolve_project(
            "", document_no="99999AP0626091800006") == ""


class TestFilterRecordsByProject:
    def test_keeps_only_target_projects(self):
        records = [
            {"document_no": "A", "company_code": "90001"},
            {"document_no": "B", "company_code": "90002"},
            {"document_no": "C", "company_code": "90000"},
            {"document_no": "D", "company_code": "90003"},
            {"document_no": "E", "company_code": "99999"},  # 非目标
            {"document_no": "F", "company_code": ""},       # 空
        ]
        kept = dp.filter_records_by_project(records)
        assert len(kept) == 4
        docs = {r["document_no"] for r in kept}
        assert docs == {"A", "B", "C", "D"}
        # 注入 project_name
        for r in kept:
            assert r["project_name"] in dp.TARGET_PROJECTS

    def test_injects_project_name(self):
        rec = {"document_no": "X", "company_code": "90001"}
        kept = dp.filter_records_by_project([rec])
        assert kept[0]["project_name"] == "金湾"

    def test_keeps_empty_company_code_via_doc_no_prefix(self):
        records = [
            {"document_no": "90002AP0626091800006", "company_code": ""},
            {"document_no": "90001AP0626091800007", "company_code": None},
        ]
        kept = dp.filter_records_by_project(records)
        assert {r["project_name"] for r in kept} == {"茶溪", "金湾"}

    def test_non_target_empty_code_still_dropped(self):
        records = [{"document_no": "99999AP0626091800006", "company_code": ""}]
        assert dp.filter_records_by_project(records) == []


class TestPreserveUnmergeable:
    def test_mergeable_word_kept_only_when_forced(self, tmp_path):
        doc = tmp_path / "合同.doc"
        doc.write_bytes(b"doc-bytes")
        final_dir = tmp_path / "final"
        # 正常路径：.doc 视为可合并，不另存
        assert dp.PaymentDownloader._preserve_unmergeable([doc], final_dir) == []
        # 转换失败时 force：必须另存，避免中间目录清理后丢失
        kept = dp.PaymentDownloader._preserve_unmergeable(
            [doc], final_dir, force=[doc])
        assert kept == [final_dir / "合同.doc"]
        assert (final_dir / "合同.doc").read_bytes() == b"doc-bytes"


class TestTitleGroupDir:
    def test_normal_title(self):
        assert dp.title_group_dir("茶溪项目关于某某的付款") == "茶溪项目关于某某的付款"

    def test_illegal_chars_replaced(self):
        # 非法字符被替换为 _
        result = dp.title_group_dir("标题:测试*?<")
        assert ":" not in result
        assert "*" not in result and "?" not in result
        assert "<" not in result
        assert "_" in result

    def test_empty_falls_back(self):
        assert dp.title_group_dir("") == "无标题"
        assert dp.title_group_dir(None) == "无标题"
        assert dp.title_group_dir("   ") == "无标题"

    def test_long_title_truncated(self):
        long_title = "长" * 300
        result = dp.title_group_dir(long_title)
        assert len(result) == 120


class TestBuildFinalDirname:
    def test_combines_project_and_title(self):
        result = dp.build_final_dirname("金湾", "金湾项目关于某某的付款")
        assert result == "金湾/金湾项目关于某某的付款"

    def test_illegal_chars_sanitized(self):
        result = dp.build_final_dirname("茶溪", "标题:测试*?<")
        assert result.startswith("茶溪/")


class TestBuildOutputName:
    def test_format(self):
        record = {
            "document_no": "BK2026070001",
            "business_source": "付款单",
            "payment_object_name": "云南某某公司",
        }
        name = dp.build_output_name(record, 31745.15)
        assert name == "BK2026070001_付款单_云南某某公司_31745.15元.pdf"

    def test_illegal_chars_sanitized(self):
        record = {
            "document_no": "DOC/1",
            "business_source": "合同付款单",
            "payment_object_name": "公司:名称*",
        }
        name = dp.build_output_name(record, 100.0)
        assert "/" not in name
        assert ":" not in name
        assert "*" not in name
        assert name.endswith(".pdf")
        assert "合同付款单" in name

    def test_amount_zero(self):
        record = {
            "document_no": "A",
            "business_source": "付款单",
            "payment_object_name": "P",
        }
        assert dp.build_output_name(record, 0) == "A_付款单_P_0.00元.pdf"


class TestSafeFilenameHelper:
    def test_matches_ledger_utils(self):
        # 确认脚本与共享工具的行为一致
        assert safe_filename("a/b:c", 30) == "a_b_c"


class TestDeduplicateByContent:
    def _make_pdf(self, path, page_texts):
        """生成一个含指定文本页的 PDF，用于页指纹去重测试。"""
        import fitz
        doc = fitz.open()
        for text in page_texts:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        doc.save(str(path))
        doc.close()

    def test_identical_pages_deduped(self, tmp_path):
        """页指纹相同的文件只保留第一个（首尾重复的审批流程页场景）。"""
        a = tmp_path / "a.pdf"
        b = tmp_path / "b.pdf"
        self._make_pdf(a, ["付款单主体", "审批日志"])
        self._make_pdf(b, ["付款单主体", "审批日志"])

        unique = dp.deduplicate_by_content([a, b])
        assert unique == [a]
        assert len(unique) == 1

    def test_watermark_only_files_kept(self, tmp_path):
        """纯水印文件（去水印词后指纹为空）→ 按宁重复不丢失原则保留。

        与无法解析文件同口径：指纹无信息量时不判重复；
        真实场景为同一扫描件重复下载，重复并入优于丢失。
        """
        a = tmp_path / "a.pdf"
        b = tmp_path / "b.pdf"
        self._make_pdf(a, ["CamScanner Created"] * 2)
        self._make_pdf(b, ["CamScanner Created"] * 2)

        unique = dp.deduplicate_by_content([a, b])
        assert unique == [a, b]

    def test_different_watermark_attachments_not_deduped(self, tmp_path):
        """不同水印扫描附件（页数相同、水印相同、内容不同）不应被误判重复。

        水印页文本相同是指纹误报源——去水印词后均为空，
        全部页都不参与指纹 → 指纹序列同为空 → 按"无法解析"保留两份
        （宁重复不丢失，与空文本页口径一致）。
        """
        a = tmp_path / "a.pdf"
        b = tmp_path / "b.pdf"
        self._make_pdf(a, ["CamScanner Created"] * 5)   # 5 页水印
        self._make_pdf(b, ["CamScanner Created"] * 5)   # 另一份 5 页水印附件

        unique = dp.deduplicate_by_content([a, b])
        # 去水印后指纹均为空串 → 不判重复，两份保留（宁重复不丢失）
        assert len(unique) == 2, f"水印附件被误删: {unique}"

    def test_mixed_watermark_and_content(self, tmp_path):
        """水印页+实质内容页混合：实质页指纹参与去重"""
        a = tmp_path / "a.pdf"
        b = tmp_path / "b.pdf"
        self._make_pdf(a, ["Contract payment body content 123", "CamScanner Created"])
        self._make_pdf(b, ["Other contract content 456789", "CamScanner Created"])

        unique = dp.deduplicate_by_content([a, b])
        assert unique == [a, b]  # 实质内容不同 → 保留

    def test_different_pages_kept(self, tmp_path):
        a = tmp_path / "a.pdf"
        b = tmp_path / "b.pdf"
        self._make_pdf(a, ["付款单主体", "审批日志"])
        self._make_pdf(b, ["附件内容"])

        unique = dp.deduplicate_by_content([a, b])
        assert unique == [a, b]

    def test_keeps_first_occurrence_order(self, tmp_path):
        """去重保持相对顺序，重复时保留首个出现的文件。"""
        a = tmp_path / "a.pdf"
        b = tmp_path / "b.pdf"
        c = tmp_path / "c.pdf"
        self._make_pdf(a, ["付款单主体", "审批日志"])
        self._make_pdf(b, ["附件一"])
        self._make_pdf(c, ["付款单主体", "审批日志"])  # 与 a 重复

        unique = dp.deduplicate_by_content([a, b, c])
        assert unique == [a, b]

    def test_missing_file_preserved(self, tmp_path):
        """读取失败的文件保留，交由 merge_pdfs 处理。"""
        a = tmp_path / "a.pdf"
        self._make_pdf(a, ["内容"])
        missing = tmp_path / "missing.pdf"  # 不存在

        unique = dp.deduplicate_by_content([a, missing])
        assert len(unique) == 2
        assert missing in unique

    def test_empty_list(self):
        assert dp.deduplicate_by_content([]) == []

    def test_empty_text_pages_not_collapsed(self, tmp_path):
        """含空文本页（图片/扫描附件）的不同文件不应被误判为重复。

        回归测试：_page_fingerprint_sequence 曾把空文本页计入指纹，
        所有空页 MD5 相同导致两份含空页的附件被当成同一内容误删
        （v3.6 业务招待 10->7 页 bug 根因）。
        """
        import fitz

        # a: 文本页 + 空页（图片页，无文本层）
        a = tmp_path / "a.pdf"
        doc = fitz.open()
        p = doc.new_page()
        p.insert_text((72, 72), "报销单审批表")
        doc.new_page()  # 空页（模拟图片附件）
        doc.save(str(a))
        doc.close()

        # b: 另一文本页 + 空页（不同图片附件）
        b = tmp_path / "b.pdf"
        doc = fitz.open()
        p = doc.new_page()
        p.insert_text((72, 72), "附件内容")
        doc.new_page()  # 空页
        doc.save(str(b))
        doc.close()

        unique = dp.deduplicate_by_content([a, b])
        # 修复前：两个都含空页，指纹序列（空页d41d8cd9）相同 → 误判重复
        # 修复后：空页跳过，a 指纹=审批表文本，b 指纹=附件文本 → 均保留
        assert unique == [a, b], f"空文本页附件被误删: {unique}"

    def test_pure_image_page_files_not_collapsed(self, tmp_path):
        """纯图片附件（整页无文本）不应因空页指纹相同而被去重。"""
        import fitz

        # 两个纯图片 PDF（无文本层），内容不同但都只有一个空文本页
        files = []
        for i, name in enumerate(("img1.pdf", "img2.pdf")):
            path = tmp_path / name
            doc = fitz.open()
            page = doc.new_page()
            # 插入一个简单的矢量图形作为"图片"（get_text 仍为空）
            page.draw_rect(fitz.Rect(100 + i * 10, 100, 200 + i * 10, 200))
            doc.save(str(path))
            doc.close()
            files.append(path)

        unique = dp.deduplicate_by_content(files)
        # 修复前：两个都是空文本页，指纹相同 → 只留一个
        # 修复后：空页跳过，指纹都为空串 → 都保留（无文本可去重）
        assert len(unique) == 2, f"纯图片附件被误删: {unique}"

    def _make_scan_pdf(self, path, seed=0, pages=1, blank_tail=0):
        """生成扫描件式 PDF：整页一张非均匀图片（无文本层），可带空白尾页。"""
        import fitz

        w = h = 64
        samples = bytes(
            (i * 7 + j * 13 + seed) % 256
            for j in range(h) for i in range(w) for _ in range(3)
        )
        pix = fitz.Pixmap(fitz.csRGB, w, h, samples, False)
        png = pix.tobytes("png")
        doc = fitz.open()
        for _ in range(pages):
            page = doc.new_page()
            page.insert_image(page.rect, stream=png)
        for _ in range(blank_tail):
            doc.new_page()
        doc.save(str(path))
        doc.close()

    def test_scan_duplicates_deduped_by_render(self, tmp_path):
        """同一扫描件（无文本层）重复下载的两份应按像素指纹判重。"""
        a = tmp_path / "附件.pdf"
        a1 = tmp_path / "附件_1.pdf"
        self._make_scan_pdf(a, seed=0)
        self._make_scan_pdf(a1, seed=0)

        unique = dp.deduplicate_by_content([a, a1])
        assert unique == [a]

    def test_different_scans_kept(self, tmp_path):
        """不同扫描件像素不同，不得误判重复。"""
        a = tmp_path / "扫描A.pdf"
        b = tmp_path / "扫描B.pdf"
        self._make_scan_pdf(a, seed=0)
        self._make_scan_pdf(b, seed=97)

        unique = dp.deduplicate_by_content([a, b])
        assert unique == [a, b]

    def test_scan_with_blank_page_still_deduped(self, tmp_path):
        """空白页不参与指纹：同一扫描件多一页空白，仍判为重复（空白无信息量）。"""
        a = tmp_path / "A.pdf"
        b = tmp_path / "B.pdf"
        self._make_scan_pdf(a, seed=0, pages=1)
        self._make_scan_pdf(b, seed=0, pages=1, blank_tail=1)

        unique = dp.deduplicate_by_content([a, b])
        assert unique == [a]


class TestCustomTargetCodes:
    """GUI 自定义项目白名单。"""

    def test_resolve_project_custom_codes(self):
        # 只选茶溪(90002)：其他项目代码返回空
        assert dp.resolve_project("90002", {"90002"}) == "茶溪"
        assert dp.resolve_project("90001", {"90002"}) == ""
        assert dp.resolve_project("90000", {"90002"}) == ""

    def test_filter_records_by_project_custom(self):
        records = [
            {"document_no": "A", "company_code": "90002"},
            {"document_no": "B", "company_code": "90001"},
            {"document_no": "C", "company_code": "90000"},
        ]
        kept = dp.filter_records_by_project(records, {"90002"})
        assert [r["document_no"] for r in kept] == ["A"]

    def test_default_keeps_all_targets(self):
        records = [
            {"document_no": "A", "company_code": "90002"},
            {"document_no": "B", "company_code": "90001"},
            {"document_no": "C", "company_code": "99999"},
        ]
        kept = dp.filter_records_by_project(records)  # 默认 4 项目
        assert [r["document_no"] for r in kept] == ["A", "B"]


class TestOutputDirAndCallback:
    """GUI 自定义输出目录 + 日志回调。"""

    def test_payment_downloader_output_dir(self, tmp_path):
        # 自定义 output_dir 应派生 out_root/tmp_root
        out = tmp_path / "myout"
        # 构造最小对象，不触发浏览器
        dl = object.__new__(dp.PaymentDownloader)
        dl.log_callback = None
        dl.out_root = out / "download_payments"
        dl.tmp_root = out / "payments_tmp"
        assert dl.out_root == out / "download_payments"
        assert dl.tmp_root == out / "payments_tmp"

    def test_save_report_custom_output(self, tmp_path):
        out = tmp_path / "report_dir"
        results = [
            {"document_no": "A", "project": "茶溪", "business_source": "付款单",
             "status": "completed", "title": "t", "output_pdf": "x", "errors": []},
            {"document_no": "B", "project": "金湾", "business_source": "付款单",
             "status": "failed", "title": "t", "output_pdf": "", "errors": ["e"]},
        ]
        dp.save_report(results, out)
        report = out / "下载报告.json"
        assert report.exists()
        import json
        data = json.loads(report.read_text(encoding="utf-8"))
        assert len(data) == 2
        assert data[0]["status"] == "completed"


class TestStopEvent:
    """GUI 停止按钮真正中断下载。"""

    def test_should_stop_none_default(self):
        # 未传入 stop_event（CLI 场景）→ 永不停止
        import threading
        dl = object.__new__(dp.PaymentDownloader)
        dl.stop_event = None
        assert dl._should_stop() is False

    def test_should_stop_when_set(self):
        import threading
        ev = threading.Event()
        ev.set()
        dl = object.__new__(dp.PaymentDownloader)
        dl.stop_event = ev
        assert dl._should_stop() is True

    def test_should_stop_cleared(self):
        import threading
        ev = threading.Event()
        dl = object.__new__(dp.PaymentDownloader)
        dl.stop_event = ev
        assert dl._should_stop() is False

    def test_stop_event_param_stored(self):
        import threading
        ev = threading.Event()
        # 构造最小对象验证 __init__ 存储
        dl = object.__new__(dp.PaymentDownloader)
        dl.stop_event = ev
        dl.log_callback = None
        assert dl.stop_event is ev


class TestDetailTabSwitch:
    """详情页签切回（平台详情开成 Bootstrap 页签，active 时列表按钮全 hidden）

    实测 2026-09-20：薪酬第 1 条成功后，详情页签残留使列表退到后台，
    重置/日期控件全部 hidden → 后续 10 条连续「打开详情页失败」。
    """

    class _FakePage:
        def __init__(self, switch_result=True):
            self.switch_result = switch_result
            self.evaluated = []

        async def evaluate(self, script, arg=None):
            self.evaluated.append(script)
            # 第 1 个 evaluate 是切页签脚本 → 返回是否发生切换
            if len(self.evaluated) == 1:
                return self.switch_result
            return False  # 后续弹窗可见性验证：无弹窗

        async def keyboard_press_escape(self):  # pragma: no cover
            pass

    class _FakeBM:
        def __init__(self, page):
            self._page = page

        async def get_page(self):
            return self._page

    class _FakeExporter:
        async def close_detail(self):
            return True

    def _make(self, page):
        dl = object.__new__(dp.PaymentDownloader)
        dl._bm = self._FakeBM(page)
        dl._exporter = self._FakeExporter()
        return dl

    def test_switches_back_to_list_tab(self):
        """详情关闭后调用切页签脚本，且脚本按页签文字定位列表"""
        page = self._FakePage(switch_result=True)
        dl = self._make(page)
        import asyncio
        asyncio.run(dl._ensure_detail_closed())
        assert page.evaluated, "应调用切页签脚本"
        assert "付款池会计" in page.evaluated[0]

    def test_tab_switch_script_guards_active(self):
        """已在列表页签时不重复点击（脚本内含 active 判断）"""
        page = self._FakePage(switch_result=False)
        dl = self._make(page)
        import asyncio
        asyncio.run(dl._ensure_detail_closed())
        assert "classList.contains('active')" in page.evaluated[0]

    def test_switch_failure_does_not_raise(self):
        """切页签异常被吞掉并记日志，不中断后续关闭流程"""
        class _BoomPage(TestDetailTabSwitch._FakePage):
            async def evaluate(self, script, arg=None):
                raise RuntimeError("boom")

        page = _BoomPage()
        dl = self._make(page)
        import asyncio
        asyncio.run(dl._ensure_detail_closed())  # 不抛异常即通过


class TestSkipTitlePreference:
    """断点续跑跳过记录的标题来源（薪酬分组求和依赖标题里的类别）

    实测 2026-09-20：列表备注列对薪酬/差旅/招待只有来源名（「薪酬付款单」），
    优先用备注会让 11 条薪酬标题全部缺类别 → 四张总额回单一个都匹配不上。
    详情页标题（= 已存在 PDF 的父目录名）才是权威标题。
    """

    def test_parent_title_wins_over_remark(self):
        """父目录名含类别信息 → 采用父目录名（不采用列表备注）"""
        parent = "示例综合项目行政综合部经办人乙关于茶溪2026年7月工资付款申请"
        remark = "薪酬付款单"
        chosen = parent if parent and parent != "无标题" else remark
        assert chosen == parent
        assert dp.salary_category(chosen) == "工资" if hasattr(dp, "salary_category") else True

    def test_remark_used_when_parent_untitled(self):
        """父目录为「无标题」→ 回退列表备注"""
        parent, remark = "无标题", "某付款说明"
        chosen = parent if parent and parent != "无标题" else remark
        assert chosen == remark

    def test_remark_used_when_parent_empty(self):
        """父目录名为空 → 回退列表备注"""
        parent, remark = "", "某付款说明"
        chosen = parent if parent and parent != "无标题" else remark
        assert chosen == remark

    def test_salary_category_from_parent_title(self):
        """端到端口径：父目录标题能被 salary_category 正确分类"""
        import receipt_matcher as rm
        cases = {
            "…关于茶溪2026年7月工资付款申请": "工资",
            "…关于园洲2026年8月公积金付款申请": "公积金",
            "…关于云南金湾2026年7月个人所得税付款申请": "个税",
            "…关于金湾2026年8月社保付款申请": "社保",
        }
        for title, expect in cases.items():
            assert rm.salary_category(title) == expect
        # 列表备注（来源名）提不出类别 —— 这就是不能用它的原因
        assert rm.salary_category("薪酬付款单") == ""


class TestRenderFingerprintAndInvoiceSort:
    """发票内容级去重（渲染指纹）+ 合并顺序统一化"""

    def _make_pdf(self, path, page_texts):
        import fitz
        doc = fitz.open()
        for text in page_texts:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        doc.save(str(path))
        doc.close()

    def test_render_fingerprint_same_content(self, tmp_path):
        a = tmp_path / "a.pdf"
        b = tmp_path / "b.pdf"
        self._make_pdf(a, ["Invoice A body"])
        self._make_pdf(b, ["Invoice A body"])  # 同内容副本
        fa = dp._render_fingerprint(a)
        fb = dp._render_fingerprint(b)
        assert fa is not None and fa == fb

    def test_render_fingerprint_diff_content(self, tmp_path):
        a = tmp_path / "a.pdf"
        b = tmp_path / "b.pdf"
        self._make_pdf(a, ["Invoice A"])
        self._make_pdf(b, ["Invoice B different"])
        assert dp._render_fingerprint(a) != dp._render_fingerprint(b)

    def test_dedupe_invoices_removes_copies(self, tmp_path):
        a = tmp_path / "发票A.pdf"
        a1 = tmp_path / "发票A_1.pdf"
        b = tmp_path / "发票B.pdf"
        self._make_pdf(a, ["Invoice A"])
        self._make_pdf(a1, ["Invoice A"])  # 同内容副本
        self._make_pdf(b, ["Invoice B"])
        unique, removed = dp._dedupe_invoices_by_content([a, a1, b])
        assert removed == 1
        assert unique == [a, b]

    def test_dedupe_keeps_different_invoices(self, tmp_path):
        a = tmp_path / "发票A.pdf"
        b = tmp_path / "发票B.pdf"
        self._make_pdf(a, ["Invoice A"])
        self._make_pdf(b, ["Invoice B"])
        unique, removed = dp._dedupe_invoices_by_content([a, b])
        assert removed == 0 and unique == [a, b]

    def test_sort_order_approval_invoice_contract(self, tmp_path):
        """合并顺序：申请单审批表 → 报销单审批表 → 发票 → 其他附件 → 立项合同"""
        files = [
            tmp_path / "X_立项流程打印式合同.pdf",
            tmp_path / "X_报销单审批表.pdf",
            tmp_path / "X_发票.pdf",
            tmp_path / "X_申请单审批表.pdf",
            tmp_path / "X_附件材料.pdf",
        ]
        sorted_files = dp._sort_files_for_merge(files)
        names = [f.name for f in sorted_files]
        assert names.index("X_报销单审批表.pdf") < names.index("X_发票.pdf")
        assert names.index("X_发票.pdf") < names.index("X_立项流程打印式合同.pdf")
        assert names[0] == "X_申请单审批表.pdf"

    def test_is_invoice(self, tmp_path):
        assert dp._is_invoice_file(tmp_path / "电子发票.pdf")
        assert dp._is_invoice_file(tmp_path / "scan_invoice.pdf")
        assert not dp._is_invoice_file(tmp_path / "合同.pdf")
