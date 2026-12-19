#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_request_field_consumption.py —— 接口**收下的字段，必须有人读**（W11 / A）。

第 114 轮新增。直接起因是第 113 轮的 W10：
``app/api/rag_chat_api.py`` 的 ``RAGOptions`` 声明了
``search_type`` / ``top_k`` / ``multi_query`` / ``hyde`` / ``rerank`` 五个选项，
docstring 还举了 ``{"options": {"search_type":"hybrid","multi_query":true,…}}`` 的例子，
而 RAG 链路真正读的是另一条路上的 ``strategy`` 参数 ——
**这四个字段收下之后没人读**（``hyde`` 更是全仓没有任何实现）。
前端照常能发、后端照常 200、响应照常带出结果，
于是「这个能力有」在接口文档、界面、代码三处都成立，只在**执行链**上不成立。

门 C（取值链）看的是「界面取的字段后端有没有」，门 D（页面走查）看的是
「页面画没画出来」，两者都**看不见这一类**：字段是**请求方向**的，
不读它不会报错、不会空态、也不会少画一块卡片。

## 判据

1. **路由解析还活着**：``app/api`` 里解析出的路由数、其中带 Pydantic 请求体的路由数，
   必须等于登记值 —— 解析烂了会「一个字段都不用判」，与「全都读了」同形；
2. **读不出来的文件必须为 0**（第 45 轮的第三种状态）；
3. **每个请求体字段都要有读取点**（**嵌套模型也算请求体**：``req.options``
   把 ``RAGOptions`` 带进链路，它自己的字段一样要有人读 —— W10 正是藏在这一层）：
   * ``body.field`` / ``body.options.top_k`` —— 属性链逐层记账；
   * ``o = body.options`` 之类的**转手变量**（小型不动点，认两层）；
   * **一层传递**：把模型对象（或它的子模型）传给别的函数 ——
     按实参位置/关键字对上被调函数的形参名，进去看它读没读 ``那个形参.field``；
   * **整包转发**（``model_dump()`` / ``dict()`` / ``{**body}``）：字段不再以名字出现，
     这一条**单独计数并等于登记值**，不许悄悄变多 —— 每多一个「整包转发」
     就多一处尺子看不见的地方；
4. **新的未读字段必须为 0** —— 确实要留（例如只做校验、做存储）就得进
   ``FIELD_OK`` 写清理由与出处；
5. **``FIELD_OK`` 不许腐烂** —— 字段补上读取点后必须同轮撤条。

**范围**：只在**已接线**模块里找读取点（口径来自 ``_module_graph``，
与 ``check_enum_branch_coverage`` 同一把图）。理由是「只有一个没接线的模块读它」
等于没人读 —— 那正是 W10 里 ``hyde`` 的样子：唯一的字符串 ``"hyde"``
出现在 ``app/retrieval/retrieval_cache.py``，而那个模块本身没接线（W10；
该模块连同 W10 那一簇已在第 115 轮删除，现在 ``hyde`` 连「有个死模块读它」都没了）。

用法：
    python scripts/check_request_field_consumption.py [--self-check] [--list]
退出码同共享尺子。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import _module_graph as graph  # noqa: E402
from scripts._ui_ruler import Ruler  # noqa: E402
from scripts.check_unwired_modules import REEXPORT_UNWIRED  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
API_DIR = APP / "api"

