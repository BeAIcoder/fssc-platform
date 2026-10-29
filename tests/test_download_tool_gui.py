"""download_tool_gui.py 单元测试。

覆盖策略：该模块主体是 tkinter GUI 与 playwright 浏览器编排，只测与
GUI/浏览器/网络/文件系统副作用解耦的纯逻辑——
  - 模块级常量 PROJECT_OPTIONS / SOURCE_OPTIONS / DEFAULT_DATE_START
  - _resolve_browsers_dir：frozen 模式下 browsers/ 目录定位
  - _ensure_browsers：已存在时强制指向；缺失时走 playwright 下载编排
    （subprocess/驱动解析全部 mock，不触网）
  - DownloadToolGUI._start：输入校验分支 + 下载任务 job 字典拼装
  - _set_running / _log / _append_log / _stop / _select_path / _select_receipt_dir
  - _poll_queue：log/status/progress/captcha/done/stopped/error 消息分发
  - _start_match：回单匹配前置校验 + job 拼装
  - _captcha_handler：临时图片落盘、入队前先赋值（竞态防护）、
    用户输入/取消/超时三种返回与临时文件清理
  - _run_job：asyncio 包装与异常兜底
  - _run_match_job：receipt_matcher 全流程 mock 后的消息与统计拼装
  - _async_job：config/auth/navigator 地址覆盖传播、汇总文案、
    登录/导航/停止各分支、browsers 就绪检查、DEBUG 日志开关、关闭超时保护
  - main()：Tk 启动流程

GUI 实例一律用 __new__ 绕过 __init__（tk 变量用 FakeVar 桩替代），
浏览器（BrowserManager/AuthManager/Navigator/PaymentDownloader）、
receipt_matcher、subprocess、messagebox/filedialog、threading.Thread 均 mock。
"""

import asyncio
import os
import queue as queue_mod
import re
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import download_tool_gui as dtg
import auth as auth_mod
import config as config_mod
import logger as logger_mod
import navigator as navigator_mod


# ---------------------------------------------------------------------------
# 测试辅助
# ---------------------------------------------------------------------------

class FakeVar:
    """替代 tk.StringVar / tk.BooleanVar 的最小桩（只有 get/set）。"""

    def __init__(self, value=""):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


def drain(q):
    """把 Queue 中的消息全部取出为列表。"""
    items = []
    while True:
        try:
            items.append(q.get_nowait())
        except queue_mod.Empty:
            return items


@pytest.fixture
def gui(tmp_path):
    """绕过 __init__ 构造 DownloadToolGUI，仅装配被测方法依赖的属性。"""
    g = dtg.DownloadToolGUI.__new__(dtg.DownloadToolGUI)
    g.root = MagicMock()
    g.username_var = FakeVar("alice")
    g.password_var = FakeVar("pw123")
    g.portal_var = FakeVar("https://portal.test")
    g.fssc_var = FakeVar("https://fssc.test")
    g.date_start_var = FakeVar("2026-07-01")
    g.date_end_var = FakeVar("")
    g.path_var = FakeVar(str(tmp_path / "out"))
    g.headless_var = FakeVar(True)
    g.debug_var = FakeVar(False)
    g.receipts_dir_var = FakeVar("")
    g.project_vars = {code: FakeVar(True) for _label, code in dtg.PROJECT_OPTIONS}
    g.source_vars = {s: FakeVar(True) for s in dtg.SOURCE_OPTIONS}
    g.status_var = FakeVar("就绪")
    g.progress_var = FakeVar("就绪")
    g.start_btn = MagicMock()
    g.stop_btn = MagicMock()
    g.match_btn = MagicMock()
    g.match_merge_btn = MagicMock()
    g.log_text = MagicMock()
    g._msg_queue = queue_mod.Queue()
    g._stop_event = threading.Event()
    g._running = False
    g._worker = None
    g._captcha_result = None
    g._captcha_done = threading.Event()
    g._captcha_token = None
    g._captcha_dialog = None
    return g


@pytest.fixture
def record_thread(monkeypatch):
    """把 download_tool_gui.threading.Thread 换成记录型假线程。"""
    created = []

    class RecordingThread:
        def __init__(self, target=None, args=(), daemon=None, kwargs=None):
            self.target = target
            self.args = args
            self.daemon = daemon
            self.started = False
            created.append(self)

        def start(self):
            self.started = True

    monkeypatch.setattr(dtg.threading, "Thread", RecordingThread)
    return created


def make_job(tmp_path, **overrides):
    """构造 _async_job 使用的 job 字典（默认值合法）。"""
    job = {
        "username": "alice",
        "password": "pw123",
        "portal": "https://p.test",
        "fssc": "https://f.test",
        "date_start": "2026-07-01",
        "date_end": "2026-07-31",
        "sources": ["付款单"],
        "target_codes": {"90000"},
        "output_dir": tmp_path / "out",
        "headless": True,
        "debug": False,
        "browsers_dir": None,
    }
    job.update(overrides)
    return job


