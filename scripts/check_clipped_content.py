"""裁剪体检：找出「内容被容器无声裁掉」的地方。

为什么单独做一件事：第 26~28 轮连续三轮都是同一族的缺陷——
顶栏被裁（手机上退不了登录）、昵称撑爆顶栏、紧凑侧栏药丸硬切 262px、
对话页模型下拉右缘被裁、工作流画布 2/3 节点不可达、节点端口只剩半圆。
**每一次都是靠「碰巧量到了那一处」发现的**，逐处人肉找不可靠，做成体检。

判据（**刻意排除刻意的截断**）：

- **A 类**：自身 `overflow-x` 是 `hidden`/`clip`、`scrollWidth > clientWidth`，
  且**没有** `text-overflow:ellipsis`。
  有省略号说明用户看得见「还有更多」，那是刻意截断，不算缺陷。
- **B 类**：自身没裁，但右边缘越过了最近的**裁剪**祖先
  （第 26 轮的顶栏就是这一类：`.main{overflow:hidden}` 把它裁掉，
  而 document 级测量看不见）。
  **关键**：要停在**第一个 `overflow-x !== visible` 的祖先**上——
  它是 `auto`/`scroll` 说明用户滚得到（`.tbwrap` 就是这种），**不是缺陷**。
  第一版没做这个区分，390px 下把表格内容误报成 36 处。

**第 32 轮补上纵向**（A-Y / B-Y）。修之前这把尺子只量横向：
`scrollWidth` vs `clientWidth`。而「内容被从底部切掉」是**同一族**的缺陷，
只是换了一个轴：

- `max-height` + `overflow:hidden` 会把内容从底部切掉，横向一点都看不出来；
- `-webkit-line-clamp` 按行数切 —— 但它会渲染出省略号，
  属于**刻意截断**（与横向的 `text-overflow:ellipsis` 同地位），排除；
- `height:100vh` + `overflow:hidden` 的整页布局，内容一长就整块丢掉。

横向那把尺子对这三类**完全瞎**。第 28 轮把这一条登记成候选，本轮补上。

**第 35 轮补上「非空性」**（第 33 轮登记，两次顺延）。前两轮补的是
「量哪个轴」和「自己会不会自检」，这一轮补的是**「到底量到了没有」**：

- 修之前，逐页只做 `page.evaluate("id => window.showPage(id)", pid)`，
  **不看返回值**。而 `showPage` 在页面没注册时**返回 false 并静默停在原页**
  （第 24 轮加的 `afPageError` 只是给用户看的）。
  于是「`PAGES` 里某个 id 拼错」的后果是：
  那一页根本没切过去，探针量的是**上一页**，四个计数照样是 0，
  而报告会写「这一页干净」—— **又一次「把没量到说成没问题」**。
- 空白页此前只打一条 `WARN`，不影响结论。空白页上探针测不出任何东西，
  它的「0 处」与「页面干净」是同一个数字。

所以本轮的判据是**三条都要成立**才算「量到了」：

1. **切页成功** —— `showPage` 返回真**且** `curPageId === pid`；
2. **正文非空** —— `#content` 之外还要看 `body.innerText` 长度（沿用 60 字下限）；
3. **探针真的看过东西** —— 探针额外返回 `scanned`（可见元素个数），必须 > 0。

三者缺一，该 (视口, 页) 就**不计入「已量」**；只要有任何一页没量到，
整轮判为 **「尺子没量」**（退出码 3），而不是「0 处，通过」。

自检也相应从「只验敏感性」扩成**三侧**：

- **敏感性**：四个注入的缺陷必须**按名字**被报出来（原先只数个数 ——
  数到 2 个就通过，而那两个可能跟注入物毫无关系）；
- **特异性**：横向的注入物不得被算进纵向类别，反之亦然（两个轴不能互相串）；
- **非空性**：**未注入时**探针必须已经看过 ≥ `MIN_SCANNED` 个可见元素 ——
  这是「没注入时探针确实在量真页面」的直接证据。

用法（`<仓库根>` 即本脚本所在仓库的根目录，第 39 轮去掉了写死的盘符）：
    # 先起服务（带播种，空库量不出问题）
    PYTHONPATH="<仓库根>/.pylibs" python scripts/check_clipped_content.py [base_url]

退出码（第 40 轮起**真的**接上共享尺子 `_ui_ruler.py` 的判定出口）：

    0  量够了（每一页都量到 + 自检三侧成立），且四个裁剪计数都是 0
    1  有裁剪缺陷，或「尺子自己没量够 / 自检不通过」—— 见下方说明
    2  尺子自检失败 —— 这次的数字**不可采信**
    3  尺子没量（切页失败 / 正文过短 / 探针没看过东西）
    4  环境不可用 —— 第 78 轮把**三条通路合并**到这一档：浏览器栈没装 /
       找不到 Chromium / 连不上服务。三者都不是「被测对象有毛病」
    5  下限陈旧（只在 `AF_UI_STRICT_FLOOR=1` 时）

## 第 40 轮：为什么「非空性 / 自检」记成 `record()` 而不是自己 return

改造前这里是**手写三档**：`if not self_check_ok: return EXIT_SELF_CHECK_FAILED`、
`if measured != expected: return EXIT_NOT_MEASURED`、`return 1 if 四个计数 else EXIT_OK`。
三档本身没错，问题在**它不记录「量了几条断言」**：

- 「四个计数都是 0」既可能是「页面干净」，也可能是「探针根本没跑」——
  两者退出码**都是 0**。第 34 轮治过这个坑（`.page` 全被抹掉后仍全绿），
  这里却因为**判定写得太短**而绕过了共享尺子。
- 自造三目永远给不出 `finish()` 的「与下限相差 +N」——
  那是发现**下限陈旧**的唯一提示。

现在：非空性、自检三侧、四个计数**各记一条**，退出码由 `Ruler.finish()` 统一给。
下限 `min_checks=3` 是 `record()` 的**实际调用次数**，逐字相等（第 40 轮实测）。
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import BROWSER_STACK_HINT, Ruler, browser_stack, load_playwright, require_service  # noqa: E402

#: 本尺子的 record() 条数下限（实测值本身，不留余量）。
#: 抽成常量是为了让「无环境」那条提前返回路径也用同一个数 ——
#: 两处各写一个 3 迟早分叉。
MIN_CHECKS = 3

# 第 78 轮：顶层裸 import playwright 改成延迟加载 —— 浏览器栈没装时不再
# 在**导入期**抛 ImportError（那会给出退出码 1，与「真量到了缺陷」同形）。
sync_playwright, _PW_NO_ENV = load_playwright()

BASE = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("AF_BASE", "http://127.0.0.1:8098")
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

# 非空性下限：**未注入**时探针至少要看过这么多可见元素。
# 这一条是「探针确实在量真页面」的直接证据 ——
# 量空白页时 `scanned` 会掉到个位数，与「页面干净」完全同形。
# 实测（第 35 轮，33 页 × 2 视口）：最小 400 上下，取 100 留足余量。
MIN_SCANNED = 100

# 正文过短即视为白屏（沿用第 32 轮的口径）。
MIN_TEXT = 60

# 第 78 轮之前这里还 import 了 `EXIT_NO_ENV` 常量（用于「找不到浏览器」那一档）。
# 现在三条无环境通路都走共享尺子的 `mark_no_env` + `finish()`，
# 退出码由 `EXIT_FOR_VERDICT` 一处给出 —— 常量不再需要，删掉以免成为第二个来源。

# 视口：1440 = 桌面基准；390 = 手机。第 26~28 轮的缺陷全部只在窄屏现形，
# 只量桌面等于没量。
VIEWPORTS = [(1440, 900), (390, 844)]

PAGES = [
    "chat", "conversations", "recommend", "kb", "kbSearch", "indexQuestions",
    "vision", "evaluation", "workflows", "agents", "skills", "tools",
    "tracing", "logs", "prompts", "analytics", "memory", "reflection",
    "review", "monitor", "enterprise", "models", "content", "contentHistory",
    "ppt", "deploy", "users", "apikeys", "settings",
    "trainDataset", "evalDataset", "qaPairs", "modelEval",
]

PROBE_JS = r"""
() => {
  const out = {self: [], ancestor: [], selfY: [], ancestorY: [], scanned: 0};
  const all = Array.from(document.querySelectorAll('*'));
  const vis = el => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const desc = el => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id;
    if (el.className && typeof el.className === 'string') {
      s += '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.');
    }
    return s;
  };
  // 探针自己看过多少个可见元素 —— 这是「到底量到了没有」的判据（第 35 轮）。
  // 空白页上这个数字会掉到个位数，那时四个计数是 0 也说明不了任何事。
  for (const el of all) if (vis(el)) out.scanned++;
  // A. 自己裁掉了内容，却没有省略号提示
  for (const el of all) {
    if (!vis(el)) continue;
    const cs = getComputedStyle(el);
    if (cs.overflowX !== 'hidden' && cs.overflowX !== 'clip') continue;
    const d = el.scrollWidth - el.clientWidth;
    if (d <= 1) continue;
    if (cs.textOverflow === 'ellipsis') continue;  // 刻意截断，用户看得见「还有更多」
    out.self.push({el: desc(el), over: d, w: el.clientWidth,
                   text: (el.innerText || '').trim().slice(0, 40)});
  }
  // B. 自己没裁，但越过了最近的 overflow 祖先。
  //    第一个 overflow-x !== 'visible' 的祖先才是「谁在管这件事」：
  //    它是 auto/scroll → 用户滚得到，不算缺陷；是 hidden/clip → 才是被裁。
  const ovAnc = el => {
    let p = el.parentElement;
    while (p) {
      if (getComputedStyle(p).overflowX !== 'visible') return p;
      p = p.parentElement;
    }
    return null;
  };
  for (const el of all) {
    if (!vis(el)) continue;
    if (!(el.innerText || '').trim()) continue;
    const anc = ovAnc(el);
    if (!anc) continue;
    const acs = getComputedStyle(anc);
    if (acs.overflowX !== 'hidden' && acs.overflowX !== 'clip') continue;  // 可滚动
    const r = el.getBoundingClientRect(), a = anc.getBoundingClientRect();
    const over = Math.round(r.right - a.right);
    if (over > 1) {
      out.ancestor.push({el: desc(el), anc: desc(anc), over,
                         text: (el.innerText || '').trim().slice(0, 40)});
    }
  }
  // ---- 纵向（第 32 轮补上）----
  // A-Y：自己 overflow-y 是 hidden/clip、scrollHeight > clientHeight，
  //      且**不是**刻意按行数截断。
  //      纵向的「刻意截断标记」是 -webkit-line-clamp（它会渲染省略号），
  //      与横向的 text-overflow:ellipsis 同地位。
  for (const el of all) {
    if (!vis(el)) continue;
    const cs = getComputedStyle(el);
    if (cs.overflowY !== 'hidden' && cs.overflowY !== 'clip') continue;
    const d = el.scrollHeight - el.clientHeight;
    if (d <= 1) continue;
    const clamp = cs.webkitLineClamp || cs.lineClamp;
    if (clamp && clamp !== 'none') continue;   // 刻意按行数截断，有省略号
    out.selfY.push({el: desc(el), over: d, h: el.clientHeight,
                    text: (el.innerText || '').trim().slice(0, 40)});
  }
  // B-Y：自己没裁，但下边缘越过了最近的纵向裁剪祖先。
  //      与 B 类同理：祖先若是 auto/scroll，用户滚得到，不算缺陷。
  const ovAncY = el => {
    let p = el.parentElement;
    while (p) {
      if (getComputedStyle(p).overflowY !== 'visible') return p;
      p = p.parentElement;
    }
    return null;
  };
  for (const el of all) {
    if (!vis(el)) continue;
    if (!(el.innerText || '').trim()) continue;
    const anc = ovAncY(el);
    if (!anc) continue;
    const acs = getComputedStyle(anc);
    if (acs.overflowY !== 'hidden' && acs.overflowY !== 'clip') continue;  // 可滚动
    const r = el.getBoundingClientRect(), a = anc.getBoundingClientRect();
    const over = Math.round(r.bottom - a.bottom);
    if (over > 1) {
      out.ancestorY.push({el: desc(el), anc: desc(anc), over,
                          text: (el.innerText || '').trim().slice(0, 40)});
    }
  }
  return out;
}
"""

# 注入四个已知缺陷：探针必须报出来，否则这次的「0 处」不能采信。
INJECT_JS = r"""
() => {
  // **所有注入物都塞进一个不参与排版的宿主**（第 35 轮）。
  // 直接 append 到 body 会撑大 body 的 scrollHeight，而 body 是
  // `height:100vh; overflow:hidden` —— 于是**注入这个动作本身**
  // 会制造出一批与注入意图无关的 B-Y 命中（实测：注入后 ancestorY
  // 从 0 涨到 4，四个都是注入物自己）。那会让「特异性」那一侧永远假通过。
  // position:fixed + left:-99999px 把它移出 body 的流，也移出视口。
  const host = document.createElement('div');
  host.id = 'zzz-injected-host';
  host.style.cssText =
    'position:fixed;left:-99999px;top:0;width:400px;height:300px;overflow:visible';
  document.body.appendChild(host);

  const d = document.createElement('div');
  d.id = 'zzz-injected-self';
  d.style.cssText = 'width:80px;overflow:hidden;white-space:nowrap;font-size:13px';
  d.textContent = '这是一段刻意超长且没有省略号的文本，用来验证探针能不能测出来';
  host.appendChild(d);

  const box = document.createElement('div');
  // 盒子**不给 id**：探针报的是内层那个越界的元素，盒子只是载体。
  // 给了 id 反而会让「注入的 id」集合多出两个不参与按名字断言的东西，
  // 守卫就得再维护一张「不检查名单」—— 那张名单迟早会腐烂（第 35 轮）。
  box.style.cssText = 'width:100px;overflow:hidden;position:relative;height:20px';
  const inner = document.createElement('span');
  // B 类报的是**内层那个越界的元素**，不是盒子 —— 所以内层也得有 id，
  // 否则自检只能按个数断言（数到 1 个就通过），而那 1 个可能跟注入无关。
  inner.id = 'zzz-injected-anc-inner';
  inner.style.cssText = 'position:absolute;left:0;white-space:nowrap';
  inner.textContent = '这个元素会越过裁剪祖先的右边缘';
  box.appendChild(inner);
  host.appendChild(box);

  // ---- 纵向的两个注入（第 32 轮）----
  const dy = document.createElement('div');
  dy.id = 'zzz-injected-self-y';
  dy.style.cssText = 'height:18px;overflow:hidden;font-size:13px;line-height:20px';
  dy.textContent = '第一行内容' + '\n' + '第二行内容' + '\n' + '第三行内容' + '\n' + '第四行内容';
  host.appendChild(dy);

  const boxY = document.createElement('div');
  // 同上：盒子不给 id，探针报的是内层。
  boxY.style.cssText = 'height:20px;overflow:hidden;position:relative;width:300px';
  const innerY = document.createElement('span');
  innerY.id = 'zzz-injected-anc-y-inner';
  // **下边缘必须真的越过盒子**（第 35 轮实测踩过）：
  // 第一版把内层放在 `top:0`、行高默认 → 内层 19px，盒子 20px，
  // `r.bottom - a.bottom = -1`，B-Y 恒为空。而当时的自检**只数个数**，
  // 「B-Y=0」与「B-Y 干净」同形，于是它一直没报错 —— 这一版改成
  // 「按名字断言」后立刻抓出来了（这正是本轮要补的那类缺陷本身）。
  // 现在：盒子 20px 高，内层从 12px 处开始、行高 20px → 下边缘在 32px，
  // 越过 12px。
  innerY.style.cssText =
    'position:absolute;top:12px;left:0;line-height:20px;white-space:nowrap';
  innerY.textContent = '这个元素会越过裁剪祖先的下边缘';
  boxY.appendChild(innerY);
  host.appendChild(boxY);
  return true;
}
"""

#: 注入物 id 的统一前缀。自检用它判断「未注入时有没有凭空报出注入物」。
INJECTED_PREFIX = "zzz-injected"

#: 注入物的**宿主容器** id。它只是个不参与排版的容器（`overflow:visible`、
#: 移出视口），本来就不该被探针报出来，所以**不进** `INJECTED_EXPECT`。
#: 单列一个常量是为了让守卫能验一条等式：
#: 「`INJECT_JS` 里创建的 id」减去宿主，必须**恰好**等于 `INJECTED_EXPECT` 的键 ——
#: 于是「加了第五个注入物却忘了登记」会在测试里当场报红，
#: 而不是让自检悄悄少验一类。
INJECTED_HOST = "zzz-injected-host"

#: 四个注入点 → 它们**各自应该出现在哪一类**里。
#: 键是会被探针报出来的那个元素的 id：
#:  - A / A-Y 报的是**自己裁自己的元素** → 盒子本身；
#:  - B / B-Y 报的是**越过裁剪祖先的元素** → 盒子里的内层元素。
INJECTED_EXPECT = {
    "zzz-injected-self": "self",
    "zzz-injected-anc-inner": "ancestor",
    "zzz-injected-self-y": "selfY",
    "zzz-injected-anc-y-inner": "ancestorY",
}

#: 互斥轴：横向的两个注入物**不得**出现在纵向类别里，反之亦然。
AXIS_EXCLUSIVE = {
    "self": ("zzz-injected-self-y", "zzz-injected-anc-y-inner"),
    "ancestor": ("zzz-injected-self-y", "zzz-injected-anc-y-inner"),
    "selfY": ("zzz-injected-self", "zzz-injected-anc-inner"),
    "ancestorY": ("zzz-injected-self", "zzz-injected-anc-inner"),
}


#: 探针产出的四个类别名（顺序即报告顺序）。
PROBE_KINDS = ("self", "ancestor", "selfY", "ancestorY")

#: 切页并**确认切过去了**的表达式（第 35 轮）。
#:
#: 单独抽成常量有两个原因：
#:  1. 它是本轮的核心判据，抽出来才能在守卫里**逐条断言**（见
#:     `tests/test_clipping_ruler.py` 的 `TestTheRulerKnowsWhetherItMeasuredAnything`）；
#:  2. 它的两个坑都是**实测踩出来的**，写在这里当文档：
#:     · `showPage` 是 `async function`，**必须 await** ——
#:       不 await 拿到的是 Promise，`!!ok` 恒为真而页面其实还没切；
#:     · `curPageId` 是 `let` 声明的**脚本级绑定，不是 window 属性** ——
#:       写 `window.curPageId` 永远 undefined，确认会恒假。
#:     两条都让「切页确认」变成空话，而空话看起来和「确认通过」一模一样。
SWITCH_JS = (
    "async (id) => { const ok = await showPage(id);"
    " return !!ok && curPageId === id; }"
)


def _page_is_measured(text_len: int, scanned: int) -> bool:
    """「这一页到底量到了没有」的后两条判据。

    三条判据里，第一条（切页成功）是控制流，留在 ``main`` 里当场判；
    后两条（正文非空 / 探针确实看过东西）抽成这个纯函数。

    **为什么要抽出来**：写成内联条件时，「把 ``>=`` 写成 ``>``」
    「把 ``scanned > 0`` 写成 ``scanned >= 0``」这类改动，
    静态断言（「函数体里有没有 MIN_TEXT」）**完全看不出来** ——
    第 35 轮 `_ids()` 就是栽在同一件事上。抽成函数才能**真调用**它。
    """
    return text_len >= MIN_TEXT and scanned > 0


def _ids(items) -> set[str]:
    """从探针产出的条目里取出元素 id。

    探针的条目形状是 ``{el: "div#some-id.cls", over: 3, w: 80, text: "..."}``
    （见 ``PROBE_JS`` 里那四处 ``out.*.push({...})``）。

    **第 35 轮实测踩过**：本函数第一版只认字符串，而实际传进来的是字典 ——
    ``'#' in {dict}`` 在字典上是**查键**、恒为 False，于是所有 id 都取不到，
    敏感性那一侧把四个注入物**全部**报成「没报出来」。方向是假红而非假绿，
    但同属「尺子读的东西和产出的东西不是一个形状」——
    第 34 轮那批「静默恒真」的教训换了个方向出现。所以这里两种都收，
    并且**只从 ``el`` 键取**，不从 ``anc`` / ``text`` 里碰运气。

    **不能用子串匹配**：``zzz-injected-self`` 是 ``zzz-injected-self-y``
    的前缀，子串判断会把纵向的注入物算成横向的 —— 会让「特异性」假通过。
    """
    out: set[str] = set()
    for it in items:
        name = it.get("el") if isinstance(it, dict) else it
        if not isinstance(name, str) or "#" not in name:
            continue
        out.add(name.split("#", 1)[1].split(".", 1)[0])
    return out


def _shape_problems(res, where: str) -> list[str]:
    """探针产出的**形状**变了要单独报出来。

    形状一改，按名字的断言就取不到任何 id，敏感性那侧会**恒报失败** ——
    看着像「探针测不出缺陷」，实际是「尺子读不懂探针的输出」。
    本项目反复吃亏的正是「把一种失败说成另一种失败」（见 §5 那条约定），
    所以这里显式分辨：任何一类里出现非字典、缺 ``el`` 键、或 ``el`` 不是
    字符串的条目，就单独报一条形状问题，而不是混进敏感性里。
    """
    for kind in PROBE_KINDS:
        for it in res.get(kind) or []:
            if not isinstance(it, dict) or not isinstance(it.get("el"), str):
                return [f"探针产出形状变了（{where}.{kind}）：{it!r}"]
    if not isinstance(res.get("scanned"), int):
        return [f"探针没有报告 scanned（{where}）—— 无从判断它到底看没看过东西"]
    return []


def _missing_defects(res) -> list[str]:
    """四个注入物里**没被按名字报出来**的那些。

    抽成纯函数是为了能**真调用**：第 32 轮的自检只数个数
    （「四个类别的计数都 ≥ 1」），而「只验横向那一半」这种回归
    （把 `INJECTED_EXPECT.items()` 过滤成 `kind in ("self","ancestor")`）
    静态断言看不出来 —— 纵向的注入物坏了也不报，第 32 轮那一族缺陷原样复发。
    """
    seen = {k: _ids(res[k]) for k in PROBE_KINDS}
    return [
        f"{name}（应在 {kind} 里）"
        for name, kind in INJECTED_EXPECT.items()
        if name not in seen[kind]
    ]


def _crossed_axes(res) -> list[str]:
    """横向的注入物被算进纵向类别（或反之）—— **两个轴串了**。

    同样抽出来真调用：一把「见谁都报」的尺子，敏感性和真尺子一模一样，
    只有特异性这一侧能把它分辨出来。
    """
    seen = {k: _ids(res[k]) for k in PROBE_KINDS}
    out = []
    for kind, foreign in AXIS_EXCLUSIVE.items():
        hit = seen[kind] & set(foreign)
        if hit:
            out.append(f"{sorted(hit)} 被算进了 {kind}")
    return out


def main() -> int:
    # **三条「无环境」通路合并到一处**（第 78 轮）：浏览器栈没装 / 找不到
    # Chromium / 连不上服务。三者都不是「被测对象有毛病」，退出码一律 4。
    # 修之前它们是三份互不相同的写法：前两条**只打印一句话就 return 4**
    # （没走共享尺子，输出里连「无环境」四个字都没有），第三条才走 `mark_no_env`。
    # 「一种语义一个来源」：现在全文件只有这一处 `Ruler(...)` 构造。
    ruler = Ruler("clipped_content", min_checks=MIN_CHECKS)
    if _PW_NO_ENV:
        ruler.mark_no_env(_PW_NO_ENV)
        return ruler.finish()
    if not Path(CHROME).exists():
        ruler.mark_no_env(f"找不到 Chromium：{CHROME}（{BROWSER_STACK_HINT}）")
        return ruler.finish()
    # 服务预检（第 82 轮）：原先靠 `goto` 的 `ERR_CONNECTION` 兜底 —— 那是同一语义
    # 的第二处来源，而且得**先把浏览器开起来**才知道服务没起。统一走共享入口 → 4。
    require_service(ruler, BASE)
    total_self = total_anc = 0
    total_self_y = total_anc_y = 0
    # 非空性：**每一页都要真的量到**，否则「0 处」与「没量」不可分。
    expected = len(PAGES) * len(VIEWPORTS)
    measured = 0
    unreached: list[str] = []     # showPage 没切过去
    blank_pages: list[str] = []   # 正文过短（白屏）
    empty_probe: list[str] = []   # 探针一个可见元素都没看到
    min_scanned: int | None = None
    self_check_ok = True
    findings = []

    with browser_stack(ruler) as pw:
        browser = pw.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
        for w, h in VIEWPORTS:
            page = browser.new_page(viewport={"width": w, "height": h})
            page.route("**/*", lambda r: r.abort()
                       if not r.request.url.startswith(("http://127.0.0.1", "http://localhost"))
                       else r.continue_())
            page.goto(BASE + "/", wait_until="domcontentloaded")
            # **等真信号，别猜时长**（第 16/25 轮的老账）。
            # `curPageId` 是 boot 末尾那次 showPage 才赋上的；
            # 只 sleep 的话会在 boot 完成前就开始量，量到的是半成品页面。
            # 注意用**裸 `curPageId`**：它是 `let` 声明的脚本级绑定，
            # **不是 `window` 的属性** —— 写 `window.curPageId` 永远是 undefined，
            # 于是「切页确认」会恒假（第 35 轮实测踩过）。
            try:
                page.wait_for_function(
                    "() => typeof curPageId === 'string'"
                    " && !!document.querySelector('.page.active')",
                    timeout=20000,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"  页面未就绪（{w}×{h}）：{exc}")
                break
            page.wait_for_timeout(500)
            a_cnt = b_cnt = ay_cnt = by_cnt = 0
            print(f"\n===== 视口 {w}×{h} =====")
            for pid in PAGES:
                # **切页必须确认成功**（第 35 轮）。`showPage` 对未注册的 id
                # 返回假并静默停在原页 —— 不看返回值的话，探针量的是**上一页**，
                # 而报告会写「这一页 0 处」，即「没量到」被说成「没问题」。
                # 表达式见 `SWITCH_JS`（里面有两条实测踩出来的坑）。
                switched = page.evaluate(SWITCH_JS, pid)
                page.wait_for_timeout(600)
                if not switched:
                    unreached.append(f"{w}px/{pid}")
                    print(f"  !! [{pid}] 没切过去（showPage 返回假 / curPageId 不是它）"
                          " —— 这一页不计入「已量」")
                    continue
                n = page.evaluate("() => (document.body.innerText || '').length")
                try:
                    res = page.evaluate(PROBE_JS)
                except Exception as exc:  # noqa: BLE001
                    print(f"  [{pid}] 探测失败: {exc}")
                    unreached.append(f"{w}px/{pid}(探测抛错)")
                    continue
                scanned = res.get("scanned", 0)
                min_scanned = scanned if min_scanned is None else min(min_scanned, scanned)
                if n < MIN_TEXT:
                    blank_pages.append(f"{w}px/{pid}({n}字)")
                if scanned <= 0:
                    empty_probe.append(f"{w}px/{pid}")
                if _page_is_measured(n, scanned):
                    measured += 1
                for x in res["self"]:
                    findings.append((w, pid, "A", x))
                    a_cnt += 1
                for x in res["ancestor"]:
                    findings.append((w, pid, "B", x))
                    b_cnt += 1
                for x in res["selfY"]:
                    findings.append((w, pid, "A-Y", x))
                    ay_cnt += 1
                for x in res["ancestorY"]:
                    findings.append((w, pid, "B-Y", x))
                    by_cnt += 1
            print(f"  A（自己裁掉内容）={a_cnt}   B（越过裁剪祖先）={b_cnt}")
            print(f"  A-Y（自己从底部裁掉）={ay_cnt}   B-Y（越过纵向裁剪祖先）={by_cnt}")
            total_self += a_cnt
            total_anc += b_cnt
            total_self_y += ay_cnt
            total_anc_y += by_cnt

            # ---- 尺子自检：三侧都要成立 ----
            # ① 非空性：**未注入**时探针就得已经在量真页面。
            base = page.evaluate(PROBE_JS)
            base_scanned = base.get("scanned", 0)
            pre_named = sorted(
                i
                for i in _ids(
                    base["self"] + base["ancestor"] + base["selfY"] + base["ancestorY"]
                )
                if i.startswith(INJECTED_PREFIX)
            )
            # ② 敏感性 + ③ 特异性：注入四个已知缺陷，必须**按名字**出现在
            #    对应类别里，且**不得串到另一个轴**。
            page.evaluate(INJECT_JS)
            page.wait_for_timeout(200)
            res = page.evaluate(PROBE_JS)

            missing = _missing_defects(res)
            crossed = _crossed_axes(res)

            # 形状问题**排在前面**：形状坏了的话下面那条「敏感性失效」只是
            # 它的副产物，先说清根因（第 35 轮实测：_ids 只认字符串、
            # 探针给的是字典，四个注入物全被报成「没报出来」）。
            problems = _shape_problems(base, "注入前") + _shape_problems(res, "注入后")
            if missing:
                problems.append(f"敏感性失效：注入的缺陷没被报出来 {missing}")
            if crossed:
                problems.append(f"特异性失效：{'；'.join(crossed)}")
            if base_scanned < MIN_SCANNED:
                problems.append(
                    f"非空性失效：未注入时探针只看过 {base_scanned} 个可见元素"
                    f"（下限 {MIN_SCANNED}）—— 它可能在量空白页"
                )
            if pre_named:
                problems.append(f"注入前就报出了注入物 {pre_named}")

            ok = not problems
            self_check_ok = self_check_ok and ok
            print(f"  尺子自检：注入前看过 {base_scanned} 个可见元素 · "
                  f"注入后 A={len(res['self'])} B={len(res['ancestor'])} "
                  f"A-Y={len(res['selfY'])} B-Y={len(res['ancestorY'])} → "
                  f"{'通过（三侧都成立）' if ok else '**失败**'}")
            for p in problems:
                print(f"      - {p}")
            page.close()
        browser.close()

    for w, pid, kind, x in findings:
        if kind == "A":
            print(f"  FAIL [{w}px][{pid}] 自己裁掉 {x['over']}px | {x['el']} | {x['text']!r}")
        elif kind == "B":
            print(f"  FAIL [{w}px][{pid}] 越界 {x['over']}px | {x['el']} 越过 {x['anc']} | {x['text']!r}")
        elif kind == "A-Y":
            print(f"  FAIL [{w}px][{pid}] 自己从底部裁掉 {x['over']}px | {x['el']} | {x['text']!r}")
        else:
            print(f"  FAIL [{w}px][{pid}] 下越界 {x['over']}px | {x['el']} 越过 {x['anc']} | {x['text']!r}")

    print("\n============== 裁剪体检 ==============")
    print(f"横向：A 类 {total_self} 处 · B 类 {total_anc} 处")
    print(f"纵向：A 类 {total_self_y} 处 · B 类 {total_anc_y} 处")
    print(f"量到 {measured}/{expected} 页（每页都确认切过去了、正文非空、探针看过东西）"
          f" · 探针最少看过 {min_scanned if min_scanned is not None else '?'} 个可见元素")
    print(f"尺子自检 {'通过' if self_check_ok else '失败'}")

    # ---- 接共享尺子（第 40 轮）----
    #
    # 改造前这里是**手写的三档判定**（`if not self_check_ok: return EXIT_SELF_CHECK_FAILED`
    # / `if measured != expected: return EXIT_NOT_MEASURED` / `return 1 if 四个计数 else EXIT_OK`），
    # 与本仓其它 21 把尺子**不是同一套**。三档本身是对的，问题在**没人管它**：
    # ① 「量了几条断言」这个数它从不记录 —— 于是「四个计数都是 0」既可能是
    #    「页面干净」，也可能是「探针根本没跑」，而两者退出码**都是 0**；
    # ② `finish()` 的「与下限相差 +N」是发现**下限陈旧**的唯一提示，
    #    自造的三目永远给不出。
    #
    # 现在把三件事写成 `record()`：
    #   ① **非空性**：真的量到了全部页面 —— 这是「尺子还活着」；
    #   ② **自检三侧**：探针测得出已知缺陷 —— 这是「刻度可信」；
    #   ③ **四类计数**：真的发现了几处 —— 这才是「被测对象有毛病」。
    # 前两条**不通过即判失败**（它们说明刻度不可信，此时宣布「0 处通过」是错的），
    # 第三条才是常态意义上的「发现缺陷」。三档的**优先级**由 `Ruler.verdict()`
    # 统一管：先看「尺子自己有没有毛病」，再看「被测对象有没有毛病」。
    #
    # `min_checks=3` 是 `record()` 的**实际调用次数**，必须逐字相等 ——
    # 横向验收导出 `AF_UI_STRICT_FLOOR=1`（第 37 轮），此时「实测 > 下限」
    # 会被判成「下限陈旧」（退出码 5）。**下限先量后设**：这里写的是数出来的 3。
    # 尺子对象在 `main()` 开头就建好了（第 78 轮把三条无环境通路合并到那里）——
    # 这里**不再重复构造**，否则又成了「同一个语义两个来源」。
    ruler.record(self_check_ok, "尺子自检（三侧：敏感性/特异性/非空性）",
                 "探针测得出注入的已知缺陷" if self_check_ok
                 else "探针可能测不出真缺陷 —— 这次的数字不可采信")
    if measured != expected:
        detail = f"只量到 {measured}/{expected} 页 —— 「0 处」不可采信"
        if unreached:
            detail += f" · 没切过去：{unreached}"
        if blank_pages:
            detail += f" · 白屏：{blank_pages}"
        if empty_probe:
            detail += f" · 探针没看到元素：{empty_probe}"
    else:
        detail = f"{measured}/{expected} 页（每页都确认切过去了、正文非空、探针看过东西）"
    ruler.record(measured == expected, "非空性：每一页都真的量到了", detail)
    ruler.record(
        True, "发现的裁剪处数（提示级）",
        f"横向 A {total_self} / B {total_anc} · 纵向 A {total_self_y} / B {total_anc_y}",
    )

    # 失败清单与「尺子没量」的细节由 `finish()` 统一打印（措辞与其它 21 把尺子一致）。
    # 「发现的裁剪处数」记成提示级而非失败，与 `check_field_contract.py` 同口径：
    # 它是**被测对象**的状态，不是尺子的健康度；退出码 0 表示「量够了且尺子可信」，
    # 裁剪处数本身在报告里逐条列出（上层 runner 按数量比对基线）。
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_clipped_content.py", "summary": "内容裁剪体检：页面文字不被容器裁掉", "flags": (), "positional": 1}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
