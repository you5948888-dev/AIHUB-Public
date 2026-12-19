"""端到端体检脚本共用的「尺子」（第 34 轮）。

## 为什么要有它

18 个 ``verify_ui_*.py`` 各自抄了一份 ``check()``，而且收尾判定都是这三种之一：

    passed = sum(1 for x in RESULTS if x)
    sys.exit(0 if passed == len(RESULTS) else 1)      # 9 个脚本

    sys.exit(0 if all(RESULTS) else 1)                # 4 个脚本

    return 1 if failed else 0                         # 5 个脚本

三种写法看起来各不相同，但**共同点是同一个**：

    断言数为 0 时，全部报绿。

    · ``0 == 0`` → True
    · ``all([])`` → True
    · 空的 ``failed`` 列表 → falsy

也就是说，一把**一次都没量**的尺子，和一把量了 86 条全过的尺子，
输出完全相同。这正是第 32 轮那条教训的翻版：

    **「尺子瞎了」与「页面干净」同形。**

第 32 轮修的是尺子「只量横向」，第 33 轮修的是尺子「自己不会自检」，
这一轮修的是尺子「可以什么都不量就报绿」——即**非空性**。

## 三条硬规矩

1. **断言数必须 ≥ ``min_checks``**，否则一律非零退出，并显式说明「尺子没量」。
2. **收尾只允许调用 ``finish()``**，不得自己拼 ``all(...)`` / ``== len(...)`` /
   ``if xxx else 0``——那三种写法都会在空断言时报绿。
3. **签名统一为 ``check(ok, name, detail="")``**。
   历史上 ``verify_ui_editor.py`` / ``verify_ui_ppt.py`` / ``verify_ui_tracing.py``
   三把尺子是 ``check(name, ok, detail)``，参数顺序与其余 15 个**正好相反**。
   两种顺序混用是纯粹的踩雷点：把 ``check(cond, "名字")`` 抄进 ``check(name, ok)``
   的脚本里，``name`` 落进 ``ok`` 位置变成「非空字符串 → 恒真」，
   于是**全部断言恒过、永久全绿，而没有任何报错**。
   第 34 轮的处置是给那三个脚本套一个带类型检查的适配器；
   **第 36 轮把 54 处调用点逐个对调、删掉适配器**，并把「参数顺序」升级成
   被检查的不变式（见 ``check_ui_ruler_contract.py`` 第 6 条）。

   另有 ``record(ok, name, detail="")`` —— **只记录不打印**，给自带报告格式的
   尺子用（第 38 轮：``check_list_contract.py`` 要按 ok/WARN/SKIP/FAIL 分组打）。
   ``check()`` = ``record()`` + 回显，两者共用同一份记录。

## 第 37 轮：下限是「记录下来的实测值」，所以「实测 ≠ 下限」本身要报出来

第 34 轮定的规矩是**下限取实测值本身、不留余量**（留余量等于留一个可以静默少量的
口子）。但那时只挡住了**一个方向**：

* ``实测 < 下限`` → 判「尺子没量」（退出码 3）✓
* ``实测 > 下限`` → **什么都不发生**。

第二种的含义是**闸门比记录时松了** —— 有人把 ``min_checks`` 改小，
或者加了断言却没重新记录。第 34 轮把这一条登记成「`min_checks` 没有守卫钉住」，
连续两轮顺延；第 37 轮补上。

做法分两半：

* **尺子**永远把 ``与下限相差 {+d}`` 打进汇总行（这是一条事实，任何时候都该看得到）；
* **严格档**（``AF_UI_STRICT_FLOOR=1``）下，正漂移直接判失败（退出码 5）。
  横向验收会打开它 —— 那里是**种子化的环境**，实测值必须是确定的
  （实测：第 35、36 两轮横向运行，19 次调用里「实测 == 下限」**逐字成立**）。

为什么不把严格判定无条件打开：尺子是通用件，而「实测会抖」时该修的是尺子本身，
不是放宽下限 —— 把严格档绑在**验收环境**上，既挡住了漂移，
又不会让任何人本地跑一次就撞上无关的失败。

## 第 78 轮：浏览器尺子的第三态（`load_playwright`）

第 66 轮发现「``EXIT_NO_ENV = 4`` 从来没有被返回过」，修的是
``check_list_contract.py`` 一把。**漏了的还有 20 把浏览器尺子** —— 它们
（19 个 ``verify_ui_*.py`` + ``check_clipped_content.py``）都在**模块顶层**写：

    from playwright.sync_api import sync_playwright

浏览器栈没装时，ImportError 在**导入期**抛出，解释器给的退出码是 **1**。
于是「没装浏览器」与「尺子真量到了缺陷」在退出码上**完全同形**，
而修法完全相反（去装浏览器 vs 去修布局）。这正是第 66 轮那条判据的翻版：

    **「没量成」不许与「被测对象有毛病」同形。**

所以本轮把 import 从模块顶层搬进 ``load_playwright()``：导入模块本身不再
触发 ImportError，只有在真正要用浏览器时才拿到理由，调用方据此
``mark_no_env()`` → 退出码 4。

## 第 79 轮：浏览器**起不来**也是无环境（`browser_stack`）

第 78 轮堵住了「浏览器栈没装」（import 期）。**漏掉了另一半** ——
装了 playwright 却没 ``playwright install chromium`` 时：

    · ``import playwright`` **成功**，第 78 轮的导入期守卫整条走不到；
    · ``p.chromium.launch(...)`` 抛 ``Error: Executable doesn't exist ...``；
    · 异常在模块体（或 ``main()``）里炸开 → 解释器给的退出码还是 **1**。

实测（第 79 轮取证）：在一个「import 成功、launch 必抛错」的桩包下跑
``verify_ui_admin`` / ``verify_ui_reflection`` / ``verify_ui_async`` /
``check_clipped_content``，**4/4 全部 rc=1**，与「尺子量到了真缺陷」同形 ——
而这两件事的修法完全相反（去 ``playwright install chromium`` vs 去改页面）。

判据与第 66、78 两轮**同一条**：

    **「没量成」不许与「被测对象有毛病」同形。**

修法：把 ``with sync_playwright() as p:`` 换成共享的
``with browser_stack(尺子) as p:``。它在 **start 与 launch** 两处兜住异常 →
``mark_no_env()`` → 退出码 4；**with 正文一行不包** ——
否则真断言错误会被吞成「无环境」，那就把一个缺口换成了另一个。

## 第 80 轮：服务**没起**也是无环境（`require_service`）

第 78、79 两轮把浏览器那一侧堵完了（没装 → 4、起不来 → 4）。**漏了第三个口**：
尺子开浏览器之前先要连服务，而这一段的写法各家不同、错的占多数 ——

    · 6 把（`agents` / `content` / `models` / `ppt` / `tracing` / `workflow`）
      连不上时 `print("服务未就绪…")` + **`return 2`**。而 `2` 是
      `EXIT_SELF_CHECK_FAILED` 的码，语义是「**尺子自检失败**，这次的数字不可采信」
      —— 张冠李戴：这是「没量成」，不是「尺子坏了」，更不是「被测对象有毛病」；
    · 3 把（`auth` / `iq` / `permissions`）**压根没有预检**，第一个请求就把
      httpx 的 `ConnectError` 抛出去 → 解释器给的退出码 **1**，与
      「尺子真的量到了缺陷」同形（第 79 轮门 D 实测：这三把在服务预检处
      直接抛 traceback）。
    · `verify_ui_walk.py` 那份当时看着是对的（返回 4），但它**绕过了尺子**：
      既不 `mark_no_env` 也不打汇总行 —— 「没量成」没被**声明**出来，
      退出码与判定档的映射又多了一处自己写的来源。

判据与第 66 / 78 / 79 三轮**同一条**：

    **「没量成」不许与「被测对象有毛病」同形。**

修法是共享入口 `require_service(尺子, base)`：探 `/health`，探不通就
`mark_no_env()` + `finish()`（退出码 4）。**判据的边界**：探到 HTTP 响应
（哪怕 500）就算「服务在」—— 目标**在**但病了，那是被测对象的毛病（该报 1），
所以这里刻意**不** `raise_for_status()`，否则会把真缺陷藏进第三态。

## 第 81 轮：子进程的依赖口径（`child_pythonpath`）

第 77 轮已经在 `check_guards_mutation.py` 的注释里写下过这条：`.pylibs` 里是
**cp313 二进制**，只配套托管解释器，**换了别的解释器再掺进去会 import 崩**。
问题是**只有那一家照做了**，另有 4 处仍在无条件往子进程塞 `.pylibs`。实测后果：

    `verify_db_sources.py` 的探针（真子进程）在 conda 3.12 下导入期就崩 →
    尺子把这次崩溃记成 **rc=1「真有毛病」** → `final_sweep` 判 1（而不是 4）。
    **门 A 的最后一个红点，其实长在尺子自己的口径里。**

修法是共享入口 `child_pythonpath()`：**不猜口径，也不自己造口径** ——
子进程照抄调用方的 `PYTHONPATH`，再补上仓库根。`.pylibs` 该不该上场，
只有跑这一趟的人知道（shell 入口 `export`、或 CI 的 site-packages）。

## 退出码约定

    0  量够了，且全过
    1  量够了，但有失败
    3  尺子没量（断言数低于下限）——「全绿」不可采信
    4  环境不可用（服务没起 / 找不到浏览器 / 浏览器起不来）—— 与「尺子坏了」不是一件事
    5  下限比实测低（严格档下）—— 闸门比记录时松了

``--self-check`` 模式：用合成场景证明这把尺子有牙（敏感性 / 特异性 / 非空性 /
陈旧性四侧都成立，且严格档的两个取值都被覆盖），打印可 grep 的一行结论，
自检不过返回 2。
"""