@pytest.fixture
def async_env(gui, monkeypatch):
    """ mock 掉 _async_job 的全部外部依赖，返回调用记录字典。

    覆盖：browser_manager（sys.modules 注入假模块）、
    auth/navigator 的类属性、config 系列 URL 快照、
    PaymentDownloader / save_report / ensure_directories / _ensure_browsers。
    """
    calls = {
        "login_ok": True,
        "nav_ok": True,
        "download_results": [
            {"status": "completed"},
            {"status": "skipped"},
            {"status": "failed"},
        ],
    }

    class FakeBM:
        def __init__(self, headless=False):
            calls["headless"] = headless

        async def start(self):
            err = calls.get("start_error")
            if err is not None:
                raise err
            calls["started"] = True

        async def close(self):
            err = calls.get("close_error")
            if err is not None:
                raise err
            calls["closed"] = True

    class FakeAuth:
        def __init__(self, bm, username=None, password=None, captcha_handler=None):
            calls["auth_init"] = {
                "username": username,
                "password": password,
                "captcha_handler": captcha_handler,
            }
            self.last_error = ""

        async def login(self):
            hook = calls.get("login_hook")
            if hook is not None:
                hook()
            self.last_error = calls.get("auth_error", "")
            return calls["login_ok"]

    class FakeNavigator:
        def __init__(self, bm, username=None, password=None):
            calls["nav_init"] = {"username": username, "password": password}
            self.failed_stage = ""
            self.last_error = ""

        async def navigate_to_target(self):
            hook = calls.get("nav_hook")
            if hook is not None:
                hook()
            stage, detail = calls.get("nav_error", ("", ""))
            self.failed_stage, self.last_error = stage, detail
            return calls["nav_ok"]

        def failure_message(self, target="付款池会计"):
            msg = f"导航到{target}失败"
            if self.failed_stage:
                msg = f"导航到{target}失败（{self.failed_stage}阶段）"
            if self.last_error:
                msg += f"：\n{self.last_error}"
            return msg

    class FakeDownloader:
        def __init__(self, bm, **kwargs):
            calls["downloader_init"] = kwargs
            self.out_root = Path(kwargs["output_dir"]) / "download_payments"

        async def run(self):
            hook = calls.get("download_hook")
            if hook is not None:
                hook()
            return list(calls["download_results"])

    fake_bm_mod = types.ModuleType("browser_manager")
    fake_bm_mod.BrowserManager = FakeBM
    monkeypatch.setitem(sys.modules, "browser_manager", fake_bm_mod)

    monkeypatch.setattr(auth_mod, "AuthManager", FakeAuth)
    monkeypatch.setattr(navigator_mod, "Navigator", FakeNavigator)
    monkeypatch.setattr(dtg, "PaymentDownloader", FakeDownloader)

    def fake_save_report(results, output_root=None):
        calls["saved"] = (list(results), output_root)

    def fake_ensure_dirs():
        calls["ensure_directories"] = calls.get("ensure_directories", 0) + 1

    monkeypatch.setattr(dtg, "save_report", fake_save_report)
    monkeypatch.setattr(dtg, "ensure_directories", fake_ensure_dirs)
    monkeypatch.setattr(
        dtg, "_ensure_browsers",
        lambda d: calls.__setitem__("browsers_ensured", d),
    )

    # config/auth/navigator 的 URL 快照：预置哨兵值，验证被任务覆盖且测试后还原
    for name in ("PORTAL_URL", "FSSC_BASE_URL", "FSSC_URL", "FSSC_LOGIN_URL"):
        monkeypatch.setattr(config_mod, name, f"ORIG_{name}")
    monkeypatch.setattr(auth_mod, "PORTAL_URL", "ORIG_AUTH_PORTAL")
    monkeypatch.setattr(auth_mod, "FSSC_URL", "ORIG_AUTH_FSSC")
    monkeypatch.setattr(navigator_mod, "PORTAL_URL", "ORIG_NAV_PORTAL")
    monkeypatch.setattr(navigator_mod, "FSSC_BASE_URL", "ORIG_NAV_FSSC")
    return calls


# ---------------------------------------------------------------------------
# 模块级常量
# ---------------------------------------------------------------------------

class TestModuleConstants:
    def test_project_options_shape(self):
        assert len(dtg.PROJECT_OPTIONS) == 4
        codes = [code for _label, code in dtg.PROJECT_OPTIONS]
        assert len(set(codes)) == 4
        for label, code in dtg.PROJECT_OPTIONS:
            assert code in label  # 中文展示名内嵌公司代码
            assert code.isdigit() and len(code) == 5

    def test_source_options(self):
        assert len(dtg.SOURCE_OPTIONS) == 8
        assert len(set(dtg.SOURCE_OPTIONS)) == 8  # 无重复
        assert "发票补录单" in dtg.SOURCE_OPTIONS
        assert all(isinstance(s, str) and s for s in dtg.SOURCE_OPTIONS)

    def test_default_date_start_format(self):
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", dtg.DEFAULT_DATE_START)


# ---------------------------------------------------------------------------
# _resolve_browsers_dir / _ensure_browsers
# ---------------------------------------------------------------------------

class TestResolveBrowsersDir:
    def test_source_mode_returns_none(self, monkeypatch):
        monkeypatch.delattr(sys, "frozen", raising=False)
        assert dtg._resolve_browsers_dir() is None

    def test_frozen_points_to_exe_sibling(self, monkeypatch, tmp_path):
        exe = tmp_path / "dist" / "FsscPlatform.exe"
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(exe))
        assert dtg._resolve_browsers_dir() == tmp_path / "dist" / "browsers"


class TestEnsureBrowsers:
    def test_existing_dir_forces_env_without_download(self, tmp_path, monkeypatch):
        browsers = tmp_path / "browsers"
        browsers.mkdir()
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "stale"))
        monkeypatch.delenv("PLAYWRIGHT_DOWNLOAD_HOST", raising=False)
        run_calls = []
        monkeypatch.setattr("subprocess.run", lambda *a, **k: run_calls.append(1))
        assert dtg._ensure_browsers(browsers) is True
        # 强制指向捆绑目录（不用 setdefault：旧的错误版本可能保留 stale 值）
        assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(browsers)
        assert not run_calls

    def test_missing_dir_downloads_and_sets_env(self, tmp_path, monkeypatch):
        browsers = tmp_path / "browsers"
        monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
        monkeypatch.delenv("PLAYWRIGHT_DOWNLOAD_HOST", raising=False)
        run_calls = []

        def fake_run(cmd, env=None, capture_output=None, text=None, timeout=None):
            run_calls.append({"cmd": cmd, "env": env, "timeout": timeout})
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)
        monkeypatch.setattr(
            "playwright._impl._driver.compute_driver_executable",
            lambda: ("node.exe", "cli.js"),
        )
        assert dtg._ensure_browsers(browsers) is True
        assert browsers.is_dir()
        assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(browsers)
        assert len(run_calls) == 1
        call = run_calls[0]
        assert call["cmd"] == ["node.exe", "cli.js", "install", "chromium"]
        assert call["timeout"] == 3600
        assert call["env"]["PLAYWRIGHT_BROWSERS_PATH"] == str(browsers)
        # 默认走国内镜像（playwright 官方 CDN 国内受限）
        assert call["env"]["PLAYWRIGHT_DOWNLOAD_HOST"] == \
            "https://cdn.npmmirror.com/binaries/playwright"

    def test_user_download_host_is_preserved(self, tmp_path, monkeypatch):
        browsers = tmp_path / "browsers"
        monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
        monkeypatch.setenv("PLAYWRIGHT_DOWNLOAD_HOST", "https://mirror.local/pw")
        run_calls = []

        def fake_run(cmd, env=None, **kwargs):
            run_calls.append(env)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)
        monkeypatch.setattr(
            "playwright._impl._driver.compute_driver_executable",
            lambda: ("node", "cli.js"),
        )
        assert dtg._ensure_browsers(browsers) is True
        assert run_calls[0]["PLAYWRIGHT_DOWNLOAD_HOST"] == "https://mirror.local/pw"

    def test_download_failure_raises_runtime_error(self, tmp_path, monkeypatch):
        browsers = tmp_path / "browsers"
        monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
        monkeypatch.delenv("PLAYWRIGHT_DOWNLOAD_HOST", raising=False)
        monkeypatch.setattr(
            "subprocess.run",
            lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="E" * 600),
        )
        monkeypatch.setattr(
            "playwright._impl._driver.compute_driver_executable",
            lambda: ("node", "cli.js"),
        )
        with pytest.raises(RuntimeError, match="浏览器下载失败"):
            dtg._ensure_browsers(browsers)

    def test_driver_unavailable_falls_back_to_playwright_cli(self, tmp_path, monkeypatch):
        """playwright 驱动不可用时回退到 PATH 上的 playwright CLI。"""
        browsers = tmp_path / "browsers"
        monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
        monkeypatch.delenv("PLAYWRIGHT_DOWNLOAD_HOST", raising=False)
        run_calls = []

        def fake_run(cmd, env=None, **kwargs):
            run_calls.append(cmd)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)
        # 令 `from playwright._impl._driver import compute_driver_executable` 抛 ImportError
        monkeypatch.setitem(sys.modules, "playwright._impl._driver", None)
        assert dtg._ensure_browsers(browsers) is True
        assert run_calls[0] == ["playwright", "install", "chromium"]


