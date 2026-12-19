"""限流中间件。

提供API限流功能：
- 基于IP的限流
- 基于用户的限流
- 可配置的限流策略
"""

import os
import threading
import time
from collections import defaultdict
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware

from ..core import get_config, get_logger
from ..core.cluster_stats import (
    FLUSH_INTERVAL_SECONDS,
    STALE_SECONDS,
    SharedJsonFile,
    instance_id,
    live_instances,
    merge_counts,
    prune_instances,
    touch_instance,
)
from ..core.exceptions import ExceptionFactory

logger = get_logger(__name__)


class RateLimitStore:
    """限流存储。"""

    def __init__(self):
        """初始化限流存储。"""
        self._requests: Dict[str, list] = defaultdict(list)

    def _prune(self, key: str, window_seconds: int) -> None:
        """丢掉窗口之外的记录。"""
        window_start = time.time() - window_seconds
        self._requests[key] = [t for t in self._requests[key] if t > window_start]

    def _verdict(self, key: str, max_requests: int, window_seconds: int) -> Dict[str, int]:
        """按**当前**计数给出限流信息（不再改动计数）。"""
        now = time.time()
        current = len(self._requests[key])
        if current >= max_requests:
            oldest = self._requests[key][0]
            return {
                "limit": max_requests,
                "remaining": 0,
                "reset": int(oldest + window_seconds - now) + 1,
            }
        return {"limit": max_requests, "remaining": max_requests - current, "reset": window_seconds}

    def peek(self, key: str, max_requests: int, window_seconds: int) -> Tuple[bool, Dict[str, int]]:
        """只看当前计数，**不记账**。

        「记账」与「判断」分开，是为了让调用方能选择**记账的时机**：
        防爆破层只该数**失败的**尝试（见 ``_COUNT_FAILURES_ONLY``），
        而失败要等响应回来才知道。

        Args:
            key: 限流键
            max_requests: 窗口内最大请求数
            window_seconds: 时间窗口（秒）

        Returns:
            ``(是否还有额度, 限流信息)``
        """
        self._prune(key, window_seconds)
        info = self._verdict(key, max_requests, window_seconds)
        return info["remaining"] > 0, info

    def record(self, key: str, max_requests: int, window_seconds: int) -> Dict[str, int]:
        """记一次请求，返回记账之后的信息。"""
        self._prune(key, window_seconds)
        self._requests[key].append(time.time())
        return self._verdict(key, max_requests, window_seconds)

    def is_allowed(self, key: str, max_requests: int, window_seconds: int) -> Tuple[bool, Dict[str, int]]:
        """检查并**立即记账**。

        Args:
            key: 限流键（如IP地址）
            max_requests: 窗口内最大请求数
            window_seconds: 时间窗口（秒）

        Returns:
            (是否允许, 限流信息)
        """
        allowed, info = self.peek(key, max_requests, window_seconds)
        if not allowed:
            return False, info
        return True, self.record(key, max_requests, window_seconds)

    def cleanup(self, max_age: int = 3600) -> None:
        """清理过期记录。

        Args:
            max_age: 最大保留时间（秒）
        """
        now = time.time()
        keys_to_delete = []

        for key, requests in self._requests.items():
            # 清理过期记录
            self._requests[key] = [req_time for req_time in requests if req_time > now - max_age]

            # 如果为空，标记删除
            if not self._requests[key]:
                keys_to_delete.append(key)

        for key in keys_to_delete:
            del self._requests[key]


