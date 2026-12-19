"""列表接口契约体检：`items` + `total` + `limit` + `offset` + `has_more`。

为什么单独做一件事：这条规则已经踩过两次（第 7 轮知识库、第 9 轮演示文稿），
两次都是「后端默认只给 100 条、响应体里没有 has_more，前端又用默认参数请求」
→ 界面写「共 130 份」却只列 100 行。**逐个人肉检查不可靠，做成体检。**

判定（先看接口**自己有没有分页参数**——没有分页参数就是全量返回，不存在静默截断）：

- 接口无 ``limit``/``offset`` 参数 → 全量返回，记 WARN（一致性欠缺，但不是截断风险）
- 有分页参数但响应缺 ``total`` → 无法显示真实总数 → FAIL
- 有分页参数但缺 ``has_more`` 且 ``len(items) == limit`` → 前端可能静默截断 → FAIL
- 缺 ``limit``/``offset`` 但 ``total`` 与 ``items`` 齐全 → 记 WARN（够用但缺一致性）

**第 33 轮补上尺子自检**（判据同第 32 轮）：这把尺子报「失败 0」时，
原先无法区分「真的都合规」与「这把尺子根本不工作」。
现在判定逻辑抽成纯函数 ``classify()``，自检直接喂**合成的响应体**，
同时验两侧——**敏感性**（已知的缺 total / 缺 has_more 必须报 FAIL）与
**特异性**（完全合规的响应**不能**被报 FAIL，见谁都报的尺子同样没用）。
自检覆盖尺子能吐出的**每一个级别**（ok / warn / skip / fail），失败则整轮数字作废。

## 第 38 轮：三处改动

（一）**接共享尺子**（``scripts/_ui_ruler.py``）。

原先收尾是 ``return 1 if fails else 0`` —— **分类到 0 个接口时也报「全绿」**。
这与第 34 轮那 18 把尺子、第 35 轮裁剪体检修的是**同一个缺陷**：
「失败 0」与「一项都没问过」同形。

同一份横向日志里，``check_field_contract.py`` 与 ``check_ui_ruler_contract.py``
都把「扫了多少」打进报告、且上层脚本会断言它（16 / 0），
只有这把尺子两样都没有。现在接上共享尺子，一次拿到三样：
非空性门（退出码 3）、下限陈旧（严格档，退出码 5）、**退出码只有一个来源**
（原先这是仓库里的**第三套**退出码约定）。

用 ``Ruler.record()`` 而不是 ``check()``：这把尺子**自带报告格式**
（按 ok / WARN / SKIP / FAIL 分组对齐着打），逐条回显就重了。

（二）**新增第 4 级 ``skip``：「不适用」不再冒充「合规」。**

实测 ``/api/models/list`` 返回 ``{current_provider, provider_name, config}``
（``app/api/model_api.py:266``）—— **根本没有列表**。
而 ``classify()`` 原先把「非列表接口」判成 ``ok``，于是报告写「合规 4」，
其中一个是「跳过」。两个后果：

- 报告在说一个**不准确的事实**（第 7 轮那族：降级不能把一种状态显示成另一种）；
- 更糟的是**通用失效模式**：任何接口某天不再返回集合，
  都会被判成 ``ok`` → 失败数为 0 → **一个真实的回归被显示成「合规」**。

现在「非列表」独立成 ``skip`` 级，单列且**不计进合规**；
横向验收断言 ``跳过 0``（清单只该列「返回集合」的接口，出现跳过项说明清单写错了）。

（三）**从清单里删掉 ``/api/models/list``。** 它违反清单自己的注释
（「只列『返回集合』的接口」）。留着它等于把「清单里可以有不适用的项」制度化，
删掉之后 ``跳过`` 恒为 0，**任何非 0 都是真信号**。

## 非空性的两条判据是互补的，缺一条就有一个洞

- ``non_emptiness_problems(measured, declared)`` —— 挡住「某个分支把记录吞了」
  （``measured != declared``）；
- 尺子的**字面量下限** ``min_checks=25`` —— 挡住「清单被清空」
  （此时 ``measured == declared == 0``，上面那条判据**看不出问题**，因为 ``0 == 0``）。

所以下限**必须写字面量**，不能写 ``len(ENDPOINTS)``：写成 ``len(ENDPOINTS)``
就与实测量同源，清单被清空时两边一起变成 0，判据空转
（第 37 轮在 ``verify_ui_walk.py`` 上记下的那条）。

用法（`<仓库根>` 即本脚本所在仓库的根目录，第 39 轮去掉了写死的盘符）：
    PYTHONPATH="<仓库根>/.pylibs" python scripts/check_list_contract.py [base_url]
    PYTHONPATH="<仓库根>/.pylibs" python scripts/check_list_contract.py --self-check

**退出码约定**：与共享尺子 ``_ui_ruler.py`` 同一套，**不再自己发明一套** ——

- ``0`` = 量够了，且全过；``1`` = 量够了，但有 FAIL；
- ``2`` = **尺子自检失败**，此时结论作废、不出数；
- ``3`` = 尺子没量（记录数低于下限）——「全绿」不可采信；
- ``5`` = 下限陈旧（严格档下记录数高于下限）——闸门比记录时松了。
"""

