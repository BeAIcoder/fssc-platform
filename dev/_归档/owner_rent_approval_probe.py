# -*- coding: utf-8 -*-
"""深挖「审批流程」去向（一次性探针）：

已知 common_print_approval_history 打印页的审批日志表对部分老单据为 0 行
（非时序问题，等 20s 仍空）。本探针对同一单据：
1. dump 详情页全文（contract_peyment_detail iframe innerText）→ 看详情页
   本身是否含审批流程/审批记录；
2. dump 打印页 HTML → 看审批日志区是空表格还是 JS 未加载/接口失败；
3. dump 打印页全部网络请求 URL → 找审批日志数据接口。

输出：dev/owner_rent/log_probe/*.txt
"""

import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from browser_manager import BrowserManager
from auth import AuthManager
from navigator import Navigator
from batch_export_v5 import BatchExporterV5

import config
from logger import log_console, log_error
from owner_rent_ledger import OwnerRentLedger
from utils.ledger_utils import resolve_under

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(str(config.OUTPUT_DIR), "owner_rent_dev", "log_probe")
os.makedirs(OUT, exist_ok=True)

DOC_NO = "90000AP0623072100005"


async def main() -> None:
    bm = BrowserManager(headless=True)
    await bm.start()
    try:
        auth = AuthManager(bm)
        if not await auth.login():
            log_error("深挖", "登录失败")
            return
        nav = Navigator(bm)
        if not await nav.navigate_to_target():
            log_error("深挖", "导航失败")
            return

        exporter = BatchExporterV5(bm)
        ledger = OwnerRentLedger(bm, date_start="2018-01-01", date_end="")
        if not await ledger._apply_source_filter("合同付款单"):
            log_error("深挖", "筛选失败")
            return
        detail = await exporter.open_detail(DOC_NO)
        if not detail:
            log_error("深挖", "打开详情失败")
            return
        frame = detail["detail_frame"]
        url = detail["detail_url"]

        # 1. 详情页全文
        detail_text = await frame.evaluate("() => document.body.innerText")
        with Path(resolve_under(OUT, "detail_full.txt")).open("w", encoding="utf-8") as f:
            f.write(f"URL: {url}\n\n{detail_text}")
        # 审批相关行
        lines = [l.strip() for l in detail_text.splitlines()
                 if any(k in l for k in ("审批", "流程", "批准", "已通过", "提交"))]
        with Path(resolve_under(OUT, "detail_approval_lines.txt")).open("w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        log_console(f"详情页审批相关行数: {len(lines)}", "深挖")

        # 2+3. 打印页 HTML 与网络请求
        page = await bm.get_page()
        print_url = (f"{config.FSSC_BASE_URL}/page/common/common_print_approval_history"
                     f"?src={quote(url)}&documentNum={DOC_NO}")
        print_page = await page.context.new_page()
        requests_seen: list[str] = []
        print_page.on("request", lambda r: requests_seen.append(r.url))
        try:
            await print_page.goto(print_url, wait_until="domcontentloaded",
                                  timeout=config.DEFAULT_TIMEOUT_MS)
            await asyncio.sleep(8)
            html = await print_page.content()
            with Path(resolve_under(OUT, "print_page.html")).open("w", encoding="utf-8") as f:
                f.write(html)
            # 打印页文本里审批日志区
            ptext = await print_page.evaluate("() => document.body.innerText")
            with Path(resolve_under(OUT, "print_page_text.txt")).open("w", encoding="utf-8") as f:
                f.write(ptext)
            log_console(f"打印页HTML {len(html)} 字符", "深挖")
        finally:
            await print_page.close()
        with Path(resolve_under(OUT, "print_requests.txt")).open("w", encoding="utf-8") as f:
            f.write("\n".join(requests_seen))
        log_console(f"打印页请求数: {len(requests_seen)}", "深挖")
    finally:
        await bm.close()


if __name__ == "__main__":
    asyncio.run(main())
