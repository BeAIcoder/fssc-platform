# -*- coding: utf-8 -*-
"""业主租金 / 进项抵扣 GUI 的验证码弹窗与消息轮询回归测试。

2026-12-06 现象：三个工具验证码弹窗「弹不出来」，界面像卡住。
根因之一是业主/进项两个 GUI 的 _poll_queue 只在 queue.Empty 时退出，
弹窗创建异常（如 grab_set 早于窗口可见）会让 after 链断掉，后续
captcha/done/error 消息永远不再处理。本文件锁住该行为。
"""

import queue
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import input_vat_gui as ivg
import owner_rent_gui as org


class FakeVar:
    def __init__(self, value=""):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


def make_gui(cls):
    g = cls.__new__(cls)
    g._msg_queue = queue.Queue()
    g.root = MagicMock()
    g.status_var = FakeVar("就绪")
    g.progress_var = FakeVar("")
    g._captcha_result = None
    g._captcha_done = None
    g._captcha_dialog = None
    return g


def test_poll_queue_handler_exception_does_not_stop_after_chain():
    for cls, mod in ((org.OwnerRentGUI, org), (ivg.InputVatGUI, ivg)):
        g = make_gui(cls)
        g._append_log = MagicMock(side_effect=RuntimeError("界面渲染炸了"))
        g._msg_queue.put(("log", "会炸的消息"))
        g._msg_queue.put(("status", "仍然存活"))
        with patch.object(mod, "log_error") as log_error:
            g._poll_queue()
        assert g.status_var.get() == "仍然存活"
        log_error.assert_called_once()
        assert g.root.after.call_count == 1


def test_poll_queue_captcha_exception_does_not_stop_after_chain():
    for cls, mod in ((org.OwnerRentGUI, org), (ivg.InputVatGUI, ivg)):
        g = make_gui(cls)
        g._append_log = MagicMock()
        g._show_captcha_dialog = MagicMock(side_effect=RuntimeError("弹窗炸了"))
        g._msg_queue.put(("captcha", "x.png"))
        g._msg_queue.put(("status", "仍然存活"))
        with patch.object(mod, "log_error") as log_error:
            g._poll_queue()
        assert g.status_var.get() == "仍然存活"
        log_error.assert_called_once()
        assert g.root.after.call_count == 1


def test_cancel_captcha_dialog_wakes_worker():
    for cls in (org.OwnerRentGUI, ivg.InputVatGUI):
        g = make_gui(cls)
        g._captcha_result = {"value": "old"}
        g._captcha_done = threading.Event()
        dialog = MagicMock()
        dialog.winfo_exists.return_value = True
        g._captcha_dialog = dialog
        g._cancel_captcha_dialog()
        assert g._captcha_result["value"] is None
        assert g._captcha_done.is_set()
        assert g._captcha_dialog is None
        dialog.destroy.assert_called_once()
