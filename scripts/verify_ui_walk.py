"""全站页面走查：33 个页面逐个用真实浏览器打开，报告「用户能看到的问题」。

为什么需要它：静态断言只查字符串在不在，接口测试只看后端，两者都覆盖不到
「页面级」问题——脚本中断、请求 4xx、渲染出 undefined / 加载失败。
第 7~9 轮的缺陷（知识库「暂无文档」、PPT「Bad Request」）都是这类。

本脚本对每个页面记录：

1. **脚本错误**（pageerror）—— 任何 ReferenceError/TypeError；
2. **失败请求**（status >= 400）—— 附带 URL 与状态码；
3. **可疑文案** —— 正文里出现 `undefined` / `NaN` / `[object Object]` /
   `加载失败` / `获取失败` 等；
4. **页面是否真的有内容** —— 防止「白屏但无报错」。

用法：
    # 先起服务（另开终端）
    DATABASE_URL="sqlite:///<仓库根>/data/af_walk.db" PORT=8098 \
      PYTHONPATH="<仓库根>/.pylibs" python -m app.main
    # 再跑
    PYTHONPATH="<仓库根>/.pylibs" python scripts/verify_ui_walk.py [base_url]

## 第 48 轮：三处「没量到却报绿」

前 47 轮把「第三种状态」逐个清掉三把（`check_guard_targets_exist` / 45、
`check_field_contract` / 46、`check_static_guard_teeth` / 47）。
这一轮轮到**本文件**——它是全站走查，也是最后一把**没有自检、且下限与实测量同源**
的尺子。实测出三个洞：

### （一）「跳过播种」被当作「走查完成」（最严重）

`verify_ui_all.sh` 的注释早就写明这条判据：

    · `verify_ui_walk.py` 会**跳过播种**（它只在有 DATABASE_URL 时播种）——
      空库走查等于没走查，33/33 全绿是假的；

但**这只是注释**——脚本自己只 `print` 一句「未设置 DATABASE_URL，跳过播种
（页面级检查仍然有效，但看不出数据量相关的问题）」就继续跑，
最后照样 `33/33 通过 · 尺子判定：通过`、退出码 **0**。

**实测**（第 48 轮）：对一台**空库**服务、不带 `DATABASE_URL` 跑一遍——
conversations 页只有 91 字（正文「还没有会话」）、agents 页 45 字，
而汇总行与**种子化运行逐字相同**：`量了 33 条断言 · 33 通过 · 0 失败 · 尺子判定：通过`、
退出码 0。也就是说：**「数据量相关的缺陷」这一类，本轮一处都没查，却报「全绿」**。

而这一类缺陷正是本脚本存在的理由（docstring 第 2 段：「第 7~9 轮的缺陷
全在『有数据』时才现形——截断、分页、总数取错、勾选被重建抹掉」）。
空库下这些路径**根本不执行**：没有列表就没有截断、没有总数就取不错。

修法：把「到底播种了没有」做成**判定项**而不是提示行 ——
单独记一条 `播种已执行`，未播种即判负，`Ruler.verdict()` 随之给出「失败」。
**「页面级检查仍然有效」这句话删掉**——它是一个未经证实的断言，
而本轮实测正好反证了它（页数一样多，但内容的**种类**少了一整个维度）。

### （一·补）为什么「正文过短」这条判据**单独**不够

本轮实测到一件反直觉的事：空库下 33 个页面**全都**渲染出了 30 字以上的正文
（最小是 agents 页 45 字，因为导航栏与表单标签本身就有字），
所以「按字符数判有没有量到」**测不出空库**。

这不是 bug，是**这两条判据各管一段**，必须分清楚（否则就会像第 46/47 轮那样
「把一种状态说成另一种」）：

| 判据 | 挡的是什么 | 挡不住什么 |
|------|-----------|-----------|
| `page_is_measured`（字符数 ≥ `MIN_CHARS`） | 白屏 / 页面根本没切过去 | **空库**（静态骨架本身够长） |
| `播种已执行` | **空库**（数据量相关的路径不执行） | 白屏 |

两条都记、都不通过即判负，才是完整的非空性。**只留一条就有一个洞**，
而两条的「洞」方向正好相反 —— 这与 `check_list_contract.py` 里
`non_emptiness_problems` 与字面量下限互补是同一个结构。

### （二）下限与实测量同源（`min_checks=len(PAGES)`）

第 37 轮在**本文件**上记下过这条（`check_list_contract.py` 的注释里引用了它），
但一直没改：下限写成 `len(PAGES)`，于是 `PAGES` 被清空时
`实测 == 下限 == 0`，判据空转。**实测**：把 `PAGES` 置空后跑，
输出是 `量了 0 条断言 · 0 通过 · 0 失败 · 下限 0 · 尺子判定：通过`。

修法：下限写字面量 `MIN_CHECKS = 33`（第 34 轮规矩：取实测值本身、不留余量）。
另加一条**双源校验**：`len(PAGES)` 必须等于 `MIN_CHECKS`，否则（清单增删时
只改了一边）当场报错——这正是「下限写字面量」要付的代价，得用守卫补回来。

### （三）没有尺子自检

同族 22 把尺子都有一段「注入已知缺陷看它报不报得出来」的自检，
只有本文件没有。于是「它有没有牙」只能靠人相信。本轮补上，两侧都验：

* **敏感性** —— 拿合成场景喂 `page_is_measured()`，白屏 / 正文过短 / 缺 `#content`
  三条都必须判「没量到」；
* **特异性** —— 正常的（正文够长 + 有容器）**不能**被判成「没量到」。

（本文件不必起浏览器就能自检：判据已抽成纯函数 `page_is_measured()`，
自检直接喂合成输入。这与第 33 轮把 `classify()` 抽出来的理由相同。）

### 退出码（接共享尺子 `_ui_ruler.py`，**不再自己写 `return 2`**）

    0 = 无脚本错误、无失败请求、无可疑文案，且**播种了**、每一页都量到了内容
    1 = 上面的判据里有任何一条不成立（含**未播种**）
    2 = 尺子自检失败 —— 这次的数字不可采信
    3 = 尺子没量（页数低于字面量下限）——「全绿」不可采信
    4 = 环境不可用（服务未就绪 / 找不到浏览器）

**第 80 轮：「服务未就绪」改走共享的 `require_service()`**，与其余 9 把尺子
同一个来源。原先这里是自己写的一段 12 次重试 + `return EXIT_NO_ENV` ——
退出码**是对的**，但它**绕过了尺子**：既不 `mark_no_env` 也不打汇总行，
「没量成」没被**声明**出来，退出码与判定档的映射又多了一处自己写的来源。
"""


