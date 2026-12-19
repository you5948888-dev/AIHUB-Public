"""第 30 轮守卫：配置里的每一个键都必须有消费方（**双向**钉住）。

## 为什么需要它

第 24 轮查出「限流整块是死配置」：``config_enterprise.yaml`` 声明
``rate_limit.global/api/auth``，而中间件读的是 ``default_limit`` / ``path_limits`` ——
**写了不生效**。当时加的守卫 ``test_no_dead_keys_in_config``
**只覆盖 ``rate_limit`` 一个段**，其余段落再也没人看过。

第 30 轮用运行时尺子（给 ``ConfigFactory.get`` 打桩，跑完整测试套件）
量了一遍，结果是 ``config.yaml`` 里有 **45 个键没有任何读取点**：

    server.workers/reload        paths.*（6 个）        chunking.*（10 个）
    embedding.*（4 个）          reranker.*（4 个）      vectorstore.*（3 个）
    retrieval.*（7 个）          hybrid_search.*（4 个） llm.streaming
    supported_extensions         cache.enabled/max_*    logging.*（3 个）

而死键**比没有这个键更糟**：它让运维以为改这里有用，于是「配置改了没反应」
变成一件无法排查的事。

## 两条判据

1. **正向**：配置里出现的每一个键，都必须在下面的 ``CONSUMED`` 注册表里。
   没登记 = 没人读 = 死配置，红。
2. **反向**：注册表里的每一条，其声明的消费文件里必须真的能找到那个键名
   （作为字符串字面量）。找不到 = 消费方被删了/改名了，而注册表还在
   替它作证 —— **注册表腐烂**比没有注册表更危险，因为它看上去是对的。

反向那一半是本轮新增的：老的守卫只有正向，于是「注册表里写着某处会读、
其实早就不读了」这件事没人管。
"""

import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent))

ROOT = Path(__file__).parent.parent
CONFIG_FILES = ("config.yaml", "config/config_enterprise.yaml")


