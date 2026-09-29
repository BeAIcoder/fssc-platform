# -*- coding: utf-8 -*-
"""薪酬付款单详情定位探针 - dev/probe_salary_detail.py
=================================================

实测薪酬付款单的 viewDocDetail 打开后详情 iframe 的 URL 与内容特征
（9 月实机：open_detail 按「单据编号文本」匹配薪酬详情 29/29 全部失败）。
落盘 ``output/input_vat_ledger_dev/salary_detail_probe.json``。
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
from data_extractor import DataExtractor  # noqa: E402
from filter import DataFilter  # noqa: E402
from navigator import Navigator  # noqa: E402

OUT = ROOT / "output" / "input_vat_ledger_dev" / "salary_detail_probe.json"


async def main() -> None:
    config.ensure_directories()
    bm = BrowserManager(headless=False)
    await bm.start()
    payload: dict = {}
    try:
        auth = AuthManager(bm)
        await auth.login()
        nav = Navigator(bm)
        await nav.navigate_to_target()
        df = DataFilter(bm)
        await df.reset_filter()
        await df.set_date_range("2026-09-01", "")
        await df.set_business_source("薪酬付款单")
        await df.apply_filter()

        page = await bm.get_page()
        frame = page.frame(url=lambda u: u and "fin_index" in u)
        raw = await frame.evaluate("""() => {
            const t = $('#payment_table');
            const d = (t.length && typeof t.bootstrapTable === 'function')
                ? (t.bootstrapTable('getData') || []) : [];
            return d.slice(0, 3).map(r => ({
                num: r.sourceDocumentNum, type: r.sourceDocumentType,
                id: r.sourceDocumentId, name: r.sourceDocumentName,
                amount: r.amount}));
        }""")
        payload["rows"] = raw
        payload["frames_before"] = [
            {"url": f.url[:120]} for f in page.frames
            if "fin_index" not in (f.url or "")]
        if not raw:
            OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            return
        row = raw[0]
        payload["target"] = row
        await frame.evaluate("([t, i]) => viewDocDetail(t, i)",
                             [row["type"], row["id"]])
        await asyncio.sleep(6)
        payload["frames_after"] = []
        for f in page.frames:
            u = f.url or ""
            if "fin_index" in u:
                continue
            try:
                txt = await asyncio.wait_for(f.content(), timeout=8)
            except Exception as e:
                txt = f"<{e}>"
            payload["frames_after"].append({
                "url": u[:160],
                "len": len(txt),
                "has_doc_no": row["num"] in txt,
                "head": txt[:400].replace("\n", " "),
            })
        # 详情正文（若命中薪酬详情页）取样
        for item in payload["frames_after"]:
            if "salary" in item["url"] or "payment" in item["url"]:
                payload["salary_detail_sample"] = item
                break
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        print(f"-> {OUT}")
    finally:
        await bm.close()


if __name__ == "__main__":
    asyncio.run(main())