import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import (  # noqa: E402
    EXIT_OK,
    EXIT_SELF_CHECK_FAILED,
    browser_stack,
    load_playwright,
    require_service,
    Ruler,
)

sync_playwright, _PW_NO_ENV = load_playwright()

#: 位置参数与开关混排时，BASE 不许吃到开关名（第 128 轮 W66）。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

PAGES = [
    # 第 179 轮：与 NAV 对齐（参考站的 8 个一级项 / 21 个页面）。
    # 撤出导航的页面不再逐个走查 —— 它们仍注册、仍可直达，但不在用户的路径上。
    "chat", "kb",
    "content", "materials", "contentHistory", "textTemplates",
    "agents",
    "bizManage", "fileManage", "fileList",
    "ppt", "pptTpl",
    "models", "trainDataset", "evalDataset", "qaPairs", "modelEval",
    # 第 193 轮：系统管理组里「登录日志」换成真正的登录留痕页（loginLog）；
    # 原来的会话日志页撤出导航（仍在、仍可直达），不在走查清单里。
    "settings", "loginLog", "deploy", "recommend",
]

#: 正文里出现即视为可疑（是「用户看到了不该看到的东西」的判据）
SUSPECT = ["undefined", "NaN", "[object Object]", "加载失败", "获取失败", "请求失败"]

#: 断言数下限。**写字面量，不写 `len(PAGES)`**（第 48 轮修）。
#:
#: 写 `len(PAGES)` 时，下限与「被测对象」同源：`PAGES` 被清空/截断后，
#: `实测 == 下限 == 0` —— `0 < 0` 为假，「尺子没量」那一档永远进不去。
#: 实测（第 48 轮）：`PAGES = []` 时输出
#: `量了 0 条断言 · 0 通过 · 0 失败 · 下限 0 · 尺子判定：通过`。
#: 这正是第 34 轮定的规矩（下限取**记录下来的实测值**，与实测量分处两个来源）。
#:
#: 值是**实测回填**的，不是 `len(PAGES)`：本文件每轮记
#: `len(PAGES)` 条「页面无问题」+ 2 条非空性（内容 / 播种），
#: 第 48 轮实测 = 33 + 2 = 35。所以它**不等于** `MIN_PAGES`，
#: 两者的关系由 `_page_list_matches_floor()` 显式对账（`MIN_CHECKS == MIN_PAGES + 2`）。
#:
#: **第 50 轮：35 → 40**（PAGES 33 → 38，新增内容生成 2 页 + 文件分析 3 页）。
#: **第 55 轮：40 → 41**（PAGES 38 → 39，新增「工作台」首页）。
#: **第 56 轮：41 → 42**（PAGES 39 → 40，新增「回收站」）。
#: **第 60 轮：42 → 43**（PAGES 40 → 41，新增「帮助中心」）。
#: **第 236 轮：回填到 23（= MIN_PAGES 21 + EXTRA_RECORDS 2）。**
#:   第 165 轮把导航收成一级单页时，`MIN_PAGES` 从 41 改到 38（后来又到 21），
#:   但 `MIN_CHECKS` 一直停在 40 —— 于是本尺子的**自检**每跑必报
#:   「MIN_CHECKS=40 与 MIN_PAGES+EXTRA_RECORDS=23 对不上」，自检失败 → 退 2，
#:   而那正好是「被测对象有毛病」的退出码，于是 `--no-env` 那条下游用例
#:   （`test_ruler_no_env`）把「尺子自己残了」读成了「服务没起也说成有毛病」。
#:   这处**不是**放宽：真正的防线是三常量对账，它这次正是因为对账先喊了才被发现；
#:   40 是个已经不存在的页面数，留着它只会让这条守卫永远红。
MIN_CHECKS = 23