# --------------------------------------------------------------------------
# 消费注册表：键 → 读它的文件
#
# **只登记代码真的会读的键。** 加键之前先问一句「改大改小，谁会变？」——
# 答不上来就不该出现在配置文件里。
#
# 粒度是**叶子**而不是段：``auth`` 段被读成 dict，但真正取出来的只有下面
# 那 8 个叶子；只登记 ``auth`` 会掩盖「往 auth 段里加了个没人读的键」
# （第 29 轮的 ``account_state_ttl_seconds`` 就是这么被查出来的）。
# --------------------------------------------------------------------------
CONSUMED: dict[str, tuple[str, ...]] = {
    # ---- 服务 ----
    "server.host": ("app/main.py",),
    "server.port": ("app/main.py",),
    # ---- 数据库（第 31 轮）----
    # 修前这个键是**幽灵键**：``app/core/database.py`` 读它，
    # 而没有任何配置文件写过它，于是永远退回硬编码的 ``data/app.db``
    # （该文件从来不存在）。现在它是 ``resolve_database_url()`` 的中间优先级。
    "database.url": ("app/core/database.py",),
    # ---- 向量库连接（第 133 轮）----
    # 消费方：vectorstore_target()。mode 换连接方式（local 目录 / http 共享
    # 服务），host/port/ssl 换远程目标。多副本必须 http，理由见 config.yaml。
    "vectorstore.mode": ("app/core/vectorstore_settings.py",),
    "vectorstore.host": ("app/core/vectorstore_settings.py",),
    "vectorstore.port": ("app/core/vectorstore_settings.py",),
    "vectorstore.ssl": ("app/core/vectorstore_settings.py",),
    # ---- 入库任务队列（第 149 轮）----
    # 消费方：ingest_settings()。mode 决定任务在请求进程内跑完还是留给独立
    # worker；max_attempts/stale_seconds/poll_interval_seconds 分别控制重试
    # 上限、僵尸回收阈值与空闲轮询间隔。AF_INGEST_MODE 可覆盖 mode。
    "ingest.mode": ("app/services/ingest_queue.py",),
    "ingest.max_attempts": ("app/services/ingest_queue.py",),
    "ingest.stale_seconds": ("app/services/ingest_queue.py",),
    "ingest.poll_interval_seconds": ("app/services/ingest_queue.py",),
    # ---- 大模型 ----
    "llm.provider": ("app/core/llm_factory.py",),
    "llm.model": ("app/core/llm_factory.py",),
    "llm.api_key": ("app/core/llm_factory.py",),
    "llm.temperature": ("app/core/llm_factory.py",),
    "llm.max_tokens": ("app/core/llm_factory.py",),
    # 第 129 轮：模型调用熔断（app/runtime/llm.py 的 _breaker() 每次调用都会读）。
    "llm.circuit_breaker.enabled": ("app/runtime/llm.py",),
    "llm.circuit_breaker.failure_threshold": ("app/runtime/llm.py",),
    "llm.circuit_breaker.success_threshold": ("app/runtime/llm.py",),
    "llm.circuit_breaker.timeout_seconds": ("app/runtime/llm.py",),
    "llm.circuit_breaker.half_open_max_calls": ("app/runtime/llm.py",),
    # ---- 缓存 ----
    "cache.redis_url": ("app/core/cache.py",),
    "cache.max_size": ("app/core/cache.py",),
    # ---- 支持的文档格式（唯一权威源）----
    "supported_extensions": ("app/core/supported_formats.py",),
    # ---- 限流 ----
    "rate_limit.enabled": ("app/middleware/rate_limit.py",),
    "rate_limit.global.max_requests": ("app/middleware/rate_limit.py",),
    "rate_limit.global.window_seconds": ("app/middleware/rate_limit.py",),
    "rate_limit.api.max_requests": ("app/middleware/rate_limit.py",),
    "rate_limit.api.window_seconds": ("app/middleware/rate_limit.py",),
    "rate_limit.auth.max_requests": ("app/middleware/rate_limit.py",),
    "rate_limit.auth.window_seconds": ("app/middleware/rate_limit.py",),
    "rate_limit.stream.max_requests": ("app/middleware/rate_limit.py",),
    "rate_limit.stream.window_seconds": ("app/middleware/rate_limit.py",),
    "rate_limit.exempt_paths": ("app/middleware/rate_limit.py",),
    "rate_limit.exempt_prefixes": ("app/middleware/rate_limit.py",),
    # 第 124 轮：副本数。计数器是进程内的，不摊就会随副本数放大（实测 2 副本 0 个 429）。
    "rate_limit.replicas": ("app/middleware/rate_limit.py",),
    # ---- 鉴权 ----
    "auth.enabled": ("app/core/auth.py",),
    "auth.secret_key": ("app/core/auth.py",),
    "auth.algorithm": ("app/core/auth.py",),
    "auth.expire_minutes": ("app/core/auth.py",),
    "auth.account_state_ttl_seconds": ("app/core/auth.py",),
    # 第 144 轮：图形验证码。两个键都由 `app/core/captcha.py` 用点号路径读；
    # 第 144 轮加配置时漏了登记 —— 全量套件到第 145 轮才跑，一跑就红。
    "auth.captcha.enabled": ("app/core/captcha.py",),
    "auth.captcha.ttl_seconds": ("app/core/captcha.py",),
    "auth.public_paths": ("app/middleware/auth.py",),
    "auth.public_prefixes": ("app/middleware/auth.py",),
    "auth.blocked_paths": ("app/middleware/auth.py",),
    # ---- 日志（第 30 轮接线）----
    "logging.level": ("app/core/logger.py",),
    "logging.format": ("app/core/logger.py",),
    # 第 124 轮：日志目录。多副本同机共用一份目录时，轮转会被对方握着
    # （实测每条日志重试一次轮转并抛 WinError 32，合并吞吐 174→117 rps）。
    "logging.dir": ("app/core/logger.py",),
    "logging.date_format": ("app/core/logger.py",),
    # ---- 回收站（第 57 轮）----
    # 消费方：TrashService.retention_days()；改大改小 = 过期条目存活时长变化。
    # <=0 表示永久保留（不做自动清理）。
    "trash.retention_days": ("app/services/trash_service.py",),
}


def _flatten(node, prefix=""):
    out = []
    if isinstance(node, dict):
        for k, v in node.items():
            path = f"{prefix}{k}"
            out.append(path)
            out.extend(_flatten(v, path + "."))
    return out


def _keys_of(path):
    data = yaml.safe_load((ROOT / path).read_text(encoding="utf-8")) or {}
    return _flatten(data)


def _reader_present(file_rel, name):
    """文件里是否**在读取位置**出现了这个名字（而不是仅仅提到它）。

    判据（任一命中即可）：
      - ``get_config("name")`` / ``get_config_section("name")`` —— 点号路径直接读；
      - ``x.get("name")`` —— 段内叶子；
      - ``x["name"]``。

    **第 87 轮修**：原先只查「出现过 ``"name"`` 字面量」，那太松 ——
    ``logger.py`` 里把值**写出去**的字典键 ``"date_format": ...`` 也算「出现」，
    于是「``section.get("date_format")`` 被删掉」这件事被盖过去，
    注册表腐烂了守卫还替它作证（M249 正是这样一直「未被抓住」）。
    """
    text = (ROOT / file_rel).read_text(encoding="utf-8")
    lit = re.escape(name)
    pattern = (
        r"(?:get_config|get_config_section)\s*\(\s*[\"']" + lit + r"[\"']"
        r"|\.get\s*\(\s*[\"']" + lit + r"[\"']"
        r"|\[\s*[\"']" + lit + r"[\"']\s*\]"
    )
    return bool(re.search(pattern, text))


