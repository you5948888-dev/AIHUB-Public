"""API 接口测试。

基于 FastAPI TestClient 真实打通「路由 → 服务 → 数据库」链路：
- 使用独立临时 SQLite 数据库（通过 DATABASE_URL 注入），不污染开发库；
- TestClient 作为上下文管理器使用，触发应用 lifespan，完成建表与默认管理员初始化。
"""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """提供初始化完成的测试客户端（模块级共享一个临时库）。"""
    import os

    db_path = tmp_path_factory.mktemp("api_db") / "test_api.db"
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


@pytest.fixture
def scripted_runtime():
    """把智能体运行时换成**脚本模型**。

    分页、持久化这类用例验证的是「运行记录怎么存、怎么分页」，
    与被测的模型毫无关系。但默认运行时是按 ``.env`` 装配的真实模型，
    实测那是一个内网网关，上游不可用时**每次调用要等 60 秒**才返回 504
    ——于是 4 次调用就是 247 秒，一条分页用例成了整个套件最慢的一环。

    这里注入 ``ScriptedChatModel``：确定性、零网络、毫秒级。
    真实模型链路由 ``tests/test_runtime.py`` 的接口用例覆盖。
    """
    from app.api import runtime_api
    from app.runtime import InMemoryCheckpointStore, ScriptedChatModel, build_default_runtime

    runtime = build_default_runtime(strategy="react", checkpoint_store=InMemoryCheckpointStore())
    runtime.model = ScriptedChatModel(["脚本模型的回答。"] * 20)
    runtime_api.set_runtime(runtime)
    yield runtime
    runtime_api.set_runtime(None)  # type: ignore[arg-type]


class TestSystemEndpoints:
    """系统级端点。"""

    def test_health(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] in ("healthy", "unhealthy")
        assert "checks" in body

    def test_info(self, client):
        resp = client.get("/info")
        assert resp.status_code == 200
        assert "name" in resp.json()

    def test_api_info(self, client):
        resp = client.get("/api/info")
        assert resp.status_code == 200
        assert resp.json()["name"] == "AIHUB"

    def test_kb_status(self, client):
        from app.core.vectorstore_settings import describe_vectorstore

        resp = client.get("/api/kb/status")
        assert resp.status_code == 200
        body = resp.json()
        assert "document_count" in body
        # 第 133 轮：状态接口必须如实转述当前连接方式（local/http），
        # 判据与解析器同源——写死一个 "local" 在多副本上会把 http 部署说成本地。
        assert body["vectorstore"] == describe_vectorstore()

    def test_prometheus_metrics(self, client):
        resp = client.get("/metrics/prometheus")
        assert resp.status_code == 200
        assert "text/plain" in resp.headers["content-type"]

    def test_requests_are_counted_by_route_template(self, client):
        """第 117 轮：请求指标由真实中间件产生，标签必须是路由模板。

        原始路径带 ID，直接当标签会让时序条数随数据量增长——这里用
        「模板 +1、原始路径不存在」两条一起钉住。
        """
        from prometheus_client import REGISTRY

        template = {"method": "GET", "endpoint": "/api/conversations/{conversation_id}", "status": "404"}
        before = REGISTRY.get_sample_value("http_requests_total", template) or 0.0

        assert client.get("/api/conversations/987654").status_code == 404

        assert REGISTRY.get_sample_value("http_requests_total", template) == before + 1
        raw = {"method": "GET", "endpoint": "/api/conversations/987654", "status": "404"}
        assert REGISTRY.get_sample_value("http_requests_total", raw) is None


