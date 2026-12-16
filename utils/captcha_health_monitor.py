#!/usr/bin/env python
"""
验证码健康检查模块 - 长效维护机制

功能：
1. 定期心跳检查和数据收集
2. 验证码弹窗成功率统计
3. 性能指标导出到JSON文件
4. 实时告警：连续失败时通知
"""

import json
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, asdict
from enum import Enum

class HealthStatus(Enum):
    """健康状态枚举"""
    HEALTHY = "healthy"        # 健康状态
    WARNING = "warning"        # 警告状态（成功率下降）
    FAILING = "failing"        # 失败状态（连续失败）
    DOWN = "down"              # 宕机状态（完全不可用）

@dataclass
class CaptchaEvent:
    """验证码事件记录"""
    event_id: str
    timestamp: datetime
    tool_name: str
    event_type: str  # "dialog_created", "dialog_closed", "captcha_submitted", "error", "timeout"
    success: bool
    captcha_value: Optional[str] = None
    error_message: Optional[str] = None
    execution_time_ms: Optional[int] = None
    metadata: Dict[str, Any] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典格式"""
        data = asdict(self)
        data['timestamp'] = self.timestamp.isoformat()
        return data

@dataclass
class HealthMetrics:
    """健康指标"""
    tool_name: str
    timestamp: datetime
    total_attempts: int = 0
    successful_attempts: int = 0
    failed_attempts: int = 0
    timeout_attempts: int = 0
    avg_execution_time_ms: float = 0.0
    success_rate_7d: float = 0.0
    failure_rate_7d: float = 0.0
    consecutive_failures: int = 0
    last_event_time: Optional[datetime] = None
    status: HealthStatus = HealthStatus.HEALTHY
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典格式"""
        data = asdict(self)
        data['timestamp'] = self.timestamp.isoformat()
        data['status'] = self.status.value
        data['last_event_time'] = self.last_event_time.isoformat() if self.last_event_time else None
        return data

