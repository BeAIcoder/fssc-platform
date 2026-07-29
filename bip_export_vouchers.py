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
import os
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import Workbook

# 复用 BIPPrinter 的登录/导航/查询能力
from bip_print_final import BIPPrinter
from bip_printer.utils import log as _log

import config

DOWNLOAD_DIR = config.DOWNLOAD_DIR
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

# 账簿映射（与 bip_match_v2.py 一致）
BOOKS = [
    ("金湾广场项目", "金湾"),
    ("茶溪商业街项目", "茶溪"),
    ("示例商业管理有限公司", "示例"),
    ("园洲商务中心项目", "园洲"),
]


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

            # 注册 API 拦截器，拦截搜索请求注入 rangeperiod
            await self._setup_rangeperiod_interceptor(period_start, period_end)

            # 6. 逐个账簿导出
            for idx, (book_full, book_short) in enumerate(BOOKS):
                _log(f"\n{'─' * 50}")
                _log(f"开始导出账簿: {book_short} ({book_full})")

                # 非首次切换时，先关闭可能残留的弹窗（ESC + 关闭按钮）
                if idx > 0:
                    _log("关闭可能残留的弹窗...")
                    try:
                        await frame.evaluate("""() => {
                            // 按 ESC 关闭弹窗
                            document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', keyCode: 27, bubbles: true}));
                            // 点击所有可见的"关闭"按钮
                            document.querySelectorAll('[class*="close"], [class*="Close"], button:has-text("关闭"), button:has-text("取消")').forEach(el => {
                                if (el.offsetWidth > 0) el.click();
                            });
                            // 移除可能残留的 modal
                            document.querySelectorAll('.wui-modal-open, .mdf-modal, .wui-modal, [class*="modal-open"]').forEach(el => {
                                el.remove();
                            });
                        }""")
                        await asyncio.sleep(2)
                    except Exception:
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

                await asyncio.sleep(3)

                # 重新获取 frame（账簿切换可能导致 frame 失效）
                frame, page = await self.get_voucher_frame()
                if not frame:
                    _log("frame 丢失，跳过", "WARN")
                    results[book_full] = []
                    continue

                # 设置每页 5000 行
                await self._set_page_size_5000(frame)
                await asyncio.sleep(2)

                # 清空凭证号搜索框 → 查询全部
                try:
                    billcode_input = frame.locator(
                        '[fieldid="bd_voucherlist|billcode"]'
                    ).first
                    if await billcode_input.is_visible(timeout=2000):
                        await billcode_input.fill("")
                        _log("清空凭证号搜索框")
                except Exception:
                    pass

                # 点击搜索按钮触发查询
                try:
                    search_btn = frame.locator('button:has-text("搜索"), button:has-text("查询")').first
                    if await search_btn.is_visible(timeout=2000):
                        await search_btn.click()
                        _log("点击搜索按钮")
                    else:
                        await billcode_input.press("Enter")
                        _log("触发搜索 (Enter)")
                    # 等待表格渲染（增加到8秒 + 轮询）
                    await asyncio.sleep(3)
                    for _ in range(10):
                        row_count = await frame.evaluate("""() => {
                            const rows = document.querySelectorAll('.fixedDataTableRowLayout_rowWrapper, tbody tr');
                            return rows.length;
                        }""")
                        if row_count > 0:
                            _log(f"表格已渲染 ({row_count} 行)")
                            break
                        await asyncio.sleep(1)
                    await asyncio.sleep(2)
                except Exception:
                    try:
                        await billcode_input.press("Enter")
                        _log("触发搜索 (Enter fallback)")
                        await asyncio.sleep(8)
                    except Exception:
                        _log("搜索触发失败", "WARN")

                # 读取表格数据
                rows = await self._read_table_data(frame)
                _log(f"读取到 {len(rows)} 行数据")
                results[book_full] = rows

            # 7. 写入 Excel
            return self._write_excel(results)

        except Exception as e:
            _log(f"导出异常: {e}", "ERROR")
            return None
        finally:
            await self.teardown()

    async def _setup_rangeperiod_interceptor(self, period_start: str, period_end: str) -> None:
        """注册 BIP 搜索 API 拦截器，注入精确的 rangeperiod。

        BIP 搜索 API (mdf-node/uniform/bill/list) 的 POST body 中
        rangeperiod 格式为 "起始期,结束期,0"，如 "2026-01,2026-06,0"。
        """
        import json as _json
        rangeperiod_value = f"{period_start},{period_end},0"
        self._export_rangeperiod = rangeperiod_value
        _log(f"API 拦截器 rangeperiod: {rangeperiod_value}")

        if not self.context:
            _log("context 不可用，无法注册拦截器", "WARN")
            return

        async def _intercept_search(route):
            """拦截 BIP 搜索 API，修改 rangeperiod"""
            try:
                post_data = route.request.post_data
                if post_data and "rangeperiod" in post_data:
                    try:
                        data = _json.loads(post_data)
                        commonVOs = data.get("condition", {}).get("commonVOs", [])
                        for vo in commonVOs:
                            if vo.get("itemName") == "rangeperiod":
                                old_val = vo.get("value1", "")
                                vo["value1"] = rangeperiod_value
                                _log(f"拦截搜索API: rangeperiod {old_val} → {rangeperiod_value}", "OK")
                                break
                        modified_data = _json.dumps(data, ensure_ascii=False)
                        await route.continue_(post_data=modified_data)
                        return
                    except _json.JSONDecodeError:
                        pass
                await route.continue_()
            except Exception as e:
                _log(f"搜索API拦截异常: {e}", "WARN")
                try:
                    await route.continue_()
                except Exception:
                    pass

        try:
            await self.context.route("**/mdf-node/uniform/bill/list**", _intercept_search)
            _log("API 期间拦截器已注册", "OK")
        except Exception as e:
            _log(f"注册拦截器失败: {e}", "WARN")

    async def _read_table_data(self, frame) -> list[dict]:
        """用 JavaScript 读取 BIP 表格数据（支持虚拟滚动）。

        BIP 使用 FixedDataTable 虚拟滚动，只渲染可见行。
        策略：循环滚动表格容器，每段收集行数据，去重合并。
        提取列: 期间、凭证号、凭证日期、借方金额、贷方金额、分录摘要、凭证摘要
        """
        try:
            # 先收集所有行数据（通过滚动）
            all_rows = await frame.evaluate("""async () => {
                const collected = new Map(); // 用文本指纹去重
                const scrollContainer = document.querySelector(
                    '.public_scrollHandler, .scrollHandler, [class*="scrollHandler"], ' +
                    '[class*="scrollable"], [class*="scroll-container"], ' +
                    '.fixedDataTableLayout_rowsContainer, .public_fixedDataTable_scrollHandler'
                ) || document.querySelector('[class*="fixedDataTable"]');

                if (!scrollContainer) {
                    // 回退: 直接读当前可见行
                    const rows = [];
                    const fixedRows = document.querySelectorAll(
                        '.fixedDataTableRowLayout_rowWrapper, tbody tr, [class*="RowLayout_row"]'
                    );
                    fixedRows.forEach(tr => {
                        const cells = tr.querySelectorAll(
                            '.public_fixedDataTableCell_wrap1, div[class*="Cell_wrap"], td'
                        );
                        if (cells.length < 3) return;
                        const texts = [];
                        cells.forEach(c => texts.push((c.innerText || '').trim()));
                        if (!texts.every(t => !t)) rows.push(texts);
                    });
                    return rows;
                }

                // 滚动读取
                const maxScrolls = 50;
                for (let i = 0; i < maxScrolls; i++) {
                    const fixedRows = scrollContainer.querySelectorAll(
                        '.fixedDataTableRowLayout_rowWrapper, tbody tr, [class*="RowLayout_row"]'
                    );
                    fixedRows.forEach(tr => {
                        const cells = tr.querySelectorAll(
                            '.public_fixedDataTableCell_wrap1, div[class*="Cell_wrap"], td'
                        );
                        if (cells.length < 3) return;
                        const texts = [];
                        cells.forEach(c => texts.push((c.innerText || '').trim()));
                        if (texts.every(t => !t)) return;
                        // 用前3个单元格文本做指纹去重
                        const fp = texts.slice(0, 3).join('|');
                        if (!collected.has(fp)) {
                            collected.set(fp, texts);
                        }
                    });

                    // 滚动
                    const oldTop = scrollContainer.scrollTop;
                    scrollContainer.scrollTop += 500;
                    await new Promise(r => setTimeout(r, 300));
                    if (scrollContainer.scrollTop === oldTop) break; // 到底了
                }

                return Array.from(collected.values());
            }""")

            if not all_rows:
                _log("JS 未读取到表格行数据", "WARN")
                return []

            _log(f"JS 读取到 {len(all_rows)} 行原始数据")

            # 表头行（通常是第一行或前几行中包含"凭证号"的行）
            header_idx = -1
            for i, row in enumerate(all_rows[:5]):
                row_text = " ".join(row)
                if "凭证号" in row_text or "期间" in row_text:
                    header_idx = i
                    break

            if header_idx >= 0:
                headers = all_rows[header_idx]
                data_rows = all_rows[header_idx + 1:]
            else:
                # 如果没找到表头，使用固定列顺序
                _log("未找到表头行，使用固定列顺序", "WARN")
                return self._parse_fixed_columns(all_rows)

            # 列索引映射 — 使用宽松匹配（BIP 表头可能合并多列文字）
            col_map = {}
            for i, h in enumerate(headers):
                h_clean = h.strip()
                if not h_clean:
                    continue
                # 期间
                if "期间" in h_clean and "期间" not in col_map:
                    col_map["期间"] = i
                # 凭证号
                elif "凭证号" in h_clean and "凭证号" not in col_map:
                    col_map["凭证号"] = i
                # 凭证日期（BIP 可能叫"制单日期"）
                elif ("日期" in h_clean or "制单" in h_clean) and "凭证日期" not in col_map:
                    col_map["凭证日期"] = i
                # 借方金额（BIP 可能叫"借方原币"）
                elif ("借方" in h_clean) and "借方金额" not in col_map:
                    col_map["借方金额"] = i
                # 贷方金额（BIP 可能叫"贷方原币"）
                elif ("贷方" in h_clean) and "贷方金额" not in col_map:
                    col_map["贷方金额"] = i
                # 分录摘要
                elif "分录摘要" in h_clean and "分录摘要" not in col_map:
                    col_map["分录摘要"] = i
                # 凭证摘要（可能叫"摘要"，排除已匹配的分录摘要）
                elif "摘要" in h_clean and "分录摘要" not in h_clean and "凭证摘要" not in col_map:
                    col_map["凭证摘要"] = i
                    col_map["贷方金额"] = i
                elif "分录摘要" in h_clean and "分录摘要" not in col_map:
                    col_map["分录摘要"] = i
                elif "凭证摘要" in h_clean and "凭证摘要" not in col_map:
                    col_map["凭证摘要"] = i

            _log(f"列映射: {col_map}")

            # 构建记录列表
            records = []
            for row in data_rows:
                if not row or all(not c.strip() for c in row if c):
                    continue
                rec = {}
                for field, idx in col_map.items():
                    rec[field] = row[idx] if idx < len(row) else ""

                # 跳过表头行（凭证号值就是"凭证号"本身）
                voucher_no = rec.get("凭证号", "").strip()
                if not voucher_no or voucher_no == "凭证号":
                    continue

                # 如果借方金额缺失，尝试从相邻列推断
                if "借方金额" not in col_map:
                    rec["借方金额"] = ""
                if "凭证摘要" not in col_map:
                    rec["凭证摘要"] = rec.get("分录摘要", "")

                records.append(rec)

            return records

        except Exception as e:
            _log(f"读取表格数据异常: {e}", "ERROR")
            return []

    def _parse_fixed_columns(self, data: list[list[str]]) -> list[dict]:
        """当表头无法识别时，用固定列顺序解析。

        BIP 凭证列表默认列顺序:
        期间 | 凭证号 | 凭证日期 | 借方金额 | 贷方金额 | 分录摘要 | 凭证摘要
        """
        fields = ["期间", "凭证号", "凭证日期", "借方金额", "贷方金额", "分录摘要", "凭证摘要"]
        records = []
        for row in data:
            if not row or len(row) < 3:
                continue
            rec = {}
            for i, field in enumerate(fields):
                rec[field] = row[i] if i < len(row) else ""
            if rec.get("凭证号", "").strip():
                records.append(rec)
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


async def main():
    import argparse

    parser = argparse.ArgumentParser(description="BIP 凭证列表自动导出")
    parser.add_argument("--headless", action="store_true", help="无头模式")
    args = parser.parse_args()

    exporter = BIPVoucherExporter(headless=args.headless)
    result = await exporter.export_voucher_list()

    if result:
        print(f"\n{'=' * 70}")
        print(f"  BIP 凭证列表导出完成")
        print(f"  文件: {result}")
        print(f"{'=' * 70}")
    else:
        print(f"\n{'=' * 70}")
        print(f"  ❌ 导出失败")
        print(f"{'=' * 70}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
