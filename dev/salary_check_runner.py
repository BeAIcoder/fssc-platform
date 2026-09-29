# -*- coding: utf-8 -*-
"""薪酬付款单定向验证入口（中文参数不能放 bat 里，GBK 控制台会啃坏）。"""

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from input_vat_ledger import main  # noqa: E402

if __name__ == "__main__":
    sys.argv = [
        "input_vat_ledger.py",
        "--date-start", "2026-09-01",
        "--skip-supp",
        "--sources", "薪酬付款单,资金划拨单",
        "--limit", "3",
        "--debug-run",
    ]
    main()
