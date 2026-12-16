"""数据提取模块 - 从付款池会计页面的结果表格中提取记录数据。

页面结构说明：
- 主内容表格在 Iframe 中加载
- 表格有 30+ 列
- 分页：显示页码（1,2,3,4,5,...,520），有 首页/上一页/下一页/尾页 链接和 GO 按钮
"""

import asyncio
import re

from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from browser_manager import BrowserManager
from logger import log_operation, log_error, log_audit, log_debug
from ui_selectors import SELECTORS
import config


# 表格列名映射：页面显示名 -> 内部字段名
# 基于实际页面表格列：序号, 单据编号, 公司代码, 申请人, 初核人, 付款对象名称,
# 付款批次号, 状态, 入账日期, 会计凭证号, 是否已过账, 过账返回值, 付款编号,
# 业务来源, 经办人, 付款对象编码, 申请付款金额, 计划付款日期, 实际支付日期,
# 付款方式, 汇出银行账号, 汇出账户名称, 汇出分行名称, 汇入银行联行号,
# 汇入银行账号, 汇入账户名称, 汇入银行分行, 报账日期, 报账金额, 报账单备注,
# 币种, 入账金额, 最后处理日期, 制单人
COLUMN_MAPPING: dict[str, str] = {
    "序号": "index",
    "单据编号": "document_no",
    "公司代码": "company_code",
    "申请人": "applicant",
    "初核人": "first_reviewer",
    "付款对象名称": "payment_object_name",
    "付款批次号": "payment_batch_no",
    "状态": "status",
    "入账日期": "accounting_date",
    "会计凭证号": "accounting_voucher_no",
    "是否已过账": "is_posted",
    "过账返回值": "posting_return_value",
    "付款编号": "payment_no",
    "业务来源": "business_source",
    "经办人": "handler",
    "付款对象编码": "payment_object_code",
    "申请付款金额": "applied_payment_amount",
    "计划付款日期": "planned_payment_date",
    "实际支付日期": "actual_payment_date",
    "付款方式": "payment_method",
    "汇出银行账号": "outgoing_bank_account",
    "汇出账户名称": "outgoing_account_name",
    "汇出分行名称": "outgoing_branch_name",
    "汇入银行联行号": "incoming_bank_union_no",
    "汇入银行账号": "incoming_bank_account",
    "汇入账户名称": "incoming_account_name",
    "汇入银行分行": "incoming_bank_branch",
    "报账日期": "reimbursement_date",
    "报账金额": "reimbursement_amount",
    "报账单备注": "reimbursement_remark",
    "币种": "currency",
    "入账金额": "accounting_amount",
    "最后处理日期": "last_processing_date",
    "制单人": "document_maker",
}