import json
import os
import sys
from pathlib import Path

# 直接 `python scripts/check_list_contract.py` 时 `sys.path[0]` 是 `scripts/`，
# 仓库根不在里面 —— 少了这一行 `from scripts._ui_ruler import` 会 ModuleNotFoundError。
# （与 `check_clipped_content.py` 同一写法。）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import (  # noqa: E402
    EXIT_NOT_MEASURED,
    EXIT_OK,
    EXIT_SELF_CHECK_FAILED,
    Ruler,
)

#: 位置参数与开关混排时，BASE 不许吃到开关名（第 128 轮 W66）。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

# (路径, 说明) —— 只列「返回集合」的接口。
#
# 第 38 轮删掉了一条 ``/api/models/list``：它返回
# ``{current_provider, provider_name, config}``，**没有列表**，
# 违反本清单自己的这条注释。留着它有两个后果：报告里的「合规」多算一个，
# 以及「清单里可以有不适用的项」被制度化 —— 那样 ``跳过`` 就不再是真信号。
ENDPOINTS = [
    ("/api/agents", "智能体列表"),
    ("/api/analysis/files", "文件分析·文件列表"),
    ("/api/apikeys", "API 密钥"),
    ("/api/content/records", "内容生成记录"),
    ("/api/content/templates", "内容模板"),
    ("/api/conversations", "对话列表"),
    ("/api/datasets", "数据集"),
    ("/api/enterprise/audit/logs", "审计日志"),
    ("/api/feedbacks/recent", "最近反馈"),
    ("/api/knowledge-base/bases", "知识库"),
    ("/api/knowledge-base/documents", "知识库文档"),
    ("/api/knowledge-base/index-questions", "索引问题"),
    ("/api/logs/conversations", "对话日志"),
    ("/api/logs/messages", "对话消息日志"),
    ("/api/model-eval/tasks", "模型评测任务"),
    ("/api/models/endpoints", "模型服务化端点"),
    ("/api/models/providers", "模型供应商"),
    ("/api/ppt/list", "演示文稿"),
    ("/api/ppt/templates", "PPT 模板"),
    ("/api/prompts", "提示词"),
    ("/api/runtime/runs", "智能体运行记录"),
    ("/api/skills", "技能"),
    ("/api/tools", "工具"),
    ("/api/users", "用户"),
    ("/api/workflows", "工作流"),
    ("/api/workflows/templates", "工作流模板"),
]

#: 尺子能吐出的四个级别。自检必须覆盖**每一个**级别 —— 只会报 fail 的尺子
#: 和只会报 ok 的尺子一样没用。
#:
#: 第 38 轮把 ``skip`` 单列出来：原先「非列表接口」被判成 ``ok``，
#: 于是「不适用」冒充了「合规」，而且**接口某天不再返回集合**这个真实回归
#: 会被显示成「合规」。
LEVELS = ("ok", "warn", "skip", "fail")

PAGE_KEYS = ("items", "total", "limit", "offset", "has_more")

#: 记录下来的**实测下限**（第 34 轮规矩：下限取实测值本身，不留余量）。
#:
#: 写**字面量**而不是 ``len(ENDPOINTS)`` —— 后者会让下限与实测量同源，
#: 「清单被清空」时两边一起变成 0，判据空转。清单增删时要**同时**改这里。
#:
#: **第 49 轮：25 → 26。** 新增了「OpenAPI 可读」这一条 `record()`
#: （它是 `classify` 的输入来源，判据漂移的那一处）。下限必须跟着涨 ——
#: 涨了却不改这里，严格档（`AF_UI_STRICT_FLOOR=1`）会把新增的那条判成「下限陈旧」。
#:
#: **第 50 轮：26 → 27。** 清单新增 `/api/analysis/files`（「文件分析」组的
#: 文件列表，返回 `items/total/limit/offset/has_more`）。
MIN_CHECKS = 27

