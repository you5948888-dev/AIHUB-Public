"""第 116 轮守卫：门 C 第 21 把尺子 ``check_unwired_symbols.py`` 的**判据本身**。

这把尺子问的问题是第 115 轮末尾冒出来的：C 尺子量到「模块可达」为止，
``app/exceptions/`` 那种「模块活着、20 个类里 19 个没人 raise」它一条也报不出来。
于是本轮立符号级尺子，立完当场量出 55 条零消费者符号 —— 其中 13 条同轮删掉，
收紧豁免表后又量出 39 条（躲在 ``classmethod`` 与 ``__all__`` 后面的）。

判据与副作用一一对应（每条都要能回答「把这条判据改坏，谁会红」）：

============================================  ==============================================
只被父包 ``__init__`` 再导出 / 只出现在 ``__all__`` 里     仍算死码（M666 口径的符号级续集）
``self.name`` / ``cls.name``                              不能替**别的模块**的同名符号背书
别处有一份同名函数并调用它                                 不能洗白这一份（``helpers.clean_text`` 那条）
只调用自己（递归）                                         仍算死码
同文件里被**活着**的定义调用                               不许报（``BaseSkill.validate_parameters``）
同文件里被**死码**调用                                     仍算死码（fixpoint，不是「出现过就算」）
``@classmethod`` / ``@staticmethod`` / ``@dataclass``     **不是**派发者，照旧要判（本轮收紧的一刀）
路由装饰器 / ``@property`` / 中间件 ``dispatch``          框架派发，放行
模块体装配语句（``app = FastAPI(lifespan=...)``）           恒活的调用者，不许误杀
``except BaseException`` 抢在后面 handler 之前             不可达分支要报；但本文件 import 过同名**业务**基类时不许报
============================================  ==============================================
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import check_unwired_symbols as S  # noqa: E402

RULER = ROOT / "scripts" / "check_unwired_symbols.py"


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(RULER), *args],
                          capture_output=True, text=True, encoding="utf-8", cwd=ROOT)


class TestRulerHasStanding:
    """自检通过 + 全量跑通 —— 否则本轮所有读数作废。"""

    def test_the_shipped_self_check_passes(self):
        assert S.self_check() == []

    def test_main_self_check_exit_zero(self):
        assert _run("--self-check").returncode == 0

    def test_full_run_exit_zero(self):
        r = _run()
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-500:]

    def test_it_reports_the_registered_readings(self):
        """读数只认这一份常量：登记表与检出集合必须**互为子集**（两边都不许腐烂）。"""
        got = S.scan()
        assert set(got["dead"]) == set(S.DEAD_SYMBOLS), (
            "检出集合与登记表不一致 —— 新增要写「编号+处置+出处」，"
            "删了或接了线要同轮撤条"
        )
        assert len(got["dead"]) == S.MEASURED_DEAD
        assert len(S.DEAD_SYMBOLS) == S.MEASURED_DEAD

    def test_every_registry_row_names_a_gap_and_a_disposition(self):
        """D21 的登记口径：每条都要有 ``W##`` 编号与处置动词，写「待办」不算。"""
        for key, why in S.DEAD_SYMBOLS.items():
            assert "W" in why, f"{key} 的登记没写差距编号"
            assert any(word in why for word in ("删", "接线", "存档", "待裁", "已登记")), \
                f"{key} 的登记没写处置口径：{why[:40]}"

    def test_the_single_source_of_reachability_is_reused(self):
        """可达数不许抄第二份：本尺子的两个数直接来自 C 尺子的常量对象。"""
        from scripts import check_unwired_modules as C

        assert S.MEASURED_MODULES is C.MEASURED_MODULES
        assert S.MEASURED_REACHABLE is C.MEASURED_REACHABLE


