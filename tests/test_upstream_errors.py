"""上游模型错误的人话化 + 超时分阶段。

**起因（实测）**：公司内网的模型网关超时后返回的是 nginx 的 HTML 错误页，
而各调用点此前把响应体原样拼进了给用户看的消息里::

    模型返回 504：<html>
    <head><title>504 Gateway Time-out</title></head>
    <body><center><h1>504 Gateway Time-out</h1></center>...

于是前端 toast 里就是一坨 HTML。同类写法在 6 处调用点上重复出现
（对话 / 流式对话 / 知识库问答 / 内容生成 / 提示词调试 / 演示文稿），
因此这里同时守住两件事：

1. **用户可见的消息里不许出现 HTML 标签**，也不许把响应体整段搬过去；
2. **所有模型调用点都用分阶段超时**——标量超时会把 connect 也设成
   read 那么久，地址写错时要等几分钟才报「无法连接」。
"""

import re
from pathlib import Path

import httpx
import pytest

from app.core import describe, describe_exception, looks_like_html, model_timeout, summarize_body
from app.utils.helpers import content_disposition_attachment

_NGINX_504 = (
    "<html>\r\n<head><title>504 Gateway Time-out</title></head>\r\n"
    "<body>\r\n<center><h1>504 Gateway Time-out</h1></center>\r\n"
    "<hr><center>nginx/1.25.2</center>\r\n</body>\r\n</html>\r\n"
)

# 会真的发起模型调用的模块——它们都必须用分阶段超时
_MODEL_CALL_MODULES = [
    "app/api/chat_api.py",
    "app/api/content_api.py",
    "app/api/ppt_api.py",
    "app/api/prompt_api.py",
    "app/api/rag_chat_api.py",
    "app/api/model_eval_api.py",
    "app/api/knowledge_base_api.py",
    "app/api/model_api.py",
    "app/runtime/llm.py",
    "app/rag/retrieval_strategies.py",
]


class TestDescribeUpstream:
    """把上游失败翻译成人话。"""

    def test_html_body_is_never_echoed(self):
        """网关的 HTML 错误页不许出现在消息里——只保留 <title> 里的错因。"""
        msg = describe(504, _NGINX_504)
        assert "<" not in msg and ">" not in msg, f"消息里仍有 HTML 标签：{msg!r}"
        assert "nginx" not in msg, f"消息里仍有网关签名：{msg!r}"
        assert "504 Gateway Time-out" in msg, f"真正的错因被丢掉了：{msg!r}"
        # 非 HTML 的**通用兜底**也要收敛：多行响应体必须折叠成一行再按
        # ``_MAX_DISPLAY`` 截断，否则它会把消息撑成好几行、撑坏界面。
        # 只测 504 分支（HTML 页）走不到这行兜底。
        assert "\n" not in summarize_body("第一行\n\n   第二行"), "纯文本响应体没有被折叠成一行"

    def test_html_detection(self):
        assert looks_like_html(_NGINX_504)
        assert looks_like_html("<!DOCTYPE html><p>x</p>")
        assert not looks_like_html('{"error":"model not found"}')
        assert not looks_like_html("")
        # 提到尖括号的普通文本不该被误判
        assert not looks_like_html("请检查 a < b 的比较结果")

    def test_json_body_is_kept_but_truncated(self):
        msg = describe(401, '{"error":{"message":"Invalid API key"}}')
        assert "Invalid API key" in msg, "上游给的具体原因被丢掉了"
        long = describe(500, "x" * 5000)
        assert len(long) < 500, f"超长响应体没有截断：{len(long)}"

    def test_status_advice_is_actionable(self):
        """不同状态码要给出**不同**的处置建议，不能一句话包打天下。"""
        msgs = {code: describe(code, "") for code in (401, 404, 429, 502, 504)}
        assert len(set(msgs.values())) == len(msgs), f"不同状态码给出了相同建议：{msgs}"
        assert "API Key" in msgs[401]
        assert "限流" in msgs[429]
        assert "稍后重试" in msgs[504]

    def test_unknown_status_still_readable(self):
        msg = describe(599, "")
        assert "599" in msg and "稍后重试" in msg

    def test_no_status(self):
        assert "模型服务" in describe(None, "")

    def test_summarize_body_shapes(self):
        assert summarize_body("") == ""
        assert "504 Gateway Time-out" in summarize_body(_NGINX_504)
        assert "<" not in summarize_body(_NGINX_504)
        # 没有 <title> 的 HTML 页也不能漏出标签
        assert "<" not in summarize_body("<html><body>oops</body></html>")

    def test_describe_exception_kinds(self):
        connect = describe_exception(httpx.ConnectError("All connection attempts failed"))
        timeout = describe_exception(httpx.ReadTimeout("timed out"))
        assert "无法连接" in connect, connect
        assert "超时" in timeout, timeout
        assert "无法连接" not in timeout, "把超时说成了连不上，会把人引向错误的排查方向"

    def test_subject_is_configurable(self):
        """知识库的检索服务与模型服务不是一回事，报错时要说清是谁。"""
        assert "向量服务" in describe(504, "", subject="向量服务")


