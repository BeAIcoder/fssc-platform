# -*- coding: utf-8 -*-
"""审批时间来源探针 - dev/probe_approval_time.py
============================================

实测「补录单审批完成时间」的可行来源：打开一条补录单详情后，把
①详情页全部含时间戳的文本片段、②SQL 探测 getCommentsById 的各种
POST 形态返回、③列表行原始 JSON 的关键字段，落盘到
``output/input_vat_ledger_dev/approval_probe.json``。

用法：dev/run_probe_approval_time.bat [单据号]
"""

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from auth import AuthManager  # noqa: E402
from batch_export_v5 import BatchExporterV5  # noqa: E402
from browser_manager import BrowserManager  # noqa: E402
from invoice_supplement import (  # noqa: E402
    InvoiceSupplementDownloader, row_to_record)
from navigator import Navigator  # noqa: E402

OUT = ROOT / "output" / "input_vat_ledger_dev" / "approval_probe.json"
TS = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}"


async def main(doc_no: str) -> None:
    config.ensure_directories()
    bm = BrowserManager(headless=False)
    await bm.start()
    payload: dict = {}
    try:
        auth = AuthManager(bm)
        await auth.login()
        nav = Navigator(bm)
        await nav.navigate_to_target()

        supp = InvoiceSupplementDownloader(bm, output_dir=config.OUTPUT_DIR)
        qframe = await supp.open_query_page()
        await supp.filter_approved(qframe)
        rows = await supp.collect_rows(qframe)
        target = None
        for row in rows:
            if str(row.get("documentNum")) == doc_no:
                target = row
                break
        if target is None and rows:
            target = rows[0]
        payload["list_row_keys"] = sorted(target.keys()) if target else []
        payload["list_row"] = {k: str(v)[:80] for k, v in (target or {}).items()
                               if str(v).strip() not in ("", "None")}
        rec = row_to_record(target)
        payload["record"] = {k: str(v)[:60] for k, v in (rec or {}).items()}
        detail = await supp.open_detail(qframe, rec)
        if detail is None:
            payload["detail"] = "open failed"
        else:
            # 1) 页面内所有时间戳 + 所在行
            payload["dom_stamps"] = await detail.evaluate("""() => {
                const out = [];
                const re = /\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2}/;
                document.querySelectorAll('*').forEach(el => {
                    if (el.children.length) return;
                    const t = (el.innerText || el.textContent || '').trim();
                    if (re.test(t) && t.length < 60) out.push(t);
                });
                return out;
            }""")
            # 2) 审批日志表结构
            payload["tables_brief"] = await detail.evaluate("""() => {
                const out = [];
                document.querySelectorAll('table').forEach((t, i) => {
                    const txt = (t.innerText || '');
                    out.push({idx: i, has_approver: txt.includes('审批人'),
                              rows: t.querySelectorAll('tbody tr').length,
                              head: txt.slice(0, 120)});
                });
                return out;
            }""")
            # 3) 详情页 URL（供打印/接口参考）
            payload["detail_url"] = detail.url
            # 4) 页面内 fetch getCommentsById 多形态
            fetches = {}
            for name, body in (
                    ("documentNum", f"documentNum={doc_no}"),
                    ("documentNum-json",
                     json.dumps({"documentNum": doc_no}))):
                try:
                    text = await detail.evaluate("""async ([b]) => {
                        try {
                            const r = await fetch('/workFlow/getCommentsById', {
                                method: 'POST',
                                headers: {'Content-Type':
                                    'application/x-www-form-urlencoded; charset=UTF-8'},
                                body: b, credentials: 'include'});
                            return (await r.text()).slice(0, 3000);
                        } catch (e) { return 'ERR:' + e; }
                    }""", [body])
                    import re
                    fetches[name] = {
                        "len": len(text or ""),
                        "stamps": re.findall(TS, text or "")[-3:],
                        "head": (text or "")[:300],
                    }
                except Exception as e:
                    fetches[name] = f"ERR {e}"
            payload["fetch_getCommentsById"] = fetches
            # 5) 打印页（审批历史打印）文本
            try:
                from urllib.parse import quote
                print_url = (f"{config.FSSC_BASE_URL}/page/common/"
                             f"common_print_approval_history?src={quote(detail.url)}"
                             f"&documentNum={doc_no}")
                print_page = await (await bm.get_page()).context.new_page()
                await print_page.goto(print_url, wait_until="domcontentloaded",
                                      timeout=config.DEFAULT_TIMEOUT_MS)
                await asyncio.sleep(3)
                txt = await print_page.evaluate(
                    "() => document.body ? document.body.innerText : ''")
                import re
                payload["print_page"] = {
                    "len": len(txt or ""),
                    "stamps": re.findall(TS, txt or "")[-5:],
                    "has_approval": "审批人" in (txt or ""),
                }
                await print_page.close()
            except Exception as e:
                payload["print_page"] = f"ERR {e}"
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        print(f"-> {OUT}")
    finally:
        await bm.close()


if __name__ == "__main__":
    doc = sys.argv[1] if len(sys.argv) > 1 else "90000AP0826090300003"
    asyncio.run(main(doc))
