"""第 124 轮守卫：多副本 / 跨进程状态一致性。

取证（``.iteration-refinement/replica_probe.py`，两个真 uvicorn 进程同机）：

* 单副本 610 次 ``/api/auth/status`` → **600 放行 / 10 个 429**；
  双副本各 305 次（合计同样 610）→ **0 个 429**：额度被副本数成倍放大。
* 双副本各处理 305 次后，共享的 ``data/billing.json`` 里 ``total_calls`` =
  **305**（不是 610）：每个进程把整份内存台账覆盖回同一个文件。
* 双副本合并吞吐 **116.6 rps**，低于单副本的 **174.3 rps**（0.67×）——
  根因是两个进程抢同一份 ``logs/app.log`` 轮转，每条日志抛一次
  ``PermissionError: [WinError 32]``。
"""

import asyncio
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------
# 1. 跨进程文件锁
# --------------------------------------------------------------------------


class TestExclusiveFileLock:
    def test_a_second_process_cannot_enter_while_the_first_holds_it(self, tmp_path):
        """**跨进程**真的互斥 —— 进程内的 ``threading.Lock`` 挡不住另一个进程。"""
        lock_file = tmp_path / "shared.lock"
        holder = tmp_path / "holder.log"
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys, time\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from app.core.file_lock import exclusive_lock\n"
                "with exclusive_lock(sys.argv[2]):\n"
                "    open(sys.argv[3], 'w').write('held')\n"
                "    time.sleep(float(sys.argv[4]))\n",
                str(ROOT),
                str(lock_file),
                str(holder),
                "3",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.time() + 30
            while not holder.exists() and time.time() < deadline:
                time.sleep(0.05)
            assert holder.exists(), "子进程没拿到锁"
            with pytest.raises(Exception) as exc:
                from app.core.file_lock import exclusive_lock

                with exclusive_lock(lock_file, timeout=0.5):
                    pass
            assert "超时" in str(exc.value)
        finally:
            child.wait(timeout=30)

    def test_the_lock_is_released_when_the_holder_exits(self, tmp_path):
        """进程被强杀也不能留下死锁 —— 锁随句柄关闭自动释放。"""
        from app.core.file_lock import exclusive_lock

        lock_file = tmp_path / "orphan.lock"
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]);"
                "from app.core.file_lock import exclusive_lock;"
                "import os; exclusive_lock(sys.argv[2]).__enter__(); os._exit(0)",
                str(ROOT),
                str(lock_file),
            ],
            check=True,
            timeout=60,
        )
        with exclusive_lock(lock_file, timeout=2.0):
            pass

    def test_the_parent_directory_is_created(self, tmp_path):
        from app.core.file_lock import exclusive_lock

        deep = tmp_path / "a" / "b" / "c.lock"
        with exclusive_lock(deep, timeout=1.0):
            assert deep.exists()

    def test_the_lock_file_carries_no_payload(self, tmp_path):
        """锁文件**只**用来加锁：它永远不长出内容。

        正文文件走 ``os.replace`` 原子换，锁文件不能被替换 —— 别人正握着它的句柄
        （Windows 上连读都会 ``PermissionError``，这条用例后半段就地验证了这点）。
        所以锁文件必须保持 0 字节：一旦有人往里写「数据」，
        下一个把它当数据读的进程就会读到半截，或者被共享冲突挡死。
        """
        from app.core.file_lock import exclusive_lock

        lock_file = tmp_path / "empty.lock"
        with exclusive_lock(lock_file, timeout=1.0):
            with pytest.raises(PermissionError):
                lock_file.read_bytes()
        assert lock_file.stat().st_size == 0, "锁文件写出了内容：它就不再只是锁了"


# --------------------------------------------------------------------------
# 2. 用量台账：跨进程增量合并
# --------------------------------------------------------------------------


