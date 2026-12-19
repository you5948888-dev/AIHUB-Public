"""可插拔Skill系统"""

import inspect
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class SkillParameter:
    """Skill参数定义"""

    name: str
    type: str
    description: str
    required: bool = True
    default: Any = None


class BaseSkill(ABC):
    """Skill基类"""

    name: str = ""
    description: str = ""
    version: str = "1.0.0"
    parameters: List[SkillParameter] = []

    @abstractmethod
    def execute(self, **kwargs) -> Any:
        """执行Skill"""
        pass

    def get_schema(self) -> Dict[str, Any]:
        """获取Schema (用于Function Calling)"""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": {
                "type": "object",
                "properties": {p.name: {"type": p.type, "description": p.description} for p in self.parameters},
                "required": [p.name for p in self.parameters if p.required],
            },
        }

    def validate_parameters(self, **kwargs) -> Dict[str, Any]:
        """验证参数"""
        validated = {}
        for param in self.parameters:
            if param.name in kwargs:
                validated[param.name] = kwargs[param.name]
            elif param.required:
                raise ValueError(f"缺少必需参数: {param.name}")
            else:
                validated[param.name] = param.default
        return validated


class SkillRegistry:
    """Skill注册表"""

    def __init__(self):
        self.skills: Dict[str, BaseSkill] = {}
        self.categories: Dict[str, List[str]] = {}

    def register(self, skill: BaseSkill, category: str = "general"):
        """注册Skill"""
        self.skills[skill.name] = skill
        if category not in self.categories:
            self.categories[category] = []
        if skill.name not in self.categories[category]:
            self.categories[category].append(skill.name)

    def get(self, name: str) -> Optional[BaseSkill]:
        """获取Skill"""
        return self.skills.get(name)

    def list_skills(self, category: str = None) -> List[str]:
        """列出Skill"""
        if category:
            return self.categories.get(category, [])
        return list(self.skills.keys())

    def list_categories(self) -> List[str]:
        """列出分类"""
        return list(self.categories.keys())

    def get_schemas(self, category: str = None) -> List[Dict[str, Any]]:
        """获取Schema列表"""
        skills = self.list_skills(category)
        return [self.skills[name].get_schema() for name in skills if name in self.skills]

    def execute(self, name: str, **kwargs) -> Any:
        """执行Skill"""
        skill = self.get(name)
        if not skill:
            from ..core.exceptions import ExceptionFactory

            raise ExceptionFactory.not_found(f"技能不存在: {name}")

        validated_params = skill.validate_parameters(**kwargs)
        return skill.execute(**validated_params)


# ============================================================
# 内置 Skill
# ============================================================


class SkillNotConfiguredError(RuntimeError):
    """Skill 依赖的外部条件未满足。

    刻意用异常而非返回空结果：返回空会让人以为「执行了但没结果」，
    而实际上是「根本没执行」——这两者的排查方向完全不同。
    """


class SearchSkill(BaseSkill):
    """搜索互联网。

    需要外部搜索服务。未配置时**明确报错**，而不是返回空列表——
    空列表会被误读成「搜过了，没有相关结果」。
    """

    name = "search"
    description = "搜索互联网获取信息（需配置搜索服务）"
    parameters = [
        SkillParameter(name="query", type="string", description="搜索查询", required=True),
        SkillParameter(name="max_results", type="integer", description="最大结果数", required=False, default=5),
    ]

    def execute(self, query: str, max_results: int = 5, **kwargs) -> Dict[str, Any]:
        raise SkillNotConfiguredError(
            "搜索服务未配置。可设置 SEARCH_API_URL 与 SEARCH_API_KEY 启用，" "或在 skills/ 目录放一个自定义搜索 skill。"
        )


