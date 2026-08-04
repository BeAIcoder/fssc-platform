"""BIP 凭证打印 - 分页导航辅助（获取分页信息 + 翻页）"""
from __future__ import annotations

import asyncio

from playwright.async_api import Frame

from bip_printer.constants import PAGE_NAVIGATE_WAIT_S
from bip_printer.utils import log as _log
from logger import log_error


async def get_pagination_info(frame: Frame) -> dict:
    """获取BIP表格分页信息：总行数、当前页、每页行数。

    BIP分页栏通常显示 "共 N 条" 或有 pagination 组件。
    """
    try:
        info = await frame.evaluate("""() => {
            // 策略1: 查找 "共 N 条" 文本
            const allEls = document.querySelectorAll('*');
            let totalRows = 0;
            for (const el of allEls) {
                if (el.children.length > 3) continue;
                const t = (el.innerText || '').trim();
                const m = t.match(/共\\s*(\\d+)\\s*条/);
                if (m && el.offsetWidth > 0) {
                    totalRows = parseInt(m[1]);
                    break;
                }
            }

            // 策略2: 通过checkbox数量估算当前页行数
            const cbs = document.querySelectorAll('input[type="checkbox"]');
            const currentPageRows = Math.max(0, cbs.length - 1);

            // 策略3: 查找分页组件中的总页数
            let totalPages = 1;
            const pageItems = document.querySelectorAll('[class*="pagination"] li, [class*="pager"] li, .wui-pagination-item');
            if (pageItems.length > 0) {
                const lastPage = pageItems[pageItems.length - 1];
                const n = parseInt((lastPage.innerText || '').trim());
                if (n > 0) totalPages = n;
            }

            return {totalRows, currentPageRows, totalPages};
        }""")
        return info or {"totalRows": 0, "currentPageRows": 0, "totalPages": 1}
    except Exception as e:
        log_error("获取分页信息失败", e)
        return {"totalRows": 0, "currentPageRows": 0, "totalPages": 1}


async def goto_next_page(frame: Frame) -> str:
    """点击BIP表格的"下一页"按钮，翻到下一页。

    Returns:
        "success"   - 翻页成功
        "last_page" - 已到最后一页（下一页按钮不可用/不存在）
        "failed"    - 翻页过程中发生异常/超时
    """
    try:
        result = await frame.evaluate("""() => {
            // 策略1: 查找 "下一页" 按钮
            const btns = document.querySelectorAll('button, a, li, span');
            for (const b of btns) {
                const t = (b.innerText || b.title || b.getAttribute('aria-label') || '').trim();
                if ((t === '下一页' || t === '>' || t === '›' || t === 'Next')
                    && b.offsetWidth > 0
                    && !b.disabled
                    && !b.classList.contains('disabled')) {
                    b.click();
                    return {clicked: true, method: 'text'};
                }
            }

            // 策略2: 查找 pagination 中的 next 按钮
            const nextSelectors = [
                '[class*="pagination"] [class*="next"]',
                '[class*="pager"] [class*="next"]',
                '.wui-pagination-next',
                '[class*="pagination"] li:last-child',
                'button[class*="next"]',
                '[aria-label="next"]',
                '[title="下一页"]',
            ];
            for (const sel of nextSelectors) {
                const el = document.querySelector(sel);
                if (el && el.offsetWidth > 0 && !el.classList.contains('disabled')) {
                    el.click();
                    return {clicked: true, method: sel};
                }
            }

            return {clicked: false};
        }""")
        if result and result.get("clicked"):
            _log(f"翻页成功 ({result.get('method', '')})", "INFO")
            await asyncio.sleep(PAGE_NAVIGATE_WAIT_S)  # 等待新页面数据加载
            return "success"
        else:
            _log("已到最后一页：未找到可用的下一页按钮", "INFO")
            return "last_page"
    except Exception as e:
        _log(f"翻页失败: {e}", "WARN")
        return "failed"
