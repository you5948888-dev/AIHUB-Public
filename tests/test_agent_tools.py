"""第 11 轮：「智能体编排」页的守卫。

本轮走查查出的是**一整条静默失败链**——从界面勾选一路到运行时执行，
中间任何一环都没留下痕迹，用户只能看到「智能体不调用工具」。

===========  ==========================================================
G54          「可挂载工具」是一份写死的 6 个名字，其中 4 个在真实
             注册表里根本不存在（knowledge_search / summarize /
             translate / current_time），而真实注册表里的 9 个工具
             又有 5 个界面上根本选不到
G55          `_tool_catalog()` 从 `..runtime.tools` 导入 `ToolRegistry`，
             该模块没有这个名字；即便导入对了，`list_names()` 也不存在
             —— 于是**每一次**都静默走到写死清单
G56          运行时按名取工具取不到就丢弃，一条日志都没有
G57          前端按 chip 的 `textContent` 收集勾选，显示文本一变就写错数据
G58          已保存、但注册表里已不存在的工具名在界面上完全不可见
G59          多智能体不渲染工具/技能/知识库/提示词，却一个字都不解释
G60          走查脚本量 `#view`（全站根本没有这个元素）→ 静默降级成
             `document.body`，度量值毫无意义，误导了一整轮排查
===========  ==========================================================
"""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

ROOT = Path(__file__).parent.parent
INDEX = ROOT / "templates" / "index.html"
WALK = ROOT / "scripts" / "verify_ui_walk.py"
MODELS_VERIFY = ROOT / "scripts" / "verify_ui_models.py"


@pytest.fixture(scope="module")
def index_src():
    return INDEX.read_text(encoding="utf-8")


