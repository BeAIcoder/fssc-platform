"""run_platform.py 的最小验证：入口不破坏现有子系统，且护栏/调度正确。

这些测试只覆盖「调度层」本身（--list / dry-run / V2 护栏 / 告警 / 进度看板 / 断点续跑），
不触发任何重脚本（浏览器/凭证/大量 IO），保证可快速、可重复运行。
"""
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_platform  # noqa: E402


def _make_runner(**kwargs):
    """创建一个 PlatformRunner 实例，方便测试中替换路径。"""
    return run_platform.PlatformRunner(**kwargs)


def test_load_config_returns_stages():
    runner = _make_runner()
    cfg = runner.load_config()
    stages = runner.stages_in_order(cfg)
    names = [s["name"] for s in stages]
    assert "bip-match" in names
    assert "merge" in names
    # fssc 默认启用（全流程一键运行）
    fssc = next(s for s in stages if s["name"] == "fssc")
    assert fssc["enabled"] is True
    assert fssc["args"] == "--headless"


def test_list_emits_stage_names(capsys):
    runner = _make_runner()
    rc = runner.main(["--list"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "bip-match" in out
    assert "verify" in out


def test_dry_run_all_lists_commands_without_executing(capsys):
    runner = _make_runner()
    rc = runner.main(["--stage", "all", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    # 所有启用脚本都应出现在 dry-run 输出中
    assert "bip_match_v2.py" in out
    assert "merge_abc.py" in out
    assert "verify_abc.py" in out
    assert "[dry-run]" in out


def test_unknown_stage_returns_nonzero(capsys):
    runner = _make_runner()
    rc = runner.main(["--stage", "no-such-stage"])
    assert rc == 1


def test_v2_guard_passes_when_v1_absent():
    runner = _make_runner()
    cfg = runner.load_config()
    # 当前 V1 已归档，护栏应静默通过（不抛异常）
    runner.run_guard(cfg)


def test_v2_guard_raises_when_v1_present(tmp_path):
    runner = _make_runner(project_root=tmp_path)
    cfg = runner.load_config()
    fake_v1 = tmp_path / "output" / "bip_voucher_match.json"
    fake_v1.parent.mkdir(parents=True, exist_ok=True)
    fake_v1.write_text("{}")
    runner.v1_match_file = fake_v1
    try:
        runner.run_guard(cfg)
    except SystemExit as e:
        assert "唯一真源" in str(e)
    else:
        raise AssertionError("护栏未对 V1 存在报错")


# ---- 1.2 新增：告警回调 + 进度追踪 ----


def test_run_stage_returns_tuple_with_elapsed(monkeypatch):
    """run_stage 应返回 (code, elapsed) 元组。"""
    runner = _make_runner()
    # mock subprocess.run 避免真正执行脚本
    mock_result = MagicMock()
    mock_result.returncode = 0
    monkeypatch.setattr(run_platform.subprocess, "run", lambda *a, **kw: mock_result)
    stage = {"name": "test-stage", "script": "bip_match_v2.py"}
    code, elapsed = runner.run_stage(stage, dry_run=False, verbose=False)
    assert code == 0
    assert isinstance(elapsed, float)
    assert elapsed >= 0


def test_run_stage_calls_alert_on_failure(monkeypatch):
    """stage 失败时应调 alert_proxy.record_failure。"""
    runner = _make_runner()
    mock_result = MagicMock()
    mock_result.returncode = 1
    monkeypatch.setattr(run_platform.subprocess, "run", lambda *a, **kw: mock_result)
    mock_alert = MagicMock()
    stage = {"name": "fail-stage", "script": "bip_match_v2.py"}
    code, elapsed = runner.run_stage(stage, dry_run=False, verbose=False, alert_proxy=mock_alert)
    assert code == 1
    mock_alert.record_failure.assert_called_once()
    call_args = mock_alert.record_failure.call_args
    assert "fail-stage" in call_args[0][0]


def test_run_stage_calls_alert_on_success(monkeypatch):
    """stage 成功时应调 alert_proxy.record_success。"""
    runner = _make_runner()
    mock_result = MagicMock()
    mock_result.returncode = 0
    monkeypatch.setattr(run_platform.subprocess, "run", lambda *a, **kw: mock_result)
    mock_alert = MagicMock()
    stage = {"name": "ok-stage", "script": "bip_match_v2.py"}
    code, elapsed = runner.run_stage(stage, dry_run=False, verbose=False, alert_proxy=mock_alert)
    assert code == 0
    mock_alert.record_success.assert_called_once()


def test_run_stage_no_alert_when_proxy_is_none(monkeypatch):
    """alert_proxy=None 时不调告警，不报错。"""
    runner = _make_runner()
    mock_result = MagicMock()
    mock_result.returncode = 1
    monkeypatch.setattr(run_platform.subprocess, "run", lambda *a, **kw: mock_result)
    stage = {"name": "no-alert", "script": "bip_match_v2.py"}
    code, elapsed = runner.run_stage(stage, dry_run=False, verbose=False, alert_proxy=None)
    assert code == 1  # 不报错，正常返回


def test_print_dashboard_outputs_table(capsys):
    """进度看板应输出包含 stage 名称和耗时的表格。"""
    runner = _make_runner()
    results = [
        {"name": "bip-match", "code": 0, "elapsed": 1.5},
        {"name": "merge", "code": 1, "elapsed": 3.2},
    ]
    runner.print_dashboard(results)
    out = capsys.readouterr().out
    assert "bip-match" in out
    assert "merge" in out
    assert "OK" in out
    assert "FAIL" in out
    assert "TOTAL" in out


def test_no_alert_flag_disables_alert(capsys):
    """--no-alert 应禁用告警初始化。"""
    runner = _make_runner()
    proxy, available = runner._init_alert(no_alert=True)
    assert proxy is None
    assert available is False


def test_dry_run_with_dashboard(capsys):
    """dry-run 模式也应输出进度看板。"""
    runner = _make_runner()
    rc = runner.main(["--stage", "all", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "进度看板" in out


# ---- 2.3 新增：断点续跑 + 状态管理 ----


def test_load_state_returns_empty_when_file_absent(tmp_path):
    """状态文件不存在时，load_state 应返回空字典。"""
    runner = _make_runner(state_file=tmp_path / "no_such_file.json")
    state = runner.load_state()
    assert state == {}


def test_load_state_returns_empty_when_corrupt(tmp_path):
    """损坏的 JSON 文件时，load_state 应返回空字典而非崩溃。"""
    bad_file = tmp_path / ".platform_state.json"
    bad_file.write_text("NOT JSON {{{")
    runner = _make_runner(state_file=bad_file)
    state = runner.load_state()
    assert state == {}


def test_save_and_load_state_roundtrip(tmp_path):
    """写入状态 → 读取状态 → 内容应一致。"""
    state_file = tmp_path / ".platform_state.json"
    runner = _make_runner(state_file=state_file)
    state = {
        "bip-match": {"code": 0, "elapsed": 1.5, "timestamp": "2026-07-17T10:00:00"},
        "merge": {"code": 1, "elapsed": 3.2, "timestamp": "2026-07-17T10:01:00"},
    }
    runner.save_state(state)
    loaded = runner.load_state()
    assert loaded == state
    assert state_file.exists()


def test_save_state_creates_parent_dir(tmp_path):
    """父目录不存在时，save_state 应自动创建。"""
    deep_dir = tmp_path / "nested" / "deep"
    state_file = deep_dir / ".platform_state.json"
    runner = _make_runner(state_file=state_file)
    runner.save_state({"test": {"code": 0, "elapsed": 0.1, "timestamp": ""}})
    assert deep_dir.exists()
    assert state_file.exists()


def test_reset_state_deletes_file(tmp_path):
    """reset_state 应删除状态文件。"""
    state_file = tmp_path / ".platform_state.json"
    state_file.write_text("{}")
    runner = _make_runner(state_file=state_file)
    runner.reset_state()
    assert not state_file.exists()


def test_reset_state_no_file_is_safe(tmp_path, capsys):
    """状态文件不存在时，reset_state 不崩溃，打印提示。"""
    runner = _make_runner(state_file=tmp_path / "no_such.json")
    runner.reset_state()
    out = capsys.readouterr().out
    assert "无状态文件" in out


def test_resume_skips_completed_stages(monkeypatch, tmp_path, capsys):
    """--resume 应跳过状态文件中已成功的 stage，只执行未完成/失败的。"""
    state_file = tmp_path / ".platform_state.json"
    runner = _make_runner(state_file=state_file)
    # 预置状态：bip-match 成功，merge 失败
    pre_state = {
        "bip-match": {"code": 0, "elapsed": 1.0, "timestamp": "2026-07-17T10:00"},
        "merge": {"code": 1, "elapsed": 2.0, "timestamp": "2026-07-17T10:01"},
    }
    runner.save_state(pre_state)

    # mock subprocess.run 让所有执行都成功
    mock_result = MagicMock()
    mock_result.returncode = 0
    monkeypatch.setattr(run_platform.subprocess, "run", lambda *a, **kw: mock_result)

    # 只跑 merge（resume 模式）
    rc = runner.main(["--stage", "merge", "--resume"])
    out = capsys.readouterr().out
    assert rc == 0
    # merge 重新执行（因为上次失败）
    assert "merge" in out


def test_resume_all_completed_skips_everything(monkeypatch, tmp_path, capsys):
    """所有 stage 都已完成时，--resume 应跳过全部，不执行任何脚本。"""
    state_file = tmp_path / ".platform_state.json"
    runner = _make_runner(state_file=state_file)
    # 全量成功
    cfg = runner.load_config()
    stages = runner.stages_in_order(cfg)
    full_state = {}
    for s in stages:
        if s.get("enabled", False):
            full_state[s["name"]] = {"code": 0, "elapsed": 1.0, "timestamp": "2026-07-17T10:00"}
    runner.save_state(full_state)

    mock_result = MagicMock()
    mock_result.returncode = 0
    monkeypatch.setattr(run_platform.subprocess, "run", lambda *a, **kw: mock_result)

    rc = runner.main(["--stage", "all", "--resume"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "无需重跑" in out or "全部 stage 已完成" in out


def test_resume_no_state_file_runs_full(monkeypatch, tmp_path, capsys):
    """无状态文件时 --resume 应全量执行。"""
    runner = _make_runner(state_file=tmp_path / "no_such.json")
    mock_result = MagicMock()
    mock_result.returncode = 0
    monkeypatch.setattr(run_platform.subprocess, "run", lambda *a, **kw: mock_result)

    rc = runner.main(["--stage", "bip-match", "--resume"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "无进度状态文件" in out


def test_checkpoint_written_after_each_stage(monkeypatch, tmp_path):
    """每个 stage 执行后，进度状态应被写入。"""
    state_file = tmp_path / ".platform_state.json"
    runner = _make_runner(state_file=state_file)
    mock_result = MagicMock()
    mock_result.returncode = 0
    monkeypatch.setattr(run_platform.subprocess, "run", lambda *a, **kw: mock_result)

    rc = runner.main(["--stage", "bip-match"])
    assert rc == 0
    state = runner.load_state()
    assert "bip-match" in state
    assert state["bip-match"]["code"] == 0
    assert "timestamp" in state["bip-match"]


def test_reset_state_cli_flag(tmp_path, capsys):
    """--reset-state CLI 参数应清除状态文件。"""
    state_file = tmp_path / ".platform_state.json"
    state_file.write_text("{}")
    runner = _make_runner(state_file=state_file)
    rc = runner.main(["--reset-state"])
    assert rc == 0
    assert not state_file.exists()
    out = capsys.readouterr().out
    assert "已清除" in out


def test_failure_message_suggests_resume(monkeypatch, tmp_path, capsys):
    """stage 失败时，输出应提示 --resume 断点续跑。"""
    state_file = tmp_path / ".platform_state.json"
    runner = _make_runner(state_file=state_file)
    mock_result = MagicMock()
    mock_result.returncode = 1
    monkeypatch.setattr(run_platform.subprocess, "run", lambda *a, **kw: mock_result)

    rc = runner.main(["--stage", "bip-match"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "--resume" in out
