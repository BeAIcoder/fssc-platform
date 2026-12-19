"""实跑测试：发票补录单下载链路（真实环境，限 3 条）- dev/test_invoice_live.py

验证 InvoiceSupplementDownloader 全链路：登录 → 查询页 → 审批通过筛选 →
行收集 → viewDocDetail 详情 → 审批表+附件 → 合并 PDF。

target_codes=None（不限项目，按账号权限自然边界）——即用户要求的
「以账号关联的项目权限获取进行相关测试」。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import asyncio  # noqa: E402

RESULT_DIR = ROOT / "dev" / "explore_result" / "invoice_live"


async def main() -> int:
    RESULT_DIR.mkdir(parents=True, exist_ok=True)

    import config
    from config import ensure_directories
    ensure_directories()

    from browser_manager import BrowserManager
    from auth import AuthManager
    from navigator import Navigator
    from invoice_supplement import InvoiceSupplementDownloader
    from download_payments import save_report
    from logger import log_console, log_error

    bm = None
    try:
        bm = BrowserManager(headless=True)
        await bm.start()

        auth = AuthManager(bm, username=config.USERNAME, password=config.PASSWORD)
        if not await auth.login():
            print("RESULT: 登录失败")
            return 1
        nav = Navigator(bm)
        if not await nav.navigate_to_target():
            print("RESULT: 导航失败")
            return 1

        sup = InvoiceSupplementDownloader(
            bm,
            output_dir=RESULT_DIR,
            target_codes=None,  # 不限项目：账号权限自然边界
            log_callback=lambda m: log_console(m, "实测"),
        )
        results = await sup.run(limit=3)
        save_report(results, sup.out_root)

        completed = sum(1 for r in results if r["status"] == "completed")
        skipped = sum(1 for r in results if r["status"] == "skipped")
        failed = sum(1 for r in results if r["status"] == "failed")
        print(f"RESULT: 共{len(results)} 完成{completed} 跳过{skipped} 失败{failed}")
        for r in results:
            print(f"  [{r['status']}] {r['document_no']} {r.get('title','')[:30]} "
                  f"→ {Path(r['output_pdf']).name if r.get('output_pdf') else r.get('errors')}")
        return 0 if failed == 0 else 1

    except Exception as e:
        log_error("实测异常", e)
        print(f"RESULT: 异常 {type(e).__name__}: {e}")
        return 1
    finally:
        if bm is not None:
            try:
                await bm.close()
            except Exception as e:
                log_error("关闭浏览器", e)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