from __future__ import annotations

import io
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

#: 仓库根：**从本文件位置推导**，不写死盘符（第 39 轮的规矩；脚本被搬到
#: 别处、或 CI 检出到别的路径时照样成立）。
ROOT = Path(__file__).resolve().parent.parent


def _utf8_streams() -> None:
    """把本进程的 stdout/stderr 钉到 UTF-8（第 124 轮 W75）。

    判定文案里带 ✓/✗ 与中文。Windows 上没带 `PYTHONUTF8=1` 时
    `sys.stdout.encoding` 是 **gbk**（实测），于是
    `check_guards_mutation.py --only M549` 在**第一行进度 print** 上抛
    `UnicodeEncodeError` 退出：变异文件已经在 `finally` 里还原了，但**整份报告没了**，
    退码是 1 —— 而按下面的退出码约定，1 读作「量够了，但有失败」。
    也就是说，这与「0 条断言也报绿」是同一类病：**尺子的输出面坏了，读数就不可采信**，
    而修法完全相反（前者该去补环境变量，读数却指向「代码有毛病」）。

    为什么做在 import 期而不是各脚本的 `main()`：本文件是**唯一一处**
    「所有会打印判定的入口都经过」的地方（实测：`scripts/*.py` 里含 ✓/✗ 的
    脚本全部 import 它，无一例外）。

    `errors="replace"` 而不是 `strict`：宁可打印出一个替换字符，
    也不让一把已经量完的尺子在收尾打印时崩掉。
    """
    for _name in ("stdout", "stderr"):
        _stream = getattr(sys, _name, None)
        _reconfigure = getattr(_stream, "reconfigure", None)
        if _reconfigure is None:
            continue
        try:
            _reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            # 流被换掉了（测试捕获、已关闭的重定向）—— 不硬来，让它按原样打印。
            pass


