"""BIP 凭证打印 - PDF目标页提取（3D匹配：期间+凭证号+账簿）"""
from __future__ import annotations

import re
from pathlib import Path

import config
from bip_printer.models import BOOK_SHORT_MAP as _BOOK_SHORT_MAP
from bip_printer.utils import (
    extract_number as _extract_number,
    log as _log,
)
from utils.pdf_utils import extract_text_from_page, open_pdf
from logger import log_error


async def click_header_checkbox(mixin, frame) -> bool:
    """点击表头checkbox全选所有搜索结果行

    BIP的fixedDataTable虚拟化渲染导致不在视口内的行没有checkbox。
    策略：先滚动表格渲染所有行，再点击header_checkbox全选。

    Args:
        mixin: BIPPrintingMixin 实例（需要 _hide_col_float 方法）
        frame: 凭证查询页面frame

    Returns:
        是否成功点击全选
    """
    import asyncio

    _log("点击表头checkbox全选...")

    # 先取消所有已勾选
    try:
        await frame.evaluate("""() => {
            document.querySelectorAll('input[type="checkbox"]:checked').forEach(cb => cb.click());
        }""")
        await asyncio.sleep(config.UI_CLICK_WAIT)
    except Exception as e:
        log_error("取消已勾选checkbox失败", e)
        pass

    # 隐藏浮层
    await mixin._hide_col_float(frame)
    await asyncio.sleep(config.UI_INPUT_WAIT)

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
            await asyncio.sleep(config.UI_RENDER_WAIT)  # 等待Vue渲染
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
            if await cb.is_visible(timeout=config.UI_CLICK_TIMEOUT_MS):
                await cb.click(force=True, timeout=config.UI_ELEMENT_TIMEOUT_MS)
                _log(f"✅ 全选成功 (Playwright: {sel[:50]})", "OK")
                await asyncio.sleep(config.UI_RENDER_WAIT)
                return True
        except Exception as e:
            log_error("Playwright点击全选失败", e)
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
            await asyncio.sleep(config.UI_RENDER_WAIT)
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
            await asyncio.sleep(config.UI_RENDER_WAIT)
            return True
    except Exception as e:
        _log(f"label全选失败: {e}", "WARN")

    _log("无法点击全选checkbox", "ERROR")
    return False


def extract_target_page(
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
            page_text = extract_text_from_page(doc, pi)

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
                verify_doc = open_pdf(save_path)
                all_text = ""
                for pi in range(verify_doc.page_count):
                    all_text += extract_text_from_page(verify_doc, pi) + "\n"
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
            except Exception as e:
                log_error("提取实际值失败", e)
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
        except Exception as e:
            log_error("降级保存原始PDF失败", e)
            result["success"] = False
        _log(f"PDF提取异常: {e}", "ERROR")

    return result