class RateLimitMetrics:
    """限流流量的计数（内存即时读数 + 跨副本共享增量）。

    第 129 轮：企业页的「限流请求 / 放行 / 拒绝」原先读的是
    ``app/enterprise/rate_limiter.py`` —— 那份实现全仓**没有任何调用方**，
    于是页面上永远是 0，而真正在挡请求的是本文件里的中间件。
    两套同名实现只留这一套（生产链路上的这套），统计也由它自己记。

    第 137 轮：计数不再只住在进程内存。``record_*`` 只改内存并累加**增量**，
    后台线程每 :data:`FLUSH_INTERVAL_SECONDS` 秒把增量合并进共享文件
    ``data/cluster-stats/rate-limit.json``（``AF_CLUSTER_STATS_DIR`` 可指到共享盘）；
    :meth:`snapshot_cluster` 读出全站合计与当前报数的副本数。

    * ``snapshot()`` 仍是**本进程**口径，给健康检查/单测用；
    * ``snapshot_cluster()`` 是面板口径，累计值不随副本退出而变小，
      副本心跳 30 秒没更新就不算在 ``replicas_seen`` 里，但它记过的账仍留在合计中。
    """

    def __init__(
        self,
        directory: Optional[object] = None,
        instance: Optional[str] = None,
        flush_interval: float = FLUSH_INTERVAL_SECONDS,
    ) -> None:
        self._shared = SharedJsonFile("rate-limit", directory)
        self._instance = instance
        self._flush_interval = flush_interval
        self._state_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._dirty = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._pending = self._empty_pending()
        self.reset()

    @staticmethod
    def _empty_totals() -> Dict[str, int]:
        return {
            "total_requests": 0,
            "allowed_requests": 0,
            "rejected_requests": 0,
            "exempt_requests": 0,
        }

    @classmethod
    def _empty_scopes(cls) -> Dict[str, Dict[str, int]]:
        return {}

    @classmethod
    def _empty_pending(cls) -> Dict[str, object]:
        return {"totals": cls._empty_totals(), "by_scope": cls._empty_scopes()}

    def reset(self, shared: bool = False) -> None:
        """清零本进程计数。``shared=True`` 时连共享文件一起清（**测试专用**）。"""
        self.total_requests = 0
        self.allowed_requests = 0
        self.rejected_requests = 0
        self.exempt_requests = 0
        self.by_scope: Dict[str, Dict[str, int]] = {}
        with self._state_lock:
            self._pending = self._empty_pending()
            self._dirty.clear()
        if shared:
            self._shared.update(self._clear_shared)

    @classmethod
    def _clear_shared(cls, data: Dict[str, object]) -> None:
        data.clear()
        data["totals"] = cls._empty_totals()
        data["by_scope"] = {}
        data["instances"] = {}

    def _scope_row(self, scope: str) -> Dict[str, int]:
        row = self.by_scope.get(scope)
        if row is None:
            row = {"total_requests": 0, "allowed_requests": 0, "rejected_requests": 0}
            self.by_scope[scope] = row
        return row

    def _bump(
        self,
        fields: Tuple[str, ...],
        scope: Optional[str] = None,
        scope_field: Optional[str] = None,
    ) -> None:
        """本进程计数与待落盘增量一起加一。"""
        with self._state_lock:
            for field in fields:
                setattr(self, field, getattr(self, field) + 1)
                self._pending["totals"][field] += 1  # type: ignore[index]
            if scope is not None:
                row = self._scope_row(scope)
                row["total_requests"] += 1
                prow = self._pending["by_scope"].setdefault(  # type: ignore[union-attr]
                    scope, {"total_requests": 0, "allowed_requests": 0, "rejected_requests": 0}
                )
                prow["total_requests"] += 1
                if scope_field is not None:
                    row[scope_field] += 1
                    prow[scope_field] += 1
            self._dirty.set()
        self._ensure_flusher()

    def record_exempt(self) -> None:
        """页面与探针：没有过限流，单独计数，不算「放行」。"""
        self._bump(("exempt_requests",))

    def record_allowed(self, scope: str) -> None:
        """配额内放行。"""
        self._bump(("total_requests", "allowed_requests"), scope, "allowed_requests")

    def record_rejected(self, scope: str) -> None:
        """配额耗尽被拒。"""
        self._bump(("total_requests", "rejected_requests"), scope, "rejected_requests")

    def snapshot(self) -> Dict[str, object]:
        """拷贝一份**本进程**快照（调用方改它不会动到计数）。"""
        with self._state_lock:
            return {
                "total_requests": self.total_requests,
                "allowed_requests": self.allowed_requests,
                "rejected_requests": self.rejected_requests,
                "exempt_requests": self.exempt_requests,
                "by_scope": {name: dict(row) for name, row in sorted(self.by_scope.items())},
                "shared": False,
                "scope": "process",
                "source": "app/middleware/rate_limit.py",
            }

    def _instance_name(self) -> str:
        return self._instance or instance_id()

    def _heartbeat(self) -> None:
        """登记本实例心跳（读数方自己也算一个正在报数的副本）。"""
        instance = self._instance_name()

        def mutate(data: Dict[str, object]) -> None:
            touch_instance(data, instance)
            prune_instances(data)

        self._shared.update(mutate)

    @staticmethod
    def _merge_delta(data: Dict[str, object], delta: Dict[str, object], instance: str) -> None:
        """把一份增量并进共享文件（锁内调用）。"""
        totals = data.get("totals")
        if not isinstance(totals, dict):
            totals = {}
            data["totals"] = totals
        merge_counts(totals, delta["totals"])  # type: ignore[arg-type]
        by_scope = data.get("by_scope")
        if not isinstance(by_scope, dict):
            by_scope = {}
            data["by_scope"] = by_scope
        for scope, row in delta["by_scope"].items():  # type: ignore[union-attr]
            merge_counts(
                by_scope.setdefault(
                    scope, {"total_requests": 0, "allowed_requests": 0, "rejected_requests": 0}
                ),
                row,
            )
        touch_instance(data, instance)
        prune_instances(data)

    def flush(self) -> bool:
        """把待落盘增量合并进共享文件；没有增量时不产生磁盘 I/O。"""
        if not self._dirty.is_set():
            return False
        with self._state_lock:
            delta = self._pending
            self._pending = self._empty_pending()
            self._dirty.clear()
        instance = self._instance_name()
        if self._shared.update(lambda data: self._merge_delta(data, delta, instance)) is None:
            # 写失败（含等锁超时）要把增量放回去：统计可以滞后，不能少记。
            with self._state_lock:
                merge_counts(self._pending["totals"], delta["totals"])  # type: ignore[arg-type]
                for scope, row in delta["by_scope"].items():  # type: ignore[union-attr]
                    merge_counts(
                        self._pending["by_scope"].setdefault(  # type: ignore[union-attr]
                            scope, {"total_requests": 0, "allowed_requests": 0, "rejected_requests": 0}
                        ),
                        row,
                    )
                self._dirty.set()
            return False
        return True

    def _flush_loop(self) -> None:
        while not self._stop.wait(self._flush_interval):
            self.flush()

    def _ensure_flusher(self) -> None:
        """后台落盘线程懒启动：没流过量的进程不占线程。"""
        if self._thread is not None and self._thread.is_alive():
            return
        with self._start_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._flush_loop, name="rate-limit-stats-flusher", daemon=True
            )
            self._thread.start()

    def snapshot_cluster(self) -> Dict[str, object]:
        """**全站**限流计数：共享文件累计值 + 本进程尚未落盘的增量。"""
        if not self.flush():
            # 没有增量可写（或写失败）时也登记一次心跳：正在回答面板的副本
            # 自己就是一个活着的副本，否则空闲实例会从 replicas_seen 里消失。
            self._heartbeat()
        data = self._shared.read()
        with self._state_lock:
            pending = {
                "totals": dict(self._pending["totals"]),  # type: ignore[arg-type]
                "by_scope": {
                    scope: dict(row) for scope, row in self._pending["by_scope"].items()  # type: ignore[union-attr]
                },
            }
        totals = self._empty_totals()
        if isinstance(data.get("totals"), dict):
            merge_counts(totals, data["totals"])
        merge_counts(totals, pending["totals"])

        by_scope: Dict[str, Dict[str, int]] = {}
        if isinstance(data.get("by_scope"), dict):
            for scope, row in data["by_scope"].items():
                if isinstance(row, dict):
                    merge_counts(
                        by_scope.setdefault(
                            scope, {"total_requests": 0, "allowed_requests": 0, "rejected_requests": 0}
                        ),
                        row,
                    )
        for scope, row in pending["by_scope"].items():
            merge_counts(
                by_scope.setdefault(
                    scope, {"total_requests": 0, "allowed_requests": 0, "rejected_requests": 0}
                ),
                row,
            )

        live = live_instances(data)
        return {
            **totals,
            "by_scope": dict(sorted(by_scope.items())),
            "instances": [{"instance": key, **row} for key, row in sorted(live.items())],
            "replicas_seen": len(live),
            "shared": True,
            "scope": "cluster",
            "stale_after_seconds": STALE_SECONDS,
            "source": "app/middleware/rate_limit.py",
        }


