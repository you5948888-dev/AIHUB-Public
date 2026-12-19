"""编辑保护守卫测试（撤销/重做 + 未保存拦截 + 画布坐标落库）。

背景（缺口 G1 / G2 / G8）：

- **G1 无回退手段**：工作流画布与 PPT 编辑器都是编辑类功能，此前
  没有任何撤销/重做。删错一个节点、拖歪一次布局只能手工改回来。
  对标 Dify 的工作流画布，撤销/重做是标配。
- **G2 未保存静默丢失**：编辑到一半刷新或切页，改动无声无息地没了，
  连一句提示都没有。
- **G8 坐标从未落库**（最隐蔽）：画布看着是可视化编辑器，但
  `NodeSpec` 里没有 x/y，保存时坐标被丢弃，重新打开一律回到自动排布。
  前端的 `n.x ?? 默认值` 兼容代码说明当初就打算持久化，只是没接上。

这里做两件事：
1. 把 index.html 里的 ``AFHistory`` 快照栈抽出来，用 Node **真跑一遍**
   行为（只断言字符串存在是弱守卫，逻辑跑通才算数）；
2. 断言前端接线与后端坐标字段确实存在，并验证坐标往返不丢。
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_INDEX = Path("templates/index.html")
_NODE_CANDIDATES = (
    "node",
    r"C:\Users\admin\.workbuddy-ai\binaries\node\versions\22.22.2-3\node.exe",
)


def _read_index() -> str:
    return _INDEX.read_text(encoding="utf-8")


def _extract_history_js() -> str:
    """取出 AF-HISTORY 标记之间的实现，供 Node 直接执行。"""
    m = re.search(r"/\* AF-HISTORY-BEGIN \*/(.*?)/\* AF-HISTORY-END \*/", _read_index(), re.S)
    assert m, "index.html 中找不到 AF-HISTORY 标记块（撤销栈实现被移除或改名）"
    return m.group(1)


def _node_bin() -> str:
    for cand in _NODE_CANDIDATES:
        found = shutil.which(cand) if not cand.endswith(".exe") else (cand if Path(cand).exists() else None)
        if found:
            return found
    pytest.skip("环境中没有可用的 Node，跳过 JS 行为验证")


_HARNESS = r"""
let ok=true, fails=[];
function chk(name,cond,extra){if(!cond){ok=false;fails.push(name+(extra?(' ['+extra+']'):''));}}

// 1) 基本撤销 / 重做
const h=new AFHistory(10);
h.push({v:0});h.push({v:1});
const u=h.undo({v:2});
chk('undo 应返回上一快照', u&&u.v===1, JSON.stringify(u));
chk('undo 后应可重做', h.canRedo());
chk('undo 后应仍可继续撤销', h.canUndo());
const r=h.redo({v:1});
chk('redo 应返回被撤销的状态', r&&r.v===2, JSON.stringify(r));
chk('redo 到底后不可再重做', !h.canRedo());

// 2) 入栈去重：重复状态不产生空撤销
const h2=new AFHistory(10);
h2.push({v:1});h2.push({v:1});h2.push({v:1});
chk('重复状态只入栈一次', h2.past.length===1, 'len='+h2.past.length);

// 3) 上限裁剪：保留最近 N 条，丢弃最旧
const h3=new AFHistory(3);
for(let i=0;i<6;i++)h3.push({v:i});
chk('超过上限应裁剪', h3.past.length===3, 'len='+h3.past.length);
chk('裁剪应丢最旧留最新', JSON.parse(h3.past[0]).v===3, h3.past[0]);

// 4) 新分支作废重做链
const h4=new AFHistory(10);
h4.push({v:0});h4.push({v:1});
h4.undo({v:2});
chk('撤销后应存在重做', h4.canRedo());
h4.push({v:9});
chk('产生新分支后重做链应清空', !h4.canRedo());

// 5) 空栈安全（按钮初次渲染就是 disabled，但函数不能炸）
const h5=new AFHistory(10);
chk('空栈 undo 返回 null', h5.undo({v:1})===null);
chk('空栈 redo 返回 null', h5.redo({v:1})===null);

// 6) reset：载入/新建后清空双向栈
const h6=new AFHistory(10);
h6.push({v:1});h6.undo({v:2});h6.reset();
chk('reset 应清空双向栈', !h6.canUndo()&&!h6.canRedo());

// 7) 快照是深拷贝语义：入栈后修改原对象不应污染历史
const h7=new AFHistory(10);
const live={nodes:[{id:'a',x:1}]};
h7.push(live);
live.nodes[0].x=999;
const back=h7.undo(live);
chk('历史快照不应被后续修改污染', back.nodes[0].x===1, JSON.stringify(back));

