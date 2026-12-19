# -*- coding: utf-8 -*-
"""探测 bootstrapTable getData 原始行字段名（为台账工具提速用）。

付款池会计表格每行 35 列，DataExtractor 逐格 inner_text 读取（1085 行约 20-30
分钟）。若 getData 原始 JSON 已包含全部业务字段，可按字段名直接映射，秒级完成。
本脚本登录后查询一个小日期范围，打印第一行的全部键值与示例值。

输出：dev/owner_rent/raw_fields.txt
"""

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from browser_manager import BrowserManager
from auth import AuthManager
from navigator import Navigator
from filter import DataFilter

import config
from logger import log_console, log_error
from utils.ledger_utils import resolve_under

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(str(config.OUTPUT_DIR), "owner_rent_dev")
os.makedirs(OUT, exist_ok=True)


async def main() -> None:
    bm = BrowserManager(headless=True)
    await bm.start()
    try:
        auth = AuthManager(bm)
        if not await auth.login():
            log_error("字段探测", "登录失败")
            return
        nav = Navigator(bm)
        if not await nav.navigate_to_target():
            log_error("字段探测", "导航失败")
            return
        df = DataFilter(bm)
        await df.reset_filter()
        await asyncio.sleep(config.UI_SHORT_WAIT)
        if not await df.set_date_range("2026-01-01", "2026-09-30"):
            log_error("字段探测", "日期设置失败")
            return
        if not await df.set_business_source("合同付款单"):
            log_error("字段探测", "业务来源设置失败")
            return
        if not await df.apply_filter():
            log_error("字段探测", "查询失败")
            return

        from playwright.async_api import Page
        page = await bm.get_page()
        frame = None
        for _ in range(20):
            frame = page.frame(url=lambda url: url and "fin_index" in url)
            if frame:
                break
            await asyncio.sleep(config.UI_RENDER_WAIT)
        if not frame:
            log_error("字段探测", "未找到 iframe")
            return
        raw = await frame.evaluate("""() => {
            const table = $('#payment_table');
            if (table.length && typeof table.bootstrapTable === 'function') {
                return table.bootstrapTable('getData') || [];
            }
            return [];
        }""")
        log_console(f"原始行数: {len(raw)}", "字段探测")
        lines: list[str] = []
        if raw:
            first = raw[0]
            lines.append(f"字段数: {len(first)}")
            lines.append(json.dumps(first, ensure_ascii=False, indent=2, default=str))
            # 关键字段候选探测
            for probe_key in ["paymentObjectName", "objectName", "payee", "payObjectName",
                              "actualPaymentDate", "status", "amount", "applyAmount",
                              "sourceDocumentNum", "businessSource", "sourceDocumentType",
                              "sourceDocumentId", "paymentNo", "companyCode"]:
                hit = [k for k in first.keys() if probe_key.lower() in k.lower()]
                if hit:
                    lines.append(f"{probe_key} -> {hit} = {[first[k] for k in hit]}")
        else:
            lines.append("getData 为空")
        with Path(resolve_under(OUT, "raw_fields.txt")).open("w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        log_console(f"已写出 raw_fields.txt（{len(lines)} 行）", "字段探测")
    finally:
        await bm.close()


if __name__ == "__main__":
    asyncio.run(main())
