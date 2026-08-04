import os
import time
import functools
import logging
from typing import Any, Callable
from config import LOG_DIR


# 日志级别可通过环境变量 LOG_LEVEL 控制，默认 INFO
_LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
# 文件日志级别可通过环境变量 FILE_LOG_LEVEL 控制，默认 DEBUG
_FILE_LOG_LEVEL = os.getenv("FILE_LOG_LEVEL", "DEBUG").upper()


def _parse_level(level_str: str) -> int:
    """将日志级别字符串转为 logging 常量。"""
    level_map = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL,
    }
    return level_map.get(level_str, logging.INFO)


def setup_logger(name: str = "automation") -> logging.Logger:
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger

    logger.setLevel(_parse_level(_FILE_LOG_LEVEL))

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / "automation.log"

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(module)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(_parse_level(_FILE_LOG_LEVEL))
    file_handler.setFormatter(fmt)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(_parse_level(_LOG_LEVEL))
    console_handler.setFormatter(fmt)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    return logger


logger = setup_logger()


def log_operation(operation: str, detail: str = "") -> None:
    msg = f"操作: {operation}"
    if detail:
        msg += f" | 详情: {detail}"
    logger.info(msg)


def log_console(msg: str = "", operation: str = "") -> None:
    """同时输出到控制台和日志文件。

    非空 msg 时 print + log_operation；空 msg 时只 print 空行。
    替代各模块中重复定义的 _log() 辅助函数。
    """
    if msg:
        print(msg)
        log_operation(operation, msg)
    else:
        print()


def log_error(operation: str, error: Exception | str) -> None:
    msg = f"操作: {operation} | 错误: {error}"
    logger.error(msg, exc_info=isinstance(error, Exception))


def log_audit(action: str, target: str, result: str = "成功") -> None:
    msg = f"审计 | 动作: {action} | 对象: {target} | 结果: {result}"
    logger.info(msg)


def log_performance(func: Callable) -> Callable:
    """装饰器：记录异步函数的执行时间。

    仅在 PERFORMANCE_TRACKING=1 时启用。
    """
    @functools.wraps(func)
    async def wrapper(*args, **kwargs) -> Any:
        if not os.getenv("PERFORMANCE_TRACKING", "0") == "1":
            return await func(*args, **kwargs)
        start = time.perf_counter()
        try:
            result = await func(*args, **kwargs)
            elapsed = time.perf_counter() - start
            logger.debug(f"性能 | {func.__module__}.{func.__name__} | 耗时: {elapsed:.3f}s")
            return result
        except Exception as e:
            elapsed = time.perf_counter() - start
            logger.debug(f"性能 | {func.__module__}.{func.__name__} | 耗时: {elapsed:.3f}s | 异常: {e}")
            raise
    return wrapper