console.log(JSON.stringify({ok:ok,fails:fails}));
process.exit(ok?0:1);
"""


class TestHistoryStackBehavior:
    """用 Node 真跑一遍快照栈，验证行为而非字符串。"""

    def test_history_behaves(self, tmp_path):
        js = _extract_history_js() + _HARNESS
        script = tmp_path / "af_history_check.js"
        script.write_text(js, encoding="utf-8")
        proc = subprocess.run(
            [_node_bin(), str(script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        out = (proc.stdout or "").strip().splitlines()
        payload = json.loads(out[-1]) if out else {"ok": False, "fails": ["无输出"]}
        assert payload["ok"], "快照栈行为不符合预期：" + "; ".join(payload["fails"])
        assert proc.returncode == 0


class TestWorkflowEditorWiring:
    """工作流画布的接线：撤销/重做入口、脏标记、离开守卫。"""

    def test_history_module_present(self):
        html = _read_index()
        assert "AF-HISTORY-BEGIN" in html and "AF-HISTORY-END" in html
        for marker in ("function AFHistory", "canUndo", "canRedo"):
            assert marker in html, f"缺少 {marker}"

    def test_canvas_undo_redo_wired(self):
        html = _read_index()
        for marker in (
            "wfUndoBtn",
            "wfRedoBtn",
            "wfUndo",
            "wfRedo",
            "wfPushHistory",
            "wfApplySnapshot",
            "wfSyncHistoryBtns",
            "wfSnapshot",
        ):
            assert marker in html, f"缺少 {marker}"

    def test_drag_pushes_once_not_per_frame(self):
        """拖动必须一次入栈，否则撤销要按几十次才退一格。"""
        html = _read_index()
        assert "wfDrag.pushed" in html, "拖动未做「一次拖动一条历史」的处理"

    def test_unsaved_guard_wired(self):
        html = _read_index()
        assert "registerLeaveGuard" in html, "缺少离开守卫注册"
        assert "beforeunload" in html, "缺少关闭标签页拦截"
        assert "wfDirty" in html and "wfDirtyTag" in html, "缺少未保存标记"
        # 切页/切换工作流/新建 三处都要问一句
        assert "wfPickChange" in html
        assert "未保存的修改" in html

    def test_props_history_not_per_keystroke(self):
        """属性面板按字符入栈会导致撤销退化为逐字回退。"""
        html = _read_index()
        assert "el.__snap" in html, "属性编辑未做「一次编辑一条历史」的处理"

    def test_shortcut_documented(self):
        html = _read_index()
        assert "Ctrl + Z / Ctrl + Shift + Z" in html, "快捷键帮助未补充画布撤销"


@pytest.fixture(scope="module")
def wf_client(tmp_path_factory):
    """工作流坐标用例专用的测试客户端（独立临时库）。"""
    db_path = tmp_path_factory.mktemp("wf_pos_db") / "wf_pos.db"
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


class TestWorkflowNodePositionPersistence:
    """缺口 G8：节点坐标必须落库，否则布局每次重开都丢。"""

    def test_node_spec_accepts_coordinates(self):
        from app.api.workflow_api import NodeSpec

        n = NodeSpec(id="a", type="agent", x=12.5, y=340)
        assert n.x == 12.5 and n.y == 340
        # 坐标可选：老定义（无坐标）仍要能读进来
        legacy = NodeSpec(id="b", type="start")
        assert legacy.x is None and legacy.y is None

    def test_coordinates_round_trip(self, wf_client):
        client = wf_client
        wid = "wf_pos_roundtrip"
        body = {
            "id": wid,
            "name": "坐标往返用例",
            "description": "",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "name": "开始", "config": {}, "x": 80, "y": 120},
                {"id": "end", "type": "end", "name": "结束", "config": {}, "x": 460, "y": 300},
            ],
            "edges": [{"from": "start", "to": "end"}],
        }
        try:
            assert client.put(f"/api/workflows/{wid}", json=body).status_code == 200
            got = client.get(f"/api/workflows/{wid}").json()["data"]
            by_id = {n["id"]: n for n in got["nodes"]}
            assert by_id["start"]["x"] == 80 and by_id["start"]["y"] == 120, "起点坐标未落库"
            assert by_id["end"]["x"] == 460 and by_id["end"]["y"] == 300, "终点坐标未落库"
        finally:
            client.delete(f"/api/workflows/{wid}")

    def test_frontend_sends_coordinates(self):
        html = _read_index()
        assert "x:Math.round(n.x||0)" in html, "保存时未带上节点坐标"
        assert "x:n.x??" in html, "载入时未优先使用落库坐标"


class TestPptEditorWiring:
    """PPT 逐页编辑同样要有回退与离开保护。"""

    def test_undo_redo_wired(self):
        html = _read_index()
        for marker in (
            "ppUndoBtn",
            "ppRedoBtn",
            "ppUndo",
            "ppRedo",
            "ppPushHistory",
            "ppApplySnapshot",
            "ppSyncHistoryBtns",
        ):
            assert marker in html, f"缺少 {marker}"

    def test_structural_ops_snapshot_before_mutate(self):
        """增/删/移页必须「先快照再改」，否则撤销拿不回被删的那一页。

        注意不能简单地在函数体里找 ``slides.``：``ppMoveSlide`` 会先把
        ``ppCurrent.slides`` 取成只读别名，真正的变更在后面的交换语句里。
        所以按各自的**变更点**判定顺序。
        """
        html = _read_index()
        cases = {
            "ppAddSlide": "ppCurrent.slides.push",
            "ppDelSlide": "ppCurrent.slides.splice",
            "ppMoveSlide": "[slides[i],slides[j]]=",
        }
        for fn, mutation in cases.items():
            m = re.search(rf"window\.{fn}=\(?[^)]*\)?=>\{{(.*?)\n\}};", html, re.S)
            assert m, f"找不到 {fn} 实现"
            body = m.group(1)
            assert "ppPushHistory()" in body, f"{fn} 未在变更前入栈"
            assert mutation in body, f"{fn} 找不到预期的变更语句 {mutation}"
            assert body.index("ppPushHistory()") < body.index(mutation), f"{fn} 入栈顺序不对"

    def test_unsaved_guard_wired(self):
        html = _read_index()
        assert "registerLeaveGuard('ppt'" in html, "PPT 未登记离开守卫"
        assert "ppDirty" in html and "ppDirtyTag" in html, "缺少未保存标记"

    def test_field_history_not_per_keystroke(self):
        html = _read_index()
        assert "ppBindFieldHistory" in html
        assert "el.__snap" in html, "PPT 文本编辑未做「一次编辑一条历史」的处理"


class TestNoNativePrompt:
    """原生 prompt() 全部收敛到统一表单弹窗。

    原生 prompt 的问题：样式与全局不一致、无法内联校验、不支持多字段
    （PPT 模板编辑原来要连弹 6 次）、部分嵌入式环境直接禁用。
    这条守卫防止新代码又写回 prompt()。
    """

    def _code_lines(self):
        """去掉注释后的脚本行（注释里的 prompt 说明文字不算）。"""
        script = re.findall(r"<script>(.*?)</script>", _read_index(), re.S)[0]
        out = []
        for line in script.splitlines():
            stripped = line.strip()
            if stripped.startswith("*") or stripped.startswith("/*") or stripped.startswith("//"):
                continue
            out.append(line)
        return out

    def test_no_native_prompt_calls(self):
        offenders = [ln.strip() for ln in self._code_lines() if re.search(r"(?<![\w.])prompt\(", ln)]
        assert not offenders, "仍有原生 prompt() 调用：\n" + "\n".join(offenders)

    def test_form_modal_available_and_used(self):
        html = _read_index()
        assert "window.formModal=" in html, "缺少统一输入弹窗组件"
        uses = len(re.findall(r"\bformModal\(", html))
        assert uses >= 8, f"formModal 使用点过少（{uses}），疑似有调用点未迁移"

    def test_form_modal_handles_validation(self):
        """校验不通过时弹窗要保持打开，否则用户得从头再来一遍。"""
        html = _read_index()
        m = re.search(r"window\.formModal=\(.*?\n\};", html, re.S)
        assert m, "找不到 formModal 实现"
        assert "!==false" in m.group(0), "formModal 未处理 onOk 返回 false 的校验失败场景"

    def test_multi_field_forms_collapsed_to_one_dialog(self):
        """PPT 模板编辑原先 6 次 prompt，现在应是一次表单。"""
        html = _read_index()
        m = re.search(r"window\.ppEditTemplate=.*?\n\};", html, re.S)
        assert m, "找不到 ppEditTemplate 实现"
        body = m.group(0)
        assert body.count("formModal(") == 1
        for key in ("title_size", "body_size", "decor", "align"):
            assert key in body, f"模板表单缺少字段 {key}"
        # 枚举项应为下拉，手打英文单词会被静默改成默认值
        assert "type:'select'" in body.replace(" ", "")

