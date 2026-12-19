"""智能体执行引擎。

此前 app/agents/ 下的智能体是空壳（process() 只回显问题），
这里给出真正可执行的实现：解析提示词 → 检索知识库 → 调用模型 → 返回结果。

多智能体支持三种协作模式，复用 crew.py 的流程设计思路，
但每一步都是真实的模型调用。
"""

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple


from ..core import ExceptionFactory, get_logger
from ..core.http_client import borrow_async_client
from ..core.provider_settings import text_settings
from ..core.provider_settings import chat_headers, chat_url
from ..monitoring.prometheus import track_agent_call

logger = get_logger(__name__)

LLM_TIMEOUT = 180.0
DEFAULT_SYSTEM = "你是一个乐于助人的智能助手，请准确、简洁地回答用户问题。"


def _settings() -> Dict[str, Any]:
    """取文本模型连接配置。"""
    return text_settings()


async def _call_llm(
    messages: List[Dict[str, str]],
    model: str,
    temperature: float,
    max_tokens: int = 2048,
    tools: Optional[List[dict]] = None,
) -> Tuple[str, Dict[str, int], int, List[dict]]:
    """调用一次对话模型。

    Returns:
        ``(输出文本, usage, 耗时毫秒, tool_calls)``

    带 ``tools`` 时模型可能不直接回答，而是返回要调用的工具——
    由调用方执行后回灌，进入下一轮。这是 Function Calling 的标准流程。
    """
    settings = _settings()
    if not settings["available"]:
        raise ExceptionFactory.business("文本模型未配置，无法执行智能体")

    headers = {"Content-Type": "application/json"}
    if settings.get("key"):
        headers["Authorization"] = f"Bearer {settings['key']}"

    body: Dict[str, Any] = {
        "model": (model or settings["model"]).strip(),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"

    started = time.time()
    async with borrow_async_client() as client:
        resp = await client.post(
            chat_url(settings), json=body, headers=headers, timeout=LLM_TIMEOUT
        )
    elapsed = int((time.time() - started) * 1000)

    if resp.status_code != 200:
        raise ExceptionFactory.business(f"模型返回 {resp.status_code}：{resp.text[:200]}")

    data = resp.json()
    message = (data.get("choices") or [{}])[0].get("message") or {}
    output = message.get("content") or ""
    tool_calls = message.get("tool_calls") or []
    usage = data.get("usage") or {}
    return output, usage, elapsed, tool_calls


async def _merge_results(
    aggregate: str,
    chunks: List[str],
    query: str,
    model: str,
    temperature: float,
    source_label: str,
) -> Tuple[str, Dict[str, Any], str]:
    """按配置的汇总方式把成员输出合成最终答案，返回 ``(答案, 用量, 步骤说明)``。

    第 114 轮 W2：``aggregate_mode`` 存在 Agent 行上、界面也有下拉，但运行器以前
    **无条件**走「汇总者归纳」那一条 —— 用户选「拼接」拿到的仍是归纳结果。
    现在三个取值各有分支，取值面（``app/models/agent.py::AGGREGATE_MODES``）
    与行为面一一对应；只有 ``summary`` 会多花一次模型调用。
    """
    if not chunks:
        return "", {}, "无成员结果可汇总"
    if aggregate == "concat":
        return "\n\n".join(chunks), {}, f"按顺序拼接 {len(chunks)} 份结果"
    if aggregate == "last":
        return chunks[-1], {}, f"取最后一份结果（共 {len(chunks)} 份）"
    if aggregate != "summary":
        # 声明面（AGGREGATE_MODES）与分支面必须一一对应，见 tests/test_dispatch_parity.py
        raise ValueError(f"未实现的汇总方式: {aggregate}")
    final, usage, _ms, _tc = await _call_llm(
        [
            {"role": "system", "content": "你是汇总者。请把下面的多条中间结果整合成一个连贯、无重复的最终答案。"},
            {"role": "user", "content": f"原始问题：{query}\n\n{source_label}：\n" + "\n\n".join(chunks)},
        ],
        model,
        temperature,
    )
    return final, usage, "合并专家意见"


def _build_tool_registry(agent_data: Dict[str, Any]):
    """按智能体挂载的**技能**与**工具**构建本次执行可用的工具集。

    返回 ``(registry, schemas)``；都没挂载时返回空集，走纯对话路径。

    技能与工具在这里被统一成同一种东西——模型不需要知道
    某个能力是「技能」还是「工具」，前端也就能用一套勾选界面管理。
    """
    from ..runtime.skill_tool import build_skill_tools
    from ..runtime.tools import SimpleToolRegistry

    tools: List[Any] = []

    skill_names = agent_data.get("skills") or []
    if skill_names:
        tools.extend(build_skill_tools(skill_names))

    tool_names = agent_data.get("tools") or []
    if tool_names:
        try:
            from ..tools.base import ToolRegistry
            from ..tools.registry import ToolManager

            if not ToolRegistry.get_all_tools():
                ToolManager().initialize()
            missing: List[str] = []
            for name in tool_names:
                tool = ToolRegistry.get_tool(name)
                if tool is not None:
                    tools.append(tool)
                else:
                    missing.append(name)
            # 自定义工具不在全局注册表里，得单独从库中取。
            # 少了这一步，用户在「工具市场」建的工具永远挂不上智能体。
            if missing:
                from ..tools.custom_tool import load_custom_tools

                found = {t.name: t for t in load_custom_tools(list(missing))}
                for name in list(missing):
                    if name in found:
                        tools.append(found[name])
                        missing.remove(name)
            # 名字对不上必须留痕。否则用户看到的只是「智能体不调用工具」，
            # 而真相是「勾选的工具名在注册表里不存在」——两者排查方向完全不同。
            if missing:
                logger.warning(
                    "智能体 id=%s 配置了 %d 个无法加载的工具（不存在或已停用），已跳过: %s；内置可用: %s",
                    agent_data.get("id"),
                    len(missing),
                    ", ".join(missing),
                    ", ".join(sorted(ToolRegistry.get_all_tools().keys())),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"加载内置工具失败（跳过）: {exc}")

    registry = SimpleToolRegistry(tools)
    return registry, registry.get_schemas()


def _execute_tool(registry, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """执行工具并把结果统一成 dict。

    失败不抛出——把原因作为结果回灌给模型，它往往能自己换个办法。
    直接中断整轮对话反而更糟。
    """
    if registry is None or not name:
        return {"error": "未指定工具"}
    try:
        result = registry.execute_tool(name, **(args or {}))
    except KeyError:
        return {"error": f"工具不存在: {name}", "reason": "not_found"}
    except ValueError as exc:
        return {"error": f"参数不合法：{exc}", "reason": "bad_params"}
    except Exception as exc:  # noqa: BLE001
        from ..runtime.errors import ToolExecutionError

        if isinstance(exc, ToolExecutionError):
            cause = exc.__cause__
            reason = "failed"
            if isinstance(cause, KeyError):
                reason = "not_found"
            elif isinstance(cause, ValueError):
                reason = "bad_params"
            return {"error": str(exc), "reason": reason, "code": exc.code}
        return {"error": f"{type(exc).__name__}: {exc}", "reason": "failed"}

    if isinstance(result, dict):
        return result
    return {"result": result}


def _summarize_result(result: Any, limit: int = 80) -> str:
    """把工具结果压成一行，用于步骤列表展示。"""
    if isinstance(result, dict):
        if result.get("error"):
            return f"失败：{str(result['error'])[:limit]}"
        for key in ("result", "content", "datetime", "output", "answer"):
            if key in result:
                return str(result[key])[:limit]
        return "、".join(f"{k}={str(v)[:24]}" for k, v in list(result.items())[:3])
    return str(result)[:limit]


def _retrieve(kb_ids: List[int], query: str, top_k: int = 5) -> Tuple[str, List[dict]]:
    """按知识库检索，返回 (拼接后的上下文, 来源列表)。

    检索失败不阻断执行——知识库不可用时智能体仍应能凭自身能力回答，
    只是少了参考资料。
    """
    if not kb_ids or not query.strip():
        return "", []
    try:
        from ..api.rag_chat_api import retrieve_with_mode

        hits, _mode = retrieve_with_mode(query, top_k)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"智能体知识库检索失败（忽略）: {exc}")
        return "", []

    # 按知识库过滤：chunk 的 metadata 里带 kb_id 时才能判定归属，
    # 未标注归属的片段视为默认库内容，避免过滤后召回为空
    from ..models import DEFAULT_KB_ID

    picked = []
    for hit in hits or []:
        meta = hit.get("metadata") or {}
        kb_id = meta.get("kb_id") or meta.get("knowledge_base_id")
        if kb_id is None:
            if DEFAULT_KB_ID in kb_ids:
                picked.append(hit)
            continue
        try:
            if int(kb_id) in kb_ids:
                picked.append(hit)
        except (TypeError, ValueError):
            continue

    if not picked:
        return "", []

    parts = []
    sources = []
    for i, hit in enumerate(picked, 1):
        text = (hit.get("content") or hit.get("text") or "").strip()
        if not text:
            continue
        parts.append(f"[{i}] {text}")
        sources.append(
            {
                "index": i,
                "file_name": (hit.get("metadata") or {}).get("file_name", ""),
                "score": hit.get("score"),
            }
        )
    return "\n\n".join(parts), sources


def _resolve_system_prompt(session, agent) -> str:
    """解析智能体的系统提示词：优先引用提示词库，其次用直接书写的内容。"""
    if agent.prompt_id:
        from ..models import Prompt, PromptVersion

        prompt = session.query(Prompt).filter(Prompt.id == agent.prompt_id).first()
        if prompt:
            version_no = agent.prompt_version or prompt.current_version
            version = (
                session.query(PromptVersion)
                .filter(PromptVersion.prompt_id == prompt.id, PromptVersion.version == version_no)
                .first()
            )
            if version and (version.content or "").strip():
                return version.content.strip()
    return (agent.system_prompt or "").strip() or DEFAULT_SYSTEM


def _agent_call_labels(agent) -> Tuple[str, str]:
    """取智能体调用的标签：类型 + 协作模式。

    模式是用户可配的，未知取值统一记 ``unknown``——否则一个错配置就能
    在时序库里造出一条新标签。
    """
    agent_type = getattr(agent, "agent_type", None) or "single"
    if agent_type != "multi":
        return agent_type, "single"
    from ..models.agent import COLLAB_MODES

    try:
        mode = (agent.to_dict() or {}).get("collaboration_mode") or "sequential"
    except Exception:  # noqa: BLE001 - 标签取不到不许影响运行
        return agent_type, "unknown"
    return agent_type, mode if mode in COLLAB_MODES else "unknown"


class AgentRunner:
    """智能体执行器。"""

    @staticmethod
    async def run(
        agent,
        query: str,
        conversation_id: Optional[int] = None,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        """执行一个智能体（单智能体走此路径，多智能体转 run_multi）。

        挂载了技能或工具时走 **Function Calling 循环**：模型先决定调哪个，
        执行后把结果回灌，再让它继续——直到给出最终回答或用完步数。
        """
        track_agent_call(*_agent_call_labels(agent))

        if (agent.agent_type or "single") == "multi":
            return await AgentRunner.run_multi(agent, query, conversation_id, history)

        from ..core.database import DatabaseFactory

        with DatabaseFactory.session_scope() as session:
            system_prompt = _resolve_system_prompt(session, agent)
            data = agent.to_dict()
            kb_ids = data.get("knowledge_base_ids") or []

        context, sources = _retrieve(kb_ids, query)

        user_content = query
        if context:
            user_content = f"参考资料：\n{context}\n\n问题：{query}\n\n请依据参考资料回答；资料中没有的内容请明确说明。"

        messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for item in (history or [])[-8:]:
            if item.get("role") in ("user", "assistant") and item.get("content"):
                messages.append({"role": item["role"], "content": item["content"]})
        messages.append({"role": "user", "content": user_content})

        registry, schemas = _build_tool_registry(data)
        max_steps = int(agent.max_steps or 6)
        started = time.time()

        steps: List[Dict[str, Any]] = []
        if sources:
            steps.append({"step": len(steps) + 1, "name": "知识库检索", "detail": f"召回 {len(sources)} 条"})

        output = ""
        usage: Dict[str, int] = {}
        used_tools: List[str] = []

        try:
            for _round in range(max(1, max_steps)):
                output, usage, _elapsed, tool_calls = await _call_llm(
                    messages,
                    agent.model,
                    float(agent.temperature or 0.7),
                    tools=schemas or None,
                )

                if not tool_calls:
                    break

                # 把模型的「决定」记进对话，否则下一轮它不知道自己在等什么
                messages.append({"role": "assistant", "content": output or "", "tool_calls": tool_calls})

                for call in tool_calls:
                    name = ((call.get("function") or {}).get("name")) or ""
                    raw_args = (call.get("function") or {}).get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                    except (ValueError, TypeError):
                        args = {}

                    result = _execute_tool(registry, name, args)
                    used_tools.append(name)
                    steps.append(
                        {
                            "step": len(steps) + 1,
                            "name": f"调用 {name}",
                            "detail": _summarize_result(result),
                        }
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id") or "",
                            "name": name,
                            "content": json.dumps(result, ensure_ascii=False, default=str)[:4000],
                        }
                    )
        except Exception as exc:  # noqa: BLE001
            logger.error(f"智能体执行失败: {exc}")
            return {
                "status": "error",
                "agent_id": agent.id,
                "agent_name": agent.name,
                "error": str(exc),
                "steps": steps,
            }

        total_ms = int((time.time() - started) * 1000)
        steps.append({"step": len(steps) + 1, "name": "模型生成", "detail": f"{total_ms}ms"})

        return {
            "status": "success",
            "agent_id": agent.id,
            "agent_name": agent.name,
            "agent_type": "single",
            "answer": output,
            "sources": sources,
            "model": (agent.model or _settings()["model"]),
            "usage": usage,
            "elapsed_ms": total_ms,
            "tools_available": [s["function"]["name"] for s in schemas],
            "tools_used": used_tools,
            "steps": steps,
        }

    @staticmethod
    async def run_multi(
        agent,
        query: str,
        conversation_id: Optional[int] = None,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        """执行多智能体：按配置的协作模式调度成员。"""
        from ..core.database import DatabaseFactory
        from ..models import Agent as AgentModel
        from ..models.agent import AGGREGATE_MODES, COLLAB_MODES

        data = agent.to_dict()
        member_ids = data.get("members") or []
        mode = data.get("collaboration_mode") or "sequential"
        aggregate = data.get("aggregate_mode") or "summary"

        # 取值不在声明面里 = 配置里的东西链路做不到，**明说**，不再当成 sequential 静默跑
        if mode not in COLLAB_MODES:
            return {
                "status": "error",
                "agent_id": agent.id,
                "agent_name": agent.name,
                "error": f"未知的协作模式：{mode}（可选: {'、'.join(COLLAB_MODES)}）",
                "steps": [],
            }
        if aggregate not in AGGREGATE_MODES:
            return {
                "status": "error",
                "agent_id": agent.id,
                "agent_name": agent.name,
                "error": f"未知的汇总方式：{aggregate}（可选: {'、'.join(AGGREGATE_MODES)}）",
                "steps": [],
            }

        if not member_ids:
            return {
                "status": "error",
                "agent_id": agent.id,
                "agent_name": agent.name,
                "error": "该多智能体还没有配置成员",
                "steps": [],
            }

        with DatabaseFactory.session_scope() as session:
            members = session.query(AgentModel).filter(AgentModel.id.in_(member_ids), AgentModel.enabled == 1).all()
            # 保持配置顺序，而不是数据库返回顺序
            order = {mid: i for i, mid in enumerate(member_ids)}
            members = sorted(members, key=lambda m: order.get(m.id, 999))
            member_snapshot = [
                {
                    "id": m.id,
                    "name": m.name,
                    "model": m.model,
                    "temperature": m.temperature,
                    "system_prompt": _resolve_system_prompt(session, m),
                    "kb_ids": m.to_dict().get("knowledge_base_ids") or [],
                }
                for m in members
            ]

        if not member_snapshot:
            return {
                "status": "error",
                "agent_id": agent.id,
                "agent_name": agent.name,
                "error": "配置的成员智能体都不存在或已停用",
                "steps": [],
            }

        started = time.time()
        steps: List[dict] = []
        usage_total: Dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def _accumulate(usage: Dict[str, Any]):
            for key in usage_total:
                try:
                    usage_total[key] += int(usage.get(key) or 0)
                except (TypeError, ValueError):
                    pass

        async def _invoke(member: dict, user_input: str) -> str:
            """调用单个成员智能体。"""
            ctx, _sources = _retrieve(member["kb_ids"], user_input)
            content = user_input if not ctx else f"参考资料：\n{ctx}\n\n任务：{user_input}"
            msgs = [
                {"role": "system", "content": member["system_prompt"] or DEFAULT_SYSTEM},
                {"role": "user", "content": content},
            ]
            out, usage, _ms, _tc = await _call_llm(msgs, member["model"], float(member["temperature"] or 0.7))
            _accumulate(usage)
            return out

        try:
            if mode == "parallel":
                results = await asyncio.gather(*[_invoke(m, query) for m in member_snapshot], return_exceptions=True)
                chunks = []
                for member, res in zip(member_snapshot, results):
                    if isinstance(res, Exception):
                        steps.append({"step": len(steps) + 1, "name": member["name"], "detail": f"失败：{res}"})
                        continue
                    steps.append({"step": len(steps) + 1, "name": member["name"], "detail": f"输出 {len(res)} 字"})
                    chunks.append(f"【{member['name']}】\n{res}")
                answer, usage, detail = await _merge_results(
                    aggregate, chunks, query, agent.model, float(agent.temperature or 0.7), "专家意见"
                )
                _accumulate(usage)
                steps.append({"step": len(steps) + 1, "name": "汇总", "detail": detail})

            elif mode == "hierarchical":
                # 协调者先分解任务
                plan, usage, _ms, _tc = await _call_llm(
                    [
                        {
                            "role": "system",
                            "content": "你是任务协调者。把用户任务拆解为若干子任务，"
                            "每个子任务一行，用「序号. 子任务」的格式输出，不要多余解释。",
                        },
                        {"role": "user", "content": query},
                    ],
                    agent.model,
                    float(agent.temperature or 0.7),
                )
                _accumulate(usage)
                steps.append({"step": 1, "name": "任务分解", "detail": plan[:120]})

                subtasks = [
                    line.strip() for line in (plan or "").splitlines() if line.strip() and line.strip()[0].isdigit()
                ] or [query]

                # 子任务轮流分配给成员
                outputs = []
                for i, task in enumerate(subtasks):
                    member = member_snapshot[i % len(member_snapshot)]
                    try:
                        out = await _invoke(member, task)
                        outputs.append(f"【{task}】\n{out}")
                        steps.append({"step": len(steps) + 1, "name": f"{member['name']} 执行", "detail": task[:60]})
                    except Exception as exc:  # noqa: BLE001
                        steps.append(
                            {"step": len(steps) + 1, "name": f"{member['name']} 失败", "detail": str(exc)[:80]}
                        )

                answer, usage, detail = await _merge_results(
                    aggregate, outputs, query, agent.model, float(agent.temperature or 0.7), "子任务结果"
                )
                _accumulate(usage)
                steps.append({"step": len(steps) + 1, "name": "汇总", "detail": detail})

            elif mode == "sequential":
                current = query
                answer = ""
                for i, member in enumerate(member_snapshot):
                    try:
                        out = await _invoke(member, current)
                    except Exception as exc:  # noqa: BLE001
                        steps.append({"step": i + 1, "name": member["name"], "detail": f"失败：{exc}"})
                        continue

                    text = (out or "").strip()
                    if not text:
                        # 空输出不能覆盖已有答案，否则整条链的结果会被清空
                        steps.append({"step": i + 1, "name": member["name"], "detail": "无输出，保留上一步结果"})
                        continue

                    answer = text
                    steps.append({"step": i + 1, "name": member["name"], "detail": f"输出 {len(text)} 字"})
                    # 传给下一步时截断，避免上下文过长导致后续调用变慢或返回空
                    current = f"上一步的结果：\n{text[:2000]}\n\n原始问题：{query}\n请在此基础上继续完善。"

        except Exception as exc:  # noqa: BLE001
            logger.error(f"多智能体执行失败: {exc}")
            return {
                "status": "error",
                "agent_id": agent.id,
                "agent_name": agent.name,
                "error": str(exc),
                "steps": steps,
            }

        return {
            "status": "success",
            "agent_id": agent.id,
            "agent_name": agent.name,
            "agent_type": "multi",
            "collaboration_mode": mode,
            "answer": answer,
            "sources": [],
            "model": agent.model or _settings()["model"],
            "usage": usage_total,
            "elapsed_ms": int((time.time() - started) * 1000),
            "member_count": len(member_snapshot),
            "steps": steps,
        }