class TestConversationAPI:
    """对话管理全链路：创建 → 列表 → 详情 → 消息 → 改标题 → 删除。"""

    def test_conversation_crud_flow(self, client):
        # 创建
        resp = client.post("/api/conversations", json={"title": "API测试对话"})
        assert resp.status_code == 200
        conv = resp.json()["data"]
        conv_id = conv["id"]
        assert conv["title"] == "API测试对话"

        # 列表包含新对话
        resp = client.get("/api/conversations", params={"limit": 100})
        assert resp.status_code == 200
        ids = [c["id"] for c in resp.json()["data"]]
        assert conv_id in ids

        # 添加消息
        resp = client.post(
            f"/api/conversations/{conv_id}/messages",
            json={"role": "user", "content": "你好"},
        )
        assert resp.status_code == 200

        # 消息历史
        resp = client.get(f"/api/conversations/{conv_id}/messages")
        assert resp.status_code == 200
        messages = resp.json()["data"]
        assert any(m["content"] == "你好" for m in messages)

        # 更新标题
        resp = client.put(
            f"/api/conversations/{conv_id}/title",
            json={"title": "改名后的对话"},
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["title"] == "改名后的对话"

        # 详情
        resp = client.get(f"/api/conversations/{conv_id}")
        assert resp.status_code == 200

        # 删除
        resp = client.delete(f"/api/conversations/{conv_id}")
        assert resp.status_code == 200

    def test_create_conversation_default_title(self, client):
        resp = client.post("/api/conversations", json={})
        assert resp.status_code == 200
        assert resp.json()["data"]["title"] == "新对话"

    def test_add_message_invalid_role_rejected(self, client):
        conv = client.post("/api/conversations", json={}).json()["data"]
        resp = client.post(
            f"/api/conversations/{conv['id']}/messages",
            json={"role": "hacker", "content": "x"},
        )
        assert resp.status_code == 422


class TestFeedbackAPI:
    """反馈与推荐接口。"""

    def test_feedback_flow(self, client):
        # 先造一条消息作为反馈对象
        conv = client.post("/api/conversations", json={}).json()["data"]
        msg = client.post(
            f"/api/conversations/{conv['id']}/messages",
            json={"role": "assistant", "content": "测试回答"},
        ).json()["data"]

        # 提交评分反馈
        resp = client.post(
            "/api/feedbacks",
            json={"message_id": msg["id"], "rating": 5, "comment": "很有帮助"},
        )
        assert resp.status_code == 200

        # 统计
        resp = client.get("/api/feedbacks/statistics")
        assert resp.status_code == 200
        stats = resp.json()["data"]
        assert stats["total_count"] >= 1

        # 最近反馈
        resp = client.get("/api/feedbacks/recent", params={"limit": 10})
        assert resp.status_code == 200
        assert len(resp.json()["data"]) >= 1

    def test_feedback_invalid_rating_rejected(self, client):
        resp = client.post("/api/feedbacks", json={"message_id": 1, "rating": 9})
        assert resp.status_code == 422

    def test_recommendations(self, client):
        resp = client.get("/api/recommendations", params={"limit": 3})
        assert resp.status_code == 200
        # 推荐接口返回的是数组，不是分页结构
        assert isinstance(resp.json()["data"], list)


class TestKnowledgeBaseAPI:
    """知识库接口（空库场景下也应正常响应）。"""

    def test_documents_list(self, client):
        resp = client.get("/api/knowledge-base/documents")
        assert resp.status_code == 200
        # 列表接口返回分页结构 {items,total,limit,offset,has_more}
        d = resp.json()["data"]
        assert isinstance(d, dict)
        assert "items" in d and "total" in d

    def test_document_status_carries_its_display_name(self):
        """文档状态的展示名由后端 `to_dict()` 给（`status_text`），前端不再把 completed 印出来。

        参考站「我的素材」状态列写的是「成功」（R241 单页单次取证）。取不到的键**原样回带**，
        不吞成空串 —— 否则后端新增状态时前端只会显示空白，没人知道出了个没见过的值。
        """
        from app.models.document import DOC_STATUS_TEXT, Document

        assert DOC_STATUS_TEXT["completed"] == "成功", "与参考站那列不一致"
        assert Document(status="completed").to_dict()["status_text"] == "成功"
        assert Document(status="failed").to_dict()["status_text"] == "失败"
        assert Document(status="weird").to_dict()["status_text"] == "weird"

    def test_statistics(self, client):
        resp = client.get("/api/knowledge-base/statistics")
        assert resp.status_code == 200
        assert "total_documents" in resp.json()["data"]

    def test_document_not_found_returns_404(self, client):
        """领域 NotFound 异常应穿透 API 兜底，由全局处理器映射为 404。"""
        resp = client.get("/api/knowledge-base/documents/99999999")
        assert resp.status_code == 404
        assert "不存在" in resp.json()["message"]

    def test_upload_unsupported_extension_rejected(self, client):
        resp = client.post(
            "/api/knowledge-base/upload",
            files={"files": ("evil.exe", b"MZ", "application/octet-stream")},
        )
        assert resp.status_code == 400
        assert "不支持的文件类型" in resp.json()["message"]

    def test_upload_empty_file_rejected(self, client):
        resp = client.post(
            "/api/knowledge-base/upload",
            files={"files": ("empty.txt", b"", "text/plain")},
        )
        assert resp.status_code == 400
        assert "文件为空" in resp.json()["message"]

    def test_upload_txt_flow(self, client, tmp_path, monkeypatch):
        """上传 → 落盘建 pending 记录 → （桩掉的）后台入库 → 列表可见 → 删除。"""
        # 落盘目录指向临时路径，不污染真实知识库
        monkeypatch.setattr("app.rag.indexing.UPLOAD_DIR", tmp_path)
        # TestClient 会同步执行 BackgroundTasks；真实入库依赖本地 embedding 模型，
        # 这里桩掉只验证「上传 → 记录 → 任务派发」链路
        ingested = []
        monkeypatch.setattr(
            "app.services.knowledge_base_service.KnowledgeBaseService.ingest_documents",
            # 第 149 轮：入库走队列后还会收到分块参数与 task_id/progress 回调，
            # 桩必须照单全收，否则「上传→派发」链路会因为签名不符直接失败。
            staticmethod(lambda ids, *a, **kw: ingested.extend(ids)),
        )

        resp = client.post(
            "/api/knowledge-base/upload",
            files={"files": ("测试文档.txt", "第一章 测试内容".encode("utf-8"), "text/plain")},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "success"
        doc = body["data"][0]
        assert doc["file_name"] == "测试文档.txt"
        assert doc["status"] == "pending"
        assert doc["file_size"] > 0
        # 后台任务已派发并执行（桩）
        assert ingested == [doc["id"]]
        # 文件真实落盘到临时目录
        assert (tmp_path / "测试文档.txt").exists()

        # 列表中可见
        resp = client.get("/api/knowledge-base/documents", params={"limit": 100})
        assert doc["id"] in [d["id"] for d in resp.json()["data"]["items"]]

        # 详情
        resp = client.get(f"/api/knowledge-base/documents/{doc['id']}")
        assert resp.status_code == 200
        assert resp.json()["data"]["file_name"] == "测试文档.txt"

        # 删除（第 56 轮起为软删除：进回收站，**磁盘文件保留**）
        resp = client.delete(f"/api/knowledge-base/documents/{doc['id']}")
        assert resp.status_code == 200
        # 列表里不见了
        resp = client.get("/api/knowledge-base/documents", params={"limit": 100})
        assert doc["id"] not in [d["id"] for d in resp.json()["data"]["items"]], (
            "软删除之后文档还在列表里 —— 列表查询漏了 deleted_at 过滤"
        )
        # 但文件必须还在：删了它，从回收站恢复出来就是一条死链
        assert (tmp_path / "测试文档.txt").exists(), (
            "软删除把磁盘文件也删了 —— 恢复出来会指向空路径"
        )
        # 彻底删除时才清理磁盘文件
        resp = client.delete(f"/api/trash/document/{doc['id']}")
        assert resp.status_code == 200, resp.text
        assert not (tmp_path / "测试文档.txt").exists(), "彻底删除没有清理磁盘文件"

    def test_upload_same_name_gets_unique_suffix(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr("app.rag.indexing.UPLOAD_DIR", tmp_path)
        monkeypatch.setattr(
            "app.services.knowledge_base_service.KnowledgeBaseService.ingest_documents",
            staticmethod(lambda ids, *a, **kw: None),
        )
        content = "内容".encode("utf-8")
        resp1 = client.post("/api/knowledge-base/upload", files={"files": ("a.txt", content, "text/plain")})
        resp2 = client.post("/api/knowledge-base/upload", files={"files": ("a.txt", content, "text/plain")})
        assert resp1.status_code == 200 and resp2.status_code == 200
        name1 = resp1.json()["data"][0]["file_name"]
        name2 = resp2.json()["data"][0]["file_name"]
        assert name1 != name2  # 第二次上传同名文件应自动加哈希后缀，不覆盖


class TestContentGenerationAPI:
    """内容生成：模板库、参数校验、生成记录。"""

    def test_templates_with_parsed_variables(self, client):
        """模板库须返回分类、软参数预设，且变量由后端从提示词解析出来。"""
        resp = client.get("/api/content/templates")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["templates"], "模板库不应为空"
        assert data["categories"], "应返回分类列表"
        assert data["tones"] and data["lengths"], "应返回语气/篇幅预设"
        for tpl in data["templates"]:
            assert {"id", "name", "category", "prompt", "variables"} <= set(tpl)
            # 每个变量都应真实出现在提示词中，否则前端表单会多出无效字段
            for var in tpl["variables"]:
                assert "{{" + var + "}}" in tpl["prompt"]

    def test_template_ids_unique(self, client):
        """模板 ID 必须唯一，否则前端选择器会命中错误模板。"""
        templates = client.get("/api/content/templates").json()["data"]["templates"]
        ids = [t["id"] for t in templates]
        assert len(ids) == len(set(ids))

    def test_missing_variables_rejected(self, client):
        """变量未填齐时应明确列出缺哪些，而不是让模型瞎猜。"""
        resp = client.post("/api/content/generate", json={"template_id": "ad_slogan", "values": {}})
        assert resp.status_code == 400
        message = resp.json()["message"]
        assert "未填写" in message
        assert "品牌/产品" in message

    def test_unknown_template_returns_404(self, client):
        resp = client.post("/api/content/generate", json={"template_id": "no_such", "values": {}})
        assert resp.status_code == 404
        assert "模板不存在" in resp.json()["message"]

    def test_records_empty_initially(self, client):
        resp = client.get("/api/content/records?limit=5")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert isinstance(data["items"], list)
        assert isinstance(data["total"], int)

    def test_record_not_found(self, client):
        assert client.get("/api/content/records/99999999").status_code == 404
        assert client.delete("/api/content/records/99999999").status_code == 404


class TestContentFixedFields:
    """参照图上的固定项必须真送到模型（第 125 轮）。

    取证：旧 ``GenerateRequest`` 只收 ``values/tone/length``。参照图把
    「标题 / 写作要点 / 输出语言 / 文本格式」摆成固定项，界面上填了，
    后端根本没这个字段——发出去就丢。于是「填了标题」与「没填」对成稿
    毫无区别：**有入口、无能力**。
    """

    TPL = {
        "id": "tpl_probe",
        "name": "探针模板",
        "category": "测试",
        "prompt": "请就给定主题写一篇文章。",
        "variables": [],
    }

    def test_fixed_fields_are_appended_to_the_prompt(self):
        from app.api.content_api import _build_user_prompt

        text = _build_user_prompt(
            self.TPL,
            {},
            None,
            None,
            title="关于 A 的通知",
            outline="先讲背景，再讲措施",
            language="English",
            format_name="公文格式",
        )
        for expect in ("标题：关于 A 的通知", "写作要点：先讲背景", "输出语言：English", "文本格式：公文格式"):
            assert expect in text, f"固定项没进提示词：{expect}"
        assert text.count("补充要求") == 1, "固定项应合成一段补充要求，而不是各加一句"
        assert text.index("请就给定主题") < text.index("补充要求"), "补充要求必须追加在模板正文之后"

    def test_fields_declared_by_the_template_are_not_repeated(self):
        """模板自己声明了同名变量时，正文已经渲染过，不能再追加一遍。"""
        from app.api.content_api import _build_user_prompt

        tpl = {
            "id": "tpl_probe2",
            "name": "带标题变量",
            "category": "测试",
            "prompt": "标题：{{标题}}\n正文：{{正文}}",
            "variables": ["标题", "正文"],
        }
        text = _build_user_prompt(tpl, {"标题": "X", "正文": "Y"}, None, None, title="X")
        assert text.count("标题：X") == 1, "标题被渲染了两次（模板正文 + 补充要求）"

    def test_references_are_attached_as_material(self):
        from app.api.content_api import _build_user_prompt

        text = _build_user_prompt(
            self.TPL, {}, None, None, references=[("a.md", "材料甲"), ("b.md", "材料乙")]
        )
        assert "参考资料" in text and "材料甲" in text and "材料乙" in text
        assert text.index("请就给定主题") < text.index("参考资料"), "参考资料必须在正文提示之后"

    async def test_reference_context_queries_every_selected_kb_and_dedupes(self, monkeypatch):
        from app.api import content_api, rag_chat_api

        calls = []

        async def fake(query, top_k=5, kb_id=None, **kwargs):
            calls.append((query, kb_id))
            if kb_id == 1:
                return ([{"source": "a.md", "content": "甲" * 30}], "bm25", "none", "")
            return (
                [
                    {"source": "b.md", "content": "乙" * 30},
                    {"source": "a.md", "content": "甲" * 30},
                ],
                "bm25",
                "none",
                "",
            )

        monkeypatch.setattr(rag_chat_api, "retrieve_with_strategy", fake)
        refs = await content_api._reference_context([1, 2], "主题")
        assert [c[1] for c in calls] == [1, 2], "没有逐库检索：多选的知识库被合并/丢弃"
        assert len(refs) == 2, "同一段材料在两个库都命中时应去重"
        assert {r[0] for r in refs} == {"a.md", "b.md"}

    async def test_reference_context_rejects_when_nothing_is_found(self, monkeypatch):
        """选了素材却一段都没检索到：不能静默生成（那等于引用入口是假的）。"""
        from app.api import content_api, rag_chat_api

        async def empty(*args, **kwargs):
            return ([], "bm25", "none", "")

        monkeypatch.setattr(rag_chat_api, "retrieve_with_strategy", empty)
        with pytest.raises(Exception) as excinfo:
            await content_api._reference_context([3], "主题")
        assert "没有检索到" in str(excinfo.value)

    def test_generate_rejects_when_selected_kb_has_no_material(self, client, monkeypatch):
        """端到端：带 kb_ids 生成时，检索不到素材要在开始流式输出之前报 400。"""
        from app.api import rag_chat_api

        async def empty(*args, **kwargs):
            return ([], "bm25", "none", "")

        monkeypatch.setattr(rag_chat_api, "retrieve_with_strategy", empty)
        monkeypatch.setattr(
            "app.api.content_api.text_settings",
            lambda model=None: {"available": True, "model": "probe", "base": "http://127.0.0.1:9", "key": None},
        )
        resp = client.post(
            "/api/content/generate",
            json={
                "template_id": "official_notice",
                "values": {
                    "发文单位": "办公室",
                    "通知事项": "知识管理",
                    "时间地点": "周一上午",
                    "面向对象": "全体员工",
                },
                "title": "测试标题",
                "kb_ids": [1],
            },
        )
        assert resp.status_code == 400, resp.text
        assert "没有检索到" in resp.json()["message"]


class TestContentRecordUpdate:
    """画布上的改动要能写回生成记录（参照图的「保存」按钮）。"""

    @staticmethod
    def _mk_record(output="原文", chars=2):
        from app.core.database import DatabaseFactory
        from app.models import ContentRecord

        with DatabaseFactory.session_scope() as session:
            rec = ContentRecord(
                template_id="tpl_summary",
                template_name="保存用例",
                category="save-test",
                output=output,
                char_count=chars,
            )
            session.add(rec)
            session.flush()
            return rec.id

    @staticmethod
    def _drop(record_id):
        from app.core.database import DatabaseFactory
        from app.models import ContentRecord

        with DatabaseFactory.session_scope() as session:
            session.query(ContentRecord).filter(ContentRecord.id == record_id).delete(
                synchronize_session=False
            )

    def test_edited_draft_is_written_back(self, client):
        rid = self._mk_record()
        try:
            resp = client.put(f"/api/content/records/{rid}", json={"content": "改后的正文"})
            assert resp.status_code == 200
            detail = client.get(f"/api/content/records/{rid}").json()["data"]
            assert detail["output"] == "改后的正文"
            assert detail["char_count"] == len("改后的正文"), "字数没跟着正文一起更新"
        finally:
            self._drop(rid)

    def test_deleted_record_cannot_be_edited(self, client):
        rid = self._mk_record()
        try:
            assert client.delete(f"/api/content/records/{rid}").status_code == 200
            resp = client.put(f"/api/content/records/{rid}", json={"content": "x"})
            assert resp.status_code == 400
            assert "回收站" in resp.json()["message"]
        finally:
            self._drop(rid)

    def test_unknown_record_returns_404(self, client):
        assert client.put("/api/content/records/99999999", json={"content": "x"}).status_code == 404


class TestIssueFeedback:
    """「问题反馈」页：问题名称 + 问题内容要真的落库（不是对回答打分的那套）。"""

    @staticmethod
    def _ensure_table():
        """测试进程不跑 lifespan，新表得自己建（幂等）。"""
        from app.core.database import DatabaseFactory

        DatabaseFactory.initialize()
        DatabaseFactory.create_tables()

    @staticmethod
    def _drop(name):
        from app.core.database import DatabaseFactory
        from app.models import IssueFeedback

        with DatabaseFactory.session_scope() as session:
            session.query(IssueFeedback).filter(IssueFeedback.name == name).delete(
                synchronize_session=False
            )

    def test_submit_and_list(self, client):
        self._ensure_table()
        name = "自检问题反馈标题"
        self._drop(name)
        try:
            resp = client.post(
                "/api/feedbacks/issues",
                json={"name": name, "content": "点上传没反应，附截图。"},
            )
            assert resp.status_code == 200, resp.text
            d = resp.json()["data"]
            assert d["name"] == name
            assert d["status"] == "open"
            assert d["created_at"]

            items = client.get("/api/feedbacks/issues").json()["data"]["items"]
            hit = [x for x in items if x["name"] == name]
            assert hit and hit[0]["content"] == "点上传没反应，附截图。"
        finally:
            self._drop(name)

    def test_empty_fields_rejected(self, client):
        assert client.post("/api/feedbacks/issues", json={"name": "", "content": "x"}).status_code == 422
        assert client.post("/api/feedbacks/issues", json={"name": "x", "content": ""}).status_code == 422


class TestContentRecordSyncKb:
    """「我的报告 · 同步知识库」：记录正文要真的变成一份知识库文档。"""

    @staticmethod
    def _mk_record(output="正文内容", params_json=None):
        from app.core.database import DatabaseFactory
        from app.models import ContentRecord

        with DatabaseFactory.session_scope() as session:
            rec = ContentRecord(
                template_id="tpl_summary",
                template_name="同步用例",
                category="sync-test",
                params_json=params_json,
                output=output,
                char_count=len(output),
            )
            session.add(rec)
            session.flush()
            return rec.id

    @staticmethod
    def _drop_record(record_id):
        from app.core.database import DatabaseFactory
        from app.models import ContentRecord

        with DatabaseFactory.session_scope() as session:
            session.query(ContentRecord).filter(ContentRecord.id == record_id).delete(
                synchronize_session=False
            )

    def test_record_becomes_document(self, client):
        rid = self._mk_record(params_json='{"topic": "同步/测试:标题"}')
        doc_id = None
        try:
            resp = client.post(f"/api/content/records/{rid}/sync-kb", json={})
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            doc = data["document"]
            doc_id = doc["id"]
            assert doc["status"] == "pending", "同步后应等入库，不能假装已完成"
            # 标题里的 / 与 : 必须被替换掉，否则落盘会失败
            assert "/" not in doc["file_name"] and ":" not in doc["file_name"]
            detail = client.get(f"/api/knowledge-base/documents/{doc_id}").json()["data"]
            assert detail["file_name"] == doc["file_name"]
        finally:
            if doc_id:
                client.delete(f"/api/knowledge-base/documents/{doc_id}")
            self._drop_record(rid)

    def test_empty_body_is_rejected(self, client):
        rid = self._mk_record(output="   ")
        try:
            resp = client.post(f"/api/content/records/{rid}/sync-kb", json={})
            assert resp.status_code == 400
            assert "还没有正文" in resp.json()["message"]
        finally:
            self._drop_record(rid)

    def test_unknown_record_returns_404(self, client):
        assert client.post("/api/content/records/99999999/sync-kb", json={}).status_code == 404


class TestRetrievalScope:
    """检索必须尊重所选知识库与回收站（第 125 轮取证）。

    取证：``_kb_corpus()`` 没有参数，BM25 兜底路径**永远**在全部文档里检索
    —— 界面上选了某个库，引用却可能来自别的库；软删除的文档也照样被引用，
    于是「从回收站删掉的材料」还能出现在成稿里。
    """

    @staticmethod
    def _mk_doc(kb_id, name, content, deleted=False):
        from app.core.database import DatabaseFactory
        from app.models import Document
        from app.utils.helpers import utc_now

        with DatabaseFactory.session_scope() as session:
            row = Document(
                file_name=name,
                knowledge_base_id=kb_id,
                status="completed",
                chunk_count=2,
                content=content,
                deleted_at=utc_now() if deleted else None,
            )
            session.add(row)
            session.flush()
            return row.id

    def _mk_kb(self, client, name):
        return client.post("/api/knowledge-base/bases", json={"name": name}).json()["data"]["id"]

    def test_corpus_is_scoped_to_the_selected_kb(self, client):
        from app.api.rag_chat_api import _kb_corpus

        kb1 = self._mk_kb(client, "范围甲库")
        kb2 = self._mk_kb(client, "范围乙库")
        try:
            self._mk_doc(kb1, "甲库.md", "知识管理与知识资产复用" * 3)
            self._mk_doc(kb2, "乙库.md", "财务报销与预算审批流程" * 3)
            names = {c["source"] for c in _kb_corpus(kb1)}
            assert names == {"甲库.md"}, f"语料没有按知识库隔离：{names}"
        finally:
            self._cleanup(client, kb1, kb2)

    def test_deleted_documents_leave_the_corpus(self, client):
        from app.api.rag_chat_api import _kb_corpus

        kb = self._mk_kb(client, "回收站语料库")
        try:
            self._mk_doc(kb, "留下的.md", "有效材料" * 10)
            self._mk_doc(kb, "删掉的.md", "回收站里的材料" * 10, deleted=True)
            names = {c["source"] for c in _kb_corpus(kb)}
            assert names == {"留下的.md"}, f"软删除的文档还在被检索：{names}"
        finally:
            self._cleanup(client, kb)

    def test_bm25_fallback_honours_kb_scope(self, client):
        """BM25 兜底路径也要带 kb_id —— 它是最常见的无向量环境。"""
        from app.api.rag_chat_api import _bm25_search

        kb1 = self._mk_kb(client, "BM25甲库")
        kb2 = self._mk_kb(client, "BM25乙库")
        try:
            self._mk_doc(kb1, "甲库.md", "知识管理 知识资产 统一入口" * 3)
            self._mk_doc(kb2, "乙库.md", "财务报销 预算审批 差旅标准" * 3)
            hits = _bm25_search("知识管理", 5, kb1)
            assert hits, "前置不成立：BM25 没召回任何结果"
            assert {h["source"] for h in hits} == {"甲库.md"}, (
                f"BM25 没按知识库过滤：{[h['source'] for h in hits]}"
            )
        finally:
            self._cleanup(client, kb1, kb2)

    @staticmethod
    def _cleanup(client, *kb_ids):
        from app.core.database import DatabaseFactory
        from app.models import Document

        with DatabaseFactory.session_scope() as session:
            session.query(Document).filter(Document.knowledge_base_id.in_(kb_ids)).delete(
                synchronize_session=False
            )
        for kb_id in kb_ids:
            client.delete(f"/api/knowledge-base/bases/{kb_id}")


class TestRetrievalDebugAPI:
    """检索调试接口（知识库召回测试）。"""

    def test_empty_query_rejected(self, client):
        """空查询应被领域异常拦截，返回 400 而非静默返回空结果。"""
        resp = client.post("/api/knowledge-base/search", json={"query": "   "})
        assert resp.status_code == 400
        assert "不能为空" in resp.json()["message"]

    def test_top_k_out_of_range_rejected(self, client):
        """top_k 越界由参数校验拦截。"""
        assert client.post("/api/knowledge-base/search", json={"query": "x", "top_k": 999}).status_code == 422
        assert client.post("/api/knowledge-base/search", json={"query": "x", "top_k": 0}).status_code == 422

    def test_search_returns_mode_and_score_semantics(self, client):
        """响应必须标明检索方式与 score 语义——两种检索的 score 方向相反。"""
        resp = client.post("/api/knowledge-base/search", json={"query": "任意查询", "top_k": 3})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["mode"] in ("vector", "bm25")
        assert data["score_kind"] in ("distance", "similarity")
        assert data["count"] == len(data["hits"])
        # 语义必须与模式匹配，否则前端会把最差结果标成最佳
        if data["mode"] == "vector":
            assert data["score_kind"] == "distance"
        else:
            assert data["score_kind"] == "similarity"

    def test_empty_result_gives_diagnostics(self, client):
        """空库场景必须给出排查方向，而不是只返回一个空列表。"""
        resp = client.post("/api/knowledge-base/search", json={"query": "完全不相关的内容xyz", "top_k": 3})
        assert resp.status_code == 200
        data = resp.json()["data"]
        if data["count"] == 0:
            assert data.get("diagnostics"), "空结果必须附带诊断说明"

    def test_retrieval_failure_is_a_retrieval_error(self, client, monkeypatch):
        """检索链路抛错不能被降级成 400「参数错」——它没有错误码，也没说是哪一层。"""
        from app.api import rag_chat_api
        from app.core.exceptions import ErrorCode

        async def _boom(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            raise RuntimeError("向量库炸了")

        monkeypatch.setattr(rag_chat_api, "retrieve_with_strategy", _boom)

        resp = client.post("/api/knowledge-base/search", json={"query": "任意查询", "top_k": 3})

        assert resp.status_code == 500, f"检索故障被当成了请求错误：{resp.status_code}"
        body = resp.json()
        assert body["code"] == ErrorCode.RETRIEVAL_ERROR
        assert "检索失败" in body["message"]
        assert "向量库炸了" in body["message"]


class TestEmbeddingStatusAPI:
    """向量模型连通性自检接口。

    该接口是排查「文档入库失败」的第一站，必须始终返回 200 + 结构化诊断，
    不能因为向量服务异常而变成 500（否则诊断工具本身成了故障点）。
    """

    def test_config_only_mode(self, client):
        """probe=false 只返回配置，不发起真实调用。"""
        resp = client.get("/api/knowledge-base/embedding-status?probe=false")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["source"] in ("remote", "local")
        assert "remote" in data and "local" in data
        assert data["probed"] is False
        assert data["summary"]

    def test_probe_success(self, client, monkeypatch):
        """探测成功时返回向量维度。"""
        from app.rag import indexing

        class FakeModel:
            def embed_documents(self, texts):  # noqa: ANN001, ARG002
                return [[0.1] * 1024]

        monkeypatch.setattr(indexing, "get_embedding_model", lambda: FakeModel())
        resp = client.get("/api/knowledge-base/embedding-status")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["probed"] is True
        assert data["ok"] is True
        assert data["dimension"] == 1024

    def test_probe_failure_returns_diagnostics_not_500(self, client, monkeypatch):
        """向量服务异常时必须返回 200 + ok=false，而不是 500。"""
        from app.rag import indexing

        class BrokenModel:
            def embed_documents(self, texts):  # noqa: ANN001, ARG002
                raise RuntimeError("Error code: 502")

        monkeypatch.setattr(indexing, "get_embedding_model", lambda: BrokenModel())
        resp = client.get("/api/knowledge-base/embedding-status")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["probed"] is True
        assert data["ok"] is False
        assert "502" in data["error"]
        assert "调用失败" in data["summary"]


class TestReindexAPI:
    """文档重新入库接口。

    场景：向量服务临时故障导致批量入库失败，服务恢复后一键重试，
    原始文件仍在 uploads/，无需重新上传。
    """

    @staticmethod
    def _make_failed_doc(name: str) -> int:
        """直接写库构造一条 failed 文档记录。"""
        from app.core.database import DatabaseFactory
        from app.models import Document

        with DatabaseFactory.session_scope() as session:
            doc = Document(
                file_name=name,
                file_path=f"knowledge_base/uploads/{name}",
                status="failed",
                file_size=10,
                metadata_json='{"error": "上一轮失败原因"}',
            )
            session.add(doc)
            session.flush()
            return doc.id

    def test_no_match_returns_zero(self, client):
        """没有匹配文档时返回 count=0，而不是报错。"""
        resp = client.post("/api/knowledge-base/reindex?status=no_such_status")
        assert resp.status_code == 200
        assert resp.json()["data"]["count"] == 0

    def test_rejects_non_integer_ids(self, client):
        """ids 非整数时返回 400。"""
        resp = client.post("/api/knowledge-base/reindex?ids=abc,def")
        assert resp.status_code == 400
        assert "整数" in resp.json()["message"]

    def test_reindex_resets_and_clears_error(self, client, monkeypatch):
        """failed 文档被重置为 pending，且旧失败原因被清空。"""
        from app.services import knowledge_base_service as svc

        called = {}

        def fake_ingest(ids, *a, **kw):  # noqa: ANN001
            called["ids"] = list(ids)

        monkeypatch.setattr(svc.KnowledgeBaseService, "ingest_documents", staticmethod(fake_ingest))

        doc_id = self._make_failed_doc("reindex_probe.md")
        resp = client.post(f"/api/knowledge-base/reindex?ids={doc_id}")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert doc_id in data["document_ids"]
        assert called["ids"] == [doc_id]

        detail = client.get(f"/api/knowledge-base/documents/{doc_id}").json()["data"]
        assert detail["status"] == "pending"
        assert "metadata" not in detail or not detail.get("metadata")  # 旧失败原因已清空
        assert detail["message"] == "等待处理"


class TestModelEndpointsAPI:
    """MaaS 模型服务化清单与连通性探测。"""

    def test_endpoint_inventory_covers_four_kinds(self, client):
        """清单覆盖文本 / 视觉 / 向量 / 稀疏索引四类服务，且不泄露密钥。"""
        resp = client.get("/api/models/endpoints")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert {e["kind"] for e in data} == {"text", "vision", "embedding", "sparse"}
        for e in data:
            assert {"kind", "name", "model", "base", "available", "has_key"} <= set(e)
            assert "key" not in e, "响应不得包含 API Key 本身"

    def test_unknown_kind_returns_404(self, client):
        resp = client.post("/api/models/endpoints/nope/probe")
        assert resp.status_code == 404
        assert "未知的服务类型" in resp.json()["message"]

    def test_probe_unconfigured_short_circuits(self, client, monkeypatch):
        """未配置地址时直接返回 unconfigured，不发起网络请求。"""
        from app.api import model_api

        monkeypatch.setattr(
            model_api,
            "sparse_settings",
            lambda: {"provider": "company_internal", "base": "", "key": "", "model": "", "available": False},
        )
        resp = client.post("/api/models/endpoints/sparse/probe")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["ok"] is False
        assert data["level"] == "unconfigured"

    def test_probe_connection_failure_returns_down_not_500(self, client, monkeypatch):
        """连接失败必须返回 200 + level=down —— 诊断接口自身不应成为故障点。"""
        from app.api import model_api

        class BoomClient:
            def __init__(self, **kwargs):  # noqa: ANN003
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):  # noqa: ANN002
                return False

            async def get(self, *args, **kwargs):  # noqa: ANN002, ANN003
                raise RuntimeError("connection refused")

        monkeypatch.setattr(
            model_api,
            "sparse_settings",
            lambda: {
                "provider": "company_internal",
                "base": "http://127.0.0.1:1",
                "key": "",
                "model": "m",
                "available": True,
            },
        )
        from app.core import http_client

        monkeypatch.setattr(http_client, "_client_for_loop", lambda: BoomClient())

        resp = client.post("/api/models/endpoints/sparse/probe")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["ok"] is False
        assert data["level"] == "down"
        assert "connection refused" in data["error"]


class TestDatasetAPI:
    """数据集（训练集 / 评测集 / 问答对共用一套结构）。"""

    def test_kinds(self, client):
        kinds = client.get("/api/datasets/kinds").json()["data"]
        assert {k["kind"] for k in kinds} == {"train", "eval", "qa"}

    def test_invalid_kind_rejected(self, client):
        resp = client.post("/api/datasets", json={"name": "x", "kind": "bad"})
        assert resp.status_code == 400
        assert "未知的数据集类型" in resp.json()["message"]

    def test_create_and_import_samples(self, client):
        """导入时应跳过空白样本，并正确回写样本数。"""
        ds = client.post("/api/datasets", json={"name": "测试评测集", "kind": "eval"}).json()["data"]
        dsid = ds["id"]
        assert ds["kind_name"] == "评测数据集"

        resp = client.post(
            f"/api/datasets/{dsid}/samples",
            json={
                "samples": [
                    {"input": "问题一", "output": "答案一", "tags": ["t"]},
                    {"input": "", "output": ""},  # 空样本应被跳过
                    {"input": "问题二", "output": "答案二"},
                ]
            },
        )
        assert resp.status_code == 200
        assert resp.json()["data"] == {"added": 2, "total": 2}

        listing = client.get(f"/api/datasets/{dsid}/samples").json()["data"]
        assert listing["total"] == 2

        # 删除一条后样本数应同步
        sid = listing["items"][0]["id"]
        assert client.delete(f"/api/datasets/{dsid}/samples/{sid}").json()["data"]["total"] == 1

        export = client.get(f"/api/datasets/{dsid}/export").json()["data"]
        assert len(export["samples"]) == 1
        assert export["dataset"]["name"] == "测试评测集"

        assert client.delete(f"/api/datasets/{dsid}").status_code == 200
        assert client.get(f"/api/datasets/{dsid}").status_code == 404

    def test_update_sample_writes_back(self, client):
        """编辑问答对：只改传了的字段；答案变动要刷新答案时间与状态。"""
        dsid = client.post("/api/datasets", json={"name": "编辑探针", "kind": "qa"}).json()["data"]["id"]
        client.post(
            f"/api/datasets/{dsid}/samples",
            json={"samples": [{"input": "原问题", "output": "原答案"}]},
        )
        sid = client.get(f"/api/datasets/{dsid}/samples").json()["data"]["items"][0]["id"]
        before = client.get(f"/api/datasets/{dsid}/samples").json()["data"]["items"][0]
        assert before["status"] == "success"

        # 只改答案：问题不能被顺手清空
        resp = client.put(f"/api/datasets/{dsid}/samples/{sid}", json={"output": "新答案"})
        assert resp.status_code == 200
        d = resp.json()["data"]
        assert d["input"] == "原问题"
        assert d["output"] == "新答案"
        assert d["answer_updated_at"]
        assert d["status"] == "success"

        # 只改问题：答案与答案时间保持不变
        d2 = client.put(f"/api/datasets/{dsid}/samples/{sid}", json={"input": "新问题"}).json()["data"]
        assert d2["output"] == "新答案"
        assert d2["answer_updated_at"] == d["answer_updated_at"]

        # 清空答案：状态回落到「问题」，答案时间一并清掉
        d3 = client.put(f"/api/datasets/{dsid}/samples/{sid}", json={"output": ""}).json()["data"]
        assert d3["output"] == ""
        assert d3["status"] == "question"
        assert d3["answer_updated_at"] is None

        # 显式传 status 时以它为准（生成失败这类情形）
        d4 = client.put(f"/api/datasets/{dsid}/samples/{sid}", json={"status": "failed"}).json()["data"]
        assert d4["status"] == "failed"

        # 非法状态值要被拦住，跨数据集更新要 404
        assert client.put(f"/api/datasets/{dsid}/samples/{sid}", json={"status": "enabled"}).status_code == 422
        assert client.put(f"/api/datasets/{dsid + 999}/samples/{sid}", json={"output": "x"}).status_code == 404

        assert client.delete(f"/api/datasets/{dsid}").status_code == 200

    def test_upload_saves_original_and_download_works(self, client):
        """第 217 轮：上传要真的保存原件并解析出文本，下载要真的能下载。

        以前只登记文件名与大小，原件不在磁盘上 —— 「下载」只能是一句提示。
        手输名字登记的老记录没有原件，必须如实报「不存在」，不能编一个文件。
        """
        raw = "这是一份中文原件。\n甲方与乙方约定交付日期与验收标准。\n".encode("utf-8")
        r = client.post(
            "/api/analysis/files/upload",
            files={"files": ("原件.txt", raw, "text/plain")},
            data={"task_name": "上传任务", "tag_ids": "[]"},
        )
        assert r.status_code == 200, r.text[:200]
        d = r.json()["data"]["items"][0]
        assert d["has_original"] is True
        assert d["parsed_chars"] > 0, "没有从原件解析出文本"
        assert d["source_text"] == "本地上传"

        one = [
            x for x in client.get("/api/analysis/files?limit=500").json()["data"]["items"]
            if x["id"] == d["id"]
        ][0]
        assert one["has_original"] is True
        assert one["parsed_chars"] == d["parsed_chars"]

        dl = client.get(f"/api/analysis/files/{d['id']}/download")
        assert dl.status_code == 200
        assert dl.content == raw, "下载到的不是原件字节"

        old = client.post("/api/analysis/files", json={"file_name": "手输.txt"}).json()["data"]
        assert client.get(f"/api/analysis/files/{old['id']}/download").status_code == 404, \
            "没有原件的记录不该假装能下载"
        client.delete(f"/api/analysis/files/{d['id']}")
        client.delete(f"/api/analysis/files/{old['id']}")

    def test_parsed_content_is_readable_for_view_original(self, client):
        """第 231 轮：「查看原文」就地展开的是**解析出来的正文**，不是原件字节。

        参考站实测：点开后按钮变「收起原文」，正文显示在弹窗里。所以接口只返回解析文本；
        只登记元数据的老记录返回空串（前端显示 `-`），绝不拿文件名或二进制冒充正文。
        """
        raw = "标题：搬迁方案\n第一段正文。\n第二段正文。\n".encode("utf-8")
        d = client.post(
            "/api/analysis/files/upload",
            files={"files": ("正文.txt", raw, "text/plain")},
            data={"task_name": "正文任务", "tag_ids": "[]"},
        ).json()["data"]["items"][0]
        old = None
        try:
            got = client.get(f"/api/analysis/files/{d['id']}/content")
            assert got.status_code == 200, got.text[:200]
            data = got.json()["data"]
            assert "搬迁方案" in data["content"], f"返回的不是解析正文：{data['content']!r}"
            assert data["parsed_chars"] > 0

            old = client.post("/api/analysis/files", json={"file_name": "手输.txt"}).json()["data"]
            empty = client.get(f"/api/analysis/files/{old['id']}/content").json()["data"]
            assert empty["content"] == "", "没有解析结果的记录不该编出正文"
            assert empty["parsed_chars"] == 0

            assert client.get("/api/analysis/files/999999/content").status_code == 404
        finally:
            client.delete(f"/api/analysis/files/{d['id']}")
            if old:
                client.delete(f"/api/analysis/files/{old['id']}")

    def test_training_model_registry_roundtrip(self, client):
        """训练模型只登记**配置**：状态恒为未训练，进度/GPU/耗时一律为空。

        没有训练执行器就不该有这些数 —— 界面显示「—」，不按状态编一个百分比。
        """
        r = client.post(
            "/api/training-models",
            json={
                "name": "客服小模型",
                "intro": "基于 7B 的客服微调配置",
                "dataset_name": "客服问答集",
                "base_model": "Qwen2-7B-Instruct",
                "method": "LoRA",
            },
        )
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["status"] == "untrained" and d["status_text"] == "未训练"
        assert d["task_id"].startswith("TM"), "任务 ID 没生成"
        for k in ("progress", "gpu", "eta_seconds", "elapsed_seconds"):
            assert d[k] in (None, ""), f"{k} 没有训练就不该有值"

        items = client.get("/api/training-models").json()["data"]["items"]
        assert any(x["id"] == d["id"] for x in items), "列表里没有刚建的配置"
        # 按名称过滤真的生效
        hit = client.get("/api/training-models?name=客服").json()["data"]["items"]
        assert all("客服" in x["name"] for x in hit) and hit

        c = client.post(f"/api/training-models/{d['id']}/clone", json={}).json()["data"]
        assert c["id"] != d["id"] and c["base_model"] == "Qwen2-7B-Instruct"
        assert c["status"] == "untrained", "克隆出来的应该是未训练配置"

        assert client.post("/api/training-models", json={"name": ""}).status_code == 422
        assert client.post("/api/training-models", json={"name": "x" * 26}).status_code == 422
        client.delete(f"/api/training-models/{c['id']}")
        client.delete(f"/api/training-models/{d['id']}")
        assert client.get(f"/api/training-models/{d['id']}").status_code in (404, 405)

    def test_analysis_file_task_name_and_date_filters(self, client):
        """文件管理的两个筛选（任务名称 / 创建时间范围）要真能筛。

        参考站工具条就是这两个；我们原来那个「业务」下拉是自己加的。
        """
        a = client.post(
            "/api/analysis/files",
            json={"file_name": "筛选甲.docx", "task_name": "季度翻译任务"},
        ).json()["data"]
        b = client.post(
            "/api/analysis/files",
            json={"file_name": "筛选乙.docx", "task_name": "合同审核"},
        ).json()["data"]

        def names(**params):
            q = "&".join(f"{k}={v}" for k, v in params.items())
            items = client.get(f"/api/analysis/files?limit=500&{q}").json()["data"]["items"]
            return {x["file_name"] for x in items}

        assert "筛选甲.docx" in names(task_name="季度")
        assert "筛选乙.docx" not in names(task_name="季度")

        # 创建时间：今天能查到，明天查不到（按天过滤，含当天）
        import datetime as _dt

        today = _dt.date.today().isoformat()
        tomorrow = (_dt.date.today() + _dt.timedelta(days=1)).isoformat()
        assert "筛选甲.docx" in names(created_from=today, created_to=today)
        assert "筛选甲.docx" not in names(created_from=tomorrow)

        bad = client.get("/api/analysis/files?created_from=2026/11/09")
        assert bad.status_code in (400, 422), "非法日期没有被拦下"
        client.delete(f"/api/analysis/files/{a['id']}")
        client.delete(f"/api/analysis/files/{b['id']}")

    def test_analysis_file_edit_fields_roundtrip(self, client):
        """参考站「编辑」弹窗的四个文本字段要真能存、真能读回来。

        这四项是**人工可改的抽取结果**：只做前端弹窗、后端不收，
        点了「确定」会提示成功而什么都没变。
        """
        f = client.post("/api/analysis/files", json={"file_name": "编辑探针.docx"}).json()["data"]
        body = {
            "summary": "一封关于交付延期的邮件",
            "events": "交付延期两周",
            "persons": "张三、李四",
            "organizations": "某某科技",
        }
        r = client.put(f"/api/analysis/files/{f['id']}", json=body)
        assert r.status_code == 200
        d = r.json()["data"]
        for k, v in body.items():
            assert d[k] == v, f"{k} 没写进去"

        one = [
            x
            for x in client.get("/api/analysis/files?limit=500").json()["data"]["items"]
            if x["id"] == f["id"]
        ][0]
        for k, v in body.items():
            assert one[k] == v, f"列表里 {k} 没回带"

        # 传空串 = 清空（不是「没改」）
        client.put(f"/api/analysis/files/{f['id']}", json={"events": ""})
        one = [
            x
            for x in client.get("/api/analysis/files?limit=500").json()["data"]["items"]
            if x["id"] == f["id"]
        ][0]
        assert one["events"] == "", "传空串没有清空"
        client.delete(f"/api/analysis/files/{f['id']}")

    def test_sample_status_is_answer_generation_state(self, client):
        """问答对「状态」= 回答生成状态（参考站实测五个值），不是「启用/停用」。

        第 208 轮按猜测写成 enabled/disabled —— 参考站这一列根本不表达启停。
        """
        dsid = client.post("/api/datasets", json={"name": "状态词汇探针", "kind": "qa"}).json()["data"]["id"]
        r = client.post(
            f"/api/datasets/{dsid}/samples",
            json={"samples": [
                {"input": "有答案的问题", "output": "现成的答案"},
                {"input": "没答案的问题", "output": ""},
                {"input": "排队中的问题", "output": "", "status": "queued"},
            ]},
        )
        assert r.status_code == 200
        items = {x["input"]: x for x in client.get(f"/api/datasets/{dsid}/samples").json()["data"]["items"]}
        # 有答案 = 成功；没答案 = 问题；显式传的按显式
        assert items["有答案的问题"]["status"] == "success"
        assert items["有答案的问题"]["status_text"] == "成功"
        assert items["没答案的问题"]["status"] == "question"
        assert items["没答案的问题"]["status_text"] == "问题"
        assert items["排队中的问题"]["status"] == "queued"
        assert items["排队中的问题"]["status_text"] == "排队中"

        # 旧词汇表（enabled/disabled）必须被拒 —— 那是错的语义，别让它再进来
        bad = client.post(
            f"/api/datasets/{dsid}/samples",
            json={"samples": [{"input": "x", "output": "y", "status": "enabled"}]},
        )
        assert bad.status_code == 422, "旧的 enabled 状态没有被拦下"
        client.delete(f"/api/datasets/{dsid}")

    def test_analysis_file_source_language_and_parse(self, client):
        """「来源 / 原文件语种 / 解析详情」三列要真有数据。

        此前来源列拿 business_name 冒充（业务名不是来源），语种与解析详情只能显示「—」。
        现在：来源有真字段、语种按正文判定、解析详情读关联文档的真实状态与字符数。
        """
        a = client.post("/api/analysis/files", json={"file_name": "合同.docx"}).json()["data"]
        assert a["source"] == "local" and a["source_text"] == "本地上传"
        assert a["parse_status"] == "unparsed" and a["parse_status_text"] == "未解析"
        assert a["language"] == "" and a["language_text"] == "", "没解析过就不该有语种"

        b = client.post(
            "/api/analysis/files", json={"file_name": "b.pdf", "source": "url"}
        ).json()["data"]
        assert b["source_text"] == "链接导入"

        bad = client.post("/api/analysis/files", json={"file_name": "c.txt", "source": "ftp"})
        assert bad.status_code == 422, "非法来源没有被拦下"

        kb = client.post(
            "/api/knowledge-base/bases", json={"name": "来源语种探针"}
        ).json()["data"]
        from app.core.database import DatabaseFactory
        from app.models import Document

        content = "这是一份中文合同。甲方与乙方约定交付日期与验收标准，逾期按日计违约金。"
        with DatabaseFactory.session_scope() as session:
            # 解析事实（字数 / 语种）由入库流程写进 metadata —— 这里照同一形状造一份，
            # 验的是「列表能不能把解析结果如实显示出来」。
            doc = Document(
                knowledge_base_id=kb["id"],
                file_name="合同.docx",
                content=None,
                status="completed",
                chunk_count=2,
                metadata_json='{"source_chars": %d, "language": "zh"}' % len(content),
            )
            session.add(doc)
            session.flush()
            did = doc.id
        r = client.post(
            f"/api/analysis/files/{a['id']}/link-kb",
            json={"knowledge_base_id": kb["id"], "document_id": did},
        )
        assert r.status_code == 200
        one = [
            f
            for f in client.get("/api/analysis/files?limit=500").json()["data"]["items"]
            if f["id"] == a["id"]
        ][0]
        assert one["language"] == "zh" and one["language_text"] == "中文"
        assert one["parse_status"] == "completed" and one["parse_status_text"] == "解析完成"
        assert one["parsed_chars"] == len(content), "解析字符数不是解析时记下的源文本字数"
        assert one["chunk_count"] == 2
        client.delete(f"/api/analysis/files/{a['id']}")
        client.delete(f"/api/analysis/files/{b['id']}")
        client.delete(f"/api/knowledge-base/bases/{kb['id']}")

    def test_sample_source_and_status_roundtrip(self, client):
        """问答对表的四列（来源方式 / 具体来源 / 状态 / 答案更新时间）要真有数据。

        此前这四列在界面上只能显示「—」——因为样本表根本没有这些字段。
        """
        dsid = client.post("/api/datasets", json={"name": "来源列探针", "kind": "qa"}).json()["data"]["id"]
        r = client.post(
            f"/api/datasets/{dsid}/samples",
            json={"samples": [
                {"input": "带来源的问题", "output": "答案",
                 "source_type": "conversation", "source_ref": "会话 #12", "status": "failed"},
                {"input": "默认来源的问题", "output": ""},
            ]},
        )
        assert r.status_code == 200
        items = client.get(f"/api/datasets/{dsid}/samples").json()["data"]["items"]
        by_q = {x["input"]: x for x in items}
        first = by_q["带来源的问题"]
        assert first["source_type"] == "conversation"
        assert first["source_type_text"] == "对话提取"
        assert first["source_ref"] == "会话 #12"
        assert first["status"] == "failed" and first["status_text"] == "失败"
        assert first["answer_updated_at"], "导入时带答案的样本应有答案时间"

        second = by_q["默认来源的问题"]
        assert second["source_type"] == "manual" and second["source_type_text"] == "手动添加"
        # 第 213 轮：状态 = 回答生成状态。没答案 = 问题（不是「启用」）。
        assert second["status"] == "question" and second["status_text"] == "问题"
        assert second["answer_updated_at"] in (None, ""), "没答案的样本不该有答案时间"

        # 非法来源方式被拦下（前端下拉只给三个值，接口也要守住）
        bad = client.post(
            f"/api/datasets/{dsid}/samples",
            json={"samples": [{"input": "x", "output": "y", "source_type": "whatever"}]},
        )
        assert bad.status_code == 422
        client.delete(f"/api/datasets/{dsid}")

    def test_kb_source_type_is_the_reference_column(self, client):
        """知识库「类型」列 = **来源类型**（参考站实测四行都是「本地文件」）。

        我们前端原先读 `k.kb_type`，后端根本没有这个字段，于是回落成自造的「默认/自建」——
        界面上有值、语义是错的，比显示「—」更难发现。
        """
        kb = client.post("/api/knowledge-base/bases", json={"name": "类型列探针"}).json()["data"]
        assert kb["source"] == "local"
        assert kb["source_text"] == "本地文件"
        one = [
            k
            for k in client.get("/api/knowledge-base/bases").json()["data"]["items"]
            if k["id"] == kb["id"]
        ][0]
        assert one["source_text"] == "本地文件", "列表里没回带来源类型"
        client.delete(f"/api/knowledge-base/bases/{kb['id']}")

    def test_kb_index_question_mode_roundtrip(self, client):
        """「生成段落索引问题」存的是三值枚举，创建能落库、更新能改、非法值被拒。

        参考站的这一组开关（全文摘要 / 分段摘要）会改变「AI 生成候选问题」的提问方式，
        所以它不能只是弹窗里的一个装饰。
        """
        created = client.post(
            "/api/knowledge-base/bases",
            json={"name": "索引问题模式探针", "index_question_mode": "segment"},
        ).json()["data"]
        assert created["index_question_mode"] == "segment"
        kid = created["id"]
        assert client.get("/api/knowledge-base/bases").json()["data"]["items"] is not None
        one = [k for k in client.get("/api/knowledge-base/bases").json()["data"]["items"] if k["id"] == kid][0]
        assert one["index_question_mode"] == "segment", "列表里没回带模式"

        r = client.put(f"/api/knowledge-base/bases/{kid}", json={"index_question_mode": "full"})
        assert r.json()["data"]["index_question_mode"] == "full"

        bad = client.put(f"/api/knowledge-base/bases/{kid}", json={"index_question_mode": "whatever"})
        assert bad.status_code == 422, "非法的模式值没有被拦下"
        client.delete(f"/api/knowledge-base/bases/{kid}")

    def test_generate_answers_validates_before_calling_the_model(self, client):
        """「生成答案」先校验入参：空列表 422、样本不存在 404。

        这两条都**不该走到模型调用**——校验排在前面，才有资格谈「单条失败不影响其它条」。
        真正的模型调用不进单测（会打网络），只在真服务上验过。
        """
        r = client.post("/api/datasets/answers/generate", json={"sample_ids": []})
        assert r.status_code == 422, "空 sample_ids 没被拦下"
        r = client.post("/api/datasets/answers/generate", json={"sample_ids": [999999]})
        assert r.status_code == 404, "样本不存在时应报 404，而不是去调模型"

    def test_import_limit_enforced(self, client):
        dsid = client.post("/api/datasets", json={"name": "大集", "kind": "qa"}).json()["data"]["id"]
        resp = client.post(
            f"/api/datasets/{dsid}/samples",
            json={"samples": [{"input": f"q{i}", "output": "a"} for i in range(600)]},
        )
        assert resp.status_code == 400
        assert "最多导入" in resp.json()["message"]
        client.delete(f"/api/datasets/{dsid}")


class TestApiKeyAPI:
    """API 密钥：明文只在创建时返回一次。"""

    def test_create_returns_plaintext_once(self, client):
        resp = client.post("/api/apikeys", json={"name": "测试密钥", "quota": 100})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["key"].startswith("sk-"), "创建时必须返回一次明文密钥"
        assert data["key_prefix"].endswith("…"), "前缀应做脱敏处理"
        assert data["quota"] == 100

        # 列表与详情都不得再返回明文
        listing = client.get("/api/apikeys").json()["data"]
        target = next(k for k in listing if k["id"] == data["id"])
        assert "key" not in target

        assert client.delete(f"/api/apikeys/{data['id']}").status_code == 200
        assert client.put(f"/api/apikeys/{data['id']}", json={"enabled": False}).status_code == 404

    def test_unique_hash(self, client):
        """两次创建必须产生不同的密钥。"""
        a = client.post("/api/apikeys", json={"name": "a"}).json()["data"]
        b = client.post("/api/apikeys", json={"name": "b"}).json()["data"]
        assert a["key"] != b["key"]
        client.delete(f"/api/apikeys/{a['id']}")
        client.delete(f"/api/apikeys/{b['id']}")


class TestModelEvalAPI:
    """模型评测任务。"""

    def test_metrics(self, client):
        keys = {m["key"] for m in client.get("/api/model-eval/metrics").json()["data"]}
        assert {"accuracy", "keyword_hit", "latency"} <= keys

    def test_requires_eval_dataset(self, client):
        """用 train 类型的数据集建评测任务应被拒绝——类型混用是常见误操作。"""
        train_id = client.post("/api/datasets", json={"name": "训练集", "kind": "train"}).json()["data"]["id"]
        resp = client.post(
            "/api/model-eval/tasks",
            json={"name": "x", "dataset_id": train_id, "models": ["m"], "metrics": ["keyword_hit"]},
        )
        assert resp.status_code == 400
        assert "eval" in resp.json()["message"]
        client.delete(f"/api/datasets/{train_id}")

    def test_unknown_metric_rejected(self, client):
        dsid = client.post("/api/datasets", json={"name": "评测集", "kind": "eval"}).json()["data"]["id"]
        resp = client.post(
            "/api/model-eval/tasks",
            json={"name": "x", "dataset_id": dsid, "models": ["m"], "metrics": ["no_such"]},
        )
        assert resp.status_code == 400
        assert "未知的评测指标" in resp.json()["message"]
        client.delete(f"/api/datasets/{dsid}")

    def test_task_not_found(self, client):
        assert client.get("/api/model-eval/tasks/999999").status_code == 404


class TestPresentationAPI:
    """演示文稿。"""

    def test_themes(self, client):
        themes = client.get("/api/ppt/themes").json()["data"]
        assert themes and all({"key", "name"} <= set(t) for t in themes)

    def test_generate_rejects_bad_theme(self, client):
        resp = client.post("/api/ppt/generate", json={"topic": "测试", "theme": "no_such_theme"})
        assert resp.status_code == 400
        assert "未知的主题" in resp.json()["message"]

    def test_export_not_found(self, client):
        assert client.get("/api/ppt/999999/export").status_code == 404


class TestUserAdminAPI:
    """用户与权限管理。"""

    def test_list_and_roles(self, client):
        users = client.get("/api/users").json()["data"]
        assert users, "至少应存在默认管理员"
        assert all("hashed_password" not in u for u in users), "响应不得包含密码哈希"
        roles = client.get("/api/users/roles").json()["data"]
        assert isinstance(roles, list)

    def test_create_duplicate_username_rejected(self, client):
        client.post("/api/users", json={"username": "dup_user", "password": "secret123"})
        resp = client.post("/api/users", json={"username": "dup_user", "password": "secret123"})
        assert resp.status_code == 400
        assert "已存在" in resp.json()["message"]

    def test_last_admin_protected(self, client):
        """不能删除或降级最后一个启用的管理员，否则系统会无人可管。"""
        users = client.get("/api/users").json()["data"]
        admins = [u for u in users if u["is_admin"] and u["is_active"]]
        if len(admins) != 1:
            pytest.skip("当前管理员数量不为 1，跳过该保护逻辑验证")
        admin_id = admins[0]["id"]
        assert client.delete(f"/api/users/{admin_id}").status_code == 400
        assert client.put(f"/api/users/{admin_id}", json={"is_admin": False}).status_code == 400


class TestWorkflowCanvasAPI:
    """工作流画布：节点类型、持久化、版本递增、执行。"""

    WF = {
        "id": "wf_canvas_test",
        "name": "画布测试流",
        "description": "验证持久化与版本",
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "name": "开始", "config": {}},
            {"id": "kb", "type": "knowledge", "name": "检索", "config": {"top_k": "5"}},
            {"id": "end", "type": "end", "name": "结束", "config": {}},
        ],
        "edges": [{"from": "start", "to": "kb"}, {"from": "kb", "to": "end"}],
    }

    def test_node_types_cover_canvas_palette(self, client):
        """节点类型须自带字段定义，前端据此生成属性面板。"""
        data = client.get("/api/workflows/node-types").json()["data"]
        types = {t["type"] for t in data}
        assert {"start", "agent", "knowledge", "tool", "condition", "review", "end"} <= types
        # 「代码执行」**故意不在调色板上**：引擎不执行用户提交的任意 Python，
        # 留着它就是一句做不到的承诺（卡片写着「运行 Python 片段」，跑起来什么都不做）。
        assert "code" not in types, "调色板仍在提供引擎不会执行的「代码执行」节点"
        for t in data:
            assert {"type", "name", "color", "fields"} <= set(t)
            for f in t["fields"]:
                assert {"key", "label", "type"} <= set(f)

    def test_review_node_has_a_palette_entry(self, client):
        """引擎里有 review 类型、内置示例也在用，调色板里就必须能拖出来。

        此前它只存在于引擎的节点工厂里：示例工作流打开能看到这个节点，
        用户想自己加一个却找不到入口——「接口在、入口不在」。
        """
        data = client.get("/api/workflows/node-types").json()["data"]
        review = next((t for t in data if t["type"] == "review"), None)
        assert review is not None, "调色板缺少「人工审核」节点"
        keys = {f["key"] for f in review["fields"]}
        assert "auto_pass" in keys, "没有 auto_pass，needs_review 条件就没有判据可改"

    def test_condition_field_options_come_from_the_engine(self, client):
        """条件分支节点的选项必须与引擎认识的条件完全一致。

        前端/节点定义里另抄一份清单，迟早与引擎分叉成「界面能选、引擎不认」——
        用户选了「is_technical」，引擎一律按「成立」处理，等于没有分支。
        """
        data = client.get("/api/workflows/node-types").json()["data"]
        cond = next(t for t in data if t["type"] == "condition")
        field = next(f for f in cond["fields"] if f["key"] == "expression")
        assert field["type"] == "select", "自由填写的条件名无法校验，必须做成下拉"
        from app.workflows import LangGraphEngine

        assert [o["value"] for o in field["options"]] == [
            c["key"] for c in LangGraphEngine.known_conditions()
        ]

    def test_create_then_load_for_canvas(self, client):
        """画布加载需要完整的 entry/nodes/edges。"""
        resp = client.post("/api/workflows", json=self.WF)
        assert resp.status_code == 200
        assert resp.json()["data"]["version"] == 1

        detail = client.get("/api/workflows/wf_canvas_test").json()["data"]
        assert detail["entry"] == "start"
        assert [n["id"] for n in detail["nodes"]] == ["start", "kb", "end"]
        assert [(e["from"], e["to"]) for e in detail["edges"]] == [("start", "kb"), ("kb", "end")]
        # 节点配置必须原样保留，否则画布上的参数会丢
        assert detail["nodes"][1]["config"]["top_k"] == "5"

        assert client.delete("/api/workflows/wf_canvas_test").status_code == 200

    def test_save_increments_version(self, client):
        """同一 ID 重复保存视为更新，版本号递增便于追溯改动。"""
        client.post("/api/workflows", json=self.WF)
        updated = dict(self.WF)
        updated["name"] = "画布测试流 v2"
        resp = client.put("/api/workflows/wf_canvas_test", json=updated)
        assert resp.status_code == 200
        assert resp.json()["data"]["version"] == 2
        assert resp.json()["data"]["name"] == "画布测试流 v2"
        client.delete("/api/workflows/wf_canvas_test")

    def test_execute_after_engine_reset(self, client):
        """重启后引擎为空，执行时应能从数据库还原定义而不是误报不存在。"""
        from app.api import workflow_api

        client.post("/api/workflows", json=self.WF)
        # 模拟进程重启：清空引擎中的工作流
        engine = workflow_api.get_langgraph_engine()
        if hasattr(engine, "workflows"):
            engine.workflows.pop("wf_canvas_test", None)

        resp = client.post("/api/workflows/wf_canvas_test/execute", json={"inputs": {"query": "x"}})
        assert resp.status_code == 200, "应从数据库还原定义后成功执行"
        client.delete("/api/workflows/wf_canvas_test")

    def test_delete_then_404(self, client):
        client.post("/api/workflows", json=self.WF)
        assert client.delete("/api/workflows/wf_canvas_test").status_code == 200
        assert client.get("/api/workflows/wf_canvas_test").status_code == 404
        assert client.delete("/api/workflows/wf_canvas_test").status_code == 404


class TestJsonArrayParsing:
    """JSON 数组解析：回归「用 parse_json 解析数组会被静默丢成空」的缺陷。

    parse_json 只接受 dict，遇到数组返回空字典。事件流、样本标签、
    模型列表这类字段存的就是数组，用错解析器会表现为「数据不存在」，
    极难排查——因为 JSON 明明写在库里。
    """

    def test_array_parser_handles_list(self):
        from app.models.base import parse_json_array

        assert parse_json_array("[1, 2, 3]") == [1, 2, 3]
        assert parse_json_array('[{"a": 1}]') == [{"a": 1}]

    def test_array_parser_rejects_non_list(self):
        from app.models.base import parse_json_array

        assert parse_json_array('{"a": 1}') == []  # 对象不是数组
        assert parse_json_array("not json") == []
        assert parse_json_array("") == []
        assert parse_json_array(None) == []

    def test_object_parser_rejects_list(self):
        """反向验证：parse_json 遇到数组确实返回空字典（这是原缺陷的根源）。"""
        from app.models.base import parse_json

        assert parse_json("[1, 2, 3]") == {}

    def test_model_array_fields_survive_roundtrip(self, client):
        """模型的数组字段必须能正确序列化后再读回。"""
        # 数据集样本标签
        dsid = client.post("/api/datasets", json={"name": "数组字段验证", "kind": "qa"}).json()["data"]["id"]
        client.post(
            f"/api/datasets/{dsid}/samples",
            json={"samples": [{"input": "q", "output": "a", "tags": ["标签一", "标签二"]}]},
        )
        sample = client.get(f"/api/datasets/{dsid}/samples").json()["data"]["items"][0]
        assert sample["tags"] == ["标签一", "标签二"], "标签数组不应被丢成空"
        client.delete(f"/api/datasets/{dsid}")


@pytest.mark.usefixtures("scripted_runtime")
class TestRunPersistence:
    """运行记录持久化：重启后仍能回溯历史。

    同样用脚本模型——「记录能不能持久化」与「哪个模型跑的」无关。
    """

    def test_run_survives_registry_clear(self, client):
        """清空内存登记表（模拟重启）后，运行记录仍可从数据库读回。"""
        from app.api.runtime_api import get_runtime

        resp = client.post(
            "/api/runtime/run",
            json={"task": "持久化验证任务", "strategy": "react", "max_steps": 2},
        )
        assert resp.status_code == 200
        run_id = resp.json()["run_id"]

        # 内存中可查
        assert client.get(f"/api/runtime/runs/{run_id}").status_code == 200

        # 模拟重启
        runtime = get_runtime()
        runtime.registry.clear()

        detail = client.get(f"/api/runtime/runs/{run_id}")
        assert detail.status_code == 200, "清空内存后应从数据库还原"
        data = detail.json()
        assert data["task"] == "持久化验证任务"
        assert data["status"] in ("succeeded", "failed", "max_steps")
        assert data["event_count"] > 0, "事件流必须一并还原（曾因解析器不匹配丢成 0）"

        trace = client.get(f"/api/runtime/runs/{run_id}/trace").json()
        assert trace.get("span_count", 0) > 0, "链路追踪应可从数据库还原"

    def test_history_appears_in_list(self, client):
        """列表应同时包含内存与数据库中的历史记录。"""
        from app.api.runtime_api import get_runtime

        client.post("/api/runtime/run", json={"task": "列表历史验证", "strategy": "react", "max_steps": 1})
        get_runtime().registry.clear()

        runs = client.get("/api/runtime/runs?limit=20").json()["runs"]
        assert any(r["task"] == "列表历史验证" for r in runs), "历史运行应出现在列表中"


class TestAnalyticsAPI:
    """用量与成本分析。"""

    def test_overview_structure(self, client):
        resp = client.get("/api/analytics/overview?days=7")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert {"summary", "trend", "by_strategy", "by_model", "pricing_note"} <= set(data)
        for key in ("runs", "tokens", "cost_usd", "success_rate", "avg_duration_ms"):
            assert key in data["summary"]

    def test_trend_fills_empty_days(self, client):
        """没有运行的日期也要返回（补 0），否则趋势图会出现断点。"""
        data = client.get("/api/analytics/overview?days=10").json()["data"]
        assert len(data["trend"]) == 10, "应返回完整的天数序列"
        dates = [d["date"] for d in data["trend"]]
        assert dates == sorted(dates), "趋势应按日期升序"
        for item in data["trend"]:
            assert {"date", "runs", "tokens", "cost_usd"} <= set(item)

    def test_days_range_validated(self, client):
        assert client.get("/api/analytics/overview?days=0").status_code == 422
        assert client.get("/api/analytics/overview?days=999").status_code == 422

    def test_pricing_list(self, client):
        items = client.get("/api/analytics/pricing").json()["data"]
        assert items, "价目表不应为空"
        for item in items:
            assert {"model", "input_per_1k", "output_per_1k"} <= set(item)

    def test_pricing_note_explains_zero_cost(self, client):
        """成本可能为 0（内网模型未收录价目），说明必须解释清楚，
        否则会被误读为「统计坏了」。"""
        note = client.get("/api/analytics/overview?days=1").json()["data"]["pricing_note"]
        assert "价目表" in note or "按 0 计" in note


class TestSchemaColumnSync:
    """给已有表补充新增列（解决老库升级时的 no such column）。"""

    def test_sync_adds_missing_column(self, tmp_path):
        """构造一个缺少某列的表，验证同步逻辑能补上。"""
        import sqlite3

        from sqlalchemy import create_engine, inspect, text

        from app.core.database import Base
        from app.models import AgentRun

        db = tmp_path / "old.db"
        # 手工建一张缺列的旧表
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE agent_runs (run_id VARCHAR(64) PRIMARY KEY, task TEXT)")
        conn.commit()
        conn.close()

        engine = create_engine(f"sqlite:///{db.as_posix()}")
        Base.metadata.create_all(engine)

        # create_all 不会补列，此时 model 列仍不存在
        before = {c["name"] for c in inspect(engine).get_columns("agent_runs")}
        assert "model" not in before, "前置条件：create_all 不修改已有表"

        # 手动执行与 DatabaseFactory._sync_missing_columns 相同的逻辑
        inspector = inspect(engine)
        existing = set(inspector.get_table_names())
        added = []
        with engine.begin() as c2:
            for table in Base.metadata.sorted_tables:
                if table.name not in existing:
                    continue
                have = {col["name"] for col in inspector.get_columns(table.name)}
                for column in table.columns:
                    if column.name in have:
                        continue
                    col_type = column.type.compile(engine.dialect)
                    c2.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}"))
                    added.append(column.name)

        after = {c["name"] for c in inspect(engine).get_columns("agent_runs")}
        assert "model" in after, "同步后应补齐 model 列"
        assert "status" in after
        assert added, "应记录补充的列名"
        assert AgentRun.__tablename__ == "agent_runs"


