"""第 30 轮守卫：日志系统必须**真的接上了**。

## 这一轮修的是什么

``LoggerFactory.initialize()`` 从写出来那天起**从来没被应用调用过**。
后果（真实服务实测，不是推理）：

    root handlers: []                 ← 一个 handler 都没有
    logger effective level: 30        ← WARNING
    logger.info("数据库初始化完成")   → 输出里**没有**这一行
    logger.warning("...")             → 输出里有这一行

也就是「只看得见坏消息，看不见好消息」：``logger.info`` 被
``logging.lastResort``（WARNING 级）挡掉，而 warning/error 照常出现。
全仓 ``logger.info`` 108 处、``logger.warning`` 87 处 —— 55% 的日志语句
一个字都不会出现。

## 这些用例守的是什么

1. **INFO 真的会出来**（用 logger 自己的 ``isEnabledFor``，不依赖输出捕获）；
2. **第三方库的 INFO 不会跟着涌出来**（级别只设在应用 logger 上，不动 root）；
3. **不碰别人的 handler** —— pytest 的 caplog 就挂在 root 上，
   旧实现里的 ``handlers.clear()`` 会把它一起清掉，那是把测试工具打瞎；
4. **配置真的生效**（``logging.level`` / ``format`` / ``date_format`` 三个键）；
5. **配置写坏要降级 + 留痕**（不能让应用因为日志格式串起不来，也不能静默忽略）；
6. **接线点在 ``lifespan`` 里**（源码级守卫：接线被删掉必须变红）；
7. **全仓不许绕过 ``get_logger``**（绕过的那一个 logger 不在级别名单里，
   它的日志会无声消失）；
8. **第 115 轮 W18**：请求日志中间件真的挂在鉴权之外，``request_id``
   从「恒为 unknown」变成能在 500 响应、响应头与日志记录三处对上号。
"""

import ast
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.logger import LoggerFactory, get_logger

ROOT = Path(__file__).parent.parent
APP_MAIN = ROOT / "app" / "main.py"


@pytest.fixture
def clean_logger_factory():
    """每个用例前后都把自己装的 handler 摘干净。

    ``LoggerFactory`` 是**进程级单例**（``_initialized`` / ``_app_level``
    都是类属性），不重置的话第二个用例看不到任何变化 ——
    「配置到底生效没有」就完全没法测。第 29 轮已经在 CacheFactory 上
    吃过一次同样的亏（缓存单例跨用例串味）。
    """
    LoggerFactory.reset()
    yield
    LoggerFactory.reset()


# --------------------------------------------------------------------------
# 1. 核心症状：接线之前 INFO 是哑的，接线之后是响的
# --------------------------------------------------------------------------


class TestInfoIsActuallyEmitted:
    def test_before_initialize_info_is_silently_dropped(self, clean_logger_factory):
        """**这就是缺陷本身**，写成断言以免它悄悄回来。

        注意判据用的是 ``isEnabledFor`` 而不是「输出里有没有」：
        没 handler 时 INFO 被 ``logging.lastResort`` 挡掉，
        而 lastResort 的存在与否受 pytest 自己的 handler 影响。
        ``isEnabledFor(INFO)`` 直接问的是「这条 INFO 会不会被处理」，
        与谁挂了 handler 无关，稳定得多。
        """
        lg = get_logger("r30.probe")
        assert not lg.isEnabledFor(logging.INFO), (
            "没有 initialize 时 INFO 竟然是启用的 —— 那这个用例的前提不成立"
        )

    def test_after_initialize_info_is_enabled(self, clean_logger_factory, tmp_path):
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        lg = get_logger("r30.probe")
        assert lg.isEnabledFor(logging.INFO), "接线之后 INFO 仍然是哑的"

    def test_info_really_reaches_a_handler(self, clean_logger_factory, tmp_path):
        """上一条是「会不会被处理」，这条是「真的写出来了吗」。"""
        import io

        stream = io.StringIO()
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        handler = logging.StreamHandler(stream)
        logging.getLogger().addHandler(handler)
        try:
            get_logger("r30.probe").info("R30-可见")
        finally:
            logging.getLogger().removeHandler(handler)
        assert "R30-可见" in stream.getvalue(), "INFO 还是没有落到 handler 上"

    def test_loggers_created_after_initialize_also_work(self, clean_logger_factory, tmp_path):
        """模块顶层的 logger 在 import 期就建好了（那时还没 initialize），
        但 initialize 之后**新建**的 logger 也必须带上级别 ——
        否则「有的模块 INFO 看得见、有的看不见」会变成一个看运气的现象。"""
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        assert get_logger("r30.created.later").isEnabledFor(logging.INFO)

    def test_loggers_created_before_initialize_are_retro_fitted(self, clean_logger_factory, tmp_path):
        """反过来的那一半：先建 logger、后 initialize，也必须被补上级别。"""
        lg = get_logger("r30.created.earlier")
        assert not lg.isEnabledFor(logging.INFO)
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        assert lg.isEnabledFor(logging.INFO), (
            "initialize 没有回头给已存在的 logger 设级别 —— "
            "而模块顶层的 logger 全都是先建的，等于接线没接上"
        )


