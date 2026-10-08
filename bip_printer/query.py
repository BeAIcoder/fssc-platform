"""BIP 凭证打印 - 查询设置方法（期间设置+账簿切换+搜索+分页）"""
from __future__ import annotations

import asyncio
import json
import re

from playwright.async_api import (
    Frame,
)

import config
from bip_printer.constants import (
    SEARCH_SELECTORS,
)
from bip_printer.utils import (
    extract_number as _extract_number,
    log as _log,
)
from logger import log_error

OUTPUT_DIR = config.OUTPUT_DIR
MATCH_FILE = config.V2_MATCH_FILE
PDF_DIR = config.BIP_PDF_DIR

class BIPQueryMixin:
    """BIP 凭证打印 - 查询设置方法（期间设置+账簿切换+搜索+分页）"""

    async def set_accounting_period(self, frame: Frame, period: str) -> bool:
        """设置会计期间，如 '2026-01' 或 '2026-1'

        Args:
            frame: 凭证查询页面的frame
            period: 会计期间，格式如 '2026-01' 或 '2026-1'

        Returns:
            是否设置成功
        """
        _log(f"设置会计期间: {period}")

        # 解析期间为 年-月 格式
        match = re.match(r"(\d{4})-(\d{1,2})", period)
        if not match:
            _log(f"期间格式错误: {period}，应为 YYYY-MM", "ERROR")
            return False

        year = match.group(1)
        month = match.group(2).zfill(2)  # 补零为2位
        period_formatted = f"{year}-{month}"

        try:
            # 方式1: 点击"本期"按钮，然后尝试选择具体期间
            # BIP凭证查询页面有"全部/本期/上期"按钮
            period_btn_selectors = [
                f'[fieldid*="rangeperiod"]:has-text("{period_formatted}")',
                f'text="{period_formatted}"',
                '[fieldid*="rangeperiod_out_thisMonth"]',  # "本期"按钮
            ]
            for sel in period_btn_selectors:
                try:
                    btn = frame.locator(sel).first
                    if await btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await btn.click(force=True)
                        _log(f"点击期间按钮: {sel[:50]}", "OK")
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        return True
                except Exception as e:
                    log_error("点击期间按钮失败", e)
                    continue

            # 方式2: 查找会计期间输入框并用Playwright fill
            period_input_selectors = [
                '[fieldid*="period"]',
                '[fieldid*="Period"]',
                '[placeholder*="期间"]',
                'input[id*="period"]',
            ]
            for sel in period_input_selectors:
                try:
                    inp = frame.locator(sel).first
                    if await inp.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await inp.fill(period_formatted)
                        await inp.press("Enter")
                        _log(f"填入期间: {period_formatted} ({sel[:40]})", "OK")
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        return True
                except Exception as e:
                    log_error("填入期间输入框失败", e)
                    continue

            # 方式3: 点击包含期间文本的元素
            try:
                el = frame.locator(f'text="{period_formatted}"').first
                if await el.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    await el.click(force=True)
                    _log(f"点击期间文本: {period_formatted}", "OK")
                    await asyncio.sleep(config.UI_SHORT_WAIT)
                    return True
            except Exception as e:
                log_error("点击期间文本失败", e)
                pass

            _log("未找到会计期间设置控件，尝试继续", "WARN")
            return False

        except Exception as e:
            _log(f"设置会计期间失败: {e}", "ERROR")
            return False

    # ── 核心操作：切换账簿 ──

    async def select_account_book(self, frame: Frame, book_full: str, book_short: str = "") -> bool:
        """切换BIP凭证查询页面的账簿 - v3

        BIP账簿参照弹窗的正确操作流程（从实际操作确认）：
        1. 点击参照图标打开弹窗
        2. 清空已选（默认选中了当前账簿）
        3. 在搜索框输入关键词搜索
        4. 在搜索结果中**勾选**目标账簿行的checkbox
        5. 点击"选择"按钮确认选择（不是"确定"！）
        6. 等待页面刷新，验证账簿tag

        关键发现：点击"确定"只是关闭弹窗不应用选择，必须点"选择"按钮！

        Args:
            frame: 凭证查询页面的frame
            book_full: 账簿全称，如 "金湾广场项目"
            book_short: 账簿简称，如 "金湾"（用于日志）
        """
        label = book_short or book_full[:10]
        _log(f"切换账簿: {label} ({book_full})")

        # 1. 检查当前账簿是否已是目标
        try:
            current_display = frame.locator('[fieldid="bd_voucherlist|accbook_referTagList"]').first
            if await current_display.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                current_text = (await current_display.inner_text()).strip()
                if book_full in current_text:
                    _log(f"当前账簿已是 {label}，无需切换", "OK")
                    return True
                _log(f"当前账簿: {current_text[:30]}")
        except Exception as e:
            log_error("检查当前账簿失败", e)
            pass

        # 2. 关闭当前账簿tag → 点击参照图标
        # 先确保之前的弹窗已关闭（避免残留弹窗导致搜索返回空）
        try:
            stale_modal = await frame.evaluate("""() => {
                const m = document.querySelector('.wui-modal-open, .mdf-modal, .wui-modal, [class*="modal-open"]');
                if (!m || m.offsetWidth === 0) return false;
                // 尝试点击取消/关闭按钮
                const btns = m.querySelectorAll('button, [role="button"], .wui-button, a, span');
                for (const btn of btns) {
                    const t = (btn.innerText || '').trim();
                    const r = btn.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0 && (t === '取消' || t === '关闭' || t === '×')) {
                        btn.click();
                        return true;
                    }
                }
                // ESC fallback
                document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', keyCode: 27, bubbles: true}));
                return true;
            }""")
            if stale_modal:
                _log("检测到残留弹窗，已关闭", "OK")
                await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
        except Exception as e:
            log_error("关闭残留弹窗失败", e)
            pass

        try:
            close_btn = frame.locator('[fieldid="bd_voucherlist|accbook_close"]').first
            if await close_btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                await close_btn.click(force=True)
                _log("关闭当前账簿tag", "OK")
                await asyncio.sleep(config.UI_SHORT_WAIT)
        except Exception as e:
            log_error("关闭当前账簿tag失败", e)
            pass

        try:
            ref_icon = frame.locator('[fieldid="bd_voucherlist|accbook_canzhaoicon"]').first
            if await ref_icon.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                await ref_icon.click(force=True)
                _log("点击账簿参照图标", "OK")
        except Exception as e:
            _log(f"点击账簿选择器失败: {e}", "ERROR")
            return False

        # 等待弹窗加载
        await asyncio.sleep(config.UI_MODAL_WAIT)

        # 3. 先清空已选
        clear_result = await frame.evaluate("""() => {
            const modal = document.querySelector('.wui-modal-open, .mdf-modal, .wui-modal, [class*="modal-open"]');
            if (!modal) return {error: 'no modal'};
            const allEls = modal.querySelectorAll('button, [role="button"], .wui-button, a, span');
            for (const el of allEls) {
                const t = (el.innerText || '').trim();
                if ((t === '清空已选' || t === '清空') && el.offsetWidth > 0 && el.offsetHeight > 0) {
                    el.click();
                    return {cleared: true, text: t};
                }
            }
            return {cleared: false};
        }""")
        if clear_result.get('cleared'):
            _log(f"清空已选: {clear_result.get('text','')}", "OK")
            await asyncio.sleep(config.UI_SHORT_WAIT)
        else:
            _log("未找到清空已选按钮")

        # 4. 搜索关键词
        search_keyword = book_short or book_full[:4]
        search_done = False
        try:
            for placeholder in ["编码/名称", "搜索", "编码", "名称"]:
                try:
                    inp = frame.locator(f'.wui-modal input[placeholder="{placeholder}"], .mdf-modal input[placeholder="{placeholder}"]').first
                    if await inp.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await inp.click(force=True)
                        await asyncio.sleep(config.UI_CLICK_WAIT)
                        await inp.fill("")
                        await asyncio.sleep(config.UI_INPUT_WAIT)
                        await inp.fill(search_keyword)
                        await asyncio.sleep(config.UI_RENDER_WAIT)
                        await inp.press("Enter")
                        _log(f"精准搜索: '{search_keyword}'", "OK")
                        search_done = True
                        await asyncio.sleep(config.UI_MODAL_WAIT)
                        break
                except Exception as e:
                    log_error("账簿搜索输入失败", e)
                    continue
        except Exception as e:
            _log(f"搜索失败: {e}", "WARN")

        if not search_done:
            _log("未能输入搜索关键词", "WARN")
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

        # 4b. 检查搜索结果是否为空（"暂时没有数据"），如果是则重新打开弹窗重试
        search_empty = await frame.evaluate("""() => {
            const modal = document.querySelector('.wui-modal-open, .mdf-modal, .wui-modal, [class*="modal-open"]');
            if (!modal) return false;
            const text = modal.innerText || '';
            return text.includes('暂时没有数据') || text.includes('暂无数据') || text.includes('没有数据');
        }""")
        if search_empty:
            _log("搜索结果为空（暂时没有数据），重新打开弹窗重试...", "WARN")
            # 关闭当前弹窗
            await frame.keyboard.press("Escape")
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            # 重新点击参照图标
            try:
                ref_icon2 = frame.locator('[fieldid="bd_voucherlist|accbook_canzhaoicon"]').first
                if await ref_icon2.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                    await ref_icon2.click(force=True)
                    _log("重新点击参照图标", "OK")
                    await asyncio.sleep(config.UI_MODAL_WAIT)
                    # 重新搜索
                    try:
                        for placeholder in ["编码/名称", "搜索", "编码", "名称"]:
                            try:
                                inp2 = frame.locator(f'.wui-modal input[placeholder="{placeholder}"], .mdf-modal input[placeholder="{placeholder}"]').first
                                if await inp2.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                                    await inp2.click(force=True)
                                    await asyncio.sleep(config.UI_CLICK_WAIT)
                                    await inp2.fill("")
                                    await asyncio.sleep(config.UI_INPUT_WAIT)
                                    await inp2.fill(search_keyword)
                                    await asyncio.sleep(config.UI_RENDER_WAIT)
                                    await inp2.press("Enter")
                                    _log(f"重新搜索: '{search_keyword}'", "OK")
                                    await asyncio.sleep(config.UI_MODAL_WAIT)
                                    break
                            except Exception as e:
                                log_error("重新搜索输入失败", e)
                                continue
                    except Exception as e:
                        _log(f"重新搜索失败: {e}", "WARN")
            except Exception as e:
                _log(f"重新打开弹窗失败: {e}", "WARN")

        # 5. 在弹窗中查找目标账簿并选中
        # 关键发现：BIP参照弹窗中checkbox的click不生效（已选仍为0）
        # 正确方式：使用"选中匹配项"按钮来选中搜索结果
        select_result = await frame.evaluate(r"""(args) => {
            const bookFull = args.bookFull;
            const bookShort = args.bookShort;
            const keywords = [bookFull, bookShort,
                bookFull.replace('项目',''),
                bookFull.replace(args.companyPrefix,''),
                bookFull.slice(-6),
            ].filter(Boolean);

            const modal = document.querySelector('.wui-modal-open, .mdf-modal, .wui-modal, [class*="modal-open"]');
            if (!modal) return {error: 'no modal found'};

            // 收集弹窗中所有按钮文本
            const allBtnTexts = [];
            modal.querySelectorAll('button, [role="button"], .wui-button, a, span').forEach(el => {
                const t = (el.innerText || '').trim();
                const r = el.getBoundingClientRect();
                if (t && r.width > 0 && r.height > 0 && t.length < 20) {
                    allBtnTexts.push(t);
                }
            });

            // 策略1: 点击"选中匹配项"按钮（BIP参照弹窗的搜索结果选择按钮）
            let selectMatchClicked = false;
            const allEls = modal.querySelectorAll('*');
            for (const el of allEls) {
                const t = (el.innerText || '').trim();
                const r = el.getBoundingClientRect();
                if ((t === '选中匹配项' || t === '选中' || t === '选择匹配') && r.width > 0 && r.height > 0) {
                    el.click();
                    selectMatchClicked = true;
                    break;
                }
            }

            // 策略2: 如果没有"选中匹配项"，尝试勾选目标行的checkbox
            if (!selectMatchClicked) {
                const candidates = [];
                for (const el of allEls) {
                    const t = (el.innerText || '').trim();
                    const r = el.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0 && r.height < 80 && t.length > 0 && t.length < 200) {
                        const matched = keywords.some(kw => t.includes(kw));
                        if (matched) {
                            candidates.push({
                                text: t.substring(0, 100),
                                tag: el.tagName,
                                cls: (el.className || '').toString().substring(0, 60),
                                rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
                                childCount: el.children.length,
                                area: r.width * r.height,
                            });
                        }
                    }
                }

                if (candidates.length > 0) {
                    const goodCandidates = candidates.filter(c => c.area > 200 && c.area < 20000);
                    const target = goodCandidates.length > 0 ? goodCandidates[0] : candidates[0];

                    let targetEl = null;
                    for (const el of allEls) {
                        const t = (el.innerText || '').trim();
                        if (t === target.text) {
                            const r = el.getBoundingClientRect();
                            if (Math.round(r.x) === target.rect[0] && Math.round(r.y) === target.rect[1]) {
                                targetEl = el;
                                break;
                            }
                        }
                    }
                    if (!targetEl) {
                        targetEl = document.elementFromPoint(target.rect[0] + target.rect[2]/2, target.rect[1] + target.rect[3]/2);
                    }

                    if (targetEl) {
                        let rowEl = targetEl.closest('.fixedDataTableRowLayout_rowWrapper, tr, [class*="row"], [class*="node"]');
                        if (!rowEl) rowEl = targetEl;

                        // 尝试多种checkbox勾选方式
                        const cb = rowEl.querySelector('input[type="checkbox"]');
                        if (cb) {
                            // 使用Playwright风格的click（dispatchEvent）
                            cb.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
                            cb.dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
                            cb.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
                            cb.click();
                        }

                        // 也尝试wui-checkbox
                        const wuiCb = rowEl.querySelector('[class*="checkbox"], [class*="Checkbox"], [role="checkbox"]');
                        if (wuiCb) {
                            wuiCb.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
                            wuiCb.click();
                        }

                        // 双击行
                        const evt = new MouseEvent('dblclick', {bubbles: true, cancelable: true,
                            clientX: target.rect[0] + target.rect[2]/2,
                            clientY: target.rect[1] + target.rect[3]/2});
                        targetEl.dispatchEvent(evt);
                    }
                }
            }

            // 检查已选数量
            let selectedCount = -1;
            for (const el of allEls) {
                const t = (el.innerText || '').trim();
                const m = t.match(/已选\((\d+)\)/);
                if (m) {
                    selectedCount = parseInt(m[1]);
                    break;
                }
            }

            return {
                selectMatchClicked: selectMatchClicked,
                selectedCount: selectedCount,
                allBtnTexts: [...new Set(allBtnTexts)],
            };
        }""", {"bookFull": book_full, "bookShort": book_short, "companyPrefix": config.COMPANY_PREFIX})

        _log(f"选中结果: selectMatch={select_result.get('selectMatchClicked')}, 已选={select_result.get('selectedCount')}, 按钮={select_result.get('allBtnTexts','')[:80]}", "OK" if select_result.get('selectMatchClicked') or (select_result.get('selectedCount', -1) or 0) > 0 else "WARN")

        # 如果"选中匹配项"后已选仍为0，尝试直接双击目标行
        if select_result.get('selectedCount', -1) == 0:
            _log("已选仍为0，尝试双击目标行直接选中...", "WARN")
            dblclick_result = await frame.evaluate("""(args) => {
                const bookFull = args.bookFull;
                const bookShort = args.bookShort;
                const keywords = [bookFull, bookShort,
                    bookFull.replace('项目',''), bookFull.replace(args.companyPrefix,''),
                    bookFull.slice(-6),
                ].filter(Boolean);

                const modal = document.querySelector('.wui-modal-open, .mdf-modal, .wui-modal');
                if (!modal) return {error: 'no modal'};

                const allEls = modal.querySelectorAll('*');
                const candidates = [];
                for (const el of allEls) {
                    const t = (el.innerText || '').trim();
                    const r = el.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0 && r.height < 80 && t.length > 0 && t.length < 200) {
                        const matched = keywords.some(kw => t.includes(kw));
                        if (matched) {
                            candidates.push({text: t, area: r.width * r.height, x: r.x, y: r.y, w: r.width, h: r.height});
                        }
                    }
                }

                if (candidates.length === 0) return {error: 'no candidates'};

                const good = candidates.filter(c => c.area > 200 && c.area < 20000);
                const target = good.length > 0 ? good[0] : candidates[0];

                // 双击
                const el = document.elementFromPoint(target.x + target.w/2, target.y + target.h/2);
                if (el) {
                    const dblEvt = new MouseEvent('dblclick', {bubbles: true, cancelable: true,
                        clientX: target.x + target.w/2, clientY: target.y + target.h/2});
                    el.dispatchEvent(dblEvt);
                    return {dblclicked: true, text: target.text.substring(0, 60)};
                }
                return {error: 'element not found'};
            }""", {"bookFull": book_full, "bookShort": book_short, "companyPrefix": config.COMPANY_PREFIX})
            _log(f"双击结果: {dblclick_result}", "INFO")
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

        # 6. 点击"选择"按钮确认选择
        # BIP参照弹窗中"选择"按钮才是确认选择，"确定"只是关闭弹窗
        confirm_result = await frame.evaluate("""() => {
            const modal = document.querySelector('.wui-modal-open, .mdf-modal, .wui-modal');
            if (!modal) return {error: 'no modal'};

            // 收集所有按钮文本和位置（调试用）
            const btnInfo = [];

            // 优先级1: 精确匹配"选择"（排除"选择下级"等）
            const btns = modal.querySelectorAll('button, [role="button"], .wui-button, a, span, div');
            for (const btn of btns) {
                const t = (btn.innerText || '').trim();
                const r = btn.getBoundingClientRect();
                if (r.width > 0 && r.height > 0 && t.length < 20) {
                    btnInfo.push({text: t, x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width)});
                }
            }

            // 精确匹配"选择"
            for (const btn of btns) {
                const t = (btn.innerText || '').trim();
                if (t === '选择' && btn.offsetWidth > 0 && btn.offsetHeight > 0) {
                    btn.click();
                    return {clicked: '选择', btnInfo: btnInfo.slice(0, 20)};
                }
            }
            // 匹配"选择并确认"等
            for (const btn of btns) {
                const t = (btn.innerText || '').trim();
                if (t.startsWith('选择') && t.length < 10 && btn.offsetWidth > 0 && btn.offsetHeight > 0) {
                    btn.click();
                    return {clicked: t, btnInfo: btnInfo.slice(0, 20)};
                }
            }
            // 回退: "确定"
            for (const btn of btns) {
                const t = (btn.innerText || '').trim();
                if (t === '确定' && btn.offsetWidth > 0 && btn.offsetHeight > 0) {
                    btn.click();
                    return {clicked: '确定(warning:may_not_apply)', btnInfo: btnInfo.slice(0, 20)};
                }
            }
            return {error: 'no confirm button', btnInfo: btnInfo.slice(0, 20)};
        }""")
        clicked_btn = confirm_result.get('clicked', '')
        _log(f"点击确认按钮: {clicked_btn or confirm_result.get('error','?')}", "OK" if '选择' in clicked_btn else "WARN")
        if confirm_result.get('btnInfo'):
            _log(f"弹窗按钮列表: {[(b['text'], b['x'], b['y']) for b in confirm_result['btnInfo'][:15]]}", "INFO")
        await asyncio.sleep(config.UI_DOWNLOAD_SETTLE)

        # 7. 验证切换结果
        self._frame_cache = None
        self._frame_cache_page = None
        for verify_attempt in range(3):
            frame, page = await self.get_voucher_frame()
            if frame:
                try:
                    current = frame.locator('[fieldid="bd_voucherlist|accbook_referTagList"]').first
                    if await current.is_visible(timeout=config.UI_ELEMENT_TIMEOUT_MS):
                        cur_text = (await current.inner_text()).strip()
                        if book_full in cur_text:
                            _log(f"账簿切换成功: {label}", "OK")
                            return True
                        if cur_text:
                            _log(f"切换后账簿: {cur_text[:30]} (期望: {book_full[:20]})", "WARN")
                        else:
                            _log(f"切换后账簿为空，等待... (尝试{verify_attempt+1}/3)", "WARN")
                except Exception as e:
                    _log(f"验证异常: {e}", "WARN")
            await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)
            self._frame_cache = None
            self._frame_cache_page = None

        _log("账簿切换验证未通过，继续执行", "WARN")
        return True

    # ── 核心操作：搜索凭证 ──

    async def search_voucher(self, frame: Frame, voucher_no: str, target_period: str = "") -> bool:
        """在凭证查询页面搜索指定凭证号

        策略: 设置精确期间→填入凭证号→搜索→全选→打印→从多页PDF提取目标页。
        期间设置：先尝试点击datepicker打开日历选择目标月，失败则用"本年"。

        Args:
            frame: 凭证查询页面的frame
            voucher_no: 凭证号，如"记-5"
            target_period: 目标期间，如"2026-03"
        """
        num_str = _extract_number(voucher_no)
        _log(f"搜索凭证号: {num_str} (期间={target_period or '全部'})")

        # ── 步骤0: 设置期间范围 ──
        # 注册API拦截器注入期间过滤参数
        if target_period and "-" in target_period:
            await self._set_period_via_datepicker(frame, target_period)

        # 点击"全部"按钮（确保不使用"本期"过滤，期间过滤由API拦截器处理）
        all_period_selectors = [
            '[fieldid="bd_voucherlist|rangeperiod_out_all"]',
            'button[fieldid*="rangeperiod_out_all"]',
            'button:has-text("全部")',
        ]
        for sel in all_period_selectors:
            try:
                btn = frame.locator(sel).first
                if await btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    await btn.click(force=True)
                    _log("点击\"全部\"期间", "OK")
                    await asyncio.sleep(config.UI_SHORT_WAIT)
                    break
            except Exception as e:
                log_error("点击全部期间按钮失败", e)
                continue

        # ── 步骤0.5: 设置每页显示5000行 ──
        await self._set_page_size_5000(frame)

        # 隐藏浮层
        await self._hide_col_float(frame)
        await asyncio.sleep(config.UI_CLICK_WAIT)

        # ── 步骤1: 用Playwright locator填入凭证号 ──
        filled = False
        billcode_selectors = [
            '[fieldid="bd_voucherlist|billcode"]',
            '#yonbip-fi-eglinputbi',
            'input[placeholder*="1,3,10"]',
            'input[placeholder*="例如"]',
            '[fieldid*="billcode"]',
        ]

        # 先在传入的frame中查找
        for sel in billcode_selectors:
            try:
                inp = frame.locator(sel).first
                if await inp.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    await inp.click(force=True)
                    await asyncio.sleep(config.UI_INPUT_WAIT)
                    await inp.fill("")
                    await asyncio.sleep(config.UI_MICRO_WAIT)
                    await inp.fill(num_str)
                    await asyncio.sleep(config.UI_CLICK_WAIT)
                    actual = await inp.input_value()
                    if actual != num_str:
                        try:
                            await frame.evaluate(
                                """(args) => {
                                    let el = document.querySelector(args.sel) || document.getElementById(args.id);
                                    if (el) {
                                        let nativeSetter = Object.getOwnPropertyDescriptor(
                                            window.HTMLInputElement.prototype, 'value'
                                        ).set;
                                        nativeSetter.call(el, args.val);
                                        el.dispatchEvent(new Event('input', {bubbles: true}));
                                        el.dispatchEvent(new Event('change', {bubbles: true}));
                                    }
                                }""",
                                {"sel": sel, "id": "yonbip-fi-eglinputbi", "val": num_str},
                            )
                        except Exception as e:
                            log_error("原生setter填入凭证号失败", e)
                            pass
                    _log(f"填入凭证号 {num_str} ({sel[:40]})", "OK")
                    filled = True
                    break
            except Exception as e:
                log_error("填入凭证号失败", e)
                continue

        # 如果传入frame找不到，在所有page/frame中搜索
        if not filled and self.context:
            _log("在传入frame中未找到输入框，搜索所有页面...", "WARN")
            for pg in self.context.pages:
                if pg.url in ("about:blank",) or "cas/login" in pg.url:
                    continue
                for f in pg.frames:
                    if "cas" in (f.url or "") or "about:blank" in (f.url or ""):
                        continue
                    for sel in billcode_selectors:
                        try:
                            inp = f.locator(sel).first
                            if await inp.is_visible(timeout=config.UI_PROBE_TIMEOUT_MS):
                                await inp.click(force=True)
                                await asyncio.sleep(config.UI_INPUT_WAIT)
                                await inp.fill("")
                                await asyncio.sleep(config.UI_MICRO_WAIT)
                                await inp.fill(num_str)
                                _log(f"在其他frame中填入凭证号 {num_str} ({sel[:40]})", "OK")
                                filled = True
                                self._frame_cache = f
                                self._frame_cache_page = pg
                                break
                            else:
                                continue
                        except Exception as e:
                            log_error("其他frame填入凭证号失败", e)
                            continue
                    if filled:
                        break
                if filled:
                    break

        if not filled:
            _log("未找到凭证号输入框", "ERROR")
            return False

        await asyncio.sleep(config.UI_SHORT_WAIT)

        # ── 步骤2: 触发搜索 ──
        await self._hide_col_float(frame)

        clicked = False
        try:
            billcode_inp = frame.locator('[fieldid="bd_voucherlist|billcode"]').first
            if await billcode_inp.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                await billcode_inp.press("Enter")
                _log("按Enter搜索", "OK")
                clicked = True
        except Exception as e:
            _log(f"Enter搜索失败: {e}", "WARN")

        if not clicked:
            try:
                await frame.keyboard.press("Enter")
                _log("按frame Enter搜索", "OK")
                clicked = True
            except Exception as e:
                log_error("frame Enter搜索失败", e)
                pass

        if not clicked:
            for sel in SEARCH_SELECTORS:
                try:
                    btn = frame.locator(sel).first
                    if await btn.count() > 0:
                        await btn.click(force=True, timeout=config.UI_ELEMENT_TIMEOUT_MS)
                        _log(f"点击搜索 ({sel[:30]}...)", "OK")
                        clicked = True
                        break
                except Exception as e:
                    log_error("点击搜索按钮失败", e)
                    continue

        if not clicked:
            try:
                result = await frame.evaluate("""() => {
                    let btns = document.querySelectorAll('button, .wui-button, [role="button"]');
                    for (let b of btns) {
                        let t = (b.innerText || '').trim();
                        if (t === '搜索' || t === '查询') { b.click(); return t; }
                    }
                    return null;
                }""")
                if result:
                    _log(f"JS点击搜索: {result}", "OK")
                    clicked = True
            except Exception as e:
                log_error("JS点击搜索失败", e)
                pass

        # 等待搜索结果
        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

        # 验证搜索结果行数
        try:
            row_count = await frame.evaluate("""() => {
                const cbs = document.querySelectorAll('input[type="checkbox"]');
                // 排除表头checkbox
                let dataCbs = 0;
                cbs.forEach(cb => {
                    const row = cb.closest('tbody tr, .fixedDataTableRowLayout_row');
                    if (row) dataCbs++;
                });
                return dataCbs || Math.max(0, cbs.length - 1);
            }""")
            if row_count == 1:
                _log("搜索精确命中1行 ✅ (精确期间生效)", "OK")
            elif row_count > 1:
                _log(f"搜索返回 {row_count} 行 (精确期间可能未生效，将逐行尝试)", "WARN")
            else:
                _log("搜索无结果 (0行)", "WARN")
        except Exception as e:
            log_error("验证搜索结果行数失败", e)
            pass

        return clicked


    async def _set_date_range(self, frame: Frame, start: str = "2026.01", end: str = "2026.06") -> bool:
        """设置BIP日期范围选择器为 start~end (如 2026.01~2026.06)

        BIP期间选择器是wui-datepicker，input有readonly属性。
        策略：用JS移除readonly → native setter设值 → 触发Vue组件change事件

        Args:
            frame: 凭证查询页面frame
            start: 起始期间，如"2026.01"
            end: 结束期间，如"2026.06"
        """
        _log(f"设置日期范围: {start} ~ {end}")
        try:
            js_result = await frame.evaluate("""(args) => {
                const startVal = args.start;
                const endVal = args.end;
                const results = [];

                // 找到期间从/至输入框
                const leftInput = document.querySelector('[fieldid*="rangeperiod_input_left"]') ||
                                  document.querySelector('[fieldid*="beginPeriod"]');
                const rightInput = document.querySelector('[fieldid*="rangeperiod_input_right"]') ||
                                   document.querySelector('[fieldid*="endPeriod"]');

                function setInputValue(el, val) {
                    if (!el) return {ok: false, error: 'el not found'};
                    const oldVal = el.value;
                    // 移除readonly
                    el.removeAttribute('readonly');
                    el.removeAttribute('disabled');
                    // native setter
                    let nativeSetter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value'
                    ).set;
                    nativeSetter.call(el, val);
                    // 触发事件
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    el.dispatchEvent(new Event('blur', {bubbles: true}));
                    // 触发Vue组件
                    let vueEl = el;
                    while (vueEl && !vueEl.__vue__) { vueEl = vueEl.parentElement; }
                    if (vueEl && vueEl.__vue__) {
                        const vm = vueEl.__vue__;
                        if (vm.currentValue !== undefined) vm.currentValue = val;
                        if (vm.value !== undefined) vm.value = val;
                        if (vm.$emit) { vm.$emit('input', val); vm.$emit('change', val); }
                    }
                    // 触发wui-picker
                    const pickerEl = el.closest('[class*="wui-picker"], [class*="wui-date"]');
                    if (pickerEl && pickerEl.__vue__) {
                        const pvm = pickerEl.__vue__;
                        if (pvm.$emit) { pvm.$emit('change', val); pvm.$emit('input', val); }
                    }
                    return {ok: true, oldVal: oldVal, newVal: el.value};
                }

                if (leftInput) results.push({side: 'left', ...setInputValue(leftInput, startVal)});
                if (rightInput) results.push({side: 'right', ...setInputValue(rightInput, endVal)});
                return results;
            }""", {"start": start, "end": end})

            if js_result:
                for r in js_result:
                    side = r.get('side', '?')
                    new_val = r.get('newVal', '?')
                    _log(f"期间{side}: 设置后值={new_val}", "OK" if new_val in (start, end) else "WARN")
                # 检查是否生效
                left_val = await frame.locator('[fieldid*="rangeperiod_input_left"]').first.input_value() if await frame.locator('[fieldid*="rangeperiod_input_left"]').first.count() > 0 else ""
                right_val = await frame.locator('[fieldid*="rangeperiod_input_right"]').first.input_value() if await frame.locator('[fieldid*="rangeperiod_input_right"]').first.count() > 0 else ""
                if left_val == start and right_val == end:
                    _log(f"✅ 日期范围设置成功: {start}~{end}", "OK")
                    return True
                else:
                    _log(f"日期范围设置后: left={left_val}, right={right_val}, 期望={start}~{end}", "WARN")
            else:
                _log("未找到期间输入框", "WARN")
        except Exception as e:
            _log(f"设置日期范围失败: {e}", "WARN")
        return False


    async def _set_page_size_5000(self, frame: Frame) -> bool:
        """设置BIP表格每页显示5000行，确保所有搜索结果都可见

        BIP表格的分页控件通常是一个下拉选择器，选项有10/20/50/100/500等。
        我们需要找到它并设置为最大值（或直接输入5000）。
        """
        _log("设置每页5000行...")
        try:
            # 策略1: 找到分页下拉框并选择最大值
            result = await frame.evaluate("""() => {
                // 查找分页相关元素
                const pageSizeSelectors = [
                    'select[class*="pagination"]',
                    'select[class*="pagesize"]',
                    '.wui-pagination select',
                    '.ant-select-selection',
                    '[class*="page-size"] select',
                    '[class*="pageSize"] select',
                    'select[fieldid*="pageSize"]',
                    '[fieldid*="pageSize"]',
                ];

                // 也查找含"条/页"文本的元素附近
                const allEls = document.querySelectorAll('*');
                const pageSizeEls = [];
                for (const el of allEls) {
                    const t = (el.innerText || '').trim();
                    if ((t.includes('条/页') || t.includes('条 / 页') || t.includes('per page')) 
                        && el.offsetWidth > 0 && el.offsetWidth < 200) {
                        pageSizeEls.push({
                            tag: el.tagName,
                            text: t.substring(0, 30),
                            cls: (el.className || '').toString().substring(0, 60),
                        });
                    }
                }

                // 查找select元素
                const selects = document.querySelectorAll('select');
                const selectInfo = [];
                selects.forEach(s => {
                    const opts = [];
                    s.querySelectorAll('option').forEach(o => opts.push(o.value));
                    selectInfo.push({
                        id: s.id,
                        cls: (s.className || '').toString().substring(0, 40),
                        options: opts,
                        currentValue: s.value,
                        visible: s.offsetWidth > 0,
                    });
                });

                return {pageSizeEls: pageSizeEls.slice(0, 5), selectInfo: selectInfo.slice(0, 10)};
            }""")

            if result:
                _log(f"分页元素: {result.get('pageSizeEls', [])}", "INFO")
                _log(f"Select元素: {result.get('selectInfo', [])}", "INFO")

            # 策略2: 直接通过JS找到分页select并设置最大值
            set_result = await frame.evaluate("""() => {
                // 找所有select，选options最多的那个（通常是分页）
                const selects = document.querySelectorAll('select');
                let targetSelect = null;
                let maxOptions = 0;
                for (const s of selects) {
                    if (s.offsetWidth === 0) continue;
                    const optCount = s.querySelectorAll('option').length;
                    if (optCount > maxOptions && optCount > 2) {
                        maxOptions = optCount;
                        targetSelect = s;
                    }
                }
                if (!targetSelect) return {error: 'no select found'};

                // 选择最大值的option
                const options = targetSelect.querySelectorAll('option');
                let maxVal = '0';
                let lastOption = null;
                for (const opt of options) {
                    const v = parseInt(opt.value) || parseInt(opt.text) || 0;
                    const currentMax = parseInt(maxVal) || 0;
                    if (v > currentMax) {
                        maxVal = opt.value || opt.text;
                        lastOption = opt;
                    }
                }
                if (lastOption) {
                    targetSelect.value = lastOption.value;
                    targetSelect.dispatchEvent(new Event('change', {bubbles: true}));
                    return {set: true, value: lastOption.value, text: lastOption.text};
                }
                return {error: 'no option to select'};
            }""")

            if set_result and set_result.get('set'):
                _log(f"✅ 分页设置为: {set_result.get('text', set_result.get('value'))}", "OK")
                await asyncio.sleep(config.UI_SHORT_WAIT)
                return True
            else:
                _log(f"分页设置结果: {set_result}", "WARN")

        except Exception as e:
            _log(f"设置分页失败: {e}", "WARN")
        return False


    async def _set_period_via_datepicker(self, frame: Frame, target_period: str) -> bool:
        """通过API拦截器注入精确期间过滤

        核心发现：BIP搜索API (mdf-node/uniform/bill/list) 的POST体中包含
        rangeperiod参数，格式为 "起始期,结束期,0"，如 "2024-11,2026-12,0" 表示全部期间。
        通过context.route()拦截该API，将rangeperiod修改为精确月份范围，
        如 "2026-03,2026-03,0" 即可只搜索2026年3月的凭证。

        Args:
            frame: 凭证查询页面frame
            target_period: 目标期间，如"2026-03"

        Returns:
            是否成功设置拦截器
        """
        parts = target_period.split("-")
        if len(parts) != 2:
            return False
        year = parts[0]
        month = parts[1].zfill(2)

        # 构造精确的rangeperiod值: "2026-03,2026-03,0"
        self._precise_rangeperiod = f"{year}-{month},{year}-{month},0"
        _log(f"设置期间过滤: {year}年{month}月 → rangeperiod={self._precise_rangeperiod}")

        # 保存期间过滤参数
        self._period_filter = f"{year}-{month}"
        self._period_filter_set = True

        # 注册route拦截器（只注册一次，期间值通过实例变量动态读取）
        if not self._search_interceptor_registered and self.context:
            try:
                async def _intercept_search(route):
                    """拦截BIP搜索API，修改rangeperiod为精确月份"""
                    try:
                        post_data = route.request.post_data
                        if post_data and "rangeperiod" in post_data and self._precise_rangeperiod:
                            try:
                                data = json.loads(post_data)
                                commonVOs = data.get("condition", {}).get("commonVOs", [])
                                for vo in commonVOs:
                                    if vo.get("itemName") == "rangeperiod":
                                        old_val = vo.get("value1", "")
                                        vo["value1"] = self._precise_rangeperiod
                                        _log(f"🔄 拦截搜索API: rangeperiod {old_val!r} → {self._precise_rangeperiod!r}", "OK")
                                        break
                                modified_data = json.dumps(data, ensure_ascii=False)
                                await route.continue_(post_data=modified_data)
                                return
                            except json.JSONDecodeError:
                                pass
                        # 不需要修改的请求直接放行
                        await route.continue_()
                    except Exception as e:
                        _log(f"搜索API拦截异常: {e}", "WARN")
                        try:
                            await route.continue_()
                        except Exception as e:
                            log_error("搜索API路由继续失败", e)
                            pass

                await self.context.route("**/mdf-node/uniform/bill/list**", _intercept_search)
                self._search_route_handler = _intercept_search
                self._search_interceptor_registered = True
                _log("✅ 搜索API期间拦截器已注册(route模式)", "OK")
            except Exception as e:
                _log(f"注册搜索API拦截器失败: {e}", "WARN")

        return True