class TestPromptIDEAPI:
    """提示词管理（Prompt IDE）。"""

    CONTENT_V1 = "参考资料：{{context}}\n问题：{{question}}\n要求：只依据资料回答。"
    CONTENT_V2 = "参考资料：{{context}}\n问题：{{question}}\n要求：\n1. 只依据资料回答\n2. 不确定就说「资料中没有」"

    def _create(self, client, name="测试提示词"):
        return client.post(
            "/api/prompts",
            json={"name": name, "category": "问答", "content": self.CONTENT_V1, "note": "初始版本"},
        ).json()["data"]

    def test_create_parses_variables(self, client):
        """创建时应从内容中自动解析变量——前端据此生成调试表单。"""
        p = self._create(client)
        assert p["current_version"] == 1
        detail = client.get(f"/api/prompts/{p['id']}").json()["data"]
        assert detail["current"]["variables"] == ["context", "question"]
        client.delete(f"/api/prompts/{p['id']}")

    def test_version_increments_and_content_immutable(self, client):
        """版本号递增，且历史版本内容不被覆盖。"""
        p = self._create(client)
        pid = p["id"]
        v2 = client.post(f"/api/prompts/{pid}/versions", json={"content": self.CONTENT_V2, "note": "加强约束"}).json()[
            "data"
        ]
        assert v2["version"] == 2

        versions = client.get(f"/api/prompts/{pid}/versions").json()["data"]
        assert versions["current_version"] == 2
        by_no = {v["version"]: v for v in versions["items"]}
        assert by_no[1]["content"] == self.CONTENT_V1, "历史版本内容不应被覆盖"
        assert by_no[2]["content"] == self.CONTENT_V2
        client.delete(f"/api/prompts/{pid}")

    def test_diff_between_versions(self, client):
        p = self._create(client)
        pid = p["id"]
        client.post(f"/api/prompts/{pid}/versions", json={"content": self.CONTENT_V2, "note": "加强约束"})
        d = client.get(f"/api/prompts/{pid}/diff?from=1&to=2").json()["data"]
        assert d["added"] > 0, "v2 增加了内容，应统计到新增行"
        assert d["diff"], "应返回逐行 diff"
        client.delete(f"/api/prompts/{pid}")

    def test_rollback_to_old_version(self, client):
        """回滚：把当前版本切回旧版本。"""
        p = self._create(client)
        pid = p["id"]
        client.post(f"/api/prompts/{pid}/versions", json={"content": self.CONTENT_V2})
        assert client.get(f"/api/prompts/{pid}").json()["data"]["current_version"] == 2

        resp = client.post(f"/api/prompts/{pid}/versions/1/activate")
        assert resp.status_code == 200
        assert client.get(f"/api/prompts/{pid}").json()["data"]["current_version"] == 1
        client.delete(f"/api/prompts/{pid}")

    def test_debug_validates_missing_variables(self, client):
        """变量未填齐时直接拦截，不去调模型浪费一次推理。"""
        p = self._create(client)
        pid = p["id"]
        resp = client.post(f"/api/prompts/{pid}/debug", json={"values": {}})
        assert resp.status_code == 400
        message = resp.json()["message"]
        assert "context" in message and "question" in message
        client.delete(f"/api/prompts/{pid}")

    def test_activate_unknown_version_404(self, client):
        p = self._create(client)
        pid = p["id"]
        assert client.post(f"/api/prompts/{pid}/versions/99/activate").status_code == 404
        client.delete(f"/api/prompts/{pid}")

    def test_delete_removes_versions(self, client):
        p = self._create(client)
        pid = p["id"]
        client.post(f"/api/prompts/{pid}/versions", json={"content": self.CONTENT_V2})
        assert client.delete(f"/api/prompts/{pid}").status_code == 200
        assert client.get(f"/api/prompts/{pid}").status_code == 404
        assert client.get(f"/api/prompts/{pid}/versions").status_code == 404

    def test_search_and_category_filter(self, client):
        p = self._create(client, name="可搜索提示词ABC")
        d = client.get("/api/prompts?keyword=可搜索提示词").json()["data"]
        assert any(x["id"] == p["id"] for x in d["items"])
        assert "问答" in d["categories"]
        client.delete(f"/api/prompts/{p['id']}")


class TestConversationLogsAPI:
    """对话日志与标注（使用 → 评测 → 优化 闭环的入口）。"""

    @staticmethod
    def _make_conversation(client, title="日志测试会话"):
        """造一个含两轮问答、末尾一个无回答提问的会话。"""
        resp = client.post("/api/conversations", json={"title": title})
        cid = (resp.json().get("data") or resp.json()).get("id")
        for q, a in [("端口是多少", "8090"), ("支持什么格式", "pdf/txt/md")]:
            client.post(f"/api/conversations/{cid}/messages", json={"role": "user", "content": q})
            client.post(f"/api/conversations/{cid}/messages", json={"role": "assistant", "content": a})
        # 末尾悬空提问：不应被配成问答对
        client.post(f"/api/conversations/{cid}/messages", json={"role": "user", "content": "这个问题没人回答"})
        return cid

    def test_stats(self, client):
        data = client.get("/api/logs/stats").json()["data"]
        assert {"conversations", "messages", "pairable", "datasets", "samples"} <= set(data)

    def test_message_log_filters(self, client):
        cid = self._make_conversation(client)
        try:
            all_msgs = client.get("/api/logs/messages?limit=100").json()["data"]
            assert all_msgs["total"] > 0

            user_only = client.get("/api/logs/messages?role=user&limit=100").json()["data"]
            assert all(m["role"] == "user" for m in user_only["items"])

            hit = client.get("/api/logs/messages?keyword=8090&limit=100").json()["data"]
            assert any("8090" in m["content"] for m in hit["items"])
        finally:
            client.delete(f"/api/conversations/{cid}")

    def test_extract_pairs_skips_unanswered(self, client):
        """末尾没有回答的提问必须被忽略——不完整的样本没有标注价值。"""
        cid = self._make_conversation(client)
        try:
            data = client.get(f"/api/logs/{cid}/pairs").json()["data"]
            assert data["total"] == 2, "3 条 user 消息中只有 2 条有回答"
            for pair in data["pairs"]:
                assert pair["input"] and pair["output"]
                assert f"conv:{cid}" in pair["tags"], "应记录来源会话，便于追溯"
            assert len(data["messages"]) == 5
        finally:
            client.delete(f"/api/conversations/{cid}")

    def test_annotate_writes_to_dataset(self, client):
        """标注后样本必须真的进了数据集，且样本数同步。"""
        cid = self._make_conversation(client)
        ds = client.post("/api/datasets", json={"name": "标注目标集", "kind": "qa"}).json()["data"]
        try:
            pairs = client.get(f"/api/logs/{cid}/pairs").json()["data"]["pairs"]
            resp = client.post("/api/logs/annotate", json={"dataset_id": ds["id"], "items": pairs})
            assert resp.status_code == 200
            assert resp.json()["data"]["added"] == 2

            samples = client.get(f"/api/datasets/{ds['id']}/samples").json()["data"]
            assert samples["total"] == 2
            assert samples["items"][0]["tags"], "来源标签应一并写入"
        finally:
            client.delete(f"/api/datasets/{ds['id']}")
            client.delete(f"/api/conversations/{cid}")

    def test_annotate_skips_blank_items(self, client):
        ds = client.post("/api/datasets", json={"name": "空样本过滤集", "kind": "qa"}).json()["data"]
        try:
            resp = client.post(
                "/api/logs/annotate",
                json={"dataset_id": ds["id"], "items": [{"input": "", "output": ""}, {"input": "q", "output": "a"}]},
            )
            assert resp.json()["data"]["added"] == 1, "空白样本应被跳过"
        finally:
            client.delete(f"/api/datasets/{ds['id']}")

    def test_annotate_error_paths(self, client):
        ds = client.post("/api/datasets", json={"name": "异常路径集", "kind": "qa"}).json()["data"]
        try:
            assert client.post("/api/logs/annotate", json={"dataset_id": ds["id"], "items": []}).status_code == 400
            assert (
                client.post(
                    "/api/logs/annotate", json={"dataset_id": 999999, "items": [{"input": "a", "output": "b"}]}
                ).status_code
                == 404
            )
        finally:
            client.delete(f"/api/datasets/{ds['id']}")

    def test_pairs_not_found(self, client):
        assert client.get("/api/logs/999999/pairs").status_code == 404