#: 第 114 轮现场实测（改 app/ 后必须同轮回填；少一个/多一个都判负）。
#: 模块/可达数的登记在 ``check_enum_branch_coverage`` 与 ``check_unwired_modules``，
#: 本尺子只用图定范围，所以不重复登记那两个数。
#: ``app/api`` 里带路径装饰器的函数数（解析器的存活度：塌了会「一个字段都不用判」）。
#: 第 118 轮删掉三个 /api/agents/routing/* 端点：262 → 259，带请求体 88 → 87。
#: 第 119 轮新增 POST /api/runtime/runs/{run_id}/resume（W36）：259 → 260，87 → 88。
#: 第 125 轮新增 PUT /api/content/records/{record_id}（画布保存回写）：260 → 261，88 → 89。
#: 第 144 轮新增 GET /api/auth/captcha（登录验证码，无请求体）：261 → 262，89 → 89。
#: 第 149 轮新增入库任务面 5 条（summary / list / detail / retry / cancel，
#: 都不收 Pydantic 请求体）：262 → 267，89 → 89。
#: 第 210 轮：**267 → 268 / 89 → 90**。多出来的是第 206 轮的
#: ``POST /api/datasets/answers/generate``（问答对批量生成答案，收 Pydantic 请求体）——
#: 那一轮没跑门 C，这把尺子就一直抱着旧数字。本轮逐条核过：新增的正是它。
#: 第 216 轮：新增 /api/training-models 的 列表/创建/删除/克隆 四条（只有创建收请求体）：
#: 268 → 272，90 → 91。
#: 第 217 轮：新增 /api/analysis/files/upload 与 /api/analysis/files/{id}/download
#: （multipart 上传不收 Pydantic 请求体，下载无请求体）：272 → 274，91 → 91。
#: 第 270 轮：新增 /api/feedbacks/issues 的提交与列表（提交收 SubmitIssueRequest，
#: 列表无请求体）；同批还加了 content 的 /api/content/records/{id}/sync-kb
#: （无请求体）与 datasets 的 PUT /api/datasets/{id}/samples/{id}（收请求体）：
#: 274 → 278，91 → 93。四条都逐条核过（``git diff HEAD -- app/api/`` 的 +@router 行）。
#: 第 231 轮：新增 GET /api/analysis/files/{id}/content（「查看原文」就地展开正文，
#: 路径参数 + 无请求体）：278 → 279，93 → 93。
#: 第 248 轮加 PPT 素材三个端点（POST/GET /api/ppt/materials、DELETE …/{id}）：279 → 282。
MEASURED_ROUTES = 282
#: 其中「参数注解是全仓某个 Pydantic 模型」= 有请求体可判的路由数。
MEASURED_BODY_ROUTES = 93
#: **整包转发**（``model_dump()`` / ``{**body}`` / ``f(**body)``）的路由数。
#: 这些地方的字段不再以名字出现，尺子**看不见里面**，所以单独钉一个精确值：
#: 每多一个，就是多一处「删字段不会报警」的盲区，必须有人过目。
MEASURED_PASSTHROUGH = 10

#: 判定条数（``main()`` 里 check 的次数，第 114 轮实测 8）。
MIN_CHECKS = 8

#: **未读字段登记表**：``(模块名, 模型名, 字段)`` → 理由与出处。
#: 新增未读字段 = 判失败；字段补上读取 = 判「清单腐烂」，必须同轮撤条。
FIELD_OK: dict[tuple[str, str, str], str] = {
    # 第 114 轮裁定：见 .iteration-refinement/decisions.md D21 的 W1/W10 条目
}

_METHODS = ("get", "post", "put", "patch", "delete")
_DUMP_FUNCS = ("model_dump", "dict", "json")


