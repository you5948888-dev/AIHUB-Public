"""把 Skill 适配成运行时工具。

Skill 与 Tool 的差别只在方法名（``get_schema`` vs ``to_schema``）与
错误语义上。适配器让两者可以混用——智能体不必区分「这是工具还是技能」，
前端也就能用同一套勾选界面管理。

这样「可插拔」才完整：不只是后端能加载，而是**每个智能体、每次对话
都能挑自己要用的技能**。
"""

from typing import Any, Dict, Optional

from ..core import get_logger

logger = get_logger("runtime.skill_tool")


class SkillTool:
    """把 ``BaseSkill`` 包装成运行时工具。

    实现 ``to_schema`` / ``validate_parameters`` / ``execute``，
    与 ``FunctionTool`` 接口一致，可直接放进 ``SimpleToolRegistry``。
    """

    def __init__(self, skill) -> None:
        self._skill = skill
        self.name = skill.name
        self.description = getattr(skill, "description", "") or ""
        self.version = getattr(skill, "version", "1.0.0")

    @property
    def skill(self):
        """返回被包装的技能，便于取参数定义。"""
        return self._skill

    def to_schema(self) -> Dict[str, Any]:
        """生成 OpenAI Function Calling 格式的定义。"""
        return {"type": "function", "function": self._skill.get_schema()}

    def validate_parameters(self, **kwargs: Any) -> Dict[str, Any]:
        """参数校验交给技能自身——它知道哪些必填、默认值是什么。"""
        return self._skill.validate_parameters(**kwargs)

    def execute(self, **kwargs: Any) -> Any:
        """执行技能。

        ``SkillNotConfiguredError``（依赖未配置）与参数错误都转成
        可读的返回值，而不是抛出去中断整轮对话——
        模型看到明确的失败原因，往往能自己换个方式回答。
        """
        from ..skills import SkillNotConfiguredError

        try:
            return self._skill.execute(**kwargs)
        except SkillNotConfiguredError as exc:
            logger.info(f"技能 {self.name} 不可用: {exc}")
            return {"error": str(exc), "skill": self.name, "reason": "not_configured"}
        except ValueError as exc:
            return {"error": f"参数不合法：{exc}", "skill": self.name, "reason": "bad_params"}
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"技能 {self.name} 执行失败: {exc}")
            return {"error": f"{type(exc).__name__}: {exc}", "skill": self.name, "reason": "failed"}


def build_skill_tools(names: Optional[list] = None) -> list:
    """按名称列表构建 SkillTool 实例。

    Args:
        names: 技能名列表；为空则返回全部已启用的技能

    名称不存在的会被跳过并记日志——配置里残留了已删除的技能名，
    不该让整轮执行失败。
    """
    from ..skills import get_skill_registry

    registry = get_skill_registry()
    available = registry.list_skills()
    if not names:
        names = available

    tools = []
    for name in names:
        if name not in available:
            logger.debug(f"跳过不存在的技能: {name}")
            continue
        skill = registry.get(name)
        if skill is not None:
            tools.append(SkillTool(skill))
    return tools