# --------------------------------------------------------------------------
# 2. 不能把 root 降到 INFO：第三方库的 INFO 会把应用日志埋掉
# --------------------------------------------------------------------------


class TestThirdPartyNoiseStaysQuiet:
    def test_root_level_is_untouched(self, clean_logger_factory, tmp_path):
        before = logging.getLogger().level
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        assert logging.getLogger().level == before, (
            "initialize 改了 root 的级别 —— 那会把 httpx（每个请求一行）、"
            "sqlalchemy.engine（每条 SQL 一行）的 INFO 一起放出来"
        )

    def test_third_party_info_is_not_enabled(self, clean_logger_factory, tmp_path):
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        for name in ("httpx", "sqlalchemy.engine", "chromadb", "urllib3"):
            assert not logging.getLogger(name).isEnabledFor(logging.INFO), (
                f"{name} 的 INFO 被放出来了"
            )

    def test_third_party_warning_still_passes(self, clean_logger_factory, tmp_path):
        """**别人的 WARNING 不能被我们顺手掐掉** —— 那正是「降级必须留痕」
        要看的东西。只降自己的级别，不改别人的。"""
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        assert logging.getLogger("httpx").isEnabledFor(logging.WARNING)


# --------------------------------------------------------------------------
# 3. 绝不 handlers.clear()：那会清掉 pytest 的 caplog
# --------------------------------------------------------------------------


class TestOtherHandlersAreNeverCleared:
    def test_a_foreign_handler_survives_initialize(self, clean_logger_factory, tmp_path):
        """别人的 handler 与我们的住在同一个 root 上。

        旧实现里的 ``root_logger.handlers.clear()`` 会把它们一起清掉 ——
        pytest 的 caplog 就是这么抓日志的，清一次 ``caplog.text`` 就空了。
        那是把测试工具打瞎，不是「配置日志」。
        """
        marker = logging.NullHandler()
        logging.getLogger().addHandler(marker)
        try:
            LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
            assert marker in logging.getLogger().handlers, (
                "initialize 把别人的 handler 清掉了"
            )
        finally:
            logging.getLogger().removeHandler(marker)

    def test_reinitializing_does_not_stack_our_own_handlers(self, clean_logger_factory, tmp_path):
        """幂等标记在，所以第二次 initialize 直接返回；即使强行 reset 再 initialize，
        也只能留下一份自己的 handler，不能越堆越多（堆多了每条日志写 N 遍）。"""
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        first = [h for h in logging.getLogger().handlers if getattr(h, "_af_managed", False)]
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        second = [h for h in logging.getLogger().handlers if getattr(h, "_af_managed", False)]
        assert len(second) == len(first) == 1

    def test_reset_only_removes_our_own(self, clean_logger_factory, tmp_path):
        marker = logging.NullHandler()
        logging.getLogger().addHandler(marker)
        try:
            LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
            LoggerFactory.reset()
            assert marker in logging.getLogger().handlers
            assert not [h for h in logging.getLogger().handlers if getattr(h, "_af_managed", False)]
        finally:
            logging.getLogger().removeHandler(marker)