class TestUsageLedgerMergesAcrossProcesses:
    def _ledger(self, tmp_path, interval: float = 3600.0):
        from app.enterprise.billing import UsageLedger

        return UsageLedger(str(tmp_path), flush_interval=interval)

    def test_two_replicas_do_not_overwrite_each_other(self, tmp_path):
        """**这条就是取证到的缺陷**：整份覆盖时 610 次只剩 305 次。"""
        a = self._ledger(tmp_path)
        b = self._ledger(tmp_path)
        for _ in range(305):
            a.record("/api/auth/status", 200, 1.0)
            b.record("/api/auth/status", 200, 1.0)
        assert a.flush() is True
        assert b.flush() is True

        data = json.loads((tmp_path / "billing.json").read_text(encoding="utf-8"))
        assert data["counters"]["/api/auth/status"]["count"] == 610, "另一个副本的账被整份覆盖掉了"
        assert len(data["records"]) == 610

    def test_stats_after_a_merge_are_site_wide_not_per_process(self, tmp_path):
        """账单/用量页读的是内存视图：合并之后必须是**全站**口径。"""
        a = self._ledger(tmp_path)
        b = self._ledger(tmp_path)
        for _ in range(4):
            a.record("/api/chat", 200, 1.0)
        for _ in range(6):
            b.record("/api/chat", 500, 1.0)
        a.flush()
        b.flush()
        assert a.get_stats()["total_calls"] == 10
        assert a.get_stats()["total_errors"] == 6, "另一个副本的错误数也要并进全站口径"

    def test_a_ledger_started_later_sees_earlier_work(self, tmp_path):
        first = self._ledger(tmp_path)
        first.record("/api/chat", 200, 1.0)
        first.flush()
        second = self._ledger(tmp_path)
        second.record("/api/chat", 200, 2.0)
        assert second.flush() is True
        assert json.loads((tmp_path / "billing.json").read_text(encoding="utf-8"))["counters"]["/api/chat"]["count"] == 2

    def test_flush_waits_for_another_process_instead_of_overwriting(self, tmp_path, monkeypatch):
        """锁被别人拿着时必须**等待**，不能绕过锁直接覆盖。

        绕过锁写：取证里就是 305/610 的丢账；这里用「持锁方往文件里塞一份
        只有自己的台账」来复现覆盖后果。
        """
        from app.core.file_lock import exclusive_lock

        ledger = self._ledger(tmp_path)
        for _ in range(3):
            ledger.record("/api/chat", 200, 1.0)

        entered = threading.Event()
        release = threading.Event()

        def holder():
            with exclusive_lock(ledger._lock_file, timeout=5.0):
                (tmp_path / "billing.json").write_text(
                    json.dumps(
                        {
                            "records": [{"path": "/api/other", "status": 200}],
                            "counters": {"/api/other": {"count": 9, "err_count": 0}},
                        }
                    ),
                    encoding="utf-8",
                )
                entered.set()
                release.wait(timeout=5.0)

        thread = threading.Thread(target=holder, daemon=True)
        thread.start()
        assert entered.wait(timeout=5.0)
        # 0.6 秒后放锁：flush 必须先**等**到锁，而不是绕过去覆盖。
        threading.Timer(0.6, release.set).start()
        started = time.perf_counter()
        assert ledger.flush() is True
        waited = time.perf_counter() - started
        thread.join(timeout=10)

        assert waited >= 0.25, f"只等了 {waited:.2f}s 就写盘 —— 没等锁就是没拿锁"
        data = json.loads((tmp_path / "billing.json").read_text(encoding="utf-8"))
        assert data["counters"]["/api/chat"]["count"] == 3
        assert data["counters"]["/api/other"]["count"] == 9, "持锁方刚写的内容被覆盖掉了"

    def test_a_held_lock_times_out_without_losing_the_increment(self, tmp_path, monkeypatch):
        """拿不到锁（超时）时增量必须放回待写队列，下轮重试。"""
        from app.core.file_lock import exclusive_lock

        import app.enterprise.billing as billing

        ledger = billing.UsageLedger(str(tmp_path), flush_interval=3600.0)
        monkeypatch.setattr(billing.UsageLedger, "LOCK_TIMEOUT_SECONDS", 0.2)
        ledger.record("/api/chat", 200, 1.0)
        with exclusive_lock(ledger._lock_file, timeout=5.0):
            assert ledger.flush() is False, "拿不到锁却报告成功"
        assert ledger.flush() is True
        assert json.loads((tmp_path / "billing.json").read_text(encoding="utf-8"))["counters"]["/api/chat"]["count"] == 1

    def test_concurrent_flushes_never_lose_records(self, tmp_path):
        """两副本后台线程同时落盘：合计数必须等于总请求数。"""
        a = self._ledger(tmp_path, interval=0.01)
        b = self._ledger(tmp_path, interval=0.01)

        def spin(ledger):
            for index in range(200):
                ledger.record("/api/chat", 200 if index % 2 else 500, 1.0)
                if index % 10 == 0:
                    ledger.flush()
            ledger.flush()

        threads = [threading.Thread(target=spin, args=(ledger,)) for ledger in (a, b)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        for thread in threads:
            assert not thread.is_alive()

        data = json.loads((tmp_path / "billing.json").read_text(encoding="utf-8"))
        assert data["counters"]["/api/chat"]["count"] == 400, "并发落盘丢账"
        assert data["counters"]["/api/chat"]["err_count"] == 200


# --------------------------------------------------------------------------
# 3. 限流额度按副本分摊
# --------------------------------------------------------------------------


class TestRateLimitQuotaIsSharedAcrossReplicas:
    def _middleware(self, config):
        from app.middleware.rate_limit import RateLimitMiddleware

        return RateLimitMiddleware(app=lambda scope, receive, send: None, config=config)

    def test_defaults_are_unchanged_for_a_single_process(self):
        mw = self._middleware({"api": {"max_requests": 600, "window_seconds": 60}, "auth": {"max_requests": 5}})
        assert mw.tiers["api"]["limit"] == 600
        assert mw.tiers["auth"]["limit"] == 5

    def test_two_replicas_split_the_site_quota(self):
        mw = self._middleware(
            {"replicas": 2, "api": {"max_requests": 600}, "auth": {"max_requests": 5}, "stream": {"max_requests": 20}}
        )
        assert mw.tiers["api"]["limit"] == 300
        assert mw.tiers["stream"]["limit"] == 10
        assert mw.tiers["auth"]["limit"] == 3, "5/2 上取整是 3；下取整会把正常用户挡在门外"

    def test_the_quota_never_rounds_down_to_zero(self):
        from app.middleware.rate_limit import _share

        assert _share(5, 10) == 1, "摊完至少留 1 次；0 次是整层封死，不是严格"
        assert _share(0, 5) == 0, "配置写 0 就是「封死」，分摊不能把它变成 1"
        mw = self._middleware({"replicas": 10, "auth": {"max_requests": 5}})
        assert mw.tiers["auth"]["limit"] == 1

    def test_the_floor_of_one_is_a_property_not_a_clamp(self):
        """「非零额度摊完必然 ≥ 1」要按**输入域**断言，不是靠实现里一行兜底。

        第 124 轮门 B 实测：`_share` 里那句 `max(1, ...)` 是等价变异抓不住的死代码
        （上取整本身已保证 ≥ 1），删掉它之后这条测试成为唯一的守门人。
        """
        from app.middleware.rate_limit import _share

        for limit in range(1, 41):
            for replicas in range(1, 51):
                assert _share(limit, replicas) >= 1, f"{limit}/{replicas} 摊成了 0（整层封死）"

    def test_a_broken_negative_limit_fails_closed(self):
        """配置写坏成负数时按「封死」处理，不许把负配额传进计数比较。"""
        from app.middleware.rate_limit import _share

        assert _share(-5, 2) == 0
        assert _share(-5, 1) == 0
        mw = self._middleware({"replicas": 2, "auth": {"max_requests": -5}})
        assert mw.tiers["auth"]["limit"] == 0

    def test_exact_path_overrides_are_split_too(self):
        mw = self._middleware({"replicas": 3, "path_limits": {"/api/search": {"limit": 30}}})
        assert mw._resolve_limit("/api/search")[1]["limit"] == 10

    def test_the_replica_count_can_come_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("AF_RATE_LIMIT_REPLICAS", "4")
        mw = self._middleware({"api": {"max_requests": 600}})
        assert mw.tiers["api"]["limit"] == 150

    def test_the_environment_overrides_an_explicitly_configured_count(self, monkeypatch):
        """``AF_RATE_LIMIT_REPLICAS`` 必须赢过 ``config.yaml`` 里的数字。

        第 124 轮实测：config.yaml 带着默认的 ``replicas: 1``，
        而环境变量只在「配置没写这一项」时才读 —— 于是容器里设了
        ``AF_RATE_LIMIT_REPLICAS=2`` 照样**一个 429 都不出**（复测读数 0/610），
        文档里那句「环境变量可以覆盖它」是假的。
        """
        monkeypatch.setenv("AF_RATE_LIMIT_REPLICAS", "2")
        mw = self._middleware({"replicas": 1, "api": {"max_requests": 600}})
        assert mw.replicas == 2
        assert mw.tiers["api"]["limit"] == 300

    def test_an_empty_environment_value_falls_back_to_the_config(self, monkeypatch):
        """空串是「没设」，不是「坏值」：按配置走，不报警也不摊成 1。"""
        monkeypatch.setenv("AF_RATE_LIMIT_REPLICAS", "")
        mw = self._middleware({"replicas": 3, "api": {"max_requests": 600}})
        assert mw.replicas == 3
        assert mw.tiers["api"]["limit"] == 200

    def test_a_non_numeric_replica_count_does_not_silently_disable_the_splitter(self, monkeypatch):
        monkeypatch.setenv("AF_RATE_LIMIT_REPLICAS", "two")
        mw = self._middleware({"api": {"max_requests": 600}})
        assert mw.replicas == 1
        assert mw.tiers["api"]["limit"] == 600

    @pytest.mark.real_rate_limit
    def test_two_replicas_together_still_hit_the_site_limit(self):
        """复现取证场景：305 + 305 打在两个独立 store 上。

        分摊前 0 个 429（额度翻倍），分摊后合计仍有 10 个 429。
        """
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.middleware.rate_limit import RateLimitMiddleware

        config = {"api": {"max_requests": 600, "window_seconds": 60}, "replicas": 2}

        def client():
            app = FastAPI()
            app.add_middleware(RateLimitMiddleware, config=config)

            @app.get("/api/auth/status")
            def status():
                return {"ok": True}

            return TestClient(app)

        codes = []
        for _ in range(2):
            with client() as tested:
                codes.extend(tested.get("/api/auth/status").status_code for _ in range(305))
        assert codes.count(429) == 10, f"合计放行 {codes.count(200)} 次，配额没按副本分摊"


# --------------------------------------------------------------------------
# 4. 日志轮转的跨进程争用
# --------------------------------------------------------------------------


class TestLogFileRolloverContention:
    def _handler(self, tmp_path, name="app.log", max_bytes=200):
        from app.core.logger import SharedFileRotatingHandler

        return SharedFileRotatingHandler(str(tmp_path / name), maxBytes=max_bytes, backupCount=3, encoding="utf-8")

    def test_a_blocked_rollover_switches_to_a_per_process_file(self, tmp_path, monkeypatch):
        """别的进程握着 app.log 时，本进程改用 ``app.<pid>.log`` 继续写。

        改之前：``doRollover`` 抛 ``PermissionError`` → logging 内部兜住并
        **对每一条日志重复报错**，实测 300 请求 ×2 副本刷出 1.7 MB 噪声，
        合并吞吐 174 → 117 rps。
        """
        import logging.handlers

        def blocked(self):
            raise PermissionError(13, "Another program is using the file")

        monkeypatch.setattr(logging.handlers.RotatingFileHandler, "doRollover", blocked)
        handler = self._handler(tmp_path, max_bytes=40)
        for index in range(20):
            handler.handle(self._record(f"line {index}"))

        private = tmp_path / f"app.{os.getpid()}.log"
        assert private.exists(), "轮转被占用后没有改用本进程独占的文件"
        text = private.read_text(encoding="utf-8")
        assert "line 19" in text, "改用私有文件后日志没继续写"
        handler.close()

    def test_the_contended_original_file_is_left_intact(self, tmp_path, monkeypatch):
        import logging.handlers

        (tmp_path / "app.log").write_text("别人的内容\n", encoding="utf-8")

        monkeypatch.setattr(
            logging.handlers.RotatingFileHandler,
            "doRollover",
            lambda self: (_ for _ in ()).throw(PermissionError(13, "占用")),
        )
        handler = self._handler(tmp_path, max_bytes=40)
        for index in range(20):
            handler.handle(self._record(f"line {index}"))
        handler.close()
        text = (tmp_path / "app.log").read_text(encoding="utf-8")
        assert text.startswith("别人的内容\n"), "轮转失败时把别人已写的内容弄坏了"
        assert "line 19" not in text, "改用私有文件之后还在往 app.log 里写"
        assert "line 19" in (tmp_path / f"app.{os.getpid()}.log").read_text(encoding="utf-8")

    def test_rollover_still_works_normally_for_a_single_process(self, tmp_path):
        handler = self._handler(tmp_path)
        for index in range(40):
            handler.handle(self._record(f"line {index}"))
        handler.close()
        assert (tmp_path / "app.log").exists()
        assert list(tmp_path.glob("app.log.*")), "正常轮转被改坏了"
        assert not (tmp_path / f"app.{os.getpid()}.log").exists(), "没人抢却切到了私有文件"

    @staticmethod
    def _record(message: str):
        import logging

        return logging.LogRecord("af.test", logging.INFO, __file__, 1, message, None, None)


# --------------------------------------------------------------------------
# 5. 迁移的跨进程串行
# --------------------------------------------------------------------------


class TestMigrationsAreSerialised:
    def test_upgrade_waits_for_the_migration_lock(self, tmp_path, monkeypatch):
        from app.core import migrations
        from app.core.file_lock import LockTimeout, exclusive_lock

        calls = []
        monkeypatch.setattr(migrations.command, "upgrade", lambda cfg, rev: calls.append(rev))
        monkeypatch.setattr(migrations, "_adopt_legacy_schema", lambda cfg, url: False)
        monkeypatch.setattr(migrations, "current_revision", lambda url=None: "head")
        monkeypatch.setattr(migrations, "_migration_lock_path", lambda: tmp_path / "migrations.lock")
        monkeypatch.setattr(migrations, "MIGRATION_LOCK_TIMEOUT_SECONDS", 0.2)
        url = f"sqlite:///{(tmp_path / 'af.db').as_posix()}"

        with exclusive_lock(tmp_path / "migrations.lock", timeout=5.0):
            with pytest.raises(LockTimeout):
                migrations.upgrade_database(url)
        assert calls == [], "没拿到锁就跑了迁移"

        migrations.upgrade_database(url)
        assert calls == ["head"]

    def test_startup_migrations_can_be_handed_to_one_process(self, tmp_path, monkeypatch):
        """``AF_RUN_MIGRATIONS=0``：跨主机多副本时只让一个进程迁移。"""
        from app.core import migrations

        calls = []
        monkeypatch.setattr(migrations.command, "upgrade", lambda cfg, rev: calls.append(rev))
        monkeypatch.setenv("AF_RUN_MIGRATIONS", "0")
        migrations.upgrade_database(f"sqlite:///{(tmp_path / 'af.db').as_posix()}")
        assert calls == []

    def test_the_default_is_still_to_migrate(self, monkeypatch):
        from app.core.migrations import migrations_enabled_on_startup

        monkeypatch.delenv("AF_RUN_MIGRATIONS", raising=False)
        assert migrations_enabled_on_startup() is True

    def test_the_migration_engine_is_on_wal_too(self, tmp_path):
        """迁移引擎不能停留在 rollback journal。

        取证：探针里两个副本的 ``data/`` 目录长出来的是 ``af_replica.db-journal``，
        不是 ``-wal`` —— 应用引擎（第 122 轮）设了 WAL，Alembic 自己
        ``create_engine`` 的那条路没设。多副本同时迁移时，写事务把所有读锁死，
        而默认 ``busy_timeout`` 只等 5 秒就报 ``SQLITE_BUSY``。
        """
        from app.core.migrations import _engine

        engine = _engine(f"sqlite:///{(tmp_path / 'af.db').as_posix()}")
        with engine.connect() as connection:
            assert str(connection.exec_driver_sql("PRAGMA journal_mode").scalar()).lower() == "wal"
            assert int(connection.exec_driver_sql("PRAGMA busy_timeout").scalar()) >= 5000
        engine.dispose()


# --------------------------------------------------------------------------
# 6. 日志目录可以按副本分开
# --------------------------------------------------------------------------


class TestLogDirectoryIsPerDeployment:
    def test_the_environment_overrides_the_configured_directory(self, tmp_path, monkeypatch):
        from app.core.logger import LoggerFactory

        monkeypatch.setenv("AF_LOG_DIR", str(tmp_path))
        LoggerFactory.reset()
        try:
            LoggerFactory.initialize_from_config(enable_console=False)
            assert LoggerFactory._log_dir == tmp_path
        finally:
            LoggerFactory.reset()

    def test_the_configured_directory_is_used_when_no_env_is_set(self, tmp_path, monkeypatch):
        from app.core import config as config_module
        from app.core.logger import LoggerFactory

        monkeypatch.delenv("AF_LOG_DIR", raising=False)
        monkeypatch.setattr(config_module, "get_config", lambda key, default=None: {"dir": str(tmp_path)})
        LoggerFactory.reset()
        try:
            LoggerFactory.initialize_from_config(enable_console=False)
            assert LoggerFactory._log_dir == tmp_path
        finally:
            LoggerFactory.reset()


# --------------------------------------------------------------------------
# 7. JWT 签名密钥跨副本共用
# --------------------------------------------------------------------------


class TestJwtSecretIsSharedAcrossReplicas:
    """没配密钥时**每进程一把随机密钥**，双副本就是「一会儿 401 一会儿好」。"""

    def _clean_env(self, monkeypatch):
        from app.core import auth as auth_module

        monkeypatch.delenv("AF_JWT_SECRET", raising=False)
        monkeypatch.delenv("AF_JWT_SECRET_FILE", raising=False)
        monkeypatch.setattr(auth_module, "_ephemeral_secret", None)
        monkeypatch.setattr(auth_module, "_ephemeral_source", "ephemeral:generated")
        monkeypatch.setattr(
            auth_module,
            "get_config",
            lambda key, default=None: (
                "" if key == "auth.secret_key" else {"enabled": True} if key == "auth" else default
            ),
        )

    def test_the_guard_refuses_an_unconfigured_secret_when_two_replicas_are_declared(self, monkeypatch):
        from app.core.auth import ensure_secret_usable_across_replicas

        self._clean_env(monkeypatch)
        with pytest.raises(RuntimeError) as exc:
            ensure_secret_usable_across_replicas(2)
        message = str(exc.value)
        assert "AF_JWT_SECRET" in message, f"报错没给出可操作的修法：{message}"

    def test_a_single_replica_may_keep_the_process_local_secret(self, monkeypatch):
        """不许把守卫做成「一律不许临时密钥」——开发机就该用临时密钥。"""
        from app.core.auth import ensure_secret_usable_across_replicas

        self._clean_env(monkeypatch)
        ensure_secret_usable_across_replicas(1)

    def test_the_guard_stands_down_when_auth_is_disabled(self, monkeypatch):
        from app.core import auth as auth_module

        self._clean_env(monkeypatch)
        monkeypatch.setattr(auth_module, "auth_enabled", lambda: False)
        auth_module.ensure_secret_usable_across_replicas(4)

    def test_a_configured_secret_satisfies_the_guard(self, monkeypatch):
        from app.core.auth import ensure_secret_usable_across_replicas

        self._clean_env(monkeypatch)
        monkeypatch.setenv("AF_JWT_SECRET", "an-explicit-secret-value-1234567890")
        ensure_secret_usable_across_replicas(3)

    def test_the_shared_file_is_written_once_and_read_back_identically(self, tmp_path, monkeypatch):
        from app.core.auth import resolve_secret_key

        self._clean_env(monkeypatch)
        shared = tmp_path / "jwt.key"
        monkeypatch.setenv("AF_JWT_SECRET_FILE", str(shared))
        first, source = resolve_secret_key()
        assert source == "file:AF_JWT_SECRET_FILE", f"共享密钥没有报告自己的来源：{source}"
        assert shared.read_text(encoding="utf-8").strip() == first
        assert len(first) >= 32, "随机密钥太短，可被穷举"

    def test_a_leaked_secret_in_the_shared_file_is_refused(self, tmp_path, monkeypatch):
        """共享文件里写着公开的示例密钥时**不许**照用（与 env/config 同一口径）。"""
        from app.core.auth import resolve_secret_key

        self._clean_env(monkeypatch)
        shared = tmp_path / "jwt.key"
        shared.write_text("your-secret-key-change-in-production", encoding="utf-8")
        monkeypatch.setenv("AF_JWT_SECRET_FILE", str(shared))
        with pytest.raises(ValueError):
            resolve_secret_key()

    def test_the_guard_is_called_on_the_startup_path(self):
        """守卫必须挂在启动路径上 —— 挂在没人调的函数里等于没有守卫。"""
        src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        assert "ensure_secret_usable_across_replicas(" in src, (
            "启动路径不再检查多副本密钥 —— 配置错误又会退回「随机 401 才发现」"
        )
        assert "replica_count(" in src, "副本数口径没有传给守卫（自己另算一份迟早分叉）"

    def test_a_second_process_reads_the_same_secret_from_the_shared_file(self, tmp_path):
        """**跨进程**共用才是这条修复的全部意义（进程内缓存挡不住另一个副本）。"""
        shared = tmp_path / "jwt.key"

        def child_secret() -> str:
            env = dict(os.environ)
            env.pop("AF_JWT_SECRET", None)
            env["AF_JWT_SECRET_FILE"] = str(shared)
            out = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import sys\n"
                    "sys.path.insert(0, sys.argv[1])\n"
                    "from app.core.auth import resolve_secret_key\n"
                    "print(resolve_secret_key()[0])\n",
                    str(ROOT),
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=120,
            )
            assert out.returncode == 0, out.stderr
            return out.stdout.strip().splitlines()[-1]

        first, second = child_secret(), child_secret()
        assert first == second, "两个副本从同一份共享文件读出两把密钥 —— 锁或读取没生效"
        assert shared.read_text(encoding="utf-8").strip() == first


