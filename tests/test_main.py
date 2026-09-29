# main.py 的单元测试 — 平台 CLI 入口
# 覆盖 parse_args 参数解析、print_summary 摘要输出、main() 异步流程
# （配置校验、来源解析、信号处理、退出码）。Orchestrator / signal /
# logger 文件写等副作用全部 mock，不触碰真实浏览器与日志文件。

import asyncio
import signal
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main


def _make_orchestrator(**overrides):
    """构造 main() 流程测试用的 Orchestrator mock。"""
    orch = MagicMock(name="OrchestratorMock")
    orch.run = AsyncMock(return_value=None)
    orch.cleanup = AsyncMock()
    orch.records = []
    orch.ledger_path = ""
    orch.reconciliation_report = None
    orch.worker_results = []
    for key, value in overrides.items():
        setattr(orch, key, value)
    return orch


# ---------------------------------------------------------------------------
# parse_args — 命令行参数解析
# ---------------------------------------------------------------------------
class TestParseArgs:
    """测试 main.parse_args"""

    def test_defaults(self):
        args = main.parse_args([])
        assert args.headless is False
        assert args.resume is False
        assert args.date_start is None
        assert args.date_end is None
        assert args.sources is None
        assert args.max_agents is None
        assert args.limit is None
        assert args.analyze_only is False

    def test_boolean_flags(self):
        args = main.parse_args(["--headless", "--resume", "--analyze-only"])
        assert args.headless is True
        assert args.resume is True
        assert args.analyze_only is True

    def test_value_overrides(self):
        args = main.parse_args([
            "--date-start", "2026-01-01",
            "--date-end", "2026-06-30",
            "--sources", "差旅报销单,业务招待报销单",
            "--max-agents", "5",
            "--limit", "10",
        ])
        assert args.date_start == "2026-01-01"
        assert args.date_end == "2026-06-30"
        assert args.sources == "差旅报销单,业务招待报销单"
        assert args.max_agents == 5
        assert args.limit == 10

    def test_argv_none_reads_sys_argv(self, monkeypatch):
        monkeypatch.setattr(
            sys, "argv", ["main.py", "--headless", "--max-agents", "3", "--limit", "7"]
        )
        args = main.parse_args()
        assert args.headless is True
        assert args.max_agents == 3
        assert args.limit == 7

    def test_invalid_int_value_exits_code_2(self, capsys):
        with pytest.raises(SystemExit) as exc_info:
            main.parse_args(["--max-agents", "abc"])
        assert exc_info.value.code == 2
        assert "usage" in capsys.readouterr().err

    def test_unknown_argument_exits_code_2(self, capsys):
        with pytest.raises(SystemExit) as exc_info:
            main.parse_args(["--no-such-flag"])
        assert exc_info.value.code == 2
        assert "usage" in capsys.readouterr().err

    def test_help_output(self, capsys):
        with pytest.raises(SystemExit) as exc_info:
            main.parse_args(["--help"])
        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "财务共享平台自动化处理系统" in out
        # epiloog 中的示例
        assert "--analyze-only" in out
        assert "python main.py --resume" in out
        # 帮助中回显 config 默认值
        assert "--date-start" in out
        assert "--sources" in out
        assert "--max-agents" in out

    def test_help_shows_configured_defaults(self, capsys):
        """帮助文本中的默认值提示来自 config 常量。"""
        with pytest.raises(SystemExit):
            main.parse_args(["--help"])
        out = capsys.readouterr().out
        assert main.DATE_START in out
        assert main.DATE_END in out
        assert ",".join(main.BUSINESS_SOURCES) in out
        assert str(main.MAX_CONCURRENT_AGENTS) in out


