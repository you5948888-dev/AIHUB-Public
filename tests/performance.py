"""性能测试模块。

提供系统性能测试：
- 响应时间测试
- 并发测试
- 压力测试
"""

import asyncio
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Dict, List

from app.core import get_logger

logger = get_logger(__name__)


@dataclass
class PerformanceResult:
    """性能测试结果。"""

    test_name: str
    total_requests: int
    successful_requests: int
    failed_requests: int
    total_time: float
    avg_response_time: float
    min_response_time: float
    max_response_time: float
    p50_response_time: float
    p95_response_time: float
    p99_response_time: float
    requests_per_second: float
    error_rate: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "test_name": self.test_name,
            "total_requests": self.total_requests,
            "successful_requests": self.successful_requests,
            "failed_requests": self.failed_requests,
            "total_time": round(self.total_time, 2),
            "avg_response_time": round(self.avg_response_time * 1000, 2),  # ms
            "min_response_time": round(self.min_response_time * 1000, 2),
            "max_response_time": round(self.max_response_time * 1000, 2),
            "p50_response_time": round(self.p50_response_time * 1000, 2),
            "p95_response_time": round(self.p95_response_time * 1000, 2),
            "p99_response_time": round(self.p99_response_time * 1000, 2),
            "requests_per_second": round(self.requests_per_second, 2),
            "error_rate": round(self.error_rate, 4),
        }


class PerformanceTester:
    """性能测试器。

    使用示例：
        tester = PerformanceTester()
        result = tester.run_test(
            name="问答接口测试",
            func=lambda: call_api("/chat/stream"),
            num_requests=100,
            concurrency=10,
        )
    """

    def __init__(self):
        """初始化性能测试器。"""
        self.logger = get_logger("performance")

    def run_test(
        self,
        name: str,
        func: Callable,
        num_requests: int = 100,
        concurrency: int = 10,
    ) -> PerformanceResult:
        """运行性能测试。

        Args:
            name: 测试名称
            func: 测试函数
            num_requests: 总请求数
            concurrency: 并发数

        Returns:
            测试结果
        """
        self.logger.info(f"开始性能测试: {name}")
        self.logger.info(f"请求数: {num_requests}, 并发数: {concurrency}")

        response_times: List[float] = []
        successful = 0
        failed = 0

        start_time = time.time()

        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = []
            for _ in range(num_requests):
                futures.append(executor.submit(self._execute_request, func))

            for future in futures:
                try:
                    result = future.result()
                    if result["success"]:
                        successful += 1
                        response_times.append(result["time"])
                    else:
                        failed += 1
                except Exception as e:
                    failed += 1
                    self.logger.error(f"请求失败: {e}")

        total_time = time.time() - start_time

        # 计算统计数据
        if response_times:
            sorted_times = sorted(response_times)
            avg_time = statistics.mean(sorted_times)
            min_time = min(sorted_times)
            max_time = max(sorted_times)
            p50 = sorted_times[int(len(sorted_times) * 0.5)]
            p95 = sorted_times[int(len(sorted_times) * 0.95)]
            p99 = sorted_times[int(len(sorted_times) * 0.99)]
        else:
            avg_time = min_time = max_time = p50 = p95 = p99 = 0

        result = PerformanceResult(
            test_name=name,
            total_requests=num_requests,
            successful_requests=successful,
            failed_requests=failed,
            total_time=total_time,
            avg_response_time=avg_time,
            min_response_time=min_time,
            max_response_time=max_time,
            p50_response_time=p50,
            p95_response_time=p95,
            p99_response_time=p99,
            requests_per_second=num_requests / total_time if total_time > 0 else 0,
            error_rate=failed / num_requests if num_requests > 0 else 0,
        )

        self.logger.info(f"测试完成: {result.to_dict()}")

        return result

    def _execute_request(self, func: Callable) -> Dict[str, Any]:
        """执行单个请求。"""
        start = time.time()
        try:
            func()
            return {"success": True, "time": time.time() - start}
        except Exception as e:
            return {"success": False, "time": time.time() - start, "error": str(e)}

    async def run_async_test(
        self,
        name: str,
        func: Callable,
        num_requests: int = 100,
        concurrency: int = 10,
    ) -> PerformanceResult:
        """运行异步性能测试。"""
        self.logger.info(f"开始异步性能测试: {name}")

        response_times: List[float] = []
        successful = 0
        failed = 0

        start_time = time.time()

        # 创建信号量限制并发
        semaphore = asyncio.Semaphore(concurrency)

        async def execute_with_semaphore():
            nonlocal successful, failed
            async with semaphore:
                try:
                    result = await self._execute_async_request(func)
                    if result["success"]:
                        successful += 1
                        response_times.append(result["time"])
                    else:
                        failed += 1
                except Exception:
                    failed += 1

        # 并发执行
        tasks = [execute_with_semaphore() for _ in range(num_requests)]
        await asyncio.gather(*tasks)

        total_time = time.time() - start_time

        # 计算统计数据
        if response_times:
            sorted_times = sorted(response_times)
            avg_time = statistics.mean(sorted_times)
            min_time = min(sorted_times)
            max_time = max(sorted_times)
            p50 = sorted_times[int(len(sorted_times) * 0.5)]
            p95 = sorted_times[int(len(sorted_times) * 0.95)]
            p99 = sorted_times[int(len(sorted_times) * 0.99)]
        else:
            avg_time = min_time = max_time = p50 = p95 = p99 = 0

        return PerformanceResult(
            test_name=name,
            total_requests=num_requests,
            successful_requests=successful,
            failed_requests=failed,
            total_time=total_time,
            avg_response_time=avg_time,
            min_response_time=min_time,
            max_response_time=max_time,
            p50_response_time=p50,
            p95_response_time=p95,
            p99_response_time=p99,
            requests_per_second=num_requests / total_time if total_time > 0 else 0,
            error_rate=failed / num_requests if num_requests > 0 else 0,
        )

    async def _execute_async_request(self, func: Callable) -> Dict[str, Any]:
        """执行异步请求。"""
        start = time.time()
        try:
            if asyncio.iscoroutinefunction(func):
                await func()
            else:
                func()
            return {"success": True, "time": time.time() - start}
        except Exception as e:
            return {"success": False, "time": time.time() - start, "error": str(e)}


# 便捷函数
def run_performance_test(
    name: str,
    func: Callable,
    num_requests: int = 100,
    concurrency: int = 10,
) -> Dict[str, Any]:
    """运行性能测试。"""
    tester = PerformanceTester()
    result = tester.run_test(name, func, num_requests, concurrency)
    return result.to_dict()
