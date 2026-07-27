"""BIP 凭证打印 - 打印方法（打印+PDF提取+行选择+断点续打）"""
from __future__ import annotations

import asyncio
import re
import shutil
import time
import traceback
from pathlib import Path
from typing import Optional

import fitz  # PyMuPDF - 用于批次PDF页面提取
from playwright.async_api import (
    Page,
    Frame,
)

import config
from bip_printer.models import VoucherRecord, BOOK_SHORT_MAP as _BOOK_SHORT_MAP
from bip_printer.constants import (
    PRINT_SELECTORS,
    BIP_PAGE_LIMIT,
    SLEEP_AFTER_PAGE_TURN,
    SLEEP_AFTER_SEARCH,
    SLEEP_AFTER_PRINT_CLICK,
    SLEEP_AFTER_SELECT_ALL,
    BATCH_PDF_TIMEOUT_MIN,
    BATCH_PDF_TIMEOUT_PER_VOUCHER,
    DISK_SPACE_WARN_BYTES,
    DISK_SPACE_CRITICAL_BYTES,
    PDF_DOWNLOAD_TIMEOUT_S,
    PAGE_NAVIGATE_WAIT_S,
    BATCH_PRINT_WAIT_S,
    SINGLE_VOUCHER_MAX_RETRIES,
)
from bip_printer.utils import (
    extract_number as _extract_number,
    verify_pdf_content as _verify_pdf_content,
    log as _log,
)

OUTPUT_DIR = config.OUTPUT_DIR
MATCH_FILE = config.V2_MATCH_FILE
PDF_DIR = config.BIP_PDF_DIR

# 凭证数据加载（薄壳委托给 utils，避免循环导入）
def _load_matched_vouchers():
    from bip_printer.utils import load_matched_vouchers
    return load_matched_vouchers(MATCH_FILE)