# --------------------------------------------------------------------------
# 4. config.yaml 的 logging 段真的生效
# --------------------------------------------------------------------------


class TestTheLoggingConfigIsReal:
    def test_the_three_keys_are_read_from_config(self, clean_logger_factory, monkeypatch, tmp_path):
        """把三个键换成非默认值，看它们有没有被读走、**有没有真的生效**。

        这条用例一路走到「logger 的 effective level 变了」，
        而不是停在「initialize 收到了什么参数」—— 后者只证明参数被传了，
        不证明参数有用。文件输出关掉、目录指到 tmp，
        测试不该往仓库里写东西。
        """
        import app.core.config as cfg

        monkeypatch.setattr(
            cfg,
            "get_config",
            lambda key, default=None: {
                "level": "DEBUG",
                "format": "%(levelname)s|%(message)s",
                "date_format": "%H:%M:%S",
            }
            if key == "logging"
            else default,
        )

        effective = LoggerFactory.initialize_from_config(
            log_dir=str(tmp_path), enable_file=False
        )

        assert effective["level"] == "DEBUG"
        assert get_logger("r30.fromconfig").isEnabledFor(logging.DEBUG), (
            "logging.level=DEBUG 没有落到 logger 上"
        )
        ours = [h for h in logging.getLogger().handlers if getattr(h, "_af_managed", False)]
        assert ours and ours[0].formatter._fmt == "%(levelname)s|%(message)s"

    def test_level_from_config_reaches_the_app_loggers(self, clean_logger_factory, tmp_path):
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False, log_level="DEBUG")
        assert get_logger("r30.debug").isEnabledFor(logging.DEBUG)

    def test_level_from_config_can_silence_info(self, clean_logger_factory, tmp_path):
        """级别是**双向**的：设成 WARNING 就该把 INFO 关掉。
        只验「能放开」不验「能收紧」，等于只守了一半。"""
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False, log_level="WARNING")
        lg = get_logger("r30.quiet")
        assert not lg.isEnabledFor(logging.INFO)
        assert lg.isEnabledFor(logging.WARNING)

    def test_format_from_config_is_used(self, clean_logger_factory, tmp_path):
        import io

        stream = io.StringIO()
        LoggerFactory.initialize(
            log_dir=str(tmp_path), enable_file=False, fmt="AF|%(levelname)s|%(message)s"
        )
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(message)s"))
        # 直接看我们装的 handler 用的格式串
        ours = [h for h in logging.getLogger().handlers if getattr(h, "_af_managed", False)]
        assert ours and ours[0].formatter._fmt == "AF|%(levelname)s|%(message)s"

    def test_both_config_files_declare_the_logging_keys(self):
        import yaml

        for rel in ("config.yaml", "config/config_enterprise.yaml"):
            data = yaml.safe_load((ROOT / rel).read_text(encoding="utf-8")) or {}
            block = data.get("logging") or {}
            assert block, f"{rel} 缺少 logging 段：接线了却没有可配的键"
            for key in ("level", "format", "date_format"):
                assert key in block, f"{rel} 的 logging 段缺少 {key}"