#: 全进程一份。中间件写、企业管理接口读。
rate_limit_metrics = RateLimitMetrics()


# 不参与限流的路径：页面与基础探针。
# 限流这些路径没有任何防滥用价值，却会让界面直接打不开、让探针误报。
_DEFAULT_EXEMPT_PATHS = (
    "/",
    "/runtime",
    "/health",
    "/ready",
    "/metrics",
    "/favicon.ico",
    "/docs",
    "/redoc",
    "/openapi.json",
)
_DEFAULT_EXEMPT_PREFIXES = ("/static/", "/assets/")

# 只有**校验口令**的接口才吃「防爆破」配额。
#
# 早先这里是 ``path.startswith("/api/auth/")`` —— 于是 ``/api/auth/status``、
# ``/api/auth/me``、``/api/auth/refresh`` 这些「每次打开页面都会调一次」的
# 令牌操作，和登录共用同一个 5 次 / 60 秒的桶。它们会先把额度耗光，
# 用户刷新几次页面之后就**登不进去**了。
#
# 第 23 轮实测：一轮正常的前端验收脚本（注册 1 次 + 登录 2 次 + 三次开页面
# 各带一次状态查询 / 令牌校验）刚好第 6 次撞上 429，界面提示
# 「请求过于频繁，请稍后重试」——用户看到的是「登录坏了」。
#
# 判据不是「路径在不在 /api/auth/ 下」，而是「这个接口会不会拿用户输入的口令
# 去比对」。只有它会。用**白名单**而不是前缀：以后新增的
# ``/api/auth/xxx`` 会默认落到普通 api 层，而不是悄悄吃掉登录配额。
_CREDENTIAL_PATHS = frozenset({"/api/auth/login", "/api/auth/register"})

