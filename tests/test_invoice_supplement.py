"""invoice_supplement.py 测试 — 发票补录单行数据映射与编号解析。"""

import invoice_supplement as inv


class TestExtractCompanyCode:
    """单据编号 → 公司代码前缀"""

    def test_standard(self):
        assert inv.extract_company_code("90000AP0826090300003") == "90000"

    def test_other_project(self):
        assert inv.extract_company_code("90002AP0826080700003") == "90002"

    def test_empty(self):
        assert inv.extract_company_code("") == ""
        assert inv.extract_company_code(None) == ""

    def test_no_prefix(self):
        assert inv.extract_company_code("AP08260903") == ""


class TestRowSourceCode:
    """单据编号 → 业务来源编码（viewDocDetail documentType 参数）"""

    def test_ap08(self):
        assert inv.row_source_code("90000AP0826090300003") == "AP08"

    def test_ap01(self):
        assert inv.row_source_code("90000AP0126082000007") == "AP01"

    def test_unknown(self):
        assert inv.row_source_code("90000XX266090300003") == ""


class TestRowToRecord:
    """查询页行数据 → 下载记录"""

    def _row(self, **over):
        row = {
            "paymentRequestId": 87028,
            "documentNum": "90000AP0826090300003",
            "title": "茶溪燃气费发票补录呈批",
            "status": "APPROVED",
            "amount": 26155.5,
            "postFlag": "Y",
            "payeeName": "某供应商",
        }
        row.update(over)
        return row

    def test_mapping(self):
        rec = inv.row_to_record(self._row())
        assert rec["document_no"] == "90000AP0826090300003"
        assert rec["business_source"] == "发票补录单"
        assert rec["amount"] == 26155.5
        assert rec["payment_request_id"] == 87028
        assert rec["status"] == "APPROVED"
        assert rec["payee"] == "某供应商"
        assert rec["outgoing_account_name"] == ""  # 无汇出账户信息

    def test_make_date_detected(self):
        """制单日期字段自适应识别"""
        assert inv.row_to_record(self._row(createTime="2026-08-07 10:00:00"))["make_date"] \
            == "2026-08-07"

    def test_make_date_absent(self):
        rec = inv.row_to_record(self._row())
        assert rec["make_date"] == ""

    def test_find_date_field(self):
        assert inv.find_date_field({"id": 1, "createTime": "2026-08-07", "x": "y"}) \
            == "createTime"

    def test_not_found(self):
        assert inv.find_date_field({"id": 1, "title": "无日期"}) == ""

    def test_row_make_date_full_timestamp(self):
        """带时间的值取日期部分"""
        assert inv.row_make_date({"makeDate": "2026-08-31 23:59:59"}) == "2026-08-31"


    def test_project_from_whitelist(self):
        """公司代码在白名单内 → 项目名"""
        rec = inv.row_to_record(self._row(), {"90000"})
        assert rec["project_name"] == "示例综合项目"

    def test_project_outside_whitelist_dropped(self):
        """白名单外的公司代码 → 丢弃（返回 None）"""
        assert inv.row_to_record(self._row(documentNum="99999AP0826090300003"),
                                 {"90000"}) is None

    def test_project_without_whitelist(self):
        """不限项目（账号权限自然边界）→ 未知代码用代码本身"""
        rec = inv.row_to_record(self._row(documentNum="99999AP0826090300003"), None)
        assert rec["project_name"] == "99999"

    def test_no_document_num(self):
        assert inv.row_to_record(self._row(documentNum="")) is None


class TestStatusMap:
    def test_approved_cn(self):
        assert inv.STATUS_CN[inv.STATUS_APPROVED] == "审批通过"


class TestProjectFromCostCenter:
    """补录单项目归属：成本中心前缀（用户需求：按项目分）"""

    def test_exact_project(self):
        assert inv.project_from_cost_center("金湾项目-人力资源部") == "金湾"
        assert inv.project_from_cost_center("茶溪项目-工程物业部") == "茶溪"

    def test_short_forms(self):
        assert inv.project_from_cost_center("茶溪-营运部") == "茶溪"
        assert inv.project_from_cost_center("云南示例综合项目-财务部") == "示例综合项目"

    def test_core_word_fallback(self):
        assert inv.project_from_cost_center("茶溪-财务部") == "茶溪"

    def test_unknown_or_empty(self):
        assert inv.project_from_cost_center("集团总部-行政部") == ""
        assert inv.project_from_cost_center("") == ""
        assert inv.project_from_cost_center(None) == ""

    def test_row_prefers_cost_center_over_company(self):
        """90000（示例商业）发起的补录单按成本中心归属到金湾"""
        row = {
            "documentNum": "90000AP0826091700001",
            "costCenterName": "金湾项目-人力资源部",
            "paymentRequestId": 87314,
        }
        rec = inv.row_to_record(row)
        assert rec["project_name"] == "金湾"

    def test_row_falls_back_to_company(self):
        """成本中心缺失→按公司代码兜底"""
        row = {"documentNum": "90002AP0826080700003", "paymentRequestId": 1}
        rec = inv.row_to_record(row)
        assert rec["project_name"] == "茶溪"

    def test_row_whitelist_outside_dropped(self):
        """成本中心归属不在白名单且公司代码也不命中→丢弃"""
        row = {"documentNum": "99999AP0826012300003",
               "costCenterName": "集团总部-行政部", "paymentRequestId": 1}
        assert inv.row_to_record(row, {"90000"}) is None

    def test_row_whitelist_inside_kept(self):
        """白名单 4 项目全选 + 成本中心指向金湾→保留且按金湾归属"""
        row = {"documentNum": "90000AP0826091700001",
               "costCenterName": "金湾项目-人力资源部", "paymentRequestId": 1}
        rec = inv.row_to_record(row, {"90000", "90002", "90001", "90003"})
        assert rec is not None and rec["project_name"] == "金湾"

    def test_row_whitelist_single_code_cost_center_fallback(self):
        """白名单仅 90000 + 成本中心指向金湾（不在白名单覆盖）→
        成本中心不在白名单时退回公司代码归属（示例综合项目）"""
        row = {"documentNum": "90000AP0826091700001",
               "costCenterName": "金湾项目-人力资源部", "paymentRequestId": 1}
        rec = inv.row_to_record(row, {"90000"})
        assert rec is not None and rec["project_name"] == "示例综合项目"
