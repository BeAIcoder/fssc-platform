"""scripts/ci_check.py 的测试（2.4）。

覆盖：
- CheckResult 数据类
- check_v2_guard（V1 存在/不存在）
- check_truth_source（真相源存在/不存在）
- check_key_numbers（数字一致/不一致）
- check_legacy_docs_marked（已标注/未标注）
- run_all（汇总逻辑 + 退出码）
"""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
CI_SCRIPT_DIR = ROOT / "scripts"
if str(CI_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(CI_SCRIPT_DIR))

import ci_check  # noqa: E402


# ---- CheckResult 数据类 ----

def test_check_result_defaults():
    r = ci_check.CheckResult("test", "pass")
    assert r.name == "test"
    assert r.status == "pass"
    assert r.detail == ""
    assert r.hints == []


def test_check_result_with_detail_and_hints():
    r = ci_check.CheckResult("test", "fail", "出错了", ["hint1", "hint2"])
    assert r.detail == "出错了"
    assert r.hints == ["hint1", "hint2"]


# ---- check_v2_guard ----

def test_v2_guard_pass_when_v1_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_check, "V1_MATCH_FILE", tmp_path / "no_such.json")
    r = ci_check.check_v2_guard()
    assert r.status == "pass"
    assert "护栏通过" in r.detail


def test_v2_guard_fail_when_v1_present(tmp_path, monkeypatch):
    fake_v1 = tmp_path / "bip_voucher_match.json"
    fake_v1.write_text("{}")
    monkeypatch.setattr(ci_check, "V1_MATCH_FILE", fake_v1)
    r = ci_check.check_v2_guard()
    assert r.status == "fail"
    assert "V1 文件仍存在" in r.detail
    assert len(r.hints) > 0


# ---- check_truth_source ----

def test_truth_source_pass_when_exists(tmp_path, monkeypatch):
    (tmp_path / "当前进度.md").write_text("# test")
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    r = ci_check.check_truth_source()
    assert r.status == "pass"


def test_truth_source_fail_when_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    r = ci_check.check_truth_source()
    assert r.status == "fail"
    assert "不存在" in r.detail


# ---- check_key_numbers ----

def test_key_numbers_pass_when_consistent(tmp_path, monkeypatch):
    """文档中 passed 数与实际一致时应 pass。"""
    (tmp_path / "doc.md").write_text("# 报告\n\n实测 100 passed", encoding="utf-8")
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    r = ci_check.check_key_numbers(actual_tests=100)
    assert r.status == "pass"


def test_key_numbers_warn_when_mismatch(tmp_path, monkeypatch):
    """文档中 passed 数与实际不一致时应 warn。"""
    (tmp_path / "old.md").write_text("# 旧报告\n\n实测 445 passed", encoding="utf-8")
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    r = ci_check.check_key_numbers(actual_tests=496)
    assert r.status == "warn"
    assert "445" in r.hints[0]
    assert "496" in r.hints[0]


def test_key_numbers_ignores_small_numbers(tmp_path, monkeypatch):
    """小于 400 的 passed 数不检查（避免误报）。"""
    (tmp_path / "doc.md").write_text("小测试 5 passed", encoding="utf-8")
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    r = ci_check.check_key_numbers(actual_tests=496)
    assert r.status == "pass"


def test_key_numbers_warn_when_actual_none(tmp_path, monkeypatch):
    """无法获取实际测试数时 warn。"""
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    r = ci_check.check_key_numbers(actual_tests=None)
    assert r.status == "warn"
    assert "无法获取" in r.detail


def test_key_numbers_handles_multiple_mismatches(tmp_path, monkeypatch):
    """多处不一致都应被收集。"""
    (tmp_path / "a.md").write_text("445 passed")
    (tmp_path / "b.md").write_text("484 passed")
    (tmp_path / "c.md").write_text("496 passed")  # 一致的
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    r = ci_check.check_key_numbers(actual_tests=496)
    assert r.status == "warn"
    assert len(r.hints) == 2  # a 和 b 不一致


# ---- check_legacy_docs_marked ----

def test_legacy_marked_pass_when_all_annotated(tmp_path, monkeypatch):
    """所有历史文档都标注了「历史存档」时应 pass。"""
    for name in ci_check.LEGACY_DOCS[:3]:
        (tmp_path / name).write_text(f"# {name}\n\n> 历史存档：已不维护", encoding="utf-8")
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(ci_check, "LEGACY_DOCS", ci_check.LEGACY_DOCS[:3])
    r = ci_check.check_legacy_docs_marked()
    assert r.status == "pass"


def test_legacy_marked_warn_when_unannotated(tmp_path, monkeypatch):
    """未标注「历史存档」时应 warn。"""
    (tmp_path / "old.md").write_text("# 旧文档\n\n无标注", encoding="utf-8")
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(ci_check, "LEGACY_DOCS", ["old.md"])
    r = ci_check.check_legacy_docs_marked()
    assert r.status == "warn"
    assert "old.md" in r.hints[0]


