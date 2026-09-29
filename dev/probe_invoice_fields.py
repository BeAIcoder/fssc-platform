# -*- coding: utf-8 -*-
"""详情页发票明细 DOM 结构探针 - dev/probe_invoice_fields.py
==========================================================

实机校准 input_vat_ledger 的「详情页明细表提取」：登录后打开前 N 条
发票补录单详情，把全部表格原始行列 + 表头映射结果 + 审批日志时间戳
落盘到 ``output/input_vat_ledger_dev/detail_tables_*.json``。

用途：表头同义词映射（map_header_row）依赖真实页面结构，首次实跑前
先用本探针核对映射是否命中；若未命中，按 dump 里的真实表头补
_HEADER_SYNONYMS 同义词。

用法（经 dev/run_probe_invoice_fields.bat）：
    python dev/probe_invoice_fields.py            # 补录单前 2 条
    python dev/probe_invoice_fields.py --limit 3
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from auth import AuthManager  # noqa: E402
from batch_export_v5 import BatchExporterV5  # noqa: E402
from browser_manager import BrowserManager  # noqa: E402
from invoice_supplement import (  # noqa: E402
    InvoiceSupplementDownloader,
    row_to_record,
)
from input_vat_ledger import (  # noqa: E402
    extract_approval_time_dom,
    extract_detail_tables,
    map_detail_invoice_rows,
)
from navigator import Navigator  # noqa: E402
from logger import log_console, log_error  # noqa: E402

OUT_DIR = ROOT / "output" / "input_vat_ledger_dev"


async def probe(args: argparse.Namespace) -> int:
    config.ensure_directories()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bm = BrowserManager(headless=args.headless)
    await bm.start()
    dumped = 0
    try:
        auth = AuthManager(bm, username=args.username, password=args.password)
        if not await auth.login():
            log_error("探针", "登录失败")
            return 1
        nav = Navigator(bm)
        if not await nav.navigate_to_target():
            log_error("探针", "导航失败")
            return 1

        supp = InvoiceSupplementDownloader(bm, output_dir=OUT_DIR.parent.parent)
        exporter = BatchExporterV5(bm)
        qframe = await supp.open_query_page()
        if qframe is None:
            return 1
        if not await supp.filter_approved(qframe):
            return 1
        rows = await supp.collect_rows(qframe)
        log_console(f"探针: 查询到 {len(rows)} 条，取前 {args.limit} 条开详情",
                    "进项探针")
        for row in rows[:args.limit]:
            rec = row_to_record(row)
            if not rec:
                continue
            doc_no = rec["document_no"]
            detail = await supp.open_detail(qframe, rec)
            if detail is None:
                log_error("探针", f"{doc_no}: 详情打开失败")
                continue
            tables = await extract_detail_tables(detail)
            mapped = map_detail_invoice_rows(tables)
            approval_time = await extract_approval_time_dom(detail)
            atts = await exporter.extract_attachments(detail, doc_no)
            payload = {
                "document_no": doc_no,
                "title": await exporter.extract_detail_title(detail),
                "approval_time_dom": approval_time,
                "attachment_count": len(atts),
                "attachment_names": [a.get("name") for a in atts][:10],
                "mapped_rows": mapped,
                "tables": tables[:6],
            }
            out = OUT_DIR / f"detail_tables_{doc_no}.json"
            out.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            dumped += 1
            log_console(f"  {doc_no}: 映射 {len(mapped)} 行，"
                        f"表格 {len(tables)} 张，审批时间 {approval_time or '无'}"
                        f" → {out.name}", "进项探针")
            try:
                await exporter.close_detail()
            except Exception:
                pass
            await supp._ensure_detail_closed()
        return 0
    finally:
        await bm.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="详情页发票明细 DOM 探针")
    parser.add_argument("--limit", type=int, default=2)
    parser.add_argument("--headless", action="store_true", default=False)
    parser.add_argument("--username", type=str, default=None)
    parser.add_argument("--password", type=str, default=None)
    args = parser.parse_args()
    sys.exit(asyncio.run(probe(args)))


if __name__ == "__main__":
    main()
