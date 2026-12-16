import os
import re
import time
import functools
import logging
from logging.handlers import RotatingFileHandler
from typing import Any, Callable
from config import LOG_DIR


# 日志级别可通过环境变量 LOG_LEVEL 控制，默认 INFO
_LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
# 文件日志级别可通过环境变量 FILE_LOG_LEVEL 控制，默认 DEBUG
_FILE_LOG_LEVEL = os.getenv("FILE_LOG_LEVEL", "DEBUG").upper()

# 日志轮转：单文件上限与保留份数（v3.8 定稿，防无限增长；
# 可用环境变量 LOG_MAX_BYTES / LOG_BACKUP_COUNT 覆盖）
_LOG_MAX_BYTES = int(os.getenv("LOG_MAX_BYTES", str(10 * 1024 * 1024)))  # 10MB
_LOG_BACKUP_COUNT = int(os.getenv("LOG_BACKUP_COUNT", "5"))
_URL_CREDENTIALS = re.compile(r"(?i)([?&](?:username|password|passwd|pwd)=)([^&#\s]+)")


def mask_username(value: Any) -> str:
    text = str(value or "")
    if len(text) <= 2:
        return "*" * len(text)
    if len(text) <= 4:
        return text[0] + "***"
    return text[:3] + "***" + text[-2:]


def mask_url_credentials(value: Any) -> str:
    return _URL_CREDENTIALS.sub(lambda match: match.group(1) + "***", str(value or ""))


class CredentialMaskFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        masked = mask_url_credentials(message)
        if masked != message:
            record.msg = masked
            record.args = ()
        return True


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


def _make_rotating_handler(log_file, level_str: str,
                           fmt: logging.Formatter) -> RotatingFileHandler:
    """构造轮转文件 handler（单文件超限自动轮转为 .log.1/.log.2…）。"""
    handler = RotatingFileHandler(log_file, encoding="utf-8",
                                  maxBytes=_LOG_MAX_BYTES,
                                  backupCount=_LOG_BACKUP_COUNT)
    handler.setLevel(_parse_level(level_str))
    handler.setFormatter(fmt)
    return handler


def setup_logger(name: str = "automation") -> logging.Logger:
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger

    logger.addFilter(CredentialMaskFilter())
    logger.setLevel(_parse_level(_FILE_LOG_LEVEL))

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / "automation.log"

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(module)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = _make_rotating_handler(log_file, _FILE_LOG_LEVEL, fmt)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(_parse_level(_LOG_LEVEL))
    console_handler.setFormatter(fmt)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    return logger


logger = setup_logger()

# ── DEBUG 日志通道（独立文件，运行时开关） ──
# 默认关闭；enable_debug_logging() 后 log_debug() 的内容写入 logs/debug.log。
# automation.log 不受影响（仍是 INFO 级操作/审计/错误日志）。

_DEBUG_HANDLER: logging.FileHandler | None = None


def enable_debug_logging() -> str:
    """开启 DEBUG 日志，写入 logs/debug.log（轮转：单文件 10MB，保留 3 份）。

    Returns:
        debug 日志文件路径（供 GUI 提示用户）。
    """
    global _DEBUG_HANDLER
    if _DEBUG_HANDLER is not None:
        return str(_DEBUG_HANDLER.baseFilename)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    debug_file = LOG_DIR / "debug.log"
    handler = RotatingFileHandler(debug_file, encoding="utf-8",
                                  maxBytes=_LOG_MAX_BYTES,
                                  backupCount=3)
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s.%(msecs)03d | %(levelname)-8s | %(module)s:%(funcName)s:%(lineno)d | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)  # 确保 debug 消息不被 logger 级别过滤
    _DEBUG_HANDLER = handler
    logger.debug("=== DEBUG 日志已开启 ===")
    return str(debug_file.resolve())


def disable_debug_logging() -> None:
    """关闭 DEBUG 日志并移除 handler。"""
    global _DEBUG_HANDLER
    if _DEBUG_HANDLER is None:
        return
    try:
        logger.debug("=== DEBUG 日志已关闭 ===")
        logger.removeHandler(_DEBUG_HANDLER)
        _DEBUG_HANDLER.close()
    except Exception:
        pass
    _DEBUG_HANDLER = None
    # 恢复 logger 级别（automation.log 的 file_handler 为 DEBUG 级别，
    # 但 INFO 以下消息无人发送，恢复 INFO 保持行为一致）
    logger.setLevel(_parse_level(_FILE_LOG_LEVEL))


def debug_enabled() -> bool:
    """DEBUG 日志是否已开启。"""
    return _DEBUG_HANDLER is not None


def log_debug(operation: str, detail: str = "") -> None:
    """记录 DEBUG 级日志（未开启 DEBUG 时为空操作）。"""
    if _DEBUG_HANDLER is None:
        return
    msg = f"操作: {operation}"
    if detail:
        msg += f" | {detail}"
    logger.debug(msg)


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


def log_info(operation: str, detail: str = "") -> None:
    """记录 INFO 级日志（与 log_operation 相同，为了兼容性）。"""
    log_operation(operation, detail)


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