class BIPPrintingMixin:
    """BIP 凭证打印 - 打印方法（打印+PDF提取+行选择+断点续打）"""

    async def _click_header_checkbox(self, frame: Frame) -> bool:
        """点击表头checkbox全选所有搜索结果行

        BIP的fixedDataTable虚拟化渲染导致不在视口内的行没有checkbox。
        策略：先滚动表格渲染所有行，再点击header_checkbox全选。

        Args:
            frame: 凭证查询页面frame

        Returns:
            是否成功点击全选
        """
        _log("点击表头checkbox全选...")

        # 先取消所有已勾选
        try:
            await frame.evaluate("""() => {
                document.querySelectorAll('input[type="checkbox"]:checked').forEach(cb => cb.click());
            }""")
            await asyncio.sleep(0.3)
        except Exception:
            pass

        # 隐藏浮层
        await self._hide_col_float(frame)
        await asyncio.sleep(0.2)

        # ── 关键步骤：滚动表格，强制渲染所有虚拟化行 ──
        try:
            scroll_result = await frame.evaluate("""() => {
                const rowsContainer = document.querySelector('.fixedDataTableLayout_rowsContainer');
                if (!rowsContainer) return {scrolled: false, error: 'no rowsContainer'};

                // 查找内部可滚动的容器
                const scrollable = rowsContainer.querySelector('.public_fixedDataTable_scrollbarSpacer, .fixedDataTableLayout_topShadow, [class*="scrollbarSpacer"]')
                    || rowsContainer;

                // 方法1: 触发wheel事件模拟滚动
                const scrollHeight = rowsContainer.scrollHeight || 0;
                const clientHeight = rowsContainer.clientHeight || 0;

                // 先滚动到底部，再滚回顶部，确保所有行都被渲染过
                let maxScroll = scrollHeight - clientHeight;
                if (maxScroll > 0) {
                    // 分段滚动，每段触发虚拟化渲染
                    const step = clientHeight || 200;
                    for (let pos = 0; pos <= maxScroll; pos += step) {
                        rowsContainer.scrollTop = pos;
                        rowsContainer.dispatchEvent(new Event('scroll', {bubbles: true}));
                    }
                    // 滚回顶部
                    rowsContainer.scrollTop = 0;
                    rowsContainer.dispatchEvent(new Event('scroll', {bubbles: true}));
                }

                // 方法2: 也尝试触发window级别scroll
                const body = document.body;
                const bodyMax = body.scrollHeight - body.clientHeight;
                if (bodyMax > 0) {
                    for (let pos = 0; pos <= bodyMax; pos += 200) {
                        body.scrollTop = pos;
                    }
                    body.scrollTop = 0;
                }

                // 统计渲染后的checkbox数量
                const cbs = document.querySelectorAll('input[type="checkbox"]');
                return {scrolled: true, scrollHeight, clientHeight, checkboxCount: cbs.length};
            }""")
            if scroll_result and scroll_result.get('scrolled'):
                _log(f"表格滚动完成: scrollHeight={scroll_result.get('scrollHeight',0)}, checkboxes={scroll_result.get('checkboxCount',0)}", "INFO")
                await asyncio.sleep(0.5)  # 等待Vue渲染
        except Exception as e:
            _log(f"表格滚动失败: {e}", "WARN")

        # 策略1: Playwright locator点击header_checkbox
        header_cb_selectors = [
            '[fieldid="bd_voucherlist|checkbox|header_checkbox"]',
            '[fieldid*="checkbox|header"]',
            '[fieldid*="header_checkbox"]',
        ]
        for sel in header_cb_selectors:
            try:
                cb = frame.locator(sel).first
                if await cb.is_visible(timeout=3000):
                    await cb.click(force=True, timeout=5000)
                    _log(f"✅ 全选成功 (Playwright: {sel[:50]})", "OK")
                    await asyncio.sleep(0.5)
                    return True
            except Exception:
                continue

        # 策略2: JS点击第一个checkbox（通常是header）
        try:
            js_result = await frame.evaluate("""() => {
                const cbs = document.querySelectorAll('input[type="checkbox"]');
                if (cbs.length > 0) {
                    cbs[0].click();
                    return {clicked: true, total: cbs.length};
                }
                return {clicked: false, total: 0};
            }""")
            if js_result and js_result.get('clicked'):
                _log(f"✅ 全选成功 (JS: 第1个checkbox, 共{js_result.get('total',0)}个checkbox)", "OK")
                await asyncio.sleep(0.5)
                return True
        except Exception as e:
            _log(f"JS全选失败: {e}", "WARN")

        # 策略3: 用label/div包裹的checkbox点击
        try:
            js_result2 = await frame.evaluate("""() => {
                // 查找包含"全选"文本的checkbox或附近元素
                const allEls = document.querySelectorAll('[fieldid*="checkbox"]');
                for (const el of allEls) {
                    const fid = el.getAttribute('fieldid') || '';
                    if (fid.includes('header')) {
                        // 尝试点击父元素或label
                        const parent = el.closest('label, .wui-checkbox, [class*="checkbox"]');
                        if (parent) { parent.click(); return {clicked: true, via: 'parent'}; }
                        el.click();
                        return {clicked: true, via: 'self'};
                    }
                }
                return {clicked: false};
            }""")
            if js_result2 and js_result2.get('clicked'):
                _log(f"✅ 全选成功 (label点击, via={js_result2.get('via')})", "OK")
                await asyncio.sleep(0.5)
                return True
        except Exception as e:
            _log(f"label全选失败: {e}", "WARN")

        _log("无法点击全选checkbox", "ERROR")
        return False


    def _extract_target_page(
        self,
        pdf_bytes: bytes,
        target_period: str,
        target_voucher_no: str,
        target_book_short: str,
        save_path: Path,
    ) -> dict:
        """从多页PDF中提取匹配目标期间+凭证号+账簿的页面

        当BIP打印多行凭证时，生成的PDF包含多页。
        此方法逐页扫描，用3D匹配（期间+凭证号+账簿）定位目标页，
        只保存匹配的页面。

        Args:
            pdf_bytes: 原始PDF字节数据
            target_period: 目标期间，如"2026-01"
            target_voucher_no: 目标凭证号，如"记-5"
            target_book_short: 目标账簿简称，如"金湾"
            save_path: 保存路径

        Returns:
            dict: {"success": bool, "pages_total": int, "pages_matched": int,
                   "actual_period": str, "actual_voucher_no": str, "actual_book_short": str,
                   "error": str}
        """
        result = {
            "success": False,
            "pages_total": 0,
            "pages_matched": 0,
            "actual_period": "",
            "actual_voucher_no": "",
            "actual_book_short": "",
            "error": "",
        }

        try:
            import fitz as _fitz
        except ImportError:
            # 没有fitz，直接保存原始PDF
            save_path.write_bytes(pdf_bytes)
            result["error"] = "PyMuPDF未安装，无法提取目标页"
            result["success"] = True  # 降级：保存全部页面
            return result

        try:
            import io
            doc = _fitz.open(stream=pdf_bytes, filetype="pdf")
            result["pages_total"] = doc.page_count

            if doc.page_count == 0:
                doc.close()
                result["error"] = "PDF无页面"
                return result

            # 构建匹配变体
            period_variants = [target_period]
            if "-" in target_period:
                period_variants.append(target_period.replace("-", "/"))
                period_variants.append(target_period.replace("-0", "-"))

            voucher_num = _extract_number(target_voucher_no)  # "5" from "记-5"
            voucher_patterns = [
                f"记{voucher_num}号凭证",  # BIP标准格式
                f"记-{voucher_num}",        # 备选格式
                f"记_{voucher_num}",        # 备选格式
            ]

            # 逐页3D匹配
            matched_pages = []
            for pi in range(doc.page_count):
                page_text = doc[pi].get_text()

                # 检查是否包含凭证内容
                if "记账凭证" not in page_text and "凭证号" not in page_text:
                    continue

                # 3D匹配：期间 + 凭证号 + 账簿
                period_ok = any(pv in page_text for pv in period_variants)
                voucher_ok = any(vp in page_text for vp in voucher_patterns)
                book_ok = target_book_short in page_text or any(
                    full_name in page_text
                    for full_name, short in _BOOK_SHORT_MAP.items()
                    if short == target_book_short
                )

                if period_ok and voucher_ok and book_ok:
                    matched_pages.append(pi)
                    _log(f"  页{pi+1}/{doc.page_count}: ✅ 3D匹配通过", "OK")
                else:
                    # 记录不匹配原因（调试用）
                    reasons = []
                    if not period_ok:
                        reasons.append("期间不匹配")
                    if not voucher_ok:
                        reasons.append("凭证号不匹配")
                    if not book_ok:
                        reasons.append("账簿不匹配")
                    _log(f"  页{pi+1}/{doc.page_count}: 跳过 ({', '.join(reasons)})", "INFO")

            result["pages_matched"] = len(matched_pages)

            if matched_pages:
                # 提取匹配的页面
                if len(matched_pages) == doc.page_count:
                    # 全部匹配，直接保存
                    doc.save(str(save_path), deflate=True, garbage=3)
                    doc.close()
                else:
                    # 只保存匹配的页面
                    new_doc = _fitz.open()
                    for pi in matched_pages:
                        new_doc.insert_pdf(doc, from_page=pi, to_page=pi)
                    new_doc.save(str(save_path), deflate=True, garbage=3)
                    new_doc.close()
                    doc.close()

                # 从匹配页面提取实际值（用于返回）
                try:
                    verify_doc = _fitz.open(str(save_path))
                    all_text = ""
                    for pi in range(verify_doc.page_count):
                        all_text += verify_doc[pi].get_text() + "\n"
                    verify_doc.close()

                    # 提取实际期间
                    period_match = re.search(r"(20\d{2})/(\d{2})/\d{2}", all_text)
                    if period_match:
                        result["actual_period"] = f"{period_match.group(1)}-{period_match.group(2)}"
                    # 提取实际凭证号
                    vno_match = re.search(r"记(\d+)号凭证", all_text)
                    if vno_match:
                        result["actual_voucher_no"] = f"记-{vno_match.group(1)}"
                    # 提取实际账簿
                    book_match = re.search(r"核算单位[：:]\s*(.+?)(?:\n|$)", all_text)
                    if book_match:
                        result["actual_book_short"] = _BOOK_SHORT_MAP.get(
                            book_match.group(1).strip(), book_match.group(1).strip()[:10]
                        )
                except Exception:
                    pass

                result["success"] = True
                _log(f"✅ 提取目标页: {save_path.name} (从{result['pages_total']}页中提取{len(matched_pages)}页)", "OK")
            else:
                # 无匹配页 - 降级保存全部（可能日期格式不同）
                doc.save(str(save_path), deflate=True, garbage=3)
                doc.close()
                result["success"] = True
                result["error"] = f"未找到3D匹配页，保留全部{result['pages_total']}页(降级)"
                _log(f"⚠️ 未找到3D匹配页，保留全部{result['pages_total']}页: {save_path.name}", "WARN")

        except Exception as e:
            result["error"] = f"PDF处理失败: {e}"
            # 降级：直接保存原始bytes
            try:
                save_path.write_bytes(pdf_bytes)
                result["success"] = True
            except Exception:
                result["success"] = False
            _log(f"PDF提取异常: {e}", "ERROR")

        return result


    async def print_voucher(self, frame: Frame, page: Page, save_name: str, target_period: str = "", voucher: Optional[VoucherRecord] = None) -> bool:
        """全选搜索结果→打印→从多页PDF提取目标页

        新策略（绕过fixedDataTable虚拟化问题）：
          1. 点击header_checkbox全选所有搜索结果行
          2. 点击打印 → BIP生成多页PDF
          3. 用PyMuPDF逐页3D匹配（期间+凭证号+账簿）
          4. 只保存匹配的页面

        Args:
            frame: 凭证查询页面的frame
            page: 凭证查询页面的page
            save_name: 保存文件名
            target_period: 目标期间(如"2026-01")
            voucher: 凭证记录(用于3D验证)
        """
        pdf_path = PDF_DIR / f"{save_name}.pdf"

        # 断点续打：3D验证已存在的PDF
        if pdf_path.exists() and pdf_path.stat().st_size > 1000:
            verify = _verify_pdf_content(
                pdf_path, expected_period=target_period,
                expected_voucher_no=voucher.voucher_no if voucher else "",
                expected_book_short=voucher.book_short if voucher else "",
            )
            if verify["valid"]:
                _log(f"已存在(3D验证通过): {pdf_path.name}", "SKIP")
                return True
            else:
                _log(f"已存在但3D不通过: {verify['error']}, 重新打印", "WARN")
                pdf_path.unlink()

        # ── 步骤1: 注册PDF拦截器 ──
        pdf_captured = asyncio.Event()
        captured_pdf_bytes_holder = []

        async def _intercept_pdf(route):
            try:
                response = await route.fetch()
                body = await response.body()
                content_type = response.headers.get("content-type", "")
                # 严格匹配：只拦截PDF类型的响应
                if "application/pdf" in content_type and len(body) > 500:
                    captured_pdf_bytes_holder.append(body)
                    _log(f"拦截PDF: {len(body)} bytes (type={content_type[:40]})", "OK")
                    pdf_captured.set()
                await route.fulfill(response=response, body=body)
            except Exception:
                try:
                    await route.continue_()
                except Exception:
                    pass

        # 注册多个PDF URL模式（BIP可能走不同的PDF生成路径）
        # 注意：不要拦截getPreview页面URL本身，否则会破坏预览页面加载！
        pdf_route_patterns = [
            "**/u8cprint/styletemplate/getPdfContent**",
            "**/iuap-print-pdf/pdf/print**",
        ]
        route_registered = False
        for pattern in pdf_route_patterns:
            try:
                await self.context.route(pattern, _intercept_pdf)
                route_registered = True
            except Exception as e:
                _log(f"注册PDF拦截器({pattern[:40]}...)失败: {e}", "WARN")

        # ── 步骤2: 勾选搜索结果行 ──
        # 策略A: header_checkbox全选（批量模式）
        select_ok = await self._click_header_checkbox(frame)
        if not select_ok:
            # 策略B: 逐行勾选——搜索凭证号后通常只有1行，直接勾选当行
            _log("header_checkbox全选失败，尝试逐行勾选...", "WARN")
            try:
                row_checked = await frame.evaluate("""() => {
                    const rows = document.querySelectorAll('[role="row"], .fixedDataTableLayout_rowWrapper, tr');
                    for (const r of rows) {
                        if (r.querySelector('[fieldid*="checkbox"]')) {
                            const cb = r.querySelector('input[type="checkbox"]');
                            if (cb && !cb.checked) { cb.click(); return true; }
                        }
                    }
                    return false;
                }""")
                if row_checked:
                    _log("逐行勾选成功", "OK")
                    select_ok = True
            except Exception:
                pass
        if not select_ok:
            _log("勾选失败，尝试继续打印（可能只有1行且已默认选中）...", "WARN")

        await asyncio.sleep(0.5)

        # ── 步骤2.5: 关闭可能遮挡打印按钮的弹窗/浮层 ──
        await self._hide_col_float(frame)
        await self._close_all_popups(page)
        await asyncio.sleep(0.3)

        # ── 步骤2.6: 等待BIP内部状态更新（勾选后需要时间让打印按按钮变为可用）──
        await asyncio.sleep(2)

        # ── 步骤3: 点击打印（多策略+确认对话框处理） ──
        print_btn_clicked = False

        # 先检查打印按钮状态
        try:
            btn_state = await frame.evaluate("""() => {
                const btn = document.querySelector('[fieldid="bd_voucherlist|AcPrintOp_btn"]') ||
                           document.querySelector('#dropdownbuttonAcPrintOp') ||
                           document.querySelector('[fieldid*="AcPrintOp"]');
                if (!btn) return {found: false};
                const r = btn.getBoundingClientRect();
                const disabled = btn.disabled || btn.classList.contains('disabled') ||
                                btn.getAttribute('aria-disabled') === 'true';
                return {
                    found: true,
                    text: (btn.innerText || '').trim(),
                    disabled: disabled,
                    visible: r.width > 0 && r.height > 0,
                    x: Math.round(r.x + r.width/2),
                    y: Math.round(r.y + r.height/2),
                };
            }""")
            if btn_state:
                _log(f"打印按钮: found={btn_state.get('found')}, disabled={btn_state.get('disabled')}, "
                     f"visible={btn_state.get('visible')}, pos=({btn_state.get('x',0)},{btn_state.get('y',0)})", "INFO")
        except Exception:
            pass

        # 策略1: JS dispatchEvent直接触发（最可靠，绕过所有遮挡）
        try:
            js_click_result = await frame.evaluate("""() => {
                const btn = document.querySelector('[fieldid="bd_voucherlist|AcPrintOp_btn"]') ||
                           document.querySelector('#dropdownbuttonAcPrintOp') ||
                           document.querySelector('[fieldid*="AcPrintOp"]');
                if (!btn) return {clicked: false, reason: 'not found'};
                // 用dispatchEvent触发，确保Vue组件收到事件
                btn.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true}));
                btn.dispatchEvent(new MouseEvent('mouseup', {bubbles: true, cancelable: true}));
                btn.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
                return {clicked: true, text: (btn.innerText || '').trim()};
            }""")
            if js_click_result and js_click_result.get("clicked"):
                _log(f"JS点击打印: {js_click_result.get('text','?')}", "OK")
                print_btn_clicked = True
        except Exception as e:
            _log(f"JS点击打印失败: {e}", "WARN")

        # 策略2: Playwright locator点击（备用）
        if not print_btn_clicked:
            for sel in PRINT_SELECTORS:
                try:
                    btn = frame.locator(sel).first
                    if await btn.count() > 0:
                        await btn.click(force=True, timeout=5000)
                        _log(f"Playwright点击打印", "OK")
                        print_btn_clicked = True
                        break
                except Exception:
                    continue

        # 策略3: 备用选择器
        if not print_btn_clicked:
            for sel in ['#dropdownbuttonAcPrintOp', '[fieldid*="AcPrintOp"]',
                        'button:has-text("打印")', '.wui-button:has-text("打印")']:
                try:
                    btn = frame.locator(sel).first
                    if await btn.is_visible(timeout=2000):
                        await btn.click(force=True)
                        print_btn_clicked = True
                        break
                except Exception:
                    continue
        if not print_btn_clicked:
            _log("未找到打印按钮", "ERROR")
            if route_registered:
                for pattern in pdf_route_patterns:
                    try:
                        await self.context.unroute(pattern)
                    except Exception:
                        pass
            return False

        # 点击打印后，在所有frame中检查并处理可能的确认对话框
        # BIP可能在任意frame中弹出"已打印N次，是否继续"等确认框
        await asyncio.sleep(2)  # 缩短：原5s→2s，BIP打印对话框通常1-2s出现
        dialog_found = False
        for pg in self.context.pages:
            if "about:blank" in (pg.url or "") or "cas/login" in (pg.url or ""):
                continue
            for fr in pg.frames:
                try:
                    dialog_handled = await fr.evaluate("""() => {
                        // 查找并点击确认/确定按钮（BIP打印确认对话框）
                        const btns = document.querySelectorAll('button, .wui-button, [role="button"], a.wui-btn');
                        for (const b of btns) {
                            const t = (b.innerText || '').trim();
                            if ((t === '确定' || t === '确认' || t === '是' || t === 'OK' || t === '继续') && b.offsetParent !== null) {
                                const r = b.getBoundingClientRect();
                                if (r.width > 0 && r.height > 0) {
                                    b.click();
                                    return {clicked: true, text: t};
                                }
                            }
                        }
                        return {clicked: false};
                    }""")
                    if dialog_handled and dialog_handled.get("clicked"):
                        _log(f"处理打印确认对话框: {dialog_handled['text']}", "OK")
                        dialog_found = True
                        await asyncio.sleep(1)
                        break
                except Exception:
                    continue
            if dialog_found:
                break

        # ── 步骤4: 等待打印预览+PDF（带重试点击打印） ──
        # 添加请求诊断：记录打印后的所有POST请求
        _print_diag_requests = []
        def _on_print_request(request):
            if request.method == "POST":
                url = request.url
                if any(kw in url for kw in ["print", "pdf", "cache", "checkBill", "template"]):
                    _print_diag_requests.append(f"{request.method} {url[:100]}")

        for pg in self.context.pages:
            try:
                pg.on("request", _on_print_request)
            except Exception:
                pass

        preview_page = None
        for wait in range(20):
            await asyncio.sleep(1)
            for pg in self.context.pages:
                if "getPreview" in (pg.url or "") or "printdesign" in (pg.url or ""):
                    preview_page = pg
                    break
            if preview_page:
                break
            # 3s后还没出预览→重试点击打印
            if wait == 3:
                if _print_diag_requests:
                    _log(f"打印后请求: {len(_print_diag_requests)}个", "INFO")
                else:
                    _log("3s内无打印请求，快速重试...", "WARN")
                # 关闭弹窗+处理确认对话框
                await self._close_all_popups(page)
                await asyncio.sleep(0.3)
                try:
                    dialog_handled = await frame.evaluate("""() => {
                        const btns = document.querySelectorAll('button, .wui-button, [role="button"], a.wui-btn');
                        for (const b of btns) {
                            const t = (b.innerText || '').trim();
                            if ((t === '确定' || t === '确认' || t === '是' || t === 'OK' || t === '继续') && b.offsetParent !== null) {
                                const r = b.getBoundingClientRect();
                                if (r.width > 0 && r.height > 0) { b.click(); return {clicked: true, text: t}; }
                            }
                        }
                        return {clicked: false};
                    }""")
                    if dialog_handled and dialog_handled.get("clicked"):
                        _log(f"处理确认对话框: {dialog_handled['text']}", "OK")
                except Exception:
                    pass
                # 用Playwright重试点击
                for sel in PRINT_SELECTORS:
                    try:
                        btn = frame.locator(sel).first
                        if await btn.count() > 0:
                            await btn.click(force=True, timeout=3000)
                            _log("Playwright重试点击打印", "OK")
                            break
                    except Exception:
                        continue
            # 8s后再次JS重试
            if wait == 8:
                _log("8s后JS重试...", "WARN")
                try:
                    await frame.evaluate("""() => {
                        const btn = document.querySelector('[fieldid="bd_voucherlist|AcPrintOp_btn"]');
                        if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
                    }""")
                except Exception:
                    pass
            # 15s后最终重试：关闭残留tab + 清空checkbox + 重新勾选 + 重新点击打印
            if wait == 15 and not preview_page:
                _log("15s后最终重试：关闭残留tab+重新勾选+打印...", "WARN")
                try:
                    # 关闭可能残留的预览tab
                    for pg in self.context.pages:
                        if pg != page and ("getPreview" in (pg.url or "") or "printdesign" in (pg.url or "")):
                            await pg.close()
                            _log("关闭残留预览tab", "OK")
                except Exception:
                    pass
                try:
                    # 清空checkbox再重新勾选
                    header_cb = frame.locator('[fieldid="bd_voucherlist|checkbox|header_checkbox"]').first
                    if await header_cb.count() > 0:
                        await header_cb.click(force=True, timeout=2000)
                        await asyncio.sleep(0.5)
                        await header_cb.click(force=True, timeout=2000)
                        await asyncio.sleep(0.5)
                except Exception:
                    pass
                try:
                    await frame.evaluate("""() => {
                        const btn = document.querySelector('[fieldid="bd_voucherlist|AcPrintOp_btn"]');
                        if (btn) { btn.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true})); return true; }
                        return false;
                    }""")
                except Exception:
                    pass

        try:
            await asyncio.wait_for(pdf_captured.wait(), timeout=PDF_DOWNLOAD_TIMEOUT_S)  # 等待PDF下载
        except asyncio.TimeoutError:
            _log(f"PDF拦截/下载超时({PDF_DOWNLOAD_TIMEOUT_S}s)，尝试点击预览页下载按钮...", "WARN")
            # 关键修复：在预览页面中点击"下载"按钮触发PDF下载
            if preview_page:
                try:
                    download_clicked = await preview_page.evaluate("""() => {
                        const btns = document.querySelectorAll('button, .wui-button, a, [role="button"], .btn');
                        for (const b of btns) {
                            const t = (b.innerText || b.textContent || '').trim();
                            if (t.includes('下载') || t.includes('Download') || t.includes('保存')) {
                                b.click();
                                return {clicked: true, text: t};
                            }
                        }
                        return {clicked: false};
                    }""")
                    if download_clicked and download_clicked.get("clicked"):
                        _log(f"点击下载按钮: {download_clicked['text']}", "OK")
                        # 等下载触发
                        try:
                            await asyncio.wait_for(pdf_captured.wait(), timeout=30)
                        except asyncio.TimeoutError:
                            pass
                except Exception:
                    pass
            # 尝试从预览页面直接获取PDF
            if preview_page:
                _log("尝试从预览页面获取PDF...", "WARN")
                try:
                    # 预览页面可能已经加载了PDF，尝试从URL获取
                    preview_url = preview_page.url or ""
                    if "getPdfContent" in preview_url or "getPreview" in preview_url:
                        resp = await preview_page.request.get(preview_url)
                        if resp.ok:
                            body = await resp.body()
                            if len(body) > 500:
                                captured_pdf_bytes_holder.append(body)
                                _log(f"从预览页面获取PDF: {len(body)} bytes", "OK")
                                pdf_captured.set()
                except Exception as e:
                    _log(f"从预览页面获取PDF失败: {e}", "WARN")

                # 备用方案：在预览页面的iframe中查找PDF
                if not captured_pdf_bytes_holder:
                    try:
                        for fr in preview_page.frames:
                            fr_url = fr.url or ""
                            if "getPdfContent" in fr_url or "pdf" in fr_url.lower():
                                resp = await preview_page.request.get(fr_url)
                                if resp.ok:
                                    body = await resp.body()
                                    if len(body) > 500:
                                        captured_pdf_bytes_holder.append(body)
                                        _log(f"从iframe获取PDF: {len(body)} bytes", "OK")
                                        pdf_captured.set()
                                        break
                    except Exception as e2:
                        _log(f"从iframe获取PDF失败: {e2}", "WARN")

                try:
                    await preview_page.close()
                except Exception:
                    pass
            if route_registered:
                for pattern in pdf_route_patterns:
                    try:
                        await self.context.unroute(pattern)
                    except Exception:
                        pass
            if not captured_pdf_bytes_holder:
                return False

        # ── 步骤5: 从多页PDF中提取目标页 ──
        saved = False
        if captured_pdf_bytes_holder and len(captured_pdf_bytes_holder[-1]) > 500:
            pdf_bytes = captured_pdf_bytes_holder[-1]
            _log(f"捕获PDF: {len(pdf_bytes)//1024}KB", "OK")

            # 用3D匹配提取目标页
            extract_result = self._extract_target_page(
                pdf_bytes=pdf_bytes,
                target_period=target_period,
                target_voucher_no=voucher.voucher_no if voucher else "",
                target_book_short=voucher.book_short if voucher else "",
                save_path=pdf_path,
            )

            if extract_result["success"]:
                if extract_result["pages_matched"] > 0:
                    _log(f"✅ 3D提取成功: 期间={extract_result['actual_period']}, "
                         f"凭证号={extract_result['actual_voucher_no']}, "
                         f"账簿={extract_result['actual_book_short']}, "
                         f"匹配{extract_result['pages_matched']}/{extract_result['pages_total']}页", "OK")
                    saved = True
                else:
                    # 降级：保存了全部页面，做最终验证
                    _log(f"⚠️ 降级保存全部{extract_result['pages_total']}页: {extract_result['error']}", "WARN")
                    # 对降级保存的PDF做3D验证
                    verify = _verify_pdf_content(
                        pdf_path, expected_period=target_period,
                        expected_voucher_no=voucher.voucher_no if voucher else "",
                        expected_book_short=voucher.book_short if voucher else "",
                    )
                    if verify["valid"]:
                        _log(f"✅ 降级PDF 3D验证通过", "OK")
                        saved = True
                    else:
                        _log(f"降级PDF 3D验证失败: {verify['error']}", "ERROR")
                        debug_path = PDF_DIR / f"{save_name}_mismatch.pdf"
                        try:
                            pdf_path.rename(debug_path)
                        except Exception:
                            pass
                        saved = False
            else:
                _log(f"PDF提取失败: {extract_result['error']}", "ERROR")
                saved = False
        else:
            _log("未捕获到PDF数据", "ERROR")

        if preview_page:
            try:
                await preview_page.close()
            except Exception:
                pass
        if route_registered:
            for pattern in pdf_route_patterns:
                try:
                    await self.context.unroute(pattern)
                except Exception:
                    pass

        if not saved:
            _log("PDF保存失败", "ERROR")
            return False

        return True


    async def process_single_voucher(self, voucher: VoucherRecord) -> bool:
        """处理单个凭证的完整流程（含搜索重试）"""
        save_name = voucher.save_name
        legacy_name = voucher.legacy_save_name
        pdf_path = PDF_DIR / f"{save_name}.pdf"
        legacy_path = PDF_DIR / f"{legacy_name}.pdf"

        # 断点续打：检查已存在且内容正确（期间+凭证号+账簿三维验证）
        for check_path in [pdf_path, legacy_path]:
            if check_path.exists() and check_path.stat().st_size > 1000:
                verify = _verify_pdf_content(
                    check_path,
                    expected_period=voucher.period,
                    expected_voucher_no=voucher.voucher_no,
                    expected_book_short=voucher.book_short,
                )
                if verify["valid"]:
                    if check_path != pdf_path:
                        try:
                            check_path.rename(pdf_path)
                            _log(f"重命名: {check_path.name} → {pdf_path.name}", "OK")
                        except Exception:
                            pass
                    _log(f"已存在(期间+凭证号+账簿全部正确): {pdf_path.name}", "SKIP")
                    return True
                elif verify["has_voucher"]:
                    _log(f"已存在但内容不匹配: {verify['error']}, 重新打印", "WARN")
                    check_path.unlink()
                else:
                    _log(f"已存在但内容为空查询页，重新打印", "WARN")
                    check_path.unlink()

        print(f"\n{'─' * 70}")
        print(f"处理: {voucher.period} #{voucher.voucher_no}")
        print(f"{'─' * 70}")

        # 搜索+打印，最多重试N次
        for attempt in range(SINGLE_VOUCHER_MAX_RETRIES):
            # 获取当前frame（每次重试都刷新）
            self._frame_cache = None
            self._frame_cache_page = None
            frame, page = await self.get_voucher_frame()
            if not frame or not page:
                _log("未找到凭证查询页面", "ERROR")
                await asyncio.sleep(1)
                continue

            # 清空凭证号输入框（避免残留上一次搜索的值）
            try:
                billcode_inp = frame.locator('[fieldid="bd_voucherlist|billcode"]').first
                if await billcode_inp.is_visible(timeout=2000):
                    await billcode_inp.click(force=True)
                    await asyncio.sleep(0.1)
                    # 三击全选然后删除
                    await billcode_inp.click(click_count=3)
                    await asyncio.sleep(0.1)
                    await billcode_inp.press("Backspace")
                    await asyncio.sleep(0.1)
                    # 确认清空
                    current_val = await billcode_inp.input_value()
                    if current_val:
                        await billcode_inp.fill("")
                        _log(f"清空凭证号输入框(残留: '{current_val}')", "INFO")
            except Exception:
                pass

            # 搜索凭证（传入目标期间，优先设置具体期间再搜索）
            if not await self.search_voucher(frame, voucher.voucher_no, target_period=voucher.period):
                _log("搜索凭证失败", "ERROR")
                await asyncio.sleep(1)
                continue

            # 检查搜索结果是否有数据
            await asyncio.sleep(1)
            try:
                # 检查checkbox数量来判断搜索结果
                cb_count = await frame.evaluate("""() => {
                    const cbs = document.querySelectorAll('input[type="checkbox"]');
                    return Math.max(0, cbs.length - 1);  // 减去header checkbox
                }""")
                if cb_count <= 0:
                    _log(f"搜索无结果 (0行, 尝试 {attempt+1}/3)", "WARN")
                    if attempt < 2:
                        await self._close_all_popups(page)
                        await asyncio.sleep(5)
                        continue
                    else:
                        _log("搜索3次均无结果，跳过此凭证", "ERROR")
                        return False
                else:
                    _log(f"搜索返回 {cb_count} 行", "OK")
            except Exception:
                pass

            # 打印凭证（全选→打印→从多页PDF提取目标页）
            result = await self.print_voucher(frame, page, save_name, target_period=voucher.period, voucher=voucher)

            # 关闭弹窗，为下一次搜索做准备
            await self._close_all_popups(page)
            await asyncio.sleep(1)

            return result

        return False

    # ── 分页导航辅助 ──

    async def _get_pagination_info(self, frame: Frame) -> dict:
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
        except Exception:
            return {"totalRows": 0, "currentPageRows": 0, "totalPages": 1}

    async def _goto_next_page(self, frame: Frame) -> str:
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

    # ── 主流程：打印所有凭证 ──

    async def _process_period_batch(self, frame, page, vouchers: list, period: str, book_key: str) -> dict:
        """🚀 批量处理：一个期间的所有凭证 → 一次搜索 + 一次打印 → 多页PDF中提取各凭证页。
        
        比逐凭证处理快 10-20 倍（省去 N-1 次搜索+打印+下载）。"""
        result = {"success": 0, "failed": 0, "skipped": 0}
        
        # 0. 磁盘空间检查
        disk_free = shutil.disk_usage(str(PDF_DIR)).free
        if disk_free < DISK_SPACE_CRITICAL_BYTES:
            raise RuntimeError(
                f"磁盘剩余空间不足 ({disk_free // 1024 // 1024}MB < 100MB)，无法继续打印")
        if disk_free < DISK_SPACE_WARN_BYTES:
            _log(f"⚠️ 磁盘剩余空间较低: {disk_free // 1024 // 1024}MB < 500MB", "WARN")
        
        # 1. 筛选出缺失的凭证
        pending = []
        for v in vouchers:
            save_name = v.save_name
            pdf_path = PDF_DIR / f"{save_name}.pdf"
            if pdf_path.exists() and pdf_path.stat().st_size > 1000:
                verify = _verify_pdf_content(pdf_path, expected_period=v.period,
                    expected_voucher_no=v.voucher_no, expected_book_short=v.book_short)
                if verify["valid"]:
                    result["skipped"] += 1
                    continue
                else:
                    pdf_path.unlink()
            pending.append(v)
        
        if not pending:
            _log(f"期间 {period}: 全部已下载 ({len(vouchers)} 个)", "SKIP")
            return result
        
        # 🎯 BIP分页优化：少量凭证(≤5个)直接逐条打印，不走批量（批量只选当前页50条）
        if len(pending) <= 5:
            _log(f"期间 {period}: 少量({len(pending)}个)，直接逐条打印(绕过BIP分页限制)", "INFO")
            for v in pending:
                if await self.process_single_voucher(v):
                    result["success"] += 1
                else:
                    result["failed"] += 1
            return result
        
        print(f"\n{'┈' * 60}")
        print(f"  批量打印: {book_key}/{period} | 缺 {len(pending)}/{len(vouchers)} 个")
        print(f"{'┈' * 60}")
        
        # 2. 搜索（清空凭证号，只设期间，让BIP返回该期间所有凭证）
        try:
            billcode_inp = frame.locator('[fieldid="bd_voucherlist|billcode"]').first
            if await billcode_inp.is_visible(timeout=2000):
                await billcode_inp.click(force=True)
                await asyncio.sleep(0.1)
                await billcode_inp.fill("")
                await asyncio.sleep(0.1)
        except Exception:
            pass
        
        if not await self.search_voucher(frame, "", target_period=period):
            _log(f"搜索期间 {period} 失败", "ERROR")
            result["failed"] += len(pending)
            return result
        
        await asyncio.sleep(SLEEP_AFTER_SEARCH)
        
        # 3. 检查返回行数
        cb_count = 0
        try:
            cb_count = await frame.evaluate("""() => {
                const cbs = document.querySelectorAll('input[type="checkbox"]');
                return Math.max(0, cbs.length - 1);
            }""")
            _log(f"搜索结果: {cb_count} 行", "OK")
            if cb_count <= 0:
                _log(f"期间 {period} 无凭证数据，逐个回退处理...", "WARN")
                for v in pending:
                    if await self.process_single_voucher(v):
                        result["success"] += 1
                    else:
                        result["failed"] += 1
                return result
        except Exception:
            pass
        
        # 4. 分页批量打印（修复：BIP全选只选当前页≤BIP_PAGE_LIMIT条，需逐页打印后合并）
        batch_name = f"{book_key}_{period}_BATCH"
        batch_path = PDF_DIR / f"{batch_name}.pdf"

        pagination = await self._get_pagination_info(frame)
        total_rows = pagination.get("totalRows", 0) or cb_count
        needs_pagination = total_rows > BIP_PAGE_LIMIT

        if needs_pagination:
            _log(f"🔑 检测到多页数据 (共{total_rows}行 > 单页{BIP_PAGE_LIMIT}行)，启用分页批量打印", "OK")
            all_pdf_bytes: list[bytes] = []
            page_num = 1
            max_pages = (total_rows + BIP_PAGE_LIMIT - 1) // BIP_PAGE_LIMIT + 1  # 安全上限

            while page_num <= max_pages:
                _log(f"  分页打印: 第 {page_num}/{max_pages} 页...", "INFO")
                page_pdf = await self._print_and_download_batch(
                    frame, page, f"{batch_name}_P{page_num}", cb_count=BIP_PAGE_LIMIT)
                if page_pdf:
                    all_pdf_bytes.append(page_pdf)
                    _log(f"  第 {page_num} 页: 获取 {len(page_pdf)} bytes", "OK")
                else:
                    _log(f"  第 {page_num} 页打印失败，停止翻页", "WARN")
                    break

                # 翻到下一页
                nav_result = await self._goto_next_page(frame)
                if nav_result == "last_page":
                    _log(f"  已到最后一页，当前第 {page_num} 页", "INFO")
                    break
                elif nav_result == "failed":
                    _log(f"  ⚠️ 翻页失败，剩余页面将逐条处理", "WARN")
                    break
                page_num += 1
                await asyncio.sleep(SLEEP_AFTER_PAGE_TURN)

            # 合并所有页的PDF为统一bytes
            if all_pdf_bytes:
                merged = fitz.open()
                corrupted_pages = 0
                for i, pb in enumerate(all_pdf_bytes):
                    try:
                        part = fitz.open(stream=pb, filetype="pdf")
                        merged.insert_pdf(part)
                        part.close()
                    except Exception as e:
                        corrupted_pages += 1
                        _log(f"  ⚠️ 第{i+1}页PDF损坏，跳过: {e}", "WARN")
                if corrupted_pages > 0:
                    _log(f"  PDF合并: {corrupted_pages}/{len(all_pdf_bytes)} 个片段损坏被跳过", "WARN")
                pdf_bytes = merged.tobytes() if merged.page_count > 0 else None
                merged.close()
                _log(f"分页合并完成: {len(all_pdf_bytes)} 个PDF片段 → {len(pdf_bytes or b'')} bytes", "OK")
            else:
                pdf_bytes = None
        else:
            # 单页模式（≤50行）：原有逻辑，一次全选打印
            pdf_bytes = await self._print_and_download_batch(frame, page, batch_name, cb_count=cb_count)

        if not pdf_bytes:
            _log(f"批量打印失败，逐个回退...", "WARN")
            await self._close_all_popups(page)
            await asyncio.sleep(1)
            for v in pending:
                if await self.process_single_voucher(v):
                    result["success"] += 1
                else:
                    result["failed"] += 1
            return result
        
        # 5. 从多页PDF中按3D匹配提取各凭证页
        try:
            import io
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            total_pages = doc.page_count
            _log(f"下载完成: {total_pages} 页，开始3D匹配提取...", "OK")
            
            # 为每个pending凭证提取匹配页
            for v in pending:
                save_name = v.save_name
                save_path = PDF_DIR / f"{save_name}.pdf"
                
                matched_pages = []
                voucher_num = _extract_number(v.voucher_no)
                period_variants = [v.period, v.period.replace("-", "/")]
                
                for pi in range(total_pages):
                    page_text = doc[pi].get_text()
                    if "记账凭证" not in page_text and "凭证号" not in page_text:
                        continue
                    
                    period_ok = any(pv in page_text for pv in period_variants)
                    voucher_ok = f"记{voucher_num}号凭证" in page_text
                    book_ok = v.book_short in page_text or any(
                        full_name in page_text for full_name, short in _BOOK_SHORT_MAP.items()
                        if short == v.book_short
                    )
                    
                    if period_ok and voucher_ok and book_ok:
                        matched_pages.append(pi)
                
                if matched_pages:
                    out_doc = fitz.open()
                    for pi in matched_pages:
                        out_doc.insert_pdf(doc, from_page=pi, to_page=pi)
                    out_doc.save(str(save_path), deflate=True, garbage=3)
                    out_doc.close()
                    result["success"] += 1
                    _log(f"  ✅ {v.voucher_no}: 提取 {len(matched_pages)} 页", "OK")
                else:
                    result["failed"] += 1
                    _log(f"  ❌ {v.voucher_no}: 未找到匹配页", "ERROR")
            
            # 保存原始批次PDF用于调试
            batch_path.write_bytes(pdf_bytes)
            doc.close()
            
            # 🔄 批次未匹配的凭证，逐个回退打印
            failed_vouchers = [v for v in pending if not (PDF_DIR / f"{v.save_name}.pdf").exists()]
            if failed_vouchers:
                _log(f"批次未覆盖 {len(failed_vouchers)} 个(高编号/跨页)，逐个回退打印...", "WARN")
                await self._close_all_popups(page)
                await asyncio.sleep(1)
                for v in failed_vouchers:
                    if await self.process_single_voucher(v):
                        result["success"] += 1
                        result["failed"] -= 1  # 修正之前标记的失败
                    else:
                        pass  # 保持 failed 状态
            
        except Exception as e:
            _log(f"批次PDF提取失败: {e}，逐个回退...", "ERROR")
            await self._close_all_popups(page)
            await asyncio.sleep(1)
            for v in pending:
                if await self.process_single_voucher(v):
                    result["success"] += 1
                else:
                    result["failed"] += 1
        
        return result
    
    
    async def _print_and_download_batch(self, frame, page, save_name: str, cb_count: int = 0) -> bytes | None:
        """打印并下载批次PDF，返回PDF bytes。"""
        pdf_captured = asyncio.Event()
        captured_bytes = []
        
        async def _intercept(route):
            try:
                response = await route.fetch()
                body = await response.body()
                ct = response.headers.get("content-type", "")
                if "application/pdf" in ct and len(body) > 500:
                    captured_bytes.append(body)
                    pdf_captured.set()
                await route.fulfill(response=response, body=body)
            except Exception:
                try:
                    await route.continue_()
                except Exception:
                    pass
        
        patterns = ["**/u8cprint/styletemplate/getPdfContent**", "**/iuap-print-pdf/pdf/print**"]
        for pat in patterns:
            try: await self.context.route(pat, _intercept)
            except: pass
        
        # 全选
        await self._click_header_checkbox(frame)
        await asyncio.sleep(SLEEP_AFTER_SELECT_ALL)
        await self._hide_col_float(frame)
        await self._close_all_popups(page)
        await asyncio.sleep(SLEEP_AFTER_SEARCH)
        
        # 打印
        try:
            await frame.evaluate("""() => {
                const btn = document.querySelector('[fieldid="bd_voucherlist|AcPrintOp_btn"]');
                if (btn) { btn.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true})); return true; }
                return false;
            }""")
        except:
            pass
        
        await asyncio.sleep(SLEEP_AFTER_PRINT_CLICK)
        
        # 等预览页面 + 点下载
        for _ in range(15):
            await asyncio.sleep(1)
            for pg in self.context.pages:
                if "getPreview" in (pg.url or "") or "printdesign" in (pg.url or ""):
                    try:
                        await pg.evaluate("""() => {
                            for (const b of document.querySelectorAll('button')) {
                                if ((b.innerText||'').includes('下载')) { b.click(); return true; }
                            }
                            return false;
                        }""")
                    except: pass
                    break
        
        try:
            # 自适应超时：基础60s + 每条凭证2s
            timeout = BATCH_PDF_TIMEOUT_MIN + cb_count * BATCH_PDF_TIMEOUT_PER_VOUCHER
            await asyncio.wait_for(pdf_captured.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        
        for pat in patterns:
            try: await self.context.unroute(pat)
            except: pass
        
        return captured_bytes[0] if captured_bytes else None


    async def run(self, book_filter: str = "", test_one: bool = False) -> dict:
        """执行完整的凭证打印流程（支持多账簿切换）

        Args:
            book_filter: 账簿筛选，如 "金湾"/"茶溪"/"示例"/"园洲"。
                         为空则处理全部账簿。用于分批打印避免脚本被杀。
            test_one: 测试模式，每个账簿只打印1条凭证验证算法。
        """
        results = {"success": 0, "failed": 0, "skipped": 0, "total": 0}

        try:
            # 1. 初始化
            await self.setup()

            # 2. 登录
            if not await self.login():
                _log("登录失败，终止执行", "ERROR")
                return results

            # 3. 导航到凭证查询
            if not await self.navigate_to_voucher_query():
                _log("导航失败，终止执行", "ERROR")
                return results

            # 4. 分析页面
            frame, page = await self.get_voucher_frame()
            if frame:
                await self.analyze_page(frame)
            else:
                _log("无法获取凭证查询页面进行分析", "WARN")

            # 5. 加载凭证数据
            try:
                vouchers = _load_matched_vouchers()
            except FileNotFoundError as e:
                _log(str(e), "ERROR")
                return results

            results["total"] = len(vouchers)

            # 按账簿+会计期间分组（先按账簿，再按期间）
            from collections import defaultdict
            book_period_groups = defaultdict(lambda: defaultdict(list))
            for v in vouchers:
                book_key = v.book_short or "默认"  # 无账簿信息的归入默认组
                book_period_groups[book_key][v.period].append(v)

            # 应用账簿筛选
            if book_filter:
                valid_books = [b.strip() for b in book_filter.split(",")]
                filtered_groups = defaultdict(lambda: defaultdict(list))
                for bk in valid_books:
                    if bk in book_period_groups:
                        filtered_groups[bk] = book_period_groups[bk]
                    else:
                        _log(f"账簿 '{bk}' 不在匹配结果中，可用: {list(book_period_groups.keys())}", "WARN")
                book_period_groups = filtered_groups
                _log(f"账簿筛选: {valid_books}, 共 {sum(sum(len(v) for v in pg.values()) for pg in book_period_groups.values())} 个凭证", "OK")

            # 统计
            print(f"\n{'=' * 70}")
            mode_str = " [测试模式: 每个账簿1条]" if test_one else ""
            print(f"[3/5] 开始打印凭证 (共 {len(vouchers)} 个){mode_str}")
            for book_key in book_period_groups:
                periods = book_period_groups[book_key]
                total_in_book = sum(len(v_list) for v_list in periods.values())
                print(f"  账簿 [{book_key}]: {total_in_book} 个凭证, {len(periods)} 个期间")
                for p in sorted(periods.keys()):
                    print(f"    {p}: {len(periods[p])} 个凭证")
            print(f"{'=' * 70}")

            # 6. 按账簿→期间分组处理
            processed = 0
            current_book = None  # 当前已切换到的账簿

            for book_key in book_period_groups:
                period_groups = book_period_groups[book_key]
                sorted_periods = sorted(period_groups.keys())

                # 获取该账簿的全称（从第一个凭证记录中获取）
                book_full = ""
                for p in sorted_periods:
                    if period_groups[p] and period_groups[p][0].book_full:
                        book_full = period_groups[p][0].book_full
                        break

                # 如果有账簿信息且不是默认账簿，需要切换
                # BIP默认账簿是"示例商业管理有限公司"，该账簿下没有我们的凭证
                # 必须切换到金湾/茶溪等账簿才能搜索到凭证
                if book_key != "默认" and book_full:
                    if current_book != book_key:
                        print(f"\n{'═' * 70}")
                        print(f"  切换账簿: {book_key} ({book_full})")
                        print(f"{'═' * 70}")

                        frame, page = await self.get_voucher_frame()
                        if frame:
                            book_ok = await self.select_account_book(frame, book_full, book_key)
                            if book_ok:
                                current_book = book_key
                                # 切换账簿后等待页面重新加载
                                await asyncio.sleep(5)
                                self._frame_cache = None
                                self._frame_cache_page = None
                                frame, page = await self.get_voucher_frame()
                                if not frame:
                                    _log("切换账簿后未找到凭证查询页面，尝试重新导航...", "WARN")
                                    if not await self._try_auto_navigate():
                                        _log("重新导航失败，跳过该账簿", "ERROR")
                                        for p in sorted_periods:
                                            for v in period_groups[p]:
                                                results["failed"] += 1
                                                processed += 1
                                        continue
                                    frame, page = await self.get_voucher_frame()

                                # 验证账簿切换是否真正生效：检查账簿tag显示
                                if frame:
                                    try:
                                        tag = frame.locator('[fieldid="bd_voucherlist|accbook_referTagList"]').first
                                        if await tag.is_visible(timeout=5000):
                                            tag_text = (await tag.inner_text()).strip()
                                            if book_full not in tag_text and tag_text:
                                                _log(f"账簿切换可能未生效: 显示'{tag_text[:30]}', 期望'{book_full[:20]}'", "WARN")
                                                # 尝试再次切换
                                                _log("尝试再次切换账簿...")
                                                book_ok2 = await self.select_account_book(frame, book_full, book_key)
                                                if book_ok2:
                                                    await asyncio.sleep(5)
                                                    self._frame_cache = None
                                                    self._frame_cache_page = None
                                                    frame, page = await self.get_voucher_frame()
                                            elif not tag_text:
                                                _log("账簿tag为空，等待页面加载...", "WARN")
                                                await asyncio.sleep(5)
                                                self._frame_cache = None
                                                self._frame_cache_page = None
                                                frame, page = await self.get_voucher_frame()
                                    except Exception as e:
                                        _log(f"验证账簿切换异常: {e}", "WARN")
                            else:
                                _log(f"切换账簿 {book_key} 失败，跳过该账簿所有凭证", "ERROR")
                                for p in sorted_periods:
                                    for v in period_groups[p]:
                                        results["failed"] += 1
                                        processed += 1
                                continue
                        else:
                            _log("未找到凭证查询页面，无法切换账簿", "ERROR")
                            for p in sorted_periods:
                                for v in period_groups[p]:
                                    results["failed"] += 1
                                    processed += 1
                            continue

                # 按期间处理该账簿的凭证
                for period in sorted_periods:
                    group = period_groups[period]
                    print(f"\n{'─' * 70}")
                    print(f"  账簿 [{book_key}] 期间: {period} ({len(group)} 个凭证)")
                    print(f"{'─' * 70}")

                    # 获取当前frame
                    frame, page = await self.get_voucher_frame()
                    if not frame or not page:
                        _log("未找到凭证查询页面", "ERROR")
                        for v in group:
                            results["failed"] += 1
                            processed += 1
                        continue

                    # 注意：不再在这里点击"全部"期间按钮
                    # search_voucher会根据target_period设置具体期间或回退到"全部"
                    # 这样可以避免搜索返回多个历史期间的同一凭证号

                    # 按期间批量打印（一个期间一次搜索+一次打印+多页提取）
                    # 🚀 快20倍：不用每个凭证单独搜索→打印→下载
                    if not test_one:
                        # Batch mode: process all vouchers in one period with single print
                        batch_result = await self._process_period_batch(frame, page, group, period, book_key)
                        results["success"] += batch_result["success"]
                        results["failed"] += batch_result["failed"]
                        results["skipped"] += batch_result["skipped"]
                        processed += len(group)
                    else:
                        # Test mode: individual processing
                        test_one_done = False
                        for voucher in group:
                            if test_one_done:
                                results["skipped"] += 1
                                continue
                            processed += 1
                            print(f"\n[{processed}/{results['total']}] 进度")
                            if await self.process_single_voucher(voucher):
                                results["success"] += 1
                                if test_one:
                                    test_one_done = True
                            else:
                                results["failed"] += 1
                                if test_one:
                                    test_one_done = True
                            await asyncio.sleep(1)

            # 7. 输出统计
            print(f"\n{'=' * 70}")
            print(f"[4/5] 打印完成统计")
            print(f"{'=' * 70}")
            print(f"  成功: {results['success']}")
            print(f"  失败: {results['failed']}")
            print(f"  跳过: {results['skipped']}")
            print(f"  总计: {results['total']}")
            print(f"  PDF目录: {PDF_DIR}")
            print(f"{'=' * 70}")

            # 8. 打印完成后短暂等待供检查
            print(f"\n[5/5] 打印完成，浏览器保持打开{BATCH_PRINT_WAIT_S}秒供检查...")
            try:
                await asyncio.sleep(BATCH_PRINT_WAIT_S)
            except asyncio.CancelledError:
                pass

        except KeyboardInterrupt:
            print("\n\n用户中断执行")
        except Exception as e:
            _log(f"执行过程中发生错误: {e}", "ERROR")
            traceback.print_exc()
        finally:
            await self.teardown()

        return results


