"""财务共享平台自动化系统 - 主入口脚本。"""

import argparse
import asyncio
import signal
import sys
import time

from config import validate_config, ensure_directories, MAX_CONCURRENT_AGENTS, DATE_START, DATE_END, BUSINESS_SOURCES
from logger import log_operation, log_error, log_console
from orchestrator import Orchestrator


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。

    Args:
        argv: 命令行参数列表，为None时从sys.argv读取。

    Returns:
        解析后的参数命名空间。
    """
    parser = argparse.ArgumentParser(
        description="财务共享平台自动化处理系统",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python main.py                                    # 默认运行
  python main.py --headless                        # 无头模式
  python main.py --resume                          # 断点续跑
  python main.py --date-start 2026-01-01 --date-end 2026-06-30
  python main.py --sources "差旅报销单,业务招待报销单"
  python main.py --max-agents 5                    # 5个并发工作器
  python main.py --analyze-only                    # 仅API分析
        """,
    )

    parser.add_argument(
        "--headless",
        action="store_true",
        default=False,
        help="以无头模式运行浏览器（默认: 有界面模式）",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        default=False,
        help="从上次断点续跑（默认: 从头开始）",
    )
    parser.add_argument(
        "--date-start",
        type=str,
        default=None,
        help=f"覆盖起始日期，格式 YYYY-MM-DD（默认: {DATE_START}）",
    )
    parser.add_argument(
        "--date-end",
        type=str,
        default=None,
        help=f"覆盖结束日期，格式 YYYY-MM-DD（默认: {DATE_END}）",
    )
    parser.add_argument(
        "--sources",
        type=str,
        default=None,
        help=f"覆盖业务来源，逗号分隔（默认: {','.join(BUSINESS_SOURCES)}）",
    )
    parser.add_argument(
        "--max-agents",
        type=int,
        default=None,
        help=f"覆盖最大并发工作器数（默认: {MAX_CONCURRENT_AGENTS}）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="限制处理的记录数量（默认: 无限制）",
    )
    parser.add_argument(
        "--analyze-only",
        action="store_true",
        default=False,
        help="仅运行API分析，跳过记录处理",
    )

    return parser.parse_args(argv)


def print_summary(elapsed: float, orchestrator: Orchestrator) -> None:
    """打印运行摘要。

    Args:
        elapsed: 运行耗时（秒）。
        orchestrator: 协调器实例。
    """
    hours, remainder = divmod(int(elapsed), 3600)
    minutes, seconds = divmod(remainder, 60)

    print("\n" + "=" * 60)
    print("  财务共享平台自动化处理 - 运行摘要")
    print("=" * 60)
    print(f"  运行耗时: {hours}小时{minutes}分{seconds}秒")
    print(f"  筛选日期: {orchestrator.date_start} ~ {orchestrator.date_end}")
    print(f"  业务来源: {', '.join(orchestrator.sources)}")

    if orchestrator.records:
        print(f"  提取记录: {len(orchestrator.records)} 条")

    if orchestrator.ledger_path:
        print(f"  台账文件: {orchestrator.ledger_path}")

    if orchestrator.reconciliation_report:
        report = orchestrator.reconciliation_report
        print(f"  对账匹配率: {report.match_rate}%")
        print(f"  对账结果: 匹配{report.matched_count}, 差异{report.mismatched_count}")

    if orchestrator.worker_results:
        completed = sum(1 for r in orchestrator.worker_results if r.get("overall_status") == "completed")
        failed = sum(1 for r in orchestrator.worker_results if r.get("overall_status") == "failed")
        partial = sum(1 for r in orchestrator.worker_results if r.get("overall_status") == "partial")
        total = len(orchestrator.worker_results)
        log_console(f"  处理结果: 完成{completed}/部分{partial}/失败{failed}/共{total}", "FSSC")

    print("=" * 60)


async def main() -> None:
    """主函数：验证配置、创建协调器、运行自动化。"""
    args = parse_args()

    # 验证配置
    try:
        validate_config()
    except EnvironmentError as e:
        print(f"配置错误: {e}", file=sys.stderr)
        sys.exit(1)

    # 创建运行所需目录（config 导入时不再自动创建）
    ensure_directories()

    # 解析业务来源
    sources = None
    if args.sources:
        sources = [s.strip() for s in args.sources.split(",") if s.strip()]

    # 创建协调器
    orchestrator = Orchestrator(
        headless=args.headless,
        date_start=args.date_start,
        date_end=args.date_end,
        sources=sources,
        max_agents=args.max_agents,
        limit=args.limit,
        resume=args.resume,
        analyze_only=args.analyze_only,
    )

    # 设置 Ctrl+C 优雅退出
    shutdown_event = asyncio.Event()

    def _signal_handler(sig, frame):
        log_operation("主进程", "收到中断信号，正在优雅退出...")
        print("\n收到中断信号，正在保存状态并退出...")
        shutdown_event.set()

    signal.signal(signal.SIGINT, _signal_handler)

    # 运行自动化
    start_time = time.time()
    success = False

    try:
        # 使用超时监控与中断信号结合
        run_task = asyncio.create_task(orchestrator.run())
        shutdown_task = asyncio.create_task(shutdown_event.wait())

        done, pending = await asyncio.wait(
            {run_task, shutdown_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        # 如果是中断信号触发的
        if shutdown_task in done:
            log_operation("主进程", "用户中断，执行清理")
            run_task.cancel()
            try:
                await run_task
            except asyncio.CancelledError:
                pass
            await orchestrator.cleanup()
        else:
            # 正常完成
            if run_task in done:
                try:
                    await run_task
                    success = True
                except Exception as e:
                    log_error("主进程", f"自动化执行失败: {e}")
            shutdown_task.cancel()

    except Exception as e:
        log_error("主进程", f"未预期异常: {e}")
    finally:
        elapsed = time.time() - start_time
        print_summary(elapsed, orchestrator)

    if not success:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
