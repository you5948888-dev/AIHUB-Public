"""静默失败留痕守卫（缺口 G4 / G5 / G6 / G13）。

背景：本项目最危险的一类缺陷是「看起来在工作、实际什么都没做」——
降级、兜底、统计写入失败时用 ``except Exception: pass`` 吞掉，
不报错、不崩溃，只是安静地什么都不做。等发现问题时已经无从排查。

项目约定是：**没实现就明确说不支持，降级必须留痕**（至少一条 warning）。
这些用例守住这个约定，防止新代码又写回静默吞异常。
"""

import os
import re
from pathlib import Path

import pytest

# (文件, 该文件里降级日志应有的关键信息)
_DEGRADATION_SITES = [
    ("app/enterprise/billing.py", "用量记录失败"),
    ("app/api/agent_api.py", "工具注册表读取失败"),
    ("app/api/model_api.py", "环境变量模型自动导入失败"),
    ("app/api/monitor_api.py", "缓存统计获取失败"),
    ("app/api/workflow_api.py", "工作流运行次数累加失败"),
]

_SILENT_SWALLOW = re.compile(r"except[^\n]*:\s*(?:#[^\n]*)?\n\s*pass\b")

_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF]")

_COMMENT_RES = (
    re.compile(r"<!--.*?-->", re.S),   # HTML 注释
    re.compile(r"/\*.*?\*/", re.S),    # CSS / JS 块注释
    re.compile(r"(?m)^\s*//.*$"),      # JS 行注释（只认行首，免得把 http:// 当注释）
)


def _rendered_text(html: str) -> str:
    """去掉注释，只留**会真的画到界面上**的部分。

    第 236 轮：emoji 尺子原来扫的是全文，于是**注释里的 `☰`（U+2630，落在
    `\\u2600-\\u27BF`）**被判成 emoji —— 可那一屏根本没渲染它，四处全在
    第 227 轮写下的说明里。红的是尺子，不是界面。

    修法与第 39 轮 `_readme_prose()` 同一条：**剥掉注释再断言**。
    不许反过来改注释去迁就尺子 —— 那等于把「为什么当初这么设计」删掉。
    """
    for r in _COMMENT_RES:
        html = r.sub("", html)
    return html


class TestDegradationIsLogged:
    """降级分支必须留下可检索的日志。"""

    @pytest.mark.parametrize("path,message", _DEGRADATION_SITES)
    def test_warning_present_in_except_branch(self, path, message):
        src = Path(path).read_text(encoding="utf-8")
        assert message in src, f"{path} 缺少降级日志：{message}"
        idx = src.find(message)
        # 日志必须紧跟在 except 分支里，且级别不低于 warning
        ctx = src[max(0, idx - 400) : idx]
        assert "except" in ctx, f"{path} 的降级日志不在 except 分支内（{message}）"
        assert "logger.warning" in ctx or "logger.error" in ctx, (
            f"{path} 的降级日志级别不足，应为 warning/error（{message}）"
        )

    @pytest.mark.parametrize("path", [p for p, _ in _DEGRADATION_SITES])
    def test_no_bare_silent_swallow(self, path):
        """这 5 个模块里不允许再出现 ``except ...: pass``。"""
        src = Path(path).read_text(encoding="utf-8")
        hits = _SILENT_SWALLOW.findall(src)
        assert not hits, f"{path} 仍有静默吞异常：{hits}"


class TestMonitorCacheStats:
    """缓存统计：区分「未启用」与「取不到」，并把数据真正显示出来。

    此前 `/metrics` 一直在返回 cache 字段，但前端从未展示——
    属于「有数据无入口」；而且取不到时回空对象，界面无法区分
    未启用与故障，显示成 0% 反而误导。
    """

    @pytest.fixture(scope="module")
    def client(self, tmp_path_factory):
        db_path = tmp_path_factory.mktemp("monitor_db") / "monitor.db"
        old_url = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"

        from fastapi.testclient import TestClient

        from app.main import app

        with TestClient(app) as c:
            yield c

        if old_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_url

    def test_cache_block_declares_availability(self, client):
        d = client.get("/metrics").json()
        assert "cache" in d, "/metrics 应返回 cache 字段"
        cache = d["cache"]
        assert isinstance(cache, dict)
        assert "available" in cache, "cache 必须显式声明 available，否则无法区分未启用与故障"

    def test_unavailable_carries_reason(self, client):
        cache = client.get("/metrics").json()["cache"]
        if not cache.get("available"):
            assert cache.get("reason"), "缓存不可用时应带上原因，便于排查"

    def test_frontend_renders_cache_stats(self):
        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert "cacheStatCard" in html, "监控页未展示缓存统计"
        assert "缓存命中率" in html
        assert "m.cache" in html, "监控页未消费 /metrics 的 cache 字段"