class CaptchaHealthMonitor:
    """验证码健康监控器"""
    
    def __init__(self, data_dir: Optional[str] = None):
        """初始化健康监控器
        
        Args:
            data_dir: 数据存储目录，默认为当前工作目录下的.health_monitor/
        """
        if data_dir is None:
            self.data_dir = Path.cwd() / ".health_monitor"
        else:
            self.data_dir = Path(data_dir)
        
        self.data_dir.mkdir(exist_ok=True)
        
        # 事件存储
        self.events: List[CaptchaEvent] = []
        self.max_events = 10000  # 最大存储事件数
        
        # 指标存储
        self.metrics_by_tool: Dict[str, HealthMetrics] = {}
        
        # 监控线程
        self._monitor_thread: Optional[threading.Thread] = None
        self._stop_monitor = threading.Event()
        
        # 锁
        self._lock = threading.RLock()
        self._start_time = datetime.now()
        
        # 告警阈值
        self.warning_threshold = 80.0  # 80%成功率警告
        self.failing_threshold = 50.0  # 50%成功率失败
        self.consecutive_failure_threshold = 3  # 连续3次失败触发告警
        
        print(f"[健康监控] 监控器已初始化，数据目录: {self.data_dir}")
    
    def record_event(self, tool_name: str, event_type: str, success: bool, 
                    execution_time_ms: Optional[int] = None, 
                    captcha_value: Optional[str] = None,
                    error_message: Optional[str] = None,
                    metadata: Optional[Dict[str, Any]] = None) -> str:
        """记录验证码事件
        
        Args:
            tool_name: 工具名称
            event_type: 事件类型
            success: 是否成功
            execution_time_ms: 执行时间（毫秒）
            captcha_value: 验证码值
            error_message: 错误信息
            metadata: 额外元数据
            
        Returns:
            事件ID
        """
        with self._lock:
            # 创建事件
            event = CaptchaEvent(
                event_id=str(uuid.uuid4()),
                timestamp=datetime.now(),
                tool_name=tool_name,
                event_type=event_type,
                success=success,
                captcha_value=captcha_value,
                error_message=error_message,
                execution_time_ms=execution_time_ms,
                metadata=metadata or {}
            )
            
            # 添加到事件列表
            self.events.append(event)
            
            # 清理旧事件
            if len(self.events) > self.max_events:
                self.events = self.events[-self.max_events:]
            
            # 更新指标
            self._update_metrics(event)
            
            # 检查告警条件
            self._check_alerts(event)
            
            # 定期保存
            if len(self.events) % 100 == 0:
                self._save_data()
            
            return event.event_id
    
    def _update_metrics(self, event: CaptchaEvent):
        """更新健康指标"""
        tool_name = event.tool_name
        
        # 获取或创建指标
        if tool_name not in self.metrics_by_tool:
            self.metrics_by_tool[tool_name] = HealthMetrics(
                tool_name=tool_name,
                timestamp=datetime.now()
            )
        
        metrics = self.metrics_by_tool[tool_name]
        
        # 更新基础统计
        metrics.total_attempts += 1
        
        if event.success:
            metrics.successful_attempts += 1
            metrics.consecutive_failures = 0
        else:
            metrics.failed_attempts += 1
            metrics.consecutive_failures += 1
        
        if event.event_type == "timeout":
            metrics.timeout_attempts += 1
        
        # 更新执行时间统计
        if event.execution_time_ms is not None:
            total_time = metrics.avg_execution_time_ms * (metrics.total_attempts - 1)
            metrics.avg_execution_time_ms = (total_time + event.execution_time_ms) / metrics.total_attempts
        
        # 更新最后事件时间
        metrics.last_event_time = datetime.now()
        
        # 计算7天成功率（简化版：最近100次成功率）
        recent_events = [e for e in self.events[-100:] if e.tool_name == tool_name]
        if recent_events:
            successful_recent = sum(1 for e in recent_events if e.success)
            metrics.success_rate_7d = (successful_recent / len(recent_events)) * 100
            metrics.failure_rate_7d = 100 - metrics.success_rate_7d
        
        # 更新状态
        if metrics.success_rate_7d < self.failing_threshold:
            metrics.status = HealthStatus.FAILING
        elif metrics.success_rate_7d < self.warning_threshold:
            metrics.status = HealthStatus.WARNING
        elif metrics.consecutive_failures >= self.consecutive_failure_threshold:
            metrics.status = HealthStatus.FAILING
        else:
            metrics.status = HealthStatus.HEALTHY
    
    def _check_alerts(self, event: CaptchaEvent):
        """检查告警条件"""
        tool_name = event.tool_name
        
        if tool_name not in self.metrics_by_tool:
            return
        
        metrics = self.metrics_by_tool[tool_name]
        
        # 生成告警（简化版：打印到控制台）
        if metrics.status == HealthStatus.FAILING:
            print(f"[WARNING] [健康监控] 告警: {tool_name} 处于失败状态!")
            print(f"   成功率: {metrics.success_rate_7d:.1f}%, 连续失败: {metrics.consecutive_failures}")
        
        elif metrics.status == HealthStatus.WARNING:
            print(f"[WARNING] [健康监控] 警告: {tool_name} 成功率下降!")
            print(f"   当前成功率: {metrics.success_rate_7d:.1f}% (警告阈值: {self.warning_threshold}%)")
            
        elif metrics.consecutive_failures == self.consecutive_failure_threshold:
            print(f"[WARNING] [健康监控] 警告: {tool_name} 已连续失败 {metrics.consecutive_failures} 次!")
    
    def start_monitoring(self, interval_seconds: int = 60):
        """启动监控线程
        
        Args:
            interval_seconds: 监控间隔（秒）
        """
        if self._monitor_thread is not None and self._monitor_thread.is_alive():
            print("[健康监控] 监控线程已在运行")
            return
        
        self._stop_monitor.clear()
        
        def _monitor_loop():
            print(f"[健康监控] 监控线程已启动，间隔: {interval_seconds}秒")
            
            last_save_time = time.time()
            
            while not self._stop_monitor.wait(interval_seconds):
                try:
                    current_time = time.time()
                    
                    # 每5分钟自动保存
                    if current_time - last_save_time >= 300:
                        self._save_data()
                        last_save_time = current_time
                    
                    # 输出状态报告
                    self._print_status_report()
                    
                except Exception as e:
                    print(f"[健康监控] 监控循环出错: {e}")
            
            print("[健康监控] 监控线程已停止")
        
        self._monitor_thread = threading.Thread(
            target=_monitor_loop,
            name="captcha_health_monitor",
            daemon=True
        )
        self._monitor_thread.start()
    
    def stop_monitoring(self):
        """停止监控线程"""
        if self._monitor_thread is None:
            return
        
        print("[健康监控] 正在停止监控线程...")
        self._stop_monitor.set()
        self._monitor_thread.join(timeout=5)
        self._save_data()  # 停止前保存数据
    
    def _print_status_report(self):
        """打印状态报告"""
        with self._lock:
            if not self.metrics_by_tool:
                return
            
            print("\n" + "="*60)
            print(f"[健康监控] 状态报告 - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
            print("="*60)
            
            for tool_name, metrics in self.metrics_by_tool.items():
                status_icon = {
                    HealthStatus.HEALTHY: "[OK]",
                    HealthStatus.WARNING: "[WARNING] ",
                    HealthStatus.FAILING: "[ERROR]",
                    HealthStatus.DOWN: "🛑"
                }.get(metrics.status, "❓")
                
                print(f"[STATS] {status_icon} {tool_name}:")
                print(f"   成功率: {metrics.success_rate_7d:.1f}% | 尝试次数: {metrics.total_attempts}")
                print(f"   成功: {metrics.successful_attempts} | 失败: {metrics.failed_attempts}")
                print(f"   平均执行时间: {metrics.avg_execution_time_ms:.0f}ms")
                print(f"   连续失败: {metrics.consecutive_failures}")
                print(f"   最后事件: {metrics.last_event_time.strftime('%H:%M:%S') if metrics.last_event_time else 'N/A'}")
                print()
            
            print("="*60)
    
    def get_status(self, tool_name: str) -> Optional[Dict[str, Any]]:
        """获取工具状态
        
        Args:
            tool_name: 工具名称
            
        Returns:
            状态字典，包含各项指标
        """
        with self._lock:
            if tool_name not in self.metrics_by_tool:
                return None
            
            metrics = self.metrics_by_tool[tool_name]
            return metrics.to_dict()
    
    def export_report(self, output_dir: Optional[str] = None) -> str:
        """导出健康报告
        
        Args:
            output_dir: 输出目录
            
        Returns:
            报告文件路径
        """
        if output_dir is None:
            output_dir = self.data_dir
            
        output_path = Path(output_dir)
        output_path.mkdir(exist_ok=True)
        
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_file = output_path / f"captcha_health_report_{timestamp}.json"
        
        with self._lock:
            report_data = {
                "export_time": datetime.now().isoformat(),
                "uptime_hours": (datetime.now() - self._start_time).total_seconds() / 3600,
                "tools": {
                    tool_name: metrics.to_dict()
                    for tool_name, metrics in self.metrics_by_tool.items()
                },
                "recent_events": [
                    event.to_dict()
                    for event in self.events[-100:]  # 最近100个事件
                ],
                "monitor_config": {
                    "warning_threshold": self.warning_threshold,
                    "failing_threshold": self.failing_threshold,
                    "consecutive_failure_threshold": self.consecutive_failure_threshold,
                    "max_events": self.max_events
                }
            }
        
        with open(report_file, 'w', encoding='utf-8') as f:
            json.dump(report_data, f, ensure_ascii=False, indent=2)
        
        print(f"[健康监控] 报告已导出: {report_file}")
        return str(report_file)
    
    def _save_data(self):
        """保存数据到文件"""
        try:
            data_file = self.data_dir / "monitor_data.json"
            
            with self._lock:
                save_data = {
                    "saved_at": datetime.now().isoformat(),
                    "events": [event.to_dict() for event in self.events],
                    "metrics": {
                        tool_name: metrics.to_dict()
                        for tool_name, metrics in self.metrics_by_tool.items()
                    }
                }
            
            with open(data_file, 'w', encoding='utf-8') as f:
                json.dump(save_data, f, ensure_ascii=False, indent=2)
            
        except Exception as e:
            print(f"[健康监控] 保存数据失败: {e}")
    
    def load_data(self):
        """从文件加载数据"""
        try:
            data_file = self.data_dir / "monitor_data.json"
            
            if not data_file.exists():
                print("[健康监控] 无历史数据可加载")
                return
            
            with open(data_file, 'r', encoding='utf-8') as f:
                loaded_data = json.load(f)
            
            with self._lock:
                # 加载事件
                self.events.clear()
                for event_dict in loaded_data.get("events", []):
                    event = CaptchaEvent(
                        event_id=event_dict["event_id"],
                        timestamp=datetime.fromisoformat(event_dict["timestamp"]),
                        tool_name=event_dict["tool_name"],
                        event_type=event_dict["event_type"],
                        success=event_dict["success"],
                        captcha_value=event_dict.get("captcha_value"),
                        error_message=event_dict.get("error_message"),
                        execution_time_ms=event_dict.get("execution_time_ms"),
                        metadata=event_dict.get("metadata", {})
                    )
                    self.events.append(event)
                
                # 加载指标
                self.metrics_by_tool.clear()
                for tool_name, metrics_dict in loaded_data.get("metrics", {}).items():
                    metrics = HealthMetrics(
                        tool_name=tool_name,
                        timestamp=datetime.fromisoformat(metrics_dict["timestamp"]),
                        total_attempts=metrics_dict["total_attempts"],
                        successful_attempts=metrics_dict["successful_attempts"],
                        failed_attempts=metrics_dict["failed_attempts"],
                        timeout_attempts=metrics_dict["timeout_attempts"],
                        avg_execution_time_ms=metrics_dict["avg_execution_time_ms"],
                        success_rate_7d=metrics_dict["success_rate_7d"],
                        failure_rate_7d=metrics_dict["failure_rate_7d"],
                        consecutive_failures=metrics_dict["consecutive_failures"],
                        last_event_time=datetime.fromisoformat(metrics_dict["last_event_time"]) if metrics_dict["last_event_time"] else None,
                        status=HealthStatus(metrics_dict["status"])
                    )
                    self.metrics_by_tool[tool_name] = metrics
            
            print(f"[健康监控] 已加载历史数据: {len(self.events)} 个事件")
            
        except Exception as e:
            print(f"[健康监控] 加载数据失败: {e}")

# 全局单例实例
_global_monitor: Optional[CaptchaHealthMonitor] = None

def get_global_health_monitor() -> CaptchaHealthMonitor:
    """获取全局健康监控器单例
    
    Returns:
        健康监控器实例
    """
    global _global_monitor
    
    if _global_monitor is None:
        # 默认数据目录在当前工作目录下
        data_dir = Path.cwd() / ".health_monitor"
        _global_monitor = CaptchaHealthMonitor(str(data_dir))
        _global_monitor.load_data()
    
    return _global_monitor

def record_captcha_event(tool_name: str, event_type: str, success: bool, 
                         execution_time_ms: Optional[int] = None,
                         captcha_value: Optional[str] = None,
                         error_message: Optional[str] = None,
                         metadata: Optional[Dict[str, Any]] = None) -> str:
    """记录验证码事件（便利函数）
    
    Args:
        tool_name: 工具名称
        event_type: 事件类型
        success: 是否成功
        execution_time_ms: 执行时间（毫秒）
        captcha_value: 验证码值
        error_message: 错误信息
        metadata: 额外元数据
        
    Returns:
        事件ID
    """
    monitor = get_global_health_monitor()
    return monitor.record_event(
        tool_name, event_type, success,
        execution_time_ms, captcha_value,
        error_message, metadata
    )

def start_health_monitoring(interval_seconds: int = 60):
    """启动健康监控（便利函数）"""
    monitor = get_global_health_monitor()
    monitor.start_monitoring(interval_seconds)

def stop_health_monitoring():
    """停止健康监控（便利函数）"""
    monitor = get_global_health_monitor()
    monitor.stop_monitoring()

def get_tool_status(tool_name: str) -> Optional[Dict[str, Any]]:
    """获取工具状态（便利函数）"""
    monitor = get_global_health_monitor()
    return monitor.get_status(tool_name)

def export_health_report(output_dir: Optional[str] = None) -> str:
    """导出健康报告（便利函数）"""
    monitor = get_global_health_monitor()
    return monitor.export_report(output_dir)

if __name__ == "__main__":
    # 测试代码
    monitor = CaptchaHealthMonitor()
    
    # 模拟一些事件
    monitor.record_event("input_vat_tool", "dialog_created", True)
    monitor.record_event("input_vat_tool", "captcha_submitted", True, 
                        execution_time_ms=2500, captcha_value="1234")
    monitor.record_event("input_vat_tool", "dialog_created", False, 
                        error_message="Window creation failed")
    
    # 打印状态
    monitor._print_status_report()
    
    # 导出报告
    report_path = monitor.export_report()
    print(f"\n测试完成，报告路径: {report_path}")