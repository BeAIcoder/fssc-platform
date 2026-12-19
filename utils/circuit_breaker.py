"""
熔断器模式实现 - 用于验证码弹窗的错误边界和恢复机制

核心特性：
1. 熔断器状态管理（闭合/打开/半开）
2. 错误计数和阈值控制
3. 自动恢复和重试机制
4. 降级方案支持
"""

import time
import logging
from enum import Enum
from threading import Lock
from typing import Optional, Callable, Any, Dict
from dataclasses import dataclass, field


class CircuitState(Enum):
    """熔断器状态"""
    CLOSED = "closed"      # 正常状态，请求可以通过
    OPEN = "open"          # 熔断状态，拒绝所有请求
    HALF_OPEN = "half_open"  # 半开状态，尝试有限请求


@dataclass
class CircuitBreakerMetrics:
    """熔断器性能指标"""
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    rejected_requests: int = 0  # 被熔断器拒绝的请求
    last_failure_time: Optional[float] = None
    last_success_time: Optional[float] = None
    current_consecutive_failures: int = 0


class CircuitBreaker:
    """熔断器"""
    
    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,        # 连续失败多少次触发熔断
        recovery_timeout: float = 30.0,    # 熔断后多久进入半开状态（秒）
        half_open_max_requests: int = 2,   # 半开状态允许的最大请求数
        success_threshold: int = 3,        # 半开状态下成功多少次恢复
        fallback_func: Optional[Callable] = None  # 降级函数
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.half_open_max_requests = half_open_max_requests
        self.success_threshold = success_threshold
        self.fallback_func = fallback_func
        
        self.state = CircuitState.CLOSED
        self.metrics = CircuitBreakerMetrics()
        self.lock = Lock()
        self.half_open_requests = 0
        self.half_open_successes = 0
        
        self.logger = logging.getLogger(f"circuit_breaker.{name}")
        self._setup_logging()
        
        self.logger.info(f"熔断器初始化: {name}, 阈值={failure_threshold}, 恢复时间={recovery_timeout}s")
    
    def _setup_logging(self):
        """设置日志"""
        if not self.logger.handlers:
            handler = logging.StreamHandler()
            formatter = logging.Formatter(
                f'%(asctime)s - {self.name} - %(levelname)s - %(message)s'
            )
            handler.setFormatter(formatter)
            self.logger.addHandler(handler)
            self.logger.setLevel(logging.INFO)
    
    def record_success(self):
        """记录成功请求"""
        with self.lock:
            self.metrics.total_requests += 1
            self.metrics.successful_requests += 1
            self.metrics.current_consecutive_failures = 0
            self.metrics.last_success_time = time.time()
            
            if self.state == CircuitState.HALF_OPEN:
                self.half_open_requests += 1
                self.half_open_successes += 1
                
                # 半开状态下如果成功次数达到阈值，恢复为闭合状态
                if self.half_open_successes >= self.success_threshold:
                    self.state = CircuitState.CLOSED
                    self.half_open_requests = 0
                    self.half_open_successes = 0
                    self.logger.info("熔断器恢复闭合状态")
            
            self.logger.debug(f"请求成功, 累计成功={self.metrics.successful_requests}")
    
    def record_failure(self):
        """记录失败请求"""
        with self.lock:
            self.metrics.total_requests += 1
            self.metrics.failed_requests += 1
            self.metrics.current_consecutive_failures += 1
            self.metrics.last_failure_time = time.time()
            
            self.logger.warning(f"请求失败, 连续失败={self.metrics.current_consecutive_failures}")
            
            # 检查是否需要触发熔断
            if (self.state == CircuitState.CLOSED and 
                self.metrics.current_consecutive_failures >= self.failure_threshold):
                self.state = CircuitState.OPEN
                self.logger.error(f"熔断器触发打开状态, 连续失败={self.metrics.current_consecutive_failures}")
            
            elif self.state == CircuitState.HALF_OPEN:
                # 半开状态下失败，立即重新打开
                self.state = CircuitState.OPEN
                self.half_open_requests = 0
                self.half_open_successes = 0
                self.logger.warning("半开状态下失败，重新打开熔断器")
    
    def record_rejected(self):
        """记录被拒绝的请求"""
        with self.lock:
            self.metrics.rejected_requests += 1
            self.logger.info("请求被熔断器拒绝")
    
    def allow_request(self) -> bool:
        """检查是否允许请求通过"""
        with self.lock:
            current_time = time.time()
            
            # 闭合状态：允许所有请求
            if self.state == CircuitState.CLOSED:
                return True
            
            # 打开状态：检查是否到恢复时间
            elif self.state == CircuitState.OPEN:
                if (self.metrics.last_failure_time and 
                    current_time - self.metrics.last_failure_time > self.recovery_timeout):
                    # 进入半开状态尝试恢复
                    self.state = CircuitState.HALF_OPEN
                    self.half_open_requests = 0
                    self.half_open_successes = 0
                    self.logger.info("进入半开状态，尝试恢复")
                    return True
                else:
                    # 还在熔断期内，拒绝请求
                    return False
            
            # 半开状态：检查是否超过最大请求数
            elif self.state == CircuitState.HALF_OPEN:
                if self.half_open_requests < self.half_open_max_requests:
                    return True
                else:
                    return False
            
            return False
    
    def execute(self, func: Callable, *args, **kwargs) -> Any:
        """
        执行受熔断器保护的函数
        
        Args:
            func: 要执行的函数
            *args, **kwargs: 函数参数
            
        Returns:
            函数执行结果，或者降级函数结果
            
        Raises:
            如果熔断器打开且无降级函数，则抛出CircuitBreakerOpenError
        """
        # 检查是否允许请求
        if not self.allow_request():
            self.record_rejected()
            
            # 如果有降级函数，使用降级方案
            if self.fallback_func:
                self.logger.info("使用降级方案")
                try:
                    result = self.fallback_func(*args, **kwargs)
                    return result
                except Exception as e:
                    self.logger.error(f"降级方案失败: {e}")
                    raise CircuitBreakerOpenError(f"熔断器打开且降级方案失败: {e}")
            else:
                raise CircuitBreakerOpenError(f"熔断器打开: {self.name}")
        
        # 执行实际函数
        try:
            result = func(*args, **kwargs)
            self.record_success()
            return result
        except Exception as e:
            self.record_failure()
            raise  # 重新抛出原始异常
    
    def get_status(self) -> Dict[str, Any]:
        """获取熔断器状态"""
        with self.lock:
            return {
                "name": self.name,
                "state": self.state.value,
                "metrics": {
                    "total_requests": self.metrics.total_requests,
                    "successful_requests": self.metrics.successful_requests,
                    "failed_requests": self.metrics.failed_requests,
                    "rejected_requests": self.metrics.rejected_requests,
                    "current_consecutive_failures": self.metrics.current_consecutive_failures,
                    "success_rate": (self.metrics.successful_requests / self.metrics.total_requests
                                   if self.metrics.total_requests > 0 else 0.0),
                    "last_failure_time": self.metrics.last_failure_time,
                    "last_success_time": self.metrics.last_success_time,
                },
                "half_open_status": {
                    "requests": self.half_open_requests,
                    "successes": self.half_open_successes,
                    "max_requests": self.half_open_max_requests,
                    "success_threshold": self.success_threshold,
                },
                "config": {
                    "failure_threshold": self.failure_threshold,
                    "recovery_timeout": self.recovery_timeout,
                }
            }
    
    def reset(self):
        """重置熔断器"""
        with self.lock:
            self.state = CircuitState.CLOSED
            self.metrics = CircuitBreakerMetrics()
            self.half_open_requests = 0
            self.half_open_successes = 0
            self.logger.info("熔断器已重置")