class TestModelTimeout:
    """分阶段超时。"""

    def test_phases_are_separate(self):
        t = model_timeout(180.0)
        assert t.connect == 10.0, "connect 与 read 绑在一起了"
        assert t.read == 180.0
        assert t.connect < t.read / 10, "「连不上」不该等得和「长推理」一样久"

    def test_scalar_timeout_would_degrade_connect(self):
        """记录问题本身：标量超时会把 connect 也设成 read 那么久。

        这条用例是**反例守卫**——如果哪天 httpx 改了语义，这里会先炸。
        """
        scalar = httpx.Timeout(180.0)
        assert scalar.connect == 180.0, "httpx 的标量超时语义变了，本模块的说明需要更新"

    @pytest.mark.parametrize("path", _MODEL_CALL_MODULES)
    def test_no_scalar_timeout_on_model_calls(self, path):
        """模型调用点不得使用标量超时。"""
        src = Path(path).read_text(encoding="utf-8")
        # 允许在 model_timeout(...) 里出现数字，只要不是直接传给 AsyncClient
        offenders = re.findall(r"httpx\.(?:Async)?Client\(\s*timeout\s*=\s*[0-9]", src)
        # 模块级超时常量也不许是标量：`TIMEOUT = 300.0` 等于把标量偷偷传给
        # 所有调用点，connect 与 read 被绑死。只查调用点正则抓不到它。
        offenders += re.findall(r"(?m)^\s*TIMEOUT\s*=\s*[0-9]", src)
        assert not offenders, f"{path} 用了标量超时：{offenders}（应为 model_timeout(...)）"


class TestUpstreamMessageOnTheWire:
    """端到端：接口返回给用户的 message 里不许有 HTML。"""

    def test_ppt_generate_reports_human_message(self, monkeypatch):
        """模型网关 504 时，接口返回的 message 必须是人话。"""
        from fastapi.testclient import TestClient

        from app.api import ppt_api
        from app.main import app

        class _Resp:
            status_code = 504
            text = _NGINX_504

        class _Client:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, *a, **kw):
                return _Resp()

        from app.core import http_client

        monkeypatch.setattr(http_client, "_client_for_loop", lambda: _Client())

        with TestClient(app) as c:
            r = c.post("/api/ppt/generate", json={"topic": "探针", "slide_count": 3})

        assert r.status_code == 400, r.status_code
        body = r.json()
        message = body.get("message") or ""
        assert "<html" not in message.lower(), f"把网关的 HTML 原样返回了：{message!r}"
        assert "nginx" not in message, f"把网关签名原样返回了：{message!r}"
        assert "504" in message, f"状态码丢了：{message!r}"
        # 诊断信息（原始响应体）不应该塞进响应里
        assert "<html" not in str(body.get("detail") or "").lower(), "原始 HTML 仍出现在响应体里"

    def test_ppt_generate_reports_connect_failure(self, monkeypatch):
        """连不上时也要给人话，而不是 httpx 的原始异常串。"""
        from fastapi.testclient import TestClient

        from app.api import ppt_api
        from app.main import app

        class _Client:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, *a, **kw):
                raise httpx.ConnectError("All connection attempts failed")

        from app.core import http_client

        monkeypatch.setattr(http_client, "_client_for_loop", lambda: _Client())

        with TestClient(app) as c:
            r = c.post("/api/ppt/generate", json={"topic": "探针", "slide_count": 3})
        message = r.json().get("message") or ""
        assert "无法连接" in message, f"没有给出可读原因：{message!r}"


