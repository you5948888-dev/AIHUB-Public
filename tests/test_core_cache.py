"""app/core/cache.py 的定点测试（第 111 轮，H7 变异存活裁决后的补测）。

生成式变异在 `app/core/cache.py` 上 20/20 存活，原因是默认选择器指向了
`cache_advanced`：`MemoryCache` / `RedisCache` / `CacheFactory`
没有任何直接测试。这里按「分支可观测」补：过期、驱逐、ttl=0、序列化、
工厂降级，全部断言真实结果而不是只调用。**第 131 轮删掉 `cached` 装饰器**
（只有本文件的用例在用，生产缓存点各自手写 get/set）。
"""

import json
import time
import types
from unittest.mock import Mock

import pytest

import app.core.cache as cache_module
from app.core.cache import CacheFactory, MemoryCache, RedisCache, get_cache


class TestMemoryCache:
    def test_missing_key_returns_none(self):
        cache = MemoryCache()
        assert cache.get("nope") is None

    def test_set_then_get_returns_value(self):
        cache = MemoryCache()
        cache.set("k", {"v": 1})
        assert cache.get("k") == {"v": 1}

    def test_expired_entry_is_removed_on_read(self, monkeypatch):
        cache = MemoryCache()
        cache.set("k", "v", ttl=10)
        later = cache._cache["k"]["expires_at"] + 1
        monkeypatch.setattr(cache_module.time, "time", lambda: later)
        assert cache.get("k") is None
        assert "k" not in cache._cache

    def test_ttl_zero_never_expires(self, monkeypatch):
        cache = MemoryCache()
        cache.set("k", "v", ttl=0)
        assert cache._cache["k"]["expires_at"] is None
        monkeypatch.setattr(cache_module.time, "time", lambda: time.time() + 10**6)
        assert cache.get("k") == "v"

    def test_ttl_one_sets_a_real_expiry(self, monkeypatch):
        cache = MemoryCache()
        cache.set("k", "v", ttl=1)
        real_now = time.time
        monkeypatch.setattr(cache_module.time, "time", lambda: real_now() + 2)
        assert cache.get("k") is None

    def test_max_size_evicts_oldest(self):
        cache = MemoryCache(max_size=2)
        cache.set("old", 1)
        cache.set("new", 2)
        cache.set("newest", 3)
        assert cache.get("old") is None
        assert cache.get("new") == 2
        assert cache.get("newest") == 3
        assert cache.get_stats()["size"] == 2

    def test_evict_on_empty_cache_is_noop(self):
        cache = MemoryCache(max_size=1)
        cache._evict()
        assert cache.get_stats()["size"] == 0

    def test_delete_existing_and_missing(self):
        cache = MemoryCache()
        cache.set("k", "v")
        cache.delete("k")
        assert cache.get("k") is None
        cache.delete("missing")
        assert cache.get_stats()["size"] == 0

    def test_exists_reflects_presence(self):
        cache = MemoryCache()
        cache.set("k", 0)
        assert cache.exists("k") is True
        cache.delete("k")
        assert cache.exists("k") is False

    def test_exists_is_false_for_expired(self):
        cache = MemoryCache()
        cache.set("k", "v", ttl=1)
        cache._cache["k"]["expires_at"] = time.time() - 1
        assert cache.exists("k") is False

    def test_clear_empties_cache(self):
        cache = MemoryCache(max_size=5)
        cache.set("a", 1)
        cache.set("b", 2)
        cache.clear()
        assert cache.get_stats() == {"type": "memory", "size": 0, "max_size": 5}


class _FakeRedis:
    def __init__(self, store=None, fail=False, info=None):
        self.store = dict(store or {})
        self.fail = fail
        self.calls = []
        self.info_data = info or {}

    def get(self, key):
        if self.fail:
            raise RuntimeError("boom")
        return self.store.get(key)

    def ping(self):
        return True

    def setex(self, key, ttl, value):
        self.calls.append(("setex", key, ttl, value))
        self.store[key] = value

    def set(self, key, value):
        self.calls.append(("set", key, value))
        self.store[key] = value

    def delete(self, key):
        if self.fail:
            raise RuntimeError("boom")
        self.calls.append(("delete", key))
        self.store.pop(key, None)

    def flushdb(self):
        if self.fail:
            raise RuntimeError("boom")
        self.calls.append(("flushdb",))
        self.store.clear()

    def exists(self, key):
        if self.fail:
            raise RuntimeError("boom")
        return 1 if key in self.store else 0

    def info(self):
        if self.fail:
            raise RuntimeError("boom")
        return self.info_data

    def dbsize(self):
        if self.fail:
            raise RuntimeError("boom")
        return len(self.store)


def _make_redis(monkeypatch, fake):
    module = types.SimpleNamespace(from_url=Mock(return_value=fake))
    monkeypatch.setitem(__import__("sys").modules, "redis", module)
    return module