class CircuitBreakerOpenError(Exception):
    """熔断器打开异常"""
    pass


class CaptchaCircuitBreakerRegistry:
    """验证码弹窗熔断器注册表（单例）"""
    
    _instance = None
    _breakers: Dict[str, CircuitBreaker] = {}
    _lock = Lock()
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    
    @classmethod
    def get_breaker(cls, name: str, **kwargs) -> CircuitBreaker:
        """获取或创建熔断器"""
        with cls._lock:
            if name not in cls._breakers:
                cls._breakers[name] = CircuitBreaker(name, **kwargs)
            return cls._breakers[name]
    
    @classmethod
    def get_all_breakers(cls) -> Dict[str, Dict[str, Any]]:
        """获取所有熔断器状态"""
        with cls._lock:
            return {name: breaker.get_status() for name, breaker in cls._breakers.items()}
    
    @classmethod
    def reset_breaker(cls, name: str):
        """重置指定熔断器"""
        with cls._lock:
            if name in cls._breakers:
                cls._breakers[name].reset()
    
    @classmethod
    def reset_all(cls):
        """重置所有熔断器"""
        with cls._lock:
            for breaker in cls._breakers.values():
                breaker.reset()


def captcha_fallback(image_path: str) -> str:
    """
    验证码弹窗降级方案：命令行输入
    当GUI弹窗失败时，使用命令行回退
    """
    print("\n=== 验证码弹窗熔断器触发降级方案 ===")
    print(f"验证码图片已保存到: {image_path}")
    print("（默认GUI弹窗已熔断，请使用命令行输入）")
    
    try:
        with open(image_path, 'rb') as f:
            print(f"图片大小: {len(f.read())} 字节")
    except Exception:
        pass
    
    while True:
        try:
            captcha = input("请输入验证码（或按Ctrl+C取消）: ").strip()
            if captcha:
                print(f"您输入的验证码为: {captcha}")
                return captcha
            else:
                print("验证码不能为空，请重新输入")
        except KeyboardInterrupt:
            print("\n用户取消输入")
            raise


# 全局熔断器实例获取函数
def get_captcha_breaker(name: str = "captcha_dialog") -> CircuitBreaker:
    """获取验证码弹窗专用熔断器"""
    return CaptchaCircuitBreakerRegistry.get_breaker(
        name=name,
        failure_threshold=3,      # 3次连续失败触发熔断
        recovery_timeout=60.0,    # 熔断60秒后尝试恢复
        half_open_max_requests=1, # 半开状态只允许1个请求
        success_threshold=2,      # 需要2次连续成功恢复
        fallback_func=captcha_fallback  # 设置降级方案
    )


if __name__ == "__main__":
    # 测试代码
    import random
    
    breaker = get_captcha_breaker("test_captcha")
    print("初始状态:", breaker.get_status())
    
    # 模拟一些请求
    for i in range(10):
        try:
            if random.random() > 0.5:
                breaker.record_success()
                print(f"请求 {i}: 成功")
            else:
                breaker.record_failure()
                print(f"请求 {i}: 失败")
        except Exception as e:
            print(f"请求 {i}: 被拒绝 - {e}")
        
        print(f"状态: {breaker.get_status()}")
        time.sleep(0.1)