#: 除「每个接口一条」之外，额外记几条**关于尺子自身**的 `record()`。
#: 第 49 轮起有 1 条：`OpenAPI 可读（分页参数按接口自己的声明取）`。
#:
#: 与 `MIN_CHECKS` 分开写：前者是「断言条数」，这里的是「不随清单变化的条数」，
#: 两者的关系由 `_floor_reconciles()` 显式对账 —— 加了附加记录却忘了改
#: `MIN_CHECKS`，严格档会把它判成「下限陈旧」；改了 `MIN_CHECKS` 却忘了
#: 改这里，非空性比数会恒不等（一条永远红的判据）。
EXTRA_RECORDS = 1


def _floor_reconciles() -> list[str]:
    """对账：`MIN_CHECKS == len(ENDPOINTS) + EXTRA_RECORDS`。**纯函数**，可自检。

    字面量下限的代价是「清单增删时会漏改」。这个方法把代价补回来：
    三个数分处**两个来源**（常量 vs 运行时清单长度），不是同源判据。
    """
    if MIN_CHECKS != len(ENDPOINTS) + EXTRA_RECORDS:
        return [
            f"下限对账失败：MIN_CHECKS={MIN_CHECKS}，但 len(ENDPOINTS)+EXTRA_RECORDS="
            f"{len(ENDPOINTS)}+{EXTRA_RECORDS}={len(ENDPOINTS) + EXTRA_RECORDS} —— "
            "清单或附加条数改了却没同步改下限"
        ]
    return []


# ---- 第 49 轮：`has_paging` 的输入来源读不到时，判据会**静默漂移** ----
#
# ``classify(body, has_paging)`` 的第二个参数会**改变判定结果**。同一个响应体：
#
#   响应体                           has_paging=False        has_paging=True
#   ------------------------------   ---------------------   --------------------
#   {"items":[1,2,3], "total":3}     warn 未分页·全量返回     warn 缺 limit/offset
#
# 而 ``has_paging`` 来自 ``/openapi.json``。原先读不到它时，``except`` 里只
# ``print`` 一行，``paged`` 留空 → 下游 ``paged.get(path, True)``
# 对**每一个**接口都返回 ``True`` —— **判据从「按接口自己的声明」漂移成
# 「一律有分页」，方向永远是「更严」**（同一个响应体会从 warn 变 fail）。
#
# 实测（本仓 ``af_horiz.db``，25 个接口）：只有 **12 个**接口自己声明了分页参数，
# 另外 **13 个**在 OpenAPI 读不到时会被整批误判。**提示行不是判据**（第 48 轮那条）：
# 现在「OpenAPI 读没读到」是一条 ``record()``，读不到就**判负**并说明后果。


def paged_from_spec(spec: object) -> dict[str, bool]:
    """从 OpenAPI 文档里，逐个接口读出「它有没有分页参数」。**纯函数**。

    抽出来有两个原因（第 49 轮）：

    1. 它是 ``classify(body, has_paging)`` 的**输入来源**，而 ``has_paging``
       会**改变判定结果**（同一个响应体，``True`` 可能是 fail、``False`` 是 warn）。
       抽成纯函数才能对它本身做自检与守卫 —— 第 35/36 轮那条。
    2. 原先它内联在 ``main()`` 的 ``try`` 里，**读不到 OpenAPI 时整段跳过**，
       ``paged`` 留空 → 下游 ``paged.get(path, True)`` 对**每一个**接口都返回
       ``True``。于是判据从「按接口自己的声明」**静默退化**成「一律按有分页」，
       只在 ``except`` 里 ``print`` 一行 —— **提示行不是判据**（第 48 轮那条）。
       判据自己漂了却不判负，等于这把尺子在暗中换了一把刻度。

    返回空 dict 表示「读不出来」（调用方必须把它当成一个**失败判据**，
    不能再退回 ``.get(path, True)`` 的默认值 —— 默认值就是那个隐藏的判据漂移）。
    """
    out: dict[str, bool] = {}
    if not isinstance(spec, dict):
        return out
    paths = spec.get("paths")
    if not isinstance(paths, dict):
        return out
    for path, ops in paths.items():
        if not isinstance(ops, dict):
            continue
        params = (ops.get("get") or {}).get("parameters") or []
        names = {p.get("name") for p in params if isinstance(p, dict)}
        out[path] = bool(names & {"limit", "offset", "page", "page_size"})
    return out


