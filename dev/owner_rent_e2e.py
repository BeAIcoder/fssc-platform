# -*- coding: utf-8 -*-
"""业主租金台账 - 端到端实机测试（dev 一次性脚本）。

跑真实 CLI 链路（owner_rent_ledger.main_async），范围 2018-01-01 起至今 +
合同付款单（探测已知命中 14 条），输出到 dev/owner_rent/e2e/，验证：
登录 → 导航 → 快速通道查询 → 逐条审批单打印 → 归属周期解析 → 台账 xlsx →
审批单合订 PDF → 台账报告.json。
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import owner_rent_ledger as orl
import config
from logger import log_console

OUT = os.path.join(str(config.OUTPUT_DIR), "owner_rent_dev", "e2e")


async def main() -> None:
    # 凭据走 .env（config.USERNAME/PASSWORD 解密注入），源码不落口令
    args = orl.parse_args([
        "--username", config.USERNAME,
        "--password", config.PASSWORD,
        "--debug",
    ])
    report = await orl.main_async(args)
    log_console(f"E2E报告: {report.get('report')}", "E2E")
    log_console(f"总记录 {report.get('total_records')} / 完成 {report.get('completed')} / "
                f"失败 {report.get('failed')} / 归属周期未识别 {report.get('period_unresolved')}",
                "E2E")
    for row in report.get("rows", []):
        log_console(f"  {row['actual_payment_date']} | {row['document_no']} | "
                    f"{row['applied_payment_amount']:.2f} | 归属周期: {row['attribution_period']}",
                    "E2E")


if __name__ == "__main__":
    asyncio.run(main())
