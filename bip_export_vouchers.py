"""BIP 凭证列表自动导出工具

通过浏览器自动化从 BIP 财务系统导出凭证列表 Excel，
供 bip_match_v2.py 的 read_bip_export() 使用。

流程：
  1. 登录 BIP 系统
  2. 导航到凭证查询页面
  3. 逐个选择 4 个账簿（金湾/茶溪/示例/园洲）
  4. 设置期间范围（2026.01~2026.06）
  5. 设置每页 5000 行
  6. 用 JS evaluate 读取表格数据
  7. 写入 Excel（每账簿一个 Sheet）
  8. 保存到 downloads/凭证列表_YYYYMMDD_HHMMSS.xlsx

用法:
  python bip_export_vouchers.py             # 有头模式
  python bip_export_vouchers.py --headless  # 无头模式
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook

# 复用 BIPPrinter 的登录/导航/查询能力
from bip_print_final import BIPPrinter
from bip_printer.utils import log as _log
from logger import log_error

import config

DOWNLOAD_DIR = config.DOWNLOAD_DIR
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

# 账簿映射（统一引用 config 单一数据源）
from config import BOOKS


class BIPVoucherExporter(BIPPrinter):
    """BIP 凭证列表导出器 — 复用 BIPPrinter 的登录/导航/查询能力。"""

    async def export_voucher_list(self) -> Path | None:
        """导出 BIP 凭证列表到 Excel。

        Returns:
            导出的 Excel 文件路径，失败返回 None。
        """
        results: dict[str, list[dict]] = {}

        try:
            # 1. 初始化浏览器
            await self.setup()

            # 2. 登录 BIP
            if not await self.login():
                _log("登录失败，终止导出", "ERROR")
                return None

            # 3. 导航到凭证查询页面
            if not await self.navigate_to_voucher_query():
                _log("导航失败，终止导出", "ERROR")
                return None

            # 4. 获取凭证查询 frame
            frame, page = await self.get_voucher_frame()
            if not frame:
                _log("无法获取凭证查询页面 frame", "ERROR")
                return None

            # 5. 日期范围配置 — 使用 API 拦截器（比 UI 操作更可靠）
            date_start_raw = os.getenv("DATE_START", "2026-01-01")
            date_end_raw = os.getenv("DATE_END", "")
            if not date_end_raw:
                date_end_raw = datetime.now().strftime("%Y-%m-%d")
            # BIP 期间格式: 2026-01 ~ 2026-06 (用于 API 拦截器的 rangeperiod)
            period_start = date_start_raw[:7]  # 2026-01
            period_end = date_end_raw[:7]      # 2026-06
            _log(f"期间范围: {period_start} ~ {period_end}")

            # 注册 API 响应监听器（被动捕获搜索 API 返回的数据）
            self._api_response_data = []
            self._setup_api_interceptor(period_start, period_end)

            # 6. 逐个账簿导出
            for idx, (book_full, book_short) in enumerate(BOOKS):
                _log(f"\n{'─' * 50}")
                _log(f"开始导出账簿: {book_short} ({book_full})")

                # 非首次切换时，先 ESC 关闭可能残留的弹窗
                if idx > 0:
                    try:
                        await frame.keyboard.press("Escape")
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                    except Exception as e:
                        log_error("关闭残留弹窗", e)
                        pass

                # 重新获取 frame
                frame, page = await self.get_voucher_frame()
                if not frame:
                    _log("frame 丢失，跳过", "WARN")
                    results[book_full] = []
                    continue

                # 切换账簿
                success = await self.select_account_book(frame, book_full, book_short)
                if not success:
                    _log(f"切换账簿失败: {book_short}", "ERROR")
                    results[book_full] = []
                    continue

                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

                # 直接调用 BIP 搜索 API 获取 2026 年凭证数据
                # context.route 拦截器在 React 前端不生效，改为直接 API 调用
                api_rows = await self._fetch_vouchers_via_api(page, book_full, period_start, period_end)
                if api_rows:
                    _log(f"API直接调用获取 {len(api_rows)} 条记录")
                    rows = self._parse_api_response(api_rows, book_full)
                    _log(f"解析后 {len(rows)} 行数据")
                else:
                    _log("API直接调用未获取数据，回退到 UI 搜索", "WARN")
                    # 回退：通过 UI 搜索触发 API（被动监听捕获）
                    await self._search_via_ui(frame, page, book_short)
                    await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
                    if self._api_response_data:
                        rows = self._parse_api_response(self._api_response_data, book_full)
                        _log(f"被动监听捕获 {len(rows)} 行数据")
                        self._api_response_data = []
                    else:
                        rows = await self._read_table_data_with_scroll(frame, page)
                        _log(f"DOM 读取 {len(rows)} 行数据")
                results[book_full] = rows

            # 7. 写入 Excel
            return self._write_excel(results)

        except Exception as e:
            _log(f"导出异常: {e}", "ERROR")
            return None
        finally:
            await self.teardown()

    def _setup_api_interceptor(self, period_start: str, period_end: str) -> None:
        """注册 API 响应监听器：被动捕获搜索 API 返回的凭证数据。

        不拦截/修改请求（route.fetch/continue_ 会破坏 BIP 前端响应流）。
        改为被动监听 page.on("response")，在搜索触发时自动捕获 API 返回的 recordList。
        期间和分页通过 UI 操作设置（点击「全部」期间按钮）。
        """
        if not self.context:
            _log("context 不可用，无法注册 API 监听器", "WARN")
            return

        _log("API 监听器: 被动响应捕获（期间由 UI 设置）")

        self._api_total_count = 0
        self._api_page_size = 10
        self._api_total_locked = False
        self._api_url = ""  # API URL（从被动监听中捕获）
        self._api_request_body = {}  # 最近的 API 请求体（从被动监听中捕获）

        rangeperiod_value = f"{period_start},{period_end},0"
        _log(f"API 拦截器: rangeperiod={rangeperiod_value}, pageSize=5000")

        async def _on_response(response):
            """被动监听 BIP 搜索 API 响应"""
            try:
                url = response.url
                if "mdf-node/uniform/bill/list" not in url:
                    return
                if not self._api_url:
                    self._api_url = url
                    _log(f"API URL: {url}", "INFO")
                body = await response.text()
                data = json.loads(body)
                d = data.get("data", {})
                if isinstance(d, dict):
                    rows = d.get("recordList", [])
                    total = d.get("recordCount", 0)
                    page_count = d.get("pageCount", 0)
                    page_size = d.get("pageSize", 10)
                    # 调试: 打印第一条记录的凭证号相关字段
                    if rows and not self._api_response_data:
                        first = rows[0]
                        _log(f"API首条: billCode={first.get('billCode')!r}, "
                             f"voucherType_sort={first.get('voucherType_sort')!r}, "
                             f"voucherid={first.get('voucherid')!r}, "
                             f"period={first.get('period')!r}", "INFO")
                    if total and total > 1 and not self._api_total_locked:
                        self._api_total_count = total
                        self._api_page_size = page_size
                        self._api_total_locked = True
                        _log(f"API分页信息: 总{total}条, {page_count}页, 每页{page_size}条")
                    if rows:
                        self._api_response_data.extend(rows)
                        _log(f"监听API响应: +{len(rows)} 条 (累计 {len(self._api_response_data)})")
            except Exception as e:
                log_error("监听API响应", e)
                pass

        # 注册请求拦截：修改 rangeperiod + pageSize（用 route.fetch 修改请求体）
        async def _intercept(route):
            try:
                post_data = route.request.post_data
                if not post_data:
                    await route.continue_()
                    return
                data = json.loads(post_data)
                modified = False
                # 1. 改 pageSize
                if "page" in data:
                    data["page"]["pageSize"] = 5000
                    data["page"]["pageIndex"] = 1
                    modified = True
                # 2. 改 rangeperiod
                commonVOs = data.get("condition", {}).get("commonVOs", [])
                for vo in commonVOs:
                    if vo.get("itemName") == "rangeperiod":
                        old_val = vo.get("value1", "")
                        vo["value1"] = rangeperiod_value
                        modified = True
                        _log(f"修改API: rangeperiod {old_val} → {rangeperiod_value}", "OK")
                        break

                if modified:
                    modified_data = json.dumps(data, ensure_ascii=False)
                    headers = dict(route.request.headers)
                    headers["content-type"] = "application/json"
                    response = await route.fetch(post_data=modified_data, headers=headers)
                    body = await response.text()
                    # 解析响应捕获数据
                    try:
                        resp_data = json.loads(body)
                        d = resp_data.get("data", {})
                        if isinstance(d, dict):
                            rows = d.get("recordList", [])
                            total = d.get("recordCount", 0)
                            # 调试: 打印第一条记录的凭证号相关字段
                            if rows and not self._api_response_data:
                                first = rows[0]
                                _log(f"API首条记录: billCode={first.get('billCode')!r}, "
                                     f"voucherType_sort={first.get('voucherType_sort')!r}, "
                                     f"voucherid={first.get('voucherid')!r}, "
                                     f"period={first.get('period')!r}", "INFO")
                            if rows:
                                self._api_response_data.extend(rows)
                                _log(f"捕获API响应: +{len(rows)} 条 (总计{total}条)")
                            elif total:
                                _log(f"API响应: {total}条但recordList为空", "WARN")
                    except (json.JSONDecodeError, KeyError):
                        pass
                    await route.fulfill(response=response, body=body)
                else:
                    await route.continue_()
            except Exception as e:
                _log(f"API 拦截异常: {e}", "WARN")
                try:
                    await route.continue_()
                except Exception as e:
                    log_error("拦截器回退继续请求", e)
                    pass

        # 注册响应监听 + 请求捕获
        async def _on_request(request):
            try:
                url = request.url
                if "mdf-node/uniform/bill/list" not in url:
                    return
                post_data = request.post_data
                if post_data:
                    self._api_request_body = json.loads(post_data)
            except Exception as e:
                log_error("监听API请求", e)
                pass

        for pg in self.context.pages:
            pg.on("response", _on_response)
            pg.on("request", _on_request)
        def _on_new_page(page):
            page.on("response", _on_response)
            page.on("request", _on_request)
        self.context.on("page", _on_new_page)

        # 注册请求拦截
        try:
            self.context.route("**/mdf-node/uniform/bill/list**", _intercept)
            _log("API 拦截器已注册（rangeperiod+pageSize修改 + 响应监听）", "OK")
        except Exception as e:
            _log(f"注册 API 拦截器失败: {e}", "WARN")

    async def _fetch_remaining_pages(self, frame, page) -> None:
        """通过点击 BIP 分页「下一页」按钮获取剩余页面数据。

        BIP 表格底部有分页控件（下一页/上一页/跳转），点击下一页会触发新的 API 请求，
        _on_response 监听器会自动捕获返回的 recordList。
        """
        max_pages = 50  # 安全上限
        for page_num in range(max_pages):
            if len(self._api_response_data) >= self._api_total_count:
                _log(f"已获取全部 {self._api_total_count} 条数据")
                return

            # 找到并点击「下一页」按钮
            clicked = False
            # 策略1: 找分页区域的下一页按钮
            for selector in [
                '.wui-pagination a:has-text("下一页")',
                '.wui-pagination a:has-text(">")',
                'a[class*="next"]',
                'button[class*="next"]',
                '[fieldid*="pagination"] [class*="next"]',
            ]:
                try:
                    btn = frame.locator(selector).first
                    if await btn.is_visible(timeout=config.UI_PROBE_TIMEOUT_MS):
                        await btn.click(force=True)
                        clicked = True
                        break
                except Exception as e:
                    log_error("点击下一页按钮", e)
                    continue

            # 策略2: 用 JS 查找并点击下一页
            if not clicked:
                try:
                    js_clicked = await frame.evaluate("""() => {
                        // 查找分页区域
                        const paginations = document.querySelectorAll('[class*="pagination"], [class*="Pagination"]');
                        for (const pg of paginations) {
                            const next = pg.querySelector('[class*="next"], a:has-text("下一页"), button:has-text("下一页")');
                            if (next && next.offsetWidth > 0) {
                                next.click();
                                return true;
                            }
                        }
                        return false;
                    }""")
                    clicked = js_clicked
                except Exception as e:
                    log_error("JS点击下一页", e)
                    pass

            if not clicked:
                _log("未找到下一页按钮，可能已到最后一页", "WARN")
                return

            # 等待新数据加载
            await asyncio.sleep(config.UI_MODAL_WAIT)
            _log(f"翻页 {page_num+2}: 累计 {len(self._api_response_data)} 条")

    async def _fetch_vouchers_via_api(self, page, book_full: str, period_start: str, period_end: str) -> list:
        """直接调用 BIP 搜索 API 获取指定期间的凭证数据。

        context.route 拦截器在 React 前端不生效，改为用 page.request.post 直接调用 API，
        绕过 UI 搜索限制，设置 pageSize=5000 + rangeperiod=目标期间。
        """
        # BIP 搜索 API URL（从被动监听中获取真实 URL）
        api_url = self._api_url
        if not api_url:
            _log("API URL 未捕获，无法直接调用", "WARN")
            return []
        rangeperiod_value = f"{period_start},{period_end},0"

        # 使用捕获的请求体作为基础，修改 rangeperiod 和 pageSize
        payload = self._api_request_body.copy() if self._api_request_body else {}
        if not payload:
            _log("API 请求体未捕获", "WARN")
            return []

        # 修改 pageSize
        if "page" in payload:
            payload["page"]["pageSize"] = "5000"
            payload["page"]["pageIndex"] = 1

        # 修改 rangeperiod
        commonVOs = payload.get("condition", {}).get("commonVOs", [])
        for vo in commonVOs:
            if vo.get("itemName") == "rangeperiod":
                vo["value1"] = rangeperiod_value
                _log(f"修改 rangeperiod → {rangeperiod_value}", "OK")
                break

        try:
            response = await page.request.post(
                api_url,
                data=json.dumps(payload, ensure_ascii=False),
                headers={"Content-Type": "application/json"},
                timeout=config.DEFAULT_TIMEOUT_MS,
            )
            if response.status != 200:
                _log(f"API 调用失败: HTTP {response.status}", "WARN")
                return []

            body = await response.text()
            data = json.loads(body)
            d = data.get("data", {})
            if isinstance(d, dict):
                rows = d.get("recordList", [])
                total = d.get("recordCount", 0)
                _log(f"API 直接调用: {total} 条记录, 返回 {len(rows)} 行 (period={rangeperiod_value})")
                return rows
        except Exception as e:
            _log(f"API 直接调用异常: {e}", "WARN")
            return []

    async def _search_via_ui(self, frame, page, book_short: str) -> None:
        """通过 UI 操作触发 BIP 搜索（回退方案）。"""
        try:
            # 点击「全部」期间按钮
            all_btn = frame.locator('[fieldid*="rangeperiod_out_all"]').first
            if await all_btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                await all_btn.click(force=True)
                _log("点击「全部」期间按钮", "OK")
                await asyncio.sleep(config.UI_SHORT_WAIT)

            # 清空凭证号搜索框
            billcode_input = frame.locator('[fieldid="bd_voucherlist|billcode"]').first
            if await billcode_input.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                await billcode_input.click(force=True)
                await asyncio.sleep(config.UI_CLICK_WAIT)
                await billcode_input.fill("")
                await asyncio.sleep(config.UI_INPUT_WAIT)
                await billcode_input.press("Enter")
                _log("按Enter触发搜索")

            # 等待 API 响应
            await asyncio.sleep(config.UI_MODAL_WAIT)
        except Exception as e:
            _log(f"UI 搜索异常: {e}", "WARN")

    def _parse_api_response(self, raw_rows: list, book_full: str) -> list[dict]:
        """解析 BIP 搜索 API 返回的原始行数据，提取凭证信息。

        BIP API 返回的每行是一个 dict，字段名包括:
        period(期间), billCode(凭证号), busidate(凭证日期),
        debit_original(借方原币), bodydescription(分录摘要)等
        """
        records = []
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            # BIP API 实际字段名
            rec = {}
            rec["期间"] = str(row.get("period", ""))
            # 凭证号: billCode 可能为空，用 voucherType_sort + "-" + 序号
            billcode = row.get("billCode", "")
            vtype_sort = row.get("voucherType_sort", "")
            if billcode:
                rec["凭证号"] = str(billcode)
            elif vtype_sort:
                # 记账凭证: 记-{序号}
                rec["凭证号"] = f"记-{vtype_sort}"
            else:
                rec["凭证号"] = ""
            # 凭证日期
            busidate = str(row.get("busidate", ""))
            if busidate and " " in busidate:
                busidate = busidate.split(" ")[0]  # 去掉时间部分
            rec["凭证日期"] = busidate
            rec["借方金额"] = str(row.get("debit_original", row.get("debit_org", "")))
            rec["贷方金额"] = str(row.get("credit_original", row.get("credit_org", "")))
            rec["分录摘要"] = str(row.get("bodydescription", row.get("srcsystem", "")))
            rec["账簿"] = str(row.get("accbook", book_full))
            # 至少要有凭证号才算有效记录
            if rec["凭证号"] and rec["凭证号"] != "None":
                records.append(rec)
        return records

    async def _read_table_data_with_scroll(self, frame, page) -> list[dict]:
        """用 Playwright 鼠标滚轮滚动 FixedDataTable，逐段收集行数据。

        FixedDataTable 的虚拟滚动不响应 DOM scrollTop，需要用鼠标滚轮触发。
        """
        all_rows = []
        seen_fingerprints = set()

        # 找到表格中心坐标
        try:
            table_info = await frame.evaluate("""() => {
                const table = document.querySelector('.meta-table, [class*="fixedDataTable"]');
                if (!table) return null;
                const rect = table.getBoundingClientRect();
                return {x: rect.x + rect.width/2, y: rect.y + rect.height/3, width: rect.width, height: rect.height};
            }""")
            if not table_info:
                _log("未找到表格元素", "WARN")
                return []
            _log(f"表格坐标: ({table_info['x']:.0f}, {table_info['y']:.0f}) {table_info['width']:.0f}x{table_info['height']:.0f}")
        except Exception as e:
            _log(f"获取表格坐标失败: {e}", "WARN")
            return []

        # 循环滚动收集行
        max_scroll_rounds = 100
        for round_i in range(max_scroll_rounds):
            # 读取当前可见行
            try:
                rows_data = await frame.evaluate("""() => {
                    const collected = [];
                    const allRowWrappers = document.querySelectorAll('.fixedDataTableRowLayout_rowWrapper');
                    allRowWrappers.forEach(tr => {
                        if (tr.querySelector('.fixedDataTableLayout_header')) return;
                        let cells = tr.querySelectorAll('.public_fixedDataTableCell_cellContent');
                        if (cells.length < 3) {
                            cells = tr.querySelectorAll('.public_fixedDataTableCell_wrap1, div[class*="Cell_wrap"], td');
                        }
                        if (cells.length < 3) return;
                        const texts = [];
                        cells.forEach(c => texts.push((c.innerText || '').trim()));
                        if (texts.length >= 3) collected.push(texts);
                    });
                    return collected;
                }""")
            except Exception as e:
                _log(f"读取行异常(round {round_i}): {e}", "WARN")
                break

            # 去重新增行
            new_count = 0
            for row in rows_data:
                fp = "|".join(str(c) for c in row[:5])  # 前5列做指纹
                if fp and fp not in seen_fingerprints:
                    seen_fingerprints.add(fp)
                    all_rows.append(row)
                    new_count += 1

            if round_i % 10 == 0:
                _log(f"滚动 round {round_i}: 新增 {new_count} 行, 累计 {len(all_rows)}")

            # 如果连续2轮没有新行，说明到底了
            if new_count == 0:
                # 再滚一次确认
                await page.mouse.wheel(0, 500)
                await asyncio.sleep(config.UI_SHORT_WAIT)
                rows_data2 = await frame.evaluate("""() => {
                    const collected = [];
                    const allRowWrappers = document.querySelectorAll('.fixedDataTableRowLayout_rowWrapper');
                    allRowWrappers.forEach(tr => {
                        if (tr.querySelector('.fixedDataTableLayout_header')) return;
                        let cells = tr.querySelectorAll('.public_fixedDataTableCell_cellContent');
                        if (cells.length < 3) {
                            cells = tr.querySelectorAll('.public_fixedDataTableCell_wrap1, div[class*="Cell_wrap"], td');
                        }
                        if (cells.length < 3) return;
                        const texts = [];
                        cells.forEach(c => texts.push((c.innerText || '').trim()));
                        if (texts.length >= 3) collected.push(texts);
                    });
                    return collected;
                }""")
                new_count2 = 0
                for row in rows_data2:
                    fp = "|".join(str(c) for c in row[:5])
                    if fp and fp not in seen_fingerprints:
                        seen_fingerprints.add(fp)
                        all_rows.append(row)
                        new_count2 += 1
                if new_count2 == 0:
                    _log(f"滚动到底，累计 {len(all_rows)} 行", "OK")
                    break

            # 滚动表格（多种方式尝试触发 FixedDataTable 虚拟滚动）
            try:
                await frame.evaluate("""() => {
                    // 策略1: 找 FixedDataTable 内部 scrollContainer 并设置 scrollTop
                    const scrollers = document.querySelectorAll('[class*="scrollHandler"], [class*="ScrollHandler"], [class*="scrollTopContainer"], [class*="rowsContainer"]');
                    for (const sc of scrollers) {
                        if (sc.scrollHeight > sc.clientHeight) {
                            sc.scrollTop += 300;
                            sc.dispatchEvent(new Event('scroll', {bubbles: true}));
                        }
                    }
                    // 策略2: 找所有可能可滚动的元素
                    const fdt = document.querySelector('[class*="fixedDataTable"]');
                    if (fdt) {
                        const all = fdt.querySelectorAll('*');
                        for (const el of all) {
                            if (el.scrollHeight > el.clientHeight + 10 && el.clientHeight > 50) {
                                el.scrollTop += 300;
                                el.dispatchEvent(new Event('scroll', {bubbles: true}));
                                break;
                            }
                        }
                    }
                }""")
                await asyncio.sleep(config.UI_RENDER_WAIT)
            except Exception as e:
                log_error("表格滚动", e)
                # 回退: 鼠标滚轮
                try:
                    await page.mouse.move(table_info['x'], table_info['y'])
                    await page.mouse.wheel(0, 500)
                    await asyncio.sleep(config.UI_RENDER_WAIT)
                except Exception as e:
                    log_error("鼠标滚轮回退滚动", e)
                    pass

        _log(f"JS 读取到 {len(all_rows)} 行原始数据（含滚动）")

        # 解析行数据（复用 _read_table_data 的解析逻辑）
        return self._parse_rows_to_records(all_rows)

    def _parse_rows_to_records(self, all_rows: list) -> list[dict]:
        """将原始行数据解析为凭证记录列表。

        BIP 表格: 每个凭证有多行分录，凭证号只在第一行显示。
        列顺序: 空, 序号, 账簿, 附件个数, 期间, 凭证日期, 凭证号, 分录摘要, 科目编码, 空, 科目名称, 空
        """
        records = []
        current_voucher = None

        for row in all_rows:
            if not row or len(row) < 3:
                continue
            # 跳过表头行
            row_text = " ".join(str(c) for c in row)
            if "凭证号" in row_text or "会计期间" in row_text:
                continue

            # 列索引（基于样本数据）
            period = str(row[4]).strip() if len(row) > 4 else ""
            voucher_date = str(row[5]).strip() if len(row) > 5 else ""
            voucher_no = str(row[6]).strip() if len(row) > 6 else ""
            summary = str(row[7]).strip() if len(row) > 7 else ""

            # 只有遇到新的凭证号（记-X）才创建新凭证
            if voucher_no and voucher_no.startswith("记-"):
                if current_voucher:
                    records.append(current_voucher)
                current_voucher = {
                    "期间": period,
                    "凭证号": voucher_no,
                    "凭证日期": voucher_date,
                    "借方金额": "",
                    "贷方金额": "",
                    "分录摘要": summary,
                    "凭证摘要": summary,
                    "账簿": "",
                }
            else:
                if current_voucher and summary:
                    if not current_voucher["分录摘要"]:
                        current_voucher["分录摘要"] = summary
                    if not current_voucher["凭证摘要"]:
                        current_voucher["凭证摘要"] = summary

        if current_voucher:
            records.append(current_voucher)

        _log(f"解析出 {len(records)} 条有效记录")
        return records

    def _write_excel(self, data: dict[str, list[dict]]) -> Path | None:
        """将数据写入 Excel 文件。

        Args:
            data: {账簿全名: [记录列表]}

        Returns:
            Excel 文件路径
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = DOWNLOAD_DIR / f"凭证列表_{timestamp}.xlsx"

        wb = Workbook()

        # 如果只有一个 sheet，使用默认 sheet
        first_sheet = True
        for book_full, records in data.items():
            if first_sheet:
                ws = wb.active
                ws.title = book_full[:31]  # Excel sheet 名最长 31 字符
                first_sheet = False
            else:
                ws = wb.create_sheet(title=book_full[:31])

            # BIP 导出格式兼容：read_bip_export() 用 header=1（第2行作为列名）
            # 所以第1行写标题，第2行写列名，数据从第3行开始
            ws.cell(row=1, column=1, value=f"{book_full} 凭证列表")

            # 写列名（第2行）
            headers = ["期间", "凭证号", "凭证日期", "借方金额", "贷方金额", "分录摘要", "凭证摘要"]
            for col, h in enumerate(headers, 1):
                ws.cell(row=2, column=col, value=h)
            ws.cell(row=2, column=8, value="账簿")  # 额外列

            # 写数据（从第3行开始）
            for row_idx, rec in enumerate(records, 3):
                ws.cell(row=row_idx, column=1, value=rec.get("期间", ""))
                ws.cell(row=row_idx, column=2, value=rec.get("凭证号", ""))
                ws.cell(row=row_idx, column=3, value=rec.get("凭证日期", ""))
                ws.cell(row=row_idx, column=4, value=rec.get("借方金额", ""))
                ws.cell(row=row_idx, column=5, value=rec.get("贷方金额", ""))
                ws.cell(row=row_idx, column=6, value=rec.get("分录摘要", ""))
                ws.cell(row=row_idx, column=7, value=rec.get("凭证摘要", ""))
                ws.cell(row=row_idx, column=8, value=book_full)

            _log(f"Sheet '{book_full[:31]}': {len(records)} 行")

        wb.save(str(output_path))
        wb.close()

        _log(f"Excel 已保存: {output_path}", "OK")
        return output_path


async def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="BIP 凭证列表自动导出")
    parser.add_argument("--headless", action="store_true", help="无头模式")
    args = parser.parse_args()

    exporter = BIPVoucherExporter(headless=args.headless)
    result = await exporter.export_voucher_list()

    if result:
        print(f"\n{'=' * 70}")
        print("  BIP 凭证列表导出完成")
        print(f"  文件: {result}")
        print(f"{'=' * 70}")
    else:
        print(f"\n{'=' * 70}")
        log_error("BIP凭证导出", "导出失败")
        print(f"{'=' * 70}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