# ---------------------------------------------------------------------------
# _start：输入校验 + job 拼装
# ---------------------------------------------------------------------------

class TestStartValidation:
    def test_missing_username_warns(self, gui, record_thread):
        gui.username_var.set("   ")
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start()
        warn.assert_called_once()
        assert warn.call_args[0][1] == "请填写用户名和密码"
        assert record_thread == []
        assert gui._running is False

    def test_missing_password_warns(self, gui, record_thread):
        gui.password_var.set("")
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start()
        warn.assert_called_once()
        assert warn.call_args[0][1] == "请填写用户名和密码"
        assert record_thread == []

    def test_missing_urls_warns(self, gui, record_thread):
        gui.portal_var.set("")
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start()
        warn.assert_called_once()
        assert warn.call_args[0][1] == "请填写门户地址和 FSSC 地址"
        assert record_thread == []

    def test_missing_dates_warns(self, gui, record_thread):
        gui.date_start_var.set("  ")
        gui.date_end_var.set("")
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start()
        warn.assert_called_once()
        assert "日期起止" in warn.call_args[0][1]
        assert record_thread == []

    def test_no_project_selected_warns(self, gui, record_thread):
        for v in gui.project_vars.values():
            v.set(False)
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start()
        warn.assert_called_once()
        assert warn.call_args[0][1] == "请至少选择一个项目"
        assert record_thread == []

    def test_no_source_selected_warns(self, gui, record_thread):
        for v in gui.source_vars.values():
            v.set(False)
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start()
        warn.assert_called_once()
        assert warn.call_args[0][1] == "请至少选择一种单据类型"
        assert record_thread == []

    def test_running_guard_returns_early(self, gui, record_thread):
        gui._running = True
        gui.username_var.set("")  # 即使输入非法也不应弹提示
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start()
        warn.assert_not_called()
        assert record_thread == []
        assert drain(gui._msg_queue) == []


class TestStartJobAssembly:
    def test_job_dict(self, gui, tmp_path, record_thread):
        out = tmp_path / "save"
        gui.path_var.set(str(out))
        gui.date_start_var.set("  2026-07-01  ")
        gui.date_end_var.set(" 2026-07-31 ")
        gui.headless_var.set(False)
        gui.debug_var.set(True)
        gui.source_vars["差旅报销单"].set(False)
        gui.project_vars["90003"].set(False)

        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start()
        warn.assert_not_called()

        assert len(record_thread) == 1
        thread = record_thread[0]
        assert thread.target == gui._run_job  # bound method用 == 比较（每次访问生成新对象）
        assert thread.daemon is True
        assert thread.started is True

        job = thread.args[0]
        assert job["username"] == "alice"
        assert job["password"] == "pw123"
        assert job["portal"] == "https://portal.test"
        assert job["fssc"] == "https://fssc.test"
        assert job["date_start"] == "2026-07-01"  # 去空白
        assert job["date_end"] == "2026-07-31"
        # sources 保持 SOURCE_OPTIONS 顺序且剔除未勾选项
        assert job["sources"] == [s for s in dtg.SOURCE_OPTIONS if s != "差旅报销单"]
        assert job["target_codes"] == {"90000", "90002", "90001"}
        assert job["output_dir"] == out
        assert out.is_dir()  # 保存路径已创建
        assert job["headless"] is False
        assert job["debug"] is True
        assert job["browsers_dir"] == dtg._resolve_browsers_dir()

        # 运行态与消息队列
        assert gui._running is True
        assert gui._stop_event.is_set() is False
        gui.start_btn.config.assert_called_with(state=dtg.tk.DISABLED)
        assert drain(gui._msg_queue) == [
            ("log", "开始下载任务…"),
            ("status", "运行中"),
        ]

    def test_empty_path_falls_back_to_output_dir(self, gui, tmp_path, monkeypatch,
                                                 record_thread):
        fallback = tmp_path / "fallback_out"
        monkeypatch.setattr(dtg, "OUTPUT_DIR", fallback)
        gui.path_var.set("  ")
        with patch.object(dtg.messagebox, "showwarning"):
            gui._start()
        job = record_thread[0].args[0]
        assert job["output_dir"] == fallback
        assert fallback.is_dir()

    def test_save_path_is_created(self, gui, tmp_path, record_thread):
        nested = tmp_path / "a" / "b" / "c"
        gui.path_var.set(str(nested))
        with patch.object(dtg.messagebox, "showwarning"):
            gui._start()
        assert nested.is_dir()


# ---------------------------------------------------------------------------
# 界面辅助 / 运行态
# ---------------------------------------------------------------------------

