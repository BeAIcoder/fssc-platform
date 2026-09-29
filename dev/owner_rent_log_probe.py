# -*- coding: utf-8 -*-
"""验证两件事（一次性探针）：
1. 审批日志为空表头是否是「打印时日志 AJAX 未渲染完」——对同一单据分别用
   「即时打印」与「等待日志行渲染后再打印」各出一份，对比审批动作条数；
2. 详情页附件（合同/发票）requests 直下是否可用（主流程同款链路）。

用法：dev/run_owner_rent_log_probe.bat
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from browser_manager import BrowserManager
from auth import AuthManager
from navigator import Navigator
from batch_export_v5 import BatchExporterV5

import config
from logger import log_console, log_error
from utils.ledger_utils import resolve_under

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(str(config.OUTPUT_DIR), "owner_rent_dev", "log_probe")
os.makedirs(OUT, exist_ok=True)

DOC_NO = "90000AP0623072100005"  # 当前审批日志为空的单据


def count_actions(pdf_path: str) -> int:
    import fitz
    doc = fitz.open(pdf_path)
    text = "".join(doc[i].get_text() for i in range(doc.page_count))
    doc.close()
    return text.count("批准") + text.count("已通过") + text.count("提交")


async def main() -> None:
    bm = BrowserManager(headless=True)
    await bm.start()
    try:
        auth = AuthManager(bm)
        if not await auth.login():
            log_error("探针", "登录失败")
            return
        nav = Navigator(bm)
        if not await nav.navigate_to_target():
            log_error("探针", "导航失败")
            return

        exporter = BatchExporterV5(bm)
        # open_detail 从当前列表页 getData 定位单据，必须先按来源+日期筛选出列表
        from owner_rent_ledger import OwnerRentLedger
        ledger = OwnerRentLedger(bm, date_start="2018-01-01", date_end="")
        if not await ledger._apply_source_filter("合同付款单"):
            log_error("探针", "筛选失败")
            return
        log_console("已按合同付款单筛选（2018 起）", "探针")

        detail = await exporter.open_detail(DOC_NO)
        if not detail:
            log_error("探针", f"{DOC_NO} 打开详情失败")
            return
        frame = detail["detail_frame"]
        url = detail["detail_url"]
        log_console(f"详情URL: {url[:90]}", "探针")

        # 1a. 即时打印（现网同款）
        p_fast = str(resolve_under(OUT, f"{DOC_NO}_fast.pdf"))
        await exporter.print_approval_history(url, DOC_NO, p_fast)
        log_console(f"即时打印审批动作条数: {count_actions(p_fast)}", "探针")

        # 1b. 等待日志行渲染后再打印
        page = await bm.get_page()
        print_url = (f"{config.FSSC_BASE_URL}/page/common/common_print_approval_history"
                     f"?src={url}&documentNum={DOC_NO}")
        from urllib.parse import quote
        print_url = (f"{config.FSSC_BASE_URL}/page/common/common_print_approval_history"
                     f"?src={quote(url)}&documentNum={DOC_NO}")
        p_wait = str(resolve_under(OUT, f"{DOC_NO}_wait.pdf"))
        print_page = await page.context.new_page()
        try:
            await print_page.goto(print_url, wait_until="domcontentloaded",
                                  timeout=config.DEFAULT_TIMEOUT_MS)
            rows = -1
            for i in range(20):
                try:
                    rows = await print_page.evaluate("""() => {
                        const tables = Array.from(document.querySelectorAll('table'));
                        for (const t of tables) {
                            const txt = t.innerText || '';
                            if (txt.includes('审批人') && txt.includes('审批结果')) {
                                return t.querySelectorAll('tbody tr').length;
                            }
                        }
                        return -1;
                    }""")
                except Exception as e:
                    log_error("日志行探测", e)
                if rows > 0:
                    break
                await asyncio.sleep(1)
            log_console(f"等待后日志表行数: {rows}（轮询 {i + 1} 次）", "探针")
            await asyncio.sleep(config.UI_RENDER_WAIT)
            await print_page.pdf(path=p_wait, format="A4", print_background=True)
        finally:
            await print_page.close()
        log_console(f"等待打印审批动作条数: {count_actions(p_wait)}", "探针")

        # 2. 附件下载（主流程同款：requests 直下）
        atts = await exporter.extract_attachments(frame, DOC_NO)
        log_console(f"附件链接数: {len(atts)}", "探针")
        for a in atts:
            log_console(f"  - {a['name'][:60]}", "探针")
        rec_dir = resolve_under(OUT, DOC_NO)
        rec_dir.mkdir(parents=True, exist_ok=True)
        paths = exporter.download_attachments(atts, str(rec_dir), url)
        ok, bad = 0, 0
        for p in paths:
            size = os.path.getsize(p) if os.path.exists(p) else 0
            head = b""
            if os.path.exists(p):
                with open(p, "rb") as f:
                    head = f.read(5)
            is_pdf = head.startswith(b"%PDF")
            is_img = head[:2] in (b"\xff\xd8", b"\x89PNG")
            if (p.lower().endswith(".pdf") and is_pdf) or is_img or size > 1024:
                ok += 1
            else:
                bad += 1
                log_error("附件可疑", f"{os.path.basename(p)} size={size} head={head!r}")
        log_console(f"附件下载: 有效 {ok} / 可疑 {bad}", "探针")
    finally:
        await bm.close()


if __name__ == "__main__":
    asyncio.run(main())
