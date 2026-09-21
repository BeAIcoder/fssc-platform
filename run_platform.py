"""财务共享平台自动化系统 —— 统一入口（阶段 0.5 → 2.3）。

设计原则：本文件是「薄调度层」，不重写任何子系统。它读取 platform.toml
（或内置默认配置），按声明顺序用当前解释器 subprocess 调起既有根脚本。

这样做的好处：
  1. 不破坏任何现有 __main__ 入口（各脚本仍可单独运行）；
  2. 平台由哪些阶段组成 = platform.toml，一眼可见、可审计；
  3. 把「唯一真源=V2」护栏做成运行前预检 —— 谁把 V1 放回 output/，入口直接拒绝。

1.2 增强：
  - 告警回调：stage 失败时触发 AlertManager（无 webhook 自动降级为日志）；
  - 进度追踪：每个 stage 记录状态和耗时，最后输出汇总看板。

2.3 增强：
  - 断点续跑（--resume）：读取 .platform_state.json，跳过已成功完成的 stage；
  - 进度状态文件：每个 stage 完成后写入 checkpoint，支持中途失败后恢复；
  - 幂等安全：同天内重跑全部 stage 是安全的，跨天运行产出新日期目录（业务正常）。

用法：
  python run_platform.py --list                 # 列出所有 stage
  python run_platform.py --stage all            # 按顺序跑全部启用 stage
  python run_platform.py --stage merge          # 只跑 merge
  python run_platform.py --stage all --dry-run  # 只打印将执行的命令，不执行
  python run_platform.py --stage all --resume   # 断点续跑：跳过已完成的 stage
  python run_platform.py --stage all --in-process  # 进程内调用（无需 subprocess）
  python run_platform.py --doctor               # 运行 pytest 套件（护栏：测试必须可跑）
  python run_platform.py --no-alert             # 禁用告警（纯日志模式）
  python run_platform.py --reset-state          # 清除进度状态文件（强制全量重跑）

EXE 打包说明：
  PyInstaller onedir 打包后，sys.executable 指向 EXE 而非 python 解释器，
  subprocess 模式不可用。程序自动检测 frozen 状态并切换为进程内调用。
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import shlex
import subprocess
import sys
import time
import tomllib
from pathlib import Path

# PyInstaller frozen 检测：EXE 模式下必须用进程内调用（无独立 python 解释器）
IS_FROZEN = getattr(sys, "frozen", False)

# frozen 模式下区分两个路径：
#   PROJECT_ROOT = EXE 所在目录（运行时文件：output/, .env, browsers/）
#   DATA_ROOT    = 打包数据目录（platform.toml, company_codes.json 等）
if IS_FROZEN:
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    DATA_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
else:
    PROJECT_ROOT = Path(__file__).resolve().parent
    DATA_ROOT = PROJECT_ROOT

# ── 进程内调用注册表 ──
# 映射 script 文件名 → (模块名, 入口函数名, 是否 async)
# 用于 frozen 模式或 --in-process 时直接 import 调用，无需 subprocess
STAGE_REGISTRY: dict[str, tuple[str, str, bool]] = {
    "main.py": ("main", "main", True),
    "bip_export_vouchers.py": ("bip_export_vouchers", "main", True),
    "bip_match_v2.py": ("bip_match_v2", "main", False),
    "bip_print_final.py": ("bip_print_final", "main", True),
    "match_and_verify.py": ("match_and_verify", "main", False),
    "merge_abc.py": ("merge_abc", "main", False),
    "fix_vouchers_and_receipts.py": ("fix_vouchers_and_receipts", "main", False),
    "verify_abc.py": ("verify_abc", "main", False),
    "download_payments.py": ("download_payments", "main", False),
}


def _setup_frozen_environment() -> None:
    """EXE 模式下的环境初始化。

    - 设置 PLAYWRIGHT_BROWSERS_PATH 指向 EXE 旁的 browsers/ 目录
      （打包时需将 Chromium 浏览器复制到该位置）。
    - 确保 output/ 等运行时目录存在。
    """
    import os
    browsers_dir = PROJECT_ROOT / "browsers"
    if browsers_dir.exists():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(browsers_dir))
    else:
        print(f"[warn] 未找到浏览器目录: {browsers_dir}")
        print("  BIP 打印阶段需要 Playwright Chromium。")
        print(f"  请将浏览器复制到: {browsers_dir}")


if IS_FROZEN:
    _setup_frozen_environment()

# 内置默认配置（platform.toml 缺失时的兜底，保证入口永远可用）
DEFAULT_CONFIG: dict = {
    "settings": {"require_v2_only": True, "keep_going": False},
    "stage": [
        {"name": "bip-match", "script": "bip_match_v2.py", "enabled": True,
         "description": "BIP 凭证四层校验匹配，产出 V2 唯一真源"},
        {"name": "bip-print", "script": "bip_print_final.py", "enabled": True,
         "description": "按 V2 真源打印 BIP 凭证 PDF"},
        {"name": "receipts", "script": "match_and_verify.py", "enabled": True,
         "description": "银行回单匹配与校验"},
        {"name": "merge", "script": "merge_abc.py", "enabled": True,
         "description": "ABC 三源合并"},
        {"name": "fix", "script": "fix_vouchers_and_receipts.py", "enabled": True,
         "description": "回单去重与凭证修正"},
        {"name": "verify", "script": "verify_abc.py", "enabled": True,
         "description": "一对一一致性校验"},
        {"name": "fssc", "script": "main.py", "enabled": False,
         "description": "FSSC 门户附件下载（需浏览器+凭据，默认关闭）"},
    ],
}

# V1 真源文件名（已归档至 archive/deprecated_bip_v1/）。存在即违反唯一真源护栏。
V1_MATCH_FILE = PROJECT_ROOT / "output" / "bip_voucher_match.json"

# 进度状态文件路径（2.3 断点续跑）
try:
    import config
    _DEFAULT_STATE_FILE = config.PLATFORM_STATE_FILE
    CONFIG_AVAILABLE = True
except ImportError:
    _DEFAULT_STATE_FILE = PROJECT_ROOT / "output" / ".platform_state.json"
    CONFIG_AVAILABLE = False


class PlatformRunner:
    """财务共享平台统一调度器。

    封装所有平台运行时功能：配置加载、护栏检查、阶段执行、进度追踪、告警回调。
    可通过 ``PlatformRunner().main()`` 启动完整 CLI 流程，也可单独调用各方法。

    Args:
        project_root: 项目根目录（默认为模块所在目录）。
        data_root: 数据根目录（默认同 project_root；frozen 模式下为打包数据目录）。
        state_file: 进度状态文件路径（默认从 config 模块或 output/ 下获取）。
    """

    def __init__(
        self,
        project_root: Path | None = None,
        data_root: Path | None = None,
        state_file: Path | None = None,
    ) -> None:
        self.project_root = project_root or PROJECT_ROOT
        self.data_root = data_root or DATA_ROOT
        self.state_file = state_file or _DEFAULT_STATE_FILE
        # V1 真源文件路径（基于 project_root）
        self.v1_match_file = self.project_root / "output" / "bip_voucher_match.json"

    # ── 状态持久化 ──

    def load_state(self) -> dict:
        """读取进度状态文件。返回 {stage_name: {"code": int, "elapsed": float, "timestamp": str}}。"""
        if not self.state_file.exists():
            return {}
        try:
            with self.state_file.open("r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}

    def save_state(self, state: dict) -> None:
        """写入进度状态文件。原子写：先写临时文件再 rename。"""
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        tmp.replace(self.state_file)  # 原子替换

    def reset_state(self) -> None:
        """清除进度状态文件（强制全量重跑）。"""
        if self.state_file.exists():
            self.state_file.unlink()
            print("[state] 进度状态已清除，下次运行将全量执行。")
        else:
            print("[state] 无状态文件，无需清除。")

    # ── 配置 ──

    def load_config(self, path: Path | None = None) -> dict:
        """加载平台配置：优先 platform.toml，缺失则用内置默认。

        Args:
            path: 可选的 platform.toml 路径；为 None 时用 data_root 下的默认位置。

        Returns:
            解析后的配置字典，结构同 DEFAULT_CONFIG。
        """
        cfg_path = path or (self.data_root / "platform.toml")
        if not cfg_path.exists():
            print(f"[config] 未找到 {cfg_path.name}，使用内置默认配置")
            return DEFAULT_CONFIG
        with cfg_path.open("rb") as f:
            cfg = tomllib.load(f)
        # 兼容：TOML 用 [[stage]] 数组，tomllib 解析为 "stage" 键
        if "stage" not in cfg:
            cfg["stage"] = DEFAULT_CONFIG["stage"]
        if "settings" not in cfg:
            cfg["settings"] = DEFAULT_CONFIG["settings"]
        return cfg

    def stages_in_order(self, cfg: dict) -> list[dict]:
        """返回按声明顺序排列的 stage 列表。"""
        return list(cfg.get("stage", []))

    def list_stages(self, cfg: dict) -> None:
        """打印所有 stage 及其启用状态。"""
        print("平台阶段（platform.toml）：")
        print(f"  {'NAME':<12} {'ENABLED':<8} SCRIPT")
        print(f"  {'-'*12} {'-'*8} {'-'*30}")
        for s in self.stages_in_order(cfg):
            flag = "yes" if s.get("enabled") else "no"
            print(f"  {s['name']:<12} {flag:<8} {s['script']}")
            if s.get("description"):
                print(f"  {'':<12} {'':<8}   -> {s['description']}")

    # ── 护栏 ──

    def run_guard(self, cfg: dict) -> None:
        """运行前护栏：若启用 require_v2_only，确认 V1 真源已不存在。

        Raises:
            SystemExit: 当 V1 匹配文件仍存在于 output/ 时。
        """
        if not cfg.get("settings", {}).get("require_v2_only", False):
            return
        if self.v1_match_file.exists():
            raise SystemExit(
                f"[护栏失败] 唯一真源=V2 被违反：\n"
                f"  {self.v1_match_file} 仍存在（应为归档后的 V2：bip_voucher_match_v2.json）。\n"
                f"  请确认 BIP 真源已统一为 V2 后再运行。"
            )

    def _init_alert(self, no_alert: bool = False):
        """初始化告警代理。返回 (alert_proxy, alert_available) 元组。

        Args:
            no_alert: 为 True 时跳过告警初始化，纯日志模式。

        Returns:
            (SyncAlertProxy 实例或 None, 是否启用告警)
        """
        if no_alert:
            return None, False
        try:
            from alert import create_sync_alert_proxy
            proxy = create_sync_alert_proxy(threshold=1)  # 离线管线：首次失败即告警
            return proxy, True
        except Exception as e:
            print(f"[alert] 告警初始化失败（降级为纯日志）: {e}")
            return None, False

    # ── 阶段执行 ──

    def run_stage_inprocess(self, stage: dict, verbose: bool = True) -> tuple[int, float]:
        """进程内执行单个 stage（frozen/EXE 模式或 --in-process 时使用）。

        通过 importlib 延迟导入 stage 模块并调用其 main() 入口。
        捕获 SystemExit 提取退出码，其余异常视为 code=1。

        Args:
            stage: stage 配置字典。
            verbose: 是否打印阶段标题。

        Returns:
            (返回码, 耗时秒数) 元组。
        """
        script_name = stage["script"]
        registry_entry = STAGE_REGISTRY.get(script_name)
        if registry_entry is None:
            print(f"[错误] stage '{stage['name']}' 脚本 '{script_name}' 未注册于 STAGE_REGISTRY")
            return 1, 0.0

        module_name, func_name, is_async = registry_entry
        if verbose:
            mode = "async " if is_async else ""
            print(f"\n{'='*60}\n  阶段: {stage['name']}  ->  [in-process] {mode}{module_name}.{func_name}()\n{'='*60}")

        t0 = time.monotonic()
        # 临时替换 sys.argv，防止 stage 内部 argparse 解析 run_platform 的参数
        # 同时传递 platform.toml 中声明的 args
        original_argv = sys.argv
        stage_args = shlex.split(stage.get("args", "")) if stage.get("args") else []
        sys.argv = [script_name] + stage_args
        try:
            mod = importlib.import_module(module_name)
            entry = getattr(mod, func_name)
            if is_async:
                asyncio.run(entry())
            else:
                entry()
            code = 0
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except KeyboardInterrupt:
            print(f"\n[中断] stage '{stage['name']}' 被用户中断")
            code = 130
        except Exception as e:
            print(f"\n[异常] stage '{stage['name']}' 未捕获异常: {type(e).__name__}: {e}")
            code = 1
        finally:
            sys.argv = original_argv
        elapsed = time.monotonic() - t0
        return code, elapsed

    def run_stage(
        self,
        stage: dict,
        dry_run: bool,
        verbose: bool = True,
        alert_proxy=None,
        in_process: bool = False,
    ) -> tuple[int, float]:
        """执行单个 stage。

        Args:
            stage: stage 配置字典。
            dry_run: 为 True 时仅打印命令不执行。
            verbose: 是否打印阶段标题。
            alert_proxy: SyncAlertProxy 实例或 None。
            in_process: 为 True 时使用进程内调用（frozen 模式自动启用）。

        Returns:
            (返回码, 耗时秒数) 元组（dry_run 时返回 (0, 0.0)）。
        """
        script = self.project_root / stage["script"]
        use_inprocess = in_process or IS_FROZEN

        if not use_inprocess and not script.exists():
            print(f"[跳过] stage '{stage['name']}' 脚本不存在：{script}")
            return 0, 0.0

        if dry_run:
            if use_inprocess:
                reg = STAGE_REGISTRY.get(stage["script"])
                desc = f"[in-process] {reg[0]}.{reg[1]}()" if reg else stage["script"]
            else:
                desc = f"{' '.join([sys.executable, str(script)])}"
            if verbose:
                print(f"\n{'='*60}\n  阶段: {stage['name']}  ->  {desc}\n{'='*60}")
            print(f"  [dry-run] 将执行: {desc}")
            return 0, 0.0

        if use_inprocess:
            code, elapsed = self.run_stage_inprocess(stage, verbose=verbose)
        else:
            stage_args = shlex.split(stage.get("args", "")) if stage.get("args") else []
            cmd = [sys.executable, str(script)] + stage_args
            if verbose:
                print(f"\n{'='*60}\n  阶段: {stage['name']}  ->  {' '.join(cmd)}\n{'='*60}")
            t0 = time.monotonic()
            result = subprocess.run(cmd, cwd=self.project_root)
            elapsed = time.monotonic() - t0
            code = result.returncode

        # 告警回调
        if code != 0 and alert_proxy is not None:
            alert_proxy.record_failure(
                f"stage:{stage['name']}",
                f"退出码={code}, 耗时={elapsed:.1f}s",
            )
        elif code == 0 and alert_proxy is not None:
            alert_proxy.record_success(f"stage:{stage['name']}")

        return code, elapsed

    # ── 报告 ──

    def print_dashboard(self, results: list[dict]) -> None:
        """打印进度看板。

        Args:
            results: 每个 stage 的执行结果列表，每项含 name/code/elapsed。
        """
        if not results:
            return
        print(f"\n{'='*60}")
        print("  进度看板")
        print(f"{'='*60}")
        print(f"  {'STAGE':<12} {'STATUS':<8} {'CODE':<6} {'TIME':>8}")
        print(f"  {'-'*12} {'-'*8} {'-'*6} {'-'*8}")
        total_elapsed = 0.0
        for r in results:
            status = "OK" if r["code"] == 0 else "FAIL"
            total_elapsed += r["elapsed"]
            print(f"  {r['name']:<12} {status:<8} {r['code']:<6} {r['elapsed']:>7.1f}s")
        print(f"  {'-'*12} {'-'*8} {'-'*6} {'-'*8}")
        print(f"  {'TOTAL':<12} {'':<8} {'':<6} {total_elapsed:>7.1f}s")
        print(f"{'='*60}")

    # ── 诊断 ──

    def run_doctor(self) -> int:
        """运行 pytest 套件（护栏：测试必须可跑、可复现）。"""
        print("\n[doctor] 运行 pytest 套件 ...")
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
            cwd=self.project_root,
        )
        return result.returncode

    def run_ci(self, no_test: bool = False) -> int:
        """运行本地 CI 质量门禁检查（2.4）。

        检查项：pytest 全过 / V2 护栏 / 真相源文件存在 / 关键数字一致 / 历史文档标注。
        项目无 git，CI 以「本地可触发的质量门禁」形式存在，人工或定时运行。

        Args:
            no_test: 为 True 时跳过 pytest（只跑文档/护栏检查）。
        """
        ci_script = self.project_root / "scripts" / "ci_check.py"
        if not ci_script.exists():
            print(f"[ci] CI 脚本不存在: {ci_script}")
            return 1
        cmd = [sys.executable, str(ci_script)]
        if no_test:
            cmd.append("--no-test")
        result = subprocess.run(cmd, cwd=self.project_root)
        return result.returncode

    # ── CLI ──

    @staticmethod
    def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
        p = argparse.ArgumentParser(
            description="财务共享平台统一入口（配置驱动的阶段调度器）",
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        p.add_argument("--list", action="store_true", help="列出所有 stage 及启用状态")
        p.add_argument("--stage", metavar="NAME", default=None,
                       help="运行指定 stage；'all' 运行全部启用 stage")
        p.add_argument("--dry-run", action="store_true",
                       help="只打印将执行的命令，不真正运行")
        p.add_argument("--doctor", action="store_true",
                       help="运行 pytest 套件（验证测试可复现）")
        p.add_argument("--ci", action="store_true",
                       help="运行本地 CI 质量门禁（pytest + 护栏 + 文档一致性检查）")
        p.add_argument("--ci-no-test", action="store_true",
                       help="CI 跳过 pytest（只跑文档/护栏检查，快速验证）")
        p.add_argument("--keep-going", action="store_true",
                       help="某 stage 失败时继续后续 stage（覆盖配置）")
        p.add_argument("--no-alert", action="store_true",
                       help="禁用告警回调（纯日志模式）")
        p.add_argument("--resume", action="store_true",
                       help="断点续跑：跳过已成功完成的 stage（读取 .platform_state.json）")
        p.add_argument("--reset-state", action="store_true",
                       help="清除进度状态文件（强制全量重跑）")
        p.add_argument("--in-process", action="store_true",
                       help="进程内调用 stage（无需 subprocess；EXE 模式自动启用）")
        p.add_argument("--config", metavar="PATH", default=None,
                       help="指定 platform.toml 路径（默认 PROJECT_ROOT 下）")
        return p.parse_args(argv)

    def main(self, argv: list[str] | None = None) -> int:
        """入口主函数。返回进程退出码。"""
        args = self.parse_args(argv)
        cfg = self.load_config(Path(args.config) if args.config else None)

        # 创建运行所需目录（config 导入时不再自动创建）
        if CONFIG_AVAILABLE:
            config.ensure_directories()

        if args.list:
            self.list_stages(cfg)
            return 0

        if args.doctor:
            if IS_FROZEN:
                print("[doctor] EXE 模式下不支持 pytest，请在源码环境运行。")
                return 1
            return self.run_doctor()

        if args.ci or args.ci_no_test:
            if IS_FROZEN:
                print("[ci] EXE 模式下不支持 CI 检查，请在源码环境运行。")
                return 1
            return self.run_ci(no_test=args.ci_no_test)

        if args.reset_state:
            self.reset_state()
            return 0

        if not args.stage:
            print("未指定操作。用法：")
            print("  python run_platform.py --list")
            print("  python run_platform.py --stage all [--dry-run] [--resume]")
            print("  python run_platform.py --stage <name>")
            print("  python run_platform.py --doctor        # 只跑 pytest")
            print("  python run_platform.py --ci            # 完整 CI（pytest+护栏+文档）")
            print("  python run_platform.py --ci-no-test    # CI 跳过 pytest（快速）")
            print("  python run_platform.py --resume        # 断点续跑")
            print("  python run_platform.py --reset-state   # 清除状态")
            return 1

        # 护栏：唯一真源=V2
        self.run_guard(cfg)

        # 初始化告警
        alert_proxy, alert_on = self._init_alert(no_alert=args.no_alert)
        if alert_on:
            print("[alert] 告警已启用（webhook 有配置则推送，否则降级为日志）")
        else:
            print("[alert] 告警未启用（纯日志模式）")

        keep_going = args.keep_going or cfg.get("settings", {}).get("keep_going", False)

        if args.stage == "all":
            targets = [s for s in self.stages_in_order(cfg) if s.get("enabled", False)]
            if not targets:
                print("[warn] 没有启用任何 stage")
                return 0
        else:
            match = [s for s in self.stages_in_order(cfg) if s["name"] == args.stage]
            if not match:
                print(f"[错误] 未知 stage: {args.stage}")
                print("可用：")
                self.list_stages(cfg)
                return 1
            targets = match  # 显式指定时，即便是 disabled 也照跑（用户显式覆盖）

        # ── 断点续跑：读取状态，决定哪些 stage 需跳过 ──
        state = self.load_state()
        skipped_stages: list[str] = []
        if args.resume and state:
            print(f"[resume] 检测到进度状态文件，包含 {len(state)} 个已完成 stage")
            for s in state:
                if state[s].get("code", -1) == 0:
                    print(f"  -> 跳过已完成的 stage: {s}")
            skipped_stages = [s for s in state if state[s].get("code", -1) == 0]
            # 过滤掉跳过的 stage（只保留失败/未执行的）
            targets = [s for s in targets if s["name"] not in skipped_stages]
            if not targets:
                print("[resume] 全部 stage 已完成，无需重跑。")
                # 打印全量看板（含跳过的）
                all_results = [
                    {"name": sn, "code": state[sn]["code"], "elapsed": state[sn]["elapsed"]}
                    for sn in state
                ]
                self.print_dashboard(all_results)
                return 0
            print(f"[resume] 将执行 {len(targets)} 个未完成/失败的 stage")
        elif args.resume and not state:
            print("[resume] 无进度状态文件，将全量执行")

        # 执行 stage 并记录进度（同时写入 checkpoint）
        results: list[dict] = []
        failures: list[tuple[str, int]] = []
        for stage in targets:
            code, elapsed = self.run_stage(stage, dry_run=args.dry_run, alert_proxy=alert_proxy,
                                      in_process=args.in_process)
            results.append({"name": stage["name"], "code": code, "elapsed": elapsed})

            # ── 写入 checkpoint ──
            if not args.dry_run:
                state[stage["name"]] = {
                    "code": code,
                    "elapsed": elapsed,
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                }
                self.save_state(state)

            if code != 0:
                failures.append((stage["name"], code))
                if not keep_going:
                    print(f"\n[中断] stage '{stage['name']}' 失败（code={code}），停止后续。")
                    break

        # 打印进度看板（合并跳过 + 本次执行的结果）
        all_results = [
            {"name": sn, "code": state[sn]["code"], "elapsed": state[sn]["elapsed"]}
            for sn in state if sn in skipped_stages
        ] + results
        self.print_dashboard(all_results)

        # 发送状态报告
        if alert_proxy is not None and not args.dry_run:
            total = len(all_results)
            completed = sum(1 for r in all_results if r["code"] == 0)
            failed = total - completed
            alert_proxy.send_status_report({
                "total": total,
                "completed": completed,
                "failed": failed,
            })

        if failures:
            names = ", ".join(f"{n}({c})" for n, c in failures)
            print(f"\n[结果] 失败 stage: {names}")
            print("  可用 --resume 断点续跑，跳过已成功的 stage")
            return 1
        print("\n[结果] 全部 stage 成功完成。" if not args.dry_run else "\n[结果] dry-run 完成。")
        # 全部成功 → 状态文件保留但下次 resume 会识别全量完成
        return 0


# ── 模块级向后兼容别名 ──
# 保留 run_platform.xxx 的调用方式，使现有测试和外部引用无需修改。
# 这些别名委托给默认 PlatformRunner 实例。

# 创建一个共享的默认实例，所有模块级函数委托给它
_default_instance: PlatformRunner | None = None


def _get_default() -> PlatformRunner:
    """获取默认 PlatformRunner 实例（懒初始化）。"""
    global _default_instance
    if _default_instance is None:
        _default_instance = PlatformRunner()
    return _default_instance


def load_state() -> dict:
    return _get_default().load_state()


def save_state(state: dict) -> None:
    _get_default().save_state(state)


def reset_state() -> None:
    _get_default().reset_state()


def load_config(path: Path | None = None) -> dict:
    return _get_default().load_config(path)


def stages_in_order(cfg: dict) -> list[dict]:
    return _get_default().stages_in_order(cfg)


def list_stages(cfg: dict) -> None:
    _get_default().list_stages(cfg)


def run_guard(cfg: dict) -> None:
    _get_default().run_guard(cfg)


def _init_alert(no_alert: bool = False):
    return _get_default()._init_alert(no_alert)


def run_stage_inprocess(stage: dict, verbose: bool = True) -> tuple[int, float]:
    return _get_default().run_stage_inprocess(stage, verbose=verbose)


def run_stage(
    stage: dict,
    dry_run: bool,
    verbose: bool = True,
    alert_proxy=None,
    in_process: bool = False,
) -> tuple[int, float]:
    return _get_default().run_stage(stage, dry_run, verbose=verbose,
                                    alert_proxy=alert_proxy, in_process=in_process)


def print_dashboard(results: list[dict]) -> None:
    _get_default().print_dashboard(results)


def run_doctor() -> int:
    return _get_default().run_doctor()


def run_ci(no_test: bool = False) -> int:
    return _get_default().run_ci(no_test=no_test)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    return PlatformRunner.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return _get_default().main(argv)


if __name__ == "__main__":
    sys.exit(PlatformRunner().main())