class TestStateHelpers:
    def test_set_running_toggles_buttons(self, gui):
        gui._set_running(True)
        assert gui._running is True
        gui.start_btn.config.assert_called_with(state=dtg.tk.DISABLED)
        gui.stop_btn.config.assert_called_with(state=dtg.tk.NORMAL)
        gui.match_btn.config.assert_called_with(state=dtg.tk.DISABLED)
        gui.match_merge_btn.config.assert_called_with(state=dtg.tk.DISABLED)

        gui._set_running(False)
        assert gui._running is False
        gui.start_btn.config.assert_called_with(state=dtg.tk.NORMAL)
        gui.stop_btn.config.assert_called_with(state=dtg.tk.DISABLED)
        gui.match_merge_btn.config.assert_called_with(state=dtg.tk.NORMAL)

    def test_log_queues_message(self, gui):
        gui._log("你好")
        assert drain(gui._msg_queue) == [("log", "你好")]

    def test_append_log_writes_and_restores_state(self, gui):
        gui._append_log("hello")
        assert gui.log_text.config.call_count == 2
        gui.log_text.config.assert_any_call(state=dtg.tk.NORMAL)
        gui.log_text.config.assert_any_call(state=dtg.tk.DISABLED)
        gui.log_text.insert.assert_called_once_with(dtg.tk.END, "hello\n")
        gui.log_text.see.assert_called_once_with(dtg.tk.END)

    def test_stop_when_idle_is_noop(self, gui):
        gui._running = False
        gui._stop()
        assert gui._stop_event.is_set() is False
        assert gui.status_var.get() == "就绪"
        assert drain(gui._msg_queue) == []

    def test_stop_when_running_requests_stop(self, gui):
        gui._running = True
        gui._stop()
        assert gui._stop_event.is_set() is True
        assert gui.status_var.get() == "正在停止…（等待当前步骤完成）"
        gui.log_text.insert.assert_called_once_with(dtg.tk.END, "收到停止请求…\n")

    def test_stop_cancels_pending_captcha_dialog(self, gui):
        gui._running = True
        result = {"value": "half-typed"}
        done = threading.Event()
        gui._captcha_result = result
        gui._captcha_done = done
        gui._stop()
        assert result["value"] is None
        assert done.is_set()

    def test_login_error_focuses_password_entry(self, gui):
        gui.password_entry = MagicMock()
        with patch.object(dtg.messagebox, "showerror") as err:
            gui._handle_message("error", "登录失败：用户名或密码错误。")
        err.assert_called_once()
        gui.password_entry.focus_set.assert_called_once()
        gui.password_entry.select_range.assert_called_once_with(0, dtg.tk.END)

    def test_non_login_error_does_not_touch_password_entry(self, gui):
        gui.password_entry = MagicMock()
        with patch.object(dtg.messagebox, "showerror"):
            gui._handle_message("error", "导航到付款池会计失败")
        gui.password_entry.focus_set.assert_not_called()

    def test_select_path_sets_var(self, gui):
        with patch.object(dtg.filedialog, "askdirectory", return_value="D:/picked"):
            gui._select_path()
        assert gui.path_var.get() == "D:/picked"

    def test_open_output_dir_creates_and_opens(self, gui, tmp_path):
        """打开目录：缺失时先创建，再用系统默认方式打开。"""
        target = tmp_path / "out" / "2609"
        gui.path_var = FakeVar(str(target))
        with patch.object(dtg.os, "startfile", create=True) as startfile:
            gui._open_output_dir()
        assert target.is_dir()
        startfile.assert_called_once_with(str(target))

    def test_open_output_dir_reports_error(self, gui, tmp_path):
        """打开失败时弹错误框，不抛出。"""
        gui.path_var = FakeVar(str(tmp_path / "out"))
        with patch.object(dtg.os, "startfile", create=True, side_effect=OSError("no shell")), \
             patch.object(dtg.messagebox, "showerror") as err:
            gui._open_output_dir()
        err.assert_called_once()

    def test_resolve_output_dir_relative_existing(self, gui, tmp_path, monkeypatch):
        """相对路径优先落到工作目录下的同名目录。"""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "output").mkdir()
        gui.path_var = FakeVar("output")
        assert gui._resolve_output_dir() == tmp_path / "output"

    def test_select_path_empty_keeps_value(self, gui, tmp_path):
        original = str(tmp_path / "out")
        gui.path_var.set(original)
        with patch.object(dtg.filedialog, "askdirectory", return_value=""):
            gui._select_path()
        assert gui.path_var.get() == original

    def test_select_receipt_dir(self, gui):
        with patch.object(dtg.filedialog, "askdirectory", return_value="D:/receipts"):
            gui._select_receipt_dir()
        assert gui.receipts_dir_var.get() == "D:/receipts"


# ---------------------------------------------------------------------------
# _poll_queue：消息分发
# ---------------------------------------------------------------------------

class TestPollQueue:
    def test_all_message_kinds_dispatched(self, gui):
        seen = {"log": [], "status": [], "progress": [], "captcha": [], "running": []}
        gui._append_log = lambda line: seen["log"].append(line)
        gui._show_captcha_dialog = lambda p: seen["captcha"].append(p)
        gui._set_running = lambda r: seen["running"].append(r)

        with patch.object(dtg.messagebox, "showinfo") as info, \
                patch.object(dtg.messagebox, "showerror") as err:
            gui._msg_queue.put(("log", "line1"))
            gui._msg_queue.put(("status", "运行中"))
            gui._msg_queue.put(("progress", "3/5"))
            gui._msg_queue.put(("captcha", r"C:\tmp\captcha.png"))
            gui._msg_queue.put(("done", "全部完成"))
            gui._msg_queue.put(("stopped", "已停止"))
            gui._msg_queue.put(("error", "任务炸了"))
            gui._msg_queue.put(("unknown_kind", "应被忽略"))
            gui._poll_queue()

        assert seen["log"] == ["line1", "全部完成", "已停止"]  # done/stopped 均写日志
        assert seen["progress"] == []
        assert gui.progress_var.get() == "3/5"
        assert gui.status_var.get() == "失败"  # 最后一条 error 覆盖
        assert seen["captcha"] == [r"C:\tmp\captcha.png"]
        assert seen["running"] == [False, False, False]  # done/stopped/error
        info.assert_called_once_with("完成", "全部完成")
        err.assert_called_once_with("错误", "任务炸了")
        gui.root.after.assert_called_once_with(200, gui._poll_queue)
        assert gui._msg_queue.empty()

    def test_empty_queue_only_reschedules(self, gui):
        gui._poll_queue()
        assert gui._msg_queue.empty()
        gui.root.after.assert_called_once_with(200, gui._poll_queue)

    def test_handler_exception_does_not_stop_polling(self, gui):
        """单条消息处理异常不能让 after 轮询链断掉（否则只能重启程序）。"""
        gui._append_log = MagicMock(side_effect=RuntimeError("界面渲染炸了"))
        gui._msg_queue.put(("log", "会炸的消息"))
        gui._msg_queue.put(("status", "仍然存活"))

        with patch.object(dtg, "log_error") as log_error:
            gui._poll_queue()

        assert gui.status_var.get() == "仍然存活"
        log_error.assert_called_once()
        assert log_error.call_args[0][0] == "处理界面消息失败"
        gui.root.after.assert_called_once_with(200, gui._poll_queue)
        assert gui._msg_queue.empty()

    def test_destroyed_root_does_not_propagate_tcl_error(self, gui):
        gui.root.after.side_effect = dtg.tk.TclError("application has been destroyed")
        gui._poll_queue()  # 不应抛异常
        gui.root.after.assert_called_once_with(200, gui._poll_queue)


