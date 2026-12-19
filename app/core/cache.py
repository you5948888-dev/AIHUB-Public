"""缓存模块。

提供统一的缓存接口：
- 内存缓存（默认）
- Redis缓存（可选）
"""

import json
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

from ..monitoring.prometheus import track_cache_hit, track_cache_miss
from .config import get_config
from .logger import get_logger

logger = get_logger(__name__)


class BaseCache(ABC):
    """缓存基类。"""

    #: 后端是否跨副本共享（第 127 轮 W70）。内存缓存是每进程一份，多副本时
    #: 副本 A 的失效清不到副本 B —— 需要靠共享版本号兜底；Redis 本身共享，
    #: 失效天然对所有副本生效，不必再查版本号。
    shared: bool = False

    @abstractmethod
    def get(self, key: str) -> Optional[Any]:
        """获取缓存。"""
        pass

    @abstractmethod
    def set(self, key: str, value: Any, ttl: int = 300) -> None:
        """设置缓存。"""
        pass

    @abstractmethod
    def delete(self, key: str) -> None:
        """删除缓存。"""
        pass

    @abstractmethod
    def clear(self) -> None:
        """清空缓存。"""
        pass

    @abstractmethod
    def exists(self, key: str) -> bool:
        """检查缓存是否存在。"""
        pass


class MemoryCache(BaseCache):
    """内存缓存。"""

    def __init__(self, max_size: int = 1000):
        """初始化内存缓存。

        Args:
            max_size: 最大缓存数量
        """
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._max_size = max_size
        self.logger = get_logger("cache.memory")

    def get(self, key: str) -> Optional[Any]:
        """获取缓存。"""
        if key not in self._cache:
            track_cache_miss("memory")
            return None

        item = self._cache[key]

        # 检查是否过期
        if item["expires_at"] and time.time() > item["expires_at"]:
            del self._cache[key]
            track_cache_miss("memory")
            return None

        track_cache_hit("memory")
        return item["value"]

    def set(self, key: str, value: Any, ttl: int = 300) -> None:
        """设置缓存。"""
        # 如果缓存已满，删除最旧的
        if len(self._cache) >= self._max_size:
            self._evict()

        expires_at = time.time() + ttl if ttl > 0 else None

        self._cache[key] = {
            "value": value,
            "expires_at": expires_at,
            "created_at": time.time(),
        }

    def delete(self, key: str) -> None:
        """删除缓存。"""
        if key in self._cache:
            del self._cache[key]

    def clear(self) -> None:
        """清空缓存。"""
        self._cache.clear()

    def exists(self, key: str) -> bool:
        """检查缓存是否存在。"""
        return self.get(key) is not None

    def _evict(self) -> None:
        """驱逐最旧的缓存。"""
        if not self._cache:
            return

        # 找到最旧的key
        oldest_key = min(self._cache.keys(), key=lambda k: self._cache[k]["created_at"])
        del self._cache[oldest_key]

    def get_stats(self) -> Dict[str, Any]:
        """获取缓存统计。"""
        return {
            "type": "memory",
            "size": len(self._cache),
            "max_size": self._max_size,
        }


class RedisCache(BaseCache):
    """Redis缓存。"""

    #: Redis 是独立进程，所有副本共用一份数据，失效对全体生效。
    shared: bool = True

    def __init__(self, redis_url: str = "redis://localhost:6379/0"):
        """初始化Redis缓存。

        Args:
            redis_url: Redis连接URL
        """
        self.logger = get_logger("cache.redis")
        try:
            import redis

            self._redis = redis.from_url(redis_url, decode_responses=True)
            self._redis.ping()
            self.logger.info(f"Redis缓存初始化成功: {redis_url}")
        except ImportError:
            raise ImportError("请安装redis: pip install redis")
        except Exception as e:
            raise ConnectionError(f"Redis连接失败: {e}")

    def get(self, key: str) -> Optional[Any]:
        """获取缓存。"""
        try:
            value = self._redis.get(key)
            if value is None:
                track_cache_miss("redis")
                return None
            parsed = json.loads(value)
            track_cache_hit("redis")
            return parsed
        except Exception as e:
            self.logger.error(f"Redis获取失败: {e}")
            return None

    def set(self, key: str, value: Any, ttl: int = 300) -> None:
        """设置缓存。"""
        try:
            serialized = json.dumps(value, ensure_ascii=False)
            if ttl > 0:
                self._redis.setex(key, ttl, serialized)
            else:
                self._redis.set(key, serialized)
        except Exception as e:
            self.logger.error(f"Redis设置失败: {e}")

    def delete(self, key: str) -> None:
        """删除缓存。"""
        try:
            self._redis.delete(key)
        except Exception as e:
            self.logger.error(f"Redis删除失败: {e}")

    def clear(self) -> None:
        """清空缓存。"""
        try:
            self._redis.flushdb()
        except Exception as e:
            self.logger.error(f"Redis清空失败: {e}")

    def exists(self, key: str) -> bool:
        """检查缓存是否存在。"""
        try:
            return self._redis.exists(key) > 0
        except Exception as e:
            self.logger.error(f"Redis检查失败: {e}")
            return False

    def get_stats(self) -> Dict[str, Any]:
        """获取缓存统计。"""
        try:
            info = self._redis.info()
            return {
                "type": "redis",
                "keys": self._redis.dbsize(),
                "memory_used": info.get("used_memory_human", "N/A"),
                "connected_clients": info.get("connected_clients", 0),
            }
        except Exception as e:
            return {"type": "redis", "error": str(e)}


class CacheFactory:
    """缓存工厂。"""

    _instance: Optional[BaseCache] = None

    @classmethod
    def get_cache(cls) -> BaseCache:
        """获取缓存实例。"""
        if cls._instance is None:
            cls._instance = cls._create_cache()
        return cls._instance

    @classmethod
    def _create_cache(cls) -> BaseCache:
        """创建缓存实例。"""
        config = get_config("cache", {})

        # 检查是否使用Redis
        redis_url = config.get("redis_url")
        if redis_url:
            try:
                return RedisCache(redis_url)
            except Exception as e:
                logger.warning(f"Redis连接失败，降级到内存缓存: {e}")

        # 使用内存缓存
        max_size = config.get("max_size", 1000)
        return MemoryCache(max_size)

    @classmethod
    def reset(cls) -> None:
        """重置缓存实例。"""
        cls._instance = None


# 便捷函数
def get_cache() -> BaseCache:
    """获取缓存实例。"""
    return CacheFactory.get_cache()
