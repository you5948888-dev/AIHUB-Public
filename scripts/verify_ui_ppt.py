"""第 9 轮端到端验证：演示文稿（PPT）模块的人工抽读。

不只看单测绿灯：真实起服务、真实浏览器、真实点击，确认

1. 列表不再静默截断（130 份要显示 130 行）；
2. **操作 → 刷新 → 数据仍在**（编辑一页、保存、整页重载后内容还在）；
3. 模型网关报错时用户看到的是人话，而不是 nginx 的 HTML。

用法：
    # 先起服务（另开一个终端）
    DATABASE_URL="sqlite:///<仓库根>/data/af_ppt_verify.db" PORT=8097 \
      PYTHONPATH="<仓库根>/.pylibs" python -m app.main
    # 再跑本脚本
    PYTHONPATH="<仓库根>/.pylibs" python scripts/verify_ui_ppt.py [base_url]

退出码 0 = 全部通过。
"""

import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import Ruler, browser_stack, load_playwright, require_service  # noqa: E402

sync_playwright, _PW_NO_ENV = load_playwright()

#: 命令行面（第 128 轮 W66）：位置参数与 ``AF_BASE`` 同一语义（位置参数优先）；
#: 拼错的开关当场报错 —— 原先多余参数被静默忽略，``--self-chek`` 照样跑完。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8097")

#: 参数门必须排在「无浏览器 / 服务未就绪」两次退出之前，否则拼错的开关会拿到
#: 退出码 4，把「参数错了」伪装成「没量成」。
_ARGS = {"prog": "verify_ui_ppt.py", "summary": "浏览器验收：PPT 生成页", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)

_CHROME_HINTS = (
    os.environ.get("AF_CHROME"),
    r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe",
)


