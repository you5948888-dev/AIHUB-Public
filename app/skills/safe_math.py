"""安全表达式求值。

计算器 skill 需要算数，但不能用 ``eval``——它能执行任意 Python 代码。
这里只放行字面量与四则运算，其余一律拒绝。
"""

import ast
import operator
from typing import Any, Union

# 允许的二元运算符
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

# 允许的一元运算符
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

# 允许的函数调用
_ALLOWED_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "int": int,
    "float": float,
}

# 幂运算上限：避免 9**9**9 这类把内存打满
_MAX_POWER = 1000


class UnsafeExpressionError(ValueError):
    """表达式包含不允许的语法。"""


def _eval_node(node: ast.AST) -> Union[int, float]:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        raise UnsafeExpressionError(f"不允许的常量类型: {type(node.value).__name__}")

    if isinstance(node, ast.BinOp):
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise UnsafeExpressionError(f"不允许的运算符: {type(node.op).__name__}")
        left, right = _eval_node(node.left), _eval_node(node.right)
        if op is operator.pow and (abs(right) > _MAX_POWER or abs(left) > 10**6):
            raise UnsafeExpressionError("幂运算超出安全范围")
        return op(left, right)

    if isinstance(node, ast.UnaryOp):
        op = _UNARY_OPS.get(type(node.op))
        if op is None:
            raise UnsafeExpressionError(f"不允许的一元运算符: {type(node.op).__name__}")
        return op(_eval_node(node.operand))

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_FUNCS:
            raise UnsafeExpressionError("只允许调用 abs / round / min / max / sum / int / float")
        if node.keywords:
            raise UnsafeExpressionError("不支持关键字参数")
        return _ALLOWED_FUNCS[node.func.id](*[_eval_node(a) for a in node.args])

    if isinstance(node, (ast.Tuple, ast.List)):
        return [_eval_node(e) for e in node.elts]

    raise UnsafeExpressionError(f"不支持的表达式: {type(node).__name__}")


def safe_eval(expression: str) -> Any:
    """安全求值数学表达式。

    只支持数字、四则运算、幂、取模与少量数学函数。
    任何属性访问、下标、赋值、lambda、导入等一律拒绝。
    """
    text = (expression or "").strip()
    if not text:
        raise UnsafeExpressionError("表达式为空")
    if len(text) > 200:
        raise UnsafeExpressionError("表达式过长")

    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise UnsafeExpressionError(f"表达式语法错误: {exc.msg}") from exc

    return _eval_node(tree)
