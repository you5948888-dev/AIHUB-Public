"""工作流版本历史与回滚测试（差距清单 F8）。

此前 ``Workflow.version`` 只是个自增数字：它说明「改过几次」，
却拿不回「改之前是什么样」。保存是整份覆盖，改坏一次就只剩手工重搭。
这里把「每次真实变更留快照 → 可查看 → 可回滚」钉住。

全部走 TestClient 真打 HTTP + 临时 SQLite，而不是给内部函数喂假会话：
版本历史的价值就在于**重启后仍然在**，只测内存对象证明不了这一点。
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


@pytest.fixture(scope="module")
def wf_client(tmp_path_factory):
    """版本用例专用客户端（独立临时库）。"""
    db_path = tmp_path_factory.mktemp("wf_versions_db") / "wf_versions.db"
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


def _definition(wid: str, prompt: str = "请回答：{{query}}", name: str = "版本用例") -> dict:
    """一份最小可用的定义；``prompt`` 用来制造「定义真的变了」。"""
    return {
        "id": wid,
        "name": name,
        "description": "start → agent → end",
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "name": "开始", "config": {"inputs": "query"}},
            {"id": "agent", "type": "agent", "name": "回答", "config": {"prompt": prompt}},
            {"id": "end", "type": "end", "name": "结束", "config": {}},
        ],
        "edges": [
            {"from": "start", "to": "agent"},
            {"from": "agent", "to": "end"},
        ],
    }


def _agent_prompt(definition: dict) -> str:
    node = next(n for n in definition["nodes"] if n["id"] == "agent")
    return node["config"]["prompt"]


def _versions(client, wid: str):
    resp = client.get(f"/api/workflows/{wid}/versions")
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


class TestWorkflowVersionHistory:
    """创建 / 更新时的快照写入。"""

    def test_first_create_has_one_version(self, wf_client):
        wid = "wf_ver_create"
        try:
            created = wf_client.post("/api/workflows", json=_definition(wid))
            assert created.status_code == 200, created.text
            assert created.json()["data"]["version"] == 1

            items = _versions(wf_client, wid)
            assert len(items) == 1, "首次创建后应恰好有 1 条版本"
            assert items[0]["version"] == 1
            assert items[0]["name"] == "版本用例"
            assert items[0]["created_at"]
            assert items[0]["is_current"] is True
        finally:
            wf_client.delete(f"/api/workflows/{wid}")

    def test_update_adds_version_and_keeps_old(self, wf_client):
        wid = "wf_ver_update"
        old_prompt = "请回答：{{query}}"
        new_prompt = "请用三句话回答：{{query}}"
        try:
            wf_client.post("/api/workflows", json=_definition(wid, old_prompt))

            updated = wf_client.put(f"/api/workflows/{wid}", json=_definition(wid, new_prompt))
            assert updated.status_code == 200, updated.text
            assert updated.json()["data"]["version"] == 2

            items = _versions(wf_client, wid)
            assert [i["version"] for i in items] == [2, 1], "历史应倒序排列"
            assert [i["is_current"] for i in items] == [True, False]

            # 旧版本内容仍要能取回，否则「历史」只是一串数字
            detail = wf_client.get(f"/api/workflows/{wid}/versions/1")
            assert detail.status_code == 200, detail.text
            assert _agent_prompt(detail.json()["data"]["definition"]) == old_prompt
            assert detail.json()["data"]["is_current"] is False
        finally:
            wf_client.delete(f"/api/workflows/{wid}")

    def test_list_does_not_return_definition(self, wf_client):
        """列表要轻：一屏几十版，每版都带整份 DAG 没有意义。"""
        wid = "wf_ver_light"
        try:
            wf_client.post("/api/workflows", json=_definition(wid))
            wf_client.put(f"/api/workflows/{wid}", json=_definition(wid, "改过的提示词"))
            items = _versions(wf_client, wid)
            assert items, "版本列表不应为空"
            for item in items:
                assert "definition" not in item
                assert "definition_json" not in item
        finally:
            wf_client.delete(f"/api/workflows/{wid}")

    def test_unchanged_update_adds_no_version(self, wf_client):
        """定义没变就不该新增版本，重复点保存不能把历史刷满噪音。"""
        wid = "wf_ver_noise"
        body = _definition(wid)
        try:
            wf_client.post("/api/workflows", json=body)
            for _ in range(2):
                resp = wf_client.put(f"/api/workflows/{wid}", json=body)
                assert resp.status_code == 200, resp.text
                assert resp.json()["data"]["version"] == 1, "定义未变化时版本号不应自增"
            assert len(_versions(wf_client, wid)) == 1
        finally:
            wf_client.delete(f"/api/workflows/{wid}")


class TestWorkflowRollback:
    """回滚：内容还原 + 历史不能断档。"""

    def test_rollback_restores_definition_and_records_new_version(self, wf_client):
        wid = "wf_ver_rollback"
        old_prompt = "请回答：{{query}}"
        new_prompt = "请改写：{{query}}"
        try:
            wf_client.post("/api/workflows", json=_definition(wid, old_prompt))
            wf_client.put(f"/api/workflows/{wid}", json=_definition(wid, new_prompt, name="改过的名字"))
            current = wf_client.get(f"/api/workflows/{wid}").json()["data"]
            assert _agent_prompt(current) == new_prompt

            rolled = wf_client.post(f"/api/workflows/{wid}/versions/1/rollback")
            assert rolled.status_code == 200, rolled.text
            assert rolled.json()["data"]["version"] == 3, "回滚应作为新版本，而不是复用旧版本号"

            restored = wf_client.get(f"/api/workflows/{wid}").json()["data"]
            assert _agent_prompt(restored) == old_prompt, "回滚后当前定义必须等于旧版本"
            assert restored["name"] == "版本用例"
            assert restored["version"] == 3

            items = _versions(wf_client, wid)
            assert [i["version"] for i in items] == [3, 2, 1], "回滚本身也要进历史"
            assert [i["is_current"] for i in items] == [True, False, False]

            # 新版本快照的内容应与 v1 一致，回滚前后的中间态 v2 也还在
            v3 = wf_client.get(f"/api/workflows/{wid}/versions/3").json()["data"]
            assert _agent_prompt(v3["definition"]) == old_prompt
            v2 = wf_client.get(f"/api/workflows/{wid}/versions/2").json()["data"]
            assert _agent_prompt(v2["definition"]) == new_prompt
        finally:
            wf_client.delete(f"/api/workflows/{wid}")

    def test_rollback_missing_version_is_404(self, wf_client):
        wid = "wf_ver_404"
        try:
            wf_client.post("/api/workflows", json=_definition(wid))
            resp = wf_client.post(f"/api/workflows/{wid}/versions/99/rollback")
            assert resp.status_code == 404
            assert "版本" in resp.text
        finally:
            wf_client.delete(f"/api/workflows/{wid}")

    def test_missing_workflow_is_404(self, wf_client):
        assert wf_client.get("/api/workflows/wf_ver_nope/versions").status_code == 404
        assert wf_client.get("/api/workflows/wf_ver_nope/versions/1").status_code == 404
        resp = wf_client.post("/api/workflows/wf_ver_nope/versions/1/rollback")
        assert resp.status_code == 404
        assert "工作流不存在" in resp.text


class TestEngineDefinitionGetterStaysDeleted:
    """第 119 轮 W37：``LangGraphEngine.get_definition`` 零消费删除。

    工作流编辑页读的是数据库里的 ``Workflow.definition``；引擎自留的那份定义
    只在内部 ``list`` 时用到字段，公开 getter 没有入口（留着会让人以为画布读它）。
    """

    def test_public_getter_is_gone(self):
        from app.workflows.langgraph_engine import LangGraphEngine

        assert not hasattr(LangGraphEngine, "get_definition"), "取定义入口又回来了：画布不读它"

    def test_engine_still_compiles_and_runs(self):
        """删 getter 不影响引擎本身：编译与执行入口必须还在。"""
        from app.workflows.langgraph_engine import LangGraphEngine

        for name in ("create_workflow", "execute_workflow", "list_workflows"):
            assert hasattr(LangGraphEngine, name), f"{name} 是活方法，不该被删掉"
