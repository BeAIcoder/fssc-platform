"""监控告警模块 - 企业微信通知、异常告警、状态报告。

同步包装：SyncAlertProxy 让纯同步代码（如 run_platform.py）也能使用告警能力，
无需自行管理 asyncio 事件循环。无 webhook 时自动降级为纯日志。
"""

import asyncio
import time
from typing import Optional

import aiohttp

from logger import log_operation, log_error


class AlertLevel:
    """告警级别。"""
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class WeChatWorkNotifier:
    """企业微信通知器。"""

    def __init__(self, webhook_url: Optional[str] = None) -> None:
        """初始化通知器。

        Args:
            webhook_url: 企业微信机器人 webhook URL。
        """
        self._webhook_url = webhook_url
        self._enabled = webhook_url is not None

    async def send_text(self, content: str, mentioned_list: Optional[list[str]] = None) -> bool:
        """发送文本消息。

        Args:
            content: 消息内容。
            mentioned_list: @成员列表（手机号）。

        Returns:
            是否发送成功。
        """
        if not self._enabled:
            log_operation("企业微信通知", "未配置 webhook，跳过")
            return False

        try:
            payload = {
                "msgtype": "text",
                "text": {
                    "content": content,
                }
            }
            if mentioned_list:
                payload["text"]["mentioned_list"] = mentioned_list

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self._webhook_url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    if resp.status == 200:
                        result = await resp.json()
                        if result.get("errcode") == 0:
                            log_operation("企业微信通知", "发送成功")
                            return True
                        else:
                            log_error("企业微信通知", f"发送失败: {result}")
                    else:
                        log_error("企业微信通知", f"HTTP {resp.status}")
            return False
        except Exception as e:
            log_error("企业微信通知异常", e)
            return False

    async def send_markdown(self, content: str) -> bool:
        """发送 Markdown 消息。

        Args:
            content: Markdown 格式内容。

        Returns:
            是否发送成功。
        """
        if not self._enabled:
            return False

        try:
            payload = {
                "msgtype": "markdown",
                "markdown": {
                    "content": content,
                }
            }

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self._webhook_url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    if resp.status == 200:
                        result = await resp.json()
                        if result.get("errcode") == 0:
                            log_operation("企业微信通知", "Markdown 发送成功")
                            return True
                        else:
                            log_error("企业微信通知", f"发送失败: {result}")
                    else:
                        log_error("企业微信通知", f"HTTP {resp.status}")
            return False
        except Exception as e:
            log_error("企业微信通知异常", e)
            return False


class AlertManager:
    """告警管理器。"""

    def __init__(
        self,
        wechat_notifier: Optional[WeChatWorkNotifier] = None,
        alert_threshold: int = 3
    ) -> None:
        """初始化告警管理器。

        Args:
            wechat_notifier: 企业微信通知器实例。
            alert_threshold: 连续失败次数阈值，超过则发送告警。
        """
        self._notifier = wechat_notifier
        self._threshold = alert_threshold
        self._failure_count = 0
        self._last_alert_time = 0
        self._alert_cooldown = 300  # 5分钟冷却期

    async def record_success(self, operation: str) -> None:
        """记录操作成功。

        Args:
            operation: 操作名称。
        """
        self._failure_count = 0
        log_operation("告警管理", f"{operation} 成功")

    async def record_failure(self, operation: str, error: str) -> None:
        """记录操作失败，必要时发送告警。

        Args:
            operation: 操作名称。
            error: 错误信息。
        """
        self._failure_count += 1
        log_error(f"告警管理: {operation} 失败", error)

        if self._failure_count >= self._threshold:
            current_time = time.time()
            if current_time - self._last_alert_time > self._alert_cooldown:
                await self._send_alert(operation, error)
                self._last_alert_time = current_time

    async def _send_alert(self, operation: str, error: str) -> None:
        """发送告警通知。

        Args:
            operation: 操作名称。
            error: 错误信息。
        """
        if not self._notifier:
            return

        content = (
            f"**财务共享平台自动化告警**\n\n"
            f"**告警级别**: {AlertLevel.ERROR}\n"
            f"**操作**: {operation}\n"
            f"**错误**: {error}\n"
            f"**连续失败次数**: {self._failure_count}\n"
            f"**时间**: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            f"请及时检查系统状态。"
        )

        await self._notifier.send_markdown(content)

    async def send_status_report(self, report_data: dict) -> None:
        """发送状态报告。

        Args:
            report_data: 报告数据字典。
        """
        if not self._notifier:
            return

        total = report_data.get("total", 0)
        completed = report_data.get("completed", 0)
        failed = report_data.get("failed", 0)
        success_rate = (completed / total * 100) if total > 0 else 0

        status_emoji = "✅" if success_rate >= 90 else "⚠️" if success_rate >= 70 else "❌"

        content = (
            f"**财务共享平台自动化状态报告** {status_emoji}\n\n"
            f"**处理统计**:\n"
            f"- 总记录数: {total}\n"
            f"- 已完成: {completed}\n"
            f"- 失败: {failed}\n"
            f"- 成功率: {success_rate:.1f}%\n\n"
            f"**时间**: {time.strftime('%Y-%m-%d %H:%M:%S')}"
        )

        await self._notifier.send_markdown(content)


def create_notifier_from_config() -> Optional[WeChatWorkNotifier]:
    """从配置创建通知器实例。

    Returns:
        WeChatWorkNotifier 实例或 None。
    """
    try:
        from config import WECHAT_WEBHOOK_URL
        if WECHAT_WEBHOOK_URL:
            return WeChatWorkNotifier(WECHAT_WEBHOOK_URL)
    except (ImportError, AttributeError):
        pass
    return None


class SyncAlertProxy:
    """AlertManager 的同步包装，供纯同步调度层（如 run_platform.py）使用。

    内部用 asyncio.run() 桥接 async AlertManager 方法。
    无 webhook 时 AlertManager 自动降级为纯日志，不会报错。
    """

    def __init__(self, alert_manager: AlertManager) -> None:
        self._mgr = alert_manager

    def record_success(self, operation: str) -> None:
        """同步记录操作成功。"""
        try:
            asyncio.run(self._mgr.record_success(operation))
        except RuntimeError:
            # 已有事件循环时（罕见），降级为纯日志
            log_operation("告警管理(同步)", f"{operation} 成功")

    def record_failure(self, operation: str, error: str) -> None:
        """同步记录操作失败，必要时发送告警。"""
        try:
            asyncio.run(self._mgr.record_failure(operation, error))
        except RuntimeError:
            log_error(f"告警管理(同步): {operation} 失败", error)

    def send_status_report(self, report_data: dict) -> None:
        """同步发送状态报告。"""
        try:
            asyncio.run(self._mgr.send_status_report(report_data))
        except RuntimeError:
            log_operation("告警管理(同步)", "状态报告发送跳过（事件循环冲突）")


def create_sync_alert_proxy(threshold: int = 1) -> SyncAlertProxy:
    """工厂函数：创建同步告警代理，自动从配置读取 webhook。

    Args:
        threshold: 连续失败次数阈值（离线管线默认 1，即首次失败即告警）。

    Returns:
        SyncAlertProxy 实例。
    """
    notifier = create_notifier_from_config()
    mgr = AlertManager(wechat_notifier=notifier, alert_threshold=threshold)
    return SyncAlertProxy(mgr)