# ---------------------------------------------------------------------------
# print_summary — 运行摘要打印
# ---------------------------------------------------------------------------
class TestPrintSummary:
    """测试 main.print_summary"""

    def _orch(self, **overrides):
        base = dict(
            date_start="2026-01-01",
            date_end="2026-06-30",
            sources=["差旅报销单", "业务招待报销单"],
            records=[],
            ledger_path="",
            reconciliation_report=None,
            worker_results=[],
        )
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_elapsed_formatting(self, capsys):
        with patch("main.log_console"):
            main.print_summary(3661.9, self._orch())
        out = capsys.readouterr().out
        assert "运行耗时: 1小时1分1秒" in out

    def test_elapsed_under_one_hour(self, capsys):
        with patch("main.log_console"):
            main.print_summary(3599.99, self._orch())
        out = capsys.readouterr().out
        assert "0小时59分59秒" in out

    def test_date_range_and_sources(self, capsys):
        with patch("main.log_console"):
            main.print_summary(0.9, self._orch())
        out = capsys.readouterr().out
        assert "运行耗时: 0小时0分0秒" in out
        assert "筛选日期: 2026-01-01 ~ 2026-06-30" in out
        assert "业务来源: 差旅报销单, 业务招待报销单" in out

    def test_records_and_ledger_shown_when_present(self, capsys):
        report = SimpleNamespace(match_rate=95.5, matched_count=19, mismatched_count=1)
        with patch("main.log_console"):
            main.print_summary(
                10.0,
                self._orch(
                    records=[{"document_no": "DOC-1"}, {"document_no": "DOC-2"}],
                    ledger_path="output/待付池台账.xlsx",
                    reconciliation_report=report,
                ),
            )
        out = capsys.readouterr().out
        assert "提取记录: 2 条" in out
        assert "台账文件: output/待付池台账.xlsx" in out
        assert "对账匹配率: 95.5%" in out
        assert "对账结果: 匹配19, 差异1" in out

    def test_empty_sections_omitted(self, capsys):
        with patch("main.log_console"):
            main.print_summary(1.0, self._orch())
        out = capsys.readouterr().out
        assert "提取记录" not in out
        assert "台账文件" not in out
        assert "对账匹配率" not in out
        assert "运行摘要" in out

    def test_worker_results_status_counts(self, capsys):
        results = [
            {"overall_status": "completed"},
            {"overall_status": "completed"},
            {"overall_status": "partial"},
            {"overall_status": "failed"},
            {"overall_status": "unknown"},
        ]
        with patch("main.log_console") as mock_log:
            main.print_summary(5.0, self._orch(worker_results=results))
        mock_log.assert_called_once()
        msg = mock_log.call_args[0][0]
        assert "完成2/部分1/失败1/共5" in msg
        assert "unknown" not in msg

    def test_empty_worker_results_no_log_console(self, capsys):
        with patch("main.log_console") as mock_log:
            main.print_summary(5.0, self._orch(worker_results=[]))
        mock_log.assert_not_called()