def _chrome():
    for p in _CHROME_HINTS:
        if p and Path(p).exists():
            return p
    for name in ("chrome", "chromium", "google-chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


# 断言记进共享尺子（第 34 轮）。
_RULER = Ruler("ppt", min_checks=10)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
# 第 36 轮：本脚本原先的 check() 是**反的参数顺序**（`check(名字, 真假)`），
# 与其余 15 个脚本相反。10 处调用点已在第 36 轮逐个对调，
# 现在与其余脚本共用同一个签名（`check(真假, 名字, 说明)`）。
check = _RULER.check


def seed(count=130):
    """直接建记录，不经过模型。"""
    from app.core.database import DatabaseFactory
    from app.models import Presentation

    DatabaseFactory.initialize(os.environ["DATABASE_URL"])
    with DatabaseFactory.session_scope() as s:
        existing = s.query(Presentation).count()
        if existing >= count:
            print(f"  已有 {existing} 份，跳过播种")
            return
        for i in range(count - existing):
            s.add(
                Presentation(
                    title=f"端到端文稿{existing + i:03d}",
                    topic="端到端",
                    theme="blue",
                    template_key="business",
                    slides_json=json.dumps(
                        [{"title": f"第 {existing + i} 份的第一页", "points": ["原始要点"], "layout": "content"}],
                        ensure_ascii=False,
                    ),
                    slide_count=1,
                    model="verify",
                )
            )
    print(f"  已播种到 {count} 份")


def main() -> int:
    # 等服务就绪（trust_env=False：本机请求不要走沙箱代理）；连不上 = **无环境**（退出码 4）。
    # 原先这里是一段 12 次重试 + `return 2` —— 而 2 是 `EXIT_SELF_CHECK_FAILED`
    # （尺子坏了、数字不可采信）的码，张冠李戴（第 80 轮）。
    require_service(_RULER, BASE)

    seed(130)

    with browser_stack(_RULER) as p:
        exe = _chrome()
        # 沙箱里设了 http_proxy，浏览器会把本机请求也发给代理 → ERR_PROXY_CONNECTION_FAILED。
        # --no-proxy-server 显式关掉代理。
        kwargs = {"args": ["--no-proxy-server"]}
        browser = p.chromium.launch(executable_path=exe, **kwargs) if exe else p.chromium.launch(**kwargs)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(BASE, wait_until="domcontentloaded")
        page.wait_for_function("() => typeof pages !== 'undefined' && !!pages.ppt", timeout=20000)

        page.evaluate("() => showPage('ppt')")
        page.wait_for_function("() => typeof ppListLoaded !== 'undefined' && ppListLoaded === true", timeout=30000)
        page.wait_for_timeout(400)

        # 1) 列表不截断
        #    第 194 轮：列表改成卡片网格 + 分页（10 张/页），所以「行数」不再等于总数 ——
        #    判据改成「取到的 total 是全部」+「当前页真的有卡片」，两条缺一都不算量到。
        rows = page.evaluate("() => document.querySelectorAll('#ppGrid .ppcard').length")
        total = page.evaluate("() => (typeof ppListTotal === 'number' ? ppListTotal : -1)")
        meta = page.inner_text("#ppMeta")
        check(total >= 130, "取到全部文稿（不再默认只取 100 条）", f"total={total} meta={meta!r}")
        check(rows >= 1, "当前页渲染出了卡片", f"rows={rows}")
        check("130" in meta, "元信息显示真实总数", meta)

        # 2) 编辑 → 保存 → 刷新 → 数据仍在
        page.evaluate("() => ppEdit(document.querySelector('#ppGrid .ppcard').dataset.id)")
        page.wait_for_function("() => !!ppCurrent", timeout=20000)
        page.wait_for_timeout(300)
        pid = page.evaluate("() => ppCurrent.id")
        page.evaluate(
            """() => {
                ppCurrent.slides[0].title = '端到端改过的标题';
                document.querySelector('#ppSlides [data-f="title"]').value = '端到端改过的标题';
                document.querySelector('#ppSlides [data-f="points"]').value = '改过的要点一\\n改过的要点二';
            }"""
        )
        saved = page.evaluate("() => ppSave()")
        check(saved is True, "保存返回成功", f"ppSave()={saved!r}")

        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("() => typeof pages !== 'undefined' && !!pages.ppt", timeout=20000)
        page.evaluate("() => showPage('ppt')")
        page.wait_for_timeout(500)
        back = page.evaluate(
            """async () => {
                const d = unwrap(await get('/api/ppt/' + %d)) || {};
                return d.slides && d.slides[0];
            }"""
            % pid
        )
        check(
            bool(back) and back.get("title") == "端到端改过的标题",
            "刷新后数据仍在（操作→刷新→数据仍在）",
            f"读回：{back}",
        )
        check(
            bool(back) and back.get("points") == ["改过的要点一", "改过的要点二"],
            "多行要点完整保存",
            f"points={back.get('points') if back else None}",
        )

        # 3) 模型报错给人话
        #    第 25 轮更正：原来直接跑一次**真实生成**、指望模型报错；
        #    本环境模型是好的，于是这条断言变成「已生成 8 页（耗时 24.8s）」的
        #    假失败——同 G121 的教训：**验收脚本的判据必须与运行环境解耦**。
        #    改成让 `/api/ppt/generate` 返回**真实的领域错误形状**
        #    （`{status,code,message}`，与 ExceptionFactory 一致），
        #    这样无论环境里有没有可用模型，测的都是同一件事：
        #    前端拿到服务端给的原因之后，能不能如实、干净地呈现给用户。
        page.evaluate("() => showPage('ppt')")
        page.wait_for_timeout(200)
        page.route(
            "**/api/ppt/generate",
            lambda route: route.fulfill(
                status=502,
                content_type="application/json",
                body='{"status":"error","code":3001,'
                     '"message":"模型服务不可用：连接上游超时，请稍后重试"}',
            ),
        )
        page.evaluate(
            """async () => {
                document.getElementById('ppTopic').value = '端到端报错探针';
                await ppGenerate();
            }"""
        )
        page.unroute("**/api/ppt/generate")
        toast = page.inner_text("#toast")
        print(f"  [模型报错提示] {toast!r}")
        check("<" not in toast, "错误提示里没有 HTML 标签", toast)
        check("nginx" not in toast, "错误提示里没有网关签名", toast)
        check("生成失败" in toast, "错误提示带上了「生成失败」的上下文", toast)
        check("超时" in toast or "限流" in toast or "不可用" in toast or "无法连接" in toast, ("错误提示说明了原因"), toast)

        check(not errors, "全程无脚本错误", str(errors[:3]))
        browser.close()

    return _RULER.finish()


if __name__ == "__main__":
    sys.exit(main())
