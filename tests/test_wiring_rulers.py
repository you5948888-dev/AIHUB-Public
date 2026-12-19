"""第 114 轮：W11 三把尺子自身的守卫。

三把尺子抓的是同一族缺陷的不同侧面 —— **「声明了，但链路不消费」**：

* ``check_request_field_consumption.py``（A）：接口收下却没人读的请求字段；
* ``check_enum_branch_coverage.py``（B）：声明了却没有分支的枚举/清单成员；
* ``check_unwired_modules.py``（C）：不可达模块，与「只被包 ``__init__`` 再导出」的假可达。

沿用第 32/33 轮定下的判据：**「尺子瞎了」与「链路干净」长得一模一样**。
所以每个尺子都要能回答两问 —— ① 已知缺陷报得出吗（敏感性），
② 合规写法不误伤吗（特异性），③ 把尺子故意改坏之后，它的自检会不会失败（有牙）。

本文件还钉住本轮修掉的三个口径缺陷：

===========  ==========================================================
R1           C 的「有没有人用」按 **import 边** 判，不按全文词匹配 ——
             词匹配对**同名**是瞎的（``app/agents/task.py`` 的 ``TaskStatus``
             被别处**自己定义**的同名枚举洗白，整整 4 个 agents 模块抓不出来）
R2           C 解析相对 import 时，包 ``__init__`` 的锚点是**包自己** ——
             早先一律取「去掉最后一段」，把 ``app/runtime/__init__.py`` 的
             ``from .strategies import ReactStrategy`` 算成 ``app.strategies``，
             在用的 4 个 strategies 模块全被误报成死码
R3           B 的整表消费判据走 AST：``CONST.items()`` / ``for k in CONST`` 是
             **展示**，不是消费；``var in ALLOWED`` 只对 list/tuple/set 成立，
             dict 的 ``in`` 只证明键存在（W2 的缺陷恰恰是「键存在、没有分支」）
===========  ==========================================================
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import check_enum_branch_coverage as B  # noqa: E402
from scripts import check_request_field_consumption as A  # noqa: E402
from scripts import check_unwired_modules as C  # noqa: E402

RULERS = {"A": A, "B": B, "C": C}


class TestSelfCheckPasses:
    """自检通过是三把尺子的发言资格；任一条失败，本轮所有读数作废。"""

    @pytest.mark.parametrize("key", sorted(RULERS))
    def test_self_check_clean(self, key):
        problems = RULERS[key].self_check()
        assert problems == [], f"{key} 自检失败：{problems}"

    @pytest.mark.parametrize("key", sorted(RULERS))
    def test_main_exit_zero(self, key):
        script = {
            "A": "check_request_field_consumption.py",
            "B": "check_enum_branch_coverage.py",
            "C": "check_unwired_modules.py",
        }[key]
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(ROOT),
        )
        assert proc.returncode == 0, f"{script} 退出码 {proc.returncode}：{proc.stdout[-1200:]}"


class TestRulersHaveTeeth:
    """把尺子改坏，它的**自检**必须失败 —— 只会说「通过」的自检等于没有自检。"""

    def test_B_whitewash_all_containers_is_caught(self, monkeypatch):
        """整表消费判据恒真 = W2 被洗白 → 自检必须失败。"""
        monkeypatch.setattr(B, "_container_consumption", lambda paths, kinds, unread: set(kinds))
        assert B.self_check(), "把整表判据改成恒真，B 的自检却没失败（W2 会被洗白）"

    def test_B_show_loop_counted_as_consumption_is_caught(self, monkeypatch):
        """``for k in CONST`` 若被当成消费，B 的自检必须失败（这正是旧正则口径的错）。"""
        real = B._container_consumption

        def lenient(paths, kinds, unread):
            hits = set(real(paths, kinds, unread))
            for name in kinds:
                hits.add(name)  # 假装 items() 迭代也算消费
            return hits

        monkeypatch.setattr(B, "_container_consumption", lenient)
        assert B.self_check(), "展示型迭代被算成消费时，B 的自检没报失败"

    def test_C_word_match_fallback_is_caught(self, monkeypatch):
        """判据退回全文词匹配（同名洗白复发）→ C 的自检必须失败。"""

        def word_users(mod_files, name, symbols, refs, dead, flagged):
            pkg = name.rsplit(".", 1)[0]
            return any(
                C._uses_symbol(mod_files[m], symbols) for m in mod_files if m not in refs | {name, pkg}
            )

        monkeypatch.setattr(C, "_symbol_users", word_users)
        assert C.self_check(), "退回词匹配口径后，C 的自检没报失败（app.agents.task 又会看不见）"

    def test_C_package_anchor_regression_is_caught(self, monkeypatch):
        """包 __init__ 锚点退回「一律去掉最后一段」→ C 的自检必须失败（strategies 误报复发）。"""
        real = C._resolve_import

        def broken(node, mod_name, is_pkg):
            return real(node, mod_name + ".x", False)

        monkeypatch.setattr(C, "_resolve_import", broken)
        assert C.self_check(), "包锚点算错时，C 的自检没报失败"

    def test_A_ignoring_nested_models_is_caught(self, monkeypatch):
        """不追嵌套模型 = W10 那四个 options 旋钮再次隐身 → A 的自检必须失败。"""
        real = A._Models.model_of_field

        def blind(self, *args):
            return None

        monkeypatch.setattr(A._Models, "model_of_field", blind)
        assert A.self_check(), "嵌套字段不判时，A 的自检没报失败"


class TestRegistriesHonest:
    """登记表：条目要说清出处（W 号或设计理由），且不能空转。"""

    def test_C_registries_have_reasons(self):
        for name, reason in C.UNWIRED.items():
            assert reason.strip(), f"{name} 登记了却没写理由"
        for name, reason in C.REEXPORT_UNWIRED.items():
            assert reason.strip(), f"{name} 登记了却没写理由"

    def test_C_reexport_registry_matches_detection(self):
        """再导出型死码必须**全部**登记；多一条少一条都算账对不上。"""
        from scripts import _module_graph as graph

        mod_files, edges = graph.build_graph(C.APP)
        detected = {n for n, _s in C.reexport_only(mod_files, edges, C.APP)}
        assert detected == set(C.REEXPORT_UNWIRED), (
            f"未登记的新死码：{sorted(detected - set(C.REEXPORT_UNWIRED))}；"
            f"已失效的登记项：{sorted(set(C.REEXPORT_UNWIRED) - detected)}"
        )
        assert len(detected) == C.MEASURED_REEXPORT, (
            f"登记条数口径与实际不符：实测 {len(detected)} / 登记 {C.MEASURED_REEXPORT}"
        )

    def test_C_does_not_flag_modules_the_app_actually_uses(self):
        """第 115 轮撤掉的 5 条不许漂回来 —— 它们不是「接线复活」，是**判据的假阳性**。

        两类形态各有一个真实受害者：
        * ``enterprise/circuit_breaker``：``enterprise_api`` 经**包名** import 小写单例
          ``circuit_manager``（第 130 轮删掉了同形态但**从未初始化**的
          ``cache`` / ``database``，它们的死是运行时的，不是判据误报）；
        * ``skills/{loader,safe_math}``：父包在**函数体内** import 并调用。

        如果有人把判据改窄（只看 def/class、或把「引用者只有父包」直接判死），
        这三个**在用**的模块会重新变成登记项 —— 下一轮照着删就把企业治理页和技能页删坏。
        """
        from scripts import _module_graph as graph

        mod_files, edges = graph.build_graph(C.APP)
        detected = {n for n, _s in C.reexport_only(mod_files, edges, C.APP)}
        must_be_live = {
            "app.enterprise.circuit_breaker",
            "app.skills.loader",
            "app.skills.safe_math",
        }
        assert not (detected & must_be_live), f"这些在用模块又被误判成死码：{sorted(detected & must_be_live)}"
        assert not (must_be_live & set(C.REEXPORT_UNWIRED)), "假阳性登记项没撤干净"

    def test_C_exported_surface_includes_lowercase_singletons(self):
        """导出面必须认小写模块级单例：``circuit_manager = CircuitBreakerManager()``。"""
        surface = C._exported_symbols(C.APP / "enterprise" / "circuit_breaker.py")
        assert "circuit_manager" in surface, surface

    def test_C_package_internal_use_separates_call_from_handover(self):
        """父包**调用**算使用；父包**转手改名**不算 —— 否则再导出闸子自己会被洗白。"""
        init = C.APP / "skills" / "__init__.py"
        assert C._package_internal_use(init, {"load_into_registry"}), "函数体内的调用没被认成使用"
        assert C._package_internal_use(init, {"safe_eval"})
        # 纯再导出（模块级 `alias = sym`）不该被认成使用：self_check 的 shim 样本已钉住，
        # 这里再钉一次真实形态 —— app/agents/__init__.py 只再导出、不调用。
        assert not C._package_internal_use(C.APP / "agents" / "__init__.py", {"Crew", "PlannerAgent"})

    def test_C_new_entries_carry_w_number(self):
        for name, reason in C.REEXPORT_UNWIRED.items():
            assert "W" in reason, f"{name} 的理由没写出处：{reason}"

    def test_B_registry_entries_are_still_unbranched(self):
        """NO_BRANCH_OK 里的每条今天仍应「无分支」——补上分支就该同轮撤条。"""
        from scripts import _module_graph as graph

        mod_files, edges = graph.build_graph(B.APP)
        reach = graph.reachable_from_entrypoints(mod_files, edges, B.APP.name)
        scope = set(reach) - set(C.REEXPORT_UNWIRED)
        viols, _decl, _mem, _unread = B.coverage(B.APP, scope=scope)
        got = {(m, c, x) for m, c, x in viols}
        stale = sorted(set(B.NO_BRANCH_OK) - got)
        assert not stale, f"这些成员已有分支，登记表该撤条：{stale}"

    def test_A_field_registry_is_empty_after_W10(self):
        """W10 修完后 A 不该再有豁免项；有豁免必须写明出处。"""
        for key, reason in A.FIELD_OK.items():
            assert "W" in reason or "设计" in reason, f"{key} 的豁免没写出处：{reason}"

    def test_measured_counts_match_the_tree(self):
        """三把尺子的「先量后设」登记值必须等于今天的实测值。"""
        from scripts import _module_graph as graph

        mod_files, edges = graph.build_graph(C.APP)
        reach = graph.reachable_from_entrypoints(mod_files, edges, C.APP.name)
        dead, _ = C.unwired(mod_files, edges, C.APP)
        assert C.MEASURED_MODULES == len(mod_files)
        assert C.MEASURED_REACHABLE == len(reach)
        assert dead == sorted(C.UNWIRED)
        assert len(dead) == C.MEASURED_UNWIRED
        assert B.MEASURED_MODULES == len(mod_files)
        assert B.MEASURED_REACHABLE == len(reach)