class TestMultiKnowledgeBase:
    """多知识库：管理、文档隔离、默认库保护。"""

    def test_default_kb_autocreated(self, client):
        """首次访问应自动创建默认库，历史文档才有归属。"""
        data = client.get("/api/knowledge-base/bases").json()["data"]
        assert data["total"] >= 1
        default = [k for k in data["items"] if k["is_default"]]
        assert default, "应存在默认知识库"

    def test_create_update_delete(self, client):
        kb = client.post(
            "/api/knowledge-base/bases",
            json={"name": "测试知识库A", "description": "描述", "chunk_size": 700},
        ).json()["data"]
        assert kb["chunk_size"] == 700
        assert kb["is_default"] is False

        updated = client.put(
            f"/api/knowledge-base/bases/{kb['id']}", json={"description": "新描述", "chunk_size": 900}
        ).json()["data"]
        assert updated["chunk_size"] == 900
        assert updated["description"] == "新描述"

        assert client.delete(f"/api/knowledge-base/bases/{kb['id']}").status_code == 200
        assert client.put(f"/api/knowledge-base/bases/{kb['id']}", json={"name": "x"}).status_code == 404

    def test_duplicate_name_rejected(self, client):
        client.post("/api/knowledge-base/bases", json={"name": "重名测试库"})
        resp = client.post("/api/knowledge-base/bases", json={"name": "重名测试库"})
        assert resp.status_code == 400
        assert "已存在" in resp.json()["message"]

    def test_default_kb_cannot_be_deleted(self, client):
        """默认库被删会导致历史文档无归属，必须保护。"""
        items = client.get("/api/knowledge-base/bases").json()["data"]["items"]
        default_id = next(k["id"] for k in items if k["is_default"])
        resp = client.delete(f"/api/knowledge-base/bases/{default_id}")
        assert resp.status_code == 400
        assert "不可删除" in resp.json()["message"]

    def test_documents_filtered_by_kb(self, client):
        """文档列表按知识库隔离；不传 kb_id 返回全部。"""
        kb = client.post("/api/knowledge-base/bases", json={"name": "隔离测试库"}).json()["data"]
        try:
            only = client.get(f"/api/knowledge-base/documents?kb_id={kb['id']}").json()["data"]["items"]
            assert only == [], "新建的空库不应有文档"

            all_docs = client.get("/api/knowledge-base/documents").json()["data"]["items"]
            assert len(all_docs) >= len(only)
        finally:
            client.delete(f"/api/knowledge-base/bases/{kb['id']}")

    def test_embedding_model_switch_blocked_when_docs_exist(self, client):
        """切换向量模型会让新旧向量不可比，库内有已完成文档时必须拦住。"""
        from app.core.database import DatabaseFactory
        from app.models import Document

        kb = client.post("/api/knowledge-base/bases", json={"name": "切换限制用例库"}).json()["data"]
        try:
            with DatabaseFactory.session_scope() as s:
                s.add(Document(file_name="a.md", knowledge_base_id=kb["id"], status="completed", chunk_count=3))

            resp = client.put(
                f"/api/knowledge-base/bases/{kb['id']}", json={"embedding_model": "BAAI/bge-base-zh-v1.5"}
            )
            assert resp.status_code == 400
            assert "不可比" in resp.json()["message"]

            # 清空后可切换
            with DatabaseFactory.session_scope() as s:
                s.query(Document).filter(Document.knowledge_base_id == kb["id"]).delete()
            ok = client.put(f"/api/knowledge-base/bases/{kb['id']}", json={"embedding_model": "BAAI/bge-base-zh-v1.5"})
            assert ok.status_code == 200
            assert ok.json()["data"]["embedding_model"] == "BAAI/bge-base-zh-v1.5"
        finally:
            with DatabaseFactory.session_scope() as s:
                s.query(Document).filter(Document.knowledge_base_id == kb["id"]).delete()
            client.delete(f"/api/knowledge-base/bases/{kb['id']}")

    def test_bases_expose_model_and_dimension(self, client):
        """列表要能看出每个库用哪个模型、多少维——维度不同不能共用集合。"""
        data = client.get("/api/knowledge-base/bases").json()["data"]
        assert data["items"]
        for kb in data["items"]:
            assert "embedding_model_effective" in kb
            assert "embedding_dimension" in kb
            assert "embedding_follows_global" in kb

    def test_bases_report_char_count_from_document_content(self, client):
        """列表里的字符数必须按文档内容实测（第 151 轮）。

        参照图的知识库列表有「字符数」列，但接口原先只有 doc_count。
        汇总口径：``length(content)`` 求和，软删除的文档不算——
        回收站里的内容不占检索面，算进去会让两个人看到不同的「库有多大」。
        """
        from app.core.database import DatabaseFactory
        from app.models import Document
        from app.utils.helpers import utc_now

        kb = client.post("/api/knowledge-base/bases", json={"name": "字符数测试库"}).json()["data"]
        try:
            with DatabaseFactory.session_scope() as s:
                s.add(Document(file_name="a.txt", knowledge_base_id=kb["id"], status="completed", content="abc"))
                s.add(Document(file_name="b.txt", knowledge_base_id=kb["id"], status="completed", content="你好"))
                s.add(
                    Document(
                        file_name="c.txt",
                        knowledge_base_id=kb["id"],
                        status="completed",
                        content="已删除的内容",
                        deleted_at=utc_now(),
                    )
                )
            item = next(
                k
                for k in client.get("/api/knowledge-base/bases").json()["data"]["items"]
                if k["id"] == kb["id"]
            )
            assert item["char_count"] == 5, (
                f"字符数不是未删除文档的内容长度之和：{item['char_count']}"
            )
        finally:
            with DatabaseFactory.session_scope() as s:
                s.query(Document).filter(Document.knowledge_base_id == kb["id"]).delete()
            client.delete(f"/api/knowledge-base/bases/{kb['id']}")

    def test_orphan_documents_count_toward_the_default_base(self, client):
        """历史文档没有归属字段，界面上把它们算作默认库的一员。

        列表要为默认库显示字符数；若漏掉无主文档，默认库会显示得比实际小。
        """
        from app.core.database import DatabaseFactory
        from app.models import Document

        def default_chars() -> int:
            items = client.get("/api/knowledge-base/bases").json()["data"]["items"]
            return next(k["char_count"] for k in items if k["is_default"])

        before = default_chars()
        with DatabaseFactory.session_scope() as s:
            s.add(Document(file_name="无主文档.txt", knowledge_base_id=None, status="completed", content="abcde"))
        try:
            assert default_chars() == before + 5, "无归属文档没有被算进默认库的字符数"
        finally:
            with DatabaseFactory.session_scope() as s:
                s.query(Document).filter(
                    Document.file_name == "无主文档.txt",
                    Document.knowledge_base_id.is_(None),
                ).delete()

    def test_collection_isolated_per_kb(self):
        """向量集合按知识库隔离——不同模型维度不同，混用会直接报错。"""
        import ast
        from pathlib import Path

        # indexing 顶层 import torch，测试环境可能未装，因此只做静态校验：
        # 确认集合名确实带了 kb_id，且默认库沿用历史名（既有数据无需迁移）
        src = Path("app/rag/indexing.py").read_text(encoding="utf-8")
        assert "def collection_name_for" in src
        assert 'return "aihub"' in src
        assert "aihub_kb_{kb_id}" in src
        ast.parse(src)  # 语法有效

        ns = {"Optional": __import__("typing").Optional}
        # 抽取函数体单独执行，避免触发模块级 torch 导入
        tree = ast.parse(src)
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "collection_name_for")
        module = ast.Module(body=[fn], type_ignores=[])
        exec(compile(module, "<collection_name_for>", "exec"), ns)
        f = ns["collection_name_for"]
        assert f(None) == "aihub"
        assert f(1) == "aihub"
        assert f(2) == "aihub_kb_2"
        assert f(7) == "aihub_kb_7"

    def test_retrieval_accepts_kb_id(self, client):
        """检索调试接口应接受 kb_id 参数（按库检索）。

        只做静态校验：实际调用会加载向量模型，而向量依赖（torch）在部分环境缺失，
        不该让「参数是否支持」这件事被环境问题掩盖。
        """
        import ast
        from pathlib import Path

        src = Path("app/api/knowledge_base_api.py").read_text(encoding="utf-8")
        tree = ast.parse(src)

        search_req = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "SearchRequest")
        fields = {
            t.target.id for t in search_req.body if isinstance(t, ast.AnnAssign) and isinstance(t.target, ast.Name)
        }
        assert "kb_id" in fields, "检索请求应支持 kb_id"

        # 调用处必须把它透传给检索函数（融合参数同样要传）
        # 检索入口要接收 kb_id——否则「限定知识库」形同虚设。
        # 只断言函数名，不锁死参数顺序：那是实现细节，
        # 之前正因为锁死了调用文本，换个函数名测试就挂。
        assert "retrieve_with_strategy(" in src
        assert "payload.kb_id" in src
        assert "payload.fusion" in src

    def test_rag_retrieval_signature_supports_kb(self):
        """检索函数应接受 kb_id，并据此选择向量集合。"""
        import ast
        from pathlib import Path

        src = Path("app/api/rag_chat_api.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        fns = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

        for name in ("retrieve_with_mode", "_vector_search", "_retrieve"):
            assert name in fns, f"缺少函数 {name}"
            args = [a.arg for a in fns[name].args.args]
            assert "kb_id" in args, f"{name} 应接受 kb_id 参数"

        # 第 792 轮：多库检索时按 id 列表逐个取集合（单库仍等价）
        assert "get_vectorstore(" in src, "应按知识库取向量集合"
        assert "_ids" in src, "多库检索没有把 id 列表落到集合选择上"

    def test_embedding_status_exposes_dimension_check(self, client):
        """向量状态要包含维度一致性——换过模型时最容易踩的坑。

        维度不符会让 Chroma 直接拒绝查询向量，而该异常在上层容易被静默降级
        成 BM25 掩盖，用户只看到「检索没结果」，想不到是换过模型。
        """
        d = client.get("/api/knowledge-base/embedding-status?probe=false&kb_id=1").json()["data"]
        assert "dimension_check" in d
        chk = d["dimension_check"]
        for key in ("stored", "current", "consistent", "count"):
            assert key in chk, f"维度检查缺少 {key}"

        if chk["count"] and chk["stored"] is not None:
            assert chk["consistent"] == (chk["stored"] == chk["current"])
        else:
            assert chk["consistent"] is True, "空库应视为一致"

    def test_dimension_mismatch_hint_is_actionable(self):
        """维度不一致时提示必须可操作，而不是只说「出错了」。"""
        from app.rag.indexing import check_dimension_consistency

        r = check_dimension_consistency(1)
        assert set(r) >= {"stored", "current", "consistent", "count", "hint"}
        if not r["consistent"]:
            assert "维" in r["hint"]
            assert "重新入库" in r["hint"] or "清空" in r["hint"], "应给出处置办法"

    def test_vector_search_warns_on_dimension_mismatch(self):
        """维度不符应升级为告警日志，不能只留 debug 级。"""
        import ast
        from pathlib import Path

        src = Path("app/api/rag_chat_api.py").read_text(encoding="utf-8")
        ast.parse(src)
        assert 'if "dimension" in msg.lower()' in src
        assert "logger.warning" in src, "维度问题应以 warning 级别暴露"

    def test_frontend_shows_dimension_warning(self):
        """前端要显示维度警告，否则用户看不到。"""
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert "dimension_check" in html
        assert "dimension_check.consistent" in html


_CHUNK_TEST_PARA = (
    "知识库平台的建设需要综合考虑文档解析、向量化、索引与检索四个环节。"
    "文档解析阶段要处理多种格式，保证正文结构不被破坏；向量化阶段要选定模型，"
    "并保证同一知识库内维度一致；索引阶段要选择合适的切分策略。"
) * 2

_CHUNK_TEST_DOC = "\n\n".join(f"## 第 {i} 章 主题{i}\n\n{_CHUNK_TEST_PARA}\n\n{_CHUNK_TEST_PARA}" for i in range(1, 5))


class TestChunkPreview:
    """分块预览：入库前先看清会被切成什么样。

    背景：此前分块参数硬编码（600/120），用户无从调整；
    更隐蔽的是清洗规则会删掉标题与正文之间的换行，导致 Markdown
    标题切分彻底失效——整篇退化成一个块，检索质量大打折扣。
    """

    DOC = _CHUNK_TEST_DOC

    def test_clean_text_keeps_newlines(self):
        """清洗必须保留换行——它是结构信息，删掉会让标题切分失效。"""
        from app.rag.indexing import clean_text

        text = "## 一、背景\n\n随着文档数量增长，查找资料的成本越来越高。"
        out = clean_text(text)
        assert "\n" in out, "换行不能被删除"
        assert "## 一、背景" in out and "随着文档数量增长" in out
        # 行内中文之间的多余空格仍应被清掉
        assert clean_text("中文  之间") == "中文之间"

    def test_heading_split_works_on_markdown(self):
        """Markdown 按标题切分应产出多个块，而不是一整坨。"""
        from langchain_core.documents import Document

        from app.rag.indexing import split_documents

        doc = Document(page_content=self.DOC, metadata={"file_ext": ".md"})
        chunks = split_documents([doc], chunk_size=300, chunk_overlap=30, strategy="heading")
        assert len(chunks) >= 4, f"应切出多块，实际 {len(chunks)}"

    def test_chunk_size_affects_count(self):
        """块大小必须真的起作用：调大 → 块变少。"""
        from langchain_core.documents import Document

        from app.rag.indexing import split_documents

        doc = Document(page_content=self.DOC, metadata={"file_ext": ".txt"})
        small = split_documents([doc], chunk_size=200, chunk_overlap=20, strategy="fixed")
        large = split_documents([doc], chunk_size=800, chunk_overlap=20, strategy="fixed")
        assert len(small) > len(large), "块大小调大后块数应减少"

    def test_overlap_normalized_below_size(self):
        """overlap 必须小于 size，否则切分器会原地打转。"""
        from app.rag.indexing import normalize_chunk_params

        size, overlap = normalize_chunk_params(300, 999)
        assert overlap < size
        assert size == 300

        size2, overlap2 = normalize_chunk_params("bad", None)
        assert size2 > 0 and overlap2 < size2

    def test_strategy_catalog(self, client):
        d = client.get("/api/knowledge-base/chunk-strategies").json()["data"]
        keys = {s["key"] for s in d["strategies"]}
        assert {"auto", "fixed", "paragraph", "heading", "sentence"} <= keys
        assert d["default_chunk_size"] > 0

    def test_preview_requires_documents(self, client):
        resp = client.post("/api/knowledge-base/chunk-preview", json={"document_ids": [999999]})
        assert resp.status_code == 404

    def test_defer_upload_marks_staged(self, client):
        """defer 上传应停在待确认，且返回值状态同步。"""
        r = client.post(
            "/api/knowledge-base/upload?defer=true",
            files={"files": ("分块测试.md", self.DOC.encode("utf-8"), "text/markdown")},
        )
        assert r.status_code == 200
        doc = r.json()["data"][0]
        assert doc["status"] == "staged", "defer 上传后应标记为 staged"
        try:
            # 预览不应改变文档状态，也不应写入向量库
            prev = client.post(
                "/api/knowledge-base/chunk-preview",
                json={
                    "document_ids": [doc["id"]],
                    "chunk_size": 300,
                    "chunk_overlap": 30,
                },
            ).json()["data"]
            assert prev["stats"]["chunk_count"] >= 1
            assert prev["chunks"], "应返回分块内容"
            assert prev["chunk_size"] == 300

            after = client.get("/api/knowledge-base/documents?kb_id=1").json()["data"]
            items = after.get("items") if isinstance(after, dict) else after
            me = [x for x in (items or []) if x["id"] == doc["id"]]
            if me:
                assert me[0]["status"] == "staged", "预览不应触发入库"
        finally:
            client.delete(f"/api/knowledge-base/documents/{doc['id']}")

    def test_preview_reports_dimension_conflict(self, client):
        """维度不一致时要给出可选处置，而不是只报错。"""
        r = client.post(
            "/api/knowledge-base/upload?defer=true",
            files={"files": ("维度测试.md", self.DOC.encode("utf-8"), "text/markdown")},
        )
        doc_id = r.json()["data"][0]["id"]
        try:
            d = client.post(
                "/api/knowledge-base/chunk-preview",
                json={
                    "document_ids": [doc_id],
                    "chunk_size": 300,
                    "chunk_overlap": 30,
                    "embedding_model": "BAAI/bge-base-zh-v1.5",
                },
            ).json()["data"]
            dim = d["dimension"]
            assert "consistent" in dim and "planned" in dim
            if not dim["consistent"]:
                assert dim["action"] == "conflict"
                assert len(dim.get("options") or []) == 3, "应给出三条出路"
        finally:
            client.delete(f"/api/knowledge-base/documents/{doc_id}")

    def test_frontend_preview_wired(self):
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        for marker in (
            "kbUploadPreview",
            "kbPvStrategy",
            "kbPvSize",
            "kbPvOverlap",
            "kbPvModel",
            "kbPreviewCommit",
            "kbPreviewCancel",
        ):
            assert marker in html, f"缺少 {marker}"


class TestRetrievalScoring:
    """检索分数可观测：拆解、归一化、融合权重。

    背景：此前只返回一个最终分，用户看不出「为什么这条排第一」；
    更隐蔽的是单点归一化会把唯一命中归零。
    """

    def test_normalize_single_hit_not_zeroed(self):
        """单点归一化不能把唯一命中归零——真实踩过的坑。

        min == max 时 min-max 归一化算出 (x - x) / 1 = 0，
        于是唯一相关的结果分数变成 0，排序与展示全部失真。
        """
        from app.retrieval.advanced_retriever import HybridRetriever

        retriever = HybridRetriever()
        docs = {"a": {"vector_score": 0.0, "bm25_score": 3.02, "lexical_score": 1.0, "content": "x", "source": "s"}}
        retriever._normalize_scores(docs)
        assert docs["a"]["bm25_score"] == 1.0, "唯一命中应视为该维度的最强信号"

    def test_normalize_multi_hit_spans_full_range(self):
        from app.retrieval.advanced_retriever import HybridRetriever

        retriever = HybridRetriever()
        docs = {
            "a": {"vector_score": 0.0, "bm25_score": 10.0, "lexical_score": 0, "content": "", "source": ""},
            "b": {"vector_score": 0.0, "bm25_score": 5.0, "lexical_score": 0, "content": "", "source": ""},
        }
        retriever._normalize_scores(docs)
        assert docs["a"]["bm25_score"] == 1.0
        assert docs["b"]["bm25_score"] == 0.0

    def test_search_returns_score_breakdown(self):
        """结果要带分数拆解，否则用户无法判断该调哪个权重。"""
        from app.retrieval.advanced_retriever import HybridRetriever

        retriever = HybridRetriever()
        retriever.build_index([("d1", "AIHUB 端口是 8090"), ("d2", "完全无关的内容")])
        results = retriever.search("端口", top_k=2)
        assert results
        meta = results[0].metadata
        for key in ("vector_score", "bm25_score", "lexical_score"):
            assert key in meta, f"拆解缺少 {key}"

    def test_search_api_accepts_fusion_params(self):
        import ast
        from pathlib import Path

        src = Path("app/api/knowledge_base_api.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        req = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "SearchRequest")
        fields = {t.target.id for t in req.body if isinstance(t, ast.AnnAssign) and isinstance(t.target, ast.Name)}
        assert "fusion" in fields, "检索请求应支持融合参数"

        fusion = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "FusionOptions")
        ffields = {t.target.id for t in fusion.body if isinstance(t, ast.AnnAssign) and isinstance(t.target, ast.Name)}
        assert {"vector_weight", "bm25_weight", "lexical_weight"} <= ffields

    def test_retrieval_result_carries_breakdown(self):
        """检索结果结构里必须保留拆解字段（此前被丢弃）。"""
        import ast
        from pathlib import Path

        src = Path("app/api/rag_chat_api.py").read_text(encoding="utf-8")
        ast.parse(src)
        assert '"breakdown"' in src
        assert "vector_distance" in src
        assert "def _explain_score" in src


class TestIndexQuestions:
    """索引问题：问题 → 精准内容 的显式映射。

    与向量检索互补——问法固定、答案明确的条目走映射，比语义召回更准。
    """

    @staticmethod
    def _add(client, question, answer, kb_id=1):
        return client.post(
            "/api/knowledge-base/index-questions",
            json={"knowledge_base_id": kb_id, "question": question, "answer": answer},
        ).json()["data"]

    def test_normalize_ignores_punctuation(self):
        """问句末尾带不带问号应视为同一个问题。"""
        from app.api.rag_chat_api import _normalize_question

        assert _normalize_question("服务端口是多少？") == _normalize_question("服务端口是多少")
        assert _normalize_question("  服务 端口 是多少 ") == _normalize_question("服务端口是多少")

    def test_crud_and_hit_count(self, client):
        item = self._add(client, "索引问题用例_端口", "默认监听 8090 端口。")
        try:
            assert item["source"] == "manual"
            assert item["hit_count"] == 0

            # 精确命中
            d = client.post(
                "/api/knowledge-base/index-questions/test",
                json={"query": "索引问题用例_端口", "kb_id": 1},
            ).json()["data"]
            assert d["count"] >= 1
            assert d["hits"][0]["hit_type"] == "index_question"
            # 走向量匹配后 exact 可能被 semantic 取代（语义命中分数更高），
            # 这里只验证「确实命中了索引问题」而不锁死具体路径
            assert d["hits"][0]["breakdown"]["match"] in ("semantic", "exact")
            assert "8090" in d["hits"][0]["content"]

            # 命中次数应累计
            listed = client.get("/api/knowledge-base/index-questions?kb_id=1").json()["data"]
            me = [x for x in listed["items"] if x["id"] == item["id"]][0]
            assert me["hit_count"] >= 1

            # 更新
            client.put(
                f"/api/knowledge-base/index-questions/{item['id']}",
                json={
                    "knowledge_base_id": 1,
                    "question": "索引问题用例_端口",
                    "answer": "改为监听 9090 端口。",
                    "enabled": True,
                },
            )
            listed2 = client.get("/api/knowledge-base/index-questions?kb_id=1").json()["data"]
            me2 = [x for x in listed2["items"] if x["id"] == item["id"]][0]
            assert "9090" in me2["answer"]
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{item['id']}")

    def test_contains_and_similar_match(self, client):
        item = self._add(client, "索引问题用例_如何启动", "执行 python -m app.main 启动。")
        try:
            # 带修饰词的问法应能命中。
            # 现在走向量语义匹配（比字面包含更宽），因此不限定 match 类型，
            # 只要命中且分数达标即可——具体走哪一路是实现细节。
            d = client.post(
                "/api/knowledge-base/index-questions/test",
                json={"query": "请问索引问题用例_如何启动呢", "kb_id": 1},
            ).json()["data"]
            assert d["count"] >= 1
            assert d["hits"][0]["breakdown"]["match"] in ("semantic", "contains", "exact")
            assert d["hits"][0]["score"] >= 0.5
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{item['id']}")

    def test_unrelated_query_not_matched(self, client):
        """不相关的问题不应误命中——宁可不命中，也不能给错答案。"""
        item = self._add(client, "索引问题用例_保修期", "保修 3 年。")
        try:
            d = client.post(
                "/api/knowledge-base/index-questions/test",
                json={"query": "今天天气怎么样", "kb_id": 1},
            ).json()["data"]
            assert d["count"] == 0
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{item['id']}")

    def test_import_parses_and_reports_bad_lines(self, client):
        created = []
        try:
            r = client.post(
                "/api/knowledge-base/index-questions/import",
                json={
                    "knowledge_base_id": 1,
                    "text": "索引导入用例甲 ||| 内容甲\n索引导入用例乙 ||| 内容乙\n这一行没有分隔符",
                },
            ).json()["data"]
            assert r["created"] == 2
            assert len(r["failed"]) == 1

            listed = client.get("/api/knowledge-base/index-questions?kb_id=1").json()["data"]
            created = [x["id"] for x in listed["items"] if x["question"].startswith("索引导入用例")]
            assert len(created) == 2
        finally:
            for i in created:
                client.delete(f"/api/knowledge-base/index-questions/{i}")

    def test_disabled_question_not_matched(self, client):
        """停用的索引问题不应参与匹配。"""
        item = self._add(client, "索引问题用例_停用", "不该被命中。")
        try:
            client.put(
                f"/api/knowledge-base/index-questions/{item['id']}",
                json={
                    "knowledge_base_id": 1,
                    "question": "索引问题用例_停用",
                    "answer": "不该被命中。",
                    "enabled": False,
                },
            )
            d = client.post(
                "/api/knowledge-base/index-questions/test",
                json={"query": "索引问题用例_停用", "kb_id": 1},
            ).json()["data"]
            assert d["count"] == 0
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{item['id']}")

    def test_frontend_page_wired(self):
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        for marker in ("indexQuestions", "iqLoad", "iqGen", "iqImport", "iqTest"):
            assert marker in html, f"缺少 {marker}"

    def test_bind_to_chunk_and_sync_answer(self, client):
        """绑定到段落时可用段落内容覆盖答案，省去手工复制。"""
        from app.core.database import DatabaseFactory
        from app.models import Document

        doc = "\n\n".join(f"## 第 {i} 章\n\n第 {i} 章的内容，用于验证段落绑定。" for i in range(1, 5))
        with DatabaseFactory.session_scope() as s:
            row = Document(
                file_name="绑定用例.md",
                knowledge_base_id=1,
                status="completed",
                content=doc,
                chunk_count=4,
                metadata_json='{"chunk_size": 100, "chunk_overlap": 10, "strategy": "heading"}',
            )
            s.add(row)
            s.flush()
            doc_id = row.id

        item = self._add(client, "绑定用例_问题", "占位内容")
        try:
            chunks = client.get(f"/api/knowledge-base/documents/{doc_id}/chunks").json()["data"]
            assert chunks["total"] >= 2, "文档应能切出多个段落"

            r = client.post(
                f"/api/knowledge-base/index-questions/{item['id']}/bind",
                json={"document_id": doc_id, "chunk_index": 1, "use_chunk_content": True},
            )
            assert r.status_code == 200
            bound = r.json()["data"]
            # 改为多绑定后，绑定关系在 links 里；首个绑定仍会同步到旧字段
            assert bound["link_count"] >= 1
            assert bound["chunk_index"] == 1

            detail = client.get(f"/api/knowledge-base/index-questions/{item['id']}").json()["data"]
            # 答案为空时用段落内容填充（原来是不管有没有都覆盖，
            # 现在改成只在空的时候填——避免覆盖用户手写的内容）
            assert detail["answer"], "绑定时应填充答案"

            # 详情要能带出绑定段落，便于核对
            detail = client.get(f"/api/knowledge-base/index-questions/{item['id']}").json()["data"]
            assert detail.get("bound_chunk")
            assert detail["bound_chunk"]["index"] == 1
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{item['id']}")
            with DatabaseFactory.session_scope() as s:
                s.query(Document).filter(Document.id == doc_id).delete()

    def test_bind_out_of_range_rejected(self, client):
        """段落序号越界要拒绝，并说明有效范围。"""
        from app.core.database import DatabaseFactory
        from app.models import Document

        with DatabaseFactory.session_scope() as s:
            row = Document(
                file_name="越界用例.md",
                knowledge_base_id=1,
                status="completed",
                content="很短的一段内容。",
                chunk_count=1,
            )
            s.add(row)
            s.flush()
            doc_id = row.id

        item = self._add(client, "越界用例_问题", "x")
        try:
            r = client.post(
                f"/api/knowledge-base/index-questions/{item['id']}/bind",
                json={"document_id": doc_id, "chunk_index": 999},
            )
            assert r.status_code == 400
            assert "超出范围" in r.json()["message"]
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{item['id']}")
            with DatabaseFactory.session_scope() as s:
                s.query(Document).filter(Document.id == doc_id).delete()

    def test_unbind_keeps_answer(self, client):
        """解绑默认保留答案——通常只是想换来源，不是想清空内容。"""
        from app.core.database import DatabaseFactory
        from app.models import Document

        with DatabaseFactory.session_scope() as s:
            row = Document(
                file_name="解绑用例.md",
                knowledge_base_id=1,
                status="completed",
                content="解绑用例的正文内容。",
                chunk_count=1,
            )
            s.add(row)
            s.flush()
            doc_id = row.id

        item = self._add(client, "解绑用例_问题", "原始答案")
        try:
            client.post(
                f"/api/knowledge-base/index-questions/{item['id']}/bind",
                json={"document_id": doc_id, "use_chunk_content": False},
            )
            r = client.post(f"/api/knowledge-base/index-questions/{item['id']}/unbind")
            d = r.json()["data"]
            assert d["bind_type"] == "none"
            assert d["document_id"] is None
            assert d["answer"], "解绑后答案应保留"
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{item['id']}")
            with DatabaseFactory.session_scope() as s:
                s.query(Document).filter(Document.id == doc_id).delete()

    def test_toggle_and_batch_operations(self, client):
        items = [self._add(client, f"批量用例_{i}", f"内容{i}") for i in range(3)]
        ids = [x["id"] for x in items]
        try:
            # 单条切换
            r = client.post(f"/api/knowledge-base/index-questions/{ids[0]}/toggle")
            assert r.json()["data"]["enabled"] is False
            r = client.post(f"/api/knowledge-base/index-questions/{ids[0]}/toggle")
            assert r.json()["data"]["enabled"] is True

            # 批量停用
            r = client.post("/api/knowledge-base/index-questions/batch-toggle?enabled=false", json={"ids": ids})
            assert r.json()["data"]["count"] == 3
            listed = client.get("/api/knowledge-base/index-questions?kb_id=1").json()["data"]
            mine = [x for x in listed["items"] if x["id"] in ids]
            assert all(not x["enabled"] for x in mine)

            # 批量删除，不存在的 ID 应单独报告而不整体失败
            r = client.post("/api/knowledge-base/index-questions/batch-delete", json={"ids": ids + [999999]})
            d = r.json()["data"]
            assert d["count"] == 3
            assert d["missing"] == [999999]
        finally:
            for i in ids:
                client.delete(f"/api/knowledge-base/index-questions/{i}")

    def test_frontend_bind_and_batch_wired(self):
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        for marker in (
            "iqBindOpen",
            "iqUnbind",
            "iqToggle",
            "iqBatchDelete",
            "iqBatchToggle",
            "iqSelAll",
            "iqBindLoadChunks",
        ):
            assert marker in html, f"缺少 {marker}"


class TestWorkflowTemplates:
    """工作流模板：空白画布对新手不友好，给几个骨架。"""

    def test_template_catalog(self, client):
        d = client.get("/api/workflows/templates").json()["data"]
        assert d["total"] >= 5
        keys = {x["key"] for x in d["items"]}
        assert {"doc_qa", "doc_qa_review", "tool_augmented"} <= keys
        for item in d["items"]:
            assert item["node_count"] >= 3
            assert item["desc"]

    def test_template_detail(self, client):
        d = client.get("/api/workflows/templates/doc_qa").json()["data"]
        assert d["definition"]["entry"] == "start"
        assert len(d["definition"]["nodes"]) >= 3

    def test_missing_template_404(self, client):
        assert client.get("/api/workflows/templates/nonexistent").status_code == 404

    def test_create_from_template(self, client):
        import uuid

        wid = "wf_tpl_" + uuid.uuid4().hex[:6]
        try:
            r = client.post(
                "/api/workflows/from-template",
                json={"template_key": "doc_qa_review", "workflow_id": wid},
            )
            assert r.status_code == 200

            d = client.get(f"/api/workflows/{wid}").json()["data"]
            # 定义字段在顶层（不是嵌在 definition 里）
            assert d["entry"] == "start"
            assert len(d["nodes"]) >= 4
            assert len(d["edges"]) >= 3
            # 条件分支要保留。分支的载体是**节点**（两条出线＝成立/不成立），
            # 不是连线上的一个字符串——断言「有 condition 字段」曾经在
            # 模板改成节点形态后依然通过，但那个模板根本分不了流。
            routers = [n for n in d["nodes"] if n["type"] == "condition"]
            assert routers, "模板里的条件分支不应丢失"
            from app.workflows import LangGraphEngine

            known = {c["key"] for c in LangGraphEngine.known_conditions()}
            for r in routers:
                assert (r.get("config") or {}).get("expression") in known, "分支条件必须是引擎认得的那种"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_duplicate_id_rejected(self, client):
        import uuid

        wid = "wf_tpl_dup_" + uuid.uuid4().hex[:6]
        try:
            client.post("/api/workflows/from-template", json={"template_key": "doc_qa", "workflow_id": wid})
            r2 = client.post("/api/workflows/from-template", json={"template_key": "doc_qa", "workflow_id": wid})
            assert r2.status_code == 400
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_template_not_polluted_by_creation(self, client):
        """从模板创建后，模板本身不能被改动（深拷贝）。"""
        import uuid

        before = client.get("/api/workflows/templates/doc_qa").json()["data"]["definition"]["name"]
        wid = "wf_tpl_mut_" + uuid.uuid4().hex[:6]
        try:
            client.post(
                "/api/workflows/from-template",
                json={"template_key": "doc_qa", "workflow_id": wid, "name": "被改过的名字"},
            )
            after = client.get("/api/workflows/templates/doc_qa").json()["data"]["definition"]["name"]
            assert before == after, "模板不应被创建动作污染"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_frontend_template_entry(self):
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert "wfTemplateOpen" in html
        assert "wfApplyTemplate" in html
        assert "从模板" in html


class TestWorkflowBranchingTruthfulness:
    """条件分支：能看见、能配、能真的分流。

    这一组守的是「看起来有、其实没有」：条件边此前既没有界面入口，
    也永远不会走真分支（needs_review 挂在了审核节点的上游，恒为假），
    而内置示例还宣称「演示条件分支」。
    """

    def test_builtin_demo_detail_is_not_empty(self, client):
        """内置示例在清单里有，点开就必须有节点。

        回归：引擎只存 compile() 后的图，定义被丢了，于是
        ``/api/workflows/demo_qa`` 只返回 {id, name} —— 画布打开是 0 个节点。
        """
        items = client.get("/api/workflows").json()["data"]
        demo = next((w for w in items if w["id"] == "demo_qa"), None)
        assert demo is not None, "内置示例应在清单里"

        d = client.get("/api/workflows/demo_qa").json()["data"]
        assert len(d["nodes"]) >= 4, "清单里有、详情里没有节点 = 画布打开是空的"
        assert len(d["edges"]) >= 3
        assert d["entry"]
        assert d.get("description"), "内置示例详情丢了描述（画布上会显示成空）"

    def test_review_node_decides_the_branch(self, client):
        """人工审核节点的配置真的能改变走向——这是「能分流」的最小证明。"""
        from app.workflows import LangGraphEngine

        d = client.get("/api/workflows/demo_qa").json()["data"]
        routers = [n for n in d["nodes"] if n["type"] == "condition"]
        assert routers and routers[0]["config"].get("expression") == "needs_review"

        # 默认「需要人工审核」→ 走成立分支
        r1 = client.post("/api/workflows/demo_qa/execute", json={"inputs": {"query": "x"}}).json()["data"]
        assert r1["needs_review"] is True
        assert r1["current_step"] == "end_human", "needs_review 为真却没走「待人工」那条线"

        # 切成自动通过 → 必须走另一条
        body = {k: d[k] for k in ("id", "name", "description", "entry", "nodes", "edges")}
        for n in body["nodes"]:
            if n["type"] == "review":
                n["config"]["auto_pass"] = "true"
        wid = "wf_review_switch"
        body["id"] = wid
        body["name"] = "审核开关"
        assert client.post("/api/workflows", json=body).status_code == 200
        try:
            r2 = client.post(f"/api/workflows/{wid}/execute", json={"inputs": {"query": "x"}}).json()["data"]
            assert r2["needs_review"] is False
            assert r2["current_step"] == "end", "切成自动通过后仍走「待人工」，说明分支是假的"
        finally:
            client.delete(f"/api/workflows/{wid}")

        # 引擎认得两个条件，缺一个就会「选了不生效」
        assert {c["key"] for c in LangGraphEngine.known_conditions()} == {"has_error", "needs_review"}

    def test_node_failure_is_routable_not_fatal(self, client):
        """节点抛异常要落到 state.error，让 has_error 条件真的能成立。

        此前没有任何代码往 state.error 里写东西：异常直接冲出整张图，
        has_error 恒为假——那个条件边纯粹是装饰品。
        """
        from app.api import workflow_api

        engine = workflow_api.get_langgraph_engine()
        workflow_api._ensure_engine()

        def boom(state):
            raise RuntimeError("模拟节点故障")

        # 节点类型故意用引擎不认识的，免得被 _register_to_engine 的工厂覆盖掉
        engine.register_node("wf_boom_node", boom)
        wf = {
            "id": "wf_err_route",
            "name": "错误分流",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "config": {}},
                {"id": "wf_boom_node", "type": "custom_fail", "config": {}},
                {"id": "route", "type": "condition", "config": {"expression": "has_error"}},
                {"id": "handled", "type": "end", "config": {}},
                {"id": "ok", "type": "end", "config": {}},
            ],
            "edges": [
                {"from": "start", "to": "wf_boom_node"},
                {"from": "wf_boom_node", "to": "route"},
                {"from": "route", "to": "handled"},
                {"from": "route", "to": "ok"},
            ],
        }
        assert client.post("/api/workflows", json=wf).status_code == 200
        try:
            body = client.post("/api/workflows/wf_err_route/execute", json={"inputs": {}}).json()
            data = body["data"]
            assert data["error"], "节点失败必须留下 error，否则 has_error 无从判断"
            assert "wf_boom_node" in data["error"], "错误信息要指出是哪个节点"
            assert data["current_step"] == "handled", "has_error 为真却没走错误分支"
        finally:
            client.delete("/api/workflows/wf_err_route")
            engine.nodes.pop("wf_boom_node", None)

    def test_condition_node_rejects_more_than_two_out_edges(self, client):
        """条件分支节点只有「成立/不成立」两条路，多连必须当场拒绝。"""
        wf = {
            "id": "wf_bad_three",
            "name": "三条出线",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "config": {}},
                {"id": "r", "type": "condition", "config": {"expression": "has_error"}},
                {"id": "a", "type": "end", "config": {}},
                {"id": "b", "type": "end", "config": {}},
                {"id": "c", "type": "end", "config": {}},
            ],
            "edges": [
                {"from": "start", "to": "r"},
                {"from": "r", "to": "a"},
                {"from": "r", "to": "b"},
                {"from": "r", "to": "c"},
            ],
        }
        r = client.post("/api/workflows", json=wf)
        assert r.status_code == 400
        assert "两条出线" in r.json()["message"]

    def test_unknown_condition_is_rejected_with_the_usable_list(self, client):
        """写了引擎不认的条件名要当场报错，并列出可用的——

        否则它会「永远成立」，用户以为自己搭了分支。
        """
        wf = {
            "id": "wf_bad_cond",
            "name": "未知条件",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "config": {}},
                {"id": "r", "type": "condition", "config": {"expression": "is_technical"}},
                {"id": "a", "type": "end", "config": {}},
            ],
            "edges": [{"from": "start", "to": "r"}, {"from": "r", "to": "a"}],
        }
        r = client.post("/api/workflows", json=wf)
        assert r.status_code == 400
        msg = r.json()["message"]
        assert "is_technical" in msg
        assert "has_error" in msg and "needs_review" in msg

    def test_mixing_conditional_and_plain_edges_is_rejected(self, client):
        """同一节点既有条件连线又有普通连线 → 执行时两条分支并行，必失败。

        LangGraph 会报「Can receive only one value per step」，那是内部英文报错，
        用户既看不懂也不知道该删哪条。必须在保存时就换成中文说明。
        """
        wf = {
            "id": "wf_bad_mixed",
            "name": "混合出边",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "config": {}},
                {"id": "a", "type": "agent", "config": {}},
                {"id": "b", "type": "end", "config": {}},
                {"id": "c", "type": "end", "config": {}},
            ],
            "edges": [
                {"from": "start", "to": "a"},
                {"from": "a", "to": "b", "condition": "has_error"},
                {"from": "a", "to": "c"},
            ],
        }
        r = client.post("/api/workflows", json=wf)
        assert r.status_code == 400
        assert "条件分支" in r.json()["message"]


class TestWorkflowNodesReallyWork:
    """工作流节点必须真的做事（第 15 轮）。

    此前 ``agent`` 不调模型、``knowledge`` 不检索、``tool`` 不调工具、
    ``code`` 不执行代码——全都只写一句 ``status: completed`` 就返回。
    卡片上写着「调用语言模型处理输入」而它不调用：用户按它搭出来的工作流
    全是假的，而且没有任何一层报错。这是「错误事实」里最贵的一种。
    """

    @staticmethod
    def _mk(wf_id, nodes, edges):
        return {
            "id": wf_id,
            "name": wf_id,
            "entry": nodes[0]["id"],
            "nodes": nodes,
            "edges": edges,
        }

    @staticmethod
    def _save(client, body):
        r = client.post("/api/workflows", json=body)
        assert r.status_code == 200, r.text
        return body["id"]

    @staticmethod
    def _run(client, wf_id, inputs=None):
        r = client.post(f"/api/workflows/{wf_id}/execute", json={"inputs": inputs or {}})
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def test_agent_node_renders_inputs_and_calls_the_model(self, client, monkeypatch):
        """大模型节点真的调用模型，且 ``{{变量}}`` 真的被入参替换。

        核心证明手段：把模型换成桩，看它到底收到了什么。
        """
        import app.api.chat_api as chat_api

        seen = {}

        async def fake_call(messages, model=None, temperature=0.7, max_tokens=2048):
            seen["messages"] = messages
            seen["model"] = model
            seen["temperature"] = temperature
            return {"content": "模型答复", "model": model or "默认", "provider": "p", "usage": {}}

        monkeypatch.setattr(chat_api, "call_text_once", fake_call)

        wid = self._save(
            client,
            self._mk(
                "wf_agent_real",
                [
                    {"id": "start", "type": "start", "config": {"inputs": "query"}},
                    {
                        "id": "agent",
                        "type": "agent",
                        "config": {"prompt": "请回答：{{query}}", "model": "my-model", "temperature": "0.3"},
                    },
                    {"id": "end", "type": "end", "config": {"outputs": "agent"}},
                ],
                [{"from": "start", "to": "agent"}, {"from": "agent", "to": "end"}],
            ),
        )
        try:
            r = self._run(client, wid, {"query": "今天天气"})
            assert not r.get("error"), r
            assert seen["messages"] == [{"role": "user", "content": "请回答：今天天气"}], (
                f"提示词里的 {{{{query}}}} 没有被入参替换：{seen['messages']}"
            )
            assert seen["model"] == "my-model", "节点上选的模型没有传下去，那个下拉是摆设"
            assert seen["temperature"] == 0.3, "温度没有传下去"
            assert r["results"]["agent"]["text"] == "模型答复"
            # 出口按声明的输出变量汇总（与 {{变量}} 同一套解析规则）
            assert r["results"]["end"]["outputs"]["agent"] == "模型答复"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_agent_node_without_prompt_says_so(self, client):
        """没有提示词就直说，不能悄悄「执行成功」。"""
        wid = self._save(
            client,
            self._mk(
                "wf_agent_noprompt",
                [
                    {"id": "start", "type": "start", "config": {}},
                    {"id": "agent", "type": "agent", "config": {}},
                ],
                [{"from": "start", "to": "agent"}],
            ),
        )
        try:
            r = self._run(client, wid, {})
            assert "提示词" in r.get("error", ""), f"没有给出可操作的提示：{r}"
            assert "agent" not in r.get("results", {}), "节点没做事却写进了产出"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_missing_variable_is_reported_not_blanked(self, client, monkeypatch):
        """解析不到的变量要报出来，而不是换成空串。

        换成空串的话，模型收到的是一份缺信息的提示词，而用户看到的是一次
        「成功」——最难查的那种错误事实。
        """
        import app.api.chat_api as chat_api

        seen = {}

        async def fake_call(messages, model=None, **kwargs):
            seen["content"] = messages[0]["content"]
            return {"content": "ok", "model": "m", "provider": "p", "usage": {}}

        monkeypatch.setattr(chat_api, "call_text_once", fake_call)

        wid = self._save(
            client,
            self._mk(
                "wf_agent_missingvar",
                [
                    {"id": "start", "type": "start", "config": {}},
                    {"id": "agent", "type": "agent", "config": {"prompt": "回答 {{nope}} 和 {{query}}"}},
                ],
                [{"from": "start", "to": "agent"}],
            ),
        )
        try:
            r = self._run(client, wid, {"query": "有值"})
            assert "{{nope}}" in seen["content"], "未解析的变量被换成了空串，模型收到的是缺信息的提示词"
            assert "有值" in seen["content"], "解析得到的变量没有被替换"
            assert r["results"]["agent"]["unresolved"] == ["nope"], "没有把未解析的变量报出来"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_knowledge_node_really_retrieves(self, client, monkeypatch):
        """知识库节点真的去检索，并且把召回内容带出来。"""
        import app.api.rag_chat_api as rag

        seen = {}

        async def fake_retrieve(query, top_k=5, *args, **kwargs):
            seen["query"] = query
            seen["top_k"] = top_k
            return ([{"text": "片段一"}, {"text": "片段二"}], "vector", "none", "")

        monkeypatch.setattr(rag, "retrieve_with_strategy", fake_retrieve)

        wid = self._save(
            client,
            self._mk(
                "wf_kb_real",
                [
                    {"id": "start", "type": "start", "config": {"inputs": "query"}},
                    {"id": "kb", "type": "knowledge", "config": {"query": "{{query}}", "top_k": "2"}},
                ],
                [{"from": "start", "to": "kb"}],
            ),
        )
        try:
            r = self._run(client, wid, {"query": "检索词"})
            assert seen == {"query": "检索词", "top_k": 2}, f"检索参数没有从节点配置/入参来：{seen}"
            kb = r["results"]["kb"]
            assert kb["count"] == 2 and "片段一" in kb["text"] and "片段二" in kb["text"]
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_knowledge_no_hits_is_not_a_failure(self, client, monkeypatch):
        """「没召回」和「检索坏了」要分得开。

        没召回不是失败，但必须带一句说明；把降级原因吞掉，用户就只看到
        「没结果」，完全不知道检索其实降级了。
        """
        import app.api.rag_chat_api as rag

        async def fake_retrieve(query, top_k=5, *args, **kwargs):
            return ([], "bm25", "none", "向量维度不匹配，已降级为 BM25")

        monkeypatch.setattr(rag, "retrieve_with_strategy", fake_retrieve)

        wid = self._save(
            client,
            self._mk(
                "wf_kb_empty",
                [
                    {"id": "start", "type": "start", "config": {}},
                    {"id": "kb", "type": "knowledge", "config": {"query": "没有的东西"}},
                ],
                [{"from": "start", "to": "kb"}],
            ),
        )
        try:
            r = self._run(client, wid, {})
            assert not r.get("error"), "「没召回」不该被当成失败"
            kb = r["results"]["kb"]
            assert kb["status"] == "completed" and kb["count"] == 0
            assert "降级" in kb["note"], f"降级原因被吞掉了：{kb}"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_tool_node_really_calls_the_registry(self, client):
        """工具节点真的走注册表执行，并带回工具的输出。"""
        wid = self._save(
            client,
            self._mk(
                "wf_tool_real",
                [
                    {"id": "start", "type": "start", "config": {}},
                    {
                        "id": "calc",
                        "type": "tool",
                        "config": {"tool": "calculator", "args": '{"expression": "2+3*4"}'},
                    },
                ],
                [{"from": "start", "to": "calc"}],
            ),
        )
        try:
            r = self._run(client, wid, {})
            assert not r.get("error"), r
            assert "14" in r["results"]["calc"]["text"], f"工具没有真的执行：{r['results']['calc']}"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_tool_node_unknown_tool_says_so(self, client):
        """工具名写错、或者干脆没写，都要报出来，不能静默「成功」。"""
        wid = self._save(
            client,
            self._mk(
                "wf_tool_missing",
                [
                    {"id": "start", "type": "start", "config": {}},
                    {"id": "calc", "type": "tool", "config": {"tool": "不存在的工具"}},
                ],
                [{"from": "start", "to": "calc"}],
            ),
        )
        try:
            r = self._run(client, wid, {})
            assert "工具" in r.get("error", ""), r
            assert "calc" not in r.get("results", {})
        finally:
            client.delete(f"/api/workflows/{wid}")

        # 名根本没写：必须报「没有指定工具」，而不是拿一个兜底工具
        # （如 calculator）静默跑起来——那等于替用户偷偷做了决定。
        wid2 = self._save(
            client,
            self._mk(
                "wf_tool_blank",
                [
                    {"id": "start", "type": "start", "config": {}},
                    {"id": "calc", "type": "tool", "config": {}},
                ],
                [{"from": "start", "to": "calc"}],
            ),
        )
        try:
            r2 = self._run(client, wid2, {})
            assert "没有指定工具" in r2.get("error", ""), f"工具名缺失被兜底成了别的工具：{r2}"
        finally:
            client.delete(f"/api/workflows/{wid2}")

    def test_tool_node_bad_json_args_says_so(self, client):
        """参数不是 JSON 对象要报出来，并给出正确形状的例子。"""
        wid = self._save(
            client,
            self._mk(
                "wf_tool_badargs",
                [
                    {"id": "start", "type": "start", "config": {}},
                    {"id": "calc", "type": "tool", "config": {"tool": "calculator", "args": "{不是 JSON"}},
                ],
                [{"from": "start", "to": "calc"}],
            ),
        )
        try:
            r = self._run(client, wid, {})
            assert "JSON" in r.get("error", ""), r
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_code_node_refuses_with_a_reason(self, client):
        """「代码执行」不能假装执行，也不能只说「不支持」——要给出替代做法。

        调色板已不再提供它，但旧定义里可能还有，跑起来必须明确拒绝。
        """
        wid = self._save(
            client,
            self._mk(
                "wf_code_refuse",
                [
                    {"id": "start", "type": "start", "config": {}},
                    {"id": "py", "type": "code", "config": {"code": "print(1)"}},
                ],
                [{"from": "start", "to": "py"}],
            ),
        )
        try:
            r = self._run(client, wid, {})
            err = r.get("error", "")
            assert "不执行" in err, f"没有明确拒绝执行代码：{err}"
            assert "工具调用" in err or "大模型" in err, "只说不行、不说怎么办"
            assert "py" not in r.get("results", {}), "拒绝执行却写进了产出"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_start_node_carries_declared_inputs_and_reports_absent(self, client):
        """入口要把声明的入参带进结果；调用方没传的要报出来。

        不报的话，后续节点的 ``{{context}}`` 会悬空，而用户以为入参都对。
        """
        wid = self._save(
            client,
            self._mk(
                "wf_start_inputs",
                [{"id": "start", "type": "start", "config": {"inputs": "query, context"}}],
                [],
            ),
        )
        try:
            r = self._run(client, wid, {"query": "有"})
            st = r["results"]["start"]
            assert st["received"] == ["query"], st
            assert st["missing_inputs"] == ["context"], f"没传的入参没被报出来：{st}"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_end_node_reports_missing_outputs(self, client):
        """出口声明了取不到的变量要报出来，而不是静默少一项。"""
        wid = self._save(
            client,
            self._mk(
                "wf_end_outputs",
                [
                    {"id": "start", "type": "start", "config": {"inputs": "query"}},
                    {"id": "end", "type": "end", "config": {"outputs": "query, 不存在"}},
                ],
                [{"from": "start", "to": "end"}],
            ),
        )
        try:
            r = self._run(client, wid, {"query": "值"})
            out = r["results"]["end"]
            assert out["outputs"] == {"query": "值"}, out
            assert out["missing_outputs"] == ["不存在"], f"取不到的输出没被报出来：{out}"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_workflow_agent_does_not_resolve_model_config_itself(self):
        """工作流节点不许自己解析模型配置。

        曾经节点用 ``ai_models.clients`` 那条路取地址，它读 config.yaml 时
        **不替换环境变量**，拿到的是字面量 ``${COMPANY_TEXT_URL}``；
        而对话接口走 ``core.provider_settings.text_settings``，是好的。
        同一份配置被两条路解析出两个结果，只有一条能连上——而分叉的那一侧
        不会报警，它只是「调不通」。

        第 115 轮把 ``app/ai_models/`` 整包删了，所以断言换成**通用口径**：
        节点里出现任何「第二条模型解析路径」（工厂、提供商配置、旧客户端）都算，
        而不只盯着那个已经不存在的包名 —— 否则守卫会跟着死码一起消失，
        而「只有一条解析路径」这条约束恰恰是要长期守住的。
        """
        from pathlib import Path

        from app.api import workflow_api

        src = Path(workflow_api.__file__).read_text(encoding="utf-8")
        for other_path in (
            "from ..ai_models",
            "import ai_models",
            "from ..core.llm_factory",
            "from ..core.provider_settings",
            "get_llm()",
        ):
            assert other_path not in src, (
                f"工作流节点又接了一条模型调用路径（{other_path}）——配置必须只有一条解析路径"
            )
        assert "call_text_once" in src, "节点没有走全站唯一的文本模型调用实现"

    def test_workflow_agent_calls_the_shared_text_helper(self, client, monkeypatch):
        """行为层确认：节点真的调用了那个共享实现。"""
        import app.api.chat_api as chat_api

        called = {}

        async def fake_call(messages, model=None, **kwargs):
            called["messages"] = messages
            return {"content": "共享实现给的答复", "model": "m", "provider": "p", "usage": {}}

        monkeypatch.setattr(chat_api, "call_text_once", fake_call)

        wid = self._save(
            client,
            self._mk(
                "wf_agent_shared",
                [
                    {"id": "start", "type": "start", "config": {}},
                    {"id": "agent", "type": "agent", "config": {"prompt": "问 {{query}}"}},
                ],
                [{"from": "start", "to": "agent"}],
            ),
        )
        try:
            r = self._run(client, wid, {"query": "x"})
            assert called, "节点没有走 chat_api.call_text_once"
            assert r["results"]["agent"]["text"] == "共享实现给的答复"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_only_one_place_builds_the_text_model_request(self):
        """「打到哪个地址、用什么模型」只能有一处实现。

        这守的正是上面那条缺陷的**根因**：同一个语义两个来源。
        """
        from pathlib import Path

        import app.api.chat_api as chat_api

        src = Path(chat_api.__file__).read_text(encoding="utf-8")
        # 第 680 轮：地址拼装集中到 provider_settings.chat_url()（Azure 走 deployments 路径，
        # 其余走 /v1/chat/completions），chat_api 里不再出现字面量 ——
        # 所以这里改为断言「它只通过 chat_url() 取地址，绝不自己拼」。
        assert "/v1/chat/completions" not in src, "chat_api 又开始自己拼请求地址了"
        assert src.count("chat_url(") >= 1, "没有通过 chat_url() 取地址"
        # 非流式、流式、以及共享的单轮调用，都要从同一个解析结果出发
        assert src.count("_call_target(") >= 4, "有调用点没走统一的 _call_target 解析"

    def test_engine_still_knows_the_code_node(self, client):
        """调色板不再提供「代码执行」，但引擎仍认得它。

        认不得的话，旧定义里的 code 节点会变成「未知节点」，跑起来静默什么都不做——
        那就又回到了这一轮要消灭的「假装执行」。
        """
        from app.api import workflow_api

        assert "code" in workflow_api._builtin_node_factories()