class _Models:
    """全仓的 Pydantic 模型：类名 → 字段，字段 → 类型里的模型名。"""

    def __init__(self) -> None:
        self.fields: dict[str, list[str]] = {}
        self.field_ann: dict[tuple[str, str], str] = {}
        self.module_of: dict[str, str] = {}
        self.bodies: dict[str, list[tuple[str, ast.FunctionDef]]] = {}  # 函数名 → [(模块, 定义)]
        self.unread: list[tuple[str, str]] = []

    def model_of_field(self, model: str, field: str) -> str | None:
        """``(RAGQueryRequest, "options")`` → ``"RAGOptions"``；不是模型就返回 None。"""
        return _model_ref(self.field_ann.get((model, field), ""), self.fields)

    def load(self, app_dir: Path, scope: set[str], entry_pkg: str) -> None:
        for py in sorted(app_dir.rglob("*.py")):
            try:
                tree = ast.parse(py.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, SyntaxError) as exc:
                self.unread.append((str(py), type(exc).__name__))
                continue
            if _module_of(py, app_dir, entry_pkg) not in scope:
                continue
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and _is_model(node):
                    names = []
                    for stmt in node.body:
                        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                            if _is_classvar(stmt):
                                continue
                            names.append(stmt.target.id)
                            self.field_ann[(node.name, stmt.target.id)] = ast.unparse(stmt.annotation)
                    if names:
                        self.fields[node.name] = names
                        self.module_of[node.name] = _module_of(py, app_dir, entry_pkg)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    # 按 (模块, 名字) 存：`_retrieve` 在 app/agents/runner.py 与
                    # app/api/rag_chat_api.py 里**各有一个**，只按名字取第一个会连错边
                    # （第 114 轮实测：options.top_k 的读取点因此被记到别的同名函数上）。
                    self.bodies.setdefault(node.name, []).append((_module_of(py, app_dir, entry_pkg), node))


def _model_ref(ann: str, fields: dict[str, list[str]]) -> str | None:
    """从注解文本里取模型名：``RAGOptions`` / ``Optional[X]`` / ``List[X]`` / ``"X"`` 都算。

    **只看是否恰好是全仓某个模型的名字**，不做作用域解析 ——
    同名类型会误绑，误绑的方向是「多认了一层消费」（漏报），不是冤枉人。
    """
    for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", ann or ""):
        if tok in fields:
            return tok
    return None


def _is_classvar(stmt: ast.AnnAssign) -> bool:
    s = ast.unparse(stmt.annotation)
    return s.startswith("ClassVar") or s.startswith("typing.ClassVar")


def _is_model(node: ast.ClassDef) -> bool:
    return any("BaseModel" in ast.unparse(b) for b in node.bases)


def _module_of(py: Path, app_dir: Path, entry_pkg: str) -> str:
    parts = list(py.relative_to(app_dir.parent).parts)[:-1] + [py.stem]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def routes(app_dir: Path, entry_pkg: str, scope: set[str], models: _Models):
    """返回 ``(路由列表, 读不出来的清单)``；路由 = (模块, 方法, 路径, 处理函数名, 模型名)。

    只认**装饰器带路径实参**的 FastAPI 路由；``response_model=`` 是响应方向，
    不在本尺子的判据里（响应字段少了由门 C / check_field_contract 管）。
    """
    out = []
    for py in sorted((app_dir / "api").rglob("*.py")):
        mod = _module_of(py, app_dir, entry_pkg)
        if mod not in scope:
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            models.unread.append((str(py), type(exc).__name__))
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            path = _route_path(node)
            if not path:
                continue
            model = _body_model(node, models)
            out.append((mod, path[0], path[1], node.name, model, node))
    return out


def _route_path(node) -> tuple[str, str] | None:
    for dec in node.decorator_list:
        if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
            continue
        if dec.func.attr not in _METHODS or not dec.args:
            continue
        first = dec.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return dec.func.attr, first.value
    return None


def _body_model(node, models: _Models) -> str | None:
    """请求体参数：注解是全仓某个模型类名（不含 ``Optional[...]`` 之类的包装）。"""
    for a in node.args.args + node.args.kwonlyargs:
        ann = ast.unparse(a.annotation) if a.annotation else ""
        if ann in models.fields:
            return ann
    return None


def _chain_models(node: ast.AST | None, var_model: dict[str, str], models: "_Models"):
    """属性链 → ``(起点模型, [(模型, 字段), ...], 末端表达式所属模型)``。

    ``req.options.top_k`` → ``("RAGQueryRequest", [(RAGQueryRequest,'options'),
    (RAGOptions,'top_k')], None)``；``req.options`` 的末端是 ``RAGOptions``。
    基名不是已绑定的变量时返回 ``(None, [], None)`` —— 认不出就算没读，
    这是**漏报方向**，符合「宁可漏报也不冤枉」。
    """
    attrs: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        attrs.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name) or cur.id not in var_model:
        return None, [], None
    start_model = var_model[cur.id]
    model = start_model
    pairs: list[tuple[str, str]] = []
    for attr in reversed(attrs):
        if model is None:
            break
        pairs.append((model, attr))
        model = models.model_of_field(model, attr)
    return start_model, pairs, model