class TestReexportIsNotUse:
    """再导出（转手）不算消费者 —— 判据 1。"""

    def _tree(self, src: str) -> ast.Module:
        return ast.parse(src)

    def test_an_import_alone_is_not_a_use(self):
        consumer = self._tree("from .impl import Ghost\n")
        assert S._used_by_other_file(
            {"bare": set(), "foreign": set(), "own": set(),
             "defines": set(), "imports": S._import_pairs(consumer)},
            "app.pkg.impl", "Ghost") is False

    def test_all_listing_is_not_a_use(self):
        """``__all__ = ['Ghost']`` 里那个字符串是**转手清单**，洗白白名单要挡住。"""
        node = self._tree("__all__ = ['Ghost']\n")
        assert "Ghost" not in S._collect(node)["bare"]

    def test_a_real_call_is_a_use(self):
        consumer = self._tree("from .impl import Ghost\n\nG = Ghost()\n")
        assert S._used_by_other_file(
            {"bare": {"Ghost"}, "foreign": set(), "own": set(),
             "defines": {"G"}, "imports": S._import_pairs(consumer)},
            "app.pkg.impl", "Ghost") is True


class TestSameNameCollision:
    """同名撞车：别处那份同名的使用不能替这一份说话 —— 判据 5。"""

    def _idx(self, src: str) -> dict:
        tree = ast.parse(src)
        uses = S._collect(tree)
        return {"bare": uses["bare"], "foreign": uses["foreign"], "own": uses["own"],
                "defines": S._defines(tree), "imports": S._import_pairs(tree)}

    def test_a_local_definition_vetoes_a_bare_use(self):
        """本文件自己绑定了同名符号时，那次裸调用归**本文件**：
        ``app/rag/indexing.py`` 里有一份自己的 ``clean_text``，它不能替
        ``app/utils/helpers.py`` 那份死函数当消费者。"""
        assert S._used_by_other_file(
            self._idx("def clean_text():\n    return 1\n\n\nRESULT = clean_text()\n"),
            "app.utils.helpers", "clean_text") is False

    def test_importing_that_very_name_from_the_module_reinstates_it(self):
        idx = self._idx("from app.utils.helpers import clean_text\n\nx = clean_text('a')\n")
        assert S._used_by_other_file(idx, "app.utils.helpers", "clean_text") is True

    def test_self_attribute_does_not_launder_across_files(self):
        """``self.x`` 指的是**本类**那份，不能替别模块的同名方法背书。"""
        idx = self._idx("class Sub:\n    def go(self):\n        return self.x()\n")
        assert S._used_by_other_file(idx, "app.core.base", "x") is False

    def test_foreign_receiver_counts_even_when_this_file_defines_the_same_name(self):
        """``db_manager.health_check()`` 是**别人**的对象：即使本文件自己也有一条
        叫 ``health_check`` 的路由，这份使用照样算消费者。"""
        idx = self._idx(
            "def health_check():\n    return db_manager.health_check()\n")
        assert S._used_by_other_file(idx, "app.core.database", "health_check") is True

    def test_an_aliased_import_folds_back_to_the_original_name(self):
        """``import x as _y`` 之后调 ``_y()``：调用点要能折回原名 ``x``，
        否则「带别名的真消费者」会被判成零消费（第 116 轮取证当场撞到的假阳性：
        ``app/api/auth_api.py`` 的 ``auth_status as _status``）。"""
        idx = self._idx(
            "from ..middleware.auth import auth_status as _status\n\n\n"
            "def probe():\n    return _status()\n")
        assert S._used_by_other_file(idx, "app.middleware.auth", "auth_status") is True

    def test_an_aliased_import_never_used_is_still_transshipment(self):
        """反方向：``import x as _y`` 但没人调 ``_y`` —— 折回不能凭空造出消费者。"""
        idx = self._idx("from ..middleware.auth import auth_status as _status\n")
        assert S._used_by_other_file(idx, "app.middleware.auth", "auth_status") is False