class TestContentTemplateCRUD:
    """内容模板：内置只读、自定义可增删改。

    内置模板是常量，保证开箱可用；改坏了找不回来，所以只读。
    要定制就复制一份再改。
    """

    def test_list_merges_builtin_and_custom(self, client):
        d = client.get("/api/content/templates").json()["data"]
        assert d["builtin_count"] > 0
        assert "custom_count" in d
        builtin = [t for t in d["templates"] if t["source"] == "builtin"]
        assert builtin
        assert all(t["editable"] is False for t in builtin), "内置模板应标记为不可编辑"

    def test_create_requires_variable(self, client):
        """没有 {{变量}} 的模板无法参数化，应拒绝。"""
        r = client.post("/api/content/templates", json={"name": "无变量模板", "prompt": "写一段介绍"})
        assert r.status_code == 400
        assert "变量" in r.json()["message"]

    def test_crud_roundtrip(self, client):
        r = client.post(
            "/api/content/templates",
            json={
                "name": "CRUD 往返用例",
                "category": "测试",
                "prompt": "请以{{tone}}的语气介绍{{product}}。",
            },
        )
        assert r.status_code == 200
        created = r.json()["data"]
        key = created["key"]
        try:
            assert created["source"] == "custom"
            assert created["editable"] is True
            assert set(created["variables"]) == {"tone", "product"}

            # 更新：变量应随提示词重新解析
            r = client.put(f"/api/content/templates/{key}", json={"name": "改名后", "prompt": "改写：{{topic}}"})
            assert r.status_code == 200
            assert r.json()["data"]["variables"] == ["topic"]

            # 出现在列表里
            listed = client.get("/api/content/templates").json()["data"]
            assert any(t["key"] == key for t in listed["templates"])
        finally:
            client.delete(f"/api/content/templates/{key}")

    def test_builtin_protected(self, client):
        """内置模板不可改不可删——避免改坏后找不回来。"""
        r = client.put("/api/content/templates/social_post", json={"name": "x", "prompt": "{{a}}"})
        assert r.status_code == 400
        assert "内置" in r.json()["message"]

        r = client.delete("/api/content/templates/social_post")
        assert r.status_code == 400
        assert "内置" in r.json()["message"]

    def test_duplicate_builtin_to_custom(self, client):
        """复制内置模板为自定义，比从零写快。"""
        r = client.post("/api/content/templates/social_post/duplicate")
        assert r.status_code == 200
        dup = r.json()["data"]
        try:
            assert dup["source"] == "custom"
            assert dup["editable"] is True
            assert dup["prompt"], "复制应带上原提示词"
        finally:
            client.delete(f"/api/content/templates/{dup['key']}")

    def test_preview_renders_and_reports_missing(self, client):
        r = client.post(
            "/api/content/templates",
            json={
                "name": "预览用例",
                "prompt": "主题：{{topic}}；受众：{{audience}}",
            },
        )
        key = r.json()["data"]["key"]
        try:
            d = client.post(f"/api/content/templates/{key}/preview", json={"values": {"topic": "知识库"}}).json()[
                "data"
            ]
            assert "知识库" in d["rendered"]
            assert d["missing"] == ["audience"]
            assert d["filled"] is False, "有缺变量时不应标记为完整"
        finally:
            client.delete(f"/api/content/templates/{key}")

    def test_format_spec_roundtrip(self, client):
        """第 50 轮：模板的「标题层级格式」要能存取（参考 UI 的文本模板弹窗）。

        这是「界面上的字段必须有后端真的接住」那一类：前端把 format_spec
        一起提交，后端若没有对应字段，Pydantic 会**静默丢弃**它 ——
        保存成功、回读却是空，用户以为设好了，实际什么都没存。
        """
        spec = {
            "一级标题": {"font": "黑体", "size": 22, "align": "left", "indent": 0, "line": 1.5, "bold": True},
            "正文": {"font": "宋体", "size": 14, "align": "justify", "indent": 2, "line": 1.8, "bold": False},
        }
        r = client.post(
            "/api/content/templates",
            json={"name": "格式用例", "prompt": "写{{topic}}", "format_spec": spec},
        )
        assert r.status_code == 200
        created = r.json()["data"]
        key = created["key"]
        try:
            assert created["format_spec"] == spec, "创建时没有把 format_spec 存下来"
            # 回读（走列表接口，与前端一致）
            listed = client.get("/api/content/templates").json()["data"]["templates"]
            row = next(t for t in listed if t["key"] == key)
            assert row["format_spec"] == spec, "列表接口没有把 format_spec 带回来"
        finally:
            client.delete(f"/api/content/templates/{key}")

    def test_format_spec_not_wiped_when_omitted(self, client):
        """只改名字、不传 format_spec 时，已设的格式不能被抹掉。"""
        spec = {"正文": {"font": "宋体", "size": 14, "align": "justify", "indent": 2, "line": 1.8, "bold": False}}
        r = client.post(
            "/api/content/templates",
            json={"name": "改名用例", "prompt": "写{{topic}}", "format_spec": spec},
        )
        key = r.json()["data"]["key"]
        try:
            r2 = client.put(f"/api/content/templates/{key}", json={"name": "新名字", "prompt": "写{{topic}}"})
            assert r2.status_code == 200
            assert r2.json()["data"]["format_spec"] == spec, (
                "不传 format_spec 时应保持原值，不能被覆盖成 None"
            )
        finally:
            client.delete(f"/api/content/templates/{key}")

    def test_no_format_spec_is_null_not_empty_dict(self, client):
        """没设过格式时是 None（用默认排版），不是空 dict。"""
        r = client.post("/api/content/templates", json={"name": "无格式用例", "prompt": "写{{topic}}"})
        key = r.json()["data"]["key"]
        try:
            assert r.json()["data"]["format_spec"] is None
        finally:
            client.delete(f"/api/content/templates/{key}")

    def test_duplicate_carries_format_spec(self, client):
        """复制模板要连排版一起复制，否则「副本」导出的样子不一样。"""
        spec = {"正文": {"font": "楷体", "size": 15, "align": "left", "indent": 1, "line": 1.6, "bold": False}}
        r = client.post(
            "/api/content/templates",
            json={"name": "复制格式源", "prompt": "写{{topic}}", "format_spec": spec},
        )
        src_key = r.json()["data"]["key"]
        dup_key = None
        try:
            d = client.post(f"/api/content/templates/{src_key}/duplicate").json()["data"]
            dup_key = d["key"]
            assert d["format_spec"] == spec, "复制没有带上 format_spec"
        finally:
            client.delete(f"/api/content/templates/{src_key}")
            if dup_key:
                client.delete(f"/api/content/templates/{dup_key}")


class TestPptKnowledgeGrounding:
    """PPT 生成「选择知识库」（R246，照参考站生成框上的入口）。

    参考站那颗「选择知识库」是可点的。我们原先禁用；这轮后端接了
    `knowledge_base_ids`（逐个库检索 → 写进提示词，检索不到就 400）。
    这几条钉的是**字段有没有真被用上**：收下字段却拼一个常量进去，
    就是「入口是假的」，成稿还会看起来像参考过材料。
    """

    @staticmethod
    def _src() -> str:
        from pathlib import Path

        return (Path(__file__).resolve().parents[1] / "app" / "api" / "ppt_api.py").read_text(
            encoding="utf-8"
        )

    def test_request_model_carries_the_field(self):
        src = self._src()
        assert "knowledge_base_ids" in src, "GenerateRequest 没有 knowledge_base_ids"
        assert "List[int]" in src, "knowledge_base_ids 不是列表（多选）"

    def test_prompt_has_a_context_slot_and_gets_the_retrieved_text(self):
        src = self._src()
        assert "{context}" in src, "提示词模板没有 {context} 位置"
        assert "context=context" in src, "format 时没把检索结果传进去（会永远用兜底文案）"
        assert "_reference_context" in src, "没有复用 content_api 的检索（逐个库检索 + 去重 + 空则 400）"

    def test_no_kb_fallback_is_explicit(self):
        from app.api.ppt_api import NO_KB_CONTEXT

        assert "未选择知识库" in NO_KB_CONTEXT, "没选知识库时要明说，别让模型把空章节编满"
        assert "不要编造" in NO_KB_CONTEXT, "兜底文案要禁止模型编数据与出处"

    def test_retrieval_helper_raises_when_nothing_found(self):
        """`_reference_context` 一段都没检索到要抛 400 —— 内容生成那边已钉过，
        这里确认 PPT 复用的是同一个实现（不是又写了一份宽松版）。"""
        from app.api import content_api

        assert hasattr(content_api, "_reference_context")
        src = content_api.__file__
        text = open(src, encoding="utf-8").read()
        assert "没有检索到与本次写作相关的段落" in text


class TestPptMaterials:
    """PPT 素材上传（R248，对应参考站生成框的「上传文件」）。

    只收纯文本类：绕开 `app/rag/indexing.py` 那套带 torch 的解析器。
    不支持的格式要**明确拒绝**，不能收下再说「解析不出内容」。
    """

    def test_upload_list_and_delete(self, client):
        r = client.post(
            "/api/ppt/materials",
            files={"file": ("ref.txt", "甲" * 10, "text/plain")},
        )
        assert r.status_code == 200, r.text
        d = r.json()["data"]
        assert d["file_name"] == "ref.txt" and d["chars"] == 10, d
        try:
            items = client.get("/api/ppt/materials").json()["data"]["items"]
            assert any(x["id"] == d["id"] for x in items), "刚传的素材没出现在列表里"
            assert "content" not in items[0], "列表接口把正文也吐出来了（响应会被撑爆）"
        finally:
            assert client.delete(f"/api/ppt/materials/{d['id']}").status_code == 200
        left = client.get("/api/ppt/materials").json()["data"]["items"]
        assert all(x["id"] != d["id"] for x in left), "删除后仍在列表里"

    def test_rejects_non_text_formats_with_a_reason(self, client):
        r = client.post(
            "/api/ppt/materials",
            files={"file": ("a.zip", b"PK\x03\x04", "application/zip")},
        )
        assert r.status_code >= 400, "zip 竟然被收下了（这条分支还没实现）"
        assert "暂不支持" in r.text, f"拒绝时没说清原因：{r.text[:120]}"

    def test_rejects_empty_file(self, client):
        r = client.post("/api/ppt/materials", files={"file": ("a.txt", b"", "text/plain")})
        assert r.status_code >= 400

    def test_accepts_pdf_and_stores_the_extracted_text(self, client):
        """端到端：上传 pdf → 200，且回带字数 > 0（证明走了轻量解析，不是收下就完）。"""
        pdf = (
            b"%PDF-1.4\n"
            b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
            b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]"
            b"/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>endobj\n"
            b"4 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
            b"5 0 obj<</Length 62>>stream\n"
            b"BT /F1 18 Tf 30 120 Td (Quarterly revenue up 18 percent) Tj ET\n"
            b"endstream\nendobj\ntrailer<</Root 1 0 R>>\n"
        )
        r = client.post(
            "/api/ppt/materials",
            files={"file": ("probe.pdf", pdf, "application/pdf")},
        )
        assert r.status_code == 200, r.text
        d = r.json()["data"]
        assert d["chars"] > 0, "pdf 收下了但正文是空的"
        client.delete(f"/api/ppt/materials/{d['id']}")

    def test_rejects_oversized_material(self, client, monkeypatch):
        """上限要在**读进内存之前**挡住；这里把上限调小来测。"""
        from app.api import ppt_api

        monkeypatch.setattr(ppt_api, "MAX_MATERIAL_BYTES", 8)
        r = client.post(
            "/api/ppt/materials",
            files={"file": ("big.txt", b"x" * 9, "text/plain")},
        )
        assert r.status_code >= 400, "超过字节上限竟然被收下了"
        assert "太大" in r.text, f"拒绝时没说清原因：{r.text[:120]}"

    def test_rejects_when_quota_is_reached(self, client, monkeypatch):
        """素材没有 TTL，必须封顶；把上限设成「当前条数 +1」来测第二条会被拒。"""
        from app.api import ppt_api

        before = len(client.get("/api/ppt/materials?limit=200").json()["data"]["items"])
        monkeypatch.setattr(ppt_api, "MAX_MATERIALS", before + 1)
        ids = []
        try:
            first = client.post(
                "/api/ppt/materials", files={"file": ("q1.txt", b"one", "text/plain")}
            )
            assert first.status_code == 200, first.text
            ids.append(first.json()["data"]["id"])
            second = client.post(
                "/api/ppt/materials", files={"file": ("q2.txt", b"two", "text/plain")}
            )
            assert second.status_code >= 400, "达到条数上限还能继续加"
            assert "上限" in second.text, f"拒绝时没说清原因：{second.text[:120]}"
        finally:
            for mid in ids:
                client.delete(f"/api/ppt/materials/{mid}")

    def test_generation_uses_the_material_text(self):
        """素材必须真被拼进提示词：收下 id 却不用，等于上传是假的。"""
        from pathlib import Path

        src = (Path(__file__).resolve().parents[1] / "app" / "api" / "ppt_api.py").read_text(
            encoding="utf-8"
        )
        assert "material_ids" in src, "GenerateRequest 没有 material_ids"
        assert "PptMaterial.id.in_" in src, "没有按 id 取素材正文"
        assert "[素材 " in src, "素材正文没有带来源标注地拼进提示词"
        assert "素材不存在" in src, "素材被删了却静默少给一段材料"


class TestAnalysisFamily:
    """「文件分析」家族（业务 / 标签分类 / 标签 / 文件）。

    这一组对标参考 UI 的「文件分析」导航组。守卫的重点不是「接口通不通」，
    而是三类**容易写成假象**的行为：

    1. 删除父对象时要**说清后果**，不能「成功删除」然后留下一堆孤儿。
       （删业务时下面还有文件 → 必须拒绝并报数）
    2. 删标签时要从文件的标签数组里**真的摘掉**它，否则文件会挂着一个
       已不存在的 id，前端渲染成空白 chip。
    3. 「一键入知识库」要**真的落关联**（写回 knowledge_base_id /
       document_id），只弹一句「已提交」而界面永远显示「未入库」是假象。
    """

    # ------------------------------------------------------------ 业务

    def test_business_crud_and_file_count(self, client):
        r = client.post("/api/analysis/businesses", json={"name": "守卫-业务A", "code": "GA"})
        assert r.status_code == 200, r.text
        bid = r.json()["data"]["id"]

        # file_count 只在**列表**里给（前端列表页需要），新建响应不给 —— 这里就从列表读
        items = client.get("/api/analysis/businesses").json()["data"]["items"]
        assert [b for b in items if b["id"] == bid][0]["file_count"] == 0

        # 建一份文件挂上去，file_count 要跟着变
        fid = client.post(
            "/api/analysis/files", json={"file_name": "守卫-文件1.txt", "business_id": bid}
        ).json()["data"]["id"]
        try:
            items = client.get("/api/analysis/businesses").json()["data"]["items"]
            me = [b for b in items if b["id"] == bid][0]
            assert me["file_count"] == 1, "file_count 没跟着文件走"
        finally:
            client.delete(f"/api/analysis/files/{fid}")
            client.delete(f"/api/analysis/businesses/{bid}")

    def test_delete_business_with_files_is_refused(self, client):
        """删业务时下面还有文件 → **拒绝**，且要说清有几份。

        若静默删除，那 n 份文件的 business_id 会指向不存在的业务，
        列表里显示成空白 —— 用户以为「没事」，实际数据已经烂了。
        """
        bid = client.post("/api/analysis/businesses", json={"name": "守卫-业务有文件"}).json()["data"]["id"]
        fid = client.post(
            "/api/analysis/files", json={"file_name": "守卫-占位.txt", "business_id": bid}
        ).json()["data"]["id"]
        r = client.delete(f"/api/analysis/businesses/{bid}")
        assert r.status_code >= 400, "有文件却删成功了 —— 会留下孤儿文件"
        body = r.text
        assert "1" in body, f"拒绝理由里没说清有几份文件：{body}"
        # 清场
        client.delete(f"/api/analysis/files/{fid}")
        assert client.delete(f"/api/analysis/businesses/{bid}").status_code == 200

    def test_duplicate_business_name_rejected(self, client):
        bid = client.post("/api/analysis/businesses", json={"name": "守卫-重名业务"}).json()["data"]["id"]
        try:
            r = client.post("/api/analysis/businesses", json={"name": "守卫-重名业务"})
            assert r.status_code >= 400, "同名业务被接受了"
        finally:
            client.delete(f"/api/analysis/businesses/{bid}")

    # -------------------------------------------------------- 标签分类

    def test_delete_tag_category_with_tags_is_refused(self, client):
        cid = client.post("/api/analysis/tag-categories", json={"name": "守卫-分类有标签"}).json()["data"]["id"]
        tid = client.post(
            "/api/analysis/tags", json={"name": "守卫-标签甲", "category_id": cid}
        ).json()["data"]["id"]
        try:
            r = client.delete(f"/api/analysis/tag-categories/{cid}")
            assert r.status_code >= 400, "有标签却删成功了"
            assert "1" in r.text, f"拒绝理由里没说清有几个标签：{r.text}"
        finally:
            client.delete(f"/api/analysis/tags/{tid}")
            client.delete(f"/api/analysis/tag-categories/{cid}")

    # ------------------------------------------------------------ 标签

    def test_tag_carries_category_name(self, client):
        cid = client.post("/api/analysis/tag-categories", json={"name": "守卫-分类B"}).json()["data"]["id"]
        tid = client.post(
            "/api/analysis/tags", json={"name": "守卫-带分类标签", "category_id": cid}
        ).json()["data"]["id"]
        try:
            d = client.post(
                "/api/analysis/tags", json={"name": "守卫-无分类标签"}
            ).json()["data"]
            assert d["category_id"] is None and not d["category_name"]
            items = client.get("/api/analysis/tags", params={"category_id": cid}).json()["data"]["items"]
            assert [t["id"] for t in items] == [tid]
            assert items[0]["category_name"] == "守卫-分类B", "标签没带出分类名"
        finally:
            client.delete(f"/api/analysis/tags/{tid}")
            client.delete(f"/api/analysis/tag-categories/{cid}")

    # ------------------------------------------------ 是否启用 / 备注（R237）

    def test_tag_enabled_and_description_are_real_fields(self, client):
        """标签的「是否启用」「备注」要真落库、真回读（0019 接参考站的两个弹窗字段）。

        顺带钉住 PUT 的口径：不传 `enabled` 时**保持原值**。写成无条件覆盖的话，
        编辑一次标签名字就会把停用过的标签悄悄改回启用 —— R234 那类坑。
        """
        tid = client.post("/api/analysis/tags", json={
            "name": "守卫-停用标签", "description": "手工停用", "enabled": False,
        }).json()["data"]["id"]
        try:
            rows = client.get("/api/analysis/tags").json()["data"]["items"]
            row = next(t for t in rows if t["id"] == tid)
            assert row["enabled"] is False, "新建时传的 enabled=False 没落库"
            assert row["description"] == "手工停用", "备注没落库"

            d = client.put(f"/api/analysis/tags/{tid}", json={"name": "守卫-停用标签2"}).json()["data"]
            assert d["enabled"] is False, "PUT 不带 enabled 时把停用静默改回了启用"
            assert d["description"] == "手工停用", "PUT 不带 description 时把备注清空了"

            # 传空串 = 清空备注（参考站弹窗每次都提交备注，空就是不填）；enabled 可改回启用
            d = client.put(f"/api/analysis/tags/{tid}", json={
                "name": "守卫-停用标签2", "description": "", "enabled": True,
            }).json()["data"]
            assert d["description"] == "" and d["enabled"] is True, "清空备注/改回启用没生效"
        finally:
            client.delete(f"/api/analysis/tags/{tid}")

    def test_tag_description_is_capped_at_the_reference_limit(self, client):
        """参考站「备注」是 0 / 50：超过 50 字必须 422，别静默截断也别照收。"""
        r = client.post("/api/analysis/tags", json={"name": "守卫-长备注", "description": "字" * 51})
        assert r.status_code == 422, f"备注超过 50 字却没被拒：{r.status_code}"

    def test_tag_category_enabled_is_a_real_field(self, client):
        """标签分类侧同理：建时能停用、PUT 不带 enabled 时不会被改回启用。"""
        cid = client.post("/api/analysis/tag-categories", json={
            "name": "守卫-停用分类", "enabled": False,
        }).json()["data"]["id"]
        try:
            rows = client.get("/api/analysis/tag-categories").json()["data"]["items"]
            assert next(c for c in rows if c["id"] == cid)["enabled"] is False, "分类的 enabled 没落库"
            d = client.put(f"/api/analysis/tag-categories/{cid}", json={
                "name": "守卫-停用分类",
            }).json()["data"]
            assert d["enabled"] is False, "PUT 不带 enabled 时把分类静默改回了启用"
        finally:
            client.delete(f"/api/analysis/tag-categories/{cid}")

    def test_delete_tag_unlinks_from_files(self, client):
        """删标签要把它从文件的标签数组里摘掉。

        不摘的话，文件挂着一个已不存在的 tag id，前端按 id 查不到名字，
        渲染成空白 chip —— 看着「有个标签」，点开什么也没有。
        """
        tid = client.post("/api/analysis/tags", json={"name": "守卫-待删标签"}).json()["data"]["id"]
        fid = client.post(
            "/api/analysis/files",
            json={"file_name": "守卫-带标签文件.txt", "tag_ids": [tid]},
        ).json()["data"]["id"]
        try:
            r = client.delete(f"/api/analysis/tags/{tid}").json()["data"]
            assert r["unlinked_from_files"] == 1, "删标签没报告从几份文件上摘掉了"
            d = client.get(
                "/api/analysis/files", params={"keyword": "守卫-带标签文件"}
            ).json()["data"]["items"][0]
            assert d["tag_ids"] == [], f"文件上还挂着已删标签的 id：{d['tag_ids']}"
            assert d["tags"] == []
        finally:
            client.delete(f"/api/analysis/files/{fid}")

    # ------------------------------------------------------------ 文件

    def test_file_list_pagination_envelope(self, client):
        """列表必须给齐 total/limit/offset/has_more —— 前端分页器靠它。"""
        d = client.get("/api/analysis/files", params={"limit": 1, "offset": 0}).json()["data"]
        for k in ("items", "total", "limit", "offset", "has_more"):
            assert k in d, f"列表少了 {k}"
        assert d["limit"] == 1 and d["offset"] == 0
        assert len(d["items"]) <= 1

    def test_filter_by_tag_counts_after_filtering(self, client):
        """按标签筛时，total 必须是**筛完**的数量。

        先切片再过滤会出现「总数说 10、这页 3 条」的怪现象 ——
        分页器会算出一堆空页。
        """
        tid = client.post("/api/analysis/tags", json={"name": "守卫-筛选用标签"}).json()["data"]["id"]
        ids = [
            client.post(
                "/api/analysis/files",
                json={"file_name": f"守卫-筛选文件{i}.txt", "tag_ids": [tid] if i < 3 else []},
            ).json()["data"]["id"]
            for i in range(5)
        ]
        try:
            d = client.get(
                "/api/analysis/files", params={"tag_id": tid, "limit": 2, "offset": 0}
            ).json()["data"]
            assert d["total"] == 3, f"total 应是筛完后的 3，实际 {d['total']}"
            assert len(d["items"]) == 2
            assert d["has_more"] is True
            d2 = client.get(
                "/api/analysis/files", params={"tag_id": tid, "limit": 2, "offset": 2}
            ).json()["data"]
            assert len(d2["items"]) == 1 and d2["has_more"] is False
        finally:
            for i in ids:
                client.delete(f"/api/analysis/files/{i}")
            client.delete(f"/api/analysis/tags/{tid}")

    def test_illegal_status_rejected(self, client):
        fid = client.post("/api/analysis/files", json={"file_name": "守卫-状态文件.txt"}).json()["data"]["id"]
        try:
            r = client.put(f"/api/analysis/files/{fid}", json={"status": "乱写的状态"})
            assert r.status_code >= 400, "非法状态被接受了"
        finally:
            client.delete(f"/api/analysis/files/{fid}")

    def test_update_file_can_clear_business_with_explicit_null(self, client):
        """「（不归业务）」必须真的清空；字段缺省时不能顺手清掉。

        旧写法只判断 `business_id is not None`，显式 null 被当成「没改」：
        下拉里选了、保存也提示成功，重新打开仍是原业务。
        """
        bid = client.post(
            "/api/analysis/businesses", json={"name": "守卫-清业务", "code": "GQB"}
        ).json()["data"]["id"]
        fid = client.post(
            "/api/analysis/files", json={"file_name": "守卫-清业务文件.txt", "business_id": bid}
        ).json()["data"]["id"]
        try:
            r = client.put(f"/api/analysis/files/{fid}", json={"business_id": None})
            assert r.status_code == 200, r.text
            assert r.json()["data"]["business_id"] is None, (
                "显式传 null 没有清空业务 —— 下拉选「不归业务」保存成功，实际没生效"
            )

            r = client.put(f"/api/analysis/files/{fid}", json={"business_id": bid})
            assert r.json()["data"]["business_id"] == bid
            r = client.put(f"/api/analysis/files/{fid}", json={"summary": "只改结论"})
            assert r.json()["data"]["business_id"] == bid, (
                "没传 business_id 却把业务清掉了 —— 改结论会误伤归档"
            )

            r = client.put(f"/api/analysis/files/{fid}", json={"business_id": 99999999})
            assert r.status_code >= 400, "不存在的业务被接受了"
        finally:
            client.delete(f"/api/analysis/files/{fid}")
            client.delete(f"/api/analysis/businesses/{bid}")

    def test_update_unknown_file_is_404_not_a_silent_success(self, client):
        r = client.put("/api/analysis/files/99999999", json={"summary": "改一个不存在的文件"})
        assert r.status_code == 404, f"改不存在的文件返回 {r.status_code} —— 界面会提示保存成功"

    def test_delete_twice_is_refused(self, client):
        """第二次删除必须报「已在回收站」，不能装作又删了一次。

        界面文案已改成「移入回收站，可恢复」；接口若对重复删除照常回 200，
        用户会以为这次才是真删，回收站里的记录反而被忽略。
        """
        fid = client.post(
            "/api/analysis/files", json={"file_name": "守卫-重复删除.txt"}
        ).json()["data"]["id"]
        assert client.delete(f"/api/analysis/files/{fid}").status_code == 200
        try:
            r = client.delete(f"/api/analysis/files/{fid}")
            assert r.status_code == 400, f"重复删除返回 {r.status_code}，没有被拒绝"
            assert "回收站" in r.text
        finally:
            client.delete(f"/api/trash/analysis_file/{fid}")

    # ----------------------------------------------- 一键入知识库（真落关联）

    def test_link_kb_persists_and_shows_in_list(self, client):
        """入知识库后必须**回写关联**，列表要能读到 in_kb=True。

        这是「只弹一个『已提交』、界面永远显示『未入库』」的反面：
        关联落库了，刷新列表就得看见。
        """
        fid = client.post("/api/analysis/files", json={"file_name": "守卫-入kb文件.txt"}).json()["data"]["id"]
        kb = client.post("/api/knowledge-base/bases", json={"name": "守卫-KB", "description": "x"}).json()["data"]
        try:
            r = client.post(
                f"/api/analysis/files/{fid}/link-kb",
                json={"knowledge_base_id": kb["id"], "document_id": 4242},
            )
            assert r.status_code == 200, r.text
            assert r.json()["data"]["in_kb"] is True

            d = client.get(
                "/api/analysis/files", params={"keyword": "守卫-入kb文件"}
            ).json()["data"]["items"][0]
            assert d["in_kb"] is True, "关联没落库 —— 列表仍显示未入库"
            assert d["document_id"] == 4242
            assert d["knowledge_base_id"] == kb["id"]
        finally:
            client.delete(f"/api/analysis/files/{fid}")
            client.delete(f"/api/knowledge-base/bases/{kb['id']}")

    def test_unlink_kb_clears_relation(self, client):
        fid = client.post("/api/analysis/files", json={"file_name": "守卫-解绑文件.txt"}).json()["data"]["id"]
        kb = client.post("/api/knowledge-base/bases", json={"name": "守卫-KB2"}).json()["data"]
        try:
            client.post(
                f"/api/analysis/files/{fid}/link-kb",
                json={"knowledge_base_id": kb["id"], "document_id": 7},
            )
            client.post(f"/api/analysis/files/{fid}/unlink-kb")
            d = client.get(
                "/api/analysis/files", params={"keyword": "守卫-解绑文件"}
            ).json()["data"]["items"][0]
            assert d["in_kb"] is False and d["document_id"] is None
        finally:
            client.delete(f"/api/analysis/files/{fid}")
            client.delete(f"/api/knowledge-base/bases/{kb['id']}")

    def test_link_kb_on_missing_file_is_404(self, client):
        r = client.post(
            "/api/analysis/files/99999999/link-kb",
            json={"knowledge_base_id": 1, "document_id": 1},
        )
        assert r.status_code >= 400, "给不存在的文件建关联竟然成功了"


