"""
验证码弹窗管理器同步包装器 - 为Tkinter GUI提供同步接口

由于原管理器使用async/await异步接口，但在Tkinter主线程中难以使用，
本模块提供同步包装器，使用线程+事件方式进行同步调用。
"""
import tkinter as tk
import threading
import queue
import time
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any

from logger import log_info, log_error

# 尝试导入原管理器
try:
    from utils.captcha_dialog_manager import get_captcha_dialog_manager, CaptchaResult
    ORIGINAL_MANAGER_AVAILABLE = True
except ImportError:
    ORIGINAL_MANAGER_AVAILABLE = False


class CaptchaManagerSync:
    """同步验证码弹窗管理器"""
    
    def __init__(self, name: str = "input_vat_tool"):
        self.name = name
        self.result_queue = queue.Queue(maxsize=1)
        self.manager = None
        
        if ORIGINAL_MANAGER_AVAILABLE:
            try:
                self.manager = get_captcha_dialog_manager(
                    name=name,
                    log_prefix=f"{name}_sync",
                    max_retries=3,
                    health_check=True,
                    max_workers=1
                )
                log_info("验证码同步管理器", f"原管理器加载成功: {name}")
            except Exception as e:
                log_error("加载原验证码管理器失败", e)
                self.manager = None
        
    def show_captcha_dialog_sync(self, parent: tk.Tk, image_path: str, timeout: float = 180.0) -> Optional[str]:
        """
        同步显示验证码弹窗
        
        Args:
            parent: 父窗口
            image_path: 验证码图片路径
            timeout: 超时时间（秒）
            
        Returns:
            用户输入的验证码，或None（取消或超时）
        """
        start_time = datetime.now()
        result_key = f"captcha_{start_time.timestamp()}"
        
        log_info("验证码同步管理器", f"开始显示验证码弹窗: {image_path}, timeout={timeout}s")
        
        # 使用回退方案：直接调用原方法
        if not self.manager:
            from input_vat_gui import InputVATGUI
            # 创建临时对象使用原方法
            if hasattr(parent, '_show_captcha_dialog'):
                log_info("验证码同步管理器", "使用原_show_captcha_dialog方法")
                # 这里我们实际上会使用线程执行原方法
                result = self._run_original_method(parent, image_path, timeout)
                return result
            else:
                log_error("验证码同步管理器", "无法找到_show_captcha_dialog方法")
                return None
        
        try:
            # 在线程中异步执行
            def _async_task():
                try:
                    # 读取图片数据
                    with open(image_path, 'rb') as f:
                        captcha_data = f.read()
                    
                    # 使用原管理器
                    import asyncio
                    future = asyncio.run_coroutine_threadsafe(
                        self.manager.create_captcha_dialog(
                            parent_window=parent,
                            captcha_image=captcha_data,
                            title="验证码输入",
                            timeout=timeout
                        ),
                        asyncio.new_event_loop()  # 创建新的事件循环
                    )
                    
                    try:
                        result = future.result(timeout=timeout + 10)
                        if result and result.value:
                            self.result_queue.put(("success", result.value), timeout=1)
                        elif result and result.cancelled:
                            self.result_queue.put(("cancelled", None), timeout=1)
                        else:
                            self.result_queue.put(("error", result.error if result else "未知错误"), timeout=1)
                    except Exception as e:
                        self.result_queue.put(("error", f"异步执行失败: {str(e)}"), timeout=1)
                        
                except Exception as e:
                    self.result_queue.put(("error", f"任务执行失败: {str(e)}"), timeout=1)
            
            # 启动线程
            thread = threading.Thread(target=_async_task, daemon=True, name=f"{self.name}_captcha_thread")
            thread.start()
            
            # 等待结果
            try:
                result_type, result_value = self.result_queue.get(timeout=timeout)
                
                if result_type == "success":
                    log_info("验证码同步管理器", f"验证码输入成功: {result_value}")
                    return result_value
                elif result_type == "cancelled":
                    log_info("验证码同步管理器", "用户取消验证码输入")
                    return None
                else:
                    log_error("验证码同步管理器", f"验证码输入失败: {result_value}")
                    return None
                    
            except queue.Empty:
                log_error("验证码同步管理器", f"验证码输入超时: {timeout}s")
                return None
                
        except Exception as e:
            log_error("验证码同步管理器", f"验证码弹窗显示异常: {e}")
            return None
    
    def _run_original_method(self, parent, image_path: str, timeout: float) -> Optional[str]:
        """运行原_show_captcha_dialog方法"""
        from threading import Event
        
        result_event = Event()
        result_container = {"value": None, "error": None}
        
        def _original_method_wrapper():
            try:
                # 尝试调用原方法
                if hasattr(parent, '_show_captcha_dialog'):
                    # 这里需要适配原方法的调用方式
                    # 由于原方法期望在主线程调用，我们需要使用after
                    def _invoke_original():
                        try:
                            # 调用原方法
                            original_method = parent._show_captcha_dialog
                            original_method(image_path)
                            # 假设原方法会设置_captcha_result
                            if hasattr(parent, '_captcha_result') and parent._captcha_result:
                                result_container["value"] = parent._captcha_result.get("value")
                        except Exception as e:
                            result_container["error"] = str(e)
                        finally:
                            result_event.set()
                    
                    parent.after(0, _invoke_original)
                else:
                    result_container["error"] = "没有找到原验证码弹窗方法"
                    result_event.set()
            except Exception as e:
                result_container["error"] = f"调用原方法失败: {e}"
                result_event.set()
        
        # 启动线程
        thread = threading.Thread(target=_original_method_wrapper, daemon=True)
        thread.start()
        
        # 等待结果
        if result_event.wait(timeout):
            if result_container["error"]:
                log_error("验证码同步管理器", f"原方法执行失败: {result_container['error']}")
                return None
            else:
                return result_container["value"]
        else:
            log_error("验证码同步管理器", f"原方法执行超时: {timeout}s")
            return None


# 全局实例缓存
_sync_managers = {}


def get_sync_captcha_manager(name: str = "default") -> CaptchaManagerSync:
    """获取同步验证码管理器实例（单例模式）"""
    if name not in _sync_managers:
        _sync_managers[name] = CaptchaManagerSync(name)
    return _sync_managers[name]