# ---------------------------------------------------------------------------
# _captcha_handler：竞态防护 / 返回值 / 清理
# ---------------------------------------------------------------------------

class TestCaptchaHandler:
    def test_roundtrip_returns_user_input_and_cleans_up(self, gui, tmp_path,
                                                        monkeypatch):
        monkeypatch.setattr(dtg.tempfile, "gettempdir", lambda: str(tmp_path))
        observed = {}

        class ObservingQueue(queue_mod.Queue):
            def put(self, item, *args, **kwargs):
                if isinstance(item, tuple) and item[0] == "captcha":
                    # 回归点：入队 captcha 前 result/done 必须已就绪，
                    # 否则主线程可能 set 到旧 Event 导致空等
                    payload = item[1]
                    observed["result_ready"] = gui._captcha_result is not None
                    observed["done_ready"] = gui._captcha_done is not None
                    observed["token_ready"] = payload["token"] == gui._captcha_token
                    observed["file_exists"] = Path(payload["path"]).exists()
                    gui._captcha_result["value"] = "Ab12"
                    gui._captcha_done.set()
                super().put(item, *args, **kwargs)

        gui._msg_queue = ObservingQueue()
        holder = {}

        def worker():
            holder["value"] = gui._captcha_handler(b"fake-png-bytes")

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=5)
        assert not t.is_alive()
        assert holder["value"] == "Ab12"
        assert observed["result_ready"] is True
        assert observed["done_ready"] is True
        assert observed["token_ready"] is True
        assert observed["file_exists"] is True
        # 临时文件名唯一（不再使用固定 captcha_<pid>.png）
        assert list(tmp_path.glob("captcha_*.png")) == []
        # 结束后清理临时文件与句柄
        assert gui._captcha_result is None
        assert gui._captcha_token is None

    def test_refresh_sentinel_returned(self, gui, tmp_path, monkeypatch):
        monkeypatch.setattr(dtg.tempfile, "gettempdir", lambda: str(tmp_path))

        class ObservingQueue(queue_mod.Queue):
            def put(self, item, *args, **kwargs):
                if isinstance(item, tuple) and item[0] == "captcha":
                    gui._captcha_result["value"] = auth_mod.CAPTCHA_REFRESH
                    gui._captcha_done.set()
                super().put(item, *args, **kwargs)

        gui._msg_queue = ObservingQueue()
        assert gui._captcha_handler(b"bytes") == auth_mod.CAPTCHA_REFRESH
        assert gui._captcha_result is None
        assert list(tmp_path.glob("captcha_*.png")) == []

    def test_cancel_returns_none(self, gui, tmp_path, monkeypatch):
        monkeypatch.setattr(dtg.tempfile, "gettempdir", lambda: str(tmp_path))

        class ObservingQueue(queue_mod.Queue):
            def put(self, item, *args, **kwargs):
                if isinstance(item, tuple) and item[0] == "captcha":
                    gui._captcha_done.set()  # 模拟用户取消，value 保持 None
                super().put(item, *args, **kwargs)

        gui._msg_queue = ObservingQueue()
        assert gui._captcha_handler(b"bytes") is None
        assert gui._captcha_result is None
        assert list(tmp_path.glob("captcha_*.png")) == []

    def test_timeout_returns_none(self, gui, tmp_path, monkeypatch):
        monkeypatch.setattr(dtg.tempfile, "gettempdir", lambda: str(tmp_path))

        class TimeoutEvent:
            def wait(self, timeout=None):
                return False  # 模拟超时

            def set(self):
                pass

            def clear(self):
                pass

        monkeypatch.setattr(dtg.threading, "Event", lambda: TimeoutEvent())
        assert gui._captcha_handler(b"bytes") is None
        assert gui._captcha_result is None
        assert list(tmp_path.glob("captcha_*.png")) == []
        # 验证码图片消息仍在队列中（等待期投递）
        assert [m[0] for m in drain(gui._msg_queue)] == ["captcha"]

    def test_old_request_timeout_does_not_clear_newer_request(self, gui, tmp_path,
                                                              monkeypatch):
        """旧请求超时清理时，不能把新请求的 result/token 清掉。"""
        monkeypatch.setattr(dtg.tempfile, "gettempdir", lambda: str(tmp_path))
        newer = {"value": "new"}

        class SwappingEvent:
            def wait(self, timeout=None):
                # 模拟等待期间新一次登录请求已经建立了自己的弹窗状态
                gui._captcha_result = newer
                gui._captcha_token = "new-token"
                return False

            def set(self):
                pass

        monkeypatch.setattr(dtg.threading, "Event", lambda: SwappingEvent())
        assert gui._captcha_handler(b"bytes") is None
        assert gui._captcha_result is newer
        assert gui._captcha_token == "new-token"
        assert list(tmp_path.glob("captcha_*.png")) == []

    def test_write_failure_returns_none(self, gui, tmp_path, monkeypatch):
        monkeypatch.setattr(dtg.tempfile, "gettempdir", lambda: str(tmp_path))
        with patch.object(Path, "write_bytes", side_effect=OSError("disk full")), \
                patch.object(dtg, "log_error") as log_error:
            assert gui._captcha_handler(b"bytes") is None
        log_error.assert_called_once()
        assert log_error.call_args[0][0] == "保存验证码图片"
        assert gui._captcha_result is None
        assert gui._msg_queue.empty()
        assert list(tmp_path.glob("captcha_*.png")) == []


# ---------------------------------------------------------------------------
# _start_match：前置校验 + job 拼装
# ---------------------------------------------------------------------------