def classify(body: object, has_paging: bool) -> tuple[str, str]:
    """把一次响应体判成 (级别, 说明)。**纯函数**，自检直接喂合成响应。

    抽出来是为了让自检能真的验到判定逻辑：原先这段内联在 ``main()`` 里，
    只有连上真服务才能跑到，也就没法「注入一个已知缺陷看它报不报得出来」。
    """
    if isinstance(body, list):
        return "warn", f"纯数组 n={len(body)}（无 total/has_more，前端只能靠猜）"
    if not isinstance(body, dict):
        return "fail", f"顶层类型 {type(body).__name__}"

    # 有些接口把列表包在 data 里
    container = body
    if "items" not in container and isinstance(body.get("data"), dict):
        container = body["data"]
    if "items" not in container:
        # 可能是 {"conversations": [...]} 这类
        list_keys = [k for k, v in container.items() if isinstance(v, list)]
        if list_keys:
            return "warn", f"列表键为 {list_keys}（非标准 items）"
        # 第 38 轮：**不是** ok。见模块 docstring（二）——
        # 判成 ok 会让「接口不再返回集合」这个真实回归显示成「合规」。
        return "skip", "非列表接口（不适用本契约）"

    items = container["items"]
    total = container.get("total")
    limit = container.get("limit")
    has_more = container.get("has_more")
    missing = [k for k in PAGE_KEYS if k not in container]
    detail = f"n={len(items)} total={total} limit={limit} has_more={has_more}"

    if total is None and not has_paging:
        # 接口本身不分页 → 返回的就是全部，没有截断风险
        return "warn", f"未分页·全量返回 · n={len(items)}"
    if total is None:
        return "fail", f"有分页参数却缺 total · {detail}"
    if has_more is None and not has_paging:
        return "warn", f"未分页·全量返回 · {detail}"
    if has_more is None and limit is not None and len(items) >= limit:
        return "fail", f"缺 has_more 且已到上限 · {detail}"
    if missing:
        return "warn", f"缺 {missing} · {detail}"
    return "ok", f"合规 · {detail}"


def is_failure(level: str) -> bool:
    """只有 ``fail`` 是失败 —— ``warn`` / ``skip`` **不是**。

    这条判据看着是废话，但它是「22 处 WARN 是这把尺子的常态」这个事实的
    唯一编码处：一旦有人把 ``!= "fail"`` 写成 ``== "ok"``，
    22 处 WARN 会**全部**变成失败，尺子当场失去意义。
    抽成纯函数是为了让它能被守卫**真调用**（第 35/36 轮那条）。
    """
    return level == "fail"


def non_emptiness_problems(measured: int, declared: int) -> list[str]:
    """「失败 0」成立的前提：**清单里每一项都被问过**。

    抽成纯函数是为了让守卫能**真调用**它（喂合成数字），
    而不是只断言「源码里有某个字符串」—— 第 35/36 轮那条。

    **注意它挡不住「清单被清空」**：那时 ``measured == declared == 0``，
    两边一起变成 0，这里看不出问题。那一半由尺子的字面量下限兜住
    （见 ``MIN_CHECKS``）。两条判据互补，缺一条就有一个洞。
    """
    if measured == declared:
        return []
    return [
        f"清单有 {declared} 项，却只产出 {measured} 条记录 —— "
        "「失败 0」与「一项都没问过」同形，本轮数字不可采信"
    ]