# --------------------------------------------------------------------------
# 8. 管理员引导跨进程串行
# --------------------------------------------------------------------------


class TestAdminBootstrapIsSerialised:
    """「先查有没有管理员，没有就插一个」是读后插，两个副本同时跑会插出两个。"""

    def _patch_lock(self, monkeypatch, tmp_path, timeout: float = 1.0):
        from app.services import bootstrap

        monkeypatch.setattr(bootstrap, "ADMIN_BOOTSTRAP_LOCK", tmp_path / "admin-bootstrap.lock")
        monkeypatch.setattr(bootstrap, "ADMIN_BOOTSTRAP_LOCK_TIMEOUT_SECONDS", timeout)
        return bootstrap

    def test_the_seed_is_taken_inside_the_cross_process_lock(self, tmp_path, monkeypatch):
        from app.core.file_lock import exclusive_lock

        bootstrap = self._patch_lock(monkeypatch, tmp_path)
        seen = []
        monkeypatch.setattr(bootstrap, "_seed_default_admin", lambda: seen.append("seeded"))
        with exclusive_lock(tmp_path / "other.lock"):
            pass
        bootstrap.ensure_default_admin()
        assert seen == ["seeded"], "锁空闲时管理员引导没跑 —— 修复把启动步骤做没了"

    def test_the_seed_waits_for_another_process_instead_of_double_creating(self, tmp_path, monkeypatch):
        from app.core.file_lock import exclusive_lock

        bootstrap = self._patch_lock(monkeypatch, tmp_path, timeout=0.3)
        ran = []
        monkeypatch.setattr(bootstrap, "_seed_default_admin", lambda: ran.append(1))

        release = threading.Event()
        holding = threading.Event()

        def holder():
            with exclusive_lock(bootstrap.ADMIN_BOOTSTRAP_LOCK, timeout=5.0):
                holding.set()
                release.wait(5)

        thread = threading.Thread(target=holder, daemon=True)
        thread.start()
        assert holding.wait(5), "持锁线程没拿到锁"
        try:
            bootstrap.ensure_default_admin()
            assert ran == [], "别人正握着引导锁，本进程却照样插了一遍管理员"
        finally:
            release.set()
            thread.join(timeout=6)

    def test_the_startup_and_the_script_share_one_implementation(self):
        """启动路径与 `scripts/init_db.py` 都必须只调 `ensure_default_admin`（带锁的那一个）。"""
        main_src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        init_src = (ROOT / "scripts" / "init_db.py").read_text(encoding="utf-8")
        assert "ensure_default_admin()" in main_src
        assert "ensure_default_admin()" in init_src
        assert "_seed_default_admin(" not in main_src and "_seed_default_admin(" not in init_src, (
            "有调用方绕过了锁直接跑锁内那段 —— 读后插的竞争又回来了"
        )