class TestStartMatch:
    def _make_report(self, tmp_path):
        report = tmp_path / "out" / "download_payments" / "下载报告.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("{}", encoding="utf-8")
        return report

    def test_running_guard(self, gui, record_thread):
        gui._running = True
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start_match()
        warn.assert_not_called()
        assert record_thread == []

    def test_report_missing_warns(self, gui, tmp_path, record_thread):
        gui.path_var.set(str(tmp_path / "out"))
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start_match()
        warn.assert_called_once()
        msg = warn.call_args[0][1]
        assert "未找到下载报告" in msg
        assert "下载报告.json" in msg
        assert "请先完成一次下载" in msg
        assert record_thread == []

    def test_report_missing_uses_output_dir_fallback(self, gui, tmp_path,
                                                    monkeypatch, record_thread):
        fallback = tmp_path / "fb_out"
        monkeypatch.setattr(dtg, "OUTPUT_DIR", fallback)
        gui.path_var.set("")
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start_match()
        expected = fallback / "download_payments" / "下载报告.json"
        assert str(expected) in warn.call_args[0][1]

    def test_receipts_dir_empty_warns(self, gui, tmp_path, record_thread):
        self._make_report(tmp_path)
        gui.receipts_dir_var.set("  ")
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start_match()
        warn.assert_called_once()
        assert warn.call_args[0][1] == "请选择回单 PDF 目录"
        assert record_thread == []

    def test_receipts_dir_not_exists_warns(self, gui, tmp_path, record_thread):
        self._make_report(tmp_path)
        gui.receipts_dir_var.set(str(tmp_path / "no_such_dir"))
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start_match()
        warn.assert_called_once()
        assert "回单目录不存在" in warn.call_args[0][1]
        assert record_thread == []

    def test_happy_path_starts_match_thread(self, gui, tmp_path, record_thread):
        report = self._make_report(tmp_path)
        receipts = tmp_path / "receipts"
        receipts.mkdir()
        gui.receipts_dir_var.set(str(receipts))
        with patch.object(dtg.messagebox, "showwarning") as warn:
            gui._start_match()
        warn.assert_not_called()
        assert len(record_thread) == 1
        thread = record_thread[0]
        assert thread.target == gui._run_match_job
        assert thread.daemon is True
        assert thread.started is True
        assert thread.args[0] == {
            "report": report,
            "receipts_dir": str(receipts),
            "merge": False,
        }
        assert gui._running is True
        assert drain(gui._msg_queue) == [
            ("log", "开始回单匹配…"),
            ("status", "匹配中"),
        ]

    def test_merge_flag_logged_and_passed(self, gui, tmp_path, record_thread):
        report = self._make_report(tmp_path)
        receipts = tmp_path / "receipts"
        receipts.mkdir()
        gui.receipts_dir_var.set(str(receipts))
        with patch.object(dtg.messagebox, "showwarning"):
            gui._start_match(merge=True)
        assert record_thread[0].args[0]["merge"] is True
        assert drain(gui._msg_queue)[0] == ("log", "开始回单匹配…（匹配后合并）")


# ---------------------------------------------------------------------------
# _run_match_job：receipt_matcher 全流程 mock
# ---------------------------------------------------------------------------

class _FakeMatcher:
    """receipt_matcher 的假模块控制器。"""

    def __init__(self):
        self.calls = {}
        self.entries = [SimpleNamespace(no="A"), SimpleNamespace(no="B")]
        self.pdfs = [Path("r1.pdf"), Path("r2.pdf")]
        self.outcomes = [SimpleNamespace(), SimpleNamespace(), SimpleNamespace()]
        self.counter = {"一致": 1}
        self.xlsx_ok = True
        self.merge_stats = {"merged": 2}
        self.match_error = None

    def install(self, monkeypatch):
        mod = types.ModuleType("receipt_matcher")
        mod.ST_MATCHED = "一致"

        def load_records_from_report(p):
            self.calls["loaded_report"] = Path(p)
            return list(self.entries)

        def collect_receipt_pdfs(d):
            self.calls["receipts_dir_arg"] = Path(d)
            return list(self.pdfs)

        def match_records(entries, receipt_pdfs, matched_dir=None):
            if self.match_error is not None:
                raise self.match_error
            self.calls["match_args"] = (entries, receipt_pdfs, matched_dir)
            return list(self.outcomes)

        def generate_xlsx_report(outcomes, out_path):
            self.calls["xlsx_args"] = (outcomes, out_path)
            return self.xlsx_ok

        def print_summary(outcomes):
            return dict(self.counter)

        def merge_all_matched(outcomes, out_dir, download_root=None):
            self.calls["merge_args"] = (outcomes, out_dir, download_root)
            return dict(self.merge_stats)

        mod.load_records_from_report = load_records_from_report
        mod.collect_receipt_pdfs = collect_receipt_pdfs
        mod.match_records = match_records
        mod.generate_xlsx_report = generate_xlsx_report
        mod.print_summary = print_summary
        mod.merge_all_matched = merge_all_matched
        monkeypatch.setitem(sys.modules, "receipt_matcher", mod)
        return self

    @property
    def out_root(self):
        return self.calls["loaded_report"].parent / "回单匹配"


class TestRunMatchJob:
    def _make_report(self, tmp_path):
        report = tmp_path / "out" / "download_payments" / "下载报告.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("{}", encoding="utf-8")
        return report

    def _job(self, report, receipts_dir, merge=False):
        return {
            "report": report,
            "receipts_dir": str(receipts_dir),
            "merge": merge,
        }

    def test_happy_path(self, gui, tmp_path, monkeypatch):
        report = self._make_report(tmp_path)
        receipts = tmp_path / "receipts"
        receipts.mkdir()
        fm = _FakeMatcher().install(monkeypatch)
        gui._run_match_job(self._job(report, receipts))

        assert fm.calls["loaded_report"] == report
        assert fm.calls["receipts_dir_arg"] == receipts
        matched_dir = fm.out_root / "已匹配"
        assert fm.calls["match_args"] == (fm.entries, fm.pdfs, matched_dir)
        assert fm.calls["xlsx_args"][1] == fm.out_root / "回单匹配报告.xlsx"
        assert "merge_args" not in fm.calls

        msgs = drain(gui._msg_queue)
        assert ("log", f"读取下载报告: {report}") in msgs
        assert ("log", "记录 2 条，回单 PDF 2 个") in msgs
        assert ("progress", "回单切分与匹配中…") in msgs
        assert ("progress", "匹配完成 1/3") in msgs
        done = [m for m in msgs if m[0] == "done"]
        assert len(done) == 1
        summary = done[0][1]
        assert "一致 1/3 条" in summary
        assert str(fm.out_root / "回单匹配报告.xlsx") in summary
        assert str(matched_dir) in summary
        assert "已合并" not in summary

    def test_merge_path(self, gui, tmp_path, monkeypatch):
        report = self._make_report(tmp_path)
        receipts = tmp_path / "receipts"
        receipts.mkdir()
        fm = _FakeMatcher().install(monkeypatch)
        gui._run_match_job(self._job(report, receipts, merge=True))

        outcomes, out_dir, download_root = fm.calls["merge_args"]
        assert outcomes == fm.outcomes
        assert out_dir == fm.out_root / "已合并"
        assert download_root == report.parent

        msgs = drain(gui._msg_queue)
        assert ("progress", "付款单+回单合并中…") in msgs
        done = [m for m in msgs if m[0] == "done"][0][1]
        assert "已合并付款单+回单 2 条" in done
        assert "发票补录单不合并" in done

    def test_empty_entries_errors(self, gui, tmp_path, monkeypatch):
        report = self._make_report(tmp_path)
        receipts = tmp_path / "receipts"
        receipts.mkdir()
        fm = _FakeMatcher().install(monkeypatch)
        fm.entries = []
        gui._run_match_job(self._job(report, receipts))

        msgs = drain(gui._msg_queue)
        assert ("error", "下载报告为空或解析失败，请先完成一次下载") in msgs
        assert "match_args" not in fm.calls
        assert not any(m[0] == "done" for m in msgs)

    def test_no_receipt_pdfs_errors(self, gui, tmp_path, monkeypatch):
        report = self._make_report(tmp_path)
        receipts = tmp_path / "receipts"
        receipts.mkdir()
        fm = _FakeMatcher().install(monkeypatch)
        fm.pdfs = []
        gui._run_match_job(self._job(report, receipts))

        msgs = drain(gui._msg_queue)
        assert ("error", "回单目录中没有 PDF 文件") in msgs
        assert "match_args" not in fm.calls

    def test_xlsx_failure_errors(self, gui, tmp_path, monkeypatch):
        report = self._make_report(tmp_path)
        receipts = tmp_path / "receipts"
        receipts.mkdir()
        fm = _FakeMatcher().install(monkeypatch)
        fm.xlsx_ok = False
        gui._run_match_job(self._job(report, receipts))

        msgs = drain(gui._msg_queue)
        assert ("error", "报告生成失败（缺少 openpyxl 库）") in msgs
        assert not any(m[0] == "done" for m in msgs)

    def test_exception_is_caught_and_logged(self, gui, tmp_path, monkeypatch):
        report = self._make_report(tmp_path)
        receipts = tmp_path / "receipts"
        receipts.mkdir()
        fm = _FakeMatcher().install(monkeypatch)
        fm.match_error = RuntimeError("匹配炸了")
        with patch.object(dtg, "log_error") as log_error:
            gui._run_match_job(self._job(report, receipts))
        log_error.assert_called_once()
        assert log_error.call_args[0][0] == "回单匹配任务异常"
        msgs = drain(gui._msg_queue)
        assert ("error", "匹配异常: 匹配炸了") in msgs


