"""BIP 凭证打印 - 批量处理（期间批量打印 + 批次PDF下载）"""
from __future__ import annotations

import asyncio
import shutil

from bip_printer.models import BOOK_SHORT_MAP as _BOOK_SHORT_MAP  # noqa: F401 — re-exported for test patching
from bip_printer.constants import (
    BIP_PAGE_LIMIT,
    SLEEP_AFTER_PAGE_TURN,
    SLEEP_AFTER_SEARCH,
    SLEEP_AFTER_PRINT_CLICK,
    SLEEP_AFTER_SELECT_ALL,
    BATCH_PDF_TIMEOUT_MIN,
    BATCH_PDF_TIMEOUT_PER_VOUCHER,
    DISK_SPACE_WARN_BYTES,
    DISK_SPACE_CRITICAL_BYTES,
)
from bip_printer.utils import (
    extract_number as _extract_number,
    log as _log,
)
from utils.pdf_utils import extract_text_from_page
from logger import log_error
# click_header_checkbox, extract_target_page, get_pagination_info, goto_next_page
# are accessed via mixin._xxx() at runtime, not via direct import here.

import config
PDF_DIR = config.BIP_PDF_DIR

# ── 向后兼容：测试通过 patch.object(bip_printer.printing, ...) 打桩 ──
# 这些函数在运行时从 printing 模块读取，确保测试的 patch 能生效。
# 直接 from ... import 会在本模块创建独立绑定，patch 不会传播。
def _get_printing_mod():
    """延迟获取 bip_printer.printing 模块，确保测试 patch 生效。"""
    import bip_printer.printing as _pm
    return _pm