# --------------------------------------------------------------------------
# 9. 账号状态缓存失效跨副本生效（W70）
# --------------------------------------------------------------------------


class TestAccountStateInvalidationReachesOtherReplicas:
    """内存缓存**每进程一份**：副本 A 停用账号清不掉副本 B 的那份。

    第 29 轮把「写穿透失效」接通了，但那段注释自己承认：「跨进程部署时这一步
    只对当前进程有效，其余进程靠 TTL 兜底」——默认 TTL 是 5 秒，也就是**停用
    之后旧 Token 还能继续打通另一个副本最多 5 秒**。Token 有效期 3600 秒，
    5 秒看起来不长，但它的上界由配置决定，配成 300 就又回到「一小时」。

    修法：内存后端下再用一个**共享版本号文件**兜底（``app/core/shared_revision.py``）。
    取证读数（``.iteration-refinement/cache_replica_probe.py``，父进程扮演 A、
    子进程扮演 B）：修前 `reloads 1 -> 1`、B 停用后 A 仍拿到 `is_active=True`、
    等满 5 秒超时；修后 `reloads 1 -> 2`、A 拿到 `is_active=False`。

    Redis 后端不受影响（它本来就共享），所以这些用例都走内存后端那一支。
    """

    def _memory_env(self, monkeypatch, tmp_path, ttl: int = 300):
        """把版本号文件与缓存 TTL 钉到测试专属值，返回 ``(auth, shared_revision)``。"""
        from app.core import auth as auth_module
        from app.core import shared_revision

        rev = tmp_path / "cache-revision.json"
        monkeypatch.setenv("AF_CACHE_REVISION_FILE", str(rev))
        monkeypatch.setattr(auth_module, "account_state_ttl", lambda: ttl)
        shared_revision.reset_memo()
        return auth_module, shared_revision, rev

    def _stub_loader(self, monkeypatch, auth_module, truth: dict):
        calls: list = []

        def fake(user_id):  # noqa: ANN001
            calls.append(user_id)
            return {
                "found": True,
                "is_active": truth["is_active"],
                "is_admin": False,
                "must_change_password": False,
            }

        monkeypatch.setattr(auth_module, "_load_account_state", fake)
        return calls

    def test_a_per_process_backend_is_not_treated_as_shared(self):
        """内存缓存必须**自称**非共享。

        谎报成共享，跨副本失效就整条不生效：``get_account_state`` 会跳过版本号
        核对，副本 B 的停用永远要等 TTL —— 而且没有任何症状。
        """
        from app.core.cache import MemoryCache

        assert MemoryCache().shared is False

    def test_a_shared_backend_does_not_consult_the_revision_file(self, monkeypatch):
        """Redis 后端每次核对都去读一遍文件是白花的（它本来就共享）。"""
        from app.core import auth as auth_module
        from app.core import shared_revision

        class SharedFake:
            shared = True

            def __init__(self):
                self.store: dict = {}

            def get(self, key):
                return self.store.get(key)

            def set(self, key, value, ttl=300):  # noqa: ARG002
                self.store[key] = value

            def delete(self, key):
                self.store.pop(key, None)

        cache = SharedFake()
        monkeypatch.setattr(auth_module.CacheFactory, "get_cache", classmethod(lambda cls: cache))
        monkeypatch.setattr(auth_module, "account_state_ttl", lambda: 300)
        monkeypatch.setattr(
            auth_module, "_load_account_state", lambda uid: {"found": True, "is_active": True}
        )
        reads: list = []
        monkeypatch.setattr(shared_revision, "current", lambda force=False: reads.append(force) or 0)

        auth_module.get_account_state(7)
        auth_module.get_account_state(7)
        assert reads == [], "共享后端不该去查版本号文件"

    def test_another_replicas_bump_drops_the_local_copy(self, monkeypatch, tmp_path):
        """版本号一变，本地那份就该作废，**不用等 TTL**（进程内可复现的那一半）。"""
        auth_module, shared_revision, _ = self._memory_env(monkeypatch, tmp_path)
        truth = {"is_active": True}
        calls = self._stub_loader(monkeypatch, auth_module, truth)

        assert auth_module.get_account_state(7) is not None
        assert len(calls) == 1

        # 另一个副本把账号停用了：它在自己的进程里推进了版本号
        shared_revision.bump()
        shared_revision.reset_memo()
        truth["is_active"] = False

        state = auth_module.get_account_state(7)
        assert len(calls) == 2, "版本号变了，本副本却还在用陈旧缓存"
        assert state["is_active"] is False

    def test_a_disable_on_one_replica_reaches_the_other(self, monkeypatch, tmp_path):
        """**跨进程**才是这条修复的全部意义（进程内缓存挡不住另一个副本）。"""
        auth_module, _, rev = self._memory_env(monkeypatch, tmp_path)
        truth = {"is_active": True}
        calls = self._stub_loader(monkeypatch, auth_module, truth)

        assert auth_module.get_account_state(7) is not None
        assert len(calls) == 1

        env = dict(os.environ)
        env["AF_CACHE_REVISION_FILE"] = str(rev)
        env["PYTHONPATH"] = str(ROOT)
        out = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from app.core.auth import invalidate_account_state\n"
                "invalidate_account_state(7)\n",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(ROOT),
            timeout=120,
        )
        assert out.returncode == 0, out.stderr

        truth["is_active"] = False  # 副本 B 停用之后，A 也回库看到停用状态
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and len(calls) == 1:
            auth_module.get_account_state(7)
            time.sleep(0.02)
        assert len(calls) == 2, "副本 B 停用了账号，副本 A 仍然拿陈旧缓存放行"
        assert auth_module.get_account_state(7)["is_active"] is False, "重查了却没按停用状态返回"

    def test_the_bump_waits_for_a_held_lock(self, monkeypatch, tmp_path):
        """``+1`` 必须在跨进程锁里做：两个副本同时失效，各自的读-加-写会互相盖。"""
        from app.core import shared_revision
        from app.core.file_lock import exclusive_lock

        monkeypatch.setenv("AF_CACHE_REVISION_FILE", str(tmp_path / "rev.json"))
        shared_revision.reset_memo()
        lock_path = Path(str(shared_revision.revision_path()) + ".lock")

        done = threading.Event()
        with exclusive_lock(lock_path, timeout=5.0):
            threading.Thread(
                target=lambda: (shared_revision.bump(), done.set()), daemon=True
            ).start()
            assert not done.wait(0.4), "别人握着版本号锁，bump 却照样写进去了 —— 并发 +1 会丢"

        assert done.wait(5.0), "锁释放后 bump 没继续"
        assert json.loads((tmp_path / "rev.json").read_text(encoding="utf-8"))["revision"] == 1

    def test_the_memo_expires_so_another_replicas_write_is_seen(self, monkeypatch, tmp_path):
        """进程内记忆必须会过期。

        不过期就等于「本副本第一次读到的版本号管一辈子」——别的副本再怎么失效
        都看不见。这是把「最多晚 TTL」换成「永远不知道」的退化。
        """
        from app.core import shared_revision

        rev = tmp_path / "rev.json"
        monkeypatch.setenv("AF_CACHE_REVISION_FILE", str(rev))
        monkeypatch.setattr(shared_revision, "REFRESH_SECONDS", 0.05)
        shared_revision.reset_memo()

        rev.write_text(json.dumps({"revision": 5}), encoding="utf-8")
        assert shared_revision.current() == 5
        rev.write_text(json.dumps({"revision": 9}), encoding="utf-8")  # 没经过本进程的 bump
        time.sleep(0.08)
        assert shared_revision.current() == 9, "进程内记忆永不刷新 —— 别的副本的失效会被吞掉"

    def test_a_missing_revision_file_reads_as_zero(self, monkeypatch, tmp_path):
        """单副本部署根本没有这个文件，不能因此报错或当成「未知」。"""
        from app.core import shared_revision

        monkeypatch.setenv("AF_CACHE_REVISION_FILE", str(tmp_path / "nope.json"))
        shared_revision.reset_memo()
        assert shared_revision.current(force=True) == 0

    def test_a_corrupt_revision_file_does_not_break_authentication(
        self, monkeypatch, tmp_path, caplog
    ):
        """坏文件不能让鉴权路径失败：一个被截断的 JSON 不该把所有人挡在门外。"""
        auth_module, shared_revision, rev = self._memory_env(monkeypatch, tmp_path)
        truth = {"is_active": True}
        calls = self._stub_loader(monkeypatch, auth_module, truth)
        rev.write_text("这不是 JSON", encoding="utf-8")
        shared_revision.reset_memo()

        with caplog.at_level(logging.WARNING):
            state = auth_module.get_account_state(7)
            assert shared_revision.current(force=True) == 0

        assert state is not None and len(calls) == 1, "坏版本号文件把鉴权路径带崩了"
        assert "版本号" in caplog.text, "坏文件被静默吞掉 —— 降级必须留痕"

    def test_the_info_endpoint_reports_whether_invalidation_is_shared(self, monkeypatch, tmp_path):
        """运维要能**核对**「跨副本失效靠谁生效」：贴出后端与版本号文件路径。"""
        from app.api.monitor_api import system_info

        monkeypatch.setenv("AF_CACHE_REVISION_FILE", str(tmp_path / "rev.json"))

        cluster = system_info()["cluster"]
        assert cluster["replicas"] >= 1
        assert cluster["cache_invalidation"] in ("shared-backend", "shared-revision-file")
        assert cluster["cache_revision_file"].endswith("rev.json"), "版本号文件路径没说清楚"