class TestOfflineGuard:
    """守住「测试不许偷偷打真实模型网关」这条防线本身。

    打桩最大的风险是**它悄悄失效了而没人发现**——限流那次就是这样：
    conftest 打桩放行，把「单用户浏览 33 页就被 429」这个真实缺陷
    挡了整整一轮。所以这里必须证明：

    1. 未标记的用例确实被拦住了；
    2. 离线传输（MockTransport）不被误伤；
    3. ``real_model`` 标记确实能关掉这道闸。
    """

    def test_guard_is_installed_by_default(self):
        """默认必须装上了拦截器——否则它会静默失效。"""
        assert "_no_unexpected_model_calls" in httpx.AsyncClient.send.__qualname__, (
            "conftest 的离线闸门没有生效，测试可能正在真的访问内网模型网关"
        )

    def test_guard_blocks_external_hosts(self):
        """指向外部主机的请求必须立刻失败，而不是静默等 60 秒超时。"""
        import asyncio

        async def go():
            async with httpx.AsyncClient(timeout=1.0) as c:
                await c.get("http://gateway.invalid/v1/models")

        with pytest.raises(RuntimeError) as excinfo:
            asyncio.run(go())
        msg = str(excinfo.value)
        assert "外部主机" in msg, msg
        assert "ScriptedChatModel" in msg, "拦截了却没告诉人怎么改"

    def test_guard_allows_offline_transports(self):
        """MockTransport 压根不出网，不该被误伤。"""
        import asyncio

        async def go():
            transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True}, request=req))
            async with httpx.AsyncClient(transport=transport) as c:
                return (await c.get("http://example.invalid/v1/models")).json()

        assert asyncio.run(go()) == {"ok": True}

    def test_guard_allows_localhost(self):
        """本机回环放行，免得误伤需要本地服务的用例。"""
        import asyncio

        async def go():
            async with httpx.AsyncClient(timeout=1.0) as c:
                await c.get("http://127.0.0.1:1/health")

        with pytest.raises(httpx.HTTPError):  # 连接被拒，而不是被闸门拦下
            asyncio.run(go())

    @pytest.mark.real_model
    def test_real_model_marker_disables_guard(self):
        """声明 real_model 的用例确实可以打真实网络。"""
        assert "_no_unexpected_model_calls" not in httpx.AsyncClient.send.__qualname__, (
            "real_model 标记没有关掉离线闸门"
        )

    def test_markers_are_registered(self):
        """自定义标记必须注册，否则 pytest 会警告/报错。"""
        from pathlib import Path

        src = Path("tests/conftest.py").read_text(encoding="utf-8")
        assert "real_model:" in src and "real_rate_limit:" in src, "自定义标记没有注册"


class TestNoSelfSkippingGuards:
    """守卫不许「自己把自己跳过」。

    ``test_slide_layout_roundtrip`` 原来长这样::

        pres = client.post("/api/ppt/generate", ...)
        if pres.status_code != 200:
            return          # 模型不可用时跳过

    在无模型的环境里它**一条断言都没执行**，却永远是绿的——
    这正是「守卫若对旧代码也全绿，就等于没守住任何东西」的典型。

    用 AST 而不是正则来查：正则会被**文档字符串里举的反例**误伤
    （本文件上一段就写着那个坏写法），AST 只看真正的代码结构。
    需要跳过就明写 ``pytest.skip(...)``，那会在报告里显式记一笔。
    """

    @staticmethod
    def _skip_returns(path):
        """找出 ``test_*`` 函数里「嵌在 if 中的裸 return」的行号。"""
        import ast

        tree = ast.parse(path.read_text(encoding="utf-8"))
        hits = []
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not func.name.startswith("test_"):
                continue
            for node in ast.walk(func):
                if not isinstance(node, ast.If):
                    continue
                for stmt in node.body:
                    if isinstance(stmt, ast.Return) and stmt.value is None:
                        hits.append((func.name, stmt.lineno))
        return hits

    def test_no_test_returns_early_to_skip_assertions(self):
        from pathlib import Path

        offenders = []
        for path in sorted(Path("tests").glob("test_*.py")):
            for name, line in self._skip_returns(path):
                offenders.append(f"{path}:{line} ({name})")
        assert not offenders, (
            "这些用例用裸 return 提前退出，等于跳过断言（对旧代码也会全绿）；"
            f"要跳过请用 pytest.skip：{offenders}"
        )


class TestExportDownload:
    """「导出 HTML」要落成文件。"""

    def test_export_defaults_to_inline(self):
        from fastapi.testclient import TestClient

        from app.main import app

        with TestClient(app) as c:
            r = c.get("/api/ppt/999999/export")
            assert r.status_code == 404

    def test_content_disposition_handles_chinese(self):
        head = content_disposition_attachment("季度汇报.html")
        assert head.startswith("attachment;"), head
        # 现代浏览器读 filename*，必须带 UTF-8 标记
        assert "filename*=UTF-8''" in head, head
        # ASCII 回退名不能是隐藏文件
        assert 'filename="download.html"' in head, head
        assert "季度" not in head.split("filename*")[0], "非 ASCII 直接出现在 filename= 里会乱码"

    def test_content_disposition_strips_header_breakers(self):
        head = content_disposition_attachment('a"b\r\nc.html')
        assert "\r" not in head and "\n" not in head, "换行会破坏头部语法"
        assert head.count('"') == 2, f"引号数量不对：{head!r}"

    def test_content_disposition_fallback(self):
        assert 'filename="download"' in content_disposition_attachment("报告")
        assert 'filename="download"' in content_disposition_attachment("")