#: 必须被走查到、且计入断言的**页面条数**下限（第 48 轮）。
#:
#: 与 `MIN_CHECKS` 分开写：前者是「断言条数」，后者是「清单条数」，
#: 把一个当另一个用，正是第 48 轮修的那个同源缺陷。二者关系被显式钉住。
#: **第 50 轮：33 → 38。第 55 轮：38 → 39（「工作台」）。第 56 轮：39 → 40（「回收站」）。
#: 第 60 轮：40 → 41（「帮助中心」）。**
#: 第 165 轮：41 → 38（照截图把「智能问答 / 知识库管理 / 概览 / 帮助」收成一级单页，
#: 会话管理 / 推荐与反馈 / 检索调试 / 索引问题 从导航撤下、改由页内入口进入）。
MIN_PAGES = 21

#: 除页面外的固定断言条数（非空性「内容」+ 非空性「播种」）。
EXTRA_RECORDS = 2

#: 正文短于这个数就认为这一页没渲染出东西（白屏 / 空态）。
#: 它只用于**判「量没量到」**，不是「内容好坏」的判据 —— 空态是合法状态，
#: 但空态下「截断/分页/总数」这些路径不会执行，所以它不能计入「已量」。
MIN_CHARS = 30

#: 已知可疑文案的出现位置（页面 id → 允许出现的列表）。
#: 空态页文本里合法地含「暂无」等词，不在此列 —— 一律按 SUSPECT 判。

_CHROME_HINTS = (
    os.environ.get("AF_CHROME"),
    r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe",
)


def _page_list_matches_floor() -> list[str]:
    """三个常量必须互相对得上：`PAGES` 条数、断言下限、固定附加条数。

    两条判据互补、缺一不可（第 48 轮）：

    * 下限写字面量 → 挡住「清单被清空」（`实测 == 下限 == 0` 判据空转）；
    * 但字面量的代价是**清单增删时可能漏改它** —— 那时下限会与真实清单脱节：
      加了 3 页却忘了把 33 改成 36，于是新加的 3 页无声地不受保护。

    所以这里显式对账。它**不是**「下限与实测量同源」（那是被禁的写法），
    而是「下限与**常量**对账」—— `PAGES` / `MIN_PAGES` / `EXTRA_RECORDS` 都是常量，
    实测量是运行产物，两者不同源。

    等式：`MIN_CHECKS == MIN_PAGES + EXTRA_RECORDS`，且 `len(PAGES) == MIN_PAGES`。
    两条都钉住，才能保证「清单被截断」和「附加断言被删」都能被抓到。
    """
    problems: list[str] = []
    n = len(PAGES)
    if n != MIN_PAGES:
        problems.append(
            f"PAGES 有 {n} 项，但页面下限 MIN_PAGES 写的是 {MIN_PAGES} —— "
            "清单增删后忘了同步下限（这一条挡的正是「下限写死」的代价）"
        )
    if MIN_CHECKS != MIN_PAGES + EXTRA_RECORDS:
        problems.append(
            f"MIN_CHECKS={MIN_CHECKS} 与 MIN_PAGES+EXTRA_RECORDS="
            f"{MIN_PAGES + EXTRA_RECORDS} 对不上 —— 附加断言被删了却没改下限"
        )
    if len(set(PAGES)) != n:
        dup = sorted(p for p in set(PAGES) if PAGES.count(p) > 1)
        problems.append(f"PAGES 里有重复项 {dup} —— 重复会让「量了 N 条」虚高")
    return problems


def page_is_measured(chars: int, has_content: bool) -> bool:
    """「这一页到底量到了没有」的判据（**纯函数**，自检直接喂合成输入）。

    抽出成纯函数有两个原因：

    1. **能在自检里真调用** —— 写成内联 `if chars < MIN_CHARS` 时，
       把 `<` 改成 `<=`、或把 `MIN_CHARS` 改小，静态断言看不出来（第 35 轮教训）；
    2. **它是本轮的核心判据** —— 「没量到」与「没问题」在本文件里
       本来是同形的（都是 0 个错误、0 个失败请求）。
    """
    return has_content and chars >= MIN_CHARS


#: 自检场景：(说明, 字符数, 有没有正文容器, 期望「量到了吗」)
SELF_CHECK_CASES = [
    # —— 敏感性：三种「没量到」都必须判出来 ——
    ("白屏（字符数 0）", 0, True, False),
    ("正文过短（空态 / 加载中）", MIN_CHARS - 1, True, False),
    ("找不到正文容器 #content", 500, False, False),
    # —— 特异性：正常的不能被判成「没量到」——
    ("恰在下限（边界）", MIN_CHARS, True, True),
    ("正常页面", 500, True, True),
]