_utf8_streams()

#: 默认下限。单条断言也比「一条都没有」强，但各脚本应显式声明自己的下限。
DEFAULT_MIN_CHECKS = 1

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_SELF_CHECK_FAILED = 2
EXIT_NOT_MEASURED = 3
EXIT_NO_ENV = 4
EXIT_FLOOR_STALE = 5

#: 打开严格档的环境变量。横向验收会设它。
#: 严格档下「实测 > 下限」判失败（退出码 5）—— 含义是**闸门比记录时松了**。
STRICT_FLOOR_ENV = "AF_UI_STRICT_FLOOR"

VERDICT_PASS = "通过"
VERDICT_FAIL = "失败"
VERDICT_NOT_MEASURED = "没量"
VERDICT_FLOOR_STALE = "下限陈旧"
#: **无环境**（第 66 轮）。`EXIT_NO_ENV = 4` 早就定义了，却**从来没有被返回过** ——
#: 尺子没法声明「这次没环境」。后果实测：没起服务时 `check_list_contract.py`
#: 把每个接口都记成「请求失败」→ 判定「失败」→ 退出码 1。
#: 于是「没起服务」与「真的读不到 OpenAPI」在退出码上**完全同形**，
#: 而修法完全相反（前者去起服务，后者去修接口）。
VERDICT_NO_ENV = "无环境"

#: 判定档 → 退出码。**唯一的映射表**：``finish()`` 与自检都读它，
#: 免得「判定说通过、退出码却是 1」这种两处各写一遍迟早分叉的写法。
EXIT_FOR_VERDICT = {
    VERDICT_PASS: EXIT_OK,
    VERDICT_FAIL: EXIT_FAIL,
    VERDICT_NOT_MEASURED: EXIT_NOT_MEASURED,
    VERDICT_FLOOR_STALE: EXIT_FLOOR_STALE,
    VERDICT_NO_ENV: EXIT_NO_ENV,
}

#: 真值写法。只认这几个，其余（含空串）一律算关。
_TRUTHY = ("1", "true", "yes", "on")


def strict_floor_from_env() -> bool:
    """``AF_UI_STRICT_FLOOR`` 是否打开了严格档。

    **空串必须算关**：``export AF_UI_STRICT_FLOOR=`` 是很常见的手滑，
    不该因为「变量存在」就判失败。反过来，只认几个明确的真值写法，
    避免 ``AF_UI_STRICT_FLOOR=no`` 这种想当然的写法被当成打开。
    """
    return os.environ.get(STRICT_FLOOR_ENV, "").strip().lower() in _TRUTHY


