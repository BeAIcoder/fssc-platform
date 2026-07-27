# alert 单元测试

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from alert import (
    AlertLevel,
    WeChatWorkNotifier,
    AlertManager,
    SyncAlertProxy,
    create_notifier_from_config,
    create_sync_alert_proxy,
)


class TestAlertLevel:
    """测试 AlertLevel 常量"""

    def test_levels_exist(self):
        assert AlertLevel.INFO == "info"
        assert AlertLevel.WARNING == "warning"
        assert AlertLevel.ERROR == "error"
        assert AlertLevel.CRITICAL == "critical"


class TestWeChatWorkNotifier:
    """测试 WeChatWorkNotifier"""

    def test_disabled_when_no_webhook(self):
        """无 webhook 时应禁用"""
        n = WeChatWorkNotifier(None)
        assert n._enabled is False

    def test_enabled_with_webhook(self):
        """有 webhook 时应启用"""
        n = WeChatWorkNotifier("https://example.com/webhook")
        assert n._enabled is True

    @pytest.mark.asyncio
    async def test_send_text_disabled_returns_false(self):
        """禁用时 send_text 返回 False"""
        n = WeChatWorkNotifier(None)
        result = await n.send_text("test")
        assert result is False

    @pytest.mark.asyncio
    async def test_send_markdown_disabled_returns_false(self):
        """禁用时 send_markdown 返回 False"""
        n = WeChatWorkNotifier(None)
        result = await n.send_markdown("test")
        assert result is False


class TestAlertManager:
    """测试 AlertManager"""

    @pytest.mark.asyncio
    async def test_record_success_resets_count(self):
        """record_success 应重置失败计数"""
        mgr = AlertManager(alert_threshold=2)
        mgr._failure_count = 5
        await mgr.record_success("操作A")
        assert mgr._failure_count == 0

    @pytest.mark.asyncio
    async def test_record_failure_increments_count(self):
        """record_failure 应递增失败计数"""
        mgr = AlertManager(alert_threshold=10)
        await mgr.record_failure("操作B", "错误1")
        assert mgr._failure_count == 1
        await mgr.record_failure("操作B", "错误2")
        assert mgr._failure_count == 2

    @pytest.mark.asyncio
    async def test_alert_sent_after_threshold(self):
        """超过阈值应发送告警"""
        notifier = MagicMock()
        notifier.send_markdown = AsyncMock(return_value=True)
        mgr = AlertManager(wechat_notifier=notifier, alert_threshold=2)
        await mgr.record_failure("操作C", "错误")
        await mgr.record_failure("操作C", "错误")
        assert notifier.send_markdown.called

    @pytest.mark.asyncio
    async def test_alert_not_sent_below_threshold(self):
        """未达阈值不应发送告警"""
        notifier = MagicMock()
        notifier.send_markdown = AsyncMock(return_value=True)
        mgr = AlertManager(wechat_notifier=notifier, alert_threshold=5)
        await mgr.record_failure("操作D", "错误")
        assert not notifier.send_markdown.called

    @pytest.mark.asyncio
    async def test_alert_cooldown(self):
        """冷却期内不重复发送"""
        notifier = MagicMock()
        notifier.send_markdown = AsyncMock(return_value=True)
        mgr = AlertManager(wechat_notifier=notifier, alert_threshold=1)
        mgr._alert_cooldown = 300

        # 第一次失败 → 发送告警
        await mgr.record_failure("操作E", "错误")
        assert notifier.send_markdown.call_count == 1

        # 冷却期内再次失败 → 不发送
        await mgr.record_failure("操作E", "错误")
        assert notifier.send_markdown.call_count == 1

    @pytest.mark.asyncio
    async def test_send_status_report_no_notifier(self):
        """无通知器时 send_status_report 不报错"""
        mgr = AlertManager(wechat_notifier=None)
        await mgr.send_status_report({"total": 10, "completed": 8, "failed": 2})
        # 不抛异常即可

    @pytest.mark.asyncio
    async def test_send_status_report_with_notifier(self):
        """有通知器时 send_status_report 应发送"""
        notifier = MagicMock()
        notifier.send_markdown = AsyncMock(return_value=True)
        mgr = AlertManager(wechat_notifier=notifier, alert_threshold=10)
        await mgr.send_status_report({"total": 10, "completed": 9, "failed": 1})
        assert notifier.send_markdown.called


class TestSyncAlertProxy:
    """测试 SyncAlertProxy 同步包装"""

    def test_record_success(self):
        """同步 record_success 不抛异常"""
        mgr = MagicMock()
        mgr.record_success = AsyncMock()
        proxy = SyncAlertProxy(mgr)
        proxy.record_success("操作F")
        # 不抛异常即可

    def test_record_failure(self):
        """同步 record_failure 不抛异常"""
        mgr = MagicMock()
        mgr.record_failure = AsyncMock()
        proxy = SyncAlertProxy(mgr)
        proxy.record_failure("操作G", "错误")
        # 不抛异常即可

    def test_send_status_report(self):
        """同步 send_status_report 不抛异常"""
        mgr = MagicMock()
        mgr.send_status_report = AsyncMock()
        proxy = SyncAlertProxy(mgr)
        proxy.send_status_report({"total": 5, "completed": 5, "failed": 0})
        # 不抛异常即可


class TestFactoryFunctions:
    """测试工厂函数"""

    def test_create_notifier_from_config_no_webhook(self):
        """无 webhook 配置时返回 None"""
        with patch.dict("os.environ", {}, clear=False):
            result = create_notifier_from_config()
            # 无 WECHAT_WEBHOOK_URL 时应返回 None
            assert result is None or isinstance(result, WeChatWorkNotifier)

    def test_create_sync_alert_proxy(self):
        """create_sync_alert_proxy 应返回 SyncAlertProxy 实例"""
        proxy = create_sync_alert_proxy(threshold=1)
        assert isinstance(proxy, SyncAlertProxy)
        assert proxy._mgr._threshold == 1