def _collect(body: ast.AST, var_model: dict[str, str], reads: set, judged: set,
             pass_models: set, models: "_Models", depth: int, caller_mod: str = "") -> None:
    """对同一个函数体**反复走**，直到没有新变量绑定（最多 3 轮）。

    为什么必须多轮：``[m.model_dump() for m in req.messages]`` 里，
    「``m`` 是 ``ChatMessage`` 的元素」这件事本身要先把 comprehension 的 target 绑上，
    下一轮才认得出 ``m.model_dump()`` 是整包转发。单轮走完后半句在前半句之后，
    于是绑定永远迟到一步 —— 第 114 轮实测：``ChatMessage`` 的两个字段因此被误报成
    「接口收下没人读」。
    """
    for _round in range(3):
        before = len(var_model)
        _collect_once(body, var_model, reads, judged, pass_models, models, depth, {}, caller_mod)
        if len(var_model) == before:
            return


def _collect_once(body: ast.AST, var_model: dict[str, str], reads: set, judged: set,
                  pass_models: set, models: "_Models", depth: int,
                  alias_out: dict[str, str], caller_mod: str = "") -> None:
    """走一遍函数体：记读取点、记整包转发、记转手变量，并在一层内跟进被调函数。"""
    for node in ast.walk(body):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) != 1 or not isinstance(targets[0], ast.Name):
                continue
            _s, _p, term = _chain_models(node.value, var_model, models)
            if term and targets[0].id not in var_model:
                alias_out[targets[0].id] = term
        elif isinstance(node, ast.Attribute):
            _s, pairs, _t = _chain_models(node, var_model, models)
            for pair in pairs:
                reads.add(pair)
                sub = models.model_of_field(*pair)
                if sub:
                    judged.add(sub)      # 子模型随请求一起进了链路，一样要判
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if k is None:            # {**body}
                    _s, _p, term = _chain_models(v, var_model, models)
                    if term:
                        pass_models.add(term)
                        judged.add(term)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            # `for s in req.slides:` / `[m.dict() for m in msgs]` —— **列表元素**也要绑。
            # 不认这一层，`SlideModel`、`ChatMessage` 这类「数组体」会被整表判成没人读，
            # 而实际读法是「取出每个元素 → model_dump / 逐字段拼消息」。
            it = node.iter
            _s, _p, term = _chain_models(it, var_model, models)
            if term is None:
                continue
            tgt = node.target
            names = [t.id for t in tgt.elts if isinstance(t, ast.Name)] \
                if isinstance(tgt, ast.Tuple) else ([tgt.id] if isinstance(tgt, ast.Name) else [])
            for nm in names:
                if nm not in var_model:
                    alias_out[nm] = term
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in _DUMP_FUNCS:
                _s, _p, term = _chain_models(f.value, var_model, models)
                if term:
                    pass_models.add(term)
                    judged.add(term)
            for kw in node.keywords:
                if kw.arg is None:        # `save(**item)`：整包转发的另一种写法
                    _s, _p, term = _chain_models(kw.value, var_model, models)
                    if term:
                        pass_models.add(term)
                        judged.add(term)
            if isinstance(f, ast.Name) and f.id in models.bodies and depth > 0:
                chosen, bound = _bind_args(models.bodies[f.id], caller_mod, node, var_model, models)
                for callee in chosen:
                    _collect(callee, bound, reads, judged, pass_models, models,
                             depth - 1, caller_mod)
    var_model.update(alias_out)


