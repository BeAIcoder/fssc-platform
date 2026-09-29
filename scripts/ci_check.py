"""本地 CI 检查脚本（2.4）。

项目未使用 git，因此 CI 是「本地可触发的质量门禁」——人工或定时运行，
在合并代码/发布前确认：测试全过、护栏未破、真相源文件存在且关键数字一致。

检查项（每项 pass/fail/warn）：
  1. pytest 全过（复用 run_platform.run_doctor）
  2. V2 护栏：output/bip_voucher_match.json (V1) 不存在
  3. 真相源文件存在：当前进度.md
  4. 关键数字一致性：扫描 .md 中 "N passed" / "N 条"，与实际 pytest 数对比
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
LEGACY_DOCS = [
    "使用说明.md",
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


# ── 检查 4：关键数字一致性 ──
def _get_actual_test_count() -> int | None:
    """快速跑 pytest --co 只收集不运行，拿测试总数。"""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "--co", "-q", "-p", "no:cacheprovider"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        m = re.search(r"(\d+) tests collected", result.stdout)
        if m:
            return int(m.group(1))
        # 兼容不同 pytest 版本的输出
        m = re.search(r"(\d+) error", result.stdout)
        if m:
            return None  # 收集就报错，无法统计
        # 尝试从 /N passed 提取
        for line in result.stdout.splitlines():
            m = re.match(r"(\d+)\s*$", line.strip())
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return None


def check_key_numbers(actual_tests: int | None) -> CheckResult:
    """扫描 .md 中 'N passed' (N>=400) 与实际对比。"""
    if actual_tests is None:
        return CheckResult("关键数字一致性", "warn", "无法获取实际测试数，跳过数字校验")

    md_files = sorted(PROJECT_ROOT.glob("*.md"))
    mismatches: list[str] = []
    for md in md_files:
        try:
            content = md.read_text(encoding="utf-8")
        except Exception:
            continue
        # 匹配 "445 passed" / "484 passed" 等
        for m in re.finditer(r"(\d{3,})\s*passed", content):
            n = int(m.group(1))
            if n >= 400 and n != actual_tests:
                mismatches.append(f"{md.name}: 写「{n} passed」，实际 {actual_tests}")

    if not mismatches:
        return CheckResult("关键数字一致性", "pass", f"所有 .md 中 passed 数与实际一致（{actual_tests}）")

    return CheckResult(
        "关键数字一致性", "warn",
        f"发现 {len(mismatches)} 处 passed 数字不一致（实际 {actual_tests}）",
        mismatches[:5] + (["..."] if len(mismatches) > 5 else []),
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

    # 关键数字检查：用 --co 只收集不执行（快），即使 --no-test 也跑
    actual_tests = _get_actual_test_count()
    results.append(check_key_numbers(actual_tests))

    results.append(check_legacy_docs_marked())

    # pytest 放最后（最慢）
    results.append(check_pytest(skip=skip_test))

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
