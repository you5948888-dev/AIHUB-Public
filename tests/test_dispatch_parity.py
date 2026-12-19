"""第 114 轮守卫：**取值声明面 = 链路行为面**（W2 / W10 / W17 的复发防护）。

这一族的缺陷长这样：常量或枚举里多写一个取值，接口照着它生成下拉框，
用户选了、存了、回显了，**链路却从来没有对应分支** —— 于是界面说的话是假的，
而每一环单看都「没报错」。第 113 轮把这族缺陷登记为 W1–W11，本轮立了尺子
（``scripts/check_enum_branch_coverage.py`` 等三把）并按尺子裁定。

本文件钉住裁定结果：

===========  ==========================================================
P1           多智能体的汇总方式真的按 ``aggregate_mode`` 分支（以前无条件归纳）
P2           协作模式 / 汇总方式选到没实现的值 → 写库前 400，运行器也显式拒绝
P3           限流策略只剩两种有实现的；工厂对未知策略**必须响**（以前静默不建限流器，
             ``is_allowed()`` 一路放行 = 「配了限流等于没限流」）
P4           LLM 提供商、模态类型的枚举只列真有实现的取值
P5           （第 130 轮：消息队列整族删除，枚举约束随能力一起消失）
P6           RAG 请求里的检索旋钮只有一个，且取值受 ``RETRIEVAL_STRATEGIES`` 约束
===========  ==========================================================
"""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

ROOT = Path(__file__).parent.parent


class _FakeAgent:
    """只用来走 ``run_multi`` 的入口校验，不碰数据库。"""

    id = 1
    name = "编组"
    model = "m"
    temperature = 0.7

    def __init__(self, **overrides):
        self._data = {"collaboration_mode": "sequential", "aggregate_mode": "summary", **overrides}

    def to_dict(self):
        return {"members": self._data.get("members", [1]), **self._data}


class TestAggregateDispatch:
    """P1：``_merge_results`` 三个取值各有行为。"""

    def test_concat_does_not_call_model(self):
        import app.agents.runner as runner

        async def boom(*a, **k):  # noqa: ANN002, ANN003 - concat 不该走到模型
            raise AssertionError("concat 不该发起模型调用")

        monkey = runner._call_llm
        runner._call_llm = boom
        try:
            answer, usage, detail = asyncio.run(
                runner._merge_results("concat", ["甲", "乙"], "问题", "m", 0.7, "专家意见")
            )
        finally:
            runner._call_llm = monkey
        assert answer == "甲\n\n乙"
        assert usage == {}
        assert "2 份" in detail

    def test_last_takes_final_chunk(self):
        import app.agents.runner as runner

        answer, _usage, detail = asyncio.run(
            runner._merge_results("last", ["甲", "乙", "丙"], "问题", "m", 0.7, "专家意见")
        )
        assert answer == "丙"
        assert "共 3 份" in detail

    def test_summary_calls_model_once(self):
        import app.agents.runner as runner

        seen = []

        async def fake(msgs, model, temp, **kw):
            seen.append(msgs[1]["content"])
            return "归纳结果", {"total_tokens": 3}, 1, []

        monkey = runner._call_llm
        runner._call_llm = fake
        try:
            answer, usage, detail = asyncio.run(
                runner._merge_results("summary", ["甲", "乙"], "问题", "m", 0.7, "子任务结果")
            )
        finally:
            runner._call_llm = monkey
        assert answer == "归纳结果"
        assert usage == {"total_tokens": 3}
        assert "子任务结果" in seen[0], "汇总时没用传入的来源标签"
        assert detail == "合并专家意见"

    def test_empty_chunks_is_not_a_model_call(self):
        """没结果就没结果，不该拿空串去喂模型。"""
        import app.agents.runner as runner

        answer, usage, detail = asyncio.run(runner._merge_results("summary", [], "问题", "m", 0.7, "专家意见"))
        assert answer == "" and usage == {} and "无成员结果" in detail