async def print_and_download_batch(mixin, frame, page, save_name: str, cb_count: int = 0) -> bytes | None:
    """打印并下载批次PDF，返回PDF bytes。

    Args:
        mixin: BIPPrintingMixin 实例（需要 _click_header_checkbox, _hide_col_float, _close_all_popups, context 等方法/属性）
        frame: 凭证查询页面frame
        page: 凭证查询页面page
        save_name: 保存文件名前缀
        cb_count: 预期checkbox数量（用于自适应超时）
    """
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
        except Exception as e:
            log_error("PDF拦截异常", e)
            try:
                await route.continue_()
            except Exception as e:
                log_error("PDF路由继续失败", e)
                pass

    patterns = ["**/u8cprint/styletemplate/getPdfContent**", "**/iuap-print-pdf/pdf/print**"]
    for pat in patterns:
        try:
            await mixin.context.route(pat, _intercept)
        except Exception as e:
            log_error("注册PDF拦截器失败", e)
            pass

    # 全选
    await mixin._click_header_checkbox(frame)
    await asyncio.sleep(SLEEP_AFTER_SELECT_ALL)
    await mixin._hide_col_float(frame)
    await mixin._close_all_popups(page)
    await asyncio.sleep(SLEEP_AFTER_SEARCH)

    # 打印
    try:
        await frame.evaluate("""() => {
            const btn = document.querySelector('[fieldid="bd_voucherlist|AcPrintOp_btn"]');
            if (btn) { btn.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true})); return true; }
            return false;
        }""")
    except Exception as e:
        log_error("批量点击打印按钮失败", e)
        pass

    await asyncio.sleep(SLEEP_AFTER_PRINT_CLICK)

    # 等预览页面 + 点下载
    for _ in range(15):
        await asyncio.sleep(config.UI_SHORT_WAIT)
        for pg in mixin.context.pages:
            if "getPreview" in (pg.url or "") or "printdesign" in (pg.url or ""):
                try:
                    await pg.evaluate("""() => {
                        for (const b of document.querySelectorAll('button')) {
                            if ((b.innerText||'').includes('下载')) { b.click(); return true; }
                        }
                        return false;
                    }""")
                except Exception as e:
                    log_error("预览页点击下载失败", e)
                    pass
                break

    try:
        # 自适应超时：基础60s + 每条凭证2s
        timeout = BATCH_PDF_TIMEOUT_MIN + cb_count * BATCH_PDF_TIMEOUT_PER_VOUCHER
        await asyncio.wait_for(pdf_captured.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass

    for pat in patterns:
        try:
            await mixin.context.unroute(pat)
        except Exception as e:
            log_error("取消PDF拦截失败", e)
            pass

    return captured_bytes[0] if captured_bytes else None


async def process_period_batch(mixin, frame, page, vouchers: list, period: str, book_key: str) -> dict:
    """批量处理：一个期间的所有凭证 → 一次搜索 + 一次打印 → 多页PDF中提取各凭证页。

    比逐凭证处理快 10-20 倍（省去 N-1 次搜索+打印+下载）。

    Args:
        mixin: BIPPrintingMixin 实例
        frame: 凭证查询页面frame
        page: 凭证查询页面page
        vouchers: 该期间的凭证列表
        period: 期间，如"2026-01"
        book_key: 账簿简称，如"金湾"
    """
    # 通过 printing 模块间接引用，确保测试 patch 生效
    _pm = _get_printing_mod()
    _pdf_dir = _pm.PDF_DIR
    _fitz = _pm.fitz
    _verify = _pm._verify_pdf_content

    result = {"success": 0, "failed": 0, "skipped": 0}

    # 0. 磁盘空间检查
    disk_free = shutil.disk_usage(str(_pdf_dir)).free
    if disk_free < DISK_SPACE_CRITICAL_BYTES:
        raise RuntimeError(
            f"磁盘剩余空间不足 ({disk_free // 1024 // 1024}MB < 100MB)，无法继续打印")
    if disk_free < DISK_SPACE_WARN_BYTES:
        _log(f"⚠️ 磁盘剩余空间较低: {disk_free // 1024 // 1024}MB < 500MB", "WARN")

    # 1. 筛选出缺失的凭证
    pending = []
    for v in vouchers:
        save_name = v.save_name
        pdf_path = _pdf_dir / f"{save_name}.pdf"
        if pdf_path.exists() and pdf_path.stat().st_size > 1000:
            verify = _verify(pdf_path, expected_period=v.period,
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

    # BIP分页优化：少量凭证(<=5个)直接逐条打印，不走批量（批量只选当前页50条）
    if len(pending) <= 5:
        _log(f"期间 {period}: 少量({len(pending)}个)，直接逐条打印(绕过BIP分页限制)", "INFO")
        for v in pending:
            if await mixin.process_single_voucher(v):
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
        if await billcode_inp.is_visible(timeout=config.UI_QUICK_TIMEOUT_MS):
            await billcode_inp.click(force=True)
            await asyncio.sleep(config.UI_MICRO_WAIT)
            await billcode_inp.fill("")
            await asyncio.sleep(config.UI_MICRO_WAIT)
    except Exception as e:
        log_error("清空凭证号输入框失败", e)
        pass

    if not await mixin.search_voucher(frame, "", target_period=period):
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
                if await mixin.process_single_voucher(v):
                    result["success"] += 1
                else:
                    result["failed"] += 1
            return result
    except Exception as e:
        log_error("检查搜索返回行数失败", e)
        pass

    # 4. 分页批量打印（修复：BIP全选只选当前页<=BIP_PAGE_LIMIT条，需逐页打印后合并）
    batch_name = f"{book_key}_{period}_BATCH"
    batch_path = _pdf_dir / f"{batch_name}.pdf"

    pagination = await mixin._get_pagination_info(frame)
    total_rows = pagination.get("totalRows", 0) or cb_count
    needs_pagination = total_rows > BIP_PAGE_LIMIT

    if needs_pagination:
        _log(f"🔑 检测到多页数据 (共{total_rows}行 > 单页{BIP_PAGE_LIMIT}行)，启用分页批量打印", "OK")
        all_pdf_bytes: list[bytes] = []
        page_num = 1
        max_pages = (total_rows + BIP_PAGE_LIMIT - 1) // BIP_PAGE_LIMIT + 1  # 安全上限

        while page_num <= max_pages:
            _log(f"  分页打印: 第 {page_num}/{max_pages} 页...", "INFO")
            page_pdf = await mixin._print_and_download_batch(
                    frame, page, f"{batch_name}_P{page_num}", cb_count=BIP_PAGE_LIMIT)
            if page_pdf:
                all_pdf_bytes.append(page_pdf)
                _log(f"  第 {page_num} 页: 获取 {len(page_pdf)} bytes", "OK")
            else:
                _log(f"  第 {page_num} 页打印失败，停止翻页", "WARN")
                break

            # 翻到下一页
            nav_result = await mixin._goto_next_page(frame)
            if nav_result == "last_page":
                _log(f"  已到最后一页，当前第 {page_num} 页", "INFO")
                break
            elif nav_result == "failed":
                _log("  ⚠️ 翻页失败，剩余页面将逐条处理", "WARN")
                break
            page_num += 1
            await asyncio.sleep(SLEEP_AFTER_PAGE_TURN)

        # 合并所有页的PDF为统一bytes
        if all_pdf_bytes:
            merged = _fitz.open()
            corrupted_pages = 0
            for i, pb in enumerate(all_pdf_bytes):
                try:
                    part = _fitz.open(stream=pb, filetype="pdf")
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
        # 单页模式（<=50行）：原有逻辑，一次全选打印
        pdf_bytes = await mixin._print_and_download_batch(frame, page, batch_name, cb_count=cb_count)

    if not pdf_bytes:
        _log("批量打印失败，逐个回退...", "WARN")
        await mixin._close_all_popups(page)
        await asyncio.sleep(config.UI_SHORT_WAIT)
        for v in pending:
            if await mixin.process_single_voucher(v):
                result["success"] += 1
            else:
                result["failed"] += 1
        return result

    # 5. 从多页PDF中按3D匹配提取各凭证页
    try:
        doc = _fitz.open(stream=pdf_bytes, filetype="pdf")
        total_pages = doc.page_count
        _log(f"下载完成: {total_pages} 页，开始3D匹配提取...", "OK")

        # 为每个pending凭证提取匹配页
        for v in pending:
            save_name = v.save_name
            save_path = _pdf_dir / f"{save_name}.pdf"

            matched_pages = []
            voucher_num = _extract_number(v.voucher_no)
            period_variants = [v.period, v.period.replace("-", "/")]

            for pi in range(total_pages):
                page_text = extract_text_from_page(doc, pi)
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
                out_doc = _fitz.open()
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

        # 批次未匹配的凭证，逐个回退打印
        failed_vouchers = [v for v in pending if not (_pdf_dir / f"{v.save_name}.pdf").exists()]
        if failed_vouchers:
            _log(f"批次未覆盖 {len(failed_vouchers)} 个(高编号/跨页)，逐个回退打印...", "WARN")
            await mixin._close_all_popups(page)
            await asyncio.sleep(config.UI_SHORT_WAIT)
            for v in failed_vouchers:
                if await mixin.process_single_voucher(v):
                    result["success"] += 1
                    result["failed"] -= 1  # 修正之前标记的失败
                else:
                    pass  # 保持 failed 状态

    except Exception as e:
        _log(f"批次PDF提取失败: {e}，逐个回退...", "ERROR")
        await mixin._close_all_popups(page)
        await asyncio.sleep(config.UI_SHORT_WAIT)
        for v in pending:
            if await mixin.process_single_voucher(v):
                result["success"] += 1
            else:
                result["failed"] += 1

    return result