class Ruler:
    """记断言、判收尾的一把尺子。

    ``min_checks`` 是**下限**，不是期望值：它要挡住的是「一条都没量」和
    「大片断言无声消失」，不是「数量变了」。所以取实测值即可，
    不必留余量——留了余量，就等于留了一个可以静默少量的口子。

    ``strict``（默认取 ``AF_UI_STRICT_FLOOR``）打开后，**正漂移也算失败**：
    下限是「记录下来的实测值」，实测比它高就说明这条记录已经过期。
    """

    def __init__(
        self,
        name: str,
        min_checks: int = DEFAULT_MIN_CHECKS,
        stream=None,
        strict: bool | None = None,
    ):
        self.name = name
        self.min_checks = int(min_checks)
        self.records: list[tuple[bool, str, str]] = []
        self._out = stream if stream is not None else sys.stdout
        self.strict = strict_floor_from_env() if strict is None else bool(strict)
        #: 无环境的理由（None = 有环境）。见 ``mark_no_env()``。
        self.no_env_reason: str | None = None

    # ---- 度量 ----

    @property
    def total(self) -> int:
        return len(self.records)

    @property
    def passed(self) -> int:
        return sum(1 for ok, _n, _d in self.records if ok)

    @property
    def failed(self) -> list[tuple[bool, str, str]]:
        return [r for r in self.records if not r[0]]

    def record(self, ok, name, detail="") -> bool:
        """**只记录，不打印。**

        给那些**自带报告格式**的尺子用（例如 ``check_list_contract.py``：
        它要按 ok / WARN / SKIP / FAIL 分组对齐着打，再逐条打印一遍断言就重了）。
        它们照样拿到非空性门、下限判据、严格档与统一的退出码，
        只是不用尺子的逐条回显。

        ``check()`` = ``record()`` + 回显 —— 两者共用同一份记录，
        所以「记录了多少条」在任何一把尺子上都是同一个数。
        """
        ok = bool(ok)
        self.records.append((ok, name, detail))
        return ok

    def check(self, ok, name, detail="") -> bool:
        ok = self.record(ok, name, detail)
        self._emit(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""))
        return ok

    def note(self, text: str = "") -> None:
        """只打印，不计入断言。用于分隔标题之类的说明性输出。"""
        self._emit(text)

    def mark_no_env(self, reason: str) -> None:
        """声明「这次没有可测的环境」，判定与退出码随之变成**无环境**。

        什么时候用：**没量成** —— **目标根本不在**（服务没起、连不上、
        浏览器起不来），或**前置数据没播种**（那样有一整类维度根本执行不到：
        第 48 轮实测，空库走查与种子化运行的汇总行**逐字相同**）。
        这时候把每条断言都记成失败是**错的**——它会让「环境缺失」与
        「被测对象有毛病」在退出码上同形，而两者的修法完全相反。

        与「没量」（``EXIT_NOT_MEASURED``）的区别：
        没量 = 量了但量得太少（下限没过）；无环境 = 压根没量成。
        """
        self.no_env_reason = reason

    # ---- 判定 ----

    def verdict(self) -> str:
        """判定档。

        优先级是**刻意的**：先看「这次有没有量成」（无环境 / 没量 / 下限陈旧），
        再看「被测对象有没有毛病」（失败）。理由：前三档说明这次测量的**刻度**
        不可信，拿一个不可信的刻度去宣布「通过/失败」本身就是错的。
        """
        if self.no_env_reason:
            return VERDICT_NO_ENV
        if self.total < self.min_checks:
            return VERDICT_NOT_MEASURED
        if self.strict and self.total > self.min_checks:
            return VERDICT_FLOOR_STALE
        return VERDICT_FAIL if self.failed else VERDICT_PASS

    def finish(self) -> int:
        self._emit("")
        # 差值是**事实**，任何时候都打出来 —— 非严格档下它是唯一的提示，
        # 严格档下它解释「为什么判了下限陈旧」。
        delta = self.total - self.min_checks
        self._emit(
            f"尺子 {self.name}：量了 {self.total} 条断言 · {self.passed} 通过 · "
            f"{len(self.failed)} 失败 · 下限 {self.min_checks} · 与下限相差 {delta:+d}"
        )
        verdict = self.verdict()
        if verdict == VERDICT_NO_ENV:
            self._emit(
                f"!! 无环境：{self.no_env_reason} —— 这次**没量成**，"
                "不要读成「被测对象有毛病」（退出码 4，与「失败」区分）"
            )
        elif verdict == VERDICT_NOT_MEASURED:
            self._emit(
                f"!! 尺子没量：只量到 {self.total} 条断言，低于下限 {self.min_checks} —— "
                "「全绿」不可采信"
            )
        elif verdict == VERDICT_FLOOR_STALE:
            self._emit(
                f"!! 下限陈旧：实测 {self.total} 条，比记录的下限 {self.min_checks} 多 "
                f"{delta} 条 —— 闸门比记录时松了，请把下限回填成实测值"
            )
        # 失败清单**永远**打出来：判定档可能是「下限陈旧」，但失败条目本身
        # 是一条独立的事实，不能因为判定档换了就吞掉。
        for _ok, name, detail in self.failed:
            self._emit(f"!! 失败：{name}" + (f"  — {detail}" if detail else ""))
        self._emit(f"尺子判定：{verdict}")
        return EXIT_FOR_VERDICT[verdict]

    def _emit(self, line: str) -> None:
        print(line, file=self._out, flush=True)


def min_checks_from_env(default: int) -> int:
    """允许用 ``AF_UI_MIN_CHECKS`` 临时覆盖下限（只在排查时用）。

    存在的理由：第一次迁移时还不知道各脚本的实测断言数，
    需要先跑一遍把数读出来，再回填到各脚本里。

    **注意它只能把下限调低，不能把「下限陈旧」这条判据关掉**：
    调低下限会让正漂移更大，严格档下反而更容易报陈旧 —— 这正是想要的，
    排查时想看真实数字就顺手关掉严格档（``unset AF_UI_STRICT_FLOOR``）。
    """
    raw = os.environ.get("AF_UI_MIN_CHECKS")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# --------------------------------------------------------------------------
# 浏览器栈（第 78 轮）
# --------------------------------------------------------------------------

#: 浏览器栈不可用时该给用户的**下一步动作**。
#: 措辞刻意写成「去装」而不是「失败了」—— 理由见 ``load_playwright``。
BROWSER_STACK_HINT = (
    "装浏览器栈：pip install playwright && python -m playwright install chromium"
)


