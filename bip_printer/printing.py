"""BIP 凭证打印 - 打印方法（打印+PDF提取+行选择+断点续打）

架构（2026-07-27 子模块拆分）：
  printing.py          — BIPPrintingMixin 主类（编排器），保持公共API入口
  printing_extract.py  — PDF目标页提取（3D匹配：期间+凭证号+账簿）+ checkbox全选
  printing_layout.py   — 分页导航辅助（获取分页信息 + 翻页）
  printing_batch.py    — 批量处理（期间批量打印 + 批次PDF下载）
"""
from __future__ import annotations

import asyncio
import traceback
from pathlib import Path
from typing import Optional

import fitz
fitz = fitz  # re-exported for test patching compatibility

from playwright.async_api import (
    Page,
    Frame,
)

import config
from bip_printer.models import VoucherRecord
from bip_printer.constants import (
    PRINT_SELECTORS,
    PDF_DOWNLOAD_TIMEOUT_S,
    BATCH_PRINT_WAIT_S,
    SINGLE_VOUCHER_MAX_RETRIES,
)
from bip_printer.utils import (
    verify_pdf_content as _verify_pdf_content,
    log as _log,
)
from logger import log_error, log_console

# 从子模块导入功能函数
from bip_printer.printing_extract import (
    click_header_checkbox as _click_header_checkbox,
    extract_target_page as _extract_target_page,
)
from bip_printer.printing_layout import (
    get_pagination_info as _get_pagination_info,
    goto_next_page as _goto_next_page,
)
from bip_printer.printing_batch import (
    process_period_batch as _process_period_batch,
    print_and_download_batch as _print_and_download_batch,
)

# ── 向后兼容：测试通过 patch.object(printing_mod, ...) 打桩 ──
# 这些名称在重构前是 printing.py 的模块级属性，现在已移至子模块。
# 为保持测试兼容性，在此重新暴露为模块级属性。
from bip_printer.printing_batch import PDF_DIR
_verify_pdf_content = _verify_pdf_content  # re-affirm for patch target

OUTPUT_DIR = config.OUTPUT_DIR
MATCH_FILE = config.V2_MATCH_FILE
# PDF_DIR 已从 printing_batch 导入（向后兼容打桩），不再在此重复定义

# 凭证数据加载（薄壳委托给 utils，避免循环导入）
def _load_matched_vouchers():
    from bip_printer.utils import load_matched_vouchers
    return load_matched_vouchers(MATCH_FILE)