# ---------------------------------------------------------------------------
# _run_job / main
# ---------------------------------------------------------------------------

class TestRunJob:
    def test_success_no_messages(self, gui):
        async def ok(job):
            return None

        gui._async_job = ok
        with patch.object(dtg, "log_error") as log_error:
            gui._run_job({"x": 1})
        assert drain(gui._msg_queue) == []
        log_error.assert_not_called()

    def test_exception_queues_error_and_logs(self, gui):
        async def boom(job):
            raise RuntimeError("boom")

        gui._async_job = boom
        with patch.object(dtg, "log_error") as log_error:
            gui._run_job({"x": 1})
        assert drain(gui._msg_queue) == [("error", "任务异常: boom")]
        log_error.assert_called_once()
        assert log_error.call_args[0][0] == "GUI任务异常"


class TestMain:
    def test_main_starts_gui(self):
        with patch.object(dtg.tk, "Tk") as tk_cls, \
                patch.object(dtg, "DownloadToolGUI") as gui_cls:
            root = tk_cls.return_value
            dtg.main()
            tk_cls.assert_called_once()
            gui_cls.assert_called_once_with(root)
            root.mainloop.assert_called_once()


# ---------------------------------------------------------------------------
# _async_job：地址覆盖 / 汇总 / 分支
# ---------------------------------------------------------------------------