# 防爆破层的**计数时机**：这几个接口「失败的尝试」才消耗配额。
#
# 第 25 轮实测：同一个出口 IP 在 60 秒内做第 6 次登录就被 429 拒掉。
# 企业内网整栋楼共用一个出口 IP，于是「第 6 个上班的人登不进来」——
# 而防爆破层要防的是「猜口令」，**成功登录不是攻击行为**。
# 原来「请求进来就计数」，把正常使用和暴力破解算成了一回事。
#
# 注册不在这一组：它没有「失败尝试」的概念（用户名重复算失败，但
# 「又建了一个账号」本身就该有上限），保持「请求即计数」。
_COUNT_FAILURES_ONLY = frozenset({"/api/auth/login"})


def replica_count(config: dict) -> int:
    """这份配额由几个进程分摊（环境变量 ``AF_RATE_LIMIT_REPLICAS`` > ``rate_limit.replicas`` > 1）。

    **为什么需要它**（第 124 轮实测）：限流计数器住在进程内存里，
    副本之间互相看不见。单副本打 610 次 ``/api/auth/status`` 得到
    **600 放行 / 10 个 429**；同样 610 次拆给两个副本（各 305 次）得到
    **0 个 429** —— 配额被副本数**成倍放大**，防爆破层同样从 5 次变成 5N 次。

    没有共享存储（Redis 之类）时，唯一诚实的做法是把全站额度按副本数摊薄，
    并把它当作**近似**：负载均衡不均时某个副本会提前限流，
    合计放行量也不会精确等于配置值。

    环境变量排在配置**之前**：容器里扩缩副本数改的是编排环境变量，
    不会回去改镜像里的 ``config.yaml``。写反过的代价实测过（第 124 轮）：
    ``config.yaml`` 里带着默认的 ``replicas: 1``，
    于是 ``AF_RATE_LIMIT_REPLICAS=2`` 永远读不到，双副本复测仍是 **0 个 429**。
    """
    raw = os.environ.get("AF_RATE_LIMIT_REPLICAS")
    if raw is None or not str(raw).strip():
        raw = config.get("replicas")
    if raw is None:
        return 1
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        logger.warning("副本数不是整数（%r），按单副本处理", raw)
        return 1