def _code_only(text: str) -> str:
    """剥掉 JS 注释，避免守到注释里的旧代码。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", text)


def _agents_region(code: str) -> str:
    """只截取智能体页那一段（registerPage('agents' → 下一页）。

    在整个文件里搜字符串会误伤别的页面。智能体页的脚本挂在
    ``registerPage('agents', …)`` 之后，到 ``registerPage('workflows'`` 为止。
    """
    start = code.index("registerPage('agents'")
    end = code.find("registerPage('workflows'", start)
    return code[start : end if end > 0 else len(code)]


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """独立临时库的测试客户端（与 test_tracing_page.py 同一套路）。"""
    import os

    db_path = tmp_path_factory.mktemp("agent_tools_db") / "agent_tools.db"
    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c

    if old_url is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = old_url


def _seed_custom_tools():
    """放两个自定义工具：一个启用、一个停用。"""
    from app.core.database import DatabaseFactory
    from app.models import CustomTool

    with DatabaseFactory.session_scope() as s:
        s.query(CustomTool).delete()
        s.add(
            CustomTool(
                name="walk_custom_enabled",
                description="走查用自定义工具（启用）",
                tool_type="template",
                parameters_json=json.dumps([{"name": "topic", "type": "string", "required": True}]),
                config_json=json.dumps({"template": "关于 {{topic}} 的一句话"}),
                enabled=1,
            )
        )
        s.add(
            CustomTool(
                name="walk_custom_disabled",
                description="走查用自定义工具（停用）",
                tool_type="template",
                parameters_json=json.dumps([{"name": "topic", "type": "string", "required": True}]),
                config_json=json.dumps({"template": "关于 {{topic}} 的一句话"}),
                enabled=0,
            )
        )


# --------------------------------------------------------------------------- #
# G54 / G55：工具清单必须来自真实注册表
# --------------------------------------------------------------------------- #
class TestToolCatalogIsReal:
    def test_every_offered_name_actually_exists(self, client):
        """**本轮最核心的一条。** 界面给出的每个工具名，运行时都取得到。

        取不到的名字会被原样存进 Agent.tools，运行时静默跳过——
        用户勾了等于没勾。
        """
        from app.api.agent_api import _tool_catalog
        from app.models import CustomTool
        from app.tools.base import ToolRegistry
        from app.core.database import DatabaseFactory

        _seed_custom_tools()
        tools, err = _tool_catalog()
        assert err is None, f"读取工具清单失败：{err}"
        assert tools, "工具清单为空"

        with DatabaseFactory.session_scope() as s:
            custom = {r.name for r in s.query(CustomTool).filter(CustomTool.enabled == 1).all()}

        missing = [
            t["name"]
            for t in tools
            if ToolRegistry.get_tool(t["name"]) is None and t["name"] not in custom
        ]
        assert not missing, f"界面提供的这些工具名既不在注册表、也不是启用的自定义工具：{missing}"

    def test_builtin_part_matches_registry_exactly(self, client):
        """内置部分要与注册表一一对应，既不凭空多、也不无故少。"""
        from app.api.agent_api import _tool_catalog
        from app.tools.base import ToolRegistry

        tools, _ = _tool_catalog()
        offered = {t["name"] for t in tools if t.get("source") == "builtin"}
        real = set(ToolRegistry.get_all_tools().keys())
        assert offered == real, f"界面少给了 {real - offered}；多给了 {offered - real}"

    def test_custom_tools_are_offered(self, client):
        """**自定义工具必须挂得上智能体。**

        它能建、能测、能在「工具市场」里看到，却不出现在智能体页——
        这是「有能力、没入口」。本轮之前 `load_custom_tools()` 一个调用方都没有。
        """
        from app.api.agent_api import _tool_catalog

        _seed_custom_tools()
        tools, _ = _tool_catalog()
        offered = {t["name"] for t in tools}
        assert "walk_custom_enabled" in offered, "启用的自定义工具没有出现在可挂载清单里"
        assert "walk_custom_disabled" not in offered, "已停用的自定义工具不该出现在可挂载清单里"

    def test_custom_tool_can_be_loaded_at_runtime(self, client):
        """清单里给得出名字，运行时就必须真的取得到。"""
        from app.agents.runner import _build_tool_registry

        _seed_custom_tools()
        registry, schemas = _build_tool_registry(
            {"id": 1, "tools": ["calculator", "walk_custom_enabled"], "skills": []}
        )
        assert registry.get_tool("calculator") is not None, "内置工具没挂上"
        assert registry.get_tool("walk_custom_enabled") is not None, "自定义工具挂不上"
        assert any(s["function"]["name"] == "walk_custom_enabled" for s in schemas), "schema 里没有自定义工具"

    def test_load_custom_tools_has_a_caller(self):
        """`load_custom_tools()` 不许再是死代码。"""
        runner = (ROOT / "app" / "agents" / "runner.py").read_text(encoding="utf-8")
        assert "load_custom_tools" in runner, "运行时没有加载自定义工具（它又变成死代码了）"

    def test_the_old_fake_names_are_gone(self, client):
        """写死清单里的那 4 个假名字不许再出现在任何返回里。"""
        from app.api.agent_api import _tool_catalog

        tools, _ = _tool_catalog()
        offered = {t["name"] for t in tools}
        for fake in ("knowledge_search", "summarize", "translate", "current_time"):
            assert fake not in offered, f"又出现了注册表里不存在的工具名 {fake}"

    def test_catalog_is_not_hardcoded_in_source(self):
        """源码里不许再留一份写死的工具清单。

        写死的清单与注册表一定会分叉——这次就是分叉成了 4/6 全错。
        """
        src = (ROOT / "app" / "api" / "agent_api.py").read_text(encoding="utf-8")
        assert "list_names" not in src, "又在调不存在的 list_names()"
        for fake in ("knowledge_search", "current_time"):
            assert fake not in src, f"写死的工具名 {fake} 又回来了"

    def test_wrong_import_path_is_not_back(self):
        """`..runtime.tools` 里没有 ToolRegistry，导入必然失败。"""
        src = (ROOT / "app" / "api" / "agent_api.py").read_text(encoding="utf-8")
        assert "from ..runtime.tools import ToolRegistry" not in src, "导入路径又写错了"

    def test_fails_closed_when_registry_unreadable(self, client, monkeypatch):
        """读不出来时返回空清单 + 原因，**不许编一份看起来合理的清单**。"""
        from app.api import agent_api
        from app.tools.base import ToolRegistry

        def boom():
            raise RuntimeError("注册表炸了")

        monkeypatch.setattr(ToolRegistry, "get_all_tools", staticmethod(boom))
        tools, err = agent_api._tool_catalog()
        assert tools == [], "读不出来时编了清单——用户会勾到不存在的工具"
        assert err and "注册表炸了" in err, "没有把失败原因带出来"


class TestMetaExposesToolError:
    def test_meta_has_tools_error_field(self, client, monkeypatch):
        """接口要把「读不出来」如实报给前端，而不是只给一个空数组。"""
        from app.api import agent_api

        monkeypatch.setattr(agent_api, "_tool_catalog", lambda: ([], "注册表炸了"))
        resp = client.get("/api/agents/meta")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["tools_error"] == "注册表炸了"
        assert data["tools"] == []

    def test_meta_tools_are_all_loadable(self, client):
        """**端到端**：接口给出的每个工具名，运行时都真的挂得上。

        比只查注册表更强——自定义工具不在注册表里，却能挂上。
        这一条把「界面能勾」和「运行时能调」焊在一起。
        """
        from app.agents.runner import _build_tool_registry

        resp = client.get("/api/agents/meta")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["tools_error"] is None
        names = [t["name"] for t in data["tools"]]
        assert names, "接口没给出任何工具"

        registry, _schemas = _build_tool_registry({"id": 1, "tools": names, "skills": []})
        unloadable = [n for n in names if registry.get_tool(n) is None]
        assert not unloadable, f"接口给了这些工具，运行时却挂不上：{unloadable}"


# --------------------------------------------------------------------------- #
# G56：运行时取不到工具必须留痕
# --------------------------------------------------------------------------- #
class TestRunnerLogsMissingTools:
    def test_missing_tool_names_are_logged(self, caplog):
        """勾了不存在的工具，运行时必须留下可排查的日志。"""
        import logging

        from app.agents.runner import _build_tool_registry

        with caplog.at_level(logging.WARNING, logger="app.agents.runner"):
            registry, _schemas = _build_tool_registry(
                {"id": 7, "tools": ["calculator", "根本不存在的工具"], "skills": []}
            )

        assert registry.get_tool("calculator") is not None, "存在的工具应当被挂上"
        assert registry.get_tool("根本不存在的工具") is None
        messages = [r.getMessage() for r in caplog.records]
        assert any("根本不存在的工具" in m for m in messages), "取不到工具却没有任何日志"
        assert any("已跳过" in m for m in messages), "日志没说清工具被跳过了"

    def test_no_bare_silent_skip(self):
        """源码里不许再出现「取不到就 `if tool is not None` 悄悄丢掉」。"""
        src = (ROOT / "app" / "agents" / "runner.py").read_text(encoding="utf-8")
        assert "missing" in src, "没有收集缺失的工具名"
        assert "已跳过" in src, "缺失的工具名没有进日志"


# --------------------------------------------------------------------------- #
# G57 / G58：前端 chip
# --------------------------------------------------------------------------- #
class TestAgentChips:
    def test_chips_carry_data_name(self, index_src):
        """G57：勾选要按 data-name 收集，不能依赖显示文本。"""
        code = _code_only(index_src)
        region = _agents_region(code)
        assert 'data-name="${esc(t.name)}"' in region, "工具 chip 没有 data-name"
        assert 'data-name="${esc(s.name)}"' in region, "技能 chip 没有 data-name"

    def test_collect_uses_dataset_name(self, index_src):
        code = _code_only(index_src)
        region = _agents_region(code)
        assert "el.dataset.name" in region, "收集勾选时仍按显示文本取名字"

    def test_no_second_chip_collector(self, index_src):
        """不许留第二份 chip 收集实现——两条路径迟早分叉。"""
        code = _code_only(index_src)
        assert "function agChips(" not in code, "agChips() 又回来了（重复实现）"

    def test_stale_tool_names_are_surfaced(self, index_src):
        """G58：已保存但注册表里没有的工具名，必须显式标出来。"""
        code = _code_only(index_src)
        region = _agents_region(code)
        # 必须真的拿注册表清单去筛，而不是只留一个叫 staleTools 的变量：
        # 改成 `staleTools=[]` 的话，失效的工具名照样不显示。
        assert (
            "staleTools=(a.tools||[]).filter(n=>!toolList.some(t=>t.name===n))" in region
        ), "没有真的从注册表清单里挑出失效的工具名"
        assert "已失效" in region, "失效的工具名没有提示文案"
        assert "运行时会跳过" in region, "没有说清失效的后果"

    def test_tool_catalog_failure_is_shown_with_reason(self, index_src):
        """清单读不出来时要说原因 + 给重试，不能冒充「暂无可用工具」。"""
        code = _code_only(index_src)
        region = _agents_region(code)
        assert "agToolsErr" in region, "没有处理工具清单读取失败"
        assert "tools_error" in region, "没有消费后端的 tools_error"
        assert "工具清单读取失败" in region, "没有把原因显示出来"

    def test_empty_state_says_registry_not_system(self, index_src):
        """空态文案要指向真实原因（注册表里没有），不是含糊的「暂无」。"""
        code = _code_only(index_src)
        region = _agents_region(code)
        assert "注册表里暂无工具" in region, "空态文案仍然含糊"


# --------------------------------------------------------------------------- #
# G59：多智能体不渲染那些区块，必须解释
# --------------------------------------------------------------------------- #
class TestMultiAgentExplainsItself:
    def test_multi_agent_has_an_explanation(self, index_src):
        code = _code_only(index_src)
        region = _agents_region(code)
        assert "多智能体自己不出模型请求" in region, "多智能体没有解释为什么没有工具/知识库区块"
        assert "不是功能缺失" in region, "没有明说这是设计而非缺陷"

    def test_multi_really_does_not_use_its_own_tools(self):
        """说明得是**真的**：run_multi 只用成员的模型/提示词/知识库。

        若哪天运行时开始用协调者自己的工具，这句说明就成了假话——
        那时应当改成渲染勾选区，而不是继续写着。
        """
        src = (ROOT / "app" / "agents" / "runner.py").read_text(encoding="utf-8")
        start = src.index("async def run_multi")
        end = src.index("async def run(", start) if "async def run(" in src[start:] else len(src)
        body = src[start:end]
        assert '"tools"' not in body and "get(\"tools\")" not in body, "run_multi 开始用协调者自己的工具了，说明需要改"


# --------------------------------------------------------------------------- #
# 第 114 轮 W1：工具市场的「安装 / 卸载」必须有落点
#
# 改之前的形态：`installed` 写死 True，`install_tool()` / `uninstall_tool()`
# 只翻进程内存里的一个字典位，**没有任何读取方**，重启即失效——
# 界面点了「卸载」，工具照旧进 schema、照旧能被智能体调用。
# 现在装卸都写 `CustomTool.enabled`，而运行器加载自定义工具时
# 正是按这个标志过滤（`app/tools/custom_tool.py:load_custom_tools`）。
# --------------------------------------------------------------------------- #
def _market_map(client):
    resp = client.get("/api/marketplace")
    assert resp.status_code == 200, resp.text
    items = resp.json()["data"]
    assert items, "工具市场没有任何条目"
    return {t["id"]: t for t in items}


class TestMarketplaceStateIsReal:
    def test_installed_flag_is_the_db_enabled_flag(self, client):
        """市场里的「已安装」读的是库里的 enabled，不是写死的 True。"""
        _seed_custom_tools()
        market = _market_map(client)
        assert market["walk_custom_enabled"]["installed"] is True
        assert market["walk_custom_disabled"]["installed"] is False, "已停用的工具在市场里仍显示已安装"
        assert market["walk_custom_enabled"]["uninstallable"] is True

    def test_builtin_tools_are_offered_but_not_uninstallable(self, client):
        """内置工具是代码：能出现在目录里，但没有装卸语义。"""
        market = _market_map(client)
        builtins = [t for t in market.values() if t["category"] == "builtin"]
        assert builtins, "目录里没有内置工具"
        for t in builtins:
            assert t["installed"] is True
            assert t["uninstallable"] is False, f"内置工具 {t['id']} 被标成可卸载"

    def test_uninstalling_a_builtin_tool_is_refused_with_directions(self, client):
        """对内置工具点「卸载」→ 400，并说清去哪儿停用。"""
        resp = client.post("/api/marketplace/uninstall", json={"tool_id": "calculator"})
        assert resp.status_code == 400, f"卸载内置工具居然成功了：{resp.status_code} {resp.text}"
        assert "内置工具" in resp.text, "没有说明为什么不能卸载"
        assert "智能体配置" in resp.text, "没有给出「该去哪儿不用它」的出路"

    def test_uninstall_actually_removes_the_tool_from_runtime(self, client):
        """**端到端**：卸载之后运行器真的取不到它，安装回来又取得到。

        只查接口的返回值守不住这次缺陷——接口一直返回 success，
        变的是那个没人读的内存位。这里断言的是**下游消费方**的可见结果。
        """
        from app.tools.custom_tool import load_custom_tools

        def loaded():
            return {a.name for a in load_custom_tools()}

        _seed_custom_tools()
        assert "walk_custom_enabled" in loaded()

        resp = client.post("/api/marketplace/uninstall", json={"tool_id": "walk_custom_enabled"})
        assert resp.status_code == 200, resp.text
        assert "walk_custom_enabled" not in loaded(), "卸载后运行器仍在加载它"

        resp = client.post("/api/marketplace/install", json={"tool_id": "walk_custom_enabled"})
        assert resp.status_code == 200, resp.text
        assert "walk_custom_enabled" in loaded(), "安装后运行器仍取不到它"

    def test_unknown_tool_id_is_not_reported_as_builtin(self, client):
        """库里没有、目录里也没有 → 404，不许走「内置工具」那条 400。"""
        resp = client.post("/api/marketplace/uninstall", json={"tool_id": "根本没有这个工具"})
        assert resp.status_code == 404, resp.text

    def test_empty_tool_id_is_rejected(self, client):
        resp = client.post("/api/marketplace/install", json={"tool_id": "   "})
        assert resp.status_code == 400, resp.text

    def test_marketplace_is_built_fresh_each_request(self, client):
        """不许再留进程级单例目录——新建的自定义工具会永远不出现在市场里。"""
        src = (ROOT / "app" / "api" / "tools_api.py").read_text(encoding="utf-8")
        assert "global _marketplace" not in src, "目录又变成了进程级单例（会老化、看不见新建的工具）"

    def test_the_in_memory_toggle_apis_are_gone(self):
        """目录类里不许再有「翻内存标志位」的 install/uninstall。"""
        src = (ROOT / "app" / "tools" / "marketplace.py").read_text(encoding="utf-8")
        assert "def install_tool" not in src, "install_tool() 只翻内存位，谁都不读"
        assert "def uninstall_tool" not in src, "uninstall_tool() 只翻内存位，谁都不读"

    def test_ui_gates_the_uninstall_button_on_uninstallable(self, index_src):
        """界面不许给内置工具渲染卸载按钮，也不许把已停用显示成已安装。

        断言绑在**按钮那一支**上，而不是「代码里有没有 t.uninstallable?」——
        徽标那一支也用了同一个条件，只查条件名会放过「按钮脱离门控」这个变异
        （第 114 轮 M656 实测到）。

        第 138 轮：安装/卸载打的是 `POST /api/marketplace/{install,uninstall}`，
        这两个接口要求管理员。普通用户看得到市场、点不动按钮 = 一次 403，
        所以按钮那一支还要 `&&afIsAdmin()`；徽标（已安装/已停用）是状态展示，
        对所有登录用户照旧可见。
        """
        start = index_src.index("function renderMarket(")
        region = index_src[start : start + 1200]
        assert "t.uninstallable&&afIsAdmin()?(t.installed?`<button" in region, (
            "卸载/安装按钮没有挂在「可卸载 × 是管理员」两支条件下"
        )
        assert "内置 · 随代码" in region, "内置工具没有如实标注"
        assert "t.installed?'已安装':'已停用'" in region, "已停用与已安装渲染成同一个样子"



# --------------------------------------------------------------------------- #
# G60：走查工具自己不许静默降级
# --------------------------------------------------------------------------- #
class TestWalkToolDoesNotLie:
    def test_walk_measures_the_real_container(self):
        src = WALK.read_text(encoding="utf-8")
        assert "getElementById('content')" in src, "走查没有量真正的正文容器 #content"

    def test_walk_does_not_fall_back_to_body(self):
        """取不到正文容器时必须报错，不许换成 body 来量。

        `#view` 在全站根本不存在，原来的 `querySelector('#view') || document.body`
        于是每次都静默量 body——body 里混着导航与会话侧栏，长度随当前页漂移，
        得出的「chars=314」完全是噪声，却让人以为页面没渲染。
        """
        src = WALK.read_text(encoding="utf-8")
        assert "document.querySelector('#view')" not in src, "还在用不存在的 #view 选择器"
        assert "|| document.body" not in src, "仍在静默降级到 body"
        assert "度量已中止" in src, "取不到容器时没有报错"


# --------------------------------------------------------------------------- #
class TestVerifyToolDoesNotRace:
    """验收脚本不能与产品代码赛跑。

    第 16 轮实测到的抖动：「清单加载失败时给出失败原因」3 次里错 2 次。
    根因不是环境抖动，而是脚本只等了 ``mdMsg === ''`` 这个**中间信号**，
    而 ``mdProbeAll()`` 在那之后还有一次 ``await mdLoad()``。请求顺序实测为：

        REQ  /api/models/endpoints   ← mdProbeAll 收尾的那一次
        MARK 已挂上 500 拦截
        REQ  /api/models/endpoints   ← 脚本自己触发的失败加载
        RES  500 …                   ← 错误提示先渲染
        RES  200 …                   ← 成功响应后到，把错误提示**覆盖**掉

    于是用例时绿时红。判据：**断言「失败态」之前，必须确认没有任何在途的
    成功请求会覆盖它**——所以触发 async 函数要等它整个结束（``run_and_wait``），
    既不能只等中间 DOM 信号，也不能靠 ``wait_for_timeout`` 猜时长。

    （「测试超时/抖动」不等于「环境抖动」——先做对照实验再下结论。）
    """

    def test_async_triggers_are_awaited_not_raced(self):
        src = MODELS_VERIFY.read_text(encoding="utf-8")
        assert "def run_and_wait(" in src, "验收脚本缺少「等整个结束」的助手"
        for good in (
            'run_and_wait("mdProbeAll()"',
            'run_and_wait("mdProbe(\'text\')"',
            'run_and_wait("mdLoad()")',
            'run_and_wait("loadProviders()")',
        ):
            assert good in src, f"缺少「等整个结束」的调用：{good}"

    def test_no_fire_and_forget_trigger_remains(self):
        src = MODELS_VERIFY.read_text(encoding="utf-8")
        for bad in (
            'page.evaluate("() => { mdProbeAll(); }")',
            'page.evaluate("() => { mdProbe(\'text\'); }")',
            'page.evaluate("() => { mdLoad(); }")',
            'page.evaluate("() => { loadProviders(); }")',
        ):
            assert bad not in src, f"又回到了「触发就走」的赛跑写法：{bad}"


# --------------------------------------------------------------------------- #
# W26（第 115 轮）：注册表里的检索工具不许返回占位符
# --------------------------------------------------------------------------- #
class TestKnowledgeToolReturnsRealRecall:
    """``search_knowledge_base`` 是**注册并在聊天里可调用**的工具。

    取证（第 115 轮 W26）：它原先调 ``QAService.answer_question()`` 后取
    ``result["answer"]``，而 answer 来自当时 ``QAAgent.process()`` 返回的
    一句写死的 ``f"正在处理问题: {query}"``（那套 ``BaseAgent`` 体系已在第 118 轮删除）。
    也就是说：模型每调用一次「知识库检索」，拿到的都是占位符，
    而占位符看起来像一段正常中文，模型会照着它继续编「根据检索到的资料」。
    """

    def _execute(self, monkeypatch, hits, mode, **kwargs):
        import app.api.rag_chat_api as rag_api
        from app.tools.builtin.legacy import KnowledgeSearchTool

        calls = []

        def _fake(query, top_k=5, kb_id=None):
            calls.append((query, top_k, kb_id))
            return hits, mode

        monkeypatch.setattr(rag_api, "retrieve_with_mode", _fake)
        out = KnowledgeSearchTool().execute(**{"query": "毕业学分要求", **kwargs})
        return out, calls

    def test_recalled_chunks_come_back_with_their_source(self, monkeypatch):
        out, _calls = self._execute(
            monkeypatch,
            [{"content": "最低学分 160", "source": "培养方案.pdf", "score": 0.31}],
            "vector",
        )
        assert "最低学分 160" in out, "检索到的正文没有回传给模型"
        assert "培养方案.pdf" in out, "来源缺失：模型无法说明资料出处"
        assert "vector" in out, "没有如实标注本次用了哪种检索方式"

    def test_the_requested_top_k_and_kb_reach_the_retriever(self, monkeypatch):
        """工具参数必须真的传下去——收下不读正是本轮在删的那类缺陷。"""
        _out, calls = self._execute(monkeypatch, [{"content": "甲", "source": "a.pdf"}], "vector", top_k=9, kb_id=3)
        assert calls == [("毕业学分要求", 9, 3)], f"检索没有按请求的参数执行：{calls}"

    def test_the_placeholder_answer_is_gone(self, monkeypatch):
        """占位串「正在处理问题」绝不能出现在任何工具返回值里。"""
        out, _calls = self._execute(monkeypatch, [{"content": "甲", "source": "a.pdf"}], "bm25")
        assert "正在处理问题" not in out

    def test_an_empty_recall_is_reported_as_empty(self, monkeypatch):
        """空手而回要说空手：返回空串时模型会自己编，而不是告诉用户没资料。"""
        out, _calls = self._execute(monkeypatch, [], "bm25")
        assert "没有检索到" in out
        assert out.strip(), "返回了空串"

    def test_hits_whose_content_is_blank_still_count_as_empty(self, monkeypatch):
        out, _calls = self._execute(monkeypatch, [{"content": "   ", "source": "a.pdf"}], "vector")
        assert "没有检索到" in out

    def test_a_blank_query_is_refused_before_any_search(self, monkeypatch):
        called = []
        import app.api.rag_chat_api as rag_api
        from app.tools.builtin.legacy import KnowledgeSearchTool

        def _boom(*a, **kw):
            called.append(1)
            return [], "bm25"

        monkeypatch.setattr(rag_api, "retrieve_with_mode", _boom)
        out = KnowledgeSearchTool().execute(query="   ")
        assert "检索失败" in out
        assert called == [], "空 query 还去跑了检索"

    def test_a_non_numeric_top_k_is_refused_not_silently_defaulted(self, monkeypatch):
        out, calls = self._execute(monkeypatch, [{"content": "甲", "source": "a.pdf"}], "bm25", top_k="很多")
        assert "top_k" in out and "检索失败" in out
        assert calls == [], "参数已经非法，还是去跑了检索"

    def test_a_non_numeric_kb_id_is_refused(self, monkeypatch):
        out, calls = self._execute(monkeypatch, [{"content": "甲", "source": "a.pdf"}], "bm25", kb_id="全部")
        assert "kb_id" in out and "检索失败" in out
        assert calls == []

    def test_the_tool_no_longer_imports_the_agent_stub(self):
        """源码级：这条链一旦重新接回 QAService，占位符就会回来。"""
        src = (ROOT / "app" / "tools" / "builtin" / "legacy.py").read_text(encoding="utf-8")
        assert "qa_service" not in src, "检索工具又走回了 QAService.answer_question"
        assert "retrieve_with_mode" in src, "检索工具没有走 retrieve_with_mode（与运行器同一个入口）"