class TestRedisCache:
    def test_init_pings_and_decodes(self, monkeypatch):
        fake = _FakeRedis()
        module = _make_redis(monkeypatch, fake)
        fake.ping = Mock()
        cache = RedisCache("redis://example/1")
        module.from_url.assert_called_once_with("redis://example/1", decode_responses=True)
        fake.ping.assert_called_once_with()
        assert cache.logger is not None

    def test_init_wraps_connection_error(self, monkeypatch):
        module = types.SimpleNamespace(from_url=Mock(side_effect=RuntimeError("down")))
        monkeypatch.setitem(__import__("sys").modules, "redis", module)
        with pytest.raises(ConnectionError, match="Redis连接失败: down"):
            RedisCache()

    def test_get_deserializes_json(self, monkeypatch):
        fake = _FakeRedis({"k": json.dumps({"v": 1})})
        _make_redis(monkeypatch, fake)
        assert RedisCache().get("k") == {"v": 1}

    def test_get_missing_and_failure_return_none(self, monkeypatch):
        _make_redis(monkeypatch, _FakeRedis())
        assert RedisCache().get("missing") is None
        _make_redis(monkeypatch, _FakeRedis(fail=True))
        assert RedisCache().get("k") is None

    def test_set_uses_setex_when_ttl_positive(self, monkeypatch):
        fake = _FakeRedis()
        _make_redis(monkeypatch, fake)
        RedisCache().set("k", "中文", ttl=30)
        assert fake.calls == [("setex", "k", 30, json.dumps("中文", ensure_ascii=False))]
        assert "中文" in fake.calls[0][3]

    def test_set_uses_plain_set_when_ttl_zero(self, monkeypatch):
        fake = _FakeRedis()
        _make_redis(monkeypatch, fake)
        RedisCache().set("a", 1, ttl=0)
        RedisCache().set("b", 2, ttl=1)
        assert [c[0] for c in fake.calls] == ["set", "setex"]

    def test_set_failure_is_swallowed(self, monkeypatch):
        fake = _FakeRedis(fail=True)
        _make_redis(monkeypatch, fake)
        fake.setex = Mock(side_effect=RuntimeError("boom"))
        RedisCache().set("k", 1, ttl=5)

    def test_delete_clear_exists(self, monkeypatch):
        fake = _FakeRedis({"k": "1"})
        _make_redis(monkeypatch, fake)
        cache = RedisCache()
        assert cache.exists("k") is True
        cache.delete("k")
        assert cache.exists("k") is False
        fake.store["x"] = "1"
        cache.clear()
        assert fake.store == {}

    def test_exists_and_mutations_swallow_failures(self, monkeypatch):
        _make_redis(monkeypatch, _FakeRedis(fail=True))
        cache = RedisCache()
        assert cache.exists("k") is False
        cache.delete("k")
        cache.clear()

    def test_get_stats_reads_info_and_dbsize(self, monkeypatch):
        fake = _FakeRedis({"a": "1", "b": "2"}, info={"used_memory_human": "1K", "connected_clients": 3})
        _make_redis(monkeypatch, fake)
        assert RedisCache().get_stats() == {
            "type": "redis",
            "keys": 2,
            "memory_used": "1K",
            "connected_clients": 3,
        }

    def test_get_stats_failure_returns_error(self, monkeypatch):
        _make_redis(monkeypatch, _FakeRedis(fail=True))
        stats = RedisCache().get_stats()
        assert stats["type"] == "redis"
        assert stats["error"] == "boom"


class TestCacheFactory:
    def setup_method(self):
        CacheFactory.reset()

    def teardown_method(self):
        CacheFactory.reset()

    def test_defaults_to_memory_with_config_size(self, monkeypatch):
        monkeypatch.setattr(cache_module, "get_config", lambda key, default=None: {"max_size": 7})
        cache = CacheFactory.get_cache()
        assert isinstance(cache, MemoryCache)
        assert cache.get_stats()["max_size"] == 7
        assert CacheFactory.get_cache() is cache

    def test_missing_config_uses_default_size(self, monkeypatch):
        monkeypatch.setattr(cache_module, "get_config", lambda key, default=None: default)
        cache = CacheFactory.get_cache()
        assert cache.get_stats()["max_size"] == 1000

    def test_redis_configured_is_used(self, monkeypatch):
        sentinel = object()
        monkeypatch.setattr(cache_module, "get_config", lambda key, default=None: {"redis_url": "redis://x"})
        monkeypatch.setattr(cache_module, "RedisCache", lambda url: sentinel)
        assert CacheFactory.get_cache() is sentinel

    def test_redis_failure_falls_back_to_memory(self, monkeypatch):
        monkeypatch.setattr(
            cache_module, "get_config", lambda key, default=None: {"redis_url": "redis://x", "max_size": 3}
        )
        monkeypatch.setattr(cache_module, "RedisCache", Mock(side_effect=ConnectionError("down")))
        cache = CacheFactory.get_cache()
        assert isinstance(cache, MemoryCache)
        assert cache.get_stats()["max_size"] == 3

    def test_reset_forces_new_instance(self, monkeypatch):
        monkeypatch.setattr(cache_module, "get_config", lambda key, default=None: {})
        first = get_cache()
        CacheFactory.reset()
        assert get_cache() is not first
