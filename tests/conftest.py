"""pytest 全局配置。

这里做两件「让测试确定、离线、且不掩盖缺陷」的事。

**一、限流放行**

新增模块后测试请求量显著上升，触发了限流中间件（默认 100 次 / 60 秒），
表现为接口返回 429 而非功能失败——这是测试环境问题，不是业务缺陷。

这里把限流的判定打桩为「始终放行」：测试只验证业务逻辑，
不被人为的流量阈值干扰；限流本身由专门的用例覆盖。

**注意**：这个「打桩放行」也曾把真实缺陷一起挡在外面——
单用户浏览 33 个页面就会触发 429（实测 23% 的请求被拒）。
需要验证限流本身的用例请声明 ``@pytest.mark.real_rate_limit``，
此时保留真实实现（见 ``tests/test_rate_limit.py``）。

**二、禁止意外的真实模型调用**

项目默认从 ``.env`` 解析出一个**真实的内网模型网关**。测试一旦真的去调它，
每次调用都要等网关超时（实测 **60 秒**才返回 504），于是：

- ``TestRunPagination`` 4 次真实运行 = **247 秒**，一条分页用例成了全套件最慢的一环；
- 整套从 2 分 20 秒涨到 6 分 46 秒，而这条「慢」很容易被当成环境抖动。

这里把「意外的真实调用」变成**立刻失败的明确错误**（含修复指引），
而不是静默等一分钟。需要真打外网的用例声明 ``@pytest.mark.real_model``。

与限流那次打桩的区别（那次打桩掩盖了真实缺陷）：
- 限流是**我们自己的**代码，打桩等于让被测对象消失；
- 模型网关是**外部依赖**，它可用与否本来就不该决定测试结果。
  真实模型链路由 ``tests/test_runtime.py``（注入脚本模型）覆盖，
  上游错误处理由 ``tests/test_upstream_errors.py``（MockTransport）覆盖。
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

# 测试默认**关掉鉴权**（第 143 轮）。
#
# 出厂默认在 `config.yaml:auth.enabled` 是 true（D54）——启动即有登录墙。
# 但测试client 不发 Token，若沿用出厂默认，27 份用 TestClient 的套件
# （`grep -rl TestClient tests --include=*.py` 28 份，去掉本文件）
# 会整体变成 401，失败信息还指向各接口内部，没人看得出根因。
# 所以测试侧显式声明自己的前提：**这里不验证身份**。
#
# 用 setdefault 而不是强制赋值：专门验证鉴权的用例自己设 true
# （如 tests/test_auth.py）时不会被这里压掉。
# 必须在**导入 app 之前**生效 —— ConfigFactory 惰性加载，第一次
# get_config() 时才读环境变量；conftest 比所有测试模块先导入。
os.environ.setdefault("AF_AUTH_ENABLED", "false")

# 图形验证码同理（第 144 轮）：出厂默认开启，而测试里的登录调用只发
# 用户名与口令。这里显式关掉，避免 20 多份套件集体收到 400「请输入验证码」，
# 再逐条去查「为什么登录失败」。专门验证验证码的用例自己打开
# （tests/test_login_captcha.py）。
#
# 这里也解释了「验证码默认开」为什么不影响测试：前提是**测试自己声明的**。
os.environ.setdefault("AF_CAPTCHA_ENABLED", "false")

# 允许访问的主机：本机回环 + TestClient 的虚拟主机
_LOCAL_HOSTS = {"", "127.0.0.1", "localhost", "::1", "testserver"}


@pytest.fixture(scope="session", autouse=True)
def _shared_state_files_are_isolated(tmp_path_factory):
    """第 134 轮：运行态共享文件默认落 ``data/``，测试不许写进仓库。

    * 检查点（``AF_CHECKPOINT_DIR``）—— 生产默认已改为文件存储；
    * 取消标记（``AF_RUNTIME_CANCEL_DIR``）—— 跨副本取消；
    * 运行租约（``AF_RUNTIME_LEASE_DIR``）—— 跨副本同一 run_id 互斥（第 136 轮）；
    * 批量生成状态（``AF_BATCH_STATE_FILE``）—— 跨副本互斥与进度；
    * 短期记忆（``AF_MEMORY_DIR``）—— 跨副本对话上下文；
    * 集群统计（``AF_CLUSTER_STATS_DIR``）—— 限流/熔断读数的跨副本合计（第 137 轮）；
    * 验证码（``AF_CAPTCHA_DIR``）—— 一次性验证码的落盘目录（第 144 轮）。

    它们都支持环境变量覆盖；这里统一指到本会话的临时目录，
    既避免污染工作区，也避免上一个用例的残留状态影响下一个用例。
    """
    base = tmp_path_factory.mktemp("af_shared_state")
    keys = {
        "AF_CHECKPOINT_DIR": base / "checkpoints",
        "AF_RUNTIME_CANCEL_DIR": base / "run-cancels",
        "AF_RUNTIME_LEASE_DIR": base / "run-leases",
        "AF_BATCH_STATE_FILE": base / "batch-generate-state.json",
        "AF_MEMORY_DIR": base / "memory",
        "AF_CLUSTER_STATS_DIR": base / "cluster-stats",
        "AF_CAPTCHA_DIR": base / "captcha",
    }
    previous = {key: os.environ.get(key) for key in keys}
    os.environ.update({key: str(value) for key, value in keys.items()})
    yield
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _reset_stale_database() -> bool:
    """工厂已连着一个**与当前解析结果不同**的库时，把它关掉并返回 True。

    抽成函数（而不是写在 fixture 里）有两个理由：
    ① 守卫测试可以直接喂「一个指向别处的引擎」来验它真的会关；
    ② 判据必须是「不一致才关」，一致时**不许关** —— 同模块共享的库被关掉，
       后面的用例会在自己完全无辜的位置上报错。
    """
    try:
        from app.core.database import DatabaseFactory, resolve_database_url
    except Exception:  # noqa: BLE001 - 没装好依赖时不拦测试收集
        return False

    engine = DatabaseFactory._engine
    if not DatabaseFactory._initialized or engine is None:
        return False

    from sqlalchemy.engine import make_url

    try:
        current = make_url(str(engine.url))
        wanted = make_url(resolve_database_url())
    except Exception:  # noqa: BLE001 - 解析不出来的 URL 一律当作需要重置
        DatabaseFactory.close()
        return True

    if current == wanted:
        return False
    DatabaseFactory.close()
    return True


@pytest.fixture(autouse=True)
def _database_url_does_not_leak():
    """每个用例后清掉「与本用例应指向的库不一致」的数据库单例（第 114 轮 W24）。

    ``DatabaseFactory`` 是进程级单例，且 ``initialize()`` 有
    ``if cls._initialized: return`` 这道闸门 —— 先跑的用例把工厂指到
    自己的临时库之后，后面模块里新建的 app 调 ``initialize()`` 会**静默 no-op**，
    于是请求打到那个**已经被删掉的临时库**：账号查不到 → 401，
    而失败信息指向一段无辜的鉴权代码。

    实测（第 114 轮）：``pytest tests/test_agent_tools.py tests/test_permissions.py``
    4 条鉴权用例红，而两个文件各自单跑都绿 —— 全量跑之所以一直是绿的，
    靠的是**字母序的运气**（中间有模块恰好把工厂关掉过）。
    「测试是否通过取决于跑过谁」正是第 29 轮给缓存单例加清理的同一条病。

    判据只清**不一致**的那一个：同模块内共享一个库（module 级 fixture 建的）
    不受影响，跨模块的残留会被关掉，下一个用例的 lifespan 按当前 env 重新解析。
    """
    _reset_stale_database()
    yield
    _reset_stale_database()


@pytest.fixture(autouse=True)
def _fresh_cache():
    """每个用例开始前丢掉缓存单例。

    ``CacheFactory`` 是**进程级单例**，用例之间会串。第 29 轮给中间件加了
    账号状态缓存之后，串味有了具体症状：上一个用例把某个 user_id 缓存成
    「已停用 / 不存在」，下一个用例拿同一个 id 就会莫名 401，
    而失败信息指向的是一段完全无辜的代码。

    每个用例前重建一个空缓存，比在每个用例里手工清理可靠。
    """
    try:
        from app.core.cache import CacheFactory

        CacheFactory.reset()
    except Exception:  # noqa: BLE001
        pass
    yield


@pytest.fixture(autouse=True)
def _disable_rate_limit(request, monkeypatch):
    """让限流在测试期间始终放行（``real_rate_limit`` 标记的用例除外）。"""
    if request.node.get_closest_marker("real_rate_limit"):
        yield
        return
    try:
        from app.middleware import rate_limit

        monkeypatch.setattr(
            rate_limit.RateLimitStore,
            "is_allowed",
            lambda self, key, max_requests, window_seconds: (
                True,
                {"limit": max_requests, "remaining": max_requests, "reset": 0},
            ),
        )
    except Exception:  # noqa: BLE001
        # 限流模块不可用不应阻断测试
        pass
    yield


@pytest.fixture(autouse=True)
def _no_unexpected_model_calls(request, monkeypatch):
    """拦住指向外部主机的 httpx 异步请求（默认）。

    只拦 ``httpx.AsyncClient``：``TestClient`` 走的是同步 ``httpx.Client``，
    不受影响；本机回环地址也放行，免得误伤需要本地服务的用例。
    """
    if request.node.get_closest_marker("real_model"):
        yield
        return

    import httpx

    original_send = httpx.AsyncClient.send

    # 走这些传输的请求压根不出网（MockTransport 用假的 handler，
    # ASGI/WSGI 传输直接打到应用对象），不该被拦。
    offline = tuple(
        t for t in (getattr(httpx, "MockTransport", None), getattr(httpx, "ASGITransport", None)) if t is not None
    )

    # 参数名必须与 httpx 自己的签名一致（``request``）：httpx 的 stream()
    # 是以关键字形式调用的（``self.send(request=request, ...)``），
    # 换个名字就会 TypeError。
    async def guarded_send(self, request, **kwargs):  # noqa: ANN001
        if offline and isinstance(getattr(self, "_transport", None), offline):
            return await original_send(self, request, **kwargs)
        host = (request.url.host or "").lower()
        if host not in _LOCAL_HOSTS:
            raise RuntimeError(
                f"测试试图访问外部主机 {host!r}（{request.url}）。\n"
                "模型调用请在用例里注入 ScriptedChatModel（见 tests/test_api.py 的 scripted_runtime），\n"
                "或给用例加 @pytest.mark.real_model 表示确实需要真实网络。"
            )
        return await original_send(self, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", guarded_send)
    yield


def pytest_configure(config):
    """注册自定义标记，避免 pytest 报 unknown marker。"""
    config.addinivalue_line("markers", "real_rate_limit: 使用真实的限流实现（conftest 默认打桩放行）")
    config.addinivalue_line("markers", "real_model: 允许测试访问外部主机（真实模型网关）")
