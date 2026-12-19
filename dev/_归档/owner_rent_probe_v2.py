# -*- coding: utf-8 -*-
"""业主租金台账 - 实机探测 V2（快速通道版）。

改动：弃用 DataExtractor 逐格 DOM 读取（1085 行约 1 小时+），改用
owner_rent_ledger.extract_source_records_fast（bootstrapTable getData，
一次 evaluate 取全量字段），秒级完成筛选。

流程：
1. 登录 → 付款池会计
2. 快速通道逐来源查询，命中「某业主」已付款记录并落盘
3. 第一条命中：打开详情 → 打印付款流程审批单 → 导出正文文本
   （确认「付款费用归属周期」真实字段名）

输出：
- dev/owner_rent/probe_records.json    命中的租金记录（含全字段）
- dev/owner_rent/probe_approval.pdf    样例审批单
- dev/owner_rent/probe_approval.txt    样例审批单全文文本
- dev/owner_rent/probe_detail.txt      样例详情页正文文本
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
from owner_rent_ledger import OwnerRentLedger, parse_attribution_period
from utils.ledger_utils import resolve_under

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(str(config.OUTPUT_DIR), "owner_rent_dev")
os.makedirs(OUT, exist_ok=True)

PROBE_SOURCES = ["合同付款单", "付款单", "合同分摊付款单", "分摊费用付款单",
                 "资金划拨单", "差旅报销单", "业务招待报销单"]


async def main() -> None:
    bm = BrowserManager(headless=True)
    await bm.start()
    hits: list[dict] = []
    try:
        auth = AuthManager(bm)
        if not await auth.login():
            log_error("探测V2", "登录失败")
            return
        nav = Navigator(bm)
        if not await nav.navigate_to_target():
            log_error("探测V2", "导航失败")
            return

        ledger = OwnerRentLedger(bm, payee="某业主",
                                 date_start="2018-01-01", date_end="")
        for source in PROBE_SOURCES:
            try:
                recs = await ledger.extract_source_records_fast(source)
                if recs is None:
                    log_console(f"{source}: 快速通道不可用，跳过（本探测不跑 DOM 回退）", "探测V2")
                    continue
                hits.extend(recs)
            except Exception as e:
                log_error(f"探测 {source}", e)

        with Path(resolve_under(OUT, "probe_records.json")).open("w", encoding="utf-8") as f:
            json.dump(hits, f, ensure_ascii=False, indent=2, default=str)
        log_console(f"命中某业主已付款 {len(hits)} 条", "探测V2")
        for r in hits[:30]:
            log_console(
                f"  {r.get('document_no')} | {r.get('business_source')} | "
                f"{r.get('payment_object_name')} | {r.get('applied_payment_amount')} | "
                f"{r.get('actual_payment_date')} | {r.get('status')}", "探测V2")

        if hits:
            exporter = BatchExporterV5(bm)
            rec = hits[0]
            doc_no = str(rec.get("document_no", "")).strip()
            log_console(f"样例处理: {doc_no}", "探测V2")
            detail = await exporter.open_detail(doc_no)
            if detail:
                frame = detail["detail_frame"]
                url = detail["detail_url"]
                title = await exporter.extract_detail_title(frame)
                log_console(f"详情标题: {title}", "探测V2")
                detail_text = await frame.evaluate("() => document.body.innerText")
                with Path(resolve_under(OUT, "probe_detail.txt")).open("w", encoding="utf-8") as f:
                    f.write(f"URL: {url}\nTITLE: {title}\n\n{detail_text}")
                pdf_path = str(resolve_under(OUT, "probe_approval.pdf"))
                ok = await exporter.print_approval_history(url, doc_no, pdf_path)
                log_console(f"审批单打印: {ok}", "探测V2")
                if ok and os.path.exists(pdf_path):
                    import fitz
                    doc = fitz.open(pdf_path)
                    texts = []
                    for i in range(doc.page_count):
                        texts.append(f"--- page {i + 1} ---\n{doc[i].get_text()}")
                    doc.close()
                    full = "\n".join(texts)
                    with Path(resolve_under(OUT, "probe_approval.txt")).open("w", encoding="utf-8") as f:
                        f.write(full)
                    period, label = parse_attribution_period(full)
                    log_console(f"归属周期解析: [{label}] -> {period or '未识别'}", "探测V2")
            else:
                log_error("探测V2", f"{doc_no} 打开详情失败")
    finally:
        await bm.close()


if __name__ == "__main__":
    asyncio.run(main())