# 自检用例：(说明, 响应体, 该接口有没有分页参数, 期望级别)
#
# **敏感性**用例 = 已知缺陷，必须报出对应级别；
# **特异性**用例 = 完全合规，**不能**被报成 fail（见谁都报的尺子同样没用）。
# 四组级别（ok / warn / skip / fail）都要有覆盖。
SELF_CHECK_CASES: list[tuple[str, object, bool, str]] = [
    # —— 敏感性：已知缺陷 ——
    ("有分页参数却缺 total", {"items": [1, 2, 3]}, True, "fail"),
    ("缺 has_more 且已到上限", {"items": list(range(10)), "total": 50, "limit": 10}, True, "fail"),
    ("顶层不是 dict 也不是 list", "oops", True, "fail"),
    ("未分页·全量返回（缺 total）", {"items": [1, 2, 3]}, False, "warn"),
    ("纯数组（无 total/has_more）", [1, 2, 3], True, "warn"),
    ("列表键非 items", {"conversations": []}, True, "warn"),
    # 「不适用」必须与「合规」分得开（第 38 轮）：接口不再返回集合时，
    # 旧写法判 ok → 失败数 0 → 一个真实的回归被显示成「合规」。
    ("非列表接口（不适用，不是合规）", {"status": "ok"}, True, "skip"),
    ("非列表接口·标量字段", {"current_provider": "x", "provider_name": "y"}, True, "skip"),
    # —— 特异性：合规的不能被报成 fail ——
    ("完全合规", {"items": [], "total": 0, "limit": 10, "offset": 0, "has_more": False}, True, "ok"),
    ("本页未到上限且给了 has_more",
     {"items": [1], "total": 1, "limit": 10, "offset": 0, "has_more": False}, True, "ok"),
]


def self_check() -> tuple[bool, list[str]]:
    """注入已知的坏响应，看这把尺子报不报得出来。

    判据（第 32 轮确立）：**尺子报「失败 0」时，无法区分「真的都合规」
    与「这把尺子根本不工作」。** 所以必须先证明它能测出真缺陷，
    再采信它的「0」。
    """
    problems: list[str] = []
    for label, body, has_paging, expect in SELF_CHECK_CASES:
        got, msg = classify(body, has_paging)
        if got != expect:
            problems.append(f"{label}：期望 {expect}，实得 {got}（{msg}）")
    # 覆盖度：四组级别都要有对应用例，否则等于某个方向没验
    covered = {c[3] for c in SELF_CHECK_CASES}
    for lv in LEVELS:
        if lv not in covered:
            problems.append(f"自检没有覆盖级别 {lv}（该方向没验）")
    # 非空性判据自己也要被真调用一次（第 35/36 轮的教训：抽成纯函数
    # 就是为了能在自检里真跑它，而不是只断言「源码里有这个字符串」）
    if not non_emptiness_problems(3, 5):
        problems.append("非空性判据失效：清单 5 项只产出 3 条记录，却没报问题")
    if non_emptiness_problems(5, 5):
        problems.append("非空性判据误报：清单 5 项产出 5 条记录，却报了问题")
    # ---- paged_from_spec 的三侧（第 49 轮）----
    # 它是 classify 的**输入来源**，读错会让整份清单的判据漂移，所以必须自检。
    # ① 敏感性：正常的 spec 里「有分页」与「没分页」的接口都要读对；
    # ② 特异性：不认识的形状（缺 parameters）不能凭空判成「有分页」；
    # ③ 非空性：读不出来时返回**空 dict**（不是全 True）—— 空 dict 才是「读不出」。
    _p = paged_from_spec({
        "paths": {
            "/a": {"get": {"parameters": [{"name": "limit"}]}},          # 有分页
            "/b": {"get": {"parameters": [{"name": "q"}]}},              # 无分页
            "/c": {"get": {}},                                            # 无 parameters
            "/d": {"get": {"parameters": [{"name": "page_size"}]}},      # 有分页
        }
    })
    if _p.get("/a") is not True or _p.get("/d") is not True:
        problems.append(f"敏感性失效：声明了 limit/page_size 的接口没被读成「有分页」（{_p}）")
    if _p.get("/b") is not False or _p.get("/c") is not False:
        problems.append(f"特异性失效：没声明分页参数的接口被误判成「有分页」（{_p}）")
    if paged_from_spec({"paths": {}}) or paged_from_spec(None) or paged_from_spec("oops"):
        problems.append("非空性失效：读不出 spec 时应返回空 dict，而不是伪造出分页声明")
    # ---- 下限对账（第 49 轮）----
    # 字面量下限的代价：清单 / 附加条数改了要同步改 `MIN_CHECKS`。
    # 三常量等式把这个代价补回来（不是同源：常量与运行时清单长度分处两个来源）。
    problems.extend(_floor_reconciles())
    return (not problems), problems