class TestNoEmojiInUi:
    """UI 不用 emoji，一律内联 SVG 线性图标。

    emoji 在不同系统上字形、颜色、基线都不一致，对勾/警告这类
    还会随系统主题变色，与项目的浅色/深色变量体系冲突。
    """

    def test_no_emoji_in_index(self):
        html = Path("templates/index.html").read_text(encoding="utf-8")
        hits = _EMOJI.findall(_rendered_text(html))
        assert not hits, f"前端仍有 emoji：{sorted(set(hits))}"

    def test_the_ruler_only_looks_at_rendered_text(self):
        """尺子自检：注释里的符号不算，界面上的才算。

        两个方向都要成立 —— 只验「注释不报」会让尺子变成永远说没问题的那种；
        只验「界面报」则会让注释继续把它顶红。
        """
        assert not _EMOJI.findall(_rendered_text("<!-- 顶栏只剩「☰ + 面包屑」 -->"))
        assert not _EMOJI.findall(_rendered_text("/* 按 ☰ 展开 */"))
        assert not _EMOJI.findall(_rendered_text("  // 按 ☰ 展开\n"))
        # 真的画在界面上的必须报 —— 文本节点与 JS 字符串都算
        assert _EMOJI.findall(_rendered_text("<button>☰</button>"))
        assert _EMOJI.findall(_rendered_text("toast('✅ 已保存')"))
        # URL 里的 `//` 不是注释，不许被吃掉
        assert "http://x" in _rendered_text("fetch('http://x')")

    def test_status_icon_helpers_exist(self):
        html = Path("templates/index.html").read_text(encoding="utf-8")
        for marker in ("statusIcon", "okIcon", "warnIcon", "errIcon", "starsHtml", "btnIcon"):
            assert marker in html, f"缺少 {marker}"

    def test_rating_uses_svg_stars(self):
        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert "starsHtml(f.rating)" in html, "评分未走 SVG 星级"


class TestMisleadingFallbackStates:
    """降级不能把「加载失败」显示成「没有数据」（缺口 G13）。

    这类缺陷比静默吞异常更糟：界面给出了一个**错误的事实**。
    例如待办聚合两个接口都失败时显示「没有待处理事项」，
    用户会以为一切正常，实际是服务不可用；工具信息拉取失败时
    提示「未找到该工具」，会把人引向完全错误的方向。
    """

    def _html(self) -> str:
        return Path("templates/index.html").read_text(encoding="utf-8")

    def test_todo_aggregation_distinguishes_failure(self):
        html = self._html()
        assert "loadFailed" in html, "待办聚合未区分「加载失败」与「没有待办」"
        assert "待办加载失败" in html, "待办加载失败时未给出明确提示"

    def test_tool_edit_does_not_report_not_found_on_error(self):
        html = self._html()
        assert "工具信息加载失败" in html, "工具信息加载失败被误报为「未找到该工具」"
        assert "工具参数加载失败" in html, "工具参数加载失败被误报为「该工具无需参数」"

    def test_dropdowns_report_load_failure(self):
        html = self._html()
        for marker in ("文档列表加载失败", "主题加载失败", "类型加载失败"):
            assert marker in html, f"下拉框加载失败未提示：{marker}"

    def test_frontend_degradation_is_logged(self):
        """前端降级同样要留痕，否则用户反馈问题时无从下手。"""
        html = self._html()
        assert html.count("console.warn('[AIHUB]") >= 5, "前端降级留痕过少"