class TestBadConfigDegradesAndLeavesATrace:
    def test_an_invalid_format_does_not_crash(self, clean_logger_factory, tmp_path):
        """运维在 config.yaml 里写错一个 ``%`` 就让应用起不来，比日志难看严重得多。"""
        LoggerFactory.initialize(
            log_dir=str(tmp_path), enable_file=False, fmt="%(no_such_field)s %"
        )
        assert LoggerFactory._initialized, "格式串非法时 initialize 抛异常了"

    def test_an_invalid_format_falls_back_and_says_so(self, clean_logger_factory, tmp_path, caplog):
        """静默用默认值又违反「降级必须留痕」，所以必须留下一条 warning。"""
        with caplog.at_level(logging.WARNING):
            LoggerFactory.initialize(
                log_dir=str(tmp_path), enable_file=False, fmt="%(no_such_field)s %"
            )
        assert "logging.format" in caplog.text, "格式串非法被静默吞掉了"

    def test_an_invalid_level_falls_back_and_says_so(self, clean_logger_factory, tmp_path, caplog):
        with caplog.at_level(logging.WARNING):
            LoggerFactory.initialize(
                log_dir=str(tmp_path), enable_file=False, log_level="VERBOSE"
            )
        assert "logging.level" in caplog.text, "级别非法被静默吞掉了"
        assert get_logger("r30.badlevel").isEnabledFor(logging.INFO), "没有退回 INFO"

    def test_a_non_mapping_logging_section_is_survivable(self, clean_logger_factory, monkeypatch, tmp_path):
        import app.core.config as cfg

        monkeypatch.setattr(
            cfg, "get_config", lambda key, default=None: "INFO" if key == "logging" else default
        )
        monkeypatch.setattr(
            LoggerFactory, "initialize", classmethod(lambda cls, **kw: None)
        )
        effective = LoggerFactory.initialize_from_config()
        assert effective["level"] == "INFO", "logging 段类型不对时应当退回默认值"

    def test_an_unreadable_config_is_survivable(self, clean_logger_factory, monkeypatch):
        """**日志模块是最后一道兜底。** 如果它因为「配置模块坏了」而炸掉，
        那么连「配置坏了」这条消息都打不出来 —— 成了「为了记日志而记不成日志」。"""
        import app.core.config as cfg

        def boom(key, default=None):
            raise RuntimeError("配置模块炸了")

        monkeypatch.setattr(cfg, "get_config", boom)
        monkeypatch.setattr(LoggerFactory, "initialize", classmethod(lambda cls, **kw: None))
        effective = LoggerFactory.initialize_from_config()
        assert effective["level"] == "INFO"


# --------------------------------------------------------------------------
# 5. 日志目录不依赖当前工作目录
# --------------------------------------------------------------------------


class TestTheLogDirIsNotCwdRelative:
    def test_a_relative_log_dir_is_anchored_to_the_project_root(self, clean_logger_factory, tmp_path, monkeypatch):
        """从别的目录启动时 ``Path("logs")`` 会在**那个目录**里新建 logs/，
        于是「日志去哪了」变成一个要看启动方式才知道的问题 ——
        与 ``config.yaml`` 早年「从别的目录启动就找不到」是同一个坑。"""
        monkeypatch.chdir(tmp_path)
        LoggerFactory.initialize(log_dir="logs", enable_file=False)
        assert LoggerFactory._log_dir == ROOT / "logs"

    def test_an_absolute_log_dir_is_kept(self, clean_logger_factory, tmp_path):
        LoggerFactory.initialize(log_dir=str(tmp_path), enable_file=False)
        assert LoggerFactory._log_dir == tmp_path


# --------------------------------------------------------------------------
# 6. 接线点与「不许绕过 get_logger」的源码级守卫
# --------------------------------------------------------------------------