def _consumer_reads(file_rel, key):
    """消费方是否真的读了这个键。

    两种读法都算：
      - **点号路径**：``get_config("server.host")`` —— 字面量是整个路径；
      - **段内叶子**：``section.get("enabled")`` —— 字面量是最后一段。

    少了前一种，所有「用点号路径读」的键都会被误判成「注册表腐烂」，
    而修法会变成「把守卫放宽」—— 那就白写了。

    第 87 轮：从「出现过字面量」收紧成「出现在**读取位置**」
    （见 :func:`_reader_present`）。
    """
    leaf = key.split(".")[-1]
    return _reader_present(file_rel, key) or _reader_present(file_rel, leaf)


# --------------------------------------------------------------------------
# 1. 正向：配置里的每个键都在注册表里
# --------------------------------------------------------------------------


class TestNoKeyWithoutAConsumer:
    @pytest.mark.parametrize("path", CONFIG_FILES)
    def test_every_key_is_registered(self, path):
        """每个键要么自己登记了，要么**有登记过的子孙**。

        中间节点（``server`` / ``rate_limit.global``）只是容器，登记它们
        没有信息量 —— 真正要守住的是**叶子**：叶子没人读，就是死配置。
        """
        keys = _keys_of(path)
        unknown = [
            k
            for k in keys
            if k not in CONSUMED and not any(c.startswith(k + ".") for c in CONSUMED)
        ]
        assert not unknown, (
            f"{path} 里有**没有任何消费方**的键：\n  "
            + "\n  ".join(unknown)
            + "\n要么删掉它，要么把它接上（并在 CONSUMED 里登记）。\n"
            "判据：改大改小，谁会变？答不上来就是死配置。"
        )

    def test_every_registered_key_exists_in_some_config_file(self):
        """反向的第三条：注册表里的键必须真的写在某个配置文件里。

        只写代码不写配置是允许的（靠默认值），但那说明**这个键根本没有
        可配置的入口** —— 要么补进配置，要么从注册表里删掉，
        免得注册表慢慢变成一份「我们以为能配的东西」的清单。
        """
        declared = set(_keys_of("config.yaml")) | set(_keys_of("config/config_enterprise.yaml"))
        orphans = [k for k in CONSUMED if k not in declared]
        assert not orphans, (
            f"这些键登记在消费注册表里，却没有任何配置文件声明它们：{orphans}\n"
            "要么把它们写进 config.yaml，要么从注册表里删掉。"
        )

    def test_the_registry_is_not_trivially_empty(self):
        """守卫自己也要被守住：注册表空掉时上面的用例会全绿。"""
        assert len(CONSUMED) >= 25

    def test_both_files_are_actually_read(self):
        """两个文件都要真的被扫到（路径写错会让参数化静默变成 0 个用例）。"""
        for rel in CONFIG_FILES:
            assert (ROOT / rel).exists(), f"{rel} 不存在"
            assert _keys_of(rel), f"{rel} 解析出来是空的"


# --------------------------------------------------------------------------
# 2. 反向：注册表里的每条都必须真的有人在读
# --------------------------------------------------------------------------


class TestTheRegistryHasNotRotted:
    @pytest.mark.parametrize("key", sorted(CONSUMED))
    def test_the_declared_consumer_really_reads_it(self, key):
        consumers = CONSUMED[key]
        for rel in consumers:
            assert (ROOT / rel).exists(), f"{key} 声明的消费方 {rel} 不存在了"
        assert any(_consumer_reads(rel, key) for rel in consumers), (
            f"注册表说 {consumers} 会读 {key}，但在那里找不到这个键 —— "
            "消费方被删了或改名了，而注册表还在替它作证"
        )


# --------------------------------------------------------------------------
# 3. 已删段落不许悄悄回来
# --------------------------------------------------------------------------


