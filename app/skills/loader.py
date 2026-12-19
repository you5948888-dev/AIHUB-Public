"""可插拔 Skill 加载器。

从指定目录扫描 ``.py`` 文件，找出 ``BaseSkill`` 子类并实例化注册——
新增 skill 只需放一个文件进去，不必改框架代码。

**安全边界**：加载即执行文件顶层代码，等同于运行该文件。
因此只从项目内的 ``skills/`` 目录加载，不接受运行时传入的任意路径。
"""

import importlib.util
import inspect
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from ..core import get_logger
from . import BaseSkill

logger = get_logger("skills.loader")

# 默认扫描目录：项目根下的 skills/
DEFAULT_SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"

# 单个 skill 文件的命名约定：不以 _ 开头、非 __init__
_SKIP_PREFIX = ("_", ".")


def _load_module(path: Path):
    """按文件路径加载模块，模块名带前缀避免与项目模块重名。"""
    mod_name = f"af_skill_{path.stem}"
    if mod_name in sys.modules:
        # 支持热重载：先移除旧模块，否则改了文件不生效
        del sys.modules[mod_name]

    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def discover_skills(directory: Path = None) -> Tuple[List[Tuple[BaseSkill, str]], List[dict]]:
    """扫描目录，返回 ``([(skill, category)], [失败记录])``。

    单个文件出错不影响其余——否则一个写坏的 skill 会让整个目录加载不了。
    """
    directory = Path(directory or DEFAULT_SKILLS_DIR)
    found: List[Tuple[BaseSkill, str]] = []
    failures: List[dict] = []

    if not directory.exists():
        return found, failures

    for path in sorted(directory.glob("*.py")):
        if path.name.startswith(_SKIP_PREFIX):
            continue
        try:
            module = _load_module(path)
        except Exception as exc:  # noqa: BLE001
            failures.append({"file": path.name, "error": f"{type(exc).__name__}: {exc}"})
            logger.warning(f"加载 skill 文件失败 {path.name}: {exc}")
            continue

        category = getattr(module, "SKILL_CATEGORY", "custom")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if not issubclass(obj, BaseSkill) or obj is BaseSkill:
                continue
            # 只收本文件定义的类，避免把 import 进来的基类也算上
            if obj.__module__ != module.__name__:
                continue
            if inspect.isabstract(obj):
                continue
            try:
                instance = obj()
            except Exception as exc:  # noqa: BLE001
                failures.append({"file": path.name, "error": f"实例化 {obj.__name__} 失败: {exc}"})
                continue
            if not getattr(instance, "name", ""):
                failures.append({"file": path.name, "error": f"{obj.__name__} 未定义 name"})
                continue
            found.append((instance, category))

    return found, failures


def load_into_registry(registry, directory: Path = None) -> dict:
    """把目录里的 skill 注册进给定注册表。

    返回加载摘要，便于在界面上看到「这次加载了什么、有没有失败」。
    """
    skills, failures = discover_skills(directory)
    loaded = []
    for skill, category in skills:
        # 自定义 skill 不覆盖同名的内置 skill——内置的更可靠
        if skill.name in registry.skills:
            failures.append({"file": skill.name, "error": "同名 skill 已存在，跳过"})
            continue
        registry.register(skill, category=category)
        loaded.append({"name": skill.name, "category": category})

    return {
        "directory": str(directory or DEFAULT_SKILLS_DIR),
        "loaded": loaded,
        "loaded_count": len(loaded),
        "failures": failures,
    }