def _share(limit: int, replicas: int) -> int:
    """把全站额度摊到单个副本上（向上取整）。

    取**上界**而不是下界：``auth`` 层只有 5 次/60 秒，两个副本各摊 2 次
    会让正常用户输错两次口令就被挡；摊 3 次的代价是总额度 6 次，
    对防爆破来说仍在同一量级。
    「摊完至少留 1 次」由上取整本身保证：``limit >= 1`` 时
    ``ceil(limit / replicas) >= 1``（第 124 轮门 B 实测：当时多写的
    ``max(1, ...)`` 是**永远走不到**的兜底，那条变异因此抓不住 ——
    死兜底会被将来当负担删掉，把契约写进测试比写进这行更稳）。
    显式写 0（或写坏成负数）表示「封死」，原样保留、不摊成 1。
    """
    if limit <= 0:
        return 0
    if replicas <= 1:
        return int(limit)
    return -(-int(limit) // int(replicas))


class RateLimitMiddleware(BaseHTTPMiddleware):
    """限流中间件。

    配额按「越具体越优先」分层解析：

    1. ``path_limits`` 精确路径覆盖（优先级最高）
    2. ``/api/auth/login``、``/api/auth/register`` → ``auth`` 层
       （防爆破，必须严格。**只有校验口令的接口在这一层**——
       状态查询、令牌校验都是每次开页面都会调的，混进来会把登录额度耗光；
       且两个接口**各占一个桶**（键为 ``auth:<path>|ip:x``），
       因为一个只数失败、另一个每请求都数，共用会把额度互相耗光）
    3. ``/chat/stream``、``/api/chat/stream`` → ``stream`` 层（长连接、高开销）
    4. ``/api/**`` → ``api`` 层
    5. 其余 → ``global`` 层

    每层支持 ``{max_requests, window_seconds}``，同时兼容 ``{limit, window}``。
    旧的扁平写法 ``default_limit`` / ``default_window`` 仍被接受，作为
    ``global`` / ``api`` 的默认值，避免破坏既有部署。

    **为什么默认值从 100 提到 600**：限流键是「用户或 IP」，而企业内网
    往往整栋楼共用一个出口 IP。100 次 / 60 秒对**单个用户**都偏紧——
    实测一次 33 个页面的完整浏览就产生 247 次请求，其中 57 次被 429 拒绝
    （占 23%），表现为页面大片「加载失败」。
    """

    def __init__(self, app, config: dict = None):
        """初始化限流中间件。

        Args:
            app: FastAPI应用
            config: 限流配置
        """
        super().__init__(app)

        config = config or get_config("rate_limit", {}) or {}

        self.enabled = config.get("enabled", True)

        base_limit = int(config.get("default_limit", 600))
        base_window = int(config.get("default_window", 60))

        #: 副本数。配额是**全站**的，按副本数分摊，不是每个副本各发一份。
        self.replicas = replica_count(config)

        self.tiers = {
            "global": self._tier(config, "global", base_limit, base_window, self.replicas),
            "api": self._tier(config, "api", base_limit, base_window, self.replicas),
            "auth": self._tier(config, "auth", 5, 60, self.replicas),
            "stream": self._tier(config, "stream", 20, 60, self.replicas),
        }

        # 精确路径覆盖（优先级最高）
        self.path_limits = config.get("path_limits", {}) or {}

        self.exempt_paths = frozenset(config.get("exempt_paths", _DEFAULT_EXEMPT_PATHS))
        self.exempt_prefixes = tuple(config.get("exempt_prefixes", _DEFAULT_EXEMPT_PREFIXES))

        self.store = RateLimitStore()

    @staticmethod
    def _tier(config: dict, name: str, default_limit: int, default_window: int, replicas: int = 1) -> dict:
        """读取一层配额，兼容 ``{max_requests,window_seconds}`` 与 ``{limit,window}``。

        额度按副本数**分摊**（向上取整）：见 :func:`_replica_count` 的实测说明。
        """
        block = config.get(name)
        if not isinstance(block, dict):
            return {"limit": _share(default_limit, replicas), "window": default_window}
        limit = block.get("max_requests", block.get("limit", default_limit))
        window = block.get("window_seconds", block.get("window", default_window))
        return {"limit": _share(int(limit), replicas), "window": int(window)}

    def _is_exempt(self, path: str) -> bool:
        """页面与基础探针不参与限流。"""
        return path in self.exempt_paths or path.startswith(self.exempt_prefixes)

    def _resolve_limit(self, path: str) -> Tuple[str, dict]:
        """按「越具体越优先」解析该路径适用的配额。

        返回 ``(作用域名, 配额)``。**作用域名会参与限流键**——
        否则不同层的计数会混在一起：``RateLimitStore`` 只按 key 计数，
        若各层共用 ``ip:x``，那么「登录接口 5 次/60 秒」会被其它请求先耗光，
        用户刚打开页面再登录就会被 429 拒掉。
        作用域要细到「计数单位相同」为止：登录与注册同层但不同桶（见下）。
        """
        override = self.path_limits.get(path)
        if isinstance(override, dict):
            limit = override.get("limit", override.get("max_requests", self.tiers["global"]["limit"]))
            window = override.get("window", override.get("window_seconds", self.tiers["global"]["window"]))
            # 口径统一：配置里写的额度是**全站**额度，精确路径覆盖也一样按副本分摊。
            return f"path:{path}", {"limit": _share(int(limit), self.replicas), "window": int(window)}
        if path in _CREDENTIAL_PATHS:
            # 作用域带上**路径**，不是只带层名。
            #
            # 第 25 轮实测：`login` 与 `register` 都落在 `auth` 层，键是
            # `auth|ip:x` —— 两者共用一个桶。而它们的**计数单位不同**
            # （login 只数失败、register 每请求都数），于是
            # 「一分钟内注册了 5 个账号」会把登录额度一起耗光：
            # 新同事注册完，回到登录页却被告知「请求过于频繁」。
            #
            # 判据：**计数单位不同的两个接口，不能共用一个计数器。**
            return f"auth:{path}", self.tiers["auth"]
        if path.startswith(("/chat/stream", "/api/chat/stream")):
            return "stream", self.tiers["stream"]
        if path.startswith("/api/"):
            return "api", self.tiers["api"]
        return "global", self.tiers["global"]

    async def dispatch(self, request: Request, call_next):
        """处理请求。"""
        if not self.enabled:
            return await call_next(request)

        path = request.url.path
        if self._is_exempt(path):
            rate_limit_metrics.record_exempt()
            return await call_next(request)

        # 获取限流配置（作用域 + 配额）
        scope, limit_config = self._resolve_limit(path)

        # 获取限流键：作用域 + 用户/IP，保证各层计数互不干扰
        key = f"{scope}|{self._get_rate_limit_key(request)}"

        # 「只数失败」的接口（防爆破层）先**只看不记账**：
        # 这一次到底算不算攻击行为，要等响应回来才知道。
        failures_only = path in _COUNT_FAILURES_ONLY

        # 检查是否允许
        if failures_only:
            allowed, info = self.store.peek(
                key=key,
                max_requests=limit_config["limit"],
                window_seconds=limit_config["window"],
            )
        else:
            allowed, info = self.store.is_allowed(
                key=key,
                max_requests=limit_config["limit"],
                window_seconds=limit_config["window"],
            )

        if not allowed:
            rate_limit_metrics.record_rejected(scope)
            logger.warning(
                "限流触发: %s, path=%s, 配额=%s/%ss",
                key,
                path,
                limit_config["limit"],
                limit_config["window"],
            )
            # 说明：在 BaseHTTPMiddleware 中 raise HTTPException 不会被全局异常处理器捕获，
            # 会变成 500。这里用工厂造同一个响应体，再带上限流头。
            return ExceptionFactory.rate_limited().to_response(
                headers={
                    "X-RateLimit-Limit": str(info["limit"]),
                    "X-RateLimit-Remaining": str(info["remaining"]),
                    "X-RateLimit-Reset": str(info["reset"]),
                    "Retry-After": str(info["reset"]),
                },
            )

        # 处理请求
        rate_limit_metrics.record_allowed(scope)
        response = await call_next(request)

        # 防爆破层：**响应回来之后**才记账，而且只记失败的尝试。
        # 成功登录不消耗配额——否则企业内网共用出口 IP 时，
        # 「第 6 个上班的人」会被当成攻击者挡在门外。
        if failures_only and response.status_code >= 400:
            info = self.store.record(
                key=key,
                max_requests=limit_config["limit"],
                window_seconds=limit_config["window"],
            )

        # 添加限流响应头
        response.headers["X-RateLimit-Limit"] = str(info["limit"])
        response.headers["X-RateLimit-Remaining"] = str(info["remaining"])
        response.headers["X-RateLimit-Reset"] = str(info["reset"])

        return response

    @staticmethod
    def _get_rate_limit_key(request: Request) -> str:
        """获取限流键：认证用户按用户 ID，匿名请求按 IP。

        早先这里取的是 Token 前 13 个字符。JWT 的头部（``{"alg":"HS256"...}``）
        对所有用户都相同，于是全站登录用户共用一个桶：一个人的流式请求
        就能把其他人的额度耗光。鉴权中间件在本中间件之前执行，已把可信的
        用户身份放进 ``request.state.user``，直接用它即可。
        """
        user = getattr(request.state, "user", None)
        if isinstance(user, dict):
            identity = user.get("user_id") or user.get("username")
            if identity is not None:
                return f"user:{identity}"

        # 匿名请求（含鉴权关闭时）按 IP 计数
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            ip = forwarded.split(",")[0].strip()
        else:
            ip = request.client.host if request.client else "unknown"

        return f"ip:{ip}"


def register_rate_limit(app, config: dict = None) -> None:
    """注册限流中间件。

    Args:
        app: FastAPI应用
        config: 限流配置
    """
    app.add_middleware(RateLimitMiddleware, config=config)
    logger.info("限流中间件已注册")
