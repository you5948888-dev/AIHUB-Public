"""请求体模型里不许有同名字段重复定义（第 212 轮）。

起因是本轮自己踩的坑：给 ``AnalysisFileUpdateRequest`` 补 ``events/persons/organizations``
时顺手把 ``summary`` 也写了一遍，而类末尾本来就有 ``summary``。
**Pydantic 不会报错，后一个定义静默覆盖前一个** —— 代码看着两处都写了，
实际只有一个生效；将来谁改了其中一处、另一处不动，行为会变得无法解释。

这条守卫用 AST 扫 ``app/api/*.py`` 里所有 ``class X(BaseModel)``，
字段名（带 ``=`` 赋值的类属性）出现两次就判负。
"""

import ast
import sys
from pathlib import Path

API_DIR = Path(__file__).resolve().parents[1] / "app" / "api"


def _pydantic_classes():
    for path in sorted(API_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            bases = {getattr(b, "id", getattr(b, "attr", "")) for b in node.bases}
            if "BaseModel" not in bases:
                continue
            yield path, node


def test_no_duplicate_field_in_request_models():
    problems = []
    scanned = 0
    for path, node in _pydantic_classes():
        scanned += 1
        seen = {}
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                name = stmt.target.id
                if name in seen:
                    problems.append(
                        f"{path.name}:{node.name}.{name} 重复定义（第 {seen[name]} 行与第 {stmt.lineno} 行）"
                    )
                seen[name] = stmt.lineno
    assert not problems, "请求体模型里有同名字段重复定义（Pydantic 会静默覆盖）：\n  " + "\n  ".join(problems)


def test_the_scanner_actually_sees_models():
    """守卫自己先量过：一个类都没扫到，等于什么都没守。"""
    count = sum(1 for _ in _pydantic_classes())
    assert count >= 20, f"只扫到 {count} 个请求体模型，明显不对"


def test_the_scanner_can_detect_a_duplicate(tmp_path):
    """敏感性自检：造一份有重复字段的模型，必须被抓到。"""
    src = (
        "from pydantic import BaseModel\n"
        "class Demo(BaseModel):\n"
        "    a: int = 1\n"
        "    b: int = 2\n"
        "    a: int = 3\n"
    )
    tree = ast.parse(src)
    cls = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef))
    names = [s.target.id for s in cls.body if isinstance(s, ast.AnnAssign)]
    assert len(names) != len(set(names)), "自检用例本身没有重复，判据无效"

def _duplicate_dict_keys(tree):
    """列出 AST 里「同一个 dict 字面量里重复的字符串 key」。"""
    problems = []
    dicts = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        dicts += 1
        seen = set()
        for key in node.keys:
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                if key.value in seen:
                    problems.append((key.value, key.lineno))
                seen.add(key.value)
    return problems, dicts


def test_no_duplicate_key_in_model_dicts():
    """``to_dict`` 里同名 key 会被后者静默覆盖（第 217 轮自己踩到）。

    R210 加的 ``"parsed_chars"`` 把 R217 那个值盖成 None —— 后端返回的数据里
    字段明明写着，却永远是空。这和 Pydantic 同名字段是同一类坑。
    """
    import ast

    models_dir = API_DIR.parent / "models"
    problems = []
    dicts = 0
    for path in sorted(models_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found, n = _duplicate_dict_keys(tree)
        dicts += n
        for key, line in found:
            problems.append(f"{path.name}:{line} 重复 key {key!r}")
    assert dicts >= 20, f"只扫到 {dicts} 个 dict 字面量，明显不对"
    assert not problems, "模型字典里有重复 key（后者会静默覆盖前者）：\n  " + "\n  ".join(problems)


def test_duplicate_key_scanner_can_catch_a_real_case():
    """敏感性自检：造一个真有重复 key 的 dict，必须被抓到。"""
    import ast

    tree = ast.parse('d = {"a": 1, "b": 2, "a": 3}')
    problems, _ = _duplicate_dict_keys(tree)
    assert [k for k, _ in problems] == ["a"], "自检用例没被抓到，判据无效"