def _is_connection_refused(exc: BaseException) -> bool:
    """这个异常是不是「连不上」？

    用**异常类型**判断，不靠字符串匹配 —— 但 httpx 把底层
    ``ConnectionRefusedError`` 包在 ``ConnectError`` 里，且文案随平台/版本变，
    所以两条都认，且必须**同时**匹配到「连接」语义才认定。
    """
    names = {type(exc).__name__}
    for a in getattr(exc, "args", ()):
        if isinstance(a, BaseException):
            names.add(type(a).__name__)
    text = str(exc).lower()
    if any(n in ("ConnectError", "ConnectionError", "ConnectionRefusedError") for n in names):
        return True
    return ("connection refused" in text) or ("actively refused" in text) or ("10061" in text)


def main() -> int:
    import httpx

    # 先验尺子，再下结论。自检不过 → 这一轮的数字不可采信。
    ok, problems = self_check()
    print("---- 尺子自检 ----")
    if not ok:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的数字不可采信（可能测不出真缺陷，或见谁都报）")
        return EXIT_SELF_CHECK_FAILED
    # 这一行的措辞是**给上层脚本 grep 的**（`verify_ui_all.sh` 会把它
    # 连同退出码一起报出来）。改措辞要同时改那边。
    print(f"  尺子自检 通过（{len(SELF_CHECK_CASES)} 个已知样本，四组级别全覆盖："
          f"能测出真缺陷，也不误伤合规响应）")

    # 尺子在 main() 里构造而不是模块级：这样 main() 可重入
    # （测试里可以反复调，不会把上一轮的记录累加进来）。
    # 下限写字面量，**不要写 len(ENDPOINTS)** —— 理由见 MIN_CHECKS 的注释。
    ruler = Ruler("list_contract", min_checks=MIN_CHECKS)
    client = httpx.Client(base_url=BASE, timeout=20, trust_env=False)
    buckets: dict[str, list[str]] = {lv: [] for lv in LEVELS}

    # 从 OpenAPI 里读每个接口**自己**声明的查询参数：
    # 没有 limit/offset 的接口是全量返回，不存在「静默截断」风险。
    #
    # 第 49 轮：这一段**不再静默兜底**。原先读不到 OpenAPI 时 `paged` 留空，
    # 下游 `paged.get(path, True)` 会把**每一个**接口都当成「有分页」——
    # 判据从「按接口自己的声明」漂移成「一律有分页」，且只在 except 里 print 一行。
    # 现在「OpenAPI 读没读到」是一条**判定项**：读不到 → 判负并说明后果。
    paged: dict[str, bool] = {}
    spec_error: str | None = None
    no_env_reason: str | None = None
    try:
        paged = paged_from_spec(client.get("/openapi.json").json())
        if not paged:
            spec_error = "OpenAPI 里没有 paths（结构变了？）"
    except Exception as exc:  # noqa: BLE001
        spec_error = str(exc)
        # **连不上服务**与「读不到 OpenAPI」是两件事（第 66 轮）：
        # 前者是**无环境**（去起服务），后者是**真缺陷**（去修接口）。
        # 原先两者都走「判负 → 退出码 1」，而修法完全相反 ——
        # 更糟的是：没起服务时 25 个接口全报「请求失败」，
        # 一个假失败潮会训练所有人忽略退出码 1。
        if _is_connection_refused(exc):
            no_env_reason = (
                f"连不上 {BASE}（{exc}）—— 请先起服务，"
                "或把服务地址作为第一个参数 / AF_BASE 传进来"
            )
            ruler.mark_no_env(no_env_reason)

    # 这条判据的位置很关键：它必须在逐条接口之前就成立 ——
    # 否则下面 25 条 ``paged.get(path, True)`` 会全部踩在默认值上，
    # 而「默认值」正是那个隐藏的判据漂移。
    #
    # 为什么用 ``check()`` 而不是 ``record()``：本脚本的逐条接口断言用
    # ``record()`` 是对的（它有自带的分组报告格式，逐条回显会重复），
    # 但这一条**没有**别的回显路径 —— 用 ``record()`` 就等于「记了但不打印」，
    # 上层脚本无从断言它（第 49 轮实测：断言 grep 不到，横向验收先报红）。
    # 它是一条独立、唯一、需要被外部看见的判据，所以必须回显。
    if spec_error is None:
        _n_paged = sum(1 for _p in ENDPOINTS if paged.get(_p[0], True))
        ruler.check(
            True, "OpenAPI 可读（分页参数按接口自己的声明取）",
            f"{_n_paged}/{len(ENDPOINTS)} 个接口声明了分页参数",
        )
    else:
        ruler.check(
            False, "OpenAPI 可读（分页参数按接口自己的声明取）",
            f"读不出 OpenAPI：{spec_error} —— 分页判据**已退化成「一律有分页」**，"
            "本轮的 fail 数偏多、与真实截断风险不可比（结论不可采信）",
        )

    for path, label in ENDPOINTS:
        try:
            r = client.get(path)
        except Exception as exc:  # noqa: BLE001
            level, msg = "fail", f"请求失败 {exc}"
        else:
            if r.status_code >= 400:
                # 404 可能是路径不存在（拼错）；4xx 也要报出来
                level, msg = "fail", f"HTTP {r.status_code} {r.text[:80]}"
            else:
                try:
                    body = r.json()
                except Exception:  # noqa: BLE001
                    level, msg = "fail", "非 JSON 响应"
                else:
                    # 读不到 OpenAPI 时**不退回默认 True**：那时所有接口都没有
                    # 可信的分页声明，用 ``None`` 明说「这个维度判不了」——
                    # classify 对 ``None`` 按「不分页」处理（最保守：不会凭空造 fail）。
                    hp = paged.get(path)
                    level, msg = classify(body, hp if hp is not None else False)
                    if hp is None:
                        msg = f"[分页声明读不出] {msg}"
        buckets[level].append(f"{path:<42} {label:<14} {msg}")
        # 记进共享尺子：只有 fail 才是失败 —— warn / skip 是「事实的记录」，
        # 不是「断言的真假」（22 处 WARN 是这把尺子的**常态**）。
        ruler.record(not is_failure(level), f"{path} {label}", msg)

    print("================ 列表契约体检 ================")
    for level in LEVELS:
        for line in buckets[level]:
            print(f"  {level.upper():<5} {line}")

    measured = ruler.total
    declared = len(ENDPOINTS)
    # **非空性比的是「接口记录数」，不是全部记录数。**（第 49 轮）
    # 第 49 轮加了「OpenAPI 可读」这条记录之后，`ruler.total` = 接口数 + 1，
    # 直接拿它跟 `len(ENDPOINTS)` 比会**恒定不等** → 一条永远红的判据（红线疲劳）。
    # 所以按「本文件登记的附加记录条数」把那一份减掉：
    #   `interface_records = ruler.total - EXTRA_RECORDS`
    # `EXTRA_RECORDS` 与 `MIN_CHECKS` 的关系由 `_floor_reconciles()` 显式对账。
    interface_records = measured - EXTRA_RECORDS
    emptiness = non_emptiness_problems(interface_records, declared)
    # 这一行的措辞同样是给上层脚本 grep 的（`量到 N/N` 与 `跳过 N`）。
    # **报的是接口记录数**（`interface_records`），不是含附加项的总数 ——
    # 上层脚本按 `量到 25/25` 判定，多出来的那一条不属于「接口」。
    print(f"\n量到 {interface_records}/{declared} 个接口 · 合规 {len(buckets['ok'])} · "
          f"警告 {len(buckets['warn'])} · 失败 {len(buckets['fail'])} · "
          f"跳过 {len(buckets['skip'])}")
    for p in emptiness:
        print(f"!! {p}")

    out = Path("logs/list-contract.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        json.dumps({lv: buckets[lv] for lv in LEVELS}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"报告已写入 {out}")

    rc = ruler.finish()
    # 尺子的下限挡得住「少」（3）；这里把「清单项数与记录数不一致」显式补上，
    # 免得「多」（理论上不会发生）只在严格档下才被抓到。
    if emptiness and rc == EXIT_OK:
        rc = EXIT_NOT_MEASURED
    return rc


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_list_contract.py", "summary": "列表契约：分页 / 空态 / 加载态与接口字段", "flags": ("--self-check",), "positional": 1}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    if "--self-check" in sys.argv:
        _ok, _problems = self_check()
        for _p in _problems:
            print(f"**失败** {_p}")
        print("尺子自检 " + ("通过" if _ok else "失败"))
        sys.exit(EXIT_OK if _ok else EXIT_SELF_CHECK_FAILED)
    sys.exit(main())