class BIPPrintingMixin:
    """BIP 凭证打印 - 打印方法（打印+PDF提取+行选择+断点续打）

    方法通过委托给子模块函数实现，保持原有公共API不变。
    """

    async def _click_header_checkbox(self, frame: Frame) -> bool:
        """点击表头checkbox全选所有搜索结果行（委托给 printing_extract）"""
        return await _click_header_checkbox(self, frame)

    def _extract_target_page(
        self,
        pdf_bytes: bytes,
        target_period: str,
        target_voucher_no: str,
        target_book_short: str,
        save_path: Path,
    ) -> dict:
        """从多页PDF中提取匹配目标期间+凭证号+账簿的页面（委托给 printing_extract）"""
        return _extract_target_page(
            pdf_bytes=pdf_bytes,
            target_period=target_period,
            target_voucher_no=target_voucher_no,
            target_book_short=target_book_short,
            save_path=save_path,
        )

    async def _get_pagination_info(self, frame: Frame) -> dict:
        """获取BIP表格分页信息（委托给 printing_layout）"""
        return await _get_pagination_info(frame)

    async def _goto_next_page(self, frame: Frame) -> str:
        """点击BIP表格的"下一页"按钮（委托给 printing_layout）"""
        return await _goto_next_page(frame)

    async def _process_period_batch(self, frame, page, vouchers: list, period: str, book_key: str) -> dict:
        """批量处理：一个期间的所有凭证（委托给 printing_batch）"""
        return await _process_period_batch(self, frame, page, vouchers, period, book_key)

    async def _print_and_download_batch(self, frame, page, save_name: str, cb_count: int = 0) -> bytes | None:
        """打印并下载批次PDF（委托给 printing_batch）"""
        return await _print_and_download_batch(self, frame, page, save_name, cb_count)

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
            except Exception as e:
                _log(f"PDF拦截异常: {e}", "WARN")
                try:
                    await route.continue_()
                except Exception as e:
                    log_error("PDF路由继续失败", e)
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
            except Exception as e:
                _log(f"逐行勾选异常: {e}", "WARN")
        if not select_ok:
            _log("勾选失败，尝试继续打印（可能只有1行且已默认选中）...", "WARN")

        await asyncio.sleep(config.UI_RENDER_WAIT)

        # ── 步骤2.5: 关闭可能遮挡打印按钮的弹窗/浮层 ──
        await self._hide_col_float(frame)
        await self._close_all_popups(page)
        await asyncio.sleep(config.UI_CLICK_WAIT)

        # ── 步骤2.6: 等待BIP内部状态更新（勾选后需要时间让打印按按钮变为可用）──
        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)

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
        except Exception as e:
            _log(f"打印按钮状态检查异常: {e}", "WARN")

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
                        await btn.click(force=True, timeout=config.UI_ELEMENT_TIMEOUT_MS)
                        _log("Playwright点击打印", "OK")
                        print_btn_clicked = True
                        break
                except Exception as e:
                    log_error("Playwright点击打印失败", e)
                    continue

        # 策略3: 备用选择器
        if not print_btn_clicked:
            for sel in ['#dropdownbuttonAcPrintOp', '[fieldid*="AcPrintOp"]',
                        'button:has-text("打印")', '.wui-button:has-text("打印")']:
                try:
                    btn = frame.locator(sel).first
                    if await btn.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                        await btn.click(force=True)
                        print_btn_clicked = True
                        break
                except Exception as e:
                    log_error("备用选择器点击打印失败", e)
                    continue
        if not print_btn_clicked:
            _log("未找到打印按钮", "ERROR")
            if route_registered:
                for pattern in pdf_route_patterns:
                    try:
                        await self.context.unroute(pattern)
                    except Exception as e:
                        log_error("取消PDF拦截失败", e)
                        pass
            return False

        # 点击打印后，在所有frame中检查并处理可能的确认对话框
        # BIP可能在任意frame中弹出"已打印N次，是否继续"等确认框
        await asyncio.sleep(config.UI_PAGE_LOAD_WAIT)  # 缩短：原5s→2s，BIP打印对话框通常1-2s出现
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
                        await asyncio.sleep(config.UI_SHORT_WAIT)
                        break
                except Exception as e:
                    _log(f"对话框处理异常: {e}", "WARN")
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
            except Exception as e:
                log_error("注册请求监听失败", e)
                pass

        preview_page = None
        for wait in range(20):
            await asyncio.sleep(config.UI_SHORT_WAIT)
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
                await asyncio.sleep(config.UI_CLICK_WAIT)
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
                except Exception as e:
                    log_error("重试处理确认对话框失败", e)
                    pass
                # 用Playwright重试点击
                for sel in PRINT_SELECTORS:
                    try:
                        btn = frame.locator(sel).first
                        if await btn.count() > 0:
                            await btn.click(force=True, timeout=config.UI_CLICK_TIMEOUT_MS)
                            _log("Playwright重试点击打印", "OK")
                            break
                    except Exception as e:
                        log_error("Playwright重试点击失败", e)
                        continue
            # 8s后再次JS重试
            if wait == 8:
                _log("8s后JS重试...", "WARN")
                try:
                    await frame.evaluate("""() => {
                        const btn = document.querySelector('[fieldid="bd_voucherlist|AcPrintOp_btn"]');
                        if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
                    }""")
                except Exception as e:
                    log_error("JS重试点击打印失败", e)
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
                except Exception as e:
                    log_error("关闭残留预览tab失败", e)
                    pass
                try:
                    # 清空checkbox再重新勾选
                    header_cb = frame.locator('[fieldid="bd_voucherlist|checkbox|header_checkbox"]').first
                    if await header_cb.count() > 0:
                        await header_cb.click(force=True, timeout=config.UI_QUICK_TIMEOUT_MS)
                        await asyncio.sleep(config.UI_RENDER_WAIT)
                        await header_cb.click(force=True, timeout=config.UI_QUICK_TIMEOUT_MS)
                        await asyncio.sleep(config.UI_RENDER_WAIT)
                except Exception as e:
                    log_error("重新勾选checkbox失败", e)
                    pass
                try:
                    await frame.evaluate("""() => {
                        const btn = document.querySelector('[fieldid="bd_voucherlist|AcPrintOp_btn"]');
                        if (btn) { btn.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true})); return true; }
                        return false;
                    }""")
                except Exception as e:
                    log_error("最终重试点击打印失败", e)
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
                except Exception as e:
                    log_error("预览页点击下载失败", e)
                    pass
            # 尝试从预览页面直接获取PDF
            if preview_page:
                _log("尝试从预览页面获取PDF...", "WARN")
                try:
                    # 预览页面可能已经加载了PDF，尝试从URL获取
                    preview_url = preview_page.url or ""
                    if "getPdfContent" in preview_url or "getPreview" in preview_url:
                        # 显式超时：playwright API 请求默认无限等待，防止 BIP 挂起卡死打印流程
                        resp = await preview_page.request.get(preview_url, timeout=config.DOWNLOAD_TIMEOUT_MS)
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
                                resp = await preview_page.request.get(fr_url, timeout=config.DOWNLOAD_TIMEOUT_MS)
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
                except Exception as e:
                    log_error("关闭预览页面失败", e)
                    pass
            if route_registered:
                for pattern in pdf_route_patterns:
                    try:
                        await self.context.unroute(pattern)
                    except Exception as e:
                        log_error("取消PDF拦截失败", e)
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
                        _log("✅ 降级PDF 3D验证通过", "OK")
                        saved = True
                    else:
                        _log(f"降级PDF 3D验证失败: {verify['error']}", "ERROR")
                        debug_path = PDF_DIR / f"{save_name}_mismatch.pdf"
                        try:
                            pdf_path.rename(debug_path)
                        except Exception as e:
                            log_error("重命名不匹配PDF失败", e)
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
            except Exception as e:
                log_error("关闭预览页面失败", e)
                pass
        if route_registered:
            for pattern in pdf_route_patterns:
                try:
                    await self.context.unroute(pattern)
                except Exception as e:
                    log_error("取消PDF拦截失败", e)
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
                        except Exception as e:
                            log_error("重命名凭证PDF失败", e)
                            pass
                    _log(f"已存在(期间+凭证号+账簿全部正确): {pdf_path.name}", "SKIP")
                    return True
                elif verify["has_voucher"]:
                    _log(f"已存在但内容不匹配: {verify['error']}, 重新打印", "WARN")
                    check_path.unlink()
                else:
                    _log("已存在但内容为空查询页，重新打印", "WARN")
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
                await asyncio.sleep(config.UI_SHORT_WAIT)
                continue

            # 清空凭证号输入框（避免残留上一次搜索的值）
            try:
                billcode_inp = frame.locator('[fieldid="bd_voucherlist|billcode"]').first
                if await billcode_inp.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
                    await billcode_inp.click(force=True)
                    await asyncio.sleep(config.UI_MICRO_WAIT)
                    # 三击全选然后删除
                    await billcode_inp.click(click_count=3)
                    await asyncio.sleep(config.UI_MICRO_WAIT)
                    await billcode_inp.press("Backspace")
                    await asyncio.sleep(config.UI_MICRO_WAIT)
                    # 确认清空
                    current_val = await billcode_inp.input_value()
                    if current_val:
                        await billcode_inp.fill("")
                        _log(f"清空凭证号输入框(残留: '{current_val}')", "INFO")
            except Exception as e:
                log_error("清空凭证号输入框失败", e)
                pass

            # 搜索凭证（传入目标期间，优先设置具体期间再搜索）
            if not await self.search_voucher(frame, voucher.voucher_no, target_period=voucher.period):
                _log("搜索凭证失败", "ERROR")
                await asyncio.sleep(config.UI_SHORT_WAIT)
                continue

            # 检查搜索结果是否有数据
            await asyncio.sleep(config.UI_SHORT_WAIT)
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
                        await asyncio.sleep(config.UI_MODAL_WAIT)
                        continue
                    else:
                        _log("搜索3次均无结果，跳过此凭证", "ERROR")
                        return False
                else:
                    _log(f"搜索返回 {cb_count} 行", "OK")
            except Exception as e:
                log_error("检查搜索结果行数失败", e)
                pass

            # 打印凭证（全选→打印→从多页PDF提取目标页）
            result = await self.print_voucher(frame, page, save_name, target_period=voucher.period, voucher=voucher)

            # 关闭弹窗，为下一次搜索做准备
            await self._close_all_popups(page)
            await asyncio.sleep(config.UI_SHORT_WAIT)

            return result

        return False

    # ── 主流程：打印所有凭证 ──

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
            log_console(f"[3/5] 开始打印凭证 (共 {len(vouchers)} 个){mode_str}", "BIP打印")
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
                                await asyncio.sleep(config.UI_MODAL_WAIT)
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
                                        if await tag.is_visible(timeout=config.UI_ELEMENT_TIMEOUT_MS):
                                            tag_text = (await tag.inner_text()).strip()
                                            if book_full not in tag_text and tag_text:
                                                _log(f"账簿切换可能未生效: 显示'{tag_text[:30]}', 期望'{book_full[:20]}'", "WARN")
                                                # 尝试再次切换
                                                _log("尝试再次切换账簿...")
                                                book_ok2 = await self.select_account_book(frame, book_full, book_key)
                                                if book_ok2:
                                                    await asyncio.sleep(config.UI_MODAL_WAIT)
                                                    self._frame_cache = None
                                                    self._frame_cache_page = None
                                                    frame, page = await self.get_voucher_frame()
                                            elif not tag_text:
                                                _log("账簿tag为空，等待页面加载...", "WARN")
                                                await asyncio.sleep(config.UI_MODAL_WAIT)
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
                    # 快20倍：不用每个凭证单独搜索→打印→下载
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
                            await asyncio.sleep(config.UI_SHORT_WAIT)

            # 7. 输出统计
            print(f"\n{'=' * 70}")
            print("[4/5] 打印完成统计")
            print(f"{'=' * 70}")
            print(f"  成功: {results['success']}")
            print(f"  失败: {results['failed']}")
            print(f"  跳过: {results['skipped']}")
            print(f"  总计: {results['total']}")
            print(f"  PDF目录: {PDF_DIR}")
            print(f"{'=' * 70}")

            # 8. 打印完成后短暂等待供检查
            log_console(f"\n[5/5] 打印完成，浏览器保持打开{BATCH_PRINT_WAIT_S}秒供检查...", "BIP打印")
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