def _function_source(path: Path, name: str) -> str:
    """取出某个函数的源码（含装饰器），用于源码级断言。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lines = path.read_text(encoding="utf-8").splitlines()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
            return "\n".join(lines[start : node.end_lineno])
    raise AssertionError(f"{path} 里找不到函数 {name}")


class TestStartupSelfCheckIsRun:
    """第 114 轮 W7：`check_startup()` 曾经**全仓零调用方**。

    它检查依赖是否齐、目录能否建、配置文件是不是真的读出了键值 ——
    这些结论过去只存在于一段永远不会执行的代码里（A/C 两把尺子点名的形态：
    「有检查、没人跑」和「有模块、没人 import」）。现在由 lifespan 跑一次，
    口径是**只告警、不阻断**：自检失败说明某个可选能力缺失，
    把应用拦在启动之外会把一条提示升级成全站不可用。
    """

    def test_lifespan_runs_it_after_logger_and_database(self):
        src = _function_source(APP_MAIN, "lifespan")
        assert "check_startup()" in src, "启动自检又没人跑了"
        # 顺序也是语义：自检要看目录与配置，排在日志/数据库之前只会误报。
        assert src.index("init_database_on_startup") < src.index("check_startup()"), (
            "自检排到了数据库初始化之前"
        )

    def test_it_calls_the_real_implementation(self):
        """跑的必须是 `app.core.validator.check_startup`，不是同名假货。"""
        src = APP_MAIN.read_text(encoding="utf-8")
        assert "from app.core.validator import check_startup" in src, "接线引的不是那个真自检"

    def test_the_check_actually_runs_on_startup(self, monkeypatch):
        """**行为**：起一次应用，自检必须被调用一次。"""
        import app.main as m
        from fastapi.testclient import TestClient

        calls: list[int] = []
        monkeypatch.setattr(m, "check_startup", lambda: (calls.append(1), True)[1])
        with TestClient(m.app):
            pass
        assert calls == [1], f"自检没有被跑（或跑了多次）：{calls}"

    def test_a_failed_check_warns_but_does_not_block(self, monkeypatch, caplog):
        """自检说不通过 → 记一条 warning，应用照常起。"""
        import app.main as m
        from fastapi.testclient import TestClient

        monkeypatch.setattr(m, "check_startup", lambda: False)
        with caplog.at_level(logging.WARNING, logger="main"):
            with TestClient(m.app) as client:
                assert client.get("/").status_code in (200, 307)
        assert any("启动自检未通过" in r.getMessage() for r in caplog.records), (
            "自检失败却没有任何告警 —— 那它等于没跑"
        )

    def test_a_broken_check_does_not_block_either(self, monkeypatch):
        """自检**自己**炸了也不能拦住启动（可选能力不该有这种权力）。"""
        import app.main as m
        from fastapi.testclient import TestClient

        def boom():
            raise RuntimeError("自检本身炸了")

        monkeypatch.setattr(m, "check_startup", boom)
        with TestClient(m.app):
            pass


class TestRequestLoggingIsWired:
    """第 115 轮 W18：``app/middleware/request_logging.py`` 曾经**全仓无人注册**。

    它不是「一个好看的日志」：``exception_handler.py`` 一直在读
    ``request.state.request_id``，而只有这个中间件会写它。没挂上，
    500 响应体里的 ``request_id`` 就恒为 ``"unknown"`` ——
    用户拿着报错来找人排查，日志里对不上号，等于**排查能力是假的**。
    同一件事的另一面：``LoggerFactory.generate_request_id()`` 的唯一调用方在死码里，
    尺子 C 把它登记成「再导出型死码」（22→0 的最后一条）。
    """

    def test_main_registers_it_and_imports_the_real_one(self):
        src = APP_MAIN.read_text(encoding="utf-8")
        assert "register_request_logging(app)" in src, "请求日志中间件又没人挂了"
        assert "from app.middleware import" in src and "register_request_logging" in src, (
            "挂的不是 app.middleware 里那个真实现"
        )

    def test_it_is_registered_last_so_it_is_outermost(self):
        """顺序也是语义：Starlette 里**最后注册的最先执行**。
        挂在鉴权之后 → 401/403 也带 request_id；挂在之前 → 挡掉的请求没有号。"""
        src = APP_MAIN.read_text(encoding="utf-8")
        assert src.index("register_auth(app)") < src.index("register_request_logging(app)"), (
            "请求日志排到了鉴权里面，未认证的请求拿不到 request_id"
        )

    def test_every_response_carries_the_header(self):
        import app.main as m
        from fastapi.testclient import TestClient

        with TestClient(m.app) as client:
            ok = client.get("/health")
            missing = client.get("/r115-no-such-path")
        for resp in (ok, missing):
            rid = resp.headers.get("X-Request-ID")
            assert rid and len(rid) == 8, f"响应头没有 8 位 request_id：{resp.headers}"
        assert ok.headers["X-Request-ID"] != missing.headers["X-Request-ID"], (
            "两个请求同一个 request_id —— 那是把 ID 写死了，不是生成的"
        )

    def test_a_500_names_the_request_instead_of_unknown(self):
        """**行为**：真异常 → 500 响应体里的 request_id 必须是这一单请求的号，
        而不是 ``"unknown"``。这是本轮接线要解决的原始症状。

        这里**只断言响应体**、不断言 ``X-Request-ID`` 响应头：500 由最外层的
        ``ServerErrorMiddleware`` 发出，``BaseHTTPMiddleware`` 已经在异常里退出、
        来不及给响应加头。写测试时顺手把这条限制记下来，比让它变成一个「不知道为什么
        只有 body 有号」的口头传说好。
        """
        import app.main as m
        from fastapi.testclient import TestClient

        def boom():
            raise RuntimeError("r115 探针")

        route = m.app.router.routes
        before = len(route)
        m.app.add_api_route("/r115-boom", boom, methods=["GET"])
        try:
            with TestClient(m.app, raise_server_exceptions=False) as client:
                resp = client.get("/r115-boom")
        finally:
            del route[before:]
        assert resp.status_code == 500, resp.status_code
        rid = resp.json().get("request_id")
        assert rid and rid != "unknown" and len(rid) == 8, (
            f"500 报不出这一单请求的号：body request_id={rid!r}"
        )

    def test_the_id_is_logged_with_the_record(self, caplog):
        """request_id 必须进到日志记录本身（``extra``），否则「拿号查日志」还是查不到。"""
        import app.main as m
        from fastapi.testclient import TestClient

        with caplog.at_level(logging.INFO, logger="app.middleware.request_logging"):
            with TestClient(m.app) as client:
                rid = client.get("/health").headers["X-Request-ID"]
        assert any(getattr(r, "request_id", None) == rid for r in caplog.records), (
            f"日志里没有 request_id={rid} 的记录"
        )

    def test_generate_request_id_has_a_live_caller(self):
        """反向守卫：``generate_request_id()`` 不许再回到「只有死码调用」的状态。"""
        callers = []
        for path in (ROOT / "app").rglob("*.py"):
            if path.name == "logger.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "generate_request_id":
                    callers.append(str(path.relative_to(ROOT)).replace("\\", "/"))
        assert callers == ["app/middleware/request_logging.py"], (
            f"generate_request_id 的调用方变了：{callers}"
        )


class TestTheWiringPointIsPinned:
    def test_lifespan_initializes_the_logger_factory(self):
        """接线被删掉必须变红 —— 否则「日志又全哑了」这件事没人会发现。"""
        src = _function_source(APP_MAIN, "lifespan")
        assert "LoggerFactory.initialize_from_config()" in src, (
            "app/main.py 的 lifespan 不再接线日志 —— 全站 INFO 会重新变成空转"
        )

    def test_the_wiring_happens_before_database_init(self):
        """顺序也是语义的一部分：放在 ``init_database_on_startup()`` 之后，
        「数据库初始化完成」这类启动期 INFO 就又看不到了。"""
        src = _function_source(APP_MAIN, "lifespan")
        assert src.index("initialize_from_config") < src.index("init_database_on_startup"), (
            "日志接线被排到了数据库初始化之后，启动期的 INFO 会漏掉"
        )

    def test_no_module_bypasses_get_logger(self):
        """**全仓不许 ``logging.getLogger(__name__)``。**

        本应用的日志级别是「按 logger 逐个设置」的（不动 root）。
        自己 ``logging.getLogger`` 出来的 logger 不在那份名单里，
        级别只能靠继承父级碰运气 —— 父级改名或调级，它的日志就**无声消失**，
        症状只是「少了几行」，没有任何报错。

        用 AST 找**真实的调用**，不做字符串匹配 —— 注释里提一句
        ``logging.getLogger`` 不该让测试变红（守卫绑「意图」不绑「写法」）。
        """
        offenders = []
        for path in (ROOT / "app").rglob("*.py"):
            if path.name == "logger.py":
                continue  # 它就是干这个的
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                # **不限定 ``fn.value`` 是 ``Name('logging')``。**
                # 只认那一种的话，``__import__("logging").getLogger(__name__)``
                # 会被漏掉 —— 它同样是「绕过 get_logger」（拿到手的 logger
                # 不在按模块设级别的那份名单里）。第 87 轮实测：M247 正是
                # 靠这个形态一直「未被抓住」。判据是**意图**（有没有自己造
                # logger），所以任何 ``.getLogger(...)`` 都算。
                if isinstance(fn, ast.Attribute) and fn.attr == "getLogger":
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        assert not offenders, (
            f"这些模块绕过了 get_logger，它们的日志级别不会被设置：{offenders}"
        )