class TestFrameworkExemption:
    """豁免表只放「有外部派发者」的词 —— 判据 6。"""

    @pytest.mark.parametrize("deco", ["classmethod", "staticmethod", "dataclass"])
    def test_binding_forms_are_not_dispatchers(self, deco):
        assert deco not in S.FRAMEWORK_DECOS, \
            f"{deco} 是绑定形式不是派发者：放回表里等于给所有类方法开后门（Message.from_json 就是这么混的）"

    def test_the_exemption_table_size_is_measured(self):
        """静默加词要过目：条数钉死（判据 7）。"""
        assert len(S.FRAMEWORK_DECOS) == S.MEASURED_DECO_EXEMPT

    def test_property_is_exempted(self):
        assert "property" in S.FRAMEWORK_DECOS

    def test_protocol_method_needs_both_the_name_and_the_base(self):
        """只按名字豁免等于给任何自造 ``dispatch`` 开后门。"""
        plain = ast.parse("class Thing:\n    def dispatch(self):\n        return 1\n").body[0]
        mw = ast.parse(
            "from starlette.base import BaseHTTPMiddleware\n\n\n"
            "class Mw(BaseHTTPMiddleware):\n    async def dispatch(self):\n        return 1\n"
        ).body[1]
        assert S.is_protocol_method(plain, "dispatch") is False
        assert S.is_protocol_method(mw, "dispatch") is True
        assert S.is_protocol_method(mw, "other") is False


class TestSyntheticTreeIsJudgedCorrectly:
    """合成树的正反两侧（尺子自检之外的独立复算，防止「自检被改宽」）。"""

    def test_self_check_fails_when_a_dead_symbol_is_rescued(self, tmp_path):
        """特异性被改坏时自检必须报「没检出」——用一棵故意的小树验证判据方向。"""
        app = tmp_path / "app"
        (app / "pkg").mkdir(parents=True)
        (app / "__init__.py").write_text("", encoding="utf-8")
        (app / "main.py").write_text("from .pkg import impl\n\nUSE = impl.used\n", encoding="utf-8")
        (app / "pkg" / "__init__.py").write_text(
            "from . import impl\n\n__all__ = ['impl']\n", encoding="utf-8")
        (app / "pkg" / "impl.py").write_text(
            "def used():\n    return 1\n\n\ndef only_reexported():\n    return 2\n",
            encoding="utf-8")
        got = set(S.scan(app)["dead"])
        assert "app.pkg.impl.used" not in got
        assert "app.pkg.impl.only_reexported" in got

    def test_a_self_recursive_definition_is_not_its_own_consumer(self, tmp_path):
        """只调用自己不算有人调（判据 2 的递归档）：递归函数不能把自己救活。"""
        app = tmp_path / "app"
        app.mkdir()
        (app / "__init__.py").write_text("", encoding="utf-8")
        (app / "main.py").write_text("from . import impl\n\nUSE = impl.entry\n", encoding="utf-8")
        (app / "impl.py").write_text(
            "def entry():\n    return 1\n\n\n"
            "def spin():\n    return spin()\n",
            encoding="utf-8")
        got = set(S.scan(app)["dead"])
        assert "app.impl.entry" not in got
        assert "app.impl.spin" in got, "自递归被当成消费者救活了"

    def test_a_dead_caller_does_not_rescue_its_callee(self, tmp_path):
        """fixpoint 的方向：调用者自己也得活着（判据 3 反面）。"""
        app = tmp_path / "app"
        app.mkdir()
        (app / "__init__.py").write_text("", encoding="utf-8")
        (app / "main.py").write_text("from . import impl\n\nUSE = impl.entry\n", encoding="utf-8")
        (app / "impl.py").write_text(
            "def entry():\n    return 1\n\n\n"
            "def dead_root():\n    return dead_leaf()\n\n\n"
            "def dead_leaf():\n    return 2\n",
            encoding="utf-8")
        got = set(S.scan(app)["dead"])
        assert "app.impl.entry" not in got
        assert {"app.impl.dead_root", "app.impl.dead_leaf"} <= got

    def test_the_module_body_is_an_always_live_caller(self, tmp_path):
        """模块体装配语句（``APP = make(lifespan=lifespan)``）不在任何函数里 ——
        它必须算**恒活**的调用者，否则 ``lifespan`` 这种被装配引用的定义全会被误杀
        （判据 7；立尺当场就撞到这条假阳性）。"""
        app = tmp_path / "app"
        app.mkdir()
        (app / "__init__.py").write_text("", encoding="utf-8")
        (app / "main.py").write_text("from . import impl\n", encoding="utf-8")
        (app / "impl.py").write_text(
            "def lifespan():\n    return None\n\n\n"
            "def make(**kw):\n    return kw\n\n\nAPP = make(lifespan=lifespan)\n",
            encoding="utf-8")
        got = set(S.scan(app)["dead"])
        assert "app.impl.lifespan" not in got, "模块体装配引用被误杀（恒活调用者那条判据失守）"