def self_check() -> tuple[bool, list[str]]:
    """证明这把尺子有牙。**不起浏览器**，纯函数即可。

    这是全站 23 把尺子里最后一把补自检的（第 48 轮）。
    两侧都验：**敏感性**（三种「没量到」都要报出来）与
    **特异性**（正常页面不能被误判成「没量到」）。

    **它不验「播种」那一条** —— 那条是控制流（`seed()` 的返回值），
    不是纯函数，无法用合成输入喂。它的守卫在别处：
    `tests/test_agent_tools.py` 里断言「未播种时报负」，
    以及横向验收里 walk 那两段必须退出 0（空库时退出 1，会当场红）。
    """
    problems: list[str] = []

    for label, chars, has_content, expect in SELF_CHECK_CASES:
        got = page_is_measured(chars, has_content)
        if got != expect:
            problems.append(f"{label}：期望「量到了={expect}」，实得「{got}」")

    # 两侧都必须有场景覆盖 —— 少了非空性那一半，「见谁都报通过」会假通过
    if not any(not c[3] for c in SELF_CHECK_CASES):
        problems.append("自检没有覆盖「没量到」那一侧（敏感性没验）")
    if not any(c[3] for c in SELF_CHECK_CASES):
        problems.append("自检没有覆盖「量到了」那一侧（特异性没验）")

    # 下限必须写字面量、且与清单对账 —— 同源写法是第 48 轮修掉的那个洞
    problems.extend(_page_list_matches_floor())
    if MIN_CHECKS <= 0:
        problems.append(f"下限 MIN_CHECKS={MIN_CHECKS} 必须为正 —— 0 会让非空性门失效")

    return (not problems), problems