# --------------------------------------------------------------------------
# 10. 运行态：检查点 / 取消 / 批量任务 / 短期记忆（W72，第 134 轮）
# --------------------------------------------------------------------------


def _run_child(code: str, env_extra: dict) -> subprocess.CompletedProcess:
    """在独立进程里跑一段代码，返回结果（模拟另一个副本）。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    env.update({key: str(value) for key, value in env_extra.items()})
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(ROOT),
        timeout=120,
    )


class TestCheckpointsAreSharedAcrossReplicas:
    """生产 ``get_runtime()`` 曾硬编码 ``InMemoryCheckpointStore``。

    第 134 轮取证：``production store = InMemoryCheckpointStore`` —— 进程一重启
    或请求落到另一个副本，``resume`` 就永远 404，而 ``FileCheckpointStore``
    明明已经实现、有测试、也导出在 ``app.runtime`` 里。
    """

    def test_the_default_store_is_disk_backed_and_env_overridable(self, tmp_path, monkeypatch):
        from app.runtime.checkpoint import FileCheckpointStore, default_checkpoint_dir

        monkeypatch.delenv("AF_CHECKPOINT_DIR", raising=False)
        assert default_checkpoint_dir().replace("\\", "/").endswith("data/checkpoints")

        monkeypatch.setenv("AF_CHECKPOINT_DIR", str(tmp_path / "ckpt"))
        assert FileCheckpointStore().directory == tmp_path / "ckpt", "环境变量没有生效：多副本指不到同一个目录"
        assert FileCheckpointStore(str(tmp_path / "explicit")).directory == tmp_path / "explicit", (
            "显式传入的目录被环境变量盖掉了"
        )

    def test_a_checkpoint_written_here_loads_in_another_process(self, tmp_path):
        from app.runtime.checkpoint import FileCheckpointStore
        from app.runtime.types import RunState

        store = FileCheckpointStore(str(tmp_path / "ckpt"))
        store.save("run-shared", RunState(step=7))

        out = _run_child(
            "from app.runtime.checkpoint import FileCheckpointStore\n"
            "state = FileCheckpointStore().load('run-shared')\n"
            "print('missing' if state is None else state.step)\n",
            {"AF_CHECKPOINT_DIR": tmp_path / "ckpt"},
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip().splitlines()[-1] == "7", "另一个副本读不到本副本写的检查点"

    def test_a_checkpoint_written_by_another_process_is_loadable_here(self, tmp_path, monkeypatch):
        from app.runtime.checkpoint import FileCheckpointStore

        monkeypatch.setenv("AF_CHECKPOINT_DIR", str(tmp_path / "ckpt"))
        out = _run_child(
            "from app.runtime.checkpoint import FileCheckpointStore\n"
            "from app.runtime.types import RunState\n"
            "FileCheckpointStore().save('run-child', RunState(step=3))\n",
            {"AF_CHECKPOINT_DIR": tmp_path / "ckpt"},
        )
        assert out.returncode == 0, out.stderr

        state = FileCheckpointStore().load("run-child")
        assert state is not None and state.step == 3, "对方写的检查点本副本读不出来（跨副本恢复不成立）"


class TestCancellationReachesTheExecutingReplica:
    """取消曾只写执行进程里的 ``RunContext._cancelled``，别的副本收不到。"""

    def _signals(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AF_RUNTIME_CANCEL_DIR", str(tmp_path / "cancels"))
        from app.runtime import run_signals

        return run_signals

    def test_a_cancel_requested_here_is_read_by_the_executing_process(self, tmp_path, monkeypatch):
        signals = self._signals(tmp_path, monkeypatch)
        signals.request_cancel("run-42", "用户请求取消")

        out = _run_child(
            "from app.runtime.run_signals import cancel_requested_reason\n"
            "print(cancel_requested_reason('run-42') or 'none')\n",
            {"AF_RUNTIME_CANCEL_DIR": tmp_path / "cancels"},
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip().splitlines()[-1] == "用户请求取消", "另一个副本收不到取消信号，会继续烧 token"

    def test_a_cleared_marker_is_gone_for_the_other_process(self, tmp_path, monkeypatch):
        signals = self._signals(tmp_path, monkeypatch)
        signals.request_cancel("run-42")
        signals.clear_cancel("run-42")
        assert signals.cancel_requested_reason("run-42") is None

        out = _run_child(
            "from app.runtime.run_signals import cancel_requested_reason\n"
            "print(cancel_requested_reason('run-42') or 'none')\n",
            {"AF_RUNTIME_CANCEL_DIR": tmp_path / "cancels"},
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip().splitlines()[-1] == "none", "清理后标记还在，同名 run 下次一启动就被取消"

    def test_the_marker_file_name_does_not_leak_the_run_id(self, tmp_path, monkeypatch):
        signals = self._signals(tmp_path, monkeypatch)
        path = signals.request_cancel("user@example.com/../secret")
        assert "secret" not in path.name and "user" not in path.name, "run_id 直接进了文件名（含路径分隔符会写出目录）"

    def test_an_unreadable_marker_stops_the_run_anyway(self, tmp_path, monkeypatch, caplog):
        """取消是止损动作：标记损坏也要停，不能因为解析失败继续跑。"""
        signals = self._signals(tmp_path, monkeypatch)
        path = signals.request_cancel("run-7")
        path.write_text("{截断", encoding="utf-8")

        with caplog.at_level(logging.WARNING):
            reason = signals.cancel_requested_reason("run-7")
        assert reason, "坏标记被当成「没取消」—— 收到取消请求的运行会继续跑完"
        assert "取消标记" in caplog.text, "坏标记被静默吞掉，运维无法解释「为什么停了」"


class TestBatchGenerationStateIsSharedAcrossReplicas:
    """批量生成进度曾是进程内 dict：双副本都会认为「没有任务在跑」。"""

    def _kb(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AF_BATCH_STATE_FILE", str(tmp_path / "batch-state.json"))
        from app.api import knowledge_base_api as kb

        return kb

    def test_a_running_task_blocks_a_submit_from_another_process(self, tmp_path, monkeypatch):
        kb = self._kb(tmp_path, monkeypatch)
        token = kb._claim_batch_run(kb.BatchGenerateRequest())
        try:
            out = _run_child(
                "from app.api.knowledge_base_api import BatchGenerateRequest, _claim_batch_run\n"
                "try:\n"
                "    _claim_batch_run(BatchGenerateRequest())\n"
                "except Exception as exc:\n"
                "    print('blocked' if '已有批量任务' in str(exc) else 'unexpected: ' + str(exc))\n"
                "else:\n"
                "    print('claimed')\n",
                {"AF_BATCH_STATE_FILE": tmp_path / "batch-state.json"},
            )
            assert out.returncode == 0, out.stderr
            assert out.stdout.strip().splitlines()[-1] == "blocked", "另一个副本看不到活任务，会再跑一遍（模型费用翻倍）"
        finally:
            kb._update_batch_run(token, running=False)

    def test_progress_written_here_is_visible_to_another_process(self, tmp_path, monkeypatch):
        kb = self._kb(tmp_path, monkeypatch)
        token = kb._claim_batch_run(kb.BatchGenerateRequest())
        try:
            assert kb._update_batch_run(token, total_chunks=5, processed_chunks=3, created_questions=9)
            out = _run_child(
                "import json\n"
                "from app.api.knowledge_base_api import _batch_gen_snapshot\n"
                "print(json.dumps(_batch_gen_snapshot(), ensure_ascii=False))\n",
                {"AF_BATCH_STATE_FILE": tmp_path / "batch-state.json"},
            )
            assert out.returncode == 0, out.stderr
            snapshot = json.loads(out.stdout.strip().splitlines()[-1])
        finally:
            kb._update_batch_run(token, running=False)
        assert snapshot["total_chunks"] == 5 and snapshot["processed_chunks"] == 3
        assert snapshot["created_questions"] == 9, "查进度落到另一个副本时看不到真实进度"
        assert "run_token" not in snapshot, "内部运行令牌被暴露到状态接口"

    def test_a_stale_heartbeat_is_taken_over_and_the_old_runner_is_fenced(self, tmp_path, monkeypatch):
        """进程被杀后不能让「已有任务在执行」永远挡住新任务；接管后旧进程写不回。"""
        kb = self._kb(tmp_path, monkeypatch)
        old_token = kb._claim_batch_run(kb.BatchGenerateRequest())

        state = kb._read_batch_state()
        state["updated_at_epoch"] = time.time() - kb._BATCH_STATE_STALE_SECONDS - 5
        kb._write_batch_state(state)
        assert kb._batch_gen_snapshot()["stale"] is True, "超过心跳窗口却没报 stale"

        new_token = kb._claim_batch_run(kb.BatchGenerateRequest())
        try:
            assert new_token != old_token
            assert kb._update_batch_run(old_token, processed_chunks=99) is None, "旧进程收尾把新任务的进度盖掉了"
            snapshot = kb._batch_gen_snapshot()
            assert snapshot["processed_chunks"] == 0 and snapshot["running"] is True
            assert snapshot["stale"] is False
        finally:
            kb._update_batch_run(new_token, running=False)

    def test_a_corrupt_state_file_degrades_to_idle(self, tmp_path, monkeypatch):
        kb = self._kb(tmp_path, monkeypatch)
        state_path = kb._batch_state_path()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text("这不是 JSON", encoding="utf-8")

        snapshot = kb._batch_gen_snapshot()
        assert snapshot["running"] is False
        assert "不可读" in snapshot["message"], "坏进度文件被静默当成「从未执行」"

        token = kb._claim_batch_run(kb.BatchGenerateRequest())
        kb._update_batch_run(token, running=False)
        assert kb._batch_gen_snapshot()["running"] is False, "坏文件之后任务起不来"


class TestShortTermMemoryIsSharedAcrossReplicas:
    """短期记忆（对话上下文）曾是进程内 deque：换副本上下文就断。"""

    def _path(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AF_MEMORY_DIR", str(tmp_path / "memory"))
        from app.memory import short_term_path

        return short_term_path("7_8")

    def test_two_managers_on_the_same_key_see_each_others_messages(self, tmp_path, monkeypatch):
        path = self._path(tmp_path, monkeypatch)
        from app.memory import ShortTermMemory

        ShortTermMemory(path=path).add("你好", "user")
        ShortTermMemory(path=path).add("你好呀", "assistant")

        items = ShortTermMemory(path=path).get_recent()
        assert [item.content for item in items] == ["你好", "你好呀"]

    def test_the_shared_window_keeps_only_the_latest_messages(self, tmp_path, monkeypatch):
        path = self._path(tmp_path, monkeypatch)
        from app.memory import ShortTermMemory

        memory = ShortTermMemory(max_size=2, path=path)
        for index in range(4):
            memory.add(f"m{index}", "user")

        assert [item.content for item in ShortTermMemory(max_size=2, path=path).get_recent()] == ["m2", "m3"], (
            "共享文件不受窗口上限约束，会越写越大"
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert len(payload["items"]) == 2, "文件里留下了超出窗口的旧条目"

    def test_a_message_added_by_another_process_is_visible_here(self, tmp_path, monkeypatch):
        path = self._path(tmp_path, monkeypatch)
        from app.memory import ShortTermMemory

        ShortTermMemory(path=path).add("本副本", "user")
        out = _run_child(
            "from app.memory import ShortTermMemory, short_term_path\n"
            "ShortTermMemory(path=short_term_path('7_8')).add('另一个副本', 'assistant')\n",
            {"AF_MEMORY_DIR": tmp_path / "memory"},
        )
        assert out.returncode == 0, out.stderr

        items = ShortTermMemory(path=path).get_recent()
        assert [item.content for item in items] == ["本副本", "另一个副本"], "另一个副本写进来，本副本没看到或顺序丢了"

    def test_appends_take_the_cross_process_lock(self, tmp_path, monkeypatch):
        """读-追加-写必须在跨进程锁里：两个副本同时追加会互相盖掉。"""
        from app.core.file_lock import exclusive_lock
        from app.memory import ShortTermMemory

        path = self._path(tmp_path, monkeypatch)
        memory = ShortTermMemory(path=path)
        done = threading.Event()
        thread = threading.Thread(target=lambda: (memory.add("m", "user"), done.set()), daemon=True)

        with exclusive_lock(path.with_name(path.name + ".lock"), timeout=5.0):
            thread.start()
            assert not done.wait(0.4), "别人握着短期记忆锁，本副本却照样写进去了"
        assert done.wait(5.0), "锁释放后追加没继续"

    def test_a_corrupt_file_degrades_to_empty_and_recovers(self, tmp_path, monkeypatch, caplog):
        path = self._path(tmp_path, monkeypatch)
        from app.memory import ShortTermMemory

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{截断", encoding="utf-8")
        memory = ShortTermMemory(path=path)
        with caplog.at_level(logging.WARNING):
            assert memory.get_recent() == [], "坏文件把读路径带崩了"
        assert "短期记忆文件不可读" in caplog.text, "降级必须留痕"

        memory.add("恢复后的消息", "user")
        assert [item.content for item in memory.get_recent()] == ["恢复后的消息"]

    def test_the_production_manager_persists_short_term_memory(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AF_MEMORY_DIR", str(tmp_path / "memory"))
        import app.memory as memory_module

        memory_module._memory_managers.clear()
        try:
            memory_module.get_memory_manager(7, 8).add_message("任务甲", "user")
            assert (tmp_path / "memory" / "7_8.json").exists(), "生产入口没有落共享文件（换副本就断上下文）"

            memory_module._memory_managers.clear()  # 新进程 = 新管理器
            assert "任务甲" in memory_module.get_memory_manager(7, 8).get_context(), "新管理器读不到共享短期记忆"
        finally:
            memory_module._memory_managers.clear()


class TestRunLeaseIsSharedAcrossReplicas:
    """第 136 轮：同一 ``run_id`` 的执行者必须跨进程唯一（W72 残项）。

    取证 ``.iteration-refinement/probe_w72_lease.py``：两个真进程的活跃登记都是空的，
    检查点都读得到 —— 也就是说两边都会从同一份检查点往下跑。租约文件补上这一层。
    """

    def _lease(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AF_RUNTIME_LEASE_DIR", str(tmp_path / "leases"))
        from app.runtime import run_lease

        return run_lease

    def test_a_second_holder_is_refused(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        first = lease.acquire_lease("run-42")
        assert first, "第一个执行者拿不到租约"
        assert lease.acquire_lease("run-42") is None, "第二个执行者也被放行 —— 两边会同时跑同一份检查点"

    def test_the_file_name_does_not_leak_the_run_id(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        path = lease.lease_path("user@example.com/../secret")
        assert "secret" not in path.name and "user" not in path.name, "run_id 直接进了文件名（含路径分隔符会写出目录）"

    def test_an_expired_lease_can_be_taken_over(self, tmp_path, monkeypatch):
        """持有者崩溃时租约要自然过期，不能永久挡住恢复。"""
        lease = self._lease(tmp_path, monkeypatch)
        assert lease.acquire_lease("run-42", ttl_seconds=5, now=1000.0)
        assert lease.acquire_lease("run-42", now=1004.0) is None
        assert lease.acquire_lease("run-42", now=1006.0), "租约过期后仍不许接管 —— 一次崩溃就永久锁死"

    def test_release_only_works_for_the_owner(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        token = lease.acquire_lease("run-42")
        assert lease.release_lease("run-42", "someone-else") is False, "别人的令牌也能删租约"
        assert lease.lease_holder("run-42") is not None
        assert lease.release_lease("run-42", token) is True
        assert lease.lease_holder("run-42") is None

    def test_refresh_extends_only_for_the_owner(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        token = lease.acquire_lease("run-42", ttl_seconds=10, now=1000.0)
        assert lease.refresh_lease("run-42", "someone-else", ttl_seconds=10, now=1005.0) is False
        assert lease.refresh_lease("run-42", token, ttl_seconds=10, now=1005.0) is True
        holder = lease.lease_holder("run-42", now=1014.0)
        assert holder is not None and holder["expires_at"] == 1015.0, "续租没有延长有效期"

    def test_a_lease_held_here_blocks_another_process(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        assert lease.acquire_lease("run-42")
        out = _run_child(
            "from app.runtime.run_lease import acquire_lease\n"
            "print(acquire_lease('run-42') or 'none')\n",
            {"AF_RUNTIME_LEASE_DIR": tmp_path / "leases"},
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip().splitlines()[-1] == "none", "另一个进程也拿到了租约 —— 跨副本互斥没生效"

    def test_after_release_the_other_process_can_take_it(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        token = lease.acquire_lease("run-42")
        lease.release_lease("run-42", token)
        out = _run_child(
            "from app.runtime.run_lease import acquire_lease\n"
            "print(acquire_lease('run-42') or 'none')\n",
            {"AF_RUNTIME_LEASE_DIR": tmp_path / "leases"},
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip().splitlines()[-1] != "none", "释放后别的副本仍拿不到租约"

    def test_an_expired_lease_can_be_taken_by_another_process(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        assert lease.acquire_lease("run-42", ttl_seconds=-1)
        out = _run_child(
            "from app.runtime.run_lease import acquire_lease\n"
            "print(acquire_lease('run-42') or 'none')\n",
            {"AF_RUNTIME_LEASE_DIR": tmp_path / "leases"},
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip().splitlines()[-1] != "none", "过期租约在另一个进程里仍挡着恢复"

    def test_a_corrupt_lease_does_not_block_forever(self, tmp_path, monkeypatch, caplog):
        """租约坏文件按已过期处理（可用性优先），但要留下告警。"""
        lease = self._lease(tmp_path, monkeypatch)
        path = lease.lease_path("run-42")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{截断", encoding="utf-8")
        with caplog.at_level(logging.WARNING):
            token = lease.acquire_lease("run-42")
        assert token, "坏租约文件把恢复永久挡住了"
        assert "租约" in caplog.text, "坏租约被静默吞掉，运维无法解释"

    def test_a_held_lease_makes_the_runtime_refuse_to_start(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        from app.runtime import AgentRuntime, RuntimeLeaseHeld, ScriptedChatModel
        from app.runtime.checkpoint import FileCheckpointStore

        assert lease.acquire_lease("run-held")
        runtime = AgentRuntime(
            model=ScriptedChatModel(["ok"]),
            checkpoint_store=FileCheckpointStore(str(tmp_path / "ckpt")),
        )
        with pytest.raises(RuntimeLeaseHeld):
            runtime.run("hi", run_id="run-held")
        assert runtime.active.get("run-held") is None, "抢不到租约却登记进了本进程活跃表"

    def test_a_refused_start_does_not_clear_the_owners_cancel_marker(self, tmp_path, monkeypatch):
        """抢不到租约时**不能**清取消标记 —— 那是别人正在跑的运行。"""
        lease = self._lease(tmp_path, monkeypatch)
        from app.runtime import AgentRuntime, RuntimeLeaseHeld, ScriptedChatModel
        from app.runtime.run_signals import cancel_requested_reason, request_cancel

        monkeypatch.setenv("AF_RUNTIME_CANCEL_DIR", str(tmp_path / "cancels"))
        assert lease.acquire_lease("run-held")
        request_cancel("run-held", "用户请求取消")
        runtime = AgentRuntime(model=ScriptedChatModel(["ok"]))
        with pytest.raises(RuntimeLeaseHeld):
            runtime.run("hi", run_id="run-held")
        assert cancel_requested_reason("run-held") == "用户请求取消", "被拒的副本把运行者的取消标记清掉了"

    def test_a_normal_run_releases_its_lease(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        from app.runtime import AgentRuntime, ScriptedChatModel

        runtime = AgentRuntime(model=ScriptedChatModel(["ok"]))
        result = runtime.run("hi", run_id="run-done")
        assert result.run_id == "run-done"
        assert lease.lease_holder("run-done") is None, "运行结束后租约没释放，同名 run 在 TTL 内无法恢复"
        assert lease.acquire_lease("run-done"), "租约释放后仍拿不到"

    def test_the_resume_endpoint_returns_409_when_the_lease_is_held(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        from fastapi import HTTPException

        from app.api.runtime_api import RuntimeResumeRequest, resume_run
        from app.runtime.checkpoint import FileCheckpointStore
        from app.runtime.types import RunState

        FileCheckpointStore().save("run-held", RunState())
        assert lease.acquire_lease("run-held")
        with pytest.raises(HTTPException) as exc:
            asyncio.run(resume_run("run-held", RuntimeResumeRequest(), user=None))
        assert exc.value.status_code == 409, f"跨副本恢复没有 409 出口：{exc.value}"

    def test_the_run_endpoint_returns_409_when_the_lease_is_held(self, tmp_path, monkeypatch):
        lease = self._lease(tmp_path, monkeypatch)
        from fastapi import HTTPException

        from app.api.runtime_api import RuntimeRunRequest, run_agent

        assert lease.acquire_lease("run-held")
        with pytest.raises(HTTPException) as exc:
            asyncio.run(run_agent(RuntimeRunRequest(task="hi", run_id="run-held"), user=None))
        assert exc.value.status_code == 409

    def test_the_stream_endpoint_reports_a_held_lease_as_an_event(self, tmp_path, monkeypatch):
        """SSE 不能把「租约被占」混成普通流错误 —— 前端要能分辨「别人在跑」。"""
        lease = self._lease(tmp_path, monkeypatch)
        from app.api.runtime_api import RuntimeRunRequest, stream_agent

        assert lease.acquire_lease("run-held")
        response = asyncio.run(stream_agent(RuntimeRunRequest(task="hi", run_id="run-held"), user=None))

        async def collect():
            return "".join([chunk async for chunk in response.body_iterator])

        body = asyncio.run(asyncio.wait_for(collect(), timeout=10))
        assert "lease_held" in body, f"SSE 没有单独的租约冲突事件：{body[:200]}"

    def test_the_stream_does_not_hang_when_the_lease_is_held(self, tmp_path, monkeypatch):
        """运行在发出任何事件前就失败时，``astream`` 必须抛出来而不是永远等队列。"""
        lease = self._lease(tmp_path, monkeypatch)
        from app.runtime import AgentRuntime, RuntimeLeaseHeld, ScriptedChatModel

        assert lease.acquire_lease("run-held")
        runtime = AgentRuntime(model=ScriptedChatModel(["ok"]))

        async def consume():
            return [event async for event in runtime.astream("hi", run_id="run-held")]

        with pytest.raises(RuntimeLeaseHeld):
            asyncio.run(asyncio.wait_for(consume(), timeout=10))


# --------------------------------------------------------------------------
# 8. 集群统计：限流/熔断读数跨副本合计（第 137 轮，W72 最后残项）
# --------------------------------------------------------------------------


class TestClusterStatsAcrossProcesses:
    """两个**真子进程**各记一份增量，读方必须看到合计值。

    修前取证（``.iteration-refinement/probe_w137_stats.py``）：第二个进程只看见
    自己那份（限流 7 / 全站 17，熔断 2 / 全站 3），共享目录里没有任何文件。
    """

    CHILD = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from app.middleware.rate_limit import RateLimitMetrics\n"
        "from app.enterprise.circuit_breaker import CircuitBreakerConfig, circuit_manager\n"
        "metrics = RateLimitMetrics(instance=sys.argv[2], flush_interval=3600)\n"
        "for _ in range(int(sys.argv[3])):\n"
        "    metrics.record_allowed('api')\n"
        "for _ in range(int(sys.argv[4])):\n"
        "    metrics.record_rejected('api')\n"
        "breaker = circuit_manager.get_or_create('probe-stats', CircuitBreakerConfig(failure_threshold=99))\n"
        "for _ in range(int(sys.argv[5])):\n"
        "    breaker.record_failure()\n"
        "print(json.dumps({'flushed': metrics.flush(),"
        " 'published': circuit_manager.publish(),"
        " 'breaker': breaker.get_stats()}))\n"
    )

    def test_rate_limit_and_breaker_counts_are_merged_across_processes(self, tmp_path):
        stats_dir = tmp_path / "cluster-stats"
        env = dict(os.environ)
        env.update({"PYTHONUTF8": "1", "AF_CLUSTER_STATS_DIR": str(stats_dir)})
        for instance, allowed, rejected, failures in (
            ("child-a", "10", "0", "1"),
            ("child-b", "5", "2", "2"),
        ):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    self.CHILD,
                    str(ROOT),
                    instance,
                    allowed,
                    rejected,
                    failures,
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert proc.returncode == 0, proc.stderr
            assert json.loads(proc.stdout.strip().splitlines()[-1])["flushed"] is True

        from app.enterprise.circuit_breaker import aggregate_breaker_snapshots
        from app.core.cluster_stats import SharedJsonFile
        from app.middleware.rate_limit import RateLimitMetrics

        reader = RateLimitMetrics(directory=stats_dir, instance="reader", flush_interval=3600)
        view = reader.snapshot_cluster()
        assert (view["total_requests"], view["allowed_requests"], view["rejected_requests"]) == (17, 15, 2), view
        instances = {row["instance"] for row in view["instances"]}
        # 读数方自己也会登记心跳，但两个子进程的心跳必须都在。
        assert {"child-a", "child-b"} <= instances, view
        assert view["replicas_seen"] == len(instances), view

        merged, live = aggregate_breaker_snapshots(
            SharedJsonFile("circuit-breakers", stats_dir).read()
        )
        assert merged["probe-stats"]["failed_calls"] == 3, merged
        assert len(live) == 2, live