class TestSkills:
    """可插拔 Skill。

    背景：内置 skill 的 execute 原本是占位实现（搜索返回空数组、
    代码执行返回假字符串），且整个模块没有任何 API 暴露。
    """

    def test_list_skills(self, client):
        d = client.get("/api/skills").json()["data"]
        names = {x["name"] for x in d["items"]}
        assert {"calculator", "scraper", "search", "code_execution"} <= names
        for item in d["items"]:
            assert item["description"], "每个技能都该有说明"
            assert "schema" in item, "应带 Function Calling 定义"

    def test_calculator_actually_computes(self, client):
        """计算器要真算，不能返回占位。"""
        r = client.post("/api/skills/calculator/execute", json={"args": {"expression": "(1+2)*3"}})
        assert r.status_code == 200
        assert r.json()["data"]["result"]["result"] == 9

    def test_calculator_rejects_code_injection(self, client):
        """不能用 eval——危险表达式必须被拒绝。"""
        payloads = [
            "__import__('os').system('echo hi')",
            "open('x','w').write('y')",
            "().__class__.__bases__",
            "exec('a=1')",
            "[].__class__",
        ]
        for expr in payloads:
            r = client.post("/api/skills/calculator/execute", json={"args": {"expression": expr}})
            assert r.status_code == 200
            result = r.json()["data"]["result"]
            assert "error" in result, f"危险表达式应被拒绝: {expr}"

    def test_calculator_allows_safe_functions(self, client):
        r = client.post("/api/skills/calculator/execute", json={"args": {"expression": "round(3.14159, 2)"}})
        assert r.json()["data"]["result"]["result"] == 3.14

    def test_unconfigured_skill_reports_reason(self, client):
        """依赖未配置要说明原因，不能返回空结果。

        空结果会被误读成「执行了但没结果」，与「根本没执行」是两回事。
        """
        r = client.post("/api/skills/search/execute", json={"args": {"query": "x"}})
        assert r.status_code == 400
        msg = r.json()["message"]
        assert "未配置" in msg

        r = client.post("/api/skills/code_execution/execute", json={"args": {"code": "print(1)"}})
        assert r.status_code == 400
        assert "禁用" in r.json()["message"]

    def test_missing_required_param_rejected(self, client):
        r = client.post("/api/skills/calculator/execute", json={"args": {}})
        assert r.status_code == 400
        assert "参数" in r.json()["message"]

    def test_unknown_skill_404(self, client):
        assert client.get("/api/skills/no_such_skill").status_code == 404
        assert client.post("/api/skills/no_such_skill/execute", json={"args": {}}).status_code == 404

    # ================= W41/W44：except 顺序决定「日志写不写、状态码降不降」 =================
    # 缺陷形态（第 116 轮在 ``skills_api.py`` 与 ``model_api.py`` 共量到 7 处）：
    #     except BaseException:        # ← 这里指的是**内置**那个（文件没 import 业务基类）
    #         raise
    #     except Exception as exc:     # ← Python 按顺序匹配，这条**永远走不到**
    #         logger.error(...); raise ExceptionFactory.business(...)
    # 门 A 当时全绿：因为红的那条路径根本没被执行过。
    # 所以守卫必须**双向**：既要「意外异常被降级成 400 并写日志」，
    # 也要「业务异常原样透出状态码」——只测一边，把两条 handler 删光也能绿。

    class _BoomSkill:
        """临时技能：调用即抛给定的异常。"""

        def __init__(self, name, exc_factory):
            from app.skills import SkillParameter

            self.name = name
            self.description = "守卫用临时技能"
            self.version = "1.0.0"
            self.parameters = []
            self.categories = ["general"]
            self._exc_factory = exc_factory
            del SkillParameter

        def get_schema(self):
            return {"name": self.name, "parameters": {"type": "object", "properties": {}}}

        def validate_parameters(self, **kwargs):
            return kwargs

        def execute(self, **kwargs):
            raise self._exc_factory()

    def _with_temp_skill(self, name, exc_factory):
        """把临时技能塞进全局注册表，用完摘掉（否则会污染别的用例）。"""
        from contextlib import contextmanager

        from app.skills import get_skill_registry

        registry = get_skill_registry()

        @contextmanager
        def _ctx():
            registry.skills[name] = self._BoomSkill(name, exc_factory)
            try:
                yield
            finally:
                registry.skills.pop(name, None)

        return _ctx()

    def test_internal_crash_becomes_400_and_is_logged(self, client, caplog):
        """技能内部炸了：必须写日志 + 降级成 400，不许裸 500。"""
        import logging

        with caplog.at_level(logging.ERROR, logger="app.api.skills_api"):
            with self._with_temp_skill("_guard_boom", lambda: RuntimeError("内部炸了")):
                r = client.post("/api/skills/_guard_boom/execute", json={"args": {}})
        assert r.status_code == 400, (
            f"W41 复发：状态码 {r.status_code} —— "
            "``except AppBaseException`` 又被写成了内置 ``except BaseException``"
        )
        assert "RuntimeError" in r.json()["message"]
        assert any("技能执行失败" in rec.message for rec in caplog.records), \
            "W41 复发：降级分支没跑到 → 日志一条不写，排障时查无此事"

    def test_registry_missing_skill_raises_not_found_via_handler(self, client):
        """注册表里查无此技能：``SkillRegistry.execute`` 抛的是**业务** not_found（W30 接线），
        必须原样透出 404 —— 这条同时否证「接口里再手拼一份 JSONResponse」。"""
        r = client.post("/api/skills/_guard_no_such/execute", json={"args": {}})
        assert r.status_code == 404

    def test_business_exception_from_skill_body_keeps_its_status(self, client):
        """技能**内部**抛业务异常（404）→ 仍是 404，且不被降级成 400。

        这条测的是 ``except AppBaseException: raise`` 真的在前面：
        把它删掉或换回内置 ``BaseException``，404 都会变成 400。
        """
        from app.core import ExceptionFactory

        with self._with_temp_skill(
            "_guard_inner_404",
            lambda: ExceptionFactory.not_found("技能内部判定不存在"),
        ):
            r = client.post("/api/skills/_guard_inner_404/execute", json={"args": {}})
        assert r.status_code == 404, f"W41 复发：业务异常被降成 {r.status_code}"

    def test_no_unreachable_except_handler_in_production(self):
        """W44 横向守卫：全 ``app/`` 里**不许**有「被前一条宽 handler 全覆盖的后续分支」。

        判据与门 C 第 21 把尺子同源（``check_unwired_symbols._unreachable_handlers``），
        放在门 A 是为了让「有人把 ``except BaseException`` 加回来」在 pytest 阶段就红，
        而不是等横向尺子。
        """
        import ast
        from pathlib import Path

        sys.path.insert(0, str(Path("scripts").resolve()))
        from scripts.check_unwired_symbols import _unreachable_handlers

        offenders = []
        for p in sorted(Path("app").rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            offenders += [f"{p}:{lineno}({name})" for lineno, name in
                          _unreachable_handlers(ast.parse(p.read_text(encoding="utf-8")))]
        assert not offenders, f"不可达 except 分支复发：{offenders}"

    def test_function_calling_schemas(self, client):
        d = client.get("/api/skills/schemas").json()["data"]
        assert d["total"] >= 4
        first = d["schemas"][0]
        assert first["type"] == "function"
        assert "name" in first["function"]
        assert "parameters" in first["function"]

    def test_pluggable_skill_loaded_from_directory(self, client):
        """skills/ 目录下的自定义 skill 应被自动加载。"""
        d = client.get("/api/skills").json()["data"]
        custom = [x for x in d["items"] if not x["builtin"]]
        assert custom, "应至少加载到 example_datetime 这个示例技能"
        names = {x["name"] for x in custom}
        assert "datetime" in names

        # 并且真的能执行
        r = client.post("/api/skills/datetime/execute", json={"args": {"offset_days": 0}})
        assert r.status_code == 200
        assert "datetime" in r.json()["data"]["result"]

    def test_reload_reports_summary(self, client):
        """重载要报告加载了什么，且不重复计数。"""
        d = client.post("/api/skills/reload").json()["data"]
        assert "loaded" in d and "failures" in d and "directory" in d
        assert d["total"] >= 5
        # 重复扫描不该误报「同名已存在」
        assert not any("已存在" in f.get("error", "") for f in d["failures"])

    def test_safe_math_unit(self):
        """安全求值器本身的行为。"""
        from app.skills.safe_math import UnsafeExpressionError, safe_eval

        assert safe_eval("1+2*3") == 7
        assert safe_eval("2**10") == 1024
        assert safe_eval("max(1, 5, 3)") == 5
        for bad in ("__import__('os')", "a.b", "[1][0]", "lambda: 1", "1 if True else 2"):
            try:
                safe_eval(bad)
                raise AssertionError(f"应拒绝: {bad}")
            except UnsafeExpressionError:
                pass

    def test_frontend_skills_page_wired(self):
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        for marker in ("skLoad", "skExecOpen", "skExecRun", "skReload", "skShowSchemas"):
            assert marker in html, f"缺少 {marker}"


class TestAgentSkillMount:
    """智能体挂载技能：前端挑自己的技能用。

    背景：AgentRunner.run 原本完全没用 tools 字段，只做检索 + 生成；
    skills 更是没有入口。挂载了也不生效，等于白配。
    """

    def test_meta_exposes_skills_and_aggregate_modes(self, client):
        d = client.get("/api/agents/meta").json()["data"]
        assert d.get("skills"), "meta 应返回可挂载的技能"
        names = {x["name"] for x in d["skills"]}
        assert "calculator" in names
        assert d.get("aggregate_modes"), "应返回结果汇总方式"

    def test_collab_modes_extended(self, client):
        """协作模式的**声明面必须等于行为面**（第 114 轮 W2 反转了这条测试）。

        原断言是「应不止顺序/层级/并行三种，len >= 5」——那是在要求界面多出几个
        选了不生效的选项：运行器只有 parallel/hierarchical/sequential 三条分支，
        debate/vote/pipeline 落进 sequential 的 else。现在收缩声明面，
        并让这条测试钉住「meta 给的每个取值，运行器里都有对应分支」。
        """
        import ast
        from pathlib import Path

        from app.models.agent import COLLAB_MODES

        d = client.get("/api/agents/meta").json()["data"]
        modes = {x["value"] for x in d["collaboration_modes"]}
        assert modes == set(COLLAB_MODES), f"下拉框与声明面不一致：{modes} vs {set(COLLAB_MODES)}"

        src = Path("app/agents/runner.py").read_text(encoding="utf-8")
        branched = set()
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "mode":
                for op, right in zip(node.ops, node.comparators):
                    if isinstance(op, ast.Eq) and isinstance(right, ast.Constant):
                        branched.add(right.value)
        assert branched == modes, f"声明了却没分支 / 有分支却没声明：{branched ^ modes}"

    def test_the_agent_has_no_unwired_strategy_knob(self, client):
        """第 115 轮 W23：智能体档案这一侧**不许再有**「策略」旋钮。

        原来的形状是 B 尺子登记的 5 条「声明了却没有分支」：meta 把
        ``AGENT_STRATEGIES`` 填进下拉框、请求模型收下 ``strategy``、库里存住，
        而 ``app/agents/runner.py`` 从不读它 —— 选了 reflexion 的智能体跑的还是默认循环。
        裁定是**收缩**（接线 = 把运行器换成策略引擎，那是另一个工程）。

        守卫必须是**四处都不留**：少一头就是「半收缩」，界面照旧能选、链路照旧不读。
        策略本身没有消失，它在「智能体运行时」按**每次运行**生效
        （``/api/runtime`` 的 ``strategy`` 参数 + ``app/runtime/strategies`` 三条实现）。
        """
        from pathlib import Path

        import app.models as models
        from app.api.agent_api import AgentCreate

        d = client.get("/api/agents/meta").json()["data"]
        assert "strategies" not in d, "meta 又开始输出策略选项了，而运行器仍然不读它"
        assert "strategy" not in AgentCreate.model_fields, "请求模型又收 strategy 了"
        assert not hasattr(models, "AGENT_STRATEGIES"), "那份「5 条里有 2 条没有实现」的常量回来了"

        page = (Path("templates/index.html")).read_text(encoding="utf-8")
        assert "agStrategy" not in page, "智能体表单里的策略下拉框回来了"
        assert '"strategy": self.strategy' not in Path("app/models/agent.py").read_text(encoding="utf-8"), (
            "to_dict 又把没人读的值端给调用方了"
        )

    def test_agent_skill_mount_roundtrip(self, client):
        """挂载的技能必须能存住并读回。"""
        r = client.post(
            "/api/agents",
            json={
                "name": "技能挂载用例",
                "agent_type": "single",
                "skills": ["calculator", "datetime"],
            },
        )
        assert r.status_code == 200
        a = r.json()["data"]
        try:
            assert sorted(a["skills"]) == ["calculator", "datetime"]

            # 更新时也要能改
            client.put(
                f"/api/agents/{a['id']}",
                json={
                    "name": "技能挂载用例",
                    "agent_type": "single",
                    "skills": ["calculator"],
                },
            )
            back = client.get(f"/api/agents/{a['id']}").json()["data"]
            assert back["skills"] == ["calculator"]
        finally:
            client.delete(f"/api/agents/{a['id']}")

    def test_multi_agent_new_options(self, client):
        """多智能体的汇总方式与轮次要能存住，且**存进去的取值链路真能区分**。

        第 114 轮 W2：这一项以前用 debate/vote 做往返测试 —— 测试把谎话也测圆了：
        运行器只分支 parallel/hierarchical/sequential，选了 debate 跑的仍是顺序执行。
        现在声明面收缩，未实现的取值必须在写库前被拒。
        """
        a1 = client.post("/api/agents", json={"name": "多体选项甲", "agent_type": "single"}).json()["data"]
        a2 = client.post("/api/agents", json={"name": "多体选项乙", "agent_type": "single"}).json()["data"]
        m = client.post(
            "/api/agents",
            json={
                "name": "多体选项组",
                "agent_type": "multi",
                "members": [a1["id"], a2["id"]],
                "collaboration_mode": "parallel",
                "aggregate_mode": "concat",
                "max_rounds": 5,
            },
        ).json()["data"]
        try:
            back = client.get(f"/api/agents/{m['id']}").json()["data"]
            assert back["collaboration_mode"] == "parallel"
            assert back["aggregate_mode"] == "concat"
            assert back["max_rounds"] == 5

            # 无实现的协作模式 / 汇总方式：写库前就拒，不让它变成一个静默的 sequential
            bad = client.put(f"/api/agents/{m['id']}", json={**back, "collaboration_mode": "debate"})
            assert bad.status_code == 400
            assert "debate" in bad.json()["message"]
            bad2 = client.put(f"/api/agents/{m['id']}", json={**back, "aggregate_mode": "vote"})
            assert bad2.status_code == 400
            assert "vote" in bad2.json()["message"]

            # meta 给的选项就是可存的选项（下拉框与校验同一来源）
            opts = client.get("/api/agents/meta").json()["data"]
            for mode in opts["collaboration_modes"]:
                assert client.put(f"/api/agents/{m['id']}", json={**back, "collaboration_mode": mode["value"]}).status_code == 200
            for am in opts["aggregate_modes"]:
                assert client.put(f"/api/agents/{m['id']}", json={**back, "aggregate_mode": am["value"]}).status_code == 200
        finally:
            for x in (m, a2, a1):
                client.delete(f"/api/agents/{x['id']}")

    def test_skill_tool_adapter(self):
        """SkillTool 要能被运行时工具注册表接受。"""
        from app.runtime.skill_tool import SkillTool, build_skill_tools
        from app.runtime.tools import SimpleToolRegistry
        from app.skills import get_skill_registry

        registry = get_skill_registry()
        skill = registry.get("calculator")
        assert skill is not None

        tool = SkillTool(skill)
        assert tool.name == "calculator"
        schema = tool.to_schema()
        assert schema["type"] == "function"
        assert schema["function"]["name"] == "calculator"

        # 放进运行时注册表并执行
        reg = SimpleToolRegistry([tool])
        assert reg.get_schemas()
        result = reg.execute_tool("calculator", expression="6*7")
        assert result["result"] == 42

    def test_build_skill_tools_skips_unknown(self):
        """配置里残留已删除的技能名，不应让构建失败。"""
        from app.runtime.skill_tool import build_skill_tools

        tools = build_skill_tools(["calculator", "no_such_skill_xyz"])
        assert [t.name for t in tools] == ["calculator"]

    def test_skill_tool_returns_readable_error(self):
        """技能不可用时返回可读错误，而不是抛异常中断整轮对话。"""
        from app.runtime.skill_tool import SkillTool
        from app.skills import get_skill_registry

        tool = SkillTool(get_skill_registry().get("search"))
        result = tool.execute(query="x")
        assert result.get("reason") == "not_configured"
        assert "未配置" in result["error"]

    def test_runner_supports_tool_calling(self):
        """运行时必须真的把工具接进模型调用，否则挂载等于白配。"""
        import ast
        from pathlib import Path

        src = Path("app/agents/runner.py").read_text(encoding="utf-8")
        ast.parse(src)
        assert "def _build_tool_registry" in src
        assert "tool_calls" in src, "应处理模型返回的工具调用"
        assert 'body["tools"] = tools' in src, "模型请求要带上 tools"
        assert "tool_call_id" in src, "工具结果要按 Function Calling 规范回灌"

    def test_frontend_skill_picker(self):
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        for marker in ("agSkills", "agToggleSkill", "agAggregate", "agRounds", "agSwitchCollab"):
            assert marker in html, f"缺少 {marker}"


class TestCustomTools:
    """自定义工具 CRUD。

    内置工具是代码（只读），自定义工具是配置（可增删改）。
    刻意不提供任意代码执行类型——配置式的 HTTP 与模板工具已覆盖大多数需求。
    """

    @staticmethod
    def _cleanup(client, name):
        client.delete(f"/api/tools/{name}")

    def test_list_merges_builtin_and_custom(self, client):
        d = client.get("/api/tools").json()["data"]
        assert d["builtin_count"] > 0
        assert "custom_count" in d
        builtin = [x for x in d["items"] if x["source"] == "builtin"]
        assert builtin and all(x["editable"] is False for x in builtin)

    def test_tool_types_declared(self, client):
        d = client.get("/api/tools/types").json()["data"]
        keys = {t["key"] for t in d["types"]}
        assert {"http", "template"} <= keys
        # 明确说明不提供代码执行
        assert "代码" in d["note"]

    def test_template_tool_crud_and_execute(self, client):
        name = "tpl_case_1"
        try:
            r = client.post(
                "/api/tools",
                json={
                    "name": name,
                    "description": "模板工具用例",
                    "tool_type": "template",
                    "parameters": [{"name": "topic", "type": "string", "description": "主题", "required": True}],
                    "config": {"template": "关于 {{topic}} 的要点："},
                },
            )
            assert r.status_code == 200

            # 真执行
            d = client.post(f"/api/tools/{name}/test", json={"args": {"topic": "知识库"}}).json()["data"]
            assert d["ok"] is True
            assert "知识库" in d["result"]["result"]

            # 更新
            r = client.put(
                f"/api/tools/{name}",
                json={
                    "name": name,
                    "description": "改后",
                    "tool_type": "template",
                    "parameters": [{"name": "topic", "type": "string", "required": True}],
                    "config": {"template": "新版 {{topic}}"},
                },
            )
            assert r.status_code == 200
            assert r.json()["data"]["description"] == "改后"

            # 启停
            r = client.post(f"/api/tools/{name}/toggle")
            assert r.json()["data"]["enabled"] is False
            client.post(f"/api/tools/{name}/toggle")
        finally:
            self._cleanup(client, name)

    def test_config_validation(self, client):
        """配置不合法要当场拒绝，不能存进去等调用时才炸。"""
        cases = [
            (
                "缺 url",
                {"tool_type": "http", "config": {}, "parameters": [{"name": "a", "type": "string", "required": True}]},
            ),
            (
                "url 无协议",
                {
                    "tool_type": "http",
                    "config": {"url": "example.com"},
                    "parameters": [{"name": "a", "type": "string", "required": True}],
                },
            ),
            (
                "模板为空",
                {
                    "tool_type": "template",
                    "config": {},
                    "parameters": [{"name": "a", "type": "string", "required": True}],
                },
            ),
            ("无参数", {"tool_type": "template", "config": {"template": "x"}, "parameters": []}),
            (
                "类型不支持",
                {"tool_type": "code", "config": {}, "parameters": [{"name": "a", "type": "string", "required": True}]},
            ),
        ]
        for label, body in cases:
            r = client.post("/api/tools", json={"name": f"bad_{abs(hash(label)) % 10000}", "description": "x", **body})
            assert r.status_code == 400, f"{label} 应被拒绝"

    def test_builtin_tools_protected(self, client):
        r = client.put(
            "/api/tools/calculator",
            json={
                "name": "calculator",
                "description": "x",
                "tool_type": "template",
                "parameters": [{"name": "a", "type": "string", "required": True}],
                "config": {"template": "x"},
            },
        )
        assert r.status_code == 400
        assert "内置" in r.json()["message"]

        r = client.delete("/api/tools/calculator")
        assert r.status_code == 400
        assert "内置" in r.json()["message"]

    def test_draft_test_before_save(self, client):
        """保存前就能验证配置跑不跑得通。"""
        d = client.post(
            "/api/tools/_draft-test",
            json={
                "tool": {
                    "name": "draft_x",
                    "description": "草稿",
                    "tool_type": "template",
                    "parameters": [{"name": "n", "type": "string", "required": True}],
                    "config": {"template": "值={{n}}"},
                },
                "args": {"n": "42"},
            },
        ).json()["data"]
        assert d["ok"] is True
        assert "42" in d["result"]["result"]

        # 配置不合法应被拒
        r = client.post(
            "/api/tools/_draft-test",
            json={
                "tool": {
                    "name": "draft_y",
                    "description": "x",
                    "tool_type": "http",
                    "parameters": [{"name": "a", "type": "string", "required": True}],
                    "config": {},
                },
                "args": {},
            },
        )
        assert r.status_code == 400

    def test_missing_required_param(self, client):
        name = "tpl_case_2"
        try:
            client.post(
                "/api/tools",
                json={
                    "name": name,
                    "description": "x",
                    "tool_type": "template",
                    "parameters": [{"name": "need", "type": "string", "required": True}],
                    "config": {"template": "{{need}}"},
                },
            )
            r = client.post(f"/api/tools/{name}/test", json={"args": {}})
            assert r.status_code == 400
            assert "参数" in r.json()["message"]
        finally:
            self._cleanup(client, name)

    def test_adapter_is_runtime_compatible(self):
        """适配器要能被运行时注册表接受，否则挂到智能体上也不生效。"""
        from app.runtime.tools import SimpleToolRegistry
        from app.tools.custom_tool import CustomToolAdapter

        adapter = CustomToolAdapter(
            {
                "name": "echo_text",
                "description": "回显",
                "tool_type": "template",
                "parameters": [{"name": "text", "type": "string", "required": True}],
                "config": {"template": "echo: {{text}}"},
            }
        )
        reg = SimpleToolRegistry([adapter])
        assert reg.get_schemas()
        result = reg.execute_tool("echo_text", text="hi")
        assert result["result"] == "echo: hi"

    def test_frontend_tool_management_wired(self):
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        for marker in ("toolNew", "toolEdit", "toolDel", "toolToggle", "toolTestDraft", "toolStat"):
            assert marker in html, f"缺少 {marker}"


class TestUXEnhancements:
    """四个体验包的前端接线检查。

    这些是纯前端改动，后端无新增接口，因此只做静态校验——
    确认入口都在，避免改样式时误删功能入口。
    """

    @staticmethod
    def _html():
        from pathlib import Path

        return Path("templates/index.html").read_text(encoding="utf-8")

    def test_chat_experience_wired(self):
        """消息级操作 + 导出 + 会话重命名。"""
        html = self._html()
        for marker in (
            "msgActs",
            "copyMsgEl",
            "regenMsg",
            "editMsg",
            "exportConv",
            "copyConv",
            "renameConv",
            "msg-acts",
        ):
            assert marker in html, f"缺少 {marker}"

    def test_msg_acts_only_on_hover(self):
        """操作按钮应 hover 才出现，否则每条消息都挂一排按钮太吵。"""
        html = self._html()
        assert ".msg:hover .msg-acts" in html
        assert "opacity:0" in html

    def test_kb_efficiency_wired(self):
        """批量操作 + 筛选 + 入库进度。"""
        html = self._html()
        for marker in (
            "kbDocFilterSet",
            "kbDocSelAll",
            "kbDocBatchDelete",
            "kbDocBatchReindex",
            "kbDocStat",
            "kbDocBatchBar",
        ):
            assert marker in html, f"缺少 {marker}"

    def test_kb_doc_polling(self):
        """有文档在处理时应自动轮询，否则切走再回来不知道跑到哪了。"""
        html = self._html()
        assert "kbDocSchedulePoll" in html
        assert "kbPollTimer" in html

    def test_global_efficiency_wired(self):
        """待办聚合 + 快捷键（第 167 轮删掉「最近访问」条：参考界面没有它）。"""
        html = self._html()
        for marker in ("afTodoBadge", "afBindShortcuts", "afLoadTodos", "afShortcutHelp"):
            assert marker in html, f"缺少 {marker}"

    def test_shortcuts_documented(self):
        """快捷键要有地方能查到，否则用户不知道有这功能。"""
        html = self._html()
        assert "afShortcutHelp" in html
        assert "Alt + 1~9" in html

    def test_cross_page_flow_wired(self):
        """跨页流转：对话→提示词、文档→PPT。"""
        html = self._html()
        for marker in ("msgToPrompt", "docToPPT", "存为提示词", "转 PPT"):
            assert marker in html, f"缺少 {marker}"

    def test_prompt_create_api_available(self, client):
        """跨页流转依赖提示词创建接口，确认它可用。"""
        r = client.post(
            "/api/prompts",
            json={
                "name": "流转用例提示词",
                "content": "请以 {{topic}} 为主题写一段介绍。",
            },
        )
        assert r.status_code in (200, 201)
        pid = (r.json().get("data") or {}).get("id")
        if pid:
            client.delete(f"/api/prompts/{pid}")

    def test_reindex_accepts_ids(self):
        """批量重入库依赖 /reindex 支持按 ids 指定。"""
        import ast
        from pathlib import Path

        src = Path("app/api/knowledge_base_api.py").read_text(encoding="utf-8")
        ast.parse(src)
        assert "reset_for_reindex" in src
        assert "ids" in src


class TestIndexQuestionLinks:
    """索引问题的多绑定与语义检索。

    早期是单绑定（在索引问题表上存 document_id），一个问题只能绑一个段落。
    改成 links 表后可以绑多个——同一问题在不同文档里都有精准答案时都绑上。
    """

    @staticmethod
    def _mkdoc(client, name="多绑定用例.md", content=None):
        from app.core.database import DatabaseFactory
        from app.models import Document

        content = content or "## 端口\n\n服务默认监听 8090 端口，可通过 docker-compose 启动。\n\n## 其他\n\n无关内容。"
        with DatabaseFactory.session_scope() as s:
            row = Document(
                file_name=name,
                knowledge_base_id=1,
                status="completed",
                content=content,
                chunk_count=1,
                metadata_json='{"chunk_size": 200, "chunk_overlap": 20, "strategy": "auto"}',
            )
            s.add(row)
            s.flush()
            return row.id

    @staticmethod
    def _rmdoc(doc_id):
        from app.core.database import DatabaseFactory
        from app.models import Document

        with DatabaseFactory.session_scope() as s:
            s.query(Document).filter(Document.id == doc_id).delete()

    def test_create_auto_vectorizes(self, client):
        """创建时应自动向量化，否则语义检索找不到它。"""
        r = client.post(
            "/api/knowledge-base/index-questions",
            json={"knowledge_base_id": 1, "question": "服务监听哪个端口", "answer": "默认 8090。"},
        )
        item = r.json()["data"]
        try:
            assert item.get("vectorized") is True
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{item['id']}")

    def test_semantic_match_across_wording(self, client):
        """字面不同但意思一样，应能匹配上——这是向量检索的价值。"""
        r = client.post(
            "/api/knowledge-base/index-questions",
            json={"knowledge_base_id": 1, "question": "服务监听哪个端口", "answer": "默认 8090。"},
        )
        qid = r.json()["data"]["id"]
        try:
            d = client.post(
                "/api/knowledge-base/index-questions/test", json={"query": "端口是多少", "kb_id": 1}
            ).json()["data"]
            assert d["count"] >= 1, "语义相同应能命中"
            top = d["hits"][0]
            assert top["breakdown"]["match"] == "semantic"
            assert top["score"] >= 0.5
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{qid}")

    def test_multi_binding_and_unique(self, client):
        """一个索引问题可绑多个段落，但同一段落不能重复绑。"""
        doc_id = self._mkdoc(client)
        r = client.post(
            "/api/knowledge-base/index-questions",
            json={"knowledge_base_id": 1, "question": "多绑定用例_端口", "answer": "x"},
        )
        qid = r.json()["data"]["id"]
        try:
            r1 = client.post(
                f"/api/knowledge-base/index-questions/{qid}/bind",
                json={"document_id": doc_id, "chunk_index": 0, "use_chunk_content": False},
            )
            assert r1.status_code == 200
            assert r1.json()["data"]["link_count"] == 1

            # 重复绑同一段落应被拒（应用层 + DB UNIQUE 双保险）
            r2 = client.post(
                f"/api/knowledge-base/index-questions/{qid}/bind", json={"document_id": doc_id, "chunk_index": 0}
            )
            assert r2.status_code == 400
            assert "已经绑定" in r2.json()["message"]
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{qid}")
            self._rmdoc(doc_id)

    def test_delete_single_link_keeps_question(self, client):
        """删绑定不能把索引问题一起删掉——它可能还绑着别的段落。"""
        doc_id = self._mkdoc(client)
        r = client.post(
            "/api/knowledge-base/index-questions",
            json={"knowledge_base_id": 1, "question": "删绑定用例", "answer": "x"},
        )
        qid = r.json()["data"]["id"]
        try:
            client.post(
                f"/api/knowledge-base/index-questions/{qid}/bind",
                json={"document_id": doc_id, "chunk_index": 0, "use_chunk_content": False},
            )
            links = client.get(f"/api/knowledge-base/index-questions/{qid}/links").json()["data"]
            assert links["total"] == 1

            r = client.delete(f"/api/knowledge-base/index-questions/{qid}/links/{links['links'][0]['id']}")
            assert r.status_code == 200
            assert r.json()["data"]["link_count"] == 0

            # 关键：问题本身还在
            assert client.get(f"/api/knowledge-base/index-questions/{qid}").status_code == 200
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{qid}")
            self._rmdoc(doc_id)

    def test_vector_status_endpoint(self, client):
        """向量状态要能反映「数据与向量是否同步」。"""
        d = client.get("/api/knowledge-base/index-questions/vector-status").json()["data"]
        assert d["collection"].startswith("index_questions")
        assert d["distance"] == "cosine"
        assert "in_sync" in d

    def test_delete_question_removes_links(self, client):
        """删索引问题要连带删掉它的绑定，不留孤儿记录。"""
        from app.core.database import DatabaseFactory
        from app.models import KBIndexQuestionLink

        doc_id = self._mkdoc(client)
        r = client.post(
            "/api/knowledge-base/index-questions", json={"knowledge_base_id": 1, "question": "孤儿用例", "answer": "x"}
        )
        qid = r.json()["data"]["id"]
        client.post(
            f"/api/knowledge-base/index-questions/{qid}/bind",
            json={"document_id": doc_id, "chunk_index": 0, "use_chunk_content": False},
        )
        client.delete(f"/api/knowledge-base/index-questions/{qid}")

        with DatabaseFactory.session_scope() as s:
            left = s.query(KBIndexQuestionLink).filter(KBIndexQuestionLink.question_id == qid).count()
        assert left == 0, "删除问题后不应残留绑定"
        self._rmdoc(doc_id)


class TestBatchGenerate:
    """批量生成假设性问题。

    逐个 chunk 调模型太慢（100 个 chunk 就是 100 次请求），
    因此按批处理：一次让模型为多个 chunk 各生成若干问题。
    """

    def test_chat_url_normalizes_v1(self):
        """base 带不带 /v1 都要能拼出正确地址。

        这是真实踩过的坑：knowledge_base_api 里少写一个 /v1，
        模型调用直接 404，而报错只说「模型调用失败」。
        """
        from app.core.provider_settings import chat_completions_url

        assert chat_completions_url("http://host:1234") == "http://host:1234/v1/chat/completions"
        assert chat_completions_url("http://host:1234/") == "http://host:1234/v1/chat/completions"
        assert chat_completions_url("http://host:1234/v1") == "http://host:1234/v1/chat/completions"
        assert chat_completions_url("") == ""

    def test_no_endpoint_missing_v1(self):
        """全项目的模型调用地址都应带 /v1——漏一个就是 404。"""
        import re
        from pathlib import Path

        bad = []
        for path in Path("app").rglob("*.py"):
            src = path.read_text(encoding="utf-8")
            for m in re.finditer(r'f"\{[^}]*base[^}]*\}/(chat/completions)"', src):
                bad.append(f"{path}: {m.group(0)}")
        assert not bad, f"这些地方少了 /v1：{bad}"

    def test_batch_generate_status_endpoint(self, client):
        d = client.get("/api/knowledge-base/index-questions/batch-generate-status").json()["data"]
        for key in ("running", "total_chunks", "processed_chunks", "created_questions", "stale"):
            assert key in d

    def test_batch_generate_rejects_when_running(self, client):
        """已有任务在执行时应拒绝新任务，避免并发把模型打爆。

        第 134 轮：进度不再在进程内 dict 里，而是共享状态文件；
        判定必须读文件（另一个副本看到的 running 同样要算数）。
        """
        import json
        import time

        from app.api.knowledge_base_api import _batch_state_path

        state_path = _batch_state_path()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps(
                {"running": True, "updated_at_epoch": time.time(), "run_token": "other-replica"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        try:
            r = client.post("/api/knowledge-base/index-questions/batch-generate", json={"questions_per_chunk": 2})
            assert r.status_code == 400
            assert "已有批量任务" in r.json()["message"]
        finally:
            state_path.unlink(missing_ok=True)

    def test_batch_generate_no_documents(self, client):
        """没有可处理段落时要给出明确说明，而不是静默什么都不做。"""
        from app.api.knowledge_base_api import _batch_state_path

        state_path = _batch_state_path()
        state_path.unlink(missing_ok=True)
        # 用一个不存在的知识库，确保收集不到段落
        r = client.post(
            "/api/knowledge-base/index-questions/batch-generate",
            json={"knowledge_base_id": 999999, "max_chunks": 5},
        )
        assert r.status_code == 200  # 后台提交成功
        # 后台任务在 TestClient 返回前跑完：状态必须回到 running=False
        status = client.get("/api/knowledge-base/index-questions/batch-generate-status").json()["data"]
        assert status["running"] is False
        assert "没有可处理的段落" in status["message"]

    def test_batch_request_validation(self, client):
        """参数越界要拒绝。"""
        r = client.post("/api/knowledge-base/index-questions/batch-generate", json={"questions_per_chunk": 99})
        assert r.status_code == 422  # 超过上限 10

    def test_collect_chunks_skips_empty(self, client):
        """空内容的段落不该被送去生成问题——浪费调用且问不出东西。"""
        from app.api.knowledge_base_api import BatchGenerateRequest, _collect_chunks

        payload = BatchGenerateRequest(knowledge_base_id=999999, max_chunks=5)
        assert _collect_chunks(payload) == []

    def test_list_exposes_link_count(self, client):
        """列表要带绑定数量——多绑定后「是否已绑定」看单个字段不够。"""
        from app.core.database import DatabaseFactory
        from app.models import Document

        with DatabaseFactory.session_scope() as s:
            row = Document(
                file_name="计数用例.md",
                knowledge_base_id=1,
                status="completed",
                content="## 段落\n\n用于验证绑定计数。",
                chunk_count=1,
                metadata_json='{"chunk_size": 200, "chunk_overlap": 20, "strategy": "auto"}',
            )
            s.add(row)
            s.flush()
            doc_id = row.id

        r = client.post(
            "/api/knowledge-base/index-questions",
            json={"knowledge_base_id": 1, "question": "计数用例_问题", "answer": "x"},
        )
        qid = r.json()["data"]["id"]
        try:
            # 未绑定时为 0
            d = client.get("/api/knowledge-base/index-questions?kb_id=1").json()["data"]
            me = [x for x in d["items"] if x["id"] == qid][0]
            assert me["link_count"] == 0

            client.post(
                f"/api/knowledge-base/index-questions/{qid}/bind",
                json={"document_id": doc_id, "chunk_index": 0, "use_chunk_content": False},
            )

            d = client.get("/api/knowledge-base/index-questions?kb_id=1").json()["data"]
            me = [x for x in d["items"] if x["id"] == qid][0]
            assert me["link_count"] == 1, "绑定后计数应更新"

            # 详情也要带
            detail = client.get(f"/api/knowledge-base/index-questions/{qid}").json()["data"]
            assert detail["link_count"] == 1
        finally:
            client.delete(f"/api/knowledge-base/index-questions/{qid}")
            with DatabaseFactory.session_scope() as s:
                s.query(Document).filter(Document.id == doc_id).delete()

    def test_frontend_multi_binding_and_batch(self):
        """前端要有绑定管理入口与批量生成入口。"""
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        for marker in ("iqLoadLinks", "iqDeleteLink", "iqBatchOpen", "iqBatchStart", "iqBatchPoll", "批量生成问题"):
            assert marker in html, f"缺少 {marker}"

    def test_chunk_split_uses_filename_extension(self, client):
        """切分时要能从 file_name 取到扩展名。

        真实踩过的坑：切分时用 file_path 取扩展名，但 file_path 可能为空
        （手工登记或迁移来的数据），而 file_name 明明有 .md。
        结果 Markdown 被当成纯文本，整篇切一块——标题切分完全没生效，
        绑定精度直接归零：所有查询都命中同一段。
        """
        from app.core.database import DatabaseFactory
        from app.models import Document

        doc = "\n\n".join(f"## 第 {i} 节\n\n这是第 {i} 节的内容，用于验证标题切分是否生效。" for i in range(1, 4))
        with DatabaseFactory.session_scope() as s:
            row = Document(
                file_name="切分验证.md",
                knowledge_base_id=1,
                status="completed",
                content=doc,
                chunk_count=3,
                file_path=None,  # 关键：路径为空，只能靠 file_name
                metadata_json='{"chunk_size": 200, "chunk_overlap": 20, "strategy": "heading"}',
            )
            s.add(row)
            s.flush()
            doc_id = row.id

        try:
            d = client.get(f"/api/knowledge-base/documents/{doc_id}/chunks").json()["data"]
            assert d["total"] >= 3, f"Markdown 按标题应切出多段，实际 {d['total']} 段"
            # 各段内容应不同，而不是整篇重复
            previews = [c["preview"] for c in d["chunks"]]
            assert len(set(previews)) == len(previews), "各段内容不应相同"
        finally:
            with DatabaseFactory.session_scope() as s:
                s.query(Document).filter(Document.id == doc_id).delete()


class TestRetrievalStrategies:
    """检索策略。

    这些策略是**召回后的加工层**，不改变基础召回链路。
    测试重点是算法逻辑与降级行为，而非端到端效果——
    效果取决于数据（MMR 只在内容重复时才有差异）。
    """

    def test_strategy_list_endpoint(self, client):
        d = client.get("/api/knowledge-base/retrieval-strategies").json()["data"]
        keys = {x["key"] for x in d["items"]}
        assert {"none", "mmr", "multi_query", "rerank", "parent_child"} <= keys
        # 每项都要有适用场景说明，否则用户面对术语无从选起
        for item in d["items"]:
            assert item["name"] and item["desc"] and item["when"]

    def test_mmr_prefers_diverse_when_scores_close(self):
        """分数接近时，MMR 应牺牲一点相关性换多样性。

        这是 MMR 的核心价值：避免返回三条说同一件事的内容。
        """
        from app.rag.retrieval_strategies import mmr_select

        hits = [
            {"content": "服务默认监听 8090 端口，可通过该端口访问界面", "score": 0.90},
            {"content": "服务默认监听 8090 端口，可通过该端口访问界面", "score": 0.89},
            {"content": "备份目录位于 data/backup，建议每天凌晨执行", "score": 0.85},
        ]
        picked = mmr_select(hits, top_k=2, score_kind="similarity", lambda_param=0.5)
        texts = [h["content"] for h in picked]
        assert any("备份" in t for t in texts), "分数接近时应选入不同内容"

    def test_mmr_respects_distance_semantics(self):
        """向量模式给的是距离（越小越好），MMR 不能当成相似度用。

        这是实际踩过的坑：把距离当相似度，MMR 会把最不相关的排到最前。
        """
        from app.rag.retrieval_strategies import mmr_select

        hits = [
            {"content": "完全不相关的内容", "score": 0.95},  # 距离大 = 最不相关
            {"content": "有点相关", "score": 0.40},
            {"content": "最相关的内容", "score": 0.10},  # 距离小 = 最相关
        ]
        picked = mmr_select(hits, top_k=1, score_kind="distance")
        assert "最相关" in picked[0]["content"], "距离模式下应选距离最小的"

    def test_mmr_handles_tiny_input(self):
        """候选少于目标数时直接返回，且顺序要正确。"""
        from app.rag.retrieval_strategies import mmr_select

        hits = [{"content": "A", "score": 0.5}, {"content": "B", "score": 0.9}]
        assert len(mmr_select(hits, top_k=5, score_kind="similarity")) == 2
        assert mmr_select([], top_k=3) == []

        # 距离模式下顺序应反转（距离小的在前）
        dist = [{"content": "远", "score": 0.9}, {"content": "近", "score": 0.1}]
        assert mmr_select(dist, top_k=5, score_kind="distance")[0]["content"] == "近"

    @pytest.mark.asyncio
    async def test_apply_strategy_degrades_gracefully(self):
        """策略出问题时必须降级，不能让检索整个失败。"""
        from app.rag.retrieval_strategies import apply_strategy

        hits = [{"content": "内容一", "score": 0.5}, {"content": "内容二", "score": 0.3}]

        # 未知策略 → 原样返回并说明
        out, applied, note = await apply_strategy("q", hits, 2, "不存在的策略")
        assert out == hits
        assert "未知策略" in note

        # none → 不做加工
        out, applied, note = await apply_strategy("q", hits, 2, "none")
        assert applied == "none"

    def test_search_accepts_strategy_param(self, client):
        """接口要接受 strategy 参数，并在响应里回传实际生效的策略。"""
        r = client.post("/api/knowledge-base/search", json={"query": "任意查询", "top_k": 3, "strategy": "mmr"})
        assert r.status_code == 200
        d = r.json()["data"]
        assert "strategy" in d
        assert "requested" in d["strategy"] and "applied" in d["strategy"]


class TestChatStreamControl:
    """流式生成的可中断性。

    没有停止按钮时，长回答只能干等或刷新（刷新会把已生成内容也丢掉）。
    这组测试守住三个点：有停止入口、请求可中断、中断后保留已生成内容。
    """

    def test_has_stop_button_and_abort(self):
        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert 'id="stopBtn"' in html, "缺少停止按钮"
        assert "window.stopGen=" in html, "缺少停止函数"
        assert "AbortController" in html, "流式请求未接入中断控制"
        assert "signal:ctrl.signal" in html, "fetch 未传 signal，无法中断"

    def test_keeps_partial_content_on_interrupt(self):
        """中断/出错时要保留已生成内容，不能直接丢弃。"""
        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert "AbortError" in html, "未区分用户主动停止"
        assert "已停止生成" in html, "缺少停止后的状态提示"
        assert "生成中断" in html, "网络中断时缺少提示"

    def test_stop_button_visibility_toggles(self):
        """生成时显示停止、结束后隐藏。"""
        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert "stopBtn')" in html and "style.display=''" in html
        assert "style.display='none'" in html


    def test_content_generation_can_stop(self):
        """内容生成同样要能中断——生成动辄几十秒，不能只能干等。"""
        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert 'id="ctStopBtn"' in html, "内容生成缺少停止按钮"
        assert "window.ctStop=" in html, "缺少停止函数"
        assert "__ctAbort" in html, "未接入 AbortController"

    def test_all_streams_are_abortable(self):
        """所有流式读取点都必须可中断。

        对话页、内容生成页、运行时控制台——三处都要，
        漏一处用户在那个功能里就得干等。
        """
        idx = Path("templates/index.html").read_text(encoding="utf-8")
        rt = Path("templates/runtime.html").read_text(encoding="utf-8")
        assert "signal:ctrl.signal" in idx, "对话页未接中断"
        assert "signal:ctrl.signal" in idx[idx.find("registerPage('content'"):], "内容生成页未接中断"
        assert "abortController.signal" in rt, "运行时控制台未接中断"


    def test_content_records_can_be_copied(self):
        """生成记录要能复制。

        第 186 轮：参考站的「我的报告」只有 标题/最近编辑/操作 三列，
        没有勾选列与批量删除 —— 那条批量功能随列一起撤了（用户裁定「多余的先不要」）。
        """
        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert "crCopy(" in html, "缺少复制"

    def test_template_vars_are_remembered(self):
        """同一模板的变量填过一次要记住，下次自动带出。"""
        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert "af-ctvar" in html, "未做变量记忆"
        assert "ctRestoreVars" in html, "未回填记忆值"
        assert "ctClearVars" in html, "缺少清空记忆入口（要给用户反悔的机会）"


class TestSortUI:



    """列表排序的前端交互。

    后端排序做好了但界面没有入口，等于没做——这里守住那个入口。
    """

    def test_sort_helpers_exist(self):
        html = Path("templates/index.html").read_text(encoding="utf-8")
        for fn in ("window.sortTh=", "window.sortBy=", "window.sortQuery="):
            assert fn in html, f"缺少 {fn}"

    def test_lists_wire_sort_params(self):
        """三个列表都要把排序参数带进请求。"""
        html = Path("templates/index.html").read_text(encoding="utf-8")
        for page in ("conversations", "kbDocs", "iq"):
            assert f"sortQuery('{page}')" in html, f"{page} 未接入排序"

    def test_sort_headers_are_dynamic(self):
        """表头要动态生成，否则排序箭头不会更新。"""
        html = Path("templates/index.html").read_text(encoding="utf-8")
        for tid in ("convThead", "kbThead", "iqThead"):
            assert f'id="{tid}"' in html, f"缺少动态表头容器 {tid}"

    def test_sort_cycles_back_to_default(self):
        """三次点击要能回到默认顺序——否则用户回不到初始视图。"""
        html = Path("templates/index.html").read_text(encoding="utf-8")
        assert "delete window.__sort[page]" in html


class TestWorkflowPromptRef:

    """工作流节点引用提示词。"""

    def _mk_prompt(self, client, content):
        return client.post("/api/prompts", json={"name": "工作流引用提示词", "content": content}).json()["data"]

    def _mk_workflow(self, client, prompt_id, version=None):
        config = {"prompt_id": str(prompt_id)}
        if version:
            config["prompt_version"] = str(version)
        wf = {
            "id": "wf_ref_test",
            "name": "引用测试",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "name": "开始", "config": {}},
                {"id": "llm", "type": "agent", "name": "生成", "config": config},
            ],
            "edges": [{"from": "start", "to": "llm"}],
        }
        client.post("/api/workflows", json=wf)
        return wf

    def test_follows_current_version(self, client):
        """未指定版本时跟随当前版本——改提示词后工作流自动用新版。"""
        p = self._mk_prompt(client, "第一版：{{q}}")
        try:
            self._mk_workflow(client, p["id"])
            ref = client.get("/api/workflows/wf_ref_test/prompts").json()["data"]["references"][0]
            assert ref["version"] == 1
            assert "第一版" in ref["content"]

            client.post(f"/api/prompts/{p['id']}/versions", json={"content": "第二版：{{q}}", "note": "v2"})
            ref = client.get("/api/workflows/wf_ref_test/prompts").json()["data"]["references"][0]
            assert ref["version"] == 2, "未锁定版本时应自动跟随当前版本"
            assert "第二版" in ref["content"]
        finally:
            client.delete("/api/workflows/wf_ref_test")
            client.delete(f"/api/prompts/{p['id']}")

    def test_pinned_version(self, client):
        """锁定版本时取指定版本，不受新版本影响。"""
        p = self._mk_prompt(client, "锁定版：{{q}}")
        try:
            client.post(f"/api/prompts/{p['id']}/versions", json={"content": "新版本：{{q}}"})
            self._mk_workflow(client, p["id"], version=1)
            ref = client.get("/api/workflows/wf_ref_test/prompts").json()["data"]["references"][0]
            assert ref["version"] == 1
            assert ref["is_current"] is False
        finally:
            client.delete("/api/workflows/wf_ref_test")
            client.delete(f"/api/prompts/{p['id']}")

    def test_invalid_reference_reports_error(self, client):
        """引用失效时给出明确错误，而不是静默忽略。"""
        self._mk_workflow(client, 999999)
        try:
            ref = client.get("/api/workflows/wf_ref_test/prompts").json()["data"]["references"][0]
            assert ref["error"] and "不存在" in ref["error"]
        finally:
            client.delete("/api/workflows/wf_ref_test")

    def test_nodes_without_ref_excluded(self, client):
        wf = {
            "id": "wf_ref_test",
            "name": "无引用",
            "entry": "start",
            "nodes": [{"id": "start", "type": "start", "name": "开始", "config": {}}],
            "edges": [],
        }
        client.post("/api/workflows", json=wf)
        try:
            data = client.get("/api/workflows/wf_ref_test/prompts").json()["data"]
            assert data["references"] == []
        finally:
            client.delete("/api/workflows/wf_ref_test")

    def test_resolve_not_found(self, client):
        assert client.get("/api/workflows/not_exist_wf/prompts").status_code == 404


@pytest.mark.usefixtures("scripted_runtime")
class TestRunPagination:
    """运行记录分页。

    用脚本模型跑：本用例只关心「两页不重叠、total 是总数」，
    真的去调模型会让一条分页用例等上四分钟。
    """

    def test_offset_no_overlap(self, client):
        for i in range(4):
            client.post("/api/runtime/run", json={"task": f"分页用例{i}", "strategy": "react", "max_steps": 1})

        p1 = client.get("/api/runtime/runs?limit=2&offset=0").json()
        p2 = client.get("/api/runtime/runs?limit=2&offset=2").json()
        assert p1["count"] == 2 and p2["count"] == 2
        assert not ({r["run_id"] for r in p1["runs"]} & {r["run_id"] for r in p2["runs"]}), "两页不应重叠"
        assert p1["total"] == p2["total"], "total 应是记录总数而非本页条数"

    def test_offset_beyond_total(self, client):
        data = client.get("/api/runtime/runs?limit=5&offset=99999").json()
        assert data["count"] == 0
        assert data["total"] >= 0


class TestPPTTemplates:
    """PPT 模板库与多版式渲染。"""

    def test_layout_catalog(self, client):
        """版式清单应包含全部 7 种。"""
        items = client.get("/api/ppt/layouts").json()["data"]
        keys = {x["key"] for x in items}
        assert {"cover", "toc", "section", "content", "two_col", "quote", "end"} <= keys

    def test_builtin_templates(self, client):
        data = client.get("/api/ppt/templates").json()["data"]
        assert data["total"] >= 6
        builtin = [t for t in data["items"] if t["is_builtin"]]
        assert len(builtin) >= 6
        for t in builtin:
            assert t["style"], "内置模板必须带风格参数"
            assert {"title_size", "body_size", "align", "decor"} <= set(t["style"])

    def test_filter_by_category(self, client):
        data = client.get("/api/ppt/templates?category=商务").json()["data"]
        assert data["items"], "商务类应至少有一个模板"
        assert all(t["category"] == "商务" for t in data["items"])

    def test_custom_template_crud(self, client):
        tpl = client.post(
            "/api/ppt/templates",
            json={
                "name": "单元测试模板",
                "category": "自定义",
                "theme": "dark",
                "style": {"title_size": 44, "body_size": 20, "align": "left", "decor": "dot"},
            },
        ).json()["data"]
        assert tpl["key"] == f"custom:{tpl['id']}"
        assert tpl["is_builtin"] is False

        updated = client.put(
            f"/api/ppt/templates/{tpl['id']}",
            json={
                "name": "单元测试模板V2",
                "category": "自定义",
                "theme": "dark",
                "style": {"title_size": 46, "body_size": 21, "align": "center", "decor": "line"},
            },
        ).json()["data"]
        assert updated["name"] == "单元测试模板V2"
        assert updated["style"]["align"] == "center"

        assert client.delete(f"/api/ppt/templates/{tpl['id']}").status_code == 200
        assert client.put(f"/api/ppt/templates/{tpl['id']}", json={"name": "x", "theme": "blue"}).status_code == 404

    def test_duplicate_name_includes_builtin(self, client):
        """自定义模板不能与内置模板重名，否则界面上无法分辨。"""
        resp = client.post("/api/ppt/templates", json={"name": "商务简报", "theme": "blue"})
        assert resp.status_code == 400
        assert "内置" in resp.json()["message"]

    def test_unknown_theme_rejected(self, client):
        assert client.post("/api/ppt/templates", json={"name": "主题测试", "theme": "nope"}).status_code == 400

    def test_preview_renders_all_layouts(self, client):
        """预览应把 7 种版式都渲染出来，便于直观比较模板。"""
        html = client.get("/api/ppt/templates/business/preview").text
        layouts = set(re.findall(r'data-layout="(\w+)"', html))
        assert {"cover", "toc", "section", "content", "two_col", "quote", "end"} <= layouts
        assert 'class="cols"' in html, "双栏版式应有对应结构"
        assert 'class="quote"' in html, "引用版式应有对应结构"

    def test_slide_layout_roundtrip(self, client):
        """版式与各版式专属字段必须能存住——Pydantic 丢字段会让版式失效。

        **不经过模型**：本用例守的是「PUT → 存库 → GET → 导出」这条链路，
        与大纲是怎么生成的无关。原来它先调 ``/api/ppt/generate`` 拿一个 id，
        模型不可用时直接 ``return``——**在无模型的环境里它一条都没断言**，
        是个对旧代码也全绿的假守卫。这里改为直接建记录。
        """
        import json as _json

        from app.core.database import DatabaseFactory
        from app.models import Presentation

        with DatabaseFactory.session_scope() as session:
            record = Presentation(
                title="往返测试",
                topic="往返测试",
                theme="blue",
                template_key="business",
                slides_json=_json.dumps(
                    [{"title": "封面", "points": ["副标题"], "layout": "cover"}], ensure_ascii=False
                ),
                slide_count=1,
                model="test",
            )
            session.add(record)
            session.flush()
            pid = record.id

        try:
            slides = [
                {"layout": "cover", "title": "封面", "points": ["副标题"]},
                {
                    "layout": "two_col",
                    "title": "对比",
                    "left_title": "优势",
                    "right_title": "局限",
                    "left": ["快", "省"],
                    "right": ["弱", "贵"],
                },
                {"layout": "quote", "quote": "少即是多", "source": "某设计师"},
            ]
            assert client.put(f"/api/ppt/{pid}", json={"slides": slides}).status_code == 200
            back = client.get(f"/api/ppt/{pid}").json()["data"]["slides"]
            assert back[0]["layout"] == "cover"
            assert back[1]["layout"] == "two_col"
            assert back[1]["left"] == ["快", "省"], "双栏内容不应丢失"
            assert back[2]["source"] == "某设计师", "引用出处不应丢失"

            html = client.get(f"/api/ppt/{pid}/export").text
            rendered = re.findall(r'data-layout="(\w+)"', html)
            assert "two_col" in rendered and "quote" in rendered
        finally:
            client.delete(f"/api/ppt/{pid}")

    def test_delete_template_in_use_rejected(self, client):
        """已被文稿引用的模板不能删，否则文稿会失去样式。"""
        from app.core.database import DatabaseFactory
        from app.models import Presentation

        tpl = client.post("/api/ppt/templates", json={"name": "被引用的模板", "theme": "blue"}).json()["data"]
        try:
            with DatabaseFactory.session_scope() as s:
                s.add(
                    Presentation(
                        title="引用测试",
                        theme="blue",
                        template_key=f"custom:{tpl['id']}",
                        slides_json="[]",
                        slide_count=0,
                    )
                )
            resp = client.delete(f"/api/ppt/templates/{tpl['id']}")
            assert resp.status_code == 400
            assert "使用" in resp.json()["message"]
        finally:
            with DatabaseFactory.session_scope() as s:
                s.query(Presentation).filter(Presentation.title == "引用测试").delete()
            client.delete(f"/api/ppt/templates/{tpl['id']}")


class TestAgentOrchestrationUI:
    """智能体编排页：三栏布局（列表 / 配置 / 调试）。

    页面是纯前端产物，这里做静态校验——确认关键结构与交互入口都在，
    避免改样式时误删某个功能入口而无人察觉。
    """

    @staticmethod
    def _page() -> str:
        from pathlib import Path

        src = Path("templates/index.html").read_text(encoding="utf-8")
        i = src.index("registerPage('agents'")
        j = src.index("页面：工具市场", i)
        return src[i:j]

    def test_list_and_detail_layout(self):
        """第 161 轮起是「列表态 + 详情态」两态：入口是一张应用列表，配置与调试在详情里。"""
        page = self._page()
        for marker in [
            'id="agListPane"', 'id="agTb"', 'id="agListMeta"',
            'id="agDetailPane"', 'class="agp"', 'id="agMain"', 'id="agDebug"',
        ]:
            assert marker in page, f"缺少 {marker}"

    def test_config_sections_present(self):
        page = self._page()
        for marker in ("基本信息", "模型与参数", "提示词", "工具", "知识库", "协作配置"):
            assert marker in page, f"配置区缺少「{marker}」"

    def test_reuses_shared_model_selector(self):
        """模型选择要复用统一组件，否则各页状态会不一致。"""
        page = self._page()
        assert "modelOptions('text')" in page
        assert "agModelOptions" in page

    def test_interaction_entrypoints(self):
        page = self._page()
        for fn in (
            "agNew",
            "agSelect",
            "agSave",
            "agToggleEnabled",
            "agDelete",
            "agRun",
            "agSwitchType",
            "agToggleTool",
            "agToggleKb",
            "agToggleMember",
        ):
            assert fn in page, f"缺少交互入口 {fn}"

    def test_no_implicit_global_event(self):
        """不要在事件处理器里用隐式全局 event，严格模式下不可靠。"""
        page = self._page()
        assert "event.target" not in page

    def test_meta_endpoint_complete(self, client):
        d = client.get("/api/agents/meta").json()["data"]
        # 第 115 轮 W23：这里的 "strategies" 去掉了（见
        # ``test_the_agent_has_no_unwired_strategy_knob``）—— 界面能选而链路不读的旋钮，
        # 不该再由 meta 端点替它背书。
        for key in ("collaboration_modes", "tools", "knowledge_bases", "default_model"):
            assert key in d, f"meta 缺少 {key}"
        assert d["collaboration_modes"], "协作模式不应为空"

    def test_multi_agent_roundtrip(self, client):
        """多智能体成员与协作模式必须能存住并读回。"""
        a1 = client.post("/api/agents", json={"name": "编排用例甲", "agent_type": "single"}).json()["data"]
        a2 = client.post("/api/agents", json={"name": "编排用例乙", "agent_type": "single"}).json()["data"]
        m = client.post(
            "/api/agents",
            json={
                "name": "编排用例组",
                "agent_type": "multi",
                "members": [a1["id"], a2["id"]],
                "collaboration_mode": "parallel",
            },
        ).json()["data"]
        try:
            back = client.get(f"/api/agents/{m['id']}").json()["data"]
            assert back["agent_type"] == "multi"
            assert sorted(back["members"]) == sorted([a1["id"], a2["id"]])
            assert back["collaboration_mode"] == "parallel"

            # 改协作模式
            client.put(
                f"/api/agents/{m['id']}",
                json={
                    "name": "编排用例组",
                    "agent_type": "multi",
                    "members": [a1["id"], a2["id"]],
                    "collaboration_mode": "hierarchical",
                },
            )
            again = client.get(f"/api/agents/{m['id']}").json()["data"]
            assert again["collaboration_mode"] == "hierarchical"
        finally:
            for x in (m, a2, a1):
                client.delete(f"/api/agents/{x['id']}")

    def test_prompt_reference_roundtrip(self, client):
        """引用提示词库时 prompt_id 必须存住——它决定提示词从哪来。"""
        a = client.post(
            "/api/agents",
            json={
                "name": "提示词引用用例",
                "agent_type": "single",
                "prompt_id": 42,
            },
        ).json()["data"]
        try:
            back = client.get(f"/api/agents/{a['id']}").json()["data"]
            assert back["prompt_id"] == 42
        finally:
            client.delete(f"/api/agents/{a['id']}")


class TestModelConfigAPI:
    """模型配置管理：把「能选择的」做成可选择的。"""

    def test_kinds_catalog(self, client):
        d = client.get("/api/models/kinds").json()["data"]
        # 第 677/806/815 轮：类型清单跟着参考站一路扩到 8 类（+ 内部 sparse）
        assert {k["key"] for k in d["kinds"]} == {
            "text", "vision", "embedding", "sparse",
            "stt", "tts", "tti", "reranker", "ocr",
        }
        assert d["providers"], "提供商清单不应为空"

    def test_env_configs_auto_imported(self, client):
        """首次访问应把环境变量里的配置导入，让界面能看到当前在用的模型。"""
        d = client.get("/api/models/providers").json()["data"]
        assert d["items"], "应自动导入环境变量中的模型配置"
        # 第 815 轮：类型扩到 8 类（+ 内部 sparse），effective 也跟着多五类
        assert set(d["effective"]) == {
            "text", "vision", "embedding", "sparse",
            "stt", "tts", "tti", "reranker", "ocr",
        }
        for k, v in d["effective"].items():
            assert "model" in v and "source" in v

    def test_activate_takes_effect(self, client):
        """设为当前后，解析层必须立即返回新配置——这是「可选择」的关键。"""
        from app.core.provider_settings import text_settings

        before = text_settings()
        created = client.post(
            "/api/models/providers",
            json={
                "kind": "text",
                "name": "切换验证模型",
                "provider": "custom",
                "model": "test-model-xyz",
                "base": "http://127.0.0.1:59999",
                "api_key": "sk-x",
            },
        ).json()["data"]
        try:
            assert created["is_default"] is False, "同类已有默认项时新增不应抢占"
            assert client.post(f"/api/models/providers/{created['id']}/activate").status_code == 200

            after = text_settings()
            assert after["model"] == "test-model-xyz"
            assert after["source"] == "database"

            # 同类默认唯一
            items = client.get("/api/models/providers?kind=text").json()["data"]["items"]
            assert len([x for x in items if x["is_default"]]) == 1
        finally:
            client.delete(f"/api/models/providers/{created['id']}")

        restored = text_settings()
        assert restored["model"] == before["model"], "删除默认项后应自动回落到原配置"

    def test_key_masked_in_response(self, client):
        created = client.post(
            "/api/models/providers",
            json={"kind": "text", "name": "脱敏验证模型", "model": "m", "base": "http://x", "api_key": "sk-secret"},
        ).json()["data"]
        try:
            assert created["api_key"] == "", "响应不应回传密钥明文"
            assert created["has_key"] is True
        finally:
            client.delete(f"/api/models/providers/{created['id']}")

    def test_update_keeps_key_when_blank(self, client):
        created = client.post(
            "/api/models/providers",
            json={"kind": "vision", "name": "密钥保留验证", "model": "m", "base": "http://x", "api_key": "sk-keep"},
        ).json()["data"]
        try:
            updated = client.put(
                f"/api/models/providers/{created['id']}",
                json={"kind": "vision", "name": "密钥保留验证V2", "model": "m2", "base": "http://x", "api_key": ""},
            ).json()["data"]
            assert updated["has_key"] is True, "密钥留空表示不修改，不应被清空"
            assert updated["name"] == "密钥保留验证V2"
        finally:
            client.delete(f"/api/models/providers/{created['id']}")

    def test_default_reassigned_on_delete(self, client):
        """删掉默认项后不能出现「该类没有默认」的真空。"""
        first = client.post(
            "/api/models/providers", json={"kind": "sparse", "name": "稀疏A", "model": "a", "base": "http://x"}
        ).json()["data"]
        second = client.post(
            "/api/models/providers", json={"kind": "sparse", "name": "稀疏B", "model": "b", "base": "http://x"}
        ).json()["data"]
        try:
            client.post(f"/api/models/providers/{second['id']}/activate")
            assert client.delete(f"/api/models/providers/{second['id']}").status_code == 200
            items = client.get("/api/models/providers?kind=sparse").json()["data"]["items"]
            assert any(x["is_default"] for x in items), "应自动把同类另一条提升为默认"
        finally:
            for x in (first, second):
                client.delete(f"/api/models/providers/{x['id']}")

    def test_extras_are_persisted_and_survive_the_enable_toggle(self, client):
        """0018 的四项要真落库，且「取消启用」这种只改一个字段的 PUT 不能把它们抹掉。

        PUT 是**无条件覆盖**：界面行内的「取消」必须把四项原样回填
        （前端那侧由 ``test_frontend_pages.TestModelProviderExtrasSurviveEveryWrite`` 钉住），
        这里从接口侧确认回填之后确实一个都没丢。
        """
        created = client.post(
            "/api/models/providers",
            json={
                "kind": "text",
                "name": "扩展字段验证",
                "model": "m",
                "base": "http://x",
                "visibility": "public",
                "context_length": 32768,
                "context_words": 32000,
                "monitor": True,
            },
        ).json()["data"]
        try:
            assert created["visibility"] == "public"
            assert created["visibility_text"] == "公用", "权限的中文文案没跟上"
            assert created["context_length"] == 32768
            assert created["context_words"] == 32000
            assert created["monitor"] is True
            assert created["creator"], "创建者不该为空（鉴权关闭时按参考站落 admin）"

            toggled = client.put(
                f"/api/models/providers/{created['id']}",
                json={
                    "kind": created["kind"],
                    "name": created["name"],
                    "provider": created["provider"],
                    "model": created["model"],
                    "base": created["base"],
                    "dimension": created["dimension"],
                    "enabled": False,
                    "remark": created["remark"],
                    "visibility": created["visibility"],
                    "context_length": created["context_length"],
                    "context_words": created["context_words"],
                    "monitor": created["monitor"],
                },
            ).json()["data"]
            assert toggled["enabled"] is False
            assert toggled["visibility"] == "public", "只改启用状态却把权限改回私有了"
            assert toggled["context_length"] == 32768, "只改启用状态却把上下文长度清空了"
            assert toggled["context_words"] == 32000
            assert toggled["monitor"] is True
            assert toggled["creator"] == created["creator"], "编辑不该改创建者"
        finally:
            client.delete(f"/api/models/providers/{created['id']}")

    def test_validation(self, client):
        assert client.post("/api/models/providers", json={"kind": "nope", "name": "X"}).status_code == 400
        assert client.put("/api/models/providers/999999", json={"kind": "text", "name": "X"}).status_code == 404
        assert client.delete("/api/models/providers/999999").status_code == 404

    def test_embed_settings_model_override(self, client):
        """知识库指定的向量模型只在远程服务可用时生效。"""
        from app.core.provider_settings import embed_settings

        base = embed_settings()
        overridden = embed_settings(model_override="custom-embed-model")
        if base["base"]:
            assert overridden["model"] == "custom-embed-model"
            assert overridden["model_overridden"] is True
        else:
            assert overridden["model"] == base["model"], "无远程服务时不应套用远程模型名"


class TestModelSelectionWiring:
    """各处接入模型选择的接线检查。

    后端能力齐了不代表界面上能用——这里同时校验解析层与前端接线。
    """

    def test_text_settings_resolves_by_model(self, client):
        """指定模型时应按该模型解析地址与密钥，而不是一律用全局默认。"""
        from app.core.provider_settings import text_settings

        default = text_settings()
        created = client.post(
            "/api/models/providers",
            json={
                "kind": "text",
                "name": "接线验证模型",
                "provider": "custom",
                "model": "wiring-test-model",
                "base": "http://127.0.0.1:59998",
                "api_key": "sk-x",
            },
        ).json()["data"]
        try:
            s = text_settings(model="wiring-test-model")
            assert s["model"] == "wiring-test-model"
            assert s["base"] == "http://127.0.0.1:59998", "应使用该模型自己的地址"
            assert s["model_overridden"] is True
        finally:
            client.delete(f"/api/models/providers/{created['id']}")

        # 未登记的模型名：沿用全局地址，只替换模型名
        s2 = text_settings(model="some-unregistered-model")
        assert s2["model"] == "some-unregistered-model"
        assert s2["base"] == default["base"], "未登记模型应沿用全局地址"

    def test_endpoints_accept_model_param(self, client):
        """生成类接口都应接受 model 参数（参数不被识别会返回 422）。"""
        cases = [
            ("/api/content/generate", {"template_id": "not-exist", "model": "m"}),
            ("/api/ppt/generate", {"topic": "接线测试", "model": "m"}),
        ]
        for path, body in cases:
            resp = client.post(path, json=body)
            assert resp.status_code != 422, f"{path} 未接受 model 参数"

    def test_rag_request_accepts_model_and_kb(self):
        """RAG 请求应支持指定模型与知识库，且**声明的旋钮链路必须读**。

        第 114 轮 W10：``search_type`` / ``multi_query`` / ``hyde`` / ``rerank``
        与 ``conversation_id`` 都是收了不读，现在收缩成 ``top_k`` + ``strategy``，
        ``strategy`` 由 ``retrieve_with_strategy`` 真的执行。
        """
        import ast
        from pathlib import Path

        src = Path("app/api/rag_chat_api.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        req = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "RAGQueryRequest")
        fields = {t.target.id for t in req.body if isinstance(t, ast.AnnAssign) and isinstance(t.target, ast.Name)}
        # 第 797 轮：多知识库问答新增 kb_ids（kb_id 仍保留兼容单库）
        assert {"kb_id", "kb_ids", "model", "query", "options"} == fields, f"请求面多了/少了字段：{fields}"
        # 四个旋钮都要真的传下去。按**正则**匹配而不是压平空白：
        # 调用点跨行时 `(\n  req.query` 压平后是 `( req.query`，字符串比对会假失败
        # （第 114 轮实测踩过 —— 守卫自己把断言写成一种排版，等于给实现加了格式约束）。
        assert re.search(
            r"_retrieve\(\s*req\.query,\s*req\.options,\s*req\.kb_id,\s*req\.model\b",
            src,
        ), "_retrieve 的调用点没有把四个旋钮都传下去"

        opts = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "RAGOptions")
        opt_fields = {t.target.id for t in opts.body if isinstance(t, ast.AnnAssign) and isinstance(t.target, ast.Name)}
        # 第 816 轮：前端「检索策略」弹窗的 11 项现在真的进后端（权重/开关/阈值/上下文）
        assert opt_fields == {
            "top_k", "strategy",
            "dense_weight", "sparse_weight", "fusion_method",
            "per_path_k", "total_candidate_cap",
            "enable_rerank", "rerank_top_n", "min_score", "max_context_chars",
            "enable_rewrite", "enable_multi_query", "enable_hyde",
        }, f"检索选项多了没人读的旋钮：{opt_fields}"
        # strategy 必须真的传进检索链路（不是只收下）
        assert "strategy=strategy" in src or "strategy=options.strategy" in src, \
            "策略没有被传给检索链路"

    def test_frontend_model_selectors_wired(self):
        """各页面都应接入统一的模型选择器。"""
        from pathlib import Path

        html = Path("templates/index.html").read_text(encoding="utf-8")
        for el in ('id="chatModel"', 'id="ctModel"', 'id="ppModel"', 'id="pmModel"'):
            assert el in html, f"缺少模型下拉 {el}"
        assert html.count("fillModelSelect(") >= 4, "各页应复用统一的填充函数"
        assert "f.type==='model'" in html, "工作流节点应把模型字段渲染成下拉"
        assert "wfModelList" in html, "工作流需预加载模型列表"

    def test_workflow_agent_node_uses_model_field(self):
        """工作流 agent 节点的模型字段应为 model 类型（由前端渲染下拉）。"""
        import ast
        from pathlib import Path

        src = Path("app/api/workflow_api.py").read_text(encoding="utf-8")
        ast.parse(src)
        assert '"type": "model"' in src
        assert '"key": "model"' in src


class TestModelManagementTruthfulness:
    """「模型管理」六个页面的守卫（第 13 轮 §8 走查）。

    这一轮修的全部是**界面给出了错误的事实**，而且都能被单测放过：
      · `/api/models/list` 把 API Key 明文吐给浏览器；
      · `/api/models/switch` 返回成功、`current_provider` 也变了，实际调用一点没变；
      · 提供商卡片把「未配置的 OpenAI」显示成「可用」；
      · 按类型筛选后，其余类型的配置数被数成 0。

    共性：接口自己不说谎，是**口径**在说谎——两个地方对同一个词
    （「当前提供商」「X 的配置」「配置数」）用了两套定义。
    """

    def test_model_list_never_returns_plaintext_key(self, client):
        """`/api/models/list` 是整站唯一会吐明文密钥的 GET 接口。

        密钥一旦进了响应，就同时进了浏览器、前端缓存、访问日志和任何中间代理。
        界面真正需要的只是「配没配」，所以只给 has_key。
        """
        created = client.post(
            "/api/models/providers",
            json={
                "kind": "text",
                "name": "泄漏验证模型",
                "provider": "custom",
                "model": "leak-probe",
                "base": "http://127.0.0.1:59998",
                "api_key": "sk-LEAK-CANARY-0123456789",
            },
        ).json()["data"]
        try:
            client.post(f"/api/models/providers/{created['id']}/activate")
            body = client.get("/api/models/list").text
            assert "LEAK-CANARY" not in body, "接口把 API Key 明文返回了"
            cfg = client.get("/api/models/list").json()["config"]
            assert cfg.get("has_key") is True, "应改为只报告「配没配」"
            assert "text_key" not in cfg, "不该再有 text_key 字段"
        finally:
            client.delete(f"/api/models/providers/{created['id']}")

    def test_provider_availability_is_provider_scoped(self, client, monkeypatch):
        """某个提供商「可用」必须指它自己配好了，而不是「当前有别的配置在用」。

        修复前 `text_settings("openai")` 会拿到数据库默认项（内网），
        于是 5 个提供商卡片全部显示「可用」——点任何一个都能「切换成功」，
        却什么也没发生。
        """
        from app.core.provider_settings import text_settings

        for k in ("OPENAI_KEY", "OPENAI_URL", "MIMO_KEY", "MIMO_URL", "DEEPSEEK_KEY", "DEEPSEEK_URL"):
            monkeypatch.delenv(k, raising=False)

        # 先确保数据库里有一个可用的默认项（内网）
        client.get("/api/models/providers")
        assert text_settings()["available"] is True, "前置：应有一条可用配置"

        assert text_settings("openai")["available"] is False, (
            "没配 OPENAI_KEY 的 OpenAI 不该因为「别的提供商可用」而被判为可用"
        )
        assert "company-gateway.invalid" not in (text_settings("openai")["base"] or ""), (
            "OpenAI 的地址里出现了默认网关占位——说明又被数据库默认项顶掉了"
        )

        providers = {p["id"]: p["available"] for p in client.get("/api/models/current").json()["providers"]}
        assert providers["openai"] is False, "提供商卡片把未配置的 OpenAI 显示成了可用"

    def test_switch_reports_what_actually_took_effect(self, client):
        """切换接口必须回答「真的切过去了吗」，而不是只要没抛异常就算成功。

        前置条件**本用例自造**，不依赖 ``.env`` 里 ``AI_PROVIDER`` 是什么：
        先给 ``company_internal`` 造一条 text 配置。否则「已配置的提供商」这件事
        就退化成「当前 .env 的默认提供商恰好是 company_internal」——一旦把 LLM
        切到公网（``AI_PROVIDER=deepseek``，见 ``.env``），数据库里就不再有
        company_internal 行，这条断言会因**环境**而失败，看起来却像接口坏了。
        """
        seeded = client.post(
            "/api/models/providers",
            json={
                "kind": "text",
                "name": "切换真值验证（company_internal）",
                "provider": "company_internal",
                "model": "qwen-switch-probe",
                "base": "http://127.0.0.1:59997",
            },
        ).json()["data"]
        try:
            resp = client.post("/api/models/switch", json={"provider": "company_internal"})
            assert resp.status_code == 200, resp.text
            d = resp.json()
            for field in ("applied", "env_only", "effective"):
                assert field in d, f"切换结果缺少 {field}，界面无法如实呈现"
            assert d["applied"], "已配置的提供商应至少有一类真正生效"
            # 第 815 轮：类型扩到 8 类（+ 内部 sparse），effective 也跟着多五类
            assert set(d["effective"]) == {
                "text", "vision", "embedding", "sparse",
                "stt", "tts", "tti", "reranker", "ocr",
            }
            # applied 里的每一项都要能在 effective 里对上号
            for item in d["applied"]:
                eff = d["effective"][item["kind"]]
                assert eff["source"] == "database", f"{item['kind']} 声称生效，来源却是 {eff['source']}"
                assert eff["model"] == item["model"], f"{item['kind']} 声称生效的模型与实际情况不符"
        finally:
            client.delete(f"/api/models/providers/{seeded['id']}")

    def test_switch_rejects_unconfigured_provider(self, client, monkeypatch):
        """切到一个根本没配的提供商，应该明确拒绝，而不是「成功但没生效」。"""
        for k in ("MIMO_KEY", "MIMO_URL"):
            monkeypatch.delenv(k, raising=False)
        resp = client.post("/api/models/switch", json={"provider": "mimo"})
        assert resp.status_code == 400, "未配置的提供商不该切换成功"
        assert "未配置" in resp.json()["detail"]

    def test_kind_counts_survive_filtering(self, client):
        """统计卡是「每类各有几个配置」的全局概览，不该被筛选条件改写。

        修复前 counts 是拿**筛选后**的 items 数的，选「文本模型」之后
        向量模型那一格就变成「0 个配置」——而它其实有 2 个。
        """
        allc = client.get("/api/models/providers").json()["data"]["counts"]
        for kind, n in allc.items():
            filtered = client.get(f"/api/models/providers?kind={kind}").json()["data"]["counts"]
            assert filtered == allc, f"按 {kind} 筛选后，其它类型的配置数被改写了：{filtered}"
            assert len(client.get(f"/api/models/providers?kind={kind}").json()["data"]["items"]) == n

    def test_endpoints_list_and_probe_agree(self, client):
        """服务化清单与探测必须指向同一套配置，且探测失败也返回 200。

        诊断接口自己变成故障点，就没人能靠它排查问题了。
        """
        lst = client.get("/api/models/endpoints").json()["data"]
        assert {x["kind"] for x in lst} == {"text", "vision", "embedding", "sparse"}
        for x in lst:
            assert "has_key" in x, "清单里必须给「配没配密钥」，而不是给密钥"
            assert "api_key" not in x
            r = client.post(f"/api/models/endpoints/{x['kind']}/probe", json={})
            assert r.status_code == 200, f"{x['kind']} 探测把自己变成了故障点"
            assert "ok" in r.json()["data"], "探测结果要能区分可用与不可用"

    def test_unknown_kind_probe_is_rejected(self, client):
        assert client.post("/api/models/endpoints/nonexistent/probe", json={}).status_code == 404


class TestEvaluationAndEnterpriseAPI:
    """评估与企业级只读接口。"""

    def test_evaluation_metrics(self, client):
        resp = client.get("/api/evaluation/metrics")
        assert resp.status_code == 200

    def test_enterprise_metrics(self, client):
        resp = client.get("/api/enterprise/metrics")
        assert resp.status_code == 200

    def test_enterprise_health(self, client):
        resp = client.get("/api/enterprise/health")
        assert resp.status_code == 200


class TestTrash:
    """回收站（软删除）——第 56 轮。

    删除是不可逆的，而用户点「删除」时往往只看得到一行文字。企业系统里
    「误删 → 找回来」是刚需，所以删除先只打时间戳，进回收站。

    四条**容易写成假象**的地方，正是本组守卫的重点：

    1. **软删除不能动磁盘文件** —— 删了文件，「恢复」出来的是指向空路径的
       记录，点开就报错。
    2. **列表必须过滤** `deleted_at IS NULL` —— 漏了就是「删了还在列表里」。
    3. **不在回收站里的记录不许彻底删除** —— 否则等于留了一条绕过回收站的
       后门，回收站就白做了。
    4. **恢复要如实报告副作用**（原归属业务已不存在 → 归入未分组）。
    """

    @staticmethod
    def _mk_record(client, name="守卫-回收站记录"):
        """直接写库造一条生成记录。

        没有「创建记录」的接口（记录由 /api/content/generate 流式生成时落库），
        所以这里按本项目既有的样板直接写库 —— **不用 skip**：
        跳过等于这条守卫根本没跑，而它看着是绿的。
        """
        from app.core.database import DatabaseFactory
        from app.models import ContentRecord

        with DatabaseFactory.session_scope() as session:
            rec = ContentRecord(
                template_id="tpl_summary", template_name=name,
                category="trash-test", output="正文", char_count=2,
            )
            session.add(rec)
            session.flush()
            rid = rec.id
        assert rid, "写库没拿到 id"
        return rid

    def test_soft_delete_hides_from_list_and_shows_in_trash(self, client):
        rid = self._mk_record(client, "守卫-回收站A")
        # 删之前列表里能找到
        items = client.get("/api/content/records?limit=200").json()["data"]["items"]
        assert any(i["id"] == rid for i in items), "刚建的记录就不在列表里（前置条件不成立）"

        assert client.delete(f"/api/content/records/{rid}").status_code == 200

        items = client.get("/api/content/records?limit=200").json()["data"]["items"]
        assert not any(i["id"] == rid for i in items), (
            "删掉的记录还在列表里 —— 列表查询漏了 deleted_at 过滤"
        )
        trashed = client.get("/api/trash").json()["data"]
        hit = [x for x in trashed["items"] if x["kind"] == "content_record" and x["id"] == rid]
        assert hit, "删掉的记录没有进回收站（软删除没生效）"
        assert hit[0]["deleted_at"], "回收站条目没有删除时间"

    def test_restore_brings_it_back(self, client):
        rid = self._mk_record(client, "守卫-回收站B")
        client.delete(f"/api/content/records/{rid}")
        r = client.post(f"/api/trash/content_record/{rid}/restore")
        assert r.status_code == 200, r.text
        assert r.json()["data"]["id"] == rid

        items = client.get("/api/content/records?limit=200").json()["data"]["items"]
        assert any(i["id"] == rid for i in items), "恢复之后列表里还是没有它"
        trashed = client.get("/api/trash").json()["data"]
        assert not [x for x in trashed["items"] if x["kind"] == "content_record" and x["id"] == rid], (
            "恢复之后还留在回收站里"
        )
        client.delete(f"/api/content/records/{rid}")  # 收尾

    def test_purge_removes_it_for_good(self, client):
        rid = self._mk_record(client, "守卫-回收站C")
        client.delete(f"/api/content/records/{rid}")
        r = client.delete(f"/api/trash/content_record/{rid}")
        assert r.status_code == 200, r.text
        trashed = client.get("/api/trash").json()["data"]
        assert not [x for x in trashed["items"] if x["id"] == rid and x["kind"] == "content_record"], (
            "彻底删除之后还在回收站里"
        )
        # 恢复一个不存在的：必须报错，而不是「成功」
        assert client.post(f"/api/trash/content_record/{rid}/restore").status_code >= 400

    def test_purge_refuses_items_not_in_trash(self, client):
        """不在回收站里的记录不许彻底删除 —— 否则等于绕过回收站直接抹掉。"""
        rid = self._mk_record(client, "守卫-回收站D")
        r = client.delete(f"/api/trash/content_record/{rid}")
        assert r.status_code >= 400, "未删除的记录被直接彻底删除了（绕过回收站）"
        # 它应该还活着
        items = client.get("/api/content/records?limit=200").json()["data"]["items"]
        assert any(i["id"] == rid for i in items), "拒绝彻底删除时不该动数据"
        client.delete(f"/api/content/records/{rid}")

    def test_restore_refuses_items_not_in_trash(self, client):
        rid = self._mk_record(client, "守卫-回收站E")
        r = client.post(f"/api/trash/content_record/{rid}/restore")
        assert r.status_code >= 400, "没删除的记录被「恢复」成功了（假成功）"
        client.delete(f"/api/content/records/{rid}")

    def test_unknown_kind_is_rejected(self, client):
        r = client.get("/api/trash?kind=nonexistent")
        assert r.status_code >= 400, "未知类别没有报错 —— 会静默返回空列表"
        r2 = client.post("/api/trash/nonexistent/1/restore")
        assert r2.status_code >= 400, "未知类别的恢复没有报错"

    def test_kinds_are_served_from_one_source(self, client):
        """类别清单由后端给出，前端不写死。"""
        kinds = client.get("/api/trash/kinds").json()["data"]
        got = {k["kind"] for k in kinds}
        assert got == {"document", "content_record", "analysis_file"}, got
        for k in kinds:
            assert k["label"], f"{k['kind']} 没有中文名"

    def test_document_soft_delete_keeps_the_file_on_disk(self, client, tmp_path):
        """软删除文档**不能**动磁盘文件 —— 否则恢复出来的是死链。"""
        from pathlib import Path as _P

        src = tmp_path / "守卫-回收站文档.txt"
        src.write_text("回收站守卫用的正文内容，长度足够分块。", encoding="utf-8")
        with src.open("rb") as fh:
            r = client.post(
                "/api/knowledge-base/upload",
                files=[("files", (src.name, fh, "text/plain"))],
            )
        assert r.status_code == 200, f"上传失败：{r.status_code} {r.text[:160]}"
        body = r.json()
        # 上传返回的 `data` 是**列表**（一次可传多个文件），不是字典
        data = body.get("data")
        items = data if isinstance(data, list) else [data]
        assert items and items[0], f"上传响应里没有文档：{body}"
        doc_id = items[0].get("id")

        detail = client.get(f"/api/knowledge-base/documents/{doc_id}").json()["data"]
        file_path = detail.get("file_path")
        assert client.delete(f"/api/knowledge-base/documents/{doc_id}").status_code == 200

        if file_path:
            assert _P(file_path).exists(), (
                "软删除把磁盘文件也删了 —— 从回收站恢复出来会是一条死链"
            )
        trashed = client.get("/api/trash?kind=document").json()["data"]
        assert any(x["id"] == doc_id for x in trashed["items"]), "文档没有进回收站"

        # 彻底删除时才该动文件
        client.delete(f"/api/trash/document/{doc_id}")
        if file_path:
            assert not _P(file_path).exists(), "彻底删除没有清理磁盘文件"

    def test_counts_cover_all_kinds(self, client):
        """`counts` 是各类别的全量计数，不受 kind 过滤影响。"""
        rid = self._mk_record(client, "守卫-回收站F")
        client.delete(f"/api/content/records/{rid}")
        try:
            only_docs = client.get("/api/trash?kind=document").json()["data"]
            assert only_docs["counts"]["content_record"] >= 1, (
                "按 kind 过滤后，其它类别的计数被清零了 —— 页签角标会随筛选变化"
            )
        finally:
            client.delete(f"/api/trash/content_record/{rid}")

    def test_analysis_file_soft_delete_and_restore(self, client):
        """文件分析文件同样走回收站；恢复时原业务不在要如实说明。"""
        bid = client.post("/api/analysis/businesses", json={"name": "守卫-回收站业务", "code": "GT"}).json()["data"]["id"]
        fid = client.post(
            "/api/analysis/files", json={"file_name": "守卫-回收站文件.txt", "business_id": bid}
        ).json()["data"]["id"]
        try:
            assert client.delete(f"/api/analysis/files/{fid}").status_code == 200
            items = client.get("/api/analysis/files").json()["data"]["items"]
            assert not [f for f in items if f["id"] == fid], "软删除的分析文件还在列表里"

            r = client.post(f"/api/trash/analysis_file/{fid}/restore")
            assert r.status_code == 200, r.text
            items = client.get("/api/analysis/files").json()["data"]["items"]
            assert [f for f in items if f["id"] == fid], "恢复后分析文件不在列表里"
        finally:
            client.delete(f"/api/analysis/files/{fid}")
            client.delete(f"/api/trash/analysis_file/{fid}")
            client.delete(f"/api/analysis/businesses/{bid}")

    def test_restore_reports_when_parent_is_gone(self, client):
        """原归属业务已删除 → 恢复时归入未分组，并**如实说明**（不静默改数据）。"""
        bid = client.post("/api/analysis/businesses", json={"name": "守卫-回收站业务2", "code": "GT2"}).json()["data"]["id"]
        fid = client.post(
            "/api/analysis/files", json={"file_name": "守卫-孤儿恢复.txt", "business_id": bid}
        ).json()["data"]["id"]
        client.delete(f"/api/analysis/files/{fid}")
        # 业务也删掉（此时它下面没有**未被删除**的文件，应当允许）
        r = client.delete(f"/api/analysis/businesses/{bid}")
        assert r.status_code == 200, (
            f"回收站里的文件不该拦住业务删除：{r.status_code} {r.text[:160]}"
        )

        r = client.post(f"/api/trash/analysis_file/{fid}/restore")
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        assert data["note"], "原业务已不存在，恢复时没有如实说明（静默把数据改了）"
        items = client.get("/api/analysis/files").json()["data"]["items"]
        me = [f for f in items if f["id"] == fid]
        assert me, "恢复失败"
        assert not me[0].get("business_id"), "父业务已删，恢复后 business_id 仍指向不存在的行"
        client.delete(f"/api/analysis/files/{fid}")
        client.delete(f"/api/trash/analysis_file/{fid}")

    def test_empty_trash_purges_only_trashed(self, client):
        """清空回收站只清回收站里的，不碰正常数据。"""
        keep = self._mk_record(client, "守卫-不该被清空")
        gone = self._mk_record(client, "守卫-该被清空")
        client.delete(f"/api/content/records/{gone}")
        try:
            r = client.delete("/api/trash?kind=content_record")
            assert r.status_code == 200, r.text
            assert r.json()["data"]["purged"]["content_record"] >= 1
            items = client.get("/api/content/records?limit=200").json()["data"]["items"]
            assert any(i["id"] == keep for i in items), "清空回收站误伤了正常记录"
        finally:
            client.delete(f"/api/content/records/{keep}")


    def test_cleanup_expired_respects_retention_days(self, client, monkeypatch):
        """过期清理的三条判据：

        1. 保留天数 <=0 时**什么都不做**，且要如实返回 skipped=True ——
           「清理了 0 条」与「根本没清理」是两回事；
        2. 超过保留期的条目被清掉（连同磁盘文件），未过期的留着；
        3. 返回值要带 retention_days，前端才能如实显示。
        """
        from app.core.database import DatabaseFactory
        from app.models import ContentRecord
        from app.services.trash_service import TrashService
        from app.utils.helpers import utc_now
        from datetime import datetime, timedelta

        def _mk(name, days_ago):
            with DatabaseFactory.session_scope() as s:
                rec = ContentRecord(
                    template_id="tpl_summary", template_name=name,
                    category="trash-test", output="x", char_count=1,
                    deleted_at=utc_now() - timedelta(days=days_ago),
                )
                s.add(rec)
                s.flush()
                return rec.id

        old_id = _mk("守卫-过期条目", 90)
        fresh_id = _mk("守卫-新鲜条目", 1)
        client.delete(f"/api/content/records/{old_id}")
        client.delete(f"/api/content/records/{fresh_id}")

        # —— 保留天数 = 0：什么都不做，但要说清是「跳过」而不是「清理了 0 条」
        monkeypatch.setattr(TrashService, "retention_days", staticmethod(lambda: 0))
        r0 = TrashService.cleanup_expired()
        assert r0["skipped"] is True and r0["total"] == 0, r0
        trashed = client.get("/api/trash?kind=content_record").json()["data"]
        ids = {x["id"] for x in trashed["items"]}
        assert old_id in ids and fresh_id in ids, "永久保留模式下条目被误删"

        # —— 保留 30 天：90 天的被清掉，1 天的留着
        monkeypatch.setattr(TrashService, "retention_days", staticmethod(lambda: 30))
        r = TrashService.cleanup_expired()
        assert r["retention_days"] == 30 and r["skipped"] is False
        assert r["purged"]["content_record"] >= 1
        trashed = client.get("/api/trash?kind=content_record").json()["data"]
        ids = {x["id"] for x in trashed["items"]}
        assert old_id not in ids, "过期条目没被清理"
        assert fresh_id in ids, "未过期的条目被误删"

    def test_cleanup_endpoint_reports_skip(self, client, monkeypatch):
        """手动触发的清理端点要透传 skipped（配置为永久保留时）。"""
        from app.services.trash_service import TrashService

        monkeypatch.setattr(TrashService, "retention_days", staticmethod(lambda: 0))
        r = client.post("/api/trash/cleanup")
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        assert data["skipped"] is True and data["reason"], data

    def test_list_reports_retention_days(self, client):
        """列表要带出保留策略 —— 前端写死数字会与配置分叉。"""
        data = client.get("/api/trash").json()["data"]
        assert "retention_days" in data, "列表没有带出保留策略"
        assert isinstance(data["retention_days"], int)

    def test_batch_is_tolerant_and_reports_failures(self, client):
        """批量操作**逐条容错**：一条失败不拖垮整批，失败明细要逐条给。

        只报「N 成功 M 失败」而不报明细，用户不知道哪几条没成 ——
        失败的条目就这样「消失」了。
        """
        rid_a = self._mk_record(client, "守卫-批量A")
        rid_b = self._mk_record(client, "守卫-批量B")
        client.delete(f"/api/content/records/{rid_a}")
        client.delete(f"/api/content/records/{rid_b}")
        try:
            # 999999 不存在：不应拖垮另外两条
            r = client.post("/api/trash/content_record/batch", json={
                "ids": [rid_a, 999999, rid_b], "action": "purge",
            })
            assert r.status_code == 200, r.text
            d = r.json()["data"]
            assert d["succeeded"] == 2, d
            assert [f["id"] for f in d["failed"]] == [999999], d
            assert d["failed"][0]["error"], "失败明细没有原因"
        finally:
            # 收尾：都该已经没了；再清一次防残留
            client.post("/api/trash/content_record/batch", json={
                "ids": [rid_a, rid_b], "action": "purge"})

    def test_batch_restore_works(self, client):
        rid_a = self._mk_record(client, "守卫-批量恢复A")
        rid_b = self._mk_record(client, "守卫-批量恢复B")
        client.delete(f"/api/content/records/{rid_a}")
        client.delete(f"/api/content/records/{rid_b}")
        r = client.post("/api/trash/content_record/batch", json={
            "ids": [rid_a, rid_b], "action": "restore",
        })
        assert r.status_code == 200 and r.json()["data"]["succeeded"] == 2, r.text
        items = client.get("/api/content/records?limit=200").json()["data"]["items"]
        ids = {i["id"] for i in items}
        assert rid_a in ids and rid_b in ids, "批量恢复后列表里没有它们"
        client.delete(f"/api/content/records/{rid_a}")
        client.delete(f"/api/content/records/{rid_b}")

    def test_batch_rejects_bad_action_and_empty_ids(self, client):
        r = client.post("/api/trash/content_record/batch",
                        json={"ids": [1], "action": "explode"})
        assert r.status_code >= 400, "未知操作没有报错"
        r2 = client.post("/api/trash/content_record/batch", json={"ids": []})
        assert r2.status_code >= 400, "空 ids 没有报错（会伪装成「成功 0 条」）"

    def test_retention_days_falls_back_on_bad_config(self, client, monkeypatch):
        """配置读不出来时**不猜**：退回默认值并留痕，而不是猜 0 或猜很大。"""
        from app.core.config import ConfigFactory
        from app.services.trash_service import TrashService

        def boom(key, default=None):
            raise RuntimeError("配置坏了")

        monkeypatch.setattr(ConfigFactory, "get", boom, raising=False)
        v = TrashService.retention_days()
        assert v == TrashService.DEFAULT_RETENTION_DAYS, (
            f"配置读不出来时退回了 {v} —— 猜 0 会无限膨胀，猜很大会误删"
        )


class TestHelpAndIdentity:
    """帮助接口与应用身份（第 60 轮）。

    **为什么要有这一组**：`/info` 里写死的应用名是旧品牌名，
    而项目在第 39 轮已改名 AIHUB；`python` 写死 `"3.10+"` 而实际跑 3.13。
    这两处**没人发现**，因为监控页与系统设置页把这段 JSON 原样丢在页面上 ——
    没有人会去读一段 JSON 里的名字。

    所以本组守卫的重点是「**声明与事实必须对得上**」：
    ① 应用名只有一个来源；
    ② 运行时版本是**现场读的**，不是写死的字符串；
    ③ 规模数字是现场数的，数不出来要给 null（不是 0）。
    """

    def test_about_reports_the_real_identity(self, client):
        d = client.get("/api/help/about").json()["data"]
        assert d["name"] == "AIHUB", f"应用名不是 AIHUB：{d['name']}"
        assert d["version"], "没有版本号"

    def test_runtime_python_is_measured_not_hardcoded(self, client):
        import sys

        d = client.get("/api/help/about").json()["data"]
        rt = d["runtime"]
        assert rt["python"] == f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}", (
            f"运行时版本不是现场读的：{rt['python']}"
        )
        assert rt["platform"], "没有平台信息"

    def test_scale_numbers_are_measured(self, client):
        d = client.get("/api/help/about").json()["data"]
        s = d["scale"]
        assert s["api_paths"] and s["api_paths"] > 100, f"接口路径数不合理：{s['api_paths']}"
        assert s["api_operations"] >= s["api_paths"], "操作数少于路径数（数错了）"
        assert s["app_py"] and s["app_py"] > 100
        assert s["tests_py"] and s["tests_py"] > 10
        assert s["index_html_lines"] and s["index_html_lines"] > 1000

    def test_info_endpoint_no_longer_carries_the_old_name(self, client):
        """`/info` 是第 39 轮改名时**漏掉的那一处**，这里钉住。"""
        d = client.get("/info").json()
        assert d["name"] == "AIHUB", (
            f"/info 里还是旧身份：{d['name']} —— 监控页与系统设置页会原样展示它"
        )
        # python 字段必须是**现场版本**，不是 "3.10+" 这种声明
        assert "+" not in d["python"], f"python 字段还是声明式的：{d['python']}"
        import sys

        assert d["python"] == f"{sys.version_info.major}.{sys.version_info.minor}"

    def test_identity_has_one_source(self):
        """应用名不许在别处再写一遍（§5.13）。"""
        import io
        from pathlib import Path

        root = Path(__file__).parent.parent
        src = io.open(root / "app" / "main.py", encoding="utf-8").read()
        assert "APP_NAME" in src, "main.py 没有用单一来源"
        assert '"AIHUB"' not in src, "main.py 里还写死了应用名"
        mon = io.open(root / "app" / "api" / "monitor_api.py", encoding="utf-8").read()
        assert '"AIHUB"' not in mon, "monitor_api.py 里写死了应用名"
        info = io.open(root / "app" / "core" / "app_info.py", encoding="utf-8").read()
        assert 'APP_NAME = "AIHUB"' in info, "唯一来源里没有定义应用名"

    def test_capabilities_point_at_the_single_source(self, client):
        """`/info` 里那份写死的 5 项能力清单已经下线，改为指向唯一来源。"""
        d = client.get("/info").json()
        assert "features" not in d, "写死的能力清单还在（会与事实分叉）"
        assert d["capabilities"]["about_url"] == "/api/help/about"