def _bind_args(cands, caller_mod: str, call: ast.Call, var_model: dict[str, str],
               models: _Models):
    """把实参按位置/关键字对到形参名上，返回 ``(选中的定义列表, {形参名: 模型})``。

    **同名函数先取同模块的那一个**：``_retrieve`` 在 ``app/agents/runner.py`` 与
    ``app/api/rag_chat_api.py`` 里各有一个，第 114 轮实测踩过 —— 只按名字取 ``[0]``
    会把读取点记到不相干的同名函数上，于是 ``options.top_k`` 明明有人读却报「未读」。
    同模块找不到时（跨模块导入的助手）**全部并入**：多认消费是漏报方向，不冤枉人。
    """
    same = [n for md, n in cands if md == caller_mod]
    chosen = same or [n for _md, n in cands]
    positional = [a.arg for a in chosen[0].args.args if a.arg != "self"]
    bound: dict[str, str] = {}
    for i, arg in enumerate(call.args):
        if i >= len(positional):
            break
        _s, _p, term = _chain_models(arg, var_model, models)
        if term:
            bound[positional[i]] = term
    for kw in call.keywords:
        if not kw.arg:
            continue
        _s, _p, term = _chain_models(kw.value, var_model, models)
        if term:
            bound[kw.arg] = term
    return (chosen, bound) if bound else ([], {})


def handler_evidence(handler, models: "_Models", caller_mod: str = ""):
    """返回 ``(读取点集合 {(模型,字段)}, 整包转发的模型集合, 进入链路的模型集合)``。

    转手变量与列表元素需要**多轮**才看得见，见 ``_collect`` 的 docstring。
    ``caller_mod`` 用来在**同名函数**之间选对那一个，见 ``_bind_args``。
    """
    var_model: dict[str, str] = {}
    for a in handler.args.args + handler.args.kwonlyargs:
        m = _model_ref(ast.unparse(a.annotation) if a.annotation else "", models.fields)
        if m:
            var_model[a.arg] = m
    reads: set[tuple[str, str]] = set()
    pass_models: set[str] = set()
    judged: set[str] = set(var_model.values())
    _collect(handler, var_model, reads, judged, pass_models, models, 1, caller_mod)
    return reads, pass_models, judged


def scan(app_dir: Path = APP):
    """返回 ``(violations, 路由数, 带请求体的路由数, 整包转发路由数, 字段判定总数, unread)``。

    ``violations`` 元素 = ``(定义模型的模块名, 模型名, 字段)``。
    证据是**按模型聚合**的：同一个模型只要被任一处理函数读过（或整包转发过），
    就不算「收下没人读」—— 判到调用点会变成的是一堆重复的告警，
    而本尺子要抓的是「这个字段全仓无人读」。
    """
    graph.UNREAD.clear()
    mod_files, edges = graph.build_graph(app_dir)
    entry_pkg = app_dir.name
    reach = graph.reachable(mod_files, edges, entry=f"{entry_pkg}.main")
    scope = set(reach) - set(REEXPORT_UNWIRED)

    models = _Models()
    models.load(app_dir, scope, entry_pkg)
    rs = routes(app_dir, entry_pkg, scope, models)

    n_body = 0
    covered: dict[str, set[str]] = {}   # 模型名 → 有证据的字段并集
    pass_routes: set[str] = set()
    judged: set[str] = set()            # 进入请求链路的模型（含嵌套的子模型）
    for mod, _method, path, fname, model, node in rs:
        if not model:
            continue
        n_body += 1
        reads, pass_models, sub_models = handler_evidence(node, models, mod)
        judged.add(model)
        judged |= sub_models
        for pair in reads:
            covered.setdefault(pair[0], set()).add(pair[1])
        for pm in pass_models:
            pass_routes.add(f"{mod}:{fname}:{path}")
            covered.setdefault(pm, set()).update(models.fields.get(pm, []))

    n_fields = sum(len(models.fields[m]) for m in judged if m in models.fields)
    bad = {(models.module_of[m], m, f)
           for m in judged if m in models.fields for f in models.fields[m]
           if f not in covered.get(m, set())}
    return (sorted(bad), len(rs), n_body, len(pass_routes), n_fields,
            sorted(set(models.unread)))


