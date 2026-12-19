# -*- coding: utf-8 -*-
"""审批流程补全探针（一次性）：

打印页审批日志来自 POST /workFlow/getCommentsById {'documentNum': ...}。
对日志为空的单据，查明审批数据的其他来源：
1. 直接调 getCommentsById，看原始返回；
2. 详情页点「审批历史」按钮，dump 弹出层内容（layer/iframe 文本）；
3. 详情页「关联流程」（合同类付款审批-共享）行——点流程标题看是否带审批记录。

输出：dev/owner_rent/log_probe/api_*.txt / history_click.txt / related_flow.txt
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
from batch_export_v5 import BatchExporterV5

import config
from logger import log_console, log_error
from owner_rent_ledger import OwnerRentLedger
from utils.ledger_utils import resolve_under

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(str(config.OUTPUT_DIR), "owner_rent_dev", "log_probe")
os.makedirs(OUT, exist_ok=True)

DOC_NO = "90000AP0623072100005"


def w(name: str, text: str) -> None:
    with Path(resolve_under(OUT, name)).open("w", encoding="utf-8") as f:
        f.write(text)


async def main() -> None:
    bm = BrowserManager(headless=True)
    await bm.start()
    try:
        auth = AuthManager(bm)
        if not await auth.login():
            log_error("补全探针", "登录失败")
            return
        nav = Navigator(bm)
        if not await nav.navigate_to_target():
            log_error("补全探针", "导航失败")
            return

        # 1. 直接调 getCommentsById
        page = await bm.get_page()
        resp = await page.request.post(
            f"{config.FSSC_BASE_URL}/workFlow/getCommentsById",
            data=json.dumps({"documentNum": DOC_NO}),
            headers={"Content-Type": "application/json;charset=UTF-8"},
        )
        body = await resp.text()
        w("api_comments.txt", body)
        log_console(f"getCommentsById 返回 {len(body)} 字符", "补全探针")

        exporter = BatchExporterV5(bm)
        ledger = OwnerRentLedger(bm, date_start="2018-01-01", date_end="")
        if not await ledger._apply_source_filter("合同付款单"):
            log_error("补全探针", "筛选失败")
            return
        detail = await exporter.open_detail(DOC_NO)
        if not detail:
            log_error("补全探针", "打开详情失败")
            return
        frame = detail["detail_frame"]

        # 2. 点「审批历史」按钮
        try:
            clicked = await frame.evaluate("""() => {
                const els = Array.from(document.querySelectorAll('a, button, span, div'));
                const btn = els.find(e => (e.innerText || '').trim() === '审批历史');
                if (btn) { btn.click(); return true; }
                return false;
            }""")
            log_console(f"审批历史按钮点击: {clicked}", "补全探针")
            await asyncio.sleep(3)
            # 抓页面新增的 iframe / layer 文本
            texts = await page.evaluate("""() => {
                const out = [];
                document.querySelectorAll('iframe').forEach(f => {
                    try {
                        const d = f.contentDocument;
                        if (d && d.body && (d.body.innerText || '').trim().length > 20) {
                            out.push('IFRAME ' + f.src.slice(0, 120) + '\\n' + d.body.innerText.slice(0, 4000));
                        }
                    } catch (e) {}
                });
                document.querySelectorAll('.layui-layer, .modal, .jeasyui-window').forEach(l => {
                    const t = (l.innerText || '').trim();
                    if (t.length > 20) out.push('LAYER\\n' + t.slice(0, 4000));
                });
                return out;
            }""")
            w("history_click.txt", "\n\n=====\n\n".join(texts) if texts else "(无内容)")
            log_console(f"审批历史弹出内容块: {len(texts)}", "补全探针")
        except Exception as e:
            log_error("审批历史点击", e)

        # 3. 关联流程区域 dump
        related_text = await frame.evaluate("""() => {
            const body = document.body.innerText || '';
            const i = body.indexOf('关联流程');
            return i >= 0 ? body.slice(i, i + 1500) : '(未见关联流程)';
        }""")
        w("related_flow.txt", related_text)
        log_console("关联流程区域已 dump", "补全探针")
    finally:
        await bm.close()


if __name__ == "__main__":
    asyncio.run(main())