# ---------------------------------------------------------------------------
# main() — 异步主流程
# ---------------------------------------------------------------------------
class TestMainFlow:
    """测试 main.main 异步流程（Orchestrator / signal / logger 全部 mock）"""

    @pytest.fixture(autouse=True)
    def _clean_argv(self, monkeypatch):
        """main() 内 parse_args() 默认读 sys.argv，防止 pytest 参数被误解析。"""
        monkeypatch.setattr(sys, "argv", ["main.py"])

    @staticmethod
    def _capture_signal(store):
        def _fake(sig, handler):
            store[sig] = handler
        return _fake

    async def test_success_path(self, capsys):
        orch = _make_orchestrator()
        captured = {}
        with patch("main.validate_config") as mock_validate, \
             patch("main.ensure_directories") as mock_dirs, \
             patch("main.Orchestrator", return_value=orch) as mock_orch_cls, \
             patch("main.signal.signal", side_effect=self._capture_signal(captured)), \
             patch("main.log_operation"):
            # 不 mock print_summary，验证 finally 中真实打印摘要
            await main.main()

        mock_validate.assert_called_once()
        mock_dirs.assert_called_once()
        orch.run.assert_awaited_once()
        assert signal.SIGINT in captured
        # Orchestrator 参数透传
        _, kwargs = mock_orch_cls.call_args
        assert kwargs["headless"] is False
        assert kwargs["date_start"] is None
        assert kwargs["sources"] is None
        assert kwargs["analyze_only"] is False
        assert "运行摘要" in capsys.readouterr().out

    async def test_success_path_after_interrupt_free_run(self):
        """正常完成时 success=True，main() 返回而不退出。"""
        orch = _make_orchestrator()
        captured = {}
        with patch("main.validate_config"), \
             patch("main.ensure_directories"), \
             patch("main.Orchestrator", return_value=orch), \
             patch("main.signal.signal", side_effect=self._capture_signal(captured)), \
             patch("main.log_operation"), \
             patch("main.print_summary"):
            result = await main.main()
        assert result is None

    async def test_sources_parsing_strips_and_drops_empty(self):
        orch = _make_orchestrator()
        captured = {}
        with patch("main.validate_config"), \
             patch("main.ensure_directories"), \
             patch("main.Orchestrator", return_value=orch) as mock_orch_cls, \
             patch("main.signal.signal", side_effect=self._capture_signal(captured)), \
             patch("main.log_operation"), \
             patch("main.print_summary"), \
             patch("main.parse_args", return_value=SimpleNamespace(
                 headless=True, resume=True, date_start="2026-02-01",
                 date_end="2026-03-31", sources=" 差旅报销单 , ,合同付款单,  ",
                 max_agents=4, limit=8, analyze_only=True)):
            await main.main()

        _, kwargs = mock_orch_cls.call_args
        assert kwargs["sources"] == ["差旅报销单", "合同付款单"]
        assert kwargs["headless"] is True
        assert kwargs["resume"] is True
        assert kwargs["date_start"] == "2026-02-01"
        assert kwargs["date_end"] == "2026-03-31"
        assert kwargs["max_agents"] == 4
        assert kwargs["limit"] == 8
        assert kwargs["analyze_only"] is True

    async def test_empty_sources_string_means_none(self):
        orch = _make_orchestrator()
        captured = {}
        with patch("main.validate_config"), \
             patch("main.ensure_directories"), \
             patch("main.Orchestrator", return_value=orch) as mock_orch_cls, \
             patch("main.signal.signal", side_effect=self._capture_signal(captured)), \
             patch("main.log_operation"), \
             patch("main.print_summary"), \
             patch("main.parse_args", return_value=SimpleNamespace(
                 headless=False, resume=False, date_start=None, date_end=None,
                 sources="  ,  ", max_agents=None, limit=None, analyze_only=False)):
            await main.main()
        _, kwargs = mock_orch_cls.call_args
        # 全是空白/分隔符时得到空列表；Orchestrator 侧 sources or BUSINESS_SOURCES
        # 会回退到默认来源，等效于未覆盖
        assert kwargs["sources"] == []

    async def test_config_error_exits_1(self, capsys):
        orch = _make_orchestrator()
        captured = {}
        with patch("main.validate_config",
                   side_effect=EnvironmentError("缺少 FSSC_BASE_URL")), \
             patch("main.ensure_directories") as mock_dirs, \
             patch("main.Orchestrator", return_value=orch) as mock_orch_cls, \
             patch("main.signal.signal", side_effect=self._capture_signal(captured)), \
             patch("main.log_operation"):
            with pytest.raises(SystemExit) as exc_info:
                await main.main()
        assert exc_info.value.code == 1
        assert "配置错误: 缺少 FSSC_BASE_URL" in capsys.readouterr().err
        mock_dirs.assert_not_called()
        mock_orch_cls.assert_not_called()

    async def test_run_failure_exits_1(self):
        orch = _make_orchestrator(run=AsyncMock(side_effect=RuntimeError("阶段执行失败")))
        captured = {}
        with patch("main.validate_config"), \
             patch("main.ensure_directories"), \
             patch("main.Orchestrator", return_value=orch), \
             patch("main.signal.signal", side_effect=self._capture_signal(captured)), \
             patch("main.log_operation"), \
             patch("main.log_error") as mock_log_error, \
             patch("main.print_summary") as mock_summary:
            with pytest.raises(SystemExit) as exc_info:
                await main.main()
        assert exc_info.value.code == 1
        mock_log_error.assert_called_once()
        assert "阶段执行失败" in mock_log_error.call_args[0][1]
        mock_summary.assert_called_once()
        orch.cleanup.assert_not_awaited()

    def test_graceful_shutdown_on_sigint(self):
        """模拟 Ctrl+C：run 挂起被取消，cleanup 被执行，退出码 1。

        注意：main() 末尾的 sys.exit(1) 在 Task 内抛出 SystemExit 时会
        击穿事件循环（Task 对 SystemExit 会 set_exception 后重新 raise），
        因此本测试手动管理事件循环，把 SystemExit 拦在 run_until_complete。
        """
        run_started = asyncio.Event()
        hang_forever = asyncio.Event()

        async def _hang():
            run_started.set()
            await hang_forever.wait()

        orch = _make_orchestrator(run=AsyncMock(side_effect=_hang))
        captured = {}
        loop = asyncio.new_event_loop()
        try:
            with patch("main.validate_config"), \
                 patch("main.ensure_directories"), \
                 patch("main.Orchestrator", return_value=orch), \
                 patch("main.signal.signal",
                       side_effect=self._capture_signal(captured)), \
                 patch("main.log_operation"), \
                 patch("main.log_error"), \
                 patch("main.print_summary"):
                main_task = loop.create_task(main.main())
                # 先让 orchestrator.run() 真正跑起来（挂起中）
                loop.run_until_complete(run_started.wait())
                # 模拟 Ctrl+C：signal handler 置位 shutdown_event
                captured[signal.SIGINT](signal.SIGINT, None)
                with pytest.raises(SystemExit) as exc_info:
                    loop.run_until_complete(main_task)

            assert exc_info.value.code == 1
            assert main_task.done()
            assert isinstance(main_task.exception(), SystemExit)
            orch.run.assert_awaited_once()
            orch.cleanup.assert_awaited_once()
        finally:
            loop.close()

    async def test_unexpected_exception_in_wait_exits_1(self):
        """asyncio.wait 本身抛异常时走 except 分支，仍退出码 1。"""
        orch = _make_orchestrator()
        captured = {}
        with patch("main.validate_config"), \
             patch("main.ensure_directories"), \
             patch("main.Orchestrator", return_value=orch), \
             patch("main.signal.signal", side_effect=self._capture_signal(captured)), \
             patch("main.log_operation"), \
             patch("main.log_error") as mock_log_error, \
             patch("main.print_summary") as mock_summary, \
             patch("main.asyncio.wait", side_effect=RuntimeError("loop broken")):
            with pytest.raises(SystemExit) as exc_info:
                await main.main()
        assert exc_info.value.code == 1
        mock_log_error.assert_called_once()
        assert "未预期异常" in mock_log_error.call_args[0][1]
        mock_summary.assert_called_once()


# ---------------------------------------------------------------------------
# 模块表面
# ---------------------------------------------------------------------------
class TestModuleSurface:
    """模块导入与公开 API 检查"""

    def test_import_no_side_effects(self):
        """import main 只暴露函数，不创建 / 启动任何东西。"""
        for name in ("parse_args", "print_summary", "main"):
            assert callable(getattr(main, name))
        assert asyncio.iscoroutinefunction(main.main)

    def test_config_constants_reexported(self):
        """main 从 config 透出的常量存在（帮助文本依赖它们）。"""
        assert isinstance(main.MAX_CONCURRENT_AGENTS, int)
        assert isinstance(main.DATE_START, str)
        assert isinstance(main.DATE_END, str)
        assert isinstance(main.BUSINESS_SOURCES, list)
        assert len(main.BUSINESS_SOURCES) > 0
