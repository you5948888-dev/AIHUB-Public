"""企业级熔断器模块。

支持：
- 熔断保护
- 降级策略
- 自动恢复
"""

import os
import threading
import time
from dataclasses import dataclass
from enum import Enum
from functools import wraps
from typing import Any, Callable, Dict, Optional

from ..core import get_logger
from ..core.cluster_stats import (
    FLUSH_INTERVAL_SECONDS,
    STALE_SECONDS,
    SharedJsonFile,
    instance_id,
    live_instances,
    prune_instances,
)

logger = get_logger(__name__)


class CircuitState(str, Enum):
    """熔断器状态。"""

    CLOSED = "closed"  # 正常状态
    OPEN = "open"  # 熔断状态
    HALF_OPEN = "half_open"  # 半开状态


@dataclass
class CircuitBreakerConfig:
    """熔断器配置。"""

    failure_threshold: int = 5  # 失败阈值
    success_threshold: int = 3  # 成功阈值（半开状态）
    timeout: float = 60.0  # 熔断超时（秒）
    half_open_max_calls: int = 3  # 半开状态最大调用数


class CircuitBreaker:
    """熔断器。"""

    def __init__(
        self,
        name: str,
        config: CircuitBreakerConfig = None,
    ):
        self.name = name
        self.config = config or CircuitBreakerConfig()
        self.logger = get_logger(f"circuit.{name}")

        # 状态
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.success_count = 0
        self.last_failure_time = 0
        self.half_open_calls = 0

        # 统计
        self.stats = {
            "total_calls": 0,
            "successful_calls": 0,
            "failed_calls": 0,
            "rejected_calls": 0,
            "state_changes": 0,
        }

    def before_call(self) -> None:
        """调用前准入：计数并检查状态，不允许时抛 :class:`CircuitBreakerOpenError`。

        第 129 轮把 ``call()`` 拆成 ``before_call`` / ``record_success`` /
        ``record_failure``：异步调用方（``app/runtime/llm.py`` 的模型请求）
        不能把整个协程塞进同步的 ``call()``，但「准入 → 执行 → 记账」
        的三段语义必须与同步版一致。
        """
        self.stats["total_calls"] += 1
        if not self._can_call():
            self.stats["rejected_calls"] += 1
            raise CircuitBreakerOpenError(f"熔断器 {self.name} 已打开")

    def record_success(self) -> None:
        """记录一次成功调用。"""
        self._on_success()

    def record_failure(self) -> None:
        """记录一次失败调用。"""
        self._on_failure()

    def call(self, func: Callable, *args, **kwargs) -> Any:
        """执行调用。"""
        self.before_call()

        try:
            result = func(*args, **kwargs)
            self.record_success()
            return result
        except Exception:
            self.record_failure()
            raise

    def _can_call(self) -> bool:
        """检查是否可以调用。"""
        if self.state == CircuitState.CLOSED:
            return True

        if self.state == CircuitState.OPEN:
            # 检查是否超时
            if time.time() - self.last_failure_time > self.config.timeout:
                self._change_state(CircuitState.HALF_OPEN)
                return True
            return False

        if self.state == CircuitState.HALF_OPEN:
            # 半开状态限制调用数
            if self.half_open_calls < self.config.half_open_max_calls:
                self.half_open_calls += 1
                return True
            return False

        return False

    def _on_success(self) -> None:
        """成功回调。"""
        self.stats["successful_calls"] += 1

        if self.state == CircuitState.HALF_OPEN:
            self.success_count += 1
            if self.success_count >= self.config.success_threshold:
                self._change_state(CircuitState.CLOSED)

        # 重置失败计数
        if self.state == CircuitState.CLOSED:
            self.failure_count = 0

    def _on_failure(self) -> None:
        """失败回调。"""
        self.stats["failed_calls"] += 1
        self.failure_count += 1
        self.last_failure_time = time.time()

        if self.state == CircuitState.CLOSED:
            if self.failure_count >= self.config.failure_threshold:
                self._change_state(CircuitState.OPEN)

        if self.state == CircuitState.HALF_OPEN:
            self._change_state(CircuitState.OPEN)

    def _change_state(self, new_state: CircuitState) -> None:
        """改变状态。"""
        old_state = self.state
        self.state = new_state
        self.stats["state_changes"] += 1

        # 重置计数
        if new_state == CircuitState.CLOSED:
            self.failure_count = 0
            self.success_count = 0
        elif new_state == CircuitState.HALF_OPEN:
            self.success_count = 0
            self.half_open_calls = 0

        self.logger.info(f"状态变更: {old_state.value} -> {new_state.value}")

    def reset(self) -> None:
        """重置熔断器。"""
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.success_count = 0
        self.half_open_calls = 0
        self.logger.info("熔断器重置")

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息。"""
        return {
            "name": self.name,
            "state": self.state.value,
            **self.stats,
        }


class CircuitBreakerOpenError(Exception):
    """熔断器打开异常。"""

    pass


#: 集群视图里逐项求和的计数键。
_BREAKER_COUNTERS = ("total_calls", "successful_calls", "failed_calls", "rejected_calls", "state_changes")


def publish_breaker_snapshot(
    shared: SharedJsonFile,
    instance: str,
    stats_by_name: Dict[str, Dict[str, Any]],
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """把本进程的熔断器**状态快照**写进共享文件（每个实例一行）。"""

    def mutate(data: Dict[str, Any]) -> None:
        instances = data.get("instances")
        if not isinstance(instances, dict):
            instances = {}
            data["instances"] = instances
        instances[instance] = {
            "pid": os.getpid(),
            "updated_at": now if now is not None else time.time(),
            "breakers": stats_by_name,
        }
        prune_instances(data, now)

    return shared.update(mutate)


def aggregate_breaker_snapshots(
    payload: Dict[str, Any],
    now: Optional[float] = None,
    stale_seconds: float = STALE_SECONDS,
) -> tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """把各实例快照合成一份视图：计数求和，状态取**最坏**（任一副本打开即打开）。

    状态不能求和也不能投票：副本 A 的熔断器打开说明它在打上游时连续失败，
    面板写成「closed」会让运维以为下游健康。
    """
    live = live_instances(payload, now=now, stale_seconds=stale_seconds)
    merged: Dict[str, Dict[str, Any]] = {}
    for iid, row in live.items():
        breakers = row.get("breakers")
        if not isinstance(breakers, dict):
            continue
        for name, stats in breakers.items():
            if not isinstance(stats, dict):
                continue
            target = merged.setdefault(
                name,
                {
                    "name": name,
                    "state": "closed",
                    **{key: 0 for key in _BREAKER_COUNTERS},
                    "open_instances": 0,
                    "instances": {},
                },
            )
            for key in _BREAKER_COUNTERS:
                try:
                    target[key] += int(stats.get(key, 0))
                except (TypeError, ValueError):
                    continue
            state = str(stats.get("state") or "closed")
            target["instances"][iid] = state
            if state == "open":
                target["open_instances"] += 1
                target["state"] = "open"
            elif state == "half_open" and target["state"] != "open":
                target["state"] = "half_open"
    return merged, live


# 熔断器管理器
class CircuitBreakerManager:
    """熔断器管理器。

    第 137 轮：除本进程的熔断器外，还按 5 秒节奏把状态快照写进共享文件
    ``data/cluster-stats/circuit-breakers.json``（``AF_CLUSTER_STATS_DIR`` 可覆盖），
    :meth:`get_cluster_stats` 给出各副本计数之和与「最坏状态」。
    **熔断动作本身仍是各副本独立执行**：共享的是读数，不是准入判定。
    """

    _instance: Optional["CircuitBreakerManager"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if hasattr(self, "_initialized"):
            return

        self._initialized = True
        self.breakers: Dict[str, CircuitBreaker] = {}
        self._shared = SharedJsonFile("circuit-breakers")
        self._publish_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._publish_stop = threading.Event()
        self._publisher: Optional[threading.Thread] = None

    def get_or_create(
        self,
        name: str,
        config: CircuitBreakerConfig = None,
    ) -> CircuitBreaker:
        """获取或创建熔断器。"""
        if name not in self.breakers:
            self.breakers[name] = CircuitBreaker(name, config)
            self._ensure_publisher()
        return self.breakers[name]

    def _local_stats(self) -> Dict[str, Dict[str, Any]]:
        return {name: breaker.get_stats() for name, breaker in list(self.breakers.items())}

    def publish(self) -> bool:
        """立即把本进程快照写进共享文件（失败不抛，返回 ``False``）。"""
        with self._publish_lock:
            return publish_breaker_snapshot(self._shared, instance_id(), self._local_stats()) is not None

    def _publish_loop(self) -> None:
        while not self._publish_stop.wait(FLUSH_INTERVAL_SECONDS):
            if self.breakers:
                self.publish()

    def _ensure_publisher(self) -> None:
        if self._publisher is not None and self._publisher.is_alive():
            return
        with self._start_lock:
            if self._publisher is not None and self._publisher.is_alive():
                return
            self._publisher = threading.Thread(
                target=self._publish_loop, name="circuit-breaker-publisher", daemon=True
            )
            self._publisher.start()

    def get_cluster_stats(self) -> Dict[str, Any]:
        """**全站**熔断器视图：各副本计数求和、状态取最坏。

        读之前先发布本进程的当前快照：本进程刚注册/重置的熔断器不能等到
        下一个 5 秒周期才出现在面板上（重置后还显示旧状态会更糟）；
        本进程已经没有熔断器时也要发布空表，否则共享文件里会留着已删除的旧行。
        """
        self.publish()
        payload = self._shared.read()
        merged, live = aggregate_breaker_snapshots(payload)
        return {
            "breakers": merged,
            "instances": [{"instance": key, **row} for key, row in sorted(live.items())],
            "replicas_seen": len(live),
            "shared": True,
            "scope": "cluster",
            "stale_after_seconds": STALE_SECONDS,
        }


# 全局实例
circuit_manager = CircuitBreakerManager()


# 装饰器
def circuit_breaker(
    name: str,
    failure_threshold: int = 5,
    timeout: float = 60.0,
):
    """熔断器装饰器。"""

    def decorator(func):
        breaker = circuit_manager.get_or_create(
            name,
            CircuitBreakerConfig(
                failure_threshold=failure_threshold,
                timeout=timeout,
            ),
        )

        @wraps(func)
        def wrapper(*args, **kwargs):
            return breaker.call(func, *args, **kwargs)

        wrapper.breaker = breaker
        return wrapper

    return decorator