# 第 30 轮删掉的段落。它们当初看上去都像「能配」，实际没有任何读取点。
# 写在这里是为了让「有人又把它们加回来」变成一条明确的失败，
# 而不是又一次静默的「配了没用」。
REMOVED_SECTIONS = {
    "config.yaml": [
        "embedding",   # 向量模型已迁到「模型配置」页（DB）
        "reranker",    # 没有本地重排模型；重排是按次请求选的策略
        # 第 133 轮：vectorstore 段重新有了读取方（多副本连同一台 Chroma
        # 服务），四个键都登记在 CONSUMED 里，从这里移出。
        "chunking",    # 分块参数是每个知识库自己的字段
        "retrieval",   # 检索参数按次请求传
        "hybrid_search",  # 混合权重同上
        "paths",       # 路径由项目根推导
        # 第 118 轮：第二条智能体栈整簇删除（QAService / AgentCoordinator /
        # AgentRouter 与三个 /api/agents/routing/* 端点），这段配置失去唯一读取方。
        "multi_agent",
    ],
}


class TestRemovedSectionsStayRemoved:
    @pytest.mark.parametrize("rel", sorted(REMOVED_SECTIONS))
    def test_they_are_gone(self, rel):
        data = yaml.safe_load((ROOT / rel).read_text(encoding="utf-8")) or {}
        back = [s for s in REMOVED_SECTIONS[rel] if s in data]
        assert not back, (
            f"{rel} 里又出现了这些段落：{back}\n"
            "它们没有任何读取点 —— 要么先把它接上（并在 CONSUMED 里登记），"
            "要么别加回来。"
        )

    def test_the_reasons_are_recorded_in_the_file(self):
        """删掉的东西**必须留下「它去哪了」的说明**。

        直接删掉一段配置，下一个人只会重新写一遍（而且更可能写错）。
        本项目的做法是：删键 + 在文件里写清真实归属。
        """
        text = (ROOT / "config.yaml").read_text(encoding="utf-8")
        for token in ("multi_agent.*", "embedding.*", "reranker.*", "chunking.*", "paths.*"):
            assert token in text, f"config.yaml 里没有说明 {token} 去哪了"

    def test_the_enterprise_file_says_it_is_not_loaded(self):
        """``config/config_enterprise.yaml`` **不被任何代码加载**（第 23 轮登记）。

        不说清楚的话，运维照着它改、然后困惑于「为什么没反应」——
        这正是本轮要消灭的那类困惑。文件头必须明写。
        """
        text = (ROOT / "config/config_enterprise.yaml").read_text(encoding="utf-8")
        assert "本文件不会被加载" in text or "没有任何代码加载本文件" in text
        assert "config.yaml" in text


# --------------------------------------------------------------------------
# 4. 配置里出现的键必须被中间件/工厂真正读取（沿用的老判据，扩展到全文件）
# --------------------------------------------------------------------------


class TestTheConfigIsLoadedAtAll:
    def test_the_shipped_config_is_the_one_that_gets_loaded(self):
        """加载路径必须指向仓库根的那个 ``config.yaml``。

        第 23 轮踩过：``load()`` 从来没有被调用过，于是
        ``ConfigFactory._config`` 一直是空字典，**整份 config.yaml 是死配置**
        而没有任何报错。这条守卫把「加载的是哪个文件」钉住。
        """
        from app.core.config import _DEFAULT_CONFIG_PATH

        assert Path(_DEFAULT_CONFIG_PATH) == ROOT / "config.yaml"

    def test_set_before_the_first_read_is_not_discarded(self, monkeypatch):
        """``ConfigFactory.set`` 必须先 ``_ensure_loaded()``（第 30 轮）。

        修之前少这一步：``set`` 往空的 ``_config`` 里写，紧接着第一次 ``get``
        触发惰性加载、把整个 ``_config`` 换成文件内容 —— 刚写进去的值**不见了**，
        而且没有任何报错。

        历史调用方：``QAService.update_routing_config`` 先 ``set`` 四个键再
        ``get_section``（第 118 轮随第二条智能体栈删除）。行为本身仍须成立：
        任何先写后读的配置入口都会踩到同一个坑。

        **必须 patch 类属性**（第 31 轮）。早先这里写的是
        ``factory._config = {}`` / ``factory._config = saved`` —— 那是往
        **实例**上写，会在单例上留下一个永久的影子属性。此后
        ``ConfigFactory._config``（类）与 ``ConfigFactory()._config``（实例）
        指向两个不同的字典，于是**别的用例单独跑绿、整套跑红**。
        这个泄漏当时真的把第 31 轮的三条新用例打红了。
        """
        from app.core.config import ConfigFactory

        monkeypatch.setattr(ConfigFactory, "_config", {}, raising=False)
        monkeypatch.setattr(ConfigFactory, "_loaded", False, raising=False)

        factory = ConfigFactory()
        factory.set("r30.probe", "written-before-first-read")
        assert factory.get("r30.probe") == "written-before-first-read"