def test_legacy_marked_skips_missing_files(tmp_path, monkeypatch):
    """不存在的文件应被跳过，不报 warn。"""
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(ci_check, "LEGACY_DOCS", ["不存在.md"])
    r = ci_check.check_legacy_docs_marked()
    assert r.status == "pass"


def test_legacy_marked_recognizes_deprecated_keyword(tmp_path, monkeypatch):
    """「已废弃」关键词也应被识别为已标注。"""
    (tmp_path / "old.md").write_text("# 旧\n\n> 已废弃", encoding="utf-8")
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(ci_check, "LEGACY_DOCS", ["old.md"])
    r = ci_check.check_legacy_docs_marked()
    assert r.status == "pass"


# ---- check_pytest ----

def test_check_pytest_skip():
    r = ci_check.check_pytest(skip=True)
    assert r.status == "skip"


def test_check_pytest_pass(monkeypatch):
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = "496 passed in 27.78s"
    monkeypatch.setattr(ci_check.subprocess, "run", lambda *a, **kw: mock_result)
    r = ci_check.check_pytest(skip=False)
    assert r.status == "pass"
    assert "496" in r.detail


def test_check_pytest_fail(monkeypatch):
    mock_result = MagicMock()
    mock_result.returncode = 1
    mock_result.stdout = "some error\nFAILED test_x\n3 failed"
    monkeypatch.setattr(ci_check.subprocess, "run", lambda *a, **kw: mock_result)
    r = ci_check.check_pytest(skip=False)
    assert r.status == "fail"


# ---- _get_actual_test_count ----

def test_get_actual_test_count_extracts_number(monkeypatch):
    mock_result = MagicMock()
    mock_result.stdout = "496 tests collected"
    mock_result.returncode = 0
    monkeypatch.setattr(ci_check.subprocess, "run", lambda *a, **kw: mock_result)
    n = ci_check._get_actual_test_count()
    assert n == 496


def test_get_actual_test_count_returns_none_on_error(monkeypatch):
    def raise_exc(*a, **kw):
        raise Exception("boom")
    monkeypatch.setattr(ci_check.subprocess, "run", raise_exc)
    n = ci_check._get_actual_test_count()
    assert n is None


# ---- run_all ----

def test_run_all_returns_0_when_all_pass(monkeypatch, tmp_path):
    """所有检查 pass 时返回 0。"""
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    (tmp_path / "当前进度.md").write_text("# 真相源", encoding="utf-8")
    monkeypatch.setattr(ci_check, "V1_MATCH_FILE", tmp_path / "no_such.json")
    monkeypatch.setattr(ci_check, "LEGACY_DOCS", [])
    monkeypatch.setattr(ci_check, "_get_actual_test_count", lambda: 100)
    # 所有 .md 文件数字一致
    monkeypatch.setattr(ci_check, "check_pytest", lambda skip: ci_check.CheckResult("pytest", "pass", "100 passed"))
    rc = ci_check.run_all(skip_test=True)
    assert rc == 0


def test_run_all_returns_1_when_v1_present(monkeypatch, tmp_path):
    """V1 存在（fail）时返回 1。"""
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    (tmp_path / "当前进度.md").write_text("# 真相源", encoding="utf-8")
    fake_v1 = tmp_path / "bip_voucher_match.json"
    fake_v1.write_text("{}")
    monkeypatch.setattr(ci_check, "V1_MATCH_FILE", fake_v1)
    monkeypatch.setattr(ci_check, "LEGACY_DOCS", [])
    monkeypatch.setattr(ci_check, "_get_actual_test_count", lambda: 100)
    monkeypatch.setattr(ci_check, "check_pytest", lambda skip: ci_check.CheckResult("pytest", "pass"))
    rc = ci_check.run_all(skip_test=True)
    assert rc == 1


def test_run_all_warn_does_not_fail(monkeypatch, tmp_path):
    """只有 warn 没有 fail 时返回 0。"""
    monkeypatch.setattr(ci_check, "PROJECT_ROOT", tmp_path)
    (tmp_path / "当前进度.md").write_text("# 真相源", encoding="utf-8")
    (tmp_path / "old.md").write_text("445 passed")  # 数字不一致 → warn
    monkeypatch.setattr(ci_check, "V1_MATCH_FILE", tmp_path / "no_such.json")
    monkeypatch.setattr(ci_check, "LEGACY_DOCS", [])
    monkeypatch.setattr(ci_check, "_get_actual_test_count", lambda: 496)
    monkeypatch.setattr(ci_check, "check_pytest", lambda skip: ci_check.CheckResult("pytest", "pass"))
    rc = ci_check.run_all(skip_test=True)
    assert rc == 0  # warn 不影响退出码
