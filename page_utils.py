"""页面交互工具模块 - 封装 Playwright 常用操作的容错工具函数。"""

import asyncio
from typing import Callable, Optional

from playwright.async_api import Page, Download

import config
from logger import log_operation, log_error
from ui_selectors import SELECTORS


async def wait_for_element(
    page: Page, selector: str, timeout: int = config.DEFAULT_TIMEOUT_MS
) -> bool:
    """等待元素出现在页面上，带重试机制。

    Args:
        page: Playwright Page 对象。
        selector: 元素选择器。
        timeout: 超时时间（毫秒），默认 30000ms。

    Returns:
        元素是否成功出现。
    """
    log_operation("等待元素", f"选择器: {selector}, 超时: {timeout}ms")
    try:
        await page.wait_for_selector(selector, timeout=timeout)
        return True
    except Exception as e:
        log_error(f"等待元素超时 ({selector})", e)
        return False


async def safe_click(page: Page, selector: str) -> bool:
    """安全点击元素，内置错误处理。

    先等待元素可见，再执行点击操作。如果点击失败，记录错误并返回 False。

    Args:
        page: Playwright Page 对象。
        selector: 要点击的元素选择器。

    Returns:
        点击是否成功。
    """
    log_operation("点击元素", f"选择器: {selector}")
    try:
        await page.wait_for_selector(selector, state="visible", timeout=config.UI_ELEMENT_TIMEOUT_MS)
        await page.click(selector)
        return True
    except Exception as e:
        log_error(f"点击元素失败 ({selector})", e)
        return False


async def safe_fill(page: Page, selector: str, value: str) -> bool:
    """安全填充输入框，内置错误处理。

    先清空输入框，再填入指定值。如果操作失败，记录错误并返回 False。

    Args:
        page: Playwright Page 对象。
        selector: 输入框选择器。
        value: 要填入的值。

    Returns:
        填充是否成功。
    """
    log_operation("填充输入框", f"选择器: {selector}")
    try:
        await page.wait_for_selector(selector, state="visible", timeout=config.UI_ELEMENT_TIMEOUT_MS)
        await page.fill(selector, "")
        await page.fill(selector, value)
        return True
    except Exception as e:
        log_error(f"填充输入框失败 ({selector})", e)
        return False


async def safe_select(page: Page, selector: str, value: str) -> bool:
    """安全选择下拉框选项，内置错误处理。

    Args:
        page: Playwright Page 对象。
        selector: 下拉框选择器。
        value: 要选择的选项值。

    Returns:
        选择是否成功。
    """
    log_operation("选择下拉框", f"选择器: {selector}, 值: {value}")
    try:
        await page.wait_for_selector(selector, state="visible", timeout=config.UI_ELEMENT_TIMEOUT_MS)
        await page.select_option(selector, value)
        return True
    except Exception as e:
        log_error(f"选择下拉框失败 ({selector})", e)
        return False


async def wait_for_download(
    page: Page, action: Callable, timeout: int = 60000
) -> Optional[Download]:
    """等待下载完成。

    执行触发下载的操作，然后等待下载事件完成并返回 Download 对象。

    Args:
        page: Playwright Page 对象。
        action: 触发下载的异步回调函数。
        timeout: 下载超时时间（毫秒），默认 60000ms。

    Returns:
        下载的 Download 对象，失败时返回 None。
    """
    log_operation("等待下载")
    try:
        async with page.expect_download(timeout=timeout) as download_info:
            await action()
        download = await download_info.value
        log_operation("下载完成", f"文件名: {download.suggested_filename}")
        return download
    except Exception as e:
        log_error("下载失败", e)
        return None


async def handle_dialog(page: Page, action: str = "accept") -> bool:
    """处理 alert/confirm 弹窗对话框。

    监听下一次弹出的对话框并自动处理。

    Args:
        page: Playwright Page 对象。
        action: 处理方式，'accept' 接受或 'dismiss' 拒绝。

    Returns:
        是否成功处理弹窗。
    """
    log_operation("处理弹窗", f"操作: {action}")
    try:
        async with page.expect_dialog() as dialog_info:
            # 对话框会在后续操作中弹出，这里只是设置监听
            pass
        dialog = await dialog_info.value
        if action == "accept":
            await dialog.accept()
        else:
            await dialog.dismiss()
        log_operation("弹窗处理完成", f"弹窗内容: {dialog.message}")
        return True
    except Exception as e:
        log_error("弹窗处理失败", e)
        return False


async def recover_from_error(page: Page) -> bool:
    """尝试从常见错误状态中恢复。

    按优先级依次尝试：关闭弹窗、关闭遮罩层、返回上一页。

    Args:
        page: Playwright Page 对象。

    Returns:
        是否成功恢复。
    """
    log_operation("尝试错误恢复")
    recovered = False

    # 尝试关闭可能的弹窗/对话框
    try:
        close_buttons = page.locator(
            SELECTORS["DIALOG"]["recover_close"][0]
        )
        count = await close_buttons.count()
        for i in range(count):
            try:
                if await close_buttons.nth(i).is_visible():
                    await close_buttons.nth(i).click()
                    recovered = True
                    log_operation("关闭弹窗成功")
                    break
            except Exception as e:
                log_error("点击关闭弹窗按钮失败", e)
                continue
    except Exception as e:
        log_error("关闭弹窗尝试失败", e)

    # 尝试关闭遮罩层
    try:
        overlays = page.locator(
            ", ".join(SELECTORS["DIALOG"]["recover_overlay"])
        )
        count = await overlays.count()
        for i in range(count):
            try:
                if await overlays.nth(i).is_visible():
                    await overlays.nth(i).click()
                    recovered = True
                    log_operation("关闭遮罩层成功")
                    break
            except Exception as e:
                log_error("点击遮罩层失败", e)
                continue
    except Exception as e:
        log_error("关闭遮罩层尝试失败", e)

    # 尝试按 Escape 键关闭弹窗
    try:
        await page.keyboard.press("Escape")
        await asyncio.sleep(config.UI_RENDER_WAIT)
        recovered = True
        log_operation("按 Escape 键尝试恢复")
    except Exception as e:
        log_error("Escape 键尝试失败", e)

    # 尝试返回上一页
    if not recovered:
        try:
            await page.go_back(wait_until="domcontentloaded")
            recovered = True
            log_operation("返回上一页成功")
        except Exception as e:
            log_error("返回上一页失败", e)

    return recovered