def load_playwright():
    """**延迟**导入 playwright；不可用时返回 ``(None, 理由)``，绝不抛异常。

    ## 为什么要有一个共享入口（第 78 轮实测）

    20 把浏览器尺子原先都在**模块顶层**写
    ``from playwright.sync_api import sync_playwright``。浏览器栈没装时，
    ImportError 在**导入期**抛出 → 解释器给的退出码 **1** —— 与
    「尺子量到了真缺陷」**同形**，而两者的修法完全相反
    （去装浏览器 vs 去修布局）。

    ``EXIT_NO_ENV = 4`` 早就定义好了，却**从没在这些尺子上出现过**。

    ## 调用方约定

    拿到 ``(None, 理由)`` 就 ``ruler.mark_no_env(理由)`` + ``finish()``
    （退出码 4）。**不要**把它记成一条失败断言 —— 那正是把「没量成」
    说成「被测对象有毛病」，也就是本轮要修的缺陷本身。

    拿到 ``(sync_playwright, None)`` 才继续开浏览器。

    ## 为什么是「延迟」而不是「顶层 try/except」

    写 ``try: ... except ImportError: raise SystemExit(4)`` 也能挡住，
    但它把「退出码 4」散落在 20 个文件的 import 块里，且要求每个调用点
    自己复述一遍尺子名与下限。搬进函数体后，判定出口只有 ``mark_no_env``
    一处，理由文本也只有一个来源（``BROWSER_STACK_HINT``）。
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # 浏览器栈不可用 ≠ 被测对象有毛病
        return None, f"浏览器栈不可用（{exc}）—— {BROWSER_STACK_HINT}"
    return sync_playwright, None


class _ChromiumProxy:
    """把 ``p.chromium.launch(...)`` 包一层：**起不来就是无环境**。

    只拦 ``launch`` 一个动作。``executable_path`` / ``args`` 等参数**原样转发**，
    所以各尺子那行 launch 一个字符都不用改（第 79 轮的 20 把尺子正是这么接的）。

    刻意**不做**成「返回一个假的 browser 让流程继续跑」：一旦浏览器起不来，
    后面每一条断言都不可能成立，继续跑只会产出一屏假失败 ——
    那正是本轮要消灭的「同形」。
    """

    def __init__(self, chromium, ruler, hint):
        self._chromium = chromium
        self._ruler = ruler
        self._hint = hint

    def launch(self, *args, **kwargs):
        try:
            return self._chromium.launch(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 —— 起不来一律算无环境，不挑异常类型
            reason = f"浏览器起不来（{exc!r}）—— {self._hint or BROWSER_STACK_HINT}"
            self._ruler.mark_no_env(reason)
            # 走 finish() 的唯一出口：判定档 + 退出码只有它一处说了算
            sys.exit(self._ruler.finish())

    def __getattr__(self, item):
        return getattr(self._chromium, item)


class _PlaywrightProxy:
    """``with browser_stack(ruler) as p`` 里 ``p`` 的真身。

    只有 ``chromium`` 被换成 ``_ChromiumProxy``；其余属性（``firefox``、
    ``devices`` 等）一律原样转发，尺子该怎么用还怎么用。
    """

    def __init__(self, pw, ruler, hint):
        self._pw = pw
        self._ruler = ruler
        self._hint = hint

    @property
    def chromium(self):
        return _ChromiumProxy(self._pw.chromium, self._ruler, self._hint)

    def __getattr__(self, item):
        return getattr(self._pw, item)


@contextmanager
def browser_stack(ruler, hint: str | None = None):
    """打开浏览器栈；**起不来就是无环境**（退出码 4），绝不是「失败」（第 79 轮）。

    用法（与 ``with sync_playwright() as p`` 逐字对应，只换这一行）：:

        with browser_stack(_RULER) as p:
            browser = p.chromium.launch(executable_path=CHROME, args=[...])
            ...   # 正文一行不包

    ## 兜哪两处

    1. ``import playwright`` 失败 → 理由来自 ``load_playwright()``（第 78 轮）；
    2. ``sync_playwright().start()`` 或 ``p.chromium.launch(...)`` 抛异常
       → 理由里带上异常原文与「下一步动作」（``BROWSER_STACK_HINT``）。

    两处都 ``mark_no_env()`` + ``sys.exit(finish())``，即退出码 **4**。

    ## 为什么只包 start + launch，绝不包 with 正文

    这是本上下文管理器**唯一**容易写错的地方。若把正文（那些 ``check(...)``）
    一起包进 ``try``，一条**真的**失败断言会被 ``except`` 吞掉、改口说成
    「无环境（4）」—— 于是把第 78 轮修好的缺口换成了另一个同形缺口：
    「尺子量到了缺陷」反而被报成「没量成」。所以 ``try`` 只圈 start 与
    launch 两个动作，``finally`` 只负责 ``pw.stop()``。

    ``hint`` 用来给某一类尺子换一句更贴切的「下一步动作」；不传就用
    ``BROWSER_STACK_HINT``。
    """
    sync_playwright, reason = load_playwright()
    if reason:
        ruler.mark_no_env(reason)
        sys.exit(ruler.finish())

    try:
        pw = sync_playwright().start()
    except BaseException as exc:  # noqa: BLE001 —— 起不来一律算无环境
        ruler.mark_no_env(f"浏览器栈起不来（{exc!r}）—— {hint or BROWSER_STACK_HINT}")
        sys.exit(ruler.finish())

    try:
        yield _PlaywrightProxy(pw, ruler, hint)
    finally:
        try:
            pw.stop()
        except Exception:  # noqa: BLE001 —— 收尾失败不该盖过正文的结论
            pass


# --------------------------------------------------------------------------
# 页面清单（第 85 轮）
# --------------------------------------------------------------------------

#: 「这个站有多少页 / 多少分组」的**唯一来源**：页面自己的 `NAV`。
#:
#: 为什么要有这个出口（第 85 轮实测）：尺子里原先各写一份数字，实测已漂到
#: **33 页 / 7 组**，而 `NAV` 里是 **41 页 / 10 组** —— 于是 `verify_ui_narrow.py`
#: 拿**旧事实**量新代码，7 条判据全部报「失败」（宽屏 33 个标签→可见 41、
#: 7 个分组名→10、导航项 33→41、逐页量 33→41…），退出码 1
#: 说的是「被测对象有毛病」，而真相是**事实变了**。
#: 判据与第 83/84 轮同一条：**一个语义只许有一个来源**。
#:
#: 取值口径分两种，别混：
#:   * `pages` / `groups` —— `NAV` 里登记的**全部**条目（`.page` section 按它建）；
#:   * `visiblePages` / `visibleGroups` —— 过角色可见性（`afVisibleNav()`）之后的
#:     条目数（`.nav-item` 按它渲染）。
#: 前者用于「DOM 里还有几页」，后者用于「侧栏上还有几个入口」。
#:
#: ⚠️ **`NAV` 是「分组」的数组，不是「页面」的数组** —— 页数是各组 `items`
#: 的**总和**。第 85 轮实测踩过：把 `NAV.length` 当页数写进判据，得到的是
#: **分组数 10**，于是地板判据报「41 个页面 — 实测 10」。
#: （判据同第 83 轮：**同名不同义**是漂移的温床。）
#:
#: 调用方约定：这是一段 **JS 表达式**，交给 ``page.evaluate(NAV_COUNT_JS)``；
#: 返回值形如 ``{"pages": 41, "groups": 10, "visiblePages": 41, "visibleGroups": 10}``。
#: 尺子仍要另写**字面量地板**（如 ``== 41``）挡「清单被静默删减」——
#: 渲染与清单一起缩时两边的 ``==`` 比对照样成立（判据同 `verify_ui_walk` 的
#: ``MIN_PAGES``）。
NAV_COUNT_JS = """() => {
    const vis = (typeof afVisibleNav === 'function') ? afVisibleNav() : NAV;
    return {
        pages: NAV.reduce((n, g) => n + g.items.length, 0),
        groups: NAV.filter(g => g.items.length).length,
        visiblePages: vis.reduce((n, g) => n + g.items.length, 0),
        visibleGroups: vis.length,
    };
}"""


# --------------------------------------------------------------------------
# 服务（第 80 轮）
# --------------------------------------------------------------------------

#: 「服务没起」时该给用户的**下一步动作**（第 80 轮）。
#: 与 `BROWSER_STACK_HINT` 同一形态：措辞写成「去做什么」而不是「失败了」。
SERVICE_HINT = "先起服务：python -m app.main（或用 scripts/verify_ui_all.sh 一把跑完）"


def require_service(ruler, base: str, hint: str | None = None, attempts: int = 12) -> None:
    """探一次 ``base`` 的 ``/health``；**连不上就是无环境**（退出码 4，第 80 轮）。

    ## 为什么要有共享入口（第 80 轮实测）

    尺子开浏览器之前先得连服务，而这一段是**各家自己抄的**，抄出两种错法：

    * 6 把（``agents`` / ``content`` / ``models`` / ``ppt`` / ``tracing`` /
      ``workflow``）连不上时 ``print("服务未就绪…")`` + **``return 2``**。
      而 ``2`` 是 ``EXIT_SELF_CHECK_FAILED`` 的码，语义是「**尺子自检失败**，
      这次的数字不可采信」—— 张冠李戴：这是「没量成」，不是「尺子坏了」。
    * 3 把（``auth`` / ``iq`` / ``permissions``）**压根没有预检**，第一个请求
      就把 httpx 的 ``ConnectError`` 抛出去 → 解释器给的退出码 **1**，
      与「尺子真的量到了缺陷」同形。

    判据与第 66 / 78 / 79 三轮**同一条**：

        **「没量成」不许与「被测对象有毛病」同形。**

    ## 判据的边界：只认「探不通」，不认「答得不对」

    探到了 HTTP 响应（哪怕 500）就算**服务在** —— 目标**在**但病了，那是
    被测对象的毛病（该报 1），不是「没量成」。所以这里刻意**不**
    ``raise_for_status()``：把「/health 返回 500」也吞成「无环境」，
    等于把真缺陷藏进第三态里。

    ## 调用方约定

    探通即静默返回；探不通**不返回** —— ``mark_no_env()`` +
    ``sys.exit(ruler.finish())``，退出码 4。``attempts`` 沿用原先三把尺子
    （``walk`` / ``ppt`` / ``tracing``）的 12 次紧循环，``hint`` 用来给某把
    尺子换一句更贴切的「下一步动作」。
    """
    import httpx  # 函数内导入：本模块的自检要能在没有 httpx 的环境里也跑起来

    last: BaseException | None = None
    for _ in range(attempts):
        try:
            # trust_env=False：沙箱里 http_proxy 会劫持 127.0.0.1（第 8 轮的老账）。
            # **不 raise_for_status**（理由见 docstring 的「判据的边界」）。
            httpx.get(f"{base}/health", timeout=3, trust_env=False)
            return
        except Exception as exc:  # noqa: BLE001 —— 探不通一律算「没起」，不挑异常类型
            last = exc
    print(f"服务未就绪：{base}")
    ruler.mark_no_env(f"服务未就绪：连不上 {base}/health（{last!r}）—— {hint or SERVICE_HINT}")
    # 走 finish() 的唯一出口：判定档 + 退出码只有它一处说了算
    sys.exit(ruler.finish())


# --------------------------------------------------------------------------
# 子进程的依赖口径（第 81 轮）
# --------------------------------------------------------------------------

#: `.pylibs` 是**项目自带的本地依赖目录**，里面是 **cp313 二进制**
#: （`pydantic_core/_pydantic_core.cp313-*.pyd`），**只配套托管解释器**。
#: 定义在这里是为了让「谁都不能再自己拼一份」—— 第 77 轮已在
#: `check_guards_mutation.py` 的注释里写下这条规矩，但**只有那一家照做**；
#: 另外 4 处仍在无条件往子进程里掺（第 81 轮普查）。
PYLIBS = ROOT / ".pylibs"


def child_pythonpath() -> str:
    """给**子进程**用的 ``PYTHONPATH``：仓库根 + **调用方自己那份**依赖目录。

    ## 为什么要共享（第 81 轮取证）

    ``.pylibs`` 只配套托管解释器。一旦尺子跑在**别的解释器**上（本机替代口径的
    conda 3.12、或 CI 里那个 ``python``），谁把 ``.pylibs`` 掺进子进程，
    子进程就会在**导入期**崩掉：

        ModuleNotFoundError: No module named 'pydantic_core._pydantic_core'

    而崩掉之后，**尺子报的是 rc=1「真有毛病」** —— 与「被测对象坏了」同形。
    第 81 轮实测：`verify_db_sources.py` 的探针就是这么崩的，于是门 A 的
    最后一个红点其实**长在尺子自己的口径里**。

    ## 判据：不猜、也不自己造口径，**继承调用方那一份**

    ``.pylibs`` 该不该上场，只有**跑这一趟的人**知道（shell 入口里
    ``export PYTHONPATH=.../.pylibs``、CI 里则是已装的 site-packages）。
    这里据此照抄 ``os.environ["PYTHONPATH"]``，再补上仓库根（脚本要能
    ``import scripts.*``）；去重保序，重复拼接不会把路径堆成一长串。

    这也是本项目那条老规矩的又一次应用：**一种语义只许有一个来源**。
    """
    parts = [str(ROOT), *[p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]]
    return os.pathsep.join(dict.fromkeys(parts))


# --------------------------------------------------------------------------
# 验证码（第 144 轮）
# --------------------------------------------------------------------------

#: 验证码记录的共享目录。服务端与尺子**读同一个**环境变量
#: （``app/core/captcha.py::captcha_dir`` 的同一口径），不然尺子解不出图上的字。
CAPTCHA_DIR_ENV = "AF_CAPTCHA_DIR"


class CaptchaSolveError(RuntimeError):
    """尺子解不开验证码（页面没取到图 / 共享目录不对）。

    **这是「没量成」，不是「被测对象有毛病」**：调用方应 ``mark_no_env``
    而不是记一条失败断言 —— 与第 66/78/79/80 轮同一条判据。
    """


def captcha_dir() -> Path:
    """验证码记录目录；未设 ``AF_CAPTCHA_DIR`` 时与服务端默认一致。"""
    raw = os.environ.get(CAPTCHA_DIR_ENV)
    return Path(raw) if raw else ROOT / "data" / "captcha"


def captcha_code_for(captcha_id: str) -> str:
    """从共享目录取某张验证码的答案（HTTP 侧与浏览器侧共用这一份）。"""
    path = captcha_dir() / f"{captcha_id}.json"
    try:
        return str(json.loads(path.read_text(encoding="utf-8"))["code"])
    except (OSError, ValueError, KeyError) as exc:
        raise CaptchaSolveError(
            f"读不到验证码记录 {path}（{exc!r}）—— 检查尺子侧的 {CAPTCHA_DIR_ENV} "
            "是否与服务端指向同一个目录"
        ) from exc


def solve_captcha(
    page,
    input_selector: str = "#afGateCaptcha",
    id_expr: str = "afCaptchaId",
    timeout_ms: int = 8000,
) -> str:
    """在真浏览器里把验证码**填对**，返回填入的字符。

    做法：等页面拿到 ``captcha_id`` → 从共享目录读这张图的答案 → 填进输入框。
    这条路径与真人走的是同一条（取图、看字、填字），所以它同时验了
    「图片真的下发了」「id 与记录对得上」「提交时带的是这一张」。

    Raises:
        CaptchaSolveError: 页面没取到图，或共享目录里没有对应记录。
    """
    try:
        page.wait_for_function(
            f"() => typeof {id_expr} !== 'undefined' && {id_expr} !== ''",
            timeout=timeout_ms,
        )
    except Exception as exc:  # noqa: BLE001 —— 超时/被导航打断都算「没解成」
        raise CaptchaSolveError(f"登录页没有取到验证码（{exc!r}）") from exc
    captcha_id = page.evaluate(f"() => {id_expr}")
    code = captcha_code_for(captcha_id)
    page.fill(input_selector, code)
    return code


def nav_click(page, page_id: str, timeout: int = 15000) -> None:
    """点侧栏里的某一页；所在板块收着就先展开（第 145 轮起宽屏也是手风琴）。

    直接 ``page.click('.nav-item[...]')`` 在板块收起时会一直等到超时——
    Playwright 把「元素不可见」当成点击失败，而页面本身是好的。
    这里先点板块头（只展开，不切页），再点条目。
    """
    page.evaluate(
        """(id) => {
            const el = document.querySelector(`.nav-item[data-id="${id}"]`);
            if (!el) return;
            const g = el.closest('.nav-group');
            if (g && g.classList.contains('collapsed')) g.querySelector('.gt').click();
        }""",
        page_id,
    )
    page.click(f'.nav-item[data-id="{page_id}"]', timeout=timeout)


def login_body(client, username: str, password: str) -> dict:
    """拼一个**能通过验证码**的登录请求体（服务端开着验证码就顺手解一张）。

    为什么先问状态、再取码，而不是「先发一次不带码的登录、被拒了再补」：
    登录失败计入防爆破配额（同一 IP 60 秒 5 次），多打一次空登录等于让
    尺子自己把账号锁掉 —— 那是把尺子的取巧变成被测对象的故障。
    """
    body = {"username": username, "password": password}
    try:
        status = (client.get("/api/auth/status").json() or {}).get("data") or {}
    except Exception:  # noqa: BLE001 —— 状态取不到就按「不要验证码」试，失败会如实冒出来
        return body
    if not status.get("captcha_enabled"):
        return body
    data = (client.get("/api/auth/captcha").json() or {}).get("data") or {}
    captcha_id = data.get("captcha_id") or ""
    if not captcha_id:
        raise CaptchaSolveError("状态说验证码已启用，但 /api/auth/captcha 没有返回 captcha_id")
    body["captcha_id"] = captcha_id
    body["captcha_code"] = captcha_code_for(captcha_id)
    return body


# --------------------------------------------------------------------------
# 尺子自检
# --------------------------------------------------------------------------

#: 合成场景：(场景名, 要量的断言, 下限, 期望判定, 是否严格档)
#:
#: 严格档的四个边界**必须逐个出现**，否则「严格档写错了」不会被自检抓到：
#: 恰等（应通过）／高一条（应判陈旧）／低一条（应判没量）／
#: 陈旧且带失败（应判陈旧，而不是失败）。
SELF_CHECK_CASES = [
    ("一条都没量", [], 1, VERDICT_NOT_MEASURED, False),
    ("量够且全过", [True, True, True], 3, VERDICT_PASS, False),
    ("量够但有失败", [True, False], 2, VERDICT_FAIL, False),
    ("下限高于实测量", [True, True], 5, VERDICT_NOT_MEASURED, False),
    ("下限恰等于实测量（边界）", [True, True], 2, VERDICT_PASS, False),
    ("下限为 0 时全过", [True], 0, VERDICT_PASS, False),
    ("非严格档·实测高于下限（旧行为不变）", [True, True, True], 2, VERDICT_PASS, False),
    ("严格档·实测恰等于下限（边界）", [True, True], 2, VERDICT_PASS, True),
    ("严格档·实测高于下限一条", [True, True, True], 2, VERDICT_FLOOR_STALE, True),
    ("严格档·实测低于下限一条", [True], 2, VERDICT_NOT_MEASURED, True),
    ("严格档·下限陈旧且带失败（陈旧优先）", [True, False, True], 2, VERDICT_FLOOR_STALE, True),
]


def self_check() -> tuple[bool, list[str]]:
    """证明这把尺子有牙。返回 ``(是否通过, 问题列表)``。

    四侧都要成立：

    * **敏感性** —— 注入一个失败断言，判定必须变成「失败」；
    * **非空性** —— 一条断言都不量时，判定必须是「没量」而不是「通过」；
    * **特异性** —— 量够且全过时必须真的报「通过」，不能一律报错；
    * **陈旧性** —— 严格档下「实测高于下限」必须报「下限陈旧」，
      而**恰等**与**非严格档**都不能误报。
    """
    problems: list[str] = []

    for label, results, floor, expected, strict in SELF_CHECK_CASES:
        sink = io.StringIO()
        ruler = Ruler("自检", min_checks=floor, stream=sink, strict=strict)
        for i, ok in enumerate(results):
            ruler.check(ok, f"合成断言 {i}")
        got = ruler.verdict()
        if got != expected:
            problems.append(f"{label}：期望判定「{expected}」，实得「{got}」")
        rc = ruler.finish()
        if rc != EXIT_FOR_VERDICT[expected]:
            problems.append(
                f"{label}：期望退出码 {EXIT_FOR_VERDICT[expected]}，实得 {rc}"
            )
        # 可 grep 的汇总行必须出现，否则横向 runner 抓不到数字
        text = sink.getvalue()
        if "量了" not in text or "尺子判定：" not in text:
            problems.append(f"{label}：汇总行不可 grep（缺「量了」或「尺子判定：」）")
        # 差值是事实，任何一档都必须打出来
        if "与下限相差" not in text:
            problems.append(f"{label}：汇总行没有打出「与下限相差」")

    # 覆盖每一档判定 —— 有一档没被场景覆盖，就等于那一档没被验过
    covered = {expected for _l, _r, _f, expected, _s in SELF_CHECK_CASES}
    for level in (VERDICT_PASS, VERDICT_FAIL, VERDICT_NOT_MEASURED, VERDICT_FLOOR_STALE):
        if level not in covered:
            problems.append(f"自检场景没有覆盖判定档「{level}」")

    # 严格档必须被两种取值都覆盖到 —— 只覆盖一边，另一边写错了也看不出来
    for flag, name in ((False, "非严格档"), (True, "严格档")):
        if not any(s is flag for _l, _r, _f, _e, s in SELF_CHECK_CASES):
            problems.append(f"自检场景没有覆盖「{name}」")

    # 「下限陈旧」这一档的判据是**实测 > 下限**，不是**实测 ≥ 下限** ——
    # 把 > 写成 >= 时，恰等会误报，所以拿恰等的场景单独再验一次。
    eq_sink = io.StringIO()
    eq = Ruler("自检-恰等", min_checks=2, stream=eq_sink, strict=True)
    eq.check(True, "a")
    eq.check(True, "b")
    if eq.verdict() != VERDICT_PASS or eq.finish() != EXIT_OK:
        problems.append("严格档把「实测恰等于下限」误判了（判据应严格大于，不能是大于等于）")

    # 非空性门必须与「通过」互斥：量 0 条时绝不能给出 EXIT_OK（两种档都不能）
    for flag in (False, True):
        sink = io.StringIO()
        empty = Ruler("自检-空", min_checks=1, stream=sink, strict=flag)
        if empty.finish() == EXIT_OK:
            problems.append(f"非空性门失效（strict={flag}）：一条断言都没量，却给出了退出码 0")

    return (not problems), problems


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--self-check" not in argv:
        print("用法：python scripts/_ui_ruler.py --self-check")
        return EXIT_SELF_CHECK_FAILED
    ok, problems = self_check()
    if ok:
        print(
            f"尺子自检 通过（{len(SELF_CHECK_CASES)} 个场景，"
            f"{len({e for _l, _r, _f, e, _s in SELF_CHECK_CASES})} 档判定、"
            f"严格档两个取值都覆盖）"
        )
        return EXIT_OK
    print("尺子自检 失败")
    for p in problems:
        print(f"  - {p}")
    return EXIT_SELF_CHECK_FAILED


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "_ui_ruler.py", "summary": "共享尺子：自检（敏感性 / 特异性 / 非空性）", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