# ---------------------------------------------------------------------------
# 自检：合成小树，敏感性 / 特异性 / 转发计数 / 非空性
# ---------------------------------------------------------------------------

def self_check() -> list[str]:
    problems: list[str] = []
    with __import__("tempfile").TemporaryDirectory() as td:
        root = Path(td)
        app = root / "app"
        (app / "api").mkdir(parents=True)
        (app / "__init__.py").write_text("", encoding="utf-8")
        (app / "main.py").write_text("from .api import opt_api  # 入口\n", encoding="utf-8")
        (app / "api" / "__init__.py").write_text("", encoding="utf-8")
        (app / "api" / "opt_api.py").write_text(
            "from fastapi import APIRouter, BaseModel\n"
            "from ..service import helper\n"
            "router = APIRouter(prefix='/api/opt')\n"
            "class Opts(BaseModel):\n"
            "    read_me: str = 'x'\n"
            "    zzz_never: bool = False\n"
            "    via_helper: int = 1\n"
            "\n"
            "class Draft(BaseModel):\n"
            "    whole: str = 'w'\n"
            "    payload: str = 'p'\n"
            "\n"
            "class SubOpts(BaseModel):\n"
            "    top_k: int = 6\n"
            "    zzz_nested_never: bool = False\n"
            "\n"
            "class Wrapper(BaseModel):\n"
            "    query: str = 'q'\n"
            "    options: SubOpts = SubOpts()\n"
            "\n"
            "@router.post('/run')\n"
            "async def run(o: Opts):\n"
            "    v = o.read_me\n"
            "    await helper(o)\n"
            "    return {'ok': v}\n"
            "\n"
            "@router.post('/dump')\n"
            "async def dump(d: Draft):\n"
            "    return {'data': d.model_dump()}\n"
            "\n"
            "@router.post('/nested')\n"
            "async def nested(w: Wrapper):\n"
            "    opts = w.options\n"
            "    return {'answer': w.query, 'k': opts.top_k}\n"
            "\n"
            "@router.get('/dead')\n"
            "async def dead(p: int):\n"
            "    return {'p': p}\n",
            encoding="utf-8",
        )
        (app / "service.py").write_text(
            "async def helper(o):\n"
            "    return o.via_helper\n",
            encoding="utf-8",
        )
        (app / "orphan.py").write_text(
            "from pydantic import BaseModel\n"
            "class Dead(BaseModel):\n"
            "    zzz_dead_only: int = 1\n",
            encoding="utf-8",
        )

        bad, n_routes, n_body, n_pass, n_fields, unread = scan(app)
        got = {x for _m, _c, x in bad}
        if "zzz_never" not in got:
            problems.append(f"自检失败：谁都不读的 zzz_never 没被报出来（敏感性）：{bad}")
        if "read_me" in got:
            problems.append("自检失败：被 o.read_me 读到的字段被误报（特异性）")
        if "via_helper" in got:
            problems.append("自检失败：一层传递（helper(o) 里读 o.via_helper）没被认作读取（特异性）")
        if got & {"whole", "payload"}:
            problems.append(f"自检失败：整包转发（model_dump）的模型字段被误报（宽认档失效）：{bad}")
        if "zzz_nested_never" not in got:
            problems.append(f"自检失败：嵌套子模型里没人读的 zzz_nested_never 没被报出来"
                            f"（敏感性，W10 的形态）：{bad}")
        if "top_k" in got or "query" in got or "options" in got:
            problems.append(f"自检失败：转手变量（opts = w.options）之后的读取没被认作消费（特异性）：{bad}")
        if "zzz_dead_only" in got:
            problems.append(f"自检失败：未接线的 app.orphan 里的模型仍被拿来判字段（范围判据失效）：{bad}")
        if n_routes != 4:
            problems.append(f"自检失败：合成路由解析数应为 4，实得 {n_routes}")
        if n_body != 3:
            problems.append(f"自检失败：带请求体的路由数应为 3，实得 {n_body}")
        if n_pass != 1:
            problems.append(f"自检失败：整包转发（model_dump）的路由数应为 1，实得 {n_pass}")
        if n_fields != 9:
            problems.append(f"自检失败：字段判定处数应为 9（实得 {n_fields}）—— "
                            "少判一个嵌套模型就等于 W10 那一层没人管")
        if unread:
            problems.append(f"自检失败：合成树不该有读不出来的文件：{unread}")
    return problems