class DataExtractor:
    """从付款池会计页面的表格中提取数据记录。

    支持当前页提取、全量分页提取和按行号提取。
    表格内容在 Iframe 中加载。
    分页模式：页码（1,2,3,4,5,...,520），首页/上一页/下一页/尾页链接和 GO 按钮。
    """

    def __init__(self, browser_manager: BrowserManager) -> None:
        """初始化数据提取器。

        Args:
            browser_manager: 浏览器管理器实例。
        """
        self._bm = browser_manager

    async def _get_page(self) -> Page:
        """获取当前页面对象。

        Returns:
            当前活跃的 Page 对象。
        """
        return await self._bm.get_page()

    async def _get_iframe_content(self) -> Page:
        """获取 Iframe 内的内容页面对象。

        付款池会计页面的表格在 Iframe 内加载。
        优先通过 URL 特征匹配目标 Iframe，其次选择可见 Iframe。
        如果找不到 Iframe，则回退到主页面。

        Returns:
            Iframe 内的 Frame 对象，或主 Page 对象。
        """
        page = await self._bm.get_page()

        for attempt in range(20):
            try:
                # 优先匹配付款池会计页面的 Iframe URL
                frame = page.frame(url=lambda url: url and "fin_index" in url)
                if frame:
                    log_operation("获取Iframe内容(数据提取)", "通过 URL 匹配成功进入 Iframe")
                    return frame

                # 回退：遍历所有可见 Iframe
                iframes = await page.locator(SELECTORS["COMMON"]["iframe"][0]).all()
                for iframe_element in iframes:
                    try:
                        if await iframe_element.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                            frame = await iframe_element.content_frame()
                            if frame:
                                log_operation("获取Iframe内容(数据提取)", "通过可见 Iframe 进入成功")
                                return frame
                    except Exception as e:
                        log_error("检查Iframe可见性(数据提取)", e)
                        continue
            except Exception as e:
                log_error("获取Iframe内容失败(数据提取)", e)

            await asyncio.sleep(config.UI_RENDER_WAIT)

        log_operation("获取Iframe内容(数据提取)", "回退到主页面")
        return page

    async def _get_table_headers(self, page: Page) -> list[str]:
        """获取表格的列标题列表。

        Args:
            page: Playwright Page 对象。

        Returns:
            列标题文本列表。
        """
        header_selectors = SELECTORS["TABLE"]["table_header"]

        for selector in header_selectors:
            try:
                headers = page.locator(selector)
                count = await headers.count()
                if count > 0:
                    header_texts = []
                    for i in range(count):
                        text = await headers.nth(i).inner_text()
                        # 清理文本：去除换行和多余空格
                        cleaned = text.strip().replace("\n", " ").strip()
                        header_texts.append(cleaned)
                    log_operation("获取表头", f"列数: {len(header_texts)}, 列名: {header_texts}")
                    return header_texts
            except Exception as e:
                log_error("获取表头失败", e)
                continue

        log_error("获取表头", "未找到表格表头")
        return []

    async def _map_header_to_field(self, header: str) -> str:
        """将页面表头文本映射为内部字段名。

        Args:
            header: 页面表头文本。

        Returns:
            内部字段名，未匹配时返回清理后的表头文本。
        """
        # 精确匹配
        if header in COLUMN_MAPPING:
            return COLUMN_MAPPING[header]
        # 模糊匹配：表头文本包含映射键
        for key, field in COLUMN_MAPPING.items():
            if key in header:
                return field
        # 清理后作为字段名
        cleaned = re.sub(r'[^\w\u4e00-\u9fff]', '_', header).strip('_')
        return cleaned or f"col_{header}"

    async def _extract_row_data(self, page: Page, row_index: int, headers: list[str]) -> dict:
        """提取指定行的数据。

        Args:
            page: Playwright Page 对象。
            row_index: 行索引（从 0 开始）。
            headers: 表头列表。

        Returns:
            行数据字典。
        """
        row_selectors = [
            s.format(row_index=row_index + 1)
            for s in SELECTORS["TABLE"]["row_data_el"]
        ]

        for selector in row_selectors:
            try:
                cells = page.locator(selector)
                cell_count = await cells.count()
                if cell_count > 0:
                    record: dict[str, str] = {}
                    for i in range(min(cell_count, len(headers))):
                        cell_text = await cells.nth(i).inner_text()
                        cleaned = cell_text.strip().replace("\n", " ").strip()
                        field_name = await self._map_header_to_field(headers[i])
                        record[field_name] = cleaned
                    return record
            except Exception as e:
                log_error("提取行数据", e)
                continue

        return {}

    async def get_page_records(self) -> list[dict]:
        """提取当前页面表格中的所有记录。

        表格内容在 Iframe 中加载。

        Returns:
            当前页面的记录列表，每条记录为字典。
        """
        log_operation("提取当前页记录")
        try:
            page = await self._get_iframe_content()

            # 获取表头
            headers = await self._get_table_headers(page)
            if not headers:
                log_error("提取当前页记录", "表头为空，无法提取数据")
                return []

            # 获取数据行
            row_selectors = SELECTORS["TABLE"]["table_rows_el"]

            rows_count = 0
            for selector in row_selectors:
                try:
                    rows = page.locator(selector)
                    rows_count = await rows.count()
                    if rows_count > 0:
                        break
                except Exception as e:
                    log_error("获取数据行数量", e)
                    continue

            if rows_count == 0:
                log_operation("提取当前页记录", "表格无数据行")
                return []

            records: list[dict] = []
            for i in range(rows_count):
                try:
                    record = await self._extract_row_data(page, i, headers)
                    # 过滤空记录和无单据编号的行（如汇总行、占位行）
                    if record and record.get("document_no"):
                        records.append(record)
                        log_debug("行解析",
                                  f"第{i + 1}行 doc={record.get('document_no')}, "
                                  f"code={record.get('company_code')}, "
                                  f"amount={record.get('applied_payment_amount')}")
                    elif record:
                        log_operation("提取当前页记录", f"跳过空记录行 {i + 1}")
                except Exception as e:
                    log_error(f"提取第 {i + 1} 行数据失败", e)
                    continue

            # 合并 bootstrap-table 原始数据中的关键字段
            # 注意：DOM 行顺序可能与 bootstrapTable('getData') 顺序不一致
            # （排序、隐藏行、汇总行被过滤等），因此按单据编号匹配而非按索引匹配
            # 增加重试：如果首次获取为空，可能数据尚未加载完成
            raw_data: list = []
            # 2026-12 修复：大分页 refreshOptions 后表格重新渲染有延迟，
            # 原实现只等 2×1s，11-16 合同分摊 9/9 条拿不到 getData，
            # source_document_type/id 全缺。改为最多 6 次指数退避（约 8s）。
            raw_wait = 0.5
            raw_max_attempts = 6
            for raw_attempt in range(raw_max_attempts):
                try:
                    raw_data = await page.evaluate(
                        """() => {
                            let table = $('#payment_table');
                            if (!table.length) {
                                table = $('.fixed-table-body table').first();
                            }
                            if (table.length && typeof table.bootstrapTable === 'function') {
                                return table.bootstrapTable('getData') || [];
                            }
                            return [];
                        }"""
                    )
                    raw_data = raw_data or []
                    if raw_data:
                        break
                    if raw_attempt < raw_max_attempts - 1:
                        log_operation(
                            "合并表格原始数据",
                            f"第 {raw_attempt + 1} 次获取为空，{raw_wait:.1f}s 后重试",
                        )
                        await asyncio.sleep(raw_wait)
                        raw_wait = min(raw_wait * 2, 2.0)
                except Exception as e:
                    if raw_attempt < raw_max_attempts - 1:
                        log_error("合并表格原始数据获取失败，准备重试", e)
                        await asyncio.sleep(raw_wait)
                        raw_wait = min(raw_wait * 2, 2.0)
                    else:
                        log_error("合并表格原始数据获取失败，已用完所有重试", e)

            # 原始数据中单据编号可能使用不同字段名，逐一探测
            # sourceDocumentNum 是 FSSC bootstrap-table 数据模型中的主键字段名
            # (batch_export_v5.py 和 dev/inspect_detail.py 均使用此字段匹配)
            doc_no_keys = ["sourceDocumentNum", "documentNo", "document_no", "docNo", "number"]
            raw_by_doc_no: dict[str, dict] = {}
            for raw in raw_data:
                if not isinstance(raw, dict):
                    continue
                raw_doc_no = None
                for key in doc_no_keys:
                    if key in raw and raw[key]:
                        raw_doc_no = str(raw[key]).strip()
                        break
                if raw_doc_no:
                    # 存储原始单据编号和规范化后的版本
                    raw_by_doc_no[raw_doc_no] = raw
                    # 同时存储去除空格和特殊字符的版本，增强匹配率
                    normalized = re.sub(r'[\s\-_]', '', raw_doc_no).upper()
                    if normalized != raw_doc_no:
                        raw_by_doc_no[normalized] = raw

            matched = 0
            unmatched = 0
            for record in records:
                doc_no = str(record.get("document_no") or "").strip()
                if not doc_no:
                    unmatched += 1
                    continue
                # 精确匹配
                raw = raw_by_doc_no.get(doc_no)
                if not raw:
                    # 规范化匹配：去除空格、下划线、连字符，统一大写
                    normalized_doc_no = re.sub(r'[\s\-_]', '', doc_no).upper()
                    raw = raw_by_doc_no.get(normalized_doc_no)
                if not raw:
                    # 尝试从原始数据列表中查找包含该单据编号的条目
                    # 有时原始数据中的单据编号包含空格或换行
                    for rd in raw_data:
                        if not isinstance(rd, dict):
                            continue
                        for key in doc_no_keys:
                            if key in rd:
                                raw_doc_val = str(rd[key] or "").strip()
                                if raw_doc_val == doc_no:
                                    raw = rd
                                    break
                                # 检查去除空格后的版本
                                if re.sub(r'[\s\-_]', '', raw_doc_val).upper() == normalized_doc_no:
                                    raw = rd
                                    break
                        if raw:
                            break
                if not raw:
                    # 未匹配到原始数据，记录日志以便排查
                    unmatched += 1
                    continue
                matched += 1
                for key in ["sourceDocumentType", "sourceDocumentId", "sourceDocumentNum", "paymentId"]:
                    if key in raw:
                        record[key] = raw[key]
                # 同时提供内部字段名
                if "sourceDocumentType" in raw:
                    record["source_document_type"] = raw["sourceDocumentType"]
                if "sourceDocumentId" in raw:
                    record["source_document_id"] = raw["sourceDocumentId"]
                if "paymentId" in raw:
                    record["payment_id"] = raw["paymentId"]
            if unmatched > 0:
                log_error(
                    "合并表格原始数据",
                    f"有 {unmatched}/{len(records)} 条记录未匹配到原始数据，"
                    f"缺少 source_document_type/id 可能影响后续详情页打开",
                )
            log_operation(
                "合并表格原始数据",
                f"原始数据行数: {len(raw_data)}, 按单据编号匹配: {matched}/{len(records)}, 未匹配: {unmatched}",
            )
            try:
                pass  # try 块与原始 except 对应，逻辑已内联到上面
            except Exception as e:
                log_error("合并表格原始数据失败", e)
            except Exception as e:
                log_error("合并表格原始数据失败", e)

            log_operation("提取当前页记录完成", f"共 {len(records)} 条")
            return records

        except Exception as e:
            log_error("提取当前页记录异常", e)
            await self._bm.take_screenshot("extract_page_records_error")
            return []

    async def _try_click_next_page(self, page: Page, page_num: int) -> tuple[bool, bool]:
        """策略一：点击"下一页"链接。

        Args:
            page: 当前 iframe 页面对象。
            page_num: 当前页码（仅用于日志）。

        Returns:
            (advanced, stop) 元组。advanced 表示是否成功点击进入下一页；
            stop 表示是否应停止遍历（按钮已禁用，无更多页）。
        """
        for selector in SELECTORS["TABLE"]["next_page"]:
            try:
                next_btn = page.locator(selector).first
                if await next_btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    # 检查按钮是否可点击（非禁用状态）
                    class_attr = await next_btn.get_attribute("class") or ""
                    aria_disabled = await next_btn.get_attribute("aria-disabled") or ""
                    if "disabled" in class_attr or aria_disabled == "true":
                        log_operation("分页遍历结束", "下一页按钮已禁用")
                        return False, True
                    await next_btn.click()
                    log_operation("点击下一页", f"选择器: {selector}")
                    return True, False
            except Exception as e:
                log_error("点击下一页链接", e)
                continue
        return False, False

    async def _try_click_page_number(self, page: Page, page_num: int) -> bool:
        """策略二：点击具体页码。

        Args:
            page: 当前 iframe 页面对象。
            page_num: 目标页码。

        Returns:
            是否成功点击页码跳转。
        """
        try:
            page_selectors = [
                s.format(page_num=page_num)
                for s in SELECTORS["TABLE"]["page_number"]
            ]
            page_btn = page.locator(", ".join(page_selectors)).first
            if await page_btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                await page_btn.click()
                log_operation("点击页码", f"页码: {page_num}")
                return True
        except Exception as e:
            log_error("点击页码跳转", e)
            pass
        return False

    async def _try_go_button_jump(self, page: Page, page_num: int) -> bool:
        """策略三：使用 GO 按钮跳转到指定页码。

        Args:
            page: 当前 iframe 页面对象。
            page_num: 目标页码。

        Returns:
            是否成功通过 GO 按钮跳转。
        """
        try:
            go_input_selectors = SELECTORS["TABLE"]["page_jump_input"]
            go_button_selectors = SELECTORS["TABLE"]["page_jump_button"]

            for input_sel in go_input_selectors:
                try:
                    go_input = page.locator(input_sel).first
                    if await go_input.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await go_input.fill(str(page_num))
                        # 点击 GO 按钮
                        for btn_sel in go_button_selectors:
                            try:
                                go_btn = page.locator(btn_sel).first
                                if await go_btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                                    await go_btn.click()
                                    log_operation("GO按钮跳转", f"页码: {page_num}")
                                    return True
                            except Exception as e:
                                log_error("点击GO按钮", e)
                                continue
                except Exception as e:
                    log_error("GO按钮跳转输入", e)
                    continue
        except Exception as e:
            log_error("GO按钮跳转", e)
            pass
        return False

    async def _try_scroll_load(self, page: Page) -> bool:
        """策略四：滚动加载模式。

        Args:
            page: 当前 iframe 页面对象。

        Returns:
            是否检测到新内容加载。
        """
        try:
            prev_height = await page.evaluate("document.body.scrollHeight")
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            new_height = await page.evaluate("document.body.scrollHeight")
            if new_height > prev_height:
                log_operation("滚动加载", "检测到新内容加载")
                return True
        except Exception as e:
            log_error("滚动加载检测", e)
            pass
        return False

    async def get_all_records(self, max_records: int = 0) -> list[dict]:
        """分页提取所有记录，遍历所有页面。

        分页模式：页码（1,2,3,4,5,...,520），有 首页/上一页/下一页/尾页 链接和 GO 按钮。
        表格内容在 Iframe 中加载。

        分页策略按优先级依次尝试：点击下一页 → 点击页码 → GO按钮跳转 → 滚动加载。
        跨页去重按 document_no，空结果首次重试一次以防瞬时提取错误。

        Args:
            max_records: 最大提取记录数，0 表示不限制。

        Returns:
            所有页面的记录合并列表。
        """
        log_operation("提取全部记录（分页遍历）", f"最大记录数: {max_records or '无限制'}")
        try:
            page = await self._get_iframe_content()
            all_records: list[dict] = []
            # 已提取记录的单据编号集合，用于跨页去重
            seen_doc_nos: set[str] = set()

            # 先提取第一页
            first_page_records = await self.get_page_records()
            # 去重：过滤已见过的单据编号
            new_records: list[dict] = []
            dup_count = 0
            for rec in first_page_records:
                doc_no = str(rec.get("document_no") or "").strip()
                if doc_no and doc_no in seen_doc_nos:
                    dup_count += 1
                    continue
                new_records.append(rec)
                if doc_no:
                    seen_doc_nos.add(doc_no)
            if dup_count:
                log_operation("去重(第 1 页)", f"跳过重复记录 {dup_count} 条")
            all_records.extend(new_records)
            log_operation("第 1 页提取完成", f"本页 {len(first_page_records)} 条, 新增 {len(new_records)} 条")

            # 达到最大记录数则停止
            if max_records > 0 and len(all_records) >= max_records:
                all_records = all_records[:max_records]
                log_operation("达到最大记录数，停止提取", f"已提取 {len(all_records)} 条")
                return all_records

            # 检测分页模式并遍历后续页面
            has_more_pages = True
            page_num = 1
            # 连续空结果计数，用于判断是否真正结束
            consecutive_empty = 0

            while has_more_pages:
                page_num += 1
                has_more_pages = False

                # 依次尝试四种分页策略
                advanced, stop = await self._try_click_next_page(page, page_num)
                if stop:
                    break
                if not advanced:
                    advanced = await self._try_click_page_number(page, page_num)
                if not advanced:
                    advanced = await self._try_go_button_jump(page, page_num)
                if not advanced:
                    advanced = await self._try_scroll_load(page)

                if not advanced:
                    break
                has_more_pages = True

                # 等待新数据加载
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=config.DEFAULT_TIMEOUT_MS)
                except PlaywrightTimeout:
                    pass
                await asyncio.sleep(config.UI_SHORT_WAIT)

                # 提取当前页数据
                page_records = await self.get_page_records()
                if not page_records:
                    # 空结果可能是瞬时提取错误，重试一次后再判断
                    consecutive_empty += 1
                    log_operation(
                        "分页提取空结果",
                        f"第 {page_num} 页无数据，连续空 {consecutive_empty} 次，等待重试",
                    )
                    if consecutive_empty == 1:
                        # 首次空结果：等待更长时间后重试一次
                        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                        page_records = await self.get_page_records()
                        if not page_records:
                            log_operation(
                                "分页遍历结束",
                                f"第 {page_num} 页重试后仍无数据，停止提取",
                            )
                            break
                    else:
                        # 连续第二次空结果，确认结束
                        log_operation(
                            "分页遍历结束",
                            f"第 {page_num} 页连续空结果，停止提取",
                        )
                        break
                # 重试成功，重置连续空计数
                consecutive_empty = 0

                # 去重：过滤已见过的单据编号
                new_records = []
                dup_count = 0
                for rec in page_records:
                    doc_no = str(rec.get("document_no") or "").strip()
                    if doc_no and doc_no in seen_doc_nos:
                        dup_count += 1
                        continue
                    new_records.append(rec)
                    if doc_no:
                        seen_doc_nos.add(doc_no)
                if dup_count:
                    log_operation(
                        f"去重(第 {page_num} 页)", f"跳过重复记录 {dup_count} 条"
                    )

                # 若本页全部为重复记录，说明页面未刷新，视为结束
                if not new_records and page_records:
                    log_operation(
                        "分页遍历结束",
                        f"第 {page_num} 页全部为重复记录，页面可能未刷新，停止提取",
                    )
                    break

                all_records.extend(new_records)
                log_operation(
                    f"第 {page_num} 页提取完成",
                    f"本页 {len(page_records)} 条, 新增 {len(new_records)} 条",
                )

                # 达到最大记录数则停止
                if max_records > 0 and len(all_records) >= max_records:
                    all_records = all_records[:max_records]
                    log_operation("达到最大记录数，停止提取", f"已提取 {len(all_records)} 条")
                    break

                # 安全限制：防止无限循环
                if page_num > 520:
                    log_error("分页遍历", "超过 520 页，强制停止")
                    break

            log_operation("全部记录提取完成", f"共 {len(all_records)} 条")
            log_audit("数据提取", "全量提取", f"成功({len(all_records)}条)")
            return all_records

        except Exception as e:
            log_error("提取全部记录异常", e)
            await self._bm.take_screenshot("extract_all_records_error")
            return all_records

    async def get_record_by_index(self, index: int) -> dict:
        """按行索引获取单条记录。

        Args:
            index: 行索引（从 0 开始）。

        Returns:
            该行的记录字典，索引无效时返回空字典。
        """
        log_operation("按索引提取记录", f"索引: {index}")
        try:
            page = await self._get_iframe_content()

            headers = await self._get_table_headers(page)
            if not headers:
                log_error("按索引提取记录", "表头为空")
                return {}

            record = await self._extract_row_data(page, index, headers)
            if record:
                log_operation("按索引提取记录完成", f"索引: {index}")
            else:
                log_error("按索引提取记录", f"索引 {index} 无数据或越界")

            return record

        except Exception as e:
            log_error(f"按索引提取记录异常 (index={index})", e)
            return {}