class TestModeRejection:
    """P2：选了没实现的模式，运行器与接口都要响。"""

    @pytest.mark.parametrize(
        "agent_kwargs,frag",
        [
            ({"collaboration_mode": "debate"}, "debate"),
            ({"collaboration_mode": "pipeline"}, "pipeline"),
            ({"aggregate_mode": "vote"}, "vote"),
        ],
    )
    def test_runner_rejects_unimplemented_value(self, agent_kwargs, frag):
        from app.agents.runner import AgentRunner

        out = asyncio.run(AgentRunner.run_multi(_FakeAgent(**agent_kwargs), "问题"))
        assert out["status"] == "error", f"{frag} 没有实现，运行器不该静默跑成功"
        assert frag in out["error"]

    def test_declared_modes_equal_branched_modes(self):
        """声明面与分支面同源（meta 下拉框由 COLLAB_MODES 生成，见 test_api）。"""
        import ast

        from app.models.agent import COLLAB_MODES

        src = (ROOT / "app" / "agents" / "runner.py").read_text(encoding="utf-8")
        branched = {
            right.value
            for node in ast.walk(ast.parse(src))
            if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "mode"
            for op, right in zip(node.ops, node.comparators)
            if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(right, ast.Constant)
        }
        assert branched == set(COLLAB_MODES), f"声明了没分支 / 有分支没声明：{branched ^ set(COLLAB_MODES)}"

    def test_declared_aggregates_equal_branched_aggregates(self):
        import ast

        from app.models.agent import AGGREGATE_MODES

        src = (ROOT / "app" / "agents" / "runner.py").read_text(encoding="utf-8")
        branched = {
            right.value
            for node in ast.walk(ast.parse(src))
            if isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Name)
            and node.left.id == "aggregate"
            for op, right in zip(node.ops, node.comparators)
            if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(right, ast.Constant)
        }
        assert branched == set(AGGREGATE_MODES), f"汇总方式声明与分支不一致：{branched ^ set(AGGREGATE_MODES)}"


class TestEnumImplements:
    """P4/P5：枚举里不许躺着没有实现的取值。"""

    def test_llm_provider_has_a_branch_and_class_per_member(self):
        import app.core.llm_factory as f

        assert {m.value for m in f.LLMProvider} == {"tongyi", "openai"}
        # 读取目标写成**字面路径**（解析器才判得了它读的是仓库里哪个文件）；
        # 「这份源码就是被导入的那个模块」由下面这条不产生读取的比对钉住 ——
        # 比 `Path(f.__file__).read_text()` 更强：文件被挪走会当场报错，
        # 而不是静默换成扫另一份源码。
        assert Path(f.__file__).resolve() == (ROOT / "app" / "core" / "llm_factory.py").resolve(), (
            "扫的源码不是被导入的那个模块"
        )
        src = (ROOT / "app" / "core" / "llm_factory.py").read_text(encoding="utf-8")
        for member in ("TONGYI", "OPENAI"):
            assert f"== LLMProvider.{member}" in src, f"枚举成员 {member} 没有对应分支"
        assert "class TongyiLLM" in src and "class OpenAILLM" in src
        assert "ClaudeLLM" not in src and "LocalLLM" not in src, "实现了就该进枚举，反之别留着声明"

    def test_base_llm_has_no_unused_info_getter(self):
        """第 119 轮 W32：``get_model_info`` 零调用、子类也未覆写，删除。"""
        import app.core.llm_factory as f

        assert not hasattr(f.BaseLLM, "get_model_info"), "取元信息方法又回来了：与 get_model_config 重叠且无人调"

    def test_modality_enum_matches_the_only_processor(self):
        """第 119 轮：表格链路整簇删除后，模态枚举只剩 IMAGE。"""
        import app.multimodal as mm

        assert {m.value for m in mm.ModalityType} == {"image"}
        assert hasattr(mm, "ImageProcessor"), "唯一处理器不该跟着工厂一起被删掉"
        for gone in ("TableProcessor", "ModalityFactory", "process_image", "process_table"):
            assert not hasattr(mm, gone), f"{gone} 又回来了：枚举与实现必须一一对应"

class TestRagKnob:
    """P6：RAG 请求只剩一个真旋钮，取值受检索策略登记表约束。"""

    def test_options_accept_declared_strategies_only(self):
        from pydantic import ValidationError

        from app.api.rag_chat_api import RAGOptions
        from app.rag.retrieval_strategies import RETRIEVAL_STRATEGIES

        for key in RETRIEVAL_STRATEGIES:
            assert RAGOptions(strategy=key).strategy == key
        with pytest.raises(ValidationError, match="未知检索策略"):
            RAGOptions(strategy="hyde")

    def test_request_has_no_unread_fields(self):
        from app.api.rag_chat_api import RAGQueryRequest

        assert set(RAGQueryRequest.model_fields) == {"query", "kb_id", "model", "options"}

    def test_frontend_does_not_send_dropped_fields(self):
        html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        assert "search_type:'hybrid'" not in html, "前端还在发已经删掉的旋钮"