class ScraperSkill(BaseSkill):
    """抓取网页正文。

    用 httpx 真实抓取；只取文本，并限制长度，避免把整个页面塞进上下文。
    """

    name = "scraper"
    description = "抓取网页内容"
    parameters = [
        SkillParameter(name="url", type="string", description="网页URL", required=True),
        SkillParameter(name="max_chars", type="integer", description="最大返回字符数", required=False, default=4000),
    ]

    def execute(self, url: str, max_chars: int = 4000, **kwargs) -> Dict[str, Any]:
        import re as _re

        import httpx

        target = (url or "").strip()
        if not target.startswith(("http://", "https://")):
            return {"url": url, "error": "只支持 http/https 地址"}

        try:
            resp = httpx.get(
                target,
                timeout=15.0,
                follow_redirects=True,
                headers={"User-Agent": "AIHUB-Scraper/1.0"},
            )
        except Exception as exc:  # noqa: BLE001
            return {"url": target, "error": f"抓取失败: {type(exc).__name__}: {exc}"}

        if resp.status_code >= 400:
            return {"url": target, "status": resp.status_code, "error": f"HTTP {resp.status_code}"}

        html = resp.text or ""
        # 去掉脚本与样式，再剥标签——只留可见文本
        html = _re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
        text = _re.sub(r"(?s)<[^>]+>", " ", html)
        text = _re.sub(r"\s+", " ", text).strip()

        return {
            "url": target,
            "status": resp.status_code,
            "content": text[:max_chars],
            "truncated": len(text) > max_chars,
            "total_chars": len(text),
        }


class CalculatorSkill(BaseSkill):
    """数学计算。

    用 AST 白名单求值，**不用 eval**——eval 能执行任意 Python 代码，
    把用户输入直接喂进去等于开了个后门。
    """

    name = "calculator"
    description = "执行数学计算（支持四则运算、幂、取模与少量函数）"
    parameters = [
        SkillParameter(name="expression", type="string", description="数学表达式，如 (1+2)*3", required=True),
    ]

    def execute(self, expression: str, **kwargs) -> Dict[str, Any]:
        from .safe_math import UnsafeExpressionError, safe_eval

        try:
            result = safe_eval(expression)
            return {"expression": expression, "result": result}
        except UnsafeExpressionError as exc:
            return {"expression": expression, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"expression": expression, "error": f"{type(exc).__name__}: {exc}"}


class CodeExecutionSkill(BaseSkill):
    """执行 Python 代码。

    **默认禁用**：在服务端执行任意代码的风险过高，不适合默认开放。
    这里如实说明未启用，而不是返回一个假结果——
    假结果会让人以为「代码跑过了」，比报错更危险。
    """

    name = "code_execution"
    description = "执行 Python 代码（默认禁用，需在受控沙箱中自行实现）"
    parameters = [
        SkillParameter(name="code", type="string", description="Python代码", required=True),
    ]

    def execute(self, code: str, **kwargs) -> Dict[str, Any]:
        raise SkillNotConfiguredError(
            "代码执行默认禁用。服务端执行任意代码风险过高，"
            "如需启用请在受控沙箱中实现自定义 skill 并放入 skills/ 目录。"
        )


# ============================================================
# 全局注册表
# ============================================================

_skill_registry = None
_load_summary: Dict[str, Any] = {}


def get_skill_registry(reload: bool = False) -> SkillRegistry:
    """获取全局 Skill 注册表。

    首次调用时注册内置 skill，并扫描 ``skills/`` 目录加载自定义 skill。
    ``reload=True`` 会重建注册表——用于改了自定义 skill 后即时生效。
    """
    global _skill_registry
    if _skill_registry is not None and not reload:
        return _skill_registry

    registry = SkillRegistry()
    registry.register(SearchSkill(), category="search")
    registry.register(ScraperSkill(), category="search")
    registry.register(CalculatorSkill(), category="utility")
    registry.register(CodeExecutionSkill(), category="code")

    global _load_summary
    try:
        from .loader import load_into_registry

        _load_summary = load_into_registry(registry)
        if _load_summary["loaded_count"] or _load_summary["failures"]:
            from ..core import get_logger

            get_logger("skills").info(
                f"自定义 skill 加载：成功 {_load_summary['loaded_count']}，" f"失败 {len(_load_summary['failures'])}"
            )
    except Exception as exc:  # noqa: BLE001
        from ..core import get_logger

        get_logger("skills").warning(f"扫描自定义 skill 失败（仅用内置）: {exc}")
        _load_summary = {
            "directory": "",
            "loaded": [],
            "loaded_count": 0,
            "failures": [{"file": "-", "error": str(exc)}],
        }

    _skill_registry = registry
    return registry


def last_load_summary() -> Dict[str, Any]:
    """返回最近一次自定义 skill 加载的摘要。

    供 reload 接口报告「这次加载了什么、有没有失败」，
    避免调用方重复扫描导致「同名已存在」的误报。
    """
    return dict(_load_summary)