class TestConversationListMeta:
    """会话列表的 `meta`（第 63 轮）：`limit` 有上限，页面必须能如实报数。

    原先接口只返回 `{"data": [...]}`，前端硬编码 `limit=100` 且不看总数 ——
    会话超过 100 条时**静默只显示前 100 条**。附加 `meta` 是**最小侵入**的修法：
    `data` 仍是列表，已有消费端不受影响。
    """

    def test_meta_matches_the_requested_page(self, client):
        r = client.get("/api/conversations?limit=3").json()
        assert isinstance(r["data"], list), "data 不再是列表"
        meta = r["meta"]
        assert meta["limit"] == 3, meta
        assert meta["offset"] == 0, meta
        assert meta["returned"] == len(r["data"]), meta
        assert meta["total"] is not None, "总数读不出来（应为整数）"
        assert meta["total"] >= meta["returned"], meta
        # 一条都没有时 has_more 必须是 False，而不是 None
        assert meta["has_more"] in (True, False), meta

    def test_meta_counts_all_conversations_not_just_the_page(self, client):
        """`total` 是**全量**计数，不是本页条数（否则「只列出前 N 条」永远不触发）。"""
        from app.core.database import DatabaseFactory
        from app.models import Conversation

        with DatabaseFactory.session_scope() as s:
            for i in range(3):
                s.add(Conversation(title=f"守卫-会话计数{i}"))
            s.flush()
        r = client.get("/api/conversations?limit=2").json()
        assert r["meta"]["total"] >= 3, f"total 不是全量计数：{r['meta']}"
        assert len(r["data"]) == 2
        assert r["meta"]["has_more"] is True, "总数大于本页却没报 has_more"