class TestUnreachableHandlers:
    """W41/W44 那一族的机械判据 —— 判据 8。"""

    def _hits(self, src: str):
        return S._unreachable_handlers(ast.parse(src))

    def test_builtin_base_exception_shadows_the_next_handler(self):
        src = (
            "def h():\n"
            "    try:\n"
            "        return 1\n"
            "    except BaseException:\n"
            "        raise\n"
            "    except Exception as exc:\n"
            "        return exc\n"
        )
        assert len(self._hits(src)) == 1

    def test_business_base_exception_imported_is_not_reported(self):
        """全项目 195 处 ``except BaseException`` 是**对的**：那些文件 import 的是业务基类。
        判据只看这一份 import 的差别。"""
        src = (
            "from app.core import BaseException\n\n\n"
            "def h():\n"
            "    try:\n"
            "        return 1\n"
            "    except BaseException:\n"
            "        raise\n"
            "    except Exception as exc:\n"
            "        return exc\n"
        )
        assert self._hits(src) == []

    def test_alias_of_the_business_base_counts_too(self):
        src = (
            "from app.core import BaseException as AppBaseException\n\n\n"
            "def h():\n"
            "    try:\n"
            "        return 1\n"
            "    except AppBaseException:\n"
            "        raise\n"
            "    except Exception as exc:\n"
            "        return exc\n"
        )
        assert self._hits(src) == []

    def test_a_single_broad_handler_is_fine(self):
        src = "def h():\n    try:\n        return 1\n    except BaseException:\n        raise\n"
        assert self._hits(src) == []

    def test_production_tree_has_none_left(self):
        got = S.scan()
        assert got["unreachable"] == [], f"不可达 except 分支复发：{got['unreachable']}"


class TestRound131Closures:
    """第 131 轮 W49–W52：三条只被测试用的入口删除，三条零消费能力接进真链路。"""

    def test_test_only_entry_points_are_gone(self):
        import app.core.cache as cache_module
        import app.evaluation.experiments as experiments
        import app.runtime.evaluation as runtime_evaluation

        assert not hasattr(cache_module, "cached"), "cached 仍有定义 —— 生产缓存点没人用它"
        assert not hasattr(experiments, "judge_answer"), "judge_answer 仍有定义 —— 没有接口能到达"
        assert not hasattr(runtime_evaluation, "load_cases"), "load_cases 仍有定义 —— 接口收的是请求体用例"

    def test_wired_symbols_are_used_by_production_code(self):
        import inspect

        import app.monitoring.otlp as otlp
        import app.tools.base as tools_base

        assert "ToolSchema(" in inspect.getsource(tools_base.BaseTool.to_schema)
        assert "ToolExecutionError(" in inspect.getsource(tools_base.ToolRegistry.execute_tool)
        assert "validate_otlp(payload)" in inspect.getsource(otlp.export_trace)

    def test_the_ruler_registry_no_longer_lists_them(self):
        registered = set(S.DEAD_SYMBOLS)
        for name in (
            "app.core.cache.cached",
            "app.evaluation.experiments.judge_answer",
            "app.runtime.evaluation.load_cases",
            "app.tools.base.ToolSchema",
            "app.runtime.errors.ToolExecutionError",
            "app.monitoring.otlp.validate_otlp",
        ):
            assert name not in registered, f"{name} 已经死了或已接线，不该再挂在豁免表里"


class TestRound132Closures:
    """第 132 轮 W43：异常工厂四条出口接进中间件与检索接口。"""

    def test_the_four_factory_exits_are_no_longer_registered(self):
        registered = set(S.DEAD_SYMBOLS)
        for name in (
            "app.core.exceptions.ExceptionFactory.forbidden",
            "app.core.exceptions.ExceptionFactory.unauthorized",
            "app.core.exceptions.ExceptionFactory.rate_limited",
            "app.core.exceptions.ExceptionFactory.retrieval_error",
        ):
            assert name not in registered, f"{name} 已在生产链路被调用，不该再登记为死码"