def _chrome():
    for p in _CHROME_HINTS:
        if p and Path(p).exists():
            return p
    for name in ("chrome", "chromium", "google-chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None



def seed() -> bool:
    """播撒真实量级的数据。返回**是否真的播了**（第 48 轮起）。

    空库走查看不出任何问题——第 7~9 轮的缺陷全在「有数据」时才现形
    （截断、分页、总数取错、勾选被重建抹掉）。所以走查必须带数据。
    数据量刻意超过各页单页上限，用于暴露静默截断。

    返回值存在的原因：调用方原先**无法区分**「播了」与「没播」——
    两者都只是打印一行然后继续。第 48 轮实测到那个后果：
    空库 + 跳过播种时，汇总行与种子化运行**逐字相同**（33/33 通过、退出码 0）。
    """
    import json
    import time

    from app.core.database import DatabaseFactory
    from app.models import (
        Agent,
        AgentRun,
        ApiKey,
        ContentRecord,
        Conversation,
        CustomTool,
        Dataset,
        DatasetSample,
        EvalTask,
        Feedback,
        KnowledgeBase,
        Message,
        Presentation,
        Prompt,
        Workflow,
    )
    from app.models.api_key import hash_key

    DatabaseFactory.initialize(os.environ["DATABASE_URL"])
    now = time.time()
    with DatabaseFactory.session_scope() as s:
        if s.query(AgentRun).count() >= 300:
            print("  已有数据，跳过播种")
            return True

        # 运行追踪：320 条，跨越三种状态与三种策略
        # 状态取值必须与后端一致（running / succeeded / failed），
        # 否则前端按 succeeded 算成功率会永远得到 0%。
        for i in range(320):
            status = ("succeeded", "failed", "running")[i % 3]
            s.add(
                AgentRun(
                    run_id=f"walk-run-{i:04d}",
                    task=f"走查任务 {i}：请统计第 {i} 季度华东区的销售情况，并按产品线拆分后给出结论与改进建议",
                    strategy=("react", "plan_execute", "reflection")[i % 3],
                    model=("Qwen3-32B-FP8", "deepseek-v3", "glm-4")[i % 3],
                    status=status,
                    output="这是模型的回答。" * 3 if status == "succeeded" else None,
                    error="上游网关超时" if status == "failed" else None,
                    started_at=now - i * 60,
                    finished_at=now - i * 60 + 3.2 if status != "running" else None,
                    duration_ms=3200 + i,
                    usage_json=json.dumps(
                        {
                            "prompt_tokens": 120 + i,
                            "completion_tokens": 240 + i,
                            "total_tokens": 360 + 2 * i,
                        }
                    ),
                    tool_calls_json=json.dumps([{"name": "search", "args": {"q": f"q{i}"}}]),
                    steps_json=json.dumps([{"index": 1, "thought": "分析", "action": "search"}]),
                    events_json=json.dumps(
                        [
                            {"type": "run_started", "run_id": f"walk-run-{i:04d}", "seq": 0, "ts": now, "data": {}},
                            {"type": "run_finished", "run_id": f"walk-run-{i:04d}", "seq": 1, "ts": now + 3, "data": {}},
                        ]
                    ),
                    trace_json=json.dumps({"spans": [{"name": "llm", "ms": 1200}]}),
                )
            )

        # 内容生成记录：140 条
        for i in range(140):
            s.add(
                ContentRecord(
                    template_id=("wechat_article", "xiaohongshu", "official_doc")[i % 3],
                    template_name=("公众号文章", "小红书笔记", "公文写作")[i % 3],
                    category=("marketing", "social", "official")[i % 3],
                    params_json=json.dumps({"topic": f"主题 {i}", "tone": "专业"}, ensure_ascii=False),
                    output=f"这是第 {i} 篇生成内容。" * 10,
                    model="Qwen3-32B-FP8",
                    char_count=420 + i,
                    elapsed_ms=8000 + i,
                )
            )

        # 数据集：三类各若干；其中训练集样本 260 条（超单页上限）
        specs = [("train", "客服对话微调集", 260), ("train", "行业知识指令集", 40),
                 ("eval", "通用能力评测集", 60), ("eval", "长文理解基准", 25),
                 ("qa", "产品问答标注集", 90), ("qa", "售后问答对", 18)]
        for kind, name, n in specs:
            ds = Dataset(name=name, kind=kind, description=f"{name}（走查用）",
                         status="published", version="v1", sample_count=n)
            s.add(ds)
            s.flush()
            for j in range(n):
                s.add(DatasetSample(dataset_id=ds.id, input_text=f"{name} 的第 {j} 个问题是什么？",
                                    output_text=f"第 {j} 个参考答案。", tags_json=json.dumps(["走查"])))

        # 模型评测任务：12 条（含一条超长样本数）
        ds_eval = s.query(Dataset).filter(Dataset.kind == "eval").first()
        for i in range(12):
            s.add(EvalTask(
                name=f"模型横评 {i:02d}", dataset_id=ds_eval.id if ds_eval else 1,
                dataset_name=ds_eval.name if ds_eval else "评测集",
                models_json=json.dumps(["Qwen3-32B-FP8", "deepseek-v3"]),
                metrics_json=json.dumps(["accuracy", "keyword_hit", "latency"]),
                status=("completed", "failed", "running", "pending")[i % 4],
                progress=100 if i % 4 == 0 else 0,
                result_json=json.dumps({"Qwen3-32B-FP8": {"accuracy": 0.82, "latency": 1.3}}),
                error="模型服务不可用" if i % 4 == 1 else None,
                sample_limit=20 + i,
            ))

        # 反馈：60 条
        for i in range(60):
            s.add(Feedback(message_id=i + 1, user_id=1, rating=(i % 5) + 1,
                           comment=f"第 {i} 条反馈意见", feedback_type=("rating", "correction", "suggestion")[i % 3]))

        # 对话：45 段，每段 2~4 条消息
        for i in range(45):
            conv = Conversation(user_id=1, title=f"走查对话 {i:02d}：关于第 {i} 个问题")
            s.add(conv)
            s.flush()
            for j in range(2 + i % 3):
                s.add(Message(conversation_id=conv.id, role="user" if j % 2 == 0 else "assistant",
                              content=f"第 {i} 段对话的第 {j} 条消息内容。"))

        # 知识库 + 文档：210 篇（超单页上限）
        kb = KnowledgeBase(name="走查知识库", description="用于走查")
        s.add(kb)
        s.flush()
        for i in range(210):
            from app.models import Document
            s.add(Document(knowledge_base_id=kb.id, file_name=f"走查文档{i:03d}.md",
                           file_path=f"/tmp/walk{i:03d}.md", status="completed",
                           chunk_count=12, file_size=1200 + i))

        # 提示词：25 条（内容在版本表里）
        from app.models import PromptVersion
        for i in range(25):
            pr = Prompt(name=f"走查提示词 {i:02d}", category="general",
                        description=f"第 {i} 条", current_version=1)
            s.add(pr)
            s.flush()
            s.add(PromptVersion(prompt_id=pr.id, version=1,
                                content="你是助手，请回答 {{question}}",
                                variables_json=json.dumps(["question"]),
                                note="初始版本", model="Qwen3-32B-FP8", temperature=0.7))

        # 智能体：6 个单智能体 + 3 个多智能体（成员引用前 3 个单智能体）
        # 空库走查时这一页只有 315 字符——空态会掩盖所有细节问题。
        #
        # 工具名必须用**注册表里真实存在**的。第 11 轮之前这里写的是
        # `current_time`，而它根本不存在——播种数据本身就是脏的，
        # 于是「失效工具名」这条路径一直没人走到。
        # 现在：大多数智能体挂真实工具，另外**故意**留一个历史遗留的假名，
        # 因为线上任何在修复前配置过的智能体，库里就是长这样的。
        singles = []
        for i in range(6):
            tools = ["calculator", "search_knowledge_base"][: 1 + i % 2]
            if i == 5:
                tools = tools + ["knowledge_search"]  # 历史遗留的失效名
            ag = Agent(
                name=f"走查智能体 {i}", description=f"第 {i} 个走查用智能体",
                icon="走", agent_type="single", model="Qwen3-32B-FP8",
                system_prompt=f"你是第 {i} 号助手，请简洁作答。" * 6,
                temperature=0.7, max_steps=6,
                strategy=("react", "plan_execute", "cot")[i % 3],
                tools_json=json.dumps(tools),
                skills_json=json.dumps([]),
                knowledge_base_ids_json=json.dumps([]),
                enabled=1 if i % 4 else 0, is_default=1 if i == 0 else 0,
            )
            s.add(ag)
            s.flush()
            singles.append(ag.id)
        for i in range(3):
            s.add(Agent(
                name=f"走查多智能体 {i}", description=f"第 {i} 个多智能体（走查）",
                icon="多", agent_type="multi",
                members_json=json.dumps(singles[: 2 + i]),
                collaboration_mode=("sequential", "hierarchical", "parallel")[i],
                aggregate_mode=("summary", "concat", "last")[i],
                max_rounds=3, enabled=1,
            ))

        # 工作流：4 条（含一个多节点 DAG）
        defs = [
            {"entry": "n1", "nodes": [{"id": "n1", "type": "llm", "name": "起草",
                                       "config": {"prompt": "写一段 {{topic}}"}}],
             "edges": []},
            {"entry": "n1",
             "nodes": [{"id": "n1", "type": "input", "name": "输入", "config": {}},
                       {"id": "n2", "type": "llm", "name": "改写", "config": {"prompt": "改写"}},
                       {"id": "n3", "type": "output", "name": "输出", "config": {}}],
             "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}]},
        ]
        for i in range(4):
            d = defs[i % len(defs)]
            s.add(Workflow(id=f"wf_walk_{i:02d}", name=f"走查工作流 {i}",
                           description=f"第 {i} 条走查工作流",
                           definition_json=json.dumps(d, ensure_ascii=False),
                           status=("draft", "published")[i % 2], version=1 + i,
                           run_count=i * 7))

        # 自定义工具：3 个
        for i in range(3):
            s.add(CustomTool(
                name=f"walk_tool_{i}", description=f"走查自定义工具 {i}：查询第 {i} 类信息",
                tool_type=("http", "template")[i % 2],
                parameters_json=json.dumps(
                    [{"name": "q", "type": "string", "description": "查询词", "required": True}]
                ),
                config_json=json.dumps({"url": f"https://example.invalid/api/{i}", "method": "GET"}),
                enabled=1, call_count=i * 3,
            ))

        # API 密钥：3 条
        for i in range(3):
            raw = f"sk-walk{i:02d}" + "0" * 24
            s.add(ApiKey(name=f"走查密钥 {i}", key_hash=hash_key(raw),
                         key_prefix=raw[:10] + "…", quota=(0, 1000, 500)[i],
                         used_count=(0, 320, 500)[i], enabled=bool(i != 2),
                         description=f"第 {i} 条走查密钥"))

        # 演示文稿：130 份
        for i in range(130):
            s.add(Presentation(title=f"走查文稿{i:03d}", topic="走查", theme="blue",
                               template_key="business",
                               slides_json=json.dumps([{"title": f"第 {i} 页", "points": ["要点"]}],
                                                      ensure_ascii=False),
                               slide_count=1, model="walk"))

    print("  已播种：320 运行 / 140 内容记录 / 6 数据集 / 12 评测 / 60 反馈 / 45 对话 / 210 文档 / 130 文稿"
          " / 9 智能体 / 4 工作流 / 3 工具 / 3 密钥")
    return True


def main() -> int:
    # 先验尺子，再下结论。自检不过 → 这一轮的数字不可采信（第 48 轮补）。
    ok, problems = self_check()
    print("---- 尺子自检 ----")
    if not ok:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的数字不可采信（可能测不出真缺陷，或见谁都报）")
        return EXIT_SELF_CHECK_FAILED
    print(f"  尺子自检 通过（{len(SELF_CHECK_CASES)} 个已知样本，"
          f"两侧全覆盖：能测出「没量到」，也不误伤正常页面）")

    # 断言记进共享尺子（第 34 轮）：一个页面记一条。
    # 下限写字面量（第 48 轮修）——写 `len(PAGES)` 会与实测量同源，
    # 清单被清空时两边一起变 0（实测输出「量了 0 条断言 · 下限 0 · 通过」）。
    # 「清单与下限对不对得上」由自检里的 `_page_list_matches_floor()` 兜住。
    ruler = Ruler("walk", min_checks=MIN_CHECKS)

    # 浏览器栈不可用 → 声明「无环境」（第 78 轮）。与「服务未就绪」同为退出码 4。
    if _PW_NO_ENV:
        ruler.mark_no_env(_PW_NO_ENV)
        return ruler.finish()

    # 服务没起 = **无环境**（退出码 4）（第 80 轮）。统一走共享入口：
    # 探不通时它会 `mark_no_env` + `finish()`，退出码与判定档**只有一处说了算**。
    require_service(ruler, BASE)

    # ---- 播种：**它是判据的一部分，不是提示行**（第 48 轮）----
    #
    # 改造前：
    #     if os.environ.get("AF_SEED", "1") == "1":
    #         if os.environ.get("DATABASE_URL"): seed()
    #         else: print("  未设置 DATABASE_URL，跳过播种（页面级检查仍然有效…）")
    #
    # 最后那句括号里的话是**未经证实的断言**，而第 48 轮实测正好反证了它：
    # 空库走查的汇总行与种子化运行**逐字相同**（33/33 通过、退出码 0）——
    # 页数一样多，但内容的**种类**少了一整个维度（截断 / 分页 / 总数全不执行）。
    #
    # 现在：没播种 = 这一轮 **判负**（「数据量相关」这一整类没查）。
    #
    # 注意 `AF_SEED=0` 的语义（第 48 轮）：它**不是**「跳过播种但照样报绿」，
    # 而是「我知道这轮不查数据量相关的东西，我接受判负」。
    # 原先那句「此时**不判**数据量相关的缺陷」是错的 —— 代码照样判，
    # 而且必须判（否则它就变回「跳过播种却报绿」那个洞本身）。
    seeded = False
    if os.environ.get("AF_SEED", "1") == "1":
        if os.environ.get("DATABASE_URL"):
            seeded = seed()
        else:
            print("  未设置 DATABASE_URL —— 无法播种")
    else:
        print("  AF_SEED=0 —— 明确要求不播种；本轮**按未播种判负**"
              "（「数据量相关」这一整类没查，不能报「通过」）")
    if not seeded:
        print("  !! 本轮**没有播种**：空库走查看不出「数据量相关」的缺陷"
              "（截断 / 分页 / 总数取错 / 勾选被重建抹掉）—— 那些路径根本不会执行。")

    report = {}
    measured = 0          # 真正量到内容的页数（第 48 轮新增）
    unmeasured: list[str] = []
    with browser_stack(ruler) as p:
        exe = _chrome()
        kwargs = {"args": ["--no-proxy-server"]}
        browser = p.chromium.launch(executable_path=exe, **kwargs) if exe else p.chromium.launch(**kwargs)
        # AF_VIEW=390x844 可在窄屏下跑同一套走查（默认桌面 1440x900）。
        # 第 19 轮加了窄屏侧栏抽屉，布局在窄屏下换了一套定位方式，
        # 所以窄屏必须能跑同一份检查，而不是另写一份。
        _vw, _vh = (os.environ.get("AF_VIEW") or "1440x900").lower().split("x")
        ctx = browser.new_context(viewport={"width": int(_vw), "height": int(_vh)})
        page = ctx.new_page()

        errors: list[str] = []
        bad: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "response",
            lambda r: bad.append(f"{r.status} {r.request.method} {r.url}")
            if r.status >= 400
            else None,
        )

        page.goto(BASE, wait_until="domcontentloaded")
        # 等 boot 真正跑完：`pages` 注册在 bootOnce 之前，而 boot 末尾会 showPage('chat')。
        # 只等 pages 存在就动手，随后的 showPage 会被 boot 顶掉，量到的其实是别的页面。
        # `.page.active` 出现才是「启动完成」的 DOM 级判据。
        page.wait_for_function(
            "() => typeof showPage === 'function' && typeof pages === 'object' && !!document.querySelector('.page.active')",
            timeout=20000,
        )

        for pid in PAGES:
            errors.clear()
            bad.clear()
            registered = page.evaluate("(id) => !!pages[id]", pid)
            if not registered:
                report[pid] = {"registered": False}
                ruler.check(False, f"{pid} 已注册", "未注册")
                # 未注册的页永远量不到 —— 计入「没量到」清单（第 48 轮）
                unmeasured.append(f"{pid}(未注册)")
                print(f"  !! {pid:<16} 未注册", flush=True)
                continue
            # 卡住时这一行之后没有结果行 —— 那这页就是卡住的那页（第 116 轮：
            # 一次 1800s 挂死，因为没有任何「走进哪页」的记录，只能人工重走）。
            print(f"  -> {pid}", flush=True)
            page.evaluate("(id) => showPage(id)", pid)
            page.wait_for_timeout(1500)  # 给页面自己的数据请求留时间

            # 页面正文容器是 #content。**不允许静默降级到 body**：
            # body 里混着左侧导航与会话侧栏，长度随当前页残留的侧栏漂移，
            # 度量值会毫无意义——第 11 轮就被它骗过一次（「智能体页只有 314 字」
            # 其实是 body 的字符数，页面本身渲染得好好的）。
            # 度量工具的选择器取不到，应当**报错**，而不是换一个东西来量。
            probe = page.evaluate(
                """() => {
                    const el = document.getElementById('content');
                    if (!el) return {ok: false, text: ''};
                    return {ok: true, text: el.innerText || ''};
                }"""
            )
            if not probe["ok"]:
                errors.append("找不到页面正文容器 #content（度量已中止，不降级到 body）")
                text = ""
            else:
                text = probe["text"]
            chars = len(text.strip())
            # 「这一页到底量到了没有」—— 第 48 轮新增的独立判据。
            # 未播种的走查里，多数页是空态（chars 很小），那些页上
            # 「截断 / 分页 / 总数」根本不会执行；把它们计入「已量」
            # 就是「一项都没问过」冒充「全过」。
            got_content = page_is_measured(chars, bool(probe["ok"]))
            if got_content:
                measured += 1
            else:
                unmeasured.append(f"{pid}({chars}字)")
            hit = [m for m in SUSPECT if m in text]
            report[pid] = {
                "registered": True,
                "errors": list(dict.fromkeys(errors)),
                "bad": list(dict.fromkeys(bad)),
                "suspect": hit,
                "chars": chars,
                "measured": got_content,
                # 留一段真实正文，便于人工核对「渲染出来的到底是什么」
                "head": text.strip()[:120],
            }
            flag = "FAIL" if (errors or bad or hit) else "ok  "
            ruler.check(
                not (errors or bad or hit),
                f"{pid} 页面无问题",
                f"err={len(errors)} bad={len(bad)} suspect={hit}",
            )
            print(
                f"  {flag} {pid:<16} chars={chars:<5}"
                f" err={len(errors)} bad={len(bad)} suspect={hit}",
                flush=True,
            )
            print(f"        ▸ {text.strip()[:80].replace(chr(10), ' / ')}", flush=True)
            for b in list(dict.fromkeys(bad))[:4]:
                print(f"        ↳ {b}", flush=True)
            for e in list(dict.fromkeys(errors))[:2]:
                print(f"        ✗ {e[:160]}", flush=True)

        browser.close()

    out = Path("logs/walk-report.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    broken = {k: v for k, v in report.items() if not v.get("registered") or v.get("errors") or v.get("bad") or v.get("suspect")}
    print(f"\n================ 汇总：{len(broken)} / {len(PAGES)} 个页面有问题 ================")
    for k, v in broken.items():
        if not v.get("registered"):
            print(f"  {k}: 未注册")
            continue
        print(f"  {k}: err={v['errors']} bad={v['bad'][:3]} suspect={v['suspect']}")
    print(f"量到内容 {measured}/{len(PAGES)} 页 · 报告已写入 {out}")

    # ---- 两条互补的非空性判据（第 48 轮新增）----
    #
    # 两条都要有，**缺一条就有一个洞**，而且两个「洞」的方向正好相反：
    #
    #   ① `非空性：每一页都量到了内容`（字符数 ≥ MIN_CHARS）
    #      —— 挡**白屏** / 页面没切过去；**挡不住空库**（静态骨架本身够长，
    #      第 48 轮实测：空库下 33 页全都 ≥ 30 字，最小是 agents 页 45 字）。
    #   ② `播种已执行`
    #      —— 挡**空库**（数据量相关的路径根本不执行）；**挡不住白屏**。
    #
    # 只留 ① 或只留 ② 都会漏掉一整类，所以两条都记。
    # 这与 `check_list_contract.py` 里「非空性判据 + 字面量下限」互补同构。
    #
    # 字面量下限 `min_checks=MIN_CHECKS` 是**第三条**，挡「清单被清空」——
    # 那时 ①② 可能都成立或都无从判定，唯有「实测 < 33」能看出来。
    detail = f"量到内容 {measured}/{len(PAGES)} 页（字符数 ≥ {MIN_CHARS}）"
    if unmeasured:
        detail += f" · 没量到：{unmeasured[:8]}{'…' if len(unmeasured) > 8 else ''}"
    # 用 `check()` 而不是 `record()`：这两条要**出现在日志里**供 runner grep
    # （`record()` 只记录不回显 —— 第 38 轮给自带报告格式的尺子设计的）。
    ruler.check(
        measured == len(PAGES) and len(PAGES) > 0,
        "非空性：每一页都真的量到了内容",
        detail,
    )
    # 播种单记一条：「没播种」与「页面都空」是两件事，分开报才判得清根因，
    # 也才能让「空库走查报绿」这条**不再靠注释**（runner 里那句话此前无人执行）。
    ruler.check(
        seeded,
        "播种已执行（空库走查看不出数据量相关的缺陷）",
        "已播种" if seeded
        else "**没播种** —— 截断/分页/总数这几类缺陷本轮一处都没查",
    )

    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "verify_ui_walk.py", "summary": "浏览器全页面走查（41 个页面段）", "flags": ("--self-check",), "positional": 1}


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
        # **不写三元式收尾**（第 48 轮）：
        # 「`sys.exit(` + 条件表达式」这种写法与「空即绿」那几种收尾
        # **长得一模一样**，`check_ui_ruler_contract.py` 会把它当残留坏写法报出来
        # （实测：本块第一版就撞上了，契约体检当场报 1 个未达契约）。
        # 它在这里语义上是对的（判的是自检，不是断言数），但**外观不可区分**——
        # 与其让检查器为我开一个例外，不如把写法换成显式分支。
        # （连注释里都不写出那个模式：检查器扫的是**原始源码**，注释也算。）
        if _ok:
            sys.exit(EXIT_OK)
        sys.exit(EXIT_SELF_CHECK_FAILED)
    sys.exit(main())