class TestSecondAgentStackStaysDeleted:
    """第 118 轮 W27 复活守卫。

    这条栈（QAService → AgentCoordinator → router/base_agent）在
    ``answer_question()`` 失去最后一个调用方后已无生产入口。若有人把
    「自动路由」加回来，必须同时给出真实入口与测试；把三个端点悄悄接回
    一条没人走的链，会让界面/脚本再次以为这个开关有效。
    """

    def test_routing_endpoints_are_gone(self, client):
        assert client.get("/api/agents/routing/test?query=对比人工智能和计算机").status_code == 404
        assert client.get("/api/agents/routing/config").status_code == 404
        assert client.put("/api/agents/routing/config", json={"enabled": True}).status_code == 404

    def test_the_modules_are_not_importable(self):
        import importlib

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("app.services.qa_service")
        for name in ("app.agents.coordinator", "app.agents.router", "app.agents.base_agent"):
            with pytest.raises(ModuleNotFoundError):
                importlib.import_module(name)

    def test_the_package_does_not_export_them(self):
        import app.agents as pkg

        for name in ("AgentCoordinator", "get_coordinator", "AgentRouter", "QAAgent", "BaseAgent"):
            assert not hasattr(pkg, name), f"app.agents 又导出了 {name}"

    def test_system_info_no_longer_echoes_the_dead_switch(self, client):
        cfg = client.get("/info").json()["config"]
        assert "multi_agent_enabled" not in cfg, "监控页又在回显一个已删除的开关"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