def main() -> int:
    ruler = Ruler("request_field_consumption", MIN_CHECKS)
    problems = self_check()
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的结论不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 一层传递 + 非空性）")

    violations, n_routes, n_body, n_pass, n_fields, unread = scan(APP)
    names = set(FIELD_OK)
    new_bad = sorted(set(violations) - names)
    stale = sorted(names - set(violations))

    print(f"扫描范围：已接线模块 · 路由 {n_routes} 个 · 带请求体模型 {n_body} 个 · "
          f"整包转发 {n_pass} 个 · 字段判定 {n_fields} 处 · 未读 {len(violations)} 个"
          f"（登记表 {len(FIELD_OK)} 条）")

    ruler.check(len(graph.UNREAD) == 0, "import 图读不出来的文件数（必须为 0）",
                f"{len(graph.UNREAD)} 个")
    ruler.check(n_routes == MEASURED_ROUTES, "解析出的路由数（登记值）",
                f"{n_routes} 个（登记 {MEASURED_ROUTES}）")
    ruler.check(n_body == MEASURED_BODY_ROUTES, "带 Pydantic 请求体的路由数（登记值）",
                f"{n_body} 个（登记 {MEASURED_BODY_ROUTES}）")
    ruler.check(n_pass == MEASURED_PASSTHROUGH, "整包转发（尺子看不见）的路由数（登记值）",
                f"{n_pass} 个（登记 {MEASURED_PASSTHROUGH}）")
    ruler.check(not unread, "读不出来的文件数（必须为 0）", f"{len(unread)} 个" +
                ("：" + "、".join(f"{p}({e})" for p, e in unread[:5]) if unread else ""))
    ruler.check(n_fields > 0, "字段判定处数（非空性）", f"{n_fields} 处")
    ruler.check(not new_bad, "新的「接口收下却没人读」的字段（不在登记表，必须为 0）",
                f"{len(new_bad)} 个" + ("：" + "、".join(f"{m}::{c}[{x}]" for m, c, x in new_bad[:12]) if new_bad else ""))
    ruler.check(not stale, "登记表里已失效的条目（清单腐烂，必须为 0）",
                f"{len(stale)} 个" + ("：" + "、".join(f"{m}::{c}[{x}]" for m, c, x in stale[:12]) if stale else ""))

    if "--list" in sys.argv:
        print("\n[逐条未读字段]")
        for m, c, x in sorted(violations):
            print(f"  · {m}::{c}.{x}  {FIELD_OK.get((m, c, x), '**未登记**')}")

    if len(sys.argv) > 1 and "--list" not in sys.argv:
        print("用法：check_request_field_consumption.py [--self-check] [--list]")

    return ruler.finish()


if __name__ == "__main__":
    # 拼错的开关必须当场报错：只打一行用法再照常跑完，会让调用方读到 0（绿）。
    _unknown = [a for a in sys.argv[1:] if a not in ("--self-check", "--list")]
    if _unknown:
        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")
        sys.exit(2)
    if "--self-check" in sys.argv and len(sys.argv) == 2:
        _p = self_check()
        for _x in _p:
            print(f"**失败** {_x}")
        print("尺子自检 " + ("通过" if not _p else "失败"))
        sys.exit(0 if not _p else 2)
    sys.exit(main())
