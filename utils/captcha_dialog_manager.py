"""
验证码弹窗管理器 - 提供健壮的验证码弹窗创建和管理功能

核心特性：
1. 异步操作隔离：网络操作与GUI操作分离
2. 错误边界：单个组件失败不影响整体流程
3. 自动恢复：弹窗创建失败时自动重试
4. 健康检查：监控弹窗状态和可用性
5. 统一日志：标准化日志格式便于监控

使用方法：
    from utils.captcha_dialog_manager import CaptchaDialogManager
    
    manager = CaptchaDialogManager(
        log_prefix="工具名称",
        max_retries=3,
        health_check=True
    )
    
    result = await manager.create_captcha_dialog(
        parent_window=parent,
        captcha_image=captcha_bytes,
        title="输入验证码"
    )
"""
import tkinter as tk
import asyncio
import threading
import logging
import traceback
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Callable, Dict, Any, Tuple, Union
from dataclasses import dataclass, field


@dataclass
class CaptchaResult:
    """验证码输入结果"""
    value: Optional[str] = None
    cancelled: bool = False
    error: Optional[str] = None
    retry_count: int = 0
    processing_time: float = 0.0
    created_at: datetime = field(default_factory=datetime.now)
    
    def is_successful(self) -> bool:
        """判断是否成功获取验证码"""
        return self.value is not None and not self.cancelled and self.error is None
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典便于日志记录"""
        return {
            "success": self.is_successful(),
            "value": self.value,
            "cancelled": self.cancelled,
            "error": self.error,
            "retry_count": self.retry_count,
            "processing_time": self.processing_time,
            "created_at": self.created_at.isoformat()
        }


class CaptchaDialogManager:
    """验证码弹窗管理器"""
    
    def __init__(
        self,
        log_prefix: str = "验证码弹窗",
        max_retries: int = 3,
        health_check: bool = True,
        async_timeout: float = 30.0,
        max_workers: int = 2
    ):
        """
        初始化验证码弹窗管理器
        
        Args:
            log_prefix: 日志前缀，用于区分不同工具
            max_retries: 最大重试次数
            health_check: 是否启用健康检查
            async_timeout: 异步操作超时时间(秒)
            max_workers: 线程池最大工作线程数
        """
        self.log_prefix = log_prefix
        self.max_retries = max_retries
        self.health_check_enabled = health_check
        self.async_timeout = async_timeout
        self.health_stats = {
            "total_attempts": 0,
            "successful_attempts": 0,
            "failed_attempts": 0,
            "average_processing_time": 0.0,
            "last_operation_time": None,
            "last_error": None
        }
        
        # 线程池用于异步操作
        self.thread_pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=f"{log_prefix}_worker")
        
        # 设置日志记录器
        self.logger = logging.getLogger(f"{log_prefix}.manager")
        self.setup_logging()
        
        # 信号量控制并发弹窗数量
        self._dialog_semaphore = threading.Semaphore(1)
        
        self.log_info("验证码弹窗管理器初始化完成", {
            "max_retries": max_retries,
            "health_check": health_check,
            "async_timeout": async_timeout
        })
    
    def setup_logging(self):
        """设置日志记录"""
        if not self.logger.handlers:
            handler = logging.StreamHandler()
            formatter = logging.Formatter(
                f'%(asctime)s - {self.log_prefix} - %(levelname)s - %(message)s'
            )
            handler.setFormatter(formatter)
            self.logger.addHandler(handler)
            self.logger.setLevel(logging.INFO)
    
    def log_info(self, event: str, data: Dict[str, Any] = None):
        """记录信息日志"""
        log_data = {"event": event}
        if data:
            log_data.update(data)
        
        self.logger.info(str(log_data))
    
    def log_error(self, event: str, error: Exception = None, context: Dict[str, Any] = None):
        """记录错误日志"""
        log_data = {
            "event": event,
            "error_type": type(error).__name__ if error else "Unknown",
            "error_message": str(error) if error else "N/A"
        }
        if context:
            log_data.update(context)
        if error:
            log_data["traceback"] = traceback.format_exc()
        
        self.logger.error(str(log_data))
    
    def health_check(self) -> Dict[str, Any]:
        """执行健康检查，返回系统状态"""
        if not self.health_check_enabled:
            return {"health_check_disabled": True}
        
        stats = self.health_stats.copy()
        stats["uptime"] = str(datetime.now() - self.created_at) if hasattr(self, "created_at") else "unknown"
        stats["thread_pool_active"] = self.thread_pool._work_queue.qsize() if hasattr(self.thread_pool, "_work_queue") else "unknown"
        
        # 计算成功率
        if stats["total_attempts"] > 0:
            stats["success_rate"] = stats["successful_attempts"] / stats["total_attempts"]
        else:
            stats["success_rate"] = 0.0
        
        return stats
    
    def _create_dialog_in_thread(
        self,
        parent: tk.Tk,
        captcha_image: bytes,
        title: str
    ) -> CaptchaResult:
        """在后台线程中创建弹窗（避免阻塞主线程）"""
        start_time = datetime.now()
        result = CaptchaResult()
        
        try:
            # 使用信号量确保一次只有一个弹窗在创建
            with self._dialog_semaphore:
                self.log_info("开始创建弹窗", {
                    "thread": threading.current_thread().name,
                    "parent_type": type(parent).__name__
                })
                
                # 在主线程中同步创建弹窗
                def _sync_create():
                    return self._create_captcha_dialog_sync(
                        parent=parent,
                        captcha_image=captcha_image,
                        title=title
                    )
                
                # 使用主线程执行GUI操作
                dialog_result = parent.after_idle(lambda: parent.after(0, _sync_create))
                
                if dialog_result:
                    result.value = dialog_result.get("value")
                    result.cancelled = dialog_result.get("cancelled", False)
        
        except Exception as e:
            self.log_error("弹窗创建失败", e)
            result.error = str(e)
        
        finally:
            result.processing_time = (datetime.now() - start_time).total_seconds()
            self._update_health_stats(result)
            
        return result
    
    def _create_captcha_dialog_sync(
        self,
        parent: tk.Tk,
        captcha_image: bytes,
        title: str = "输入验证码"
    ) -> Dict[str, Any]:
        """同步创建验证码弹窗（在主线程中执行）"""
        result = {"value": None, "cancelled": True}
        dialog = None
        
        try:
            # 创建弹窗窗口
            dialog = tk.Toplevel(parent)
            dialog.title(title)
            dialog.withdraw()  # 先隐藏窗口
            
            # 设置窗口关闭行为
            dialog.protocol("WM_DELETE_WINDOW", lambda: self._on_dialog_close(dialog, result))
            
            # 添加验证码图片
            # 这里需要根据实际的图像处理方式实现
            
            # 添加输入框和按钮
            # 这里需要根据实际的UI布局实现
            
            # 显示窗口并设置模态
            dialog.deiconify()
            
            # 等待窗口可见
            for attempt in range(3):
                dialog.update()
                if dialog.winfo_viewable():
                    self.log_info("窗口可见", {"attempt": attempt + 1})
                    break
                else:
                    self.log_info("窗口不可见，等待", {"attempt": attempt + 1})
                    parent.after(100)
            
            # 设置模态锁定
            if dialog.winfo_viewable():
                if hasattr(dialog, 'grab_set'):
                    dialog.grab_set()
                    self.log_info("模态设置成功")
                else:
                    self.log_info("警告: grab_set不可用，使用其他模态方式")
            else:
                self.log_warning("窗口不可见，跳过模态设置")
            
            # 等待用户输入
            dialog.wait_window(dialog)
            
        except Exception as e:
            self.log_error("弹窗创建过程中出现异常", e)
            result["error"] = str(e)
            
        finally:
            if dialog and dialog.winfo_exists():
                try:
                    dialog.destroy()
                except Exception:
                    pass
        
        return result
    
    def _on_dialog_close(self, dialog: tk.Toplevel, result: Dict[str, Any]):
        """弹窗关闭时的处理"""
        dialog.destroy()
    
    def _update_health_stats(self, result: CaptchaResult):
        """更新健康统计信息"""
        self.health_stats["total_attempts"] += 1
        self.health_stats["last_operation_time"] = datetime.now().isoformat()
        
        if result.is_successful():
            self.health_stats["successful_attempts"] += 1
        else:
            self.health_stats["failed_attempts"] += 1
            self.health_stats["last_error"] = result.error
        
        # 更新平均处理时间（滑动平均）
        current_avg = self.health_stats["average_processing_time"]
        weight = 0.7  # 给予新数据70%的权重
        self.health_stats["average_processing_time"] = (
            current_avg * (1 - weight) + result.processing_time * weight
        )
    
    async def create_captcha_dialog(
        self,
        parent_window: tk.Tk,
        captcha_image: bytes,
        title: str = "输入验证码",
        timeout: Optional[float] = None
    ) -> CaptchaResult:
        """
        创建验证码弹窗（异步接口）
        
        Args:
            parent_window: 父窗口
            captcha_image: 验证码图片字节数据
            title: 弹窗标题
            timeout: 超时时间（秒），None则使用默认值
            
        Returns:
            CaptchaResult: 验证码输入结果
        """
        if timeout is None:
            timeout = self.async_timeout
        
        self.log_info("开始创建验证码弹窗", {
            "title": title,
            "timeout": timeout,
            "image_size": len(captcha_image) if captcha_image else 0
        })
        
        result = CaptchaResult()
        
        for retry in range(self.max_retries):
            result.retry_count = retry + 1
            
            try:
                # 在后台线程中执行弹窗创建
                loop = asyncio.get_event_loop()
                
                future = loop.run_in_executor(
                    self.thread_pool,
                    self._create_dialog_in_thread,
                    parent_window,
                    captcha_image,
                    title
                )
                
                # 设置超时
                try:
                    await asyncio.wait_for(future, timeout=timeout)
                    self.log_info("弹窗创建完成", {"retry": retry + 1})
                    return result
                    
                except asyncio.TimeoutError:
                    self.log_error("弹窗创建超时", context={"retry": retry + 1})
                    result.error = f"弹窗创建超时（超时时间: {timeout}秒）"
                    continue
                    
            except Exception as e:
                self.log_error("弹窗创建过程中出现异常", e, {"retry": retry + 1})
                result.error = str(e)
                continue
        
        # 所有重试都失败
        self.log_error("弹窗创建失败", context={"max_retries": self.max_retries})
        result.error = f"经过 {self.max_retries} 次重试后仍无法创建弹窗"
        return result
    
    def cleanup(self):
        """清理资源"""
        try:
            self.thread_pool.shutdown(wait=True)
            self.log_info("线程池已关闭")
        except Exception as e:
            self.log_error("清理线程池失败", e)
        
        self.log_info("验证码弹窗管理器已关闭")


class CaptchaHealthMonitor:
    """验证码弹窗健康监控器"""
    
    def __init__(self, managers: list[CaptchaDialogManager]):
        """
        初始化健康监控器
        
        Args:
            managers: 要监控的Manager列表
        """
        self.managers = managers
        self.monitoring = False
        
    def start_monitoring(self, interval_seconds: int = 300):
        """开始监控"""
        self.monitoring = True
        self.log_info("开始健康监控", {"interval": interval_seconds})
        
        # 实际实现应该使用定时任务，这里简化处理
        
    def get_status_report(self) -> Dict[str, Any]:
        """获取状态报告"""
        report = {
            "timestamp": datetime.now().isoformat(),
            "total_managers": len(self.managers),
            "managers": []
        }
        
        for i, manager in enumerate(self.managers):
            manager_report = {
                "index": i,
                "log_prefix": manager.log_prefix,
                "health_stats": manager.health_check()
            }
            report["managers"].append(manager_report)
        
        return report
    
    def log_info(self, event: str, data: Dict[str, Any] = None):
        """记录信息日志"""
        if data is None:
            data = {}
        print(f"[HealthMonitor] {event} - {data}")


# 全局管理器实例缓存
_global_managers: Dict[str, CaptchaDialogManager] = {}


def get_captcha_dialog_manager(name: str, **kwargs) -> CaptchaDialogManager:
    """
    获取或创建全局的验证码弹窗管理器（单例模式）
    
    Args:
        name: 管理器名称
        **kwargs: 传递给构造函数的参数
        
    Returns:
        验证码弹窗管理器实例
    """
    if name not in _global_managers:
        _global_managers[name] = CaptchaDialogManager(**kwargs)
    
    return _global_managers[name]