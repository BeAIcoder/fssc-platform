"""本地 CI 检查脚本（2.4）。

项目未使用 git，因此 CI 是「本地可触发的质量门禁」——人工或定时运行，
在合并代码/发布前确认：测试全过、护栏未破、真相源文件存在且关键数字一致。

检查项（每项 pass/fail/warn）：
  1. pytest 全过（复用 run_platform.run_doctor）
  2. V2 护栏：output/bip_voucher_match.json (V1) 不存在
  3. 真相源文件存在：当前进度.md
  4. 关键数字一致性：真相源头部首个 "N passed" 与本次 pytest 实跑 passed 对比
     （2026-10-29 修正：此前用 pytest --co 的 collected 数对比文档的 passed 数，
       口径差 skipped 数必报假 warn；且全量扫描历史文档会拿旧快照数字误报，
       现只校验唯一真相源，其余 .md 按项目约定视为历史快照）
  5. 历史存档文档标注检查：已知历史文档前 10 行应含「历史存档」

退出码：0 = 全部 pass；1 = 有 fail（warn 不影响退出码，但会打印）。

用法：
  python scripts/ci_check.py            # 跑全部检查
  python scripts/ci_check.py --no-test  # 跳过 pytest（只跑文档/护栏检查）
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 输出含 ✓/✗ 符号与中文，GBK 控制台（Windows 默认 cp936）会 UnicodeEncodeError
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# ── 配置：真相源与已知历史文档 ──
TRUTH_SOURCE = "当前进度.md"
V1_MATCH_FILE = PROJECT_ROOT / "output" / "bip_voucher_match.json"

# 这些文档是「历史快照/早期分析」，应在头部标注「历史存档」
# （2026-10-29 移除 使用说明.md——它是现行四件套文档，非历史快照）
LEGACY_DOCS = [
    "全面功能分析.md",
    "项目可用度分析报告.md",
    "PROJECT_CHECK_REPORT.md",
    "PROJECT_HEALTH_REPORT.md",
    "进度.md",
    "进度存档_20260717.md",
    "进度存档_20260717_v2.md",
    "进度存档_20260717_v2_1.md",
]


@dataclass
class CheckResult:
    """单项检查结果。"""
    name: str
    status: str  # "pass" | "fail" | "warn" | "skip"
    detail: str = ""
    hints: list[str] = field(default_factory=list)


def _color(status: str) -> str:
    return {"pass": "\033[32m", "fail": "\033[31m", "warn": "\033[33m", "skip": "\033[90m"}.get(status, "")


def _print_result(r: CheckResult) -> None:
    reset = "\033[0m"
    symbol = {"pass": "✓", "fail": "✗", "warn": "!", "skip": "-"}.get(r.status, "?")
    print(f"  {_color(r.status)}{symbol}{reset} [{r.status.upper():4}] {r.name}")
    if r.detail:
        print(f"           {r.detail}")
    for h in r.hints:
        print(f"           ↳ {h}")


# ── 检查 1：pytest 全过 ──
def check_pytest(skip: bool = False) -> CheckResult:
    if skip:
        return CheckResult("pytest 套件", "skip", "已用 --no-test 跳过")
    print("  [运行] pytest -q ...")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        # 从输出提取 passed 数
        m = re.search(r"(\d+) passed", result.stdout)
        count = m.group(1) if m else "?"
        return CheckResult("pytest 套件", "pass", f"{count} passed")
    # 失败：提取失败摘要
    failed_lines = [l for l in result.stdout.splitlines() if "failed" in l.lower() or "error" in l.lower()][:5]
    detail = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "未知错误"
    return CheckResult("pytest 套件", "fail", detail, failed_lines)


# ── 检查 2：V2 护栏 ──
def check_v2_guard() -> CheckResult:
    if V1_MATCH_FILE.exists():
        return CheckResult(
            "V2 唯一真源护栏", "fail",
            f"V1 文件仍存在: {V1_MATCH_FILE}",
            ["V1 已归档至 archive/deprecated_bip_v1/，output/ 下不应再有此文件"],
        )
    return CheckResult("V2 唯一真源护栏", "pass", "V1 文件不存在，护栏通过")


# ── 检查 3：真相源文件存在 ──
def check_truth_source() -> CheckResult:
    f = PROJECT_ROOT / TRUTH_SOURCE
    if not f.exists():
        return CheckResult(
            "真相源文件存在", "fail",
            f"真相源 {TRUTH_SOURCE} 不存在",
            [f"项目约定 {TRUTH_SOURCE} 为唯一真相源，请恢复或新建"],
        )
    return CheckResult("真相源文件存在", "pass", f"{TRUTH_SOURCE} 存在")


# ── 检查 4：关键数字一致性（只校验真相源，口径 = pytest 实跑 passed） ──
def check_key_numbers(actual_tests: int | None) -> CheckResult:
    """真相源头部首个 "N passed" (N>=400) 应与本次 pytest 实跑 passed 一致。

    其余 .md 文档按项目约定均为历史快照，其中的旧数字不参与校验。
    """
    truth = PROJECT_ROOT / TRUTH_SOURCE
    if actual_tests is None:
        return CheckResult(
            "关键数字一致性", "warn",
            "无法获取实际 passed 数（pytest 未运行或未输出摘要），跳过数字校验",
        )
    if not truth.exists():
        return CheckResult(
            "关键数字一致性", "warn",
            f"真相源 {TRUTH_SOURCE} 不存在，无法校验数字（另见「真相源文件存在」检查）",
        )
    try:
        content = truth.read_text(encoding="utf-8")
    except Exception as exc:
        return CheckResult("关键数字一致性", "warn", f"真相源读取失败：{exc}")

    m = re.search(r"(\d{3,})\s*passed", content)
    if not m:
        return CheckResult(
            "关键数字一致性", "warn",
            f"{TRUTH_SOURCE} 头部未记录 pytest passed 基线",
            [f"建议在 {TRUTH_SOURCE} 头部「代码验证」行标注当前 passed 数"],
        )
    n = int(m.group(1))
    if n == actual_tests:
        return CheckResult(
            "关键数字一致性", "pass",
            f"{TRUTH_SOURCE} 记录 {n} passed，与实际一致",
        )
    return CheckResult(
        "关键数字一致性", "warn",
        f"{TRUTH_SOURCE} 写「{n} passed」，实际 {actual_tests}",
        [f"请更新 {TRUTH_SOURCE} 头部代码验证行，或核实测试数量变化"],
    )


# ── 检查 5：历史文档标注 ──
def check_legacy_docs_marked() -> CheckResult:
    unmarked: list[str] = []
    for name in LEGACY_DOCS:
        f = PROJECT_ROOT / name
        if not f.exists():
            continue
        try:
            head = "\n".join(f.read_text(encoding="utf-8").splitlines()[:10])
        except Exception:
            continue
        if "历史存档" not in head and "历史文档" not in head and "已废弃" not in head:
            unmarked.append(name)

    if not unmarked:
        return CheckResult("历史文档标注", "pass", "所有已知历史文档均已标注「历史存档」")

    return CheckResult(
        "历史文档标注", "warn",
        f"{len(unmarked)} 个历史文档未在头部标注「历史存档」",
        [f"{n}（建议在首行加 '> 历史存档：本文档已不再维护，真相源见 {TRUTH_SOURCE}'）" for n in unmarked],
    )


# ── 主流程 ──
def run_all(skip_test: bool = False) -> int:
    print(f"\n{'='*60}")
    print("  本地 CI 检查")
    print(f"{'='*60}")

    results: list[CheckResult] = []
    results.append(check_v2_guard())
    results.append(check_truth_source())

    # pytest 先跑（key_numbers 需要实跑 passed 口径；--no-test 时为 None）
    pytest_result = check_pytest(skip=skip_test)
    results.append(pytest_result)

    m = re.search(r"(\d+) passed", pytest_result.detail)
    actual_passed = int(m.group(1)) if m else None
    results.append(check_key_numbers(actual_passed))

    results.append(check_legacy_docs_marked())

    # 打印结果
    print(f"\n{'─'*60}")
    for r in results:
        _print_result(r)
    print(f"{'─'*60}")

    # 汇总
    passed = sum(1 for r in results if r.status == "pass")
    failed = sum(1 for r in results if r.status == "fail")
    warned = sum(1 for r in results if r.status == "warn")
    skipped = sum(1 for r in results if r.status == "skip")
    print(f"  汇总: {passed} pass / {failed} fail / {warned} warn / {skipped} skip")

    if failed > 0:
        print(f"\n{'='*60}")
        print(f"  [CI 结果] FAIL —— 有 {failed} 项检查未通过")
        print(f"{'='*60}")
        return 1
    print(f"\n{'='*60}")
    print(f"  [CI 结果] PASS —— 所有门禁检查通过（{warned} 项 warn 不阻塞）")
    print(f"{'='*60}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="本地 CI 质量门禁检查")
    p.add_argument("--no-test", action="store_true", help="跳过 pytest（只跑文档/护栏检查）")
    args = p.parse_args(argv)
    return run_all(skip_test=args.no_test)


if __name__ == "__main__":
    sys.exit(main())