class TestAsyncJob:
    async def test_propagates_urls_and_builds_summary(self, gui, tmp_path,
                                                      async_env):
        calls = async_env
        job = make_job(tmp_path)
        await gui._async_job(job)

        # config/auth/navigator 的 URL 快照必须同步覆盖
        assert config_mod.PORTAL_URL == "https://p.test"
        assert config_mod.FSSC_BASE_URL == "https://f.test"
        assert config_mod.FSSC_URL == "https://f.test"
        assert config_mod.FSSC_LOGIN_URL == "https://f.test/login"
        assert auth_mod.PORTAL_URL == "https://p.test"
        assert auth_mod.FSSC_URL == "https://f.test"
        assert navigator_mod.PORTAL_URL == "https://p.test"
        assert navigator_mod.FSSC_BASE_URL == "https://f.test"

        assert calls["headless"] is True
        assert calls["started"] is True
        assert calls["closed"] is True  # finally 中关闭浏览器
        assert calls["ensure_directories"] == 1
        assert calls["auth_init"] == {
            "username": "alice",
            "password": "pw123",
            "captcha_handler": gui._captcha_handler,
        }
        init = calls["downloader_init"]
        assert init["date_start"] == "2026-07-01"
        assert init["date_end"] == "2026-07-31"
        assert init["sources"] == ["付款单"]
        assert init["target_codes"] == {"90000"}
        assert init["output_dir"] == tmp_path / "out"
        assert init["stop_event"] is gui._stop_event
        assert init["log_callback"] == gui._log

        results = calls["download_results"]
        out_root = tmp_path / "out" / "download_payments"
        assert calls["saved"] == (results, out_root)

        msgs = drain(gui._msg_queue)
        expected_summary = (
            "下载完成：共 3 条，完成 1，跳过(已存在) 1，失败 1。\n"
            f"输出目录: {out_root}"
        )
        assert ("progress", "提取记录中…") in msgs
        assert ("progress", "完成 1/3") in msgs
        assert ("done", expected_summary) in msgs
        assert ("log", "正在登录…") in msgs
        assert ("log", "正在进入付款池会计…") in msgs

    async def test_headless_false_passed_to_browser(self, gui, tmp_path,
                                                    async_env):
        job = make_job(tmp_path, headless=False)
        await gui._async_job(job)
        assert async_env["headless"] is False

    async def test_login_failure_errors(self, gui, tmp_path, async_env):
        async_env["login_ok"] = False
        await gui._async_job(make_job(tmp_path))
        msgs = drain(gui._msg_queue)
        assert ("error", "登录失败，请检查用户名/密码/验证码") in msgs
        assert "saved" not in async_env
        assert async_env["closed"] is True

    async def test_login_failure_surfaces_site_error(self, gui, tmp_path, async_env):
        """网站的真实提示（如用户名或密码错误）必须透传到界面。"""
        async_env["login_ok"] = False
        async_env["auth_error"] = "用户名或密码错误。"
        await gui._async_job(make_job(tmp_path))
        msgs = drain(gui._msg_queue)
        errors = [m for m in msgs if m[0] == "error"]
        assert len(errors) == 1
        message = errors[0][1]
        assert "登录失败：用户名或密码错误。" in message
        # 站点对验证码错误返回同一句提示，界面必须给出解释与防锁号提示
        assert "验证码" in message
        assert "临时锁定" in message

    async def test_login_failure_when_stopped(self, gui, tmp_path, async_env):
        async_env["login_ok"] = False
        gui._stop_event.set()
        await gui._async_job(make_job(tmp_path))
        msgs = drain(gui._msg_queue)
        assert ("stopped", "任务已停止（登录阶段）") in msgs

    async def test_stop_right_after_login(self, gui, tmp_path, async_env):
        async_env["login_hook"] = gui._stop_event.set
        await gui._async_job(make_job(tmp_path))
        msgs = drain(gui._msg_queue)
        assert ("stopped", "任务已停止（登录完成后立即响应）") in msgs
        assert "nav_init" not in async_env

    async def test_navigation_failure_errors(self, gui, tmp_path, async_env):
        async_env["nav_ok"] = False
        await gui._async_job(make_job(tmp_path))
        msgs = drain(gui._msg_queue)
        assert ("error", "导航到付款池会计失败") in msgs
        assert "saved" not in async_env

    async def test_navigation_failure_shows_real_reason(self, gui, tmp_path,
                                                       async_env):
        # 失败阶段与网络原因必须透传到弹窗，而不是笼统的"导航失败"
        async_env["nav_ok"] = False
        async_env["nav_error"] = (
            "财务共享平台",
            "无法连接 fssc.example.com:80（连接超时）",
        )
        await gui._async_job(make_job(tmp_path))
        errors = [m for m in drain(gui._msg_queue) if m[0] == "error"]
        assert len(errors) == 1
        assert "财务共享平台阶段" in errors[0][1]
        assert "连接超时" in errors[0][1]

    async def test_navigation_failure_when_stopped(self, gui, tmp_path,
                                                   async_env):
        # 导航过程中用户停止且导航失败 → 走"导航阶段"已停止分支
        async_env["nav_ok"] = False
        async_env["nav_hook"] = gui._stop_event.set
        await gui._async_job(make_job(tmp_path))
        msgs = drain(gui._msg_queue)
        assert ("stopped", "任务已停止（导航阶段）") in msgs
        assert ("stopped", "任务已停止（登录完成后立即响应）") not in msgs

    async def test_stop_right_after_navigation(self, gui, tmp_path, async_env):
        async_env["nav_hook"] = gui._stop_event.set
        await gui._async_job(make_job(tmp_path))
        msgs = drain(gui._msg_queue)
        assert ("stopped", "任务已停止（导航完成后立即响应）") in msgs
        assert "downloader_init" not in async_env

    async def test_stop_after_download(self, gui, tmp_path, async_env):
        async_env["download_hook"] = gui._stop_event.set
        await gui._async_job(make_job(tmp_path))
        msgs = drain(gui._msg_queue)
        assert ("stopped", "任务已停止，浏览器已关闭") in msgs
        assert "saved" not in async_env

    async def test_browsers_ready_logged(self, gui, tmp_path, async_env):
        browsers = tmp_path / "browsers"
        browsers.mkdir()
        await gui._async_job(make_job(tmp_path, browsers_dir=browsers))
        assert async_env["browsers_ensured"] == browsers
        msgs = drain(gui._msg_queue)
        assert ("log", f"浏览器就绪: {browsers}") in msgs
        assert async_env["started"] is True

    async def test_browsers_prepare_failure_blocks_job(self, gui, tmp_path,
                                                       monkeypatch, async_env):
        def raiser(d):
            raise RuntimeError("下载失败: timeout")

        monkeypatch.setattr(dtg, "_ensure_browsers", raiser)
        await gui._async_job(make_job(tmp_path, browsers_dir=tmp_path / "b"))
        msgs = drain(gui._msg_queue)
        assert ("error", "浏览器准备失败: 下载失败: timeout") in msgs
        # 未进入下载阶段
        assert "started" not in async_env
        assert "ensure_directories" not in async_env

    async def test_debug_logging_enabled_and_disabled(self, gui, tmp_path,
                                                      monkeypatch, async_env):
        monkeypatch.setattr(logger_mod, "enable_debug_logging",
                            lambda: "logs/debug.log")
        disabled = []
        monkeypatch.setattr(logger_mod, "disable_debug_logging",
                            lambda: disabled.append(True))
        await gui._async_job(make_job(tmp_path, debug=True))
        msgs = drain(gui._msg_queue)
        assert ("log", "DEBUG 日志已开启: logs/debug.log") in msgs
        assert disabled == [True]

    async def test_debug_not_enabled_by_default(self, gui, tmp_path,
                                                monkeypatch, async_env):
        monkeypatch.setattr(logger_mod, "enable_debug_logging",
                            MagicMock(side_effect=AssertionError("不应开启")))
        await gui._async_job(make_job(tmp_path, debug=False))
        assert not any(m[0] == "done" and "DEBUG" in m[1] for m in drain(gui._msg_queue))

    async def test_browser_start_error_closes_and_propagates(self, gui,
                                                             tmp_path,
                                                             async_env):
        async_env["start_error"] = RuntimeError("启动失败")
        with pytest.raises(RuntimeError, match="启动失败"):
            await gui._async_job(make_job(tmp_path))
        assert async_env["closed"] is True  # finally 仍然尝试关闭
        assert "saved" not in async_env

    async def test_browser_close_error_is_logged(self, gui, tmp_path,
                                                 monkeypatch, async_env):
        async_env["close_error"] = RuntimeError("close boom")
        with patch.object(dtg, "log_error") as log_error:
            await gui._async_job(make_job(tmp_path))
        log_error.assert_called_once()
        assert log_error.call_args[0][0] == "关闭浏览器"
        # 关闭失败不影响完成消息
        msgs = drain(gui._msg_queue)
        assert any(m[0] == "done" for m in msgs)

    def test_browser_close_timeout_is_logged(self, gui, tmp_path, async_env):
        """close() 挂起时 asyncio.wait_for 超时被捕获，流程继续。"""
        job = make_job(tmp_path)
        real_wait_for = asyncio.wait_for

        async def timeout_wait_for(coro, timeout=None):
            coro.close()  # 避免 "never awaited" 警告
            raise asyncio.TimeoutError

        with patch.object(asyncio, "wait_for", timeout_wait_for), \
                patch.object(dtg, "log_error") as log_error:
            asyncio.run(gui._async_job(job))
        assert log_error.call_args[0][0] == "关闭浏览器超时"
        msgs = drain(gui._msg_queue)
        assert any(m[0] == "done" for m in msgs)
        assert "started" in async_env
        assert asyncio.wait_for is real_wait_for