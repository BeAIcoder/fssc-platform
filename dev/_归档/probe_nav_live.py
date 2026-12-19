"""临时探针：复现「进入付款池会计」整条导航链，不下载任何数据。

用途：确认 2026-10-29 13:38 的 ERR_CONNECTION_TIMED_OUT 是否已恢复。
可删除。
"""
import asyncio
import time

from browser_manager import BrowserManager
from auth import AuthManager
from navigator import Navigator

import config


async def main() -> None:
    t0 = time.time()
    bm = BrowserManager(headless=True)
    await bm.start()
    try:
        auth = AuthManager(bm)
        ok = await auth.login()
        print(f"[{time.time()-t0:6.1f}s] login={ok} err={getattr(auth, 'last_error', '')!r}")
        if not ok:
            return
        nav = Navigator(bm)
        ok = await nav.navigate_to_target()
        page = await bm.get_page()
        print(f"[{time.time()-t0:6.1f}s] navigate={ok} url={page.url!r} msg={nav.failure_message()!r}")
    finally:
        await bm.close()


if __name__ == "__main__":
    asyncio.run(main())
