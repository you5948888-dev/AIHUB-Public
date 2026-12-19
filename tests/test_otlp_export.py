"""第 95 轮（E4）：trace → **OTLP** 导出的守卫（不是「能把 trace 打成 JSON」，
而是「打出来的东西 Jaeger/Collector 读得了，且父子链/纳秒时间戳都对」）。

## 对标取证（见 `.iteration-refinement/benchmark.md` 工程水准 E4 / `decisions.md` D09）

Langfuse 做「分层 trace + **OTLP** 导出」。本仓此前有 Prometheus 指标与自研内存 trace
（`app/runtime/tracing.py`），却**没有 OTLP / Jaeger 导出** —— 追踪数据只进不出。

本文件钉十一件事：

1. traceId 是 32-hex、spanId 是 16-hex 且互不相同；
2. 子 span 的 `parentSpanId` **指向父 span** 的 `spanId`；
3. 时间戳是纳秒整数且 `end ≥ start`；
4. resource 声明 `service.name`；
5. error span → `status.code == 2`；
6. **未配置 collector → no-op 不抛错**；
7. `validate_otlp` 有牙（坏载荷必须被抓）；
8. OTLP 路由在 `runtime_api.py` 中**已注册**；
9. 恰有一个 CI job 跑尺子（且不起服务）；
10. 尺子进 `final_sweep.HORIZONTAL`（本地门 C 也跑）；
11. **「没量成」不许与「编码不合格」同形** —— 编码器导入不了必须报**无环境(4)**，
    判据落在**源码结构**上（顶层不许 import `app`）。
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.monitoring.otlp import (  # noqa: E402
    export_trace,
    to_otlp,
    traces_url,
    validate_otlp,
)
from app.runtime.tracing import Trace  # noqa: E402
from scripts.check_otlp_export import MIN_CHECKS, judge  # noqa: E402

RULER = ROOT / "scripts" / "check_otlp_export.py"
RUNTIME_API = ROOT / "app" / "api" / "runtime_api.py"
CI = ROOT / ".github" / "workflows" / "ci.yml"

_HEX_RE = re.compile(r"^[0-9a-f]+$")


def _strip_yaml_comments(src: str) -> str:
    """剥掉 YAML 注释 —— 判据只看**实现**，注释里引用过不算（第 78/85 轮教训）。"""
    out = []
    for ln in src.splitlines():
        m = re.search(r"(?:^|\s)#", ln)
        out.append(ln[: m.start()] if m else ln)
    return "\n".join(out)


def _jobs() -> dict[str, str]:
    """把 `ci.yml` 的 job 切成 `{job 名: job 块}`（块内注释已剥）。"""
    jobs: dict[str, str] = {}
    cur: str | None = None
    in_jobs = False
    for ln in _strip_yaml_comments(CI.read_text(encoding="utf-8")).splitlines():
        if re.match(r"^jobs:\s*$", ln):
            in_jobs = True
            continue
        if not in_jobs:
            continue
        if ln and not ln.startswith(" "):
            in_jobs = False
            cur = None
            continue
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", ln)
        if m:
            cur = m.group(1)
            jobs[cur] = ""
            continue
        if cur is not None:
            jobs[cur] += ln + "\n"
    return jobs


def _fixture() -> dict:
    """一棵固定 3-span 追踪树：root → llm.call(ok) / tool.web_search(error)。"""
    trace = Trace(run_id="run_otlp_test", model="qwen-plus")
    root = trace.start_span("run")
    child = trace.start_span("llm.call", parent=root, model="qwen-plus")
    child.add_event("prompt_built", tokens=12)
    child.end(status="ok")
    error = trace.start_span("tool.web_search", parent=root)
    error.end(status="error", error="boom")
    root.end(status="ok")
    trace.finish()
    return trace.to_dict()


def _spans(payload: dict) -> list:
    return payload["resourceSpans"][0]["scopeSpans"][0]["spans"]


def _by_name(payload: dict) -> dict:
    return {span["name"]: span for span in _spans(payload)}


class TestTheEncoderProducesValidOtlp:
    """第 95 轮：编码结果必须满足 OTLP 的硬要求（Jaeger / Collector 读得了）。"""

    def test_trace_ids_are_32_lowercase_hex(self):
        payload = to_otlp(_fixture())
        trace_ids = {s["traceId"] for s in _spans(payload)}
        assert trace_ids, "载荷里没有 span —— 编码把整棵树丢了"
        for tid in trace_ids:
            assert len(tid) == 32 and _HEX_RE.match(tid), f"traceId 不是 32 位小写 hex：{tid!r}"

    def test_span_ids_are_16_lowercase_hex_and_unique(self):
        payload = to_otlp(_fixture())
        span_ids = [s["spanId"] for s in _spans(payload)]
        for sid in span_ids:
            assert len(sid) == 16 and _HEX_RE.match(sid), f"spanId 不是 16 位小写 hex：{sid!r}"
        assert len(set(span_ids)) == len(span_ids), f"spanId 有重复：{span_ids}"

    def test_child_parent_span_links_to_the_parent(self):
        payload = to_otlp(_fixture())
        named = _by_name(payload)
        root = named["run"]
        assert "parentSpanId" not in root, "根 span 不该有 parentSpanId"
        assert named["llm.call"]["parentSpanId"] == root["spanId"], "llm.call 没挂到父 span 上"
        assert named["tool.web_search"]["parentSpanId"] == root["spanId"], "tool.web_search 没挂到父 span 上"

    def test_timestamps_are_nanoseconds_and_ordered(self):
        payload = to_otlp(_fixture())
        for span in _spans(payload):
            start = int(span["startTimeUnixNano"])
            end = int(span["endTimeUnixNano"])
            assert start > 0, f"{span['name']} 的 startTimeUnixNano 不是纳秒时间戳：{start}"
            assert end >= start, f"{span['name']} 的 end < start：{end} < {start}"

    def test_resource_declares_the_service_name(self):
        payload = to_otlp(_fixture(), service_name="aihub")
        keys = {a["key"] for a in payload["resourceSpans"][0]["resource"]["attributes"]}
        assert "service.name" in keys, "resource 没声明 service.name —— Collector 无从分辨服务"

    def test_error_span_maps_to_error_status_code(self):
        named = _by_name(to_otlp(_fixture()))
        assert named["tool.web_search"]["status"]["code"] == 2, "error span 没有映射到 OTLP 的 ERROR(2)"
        assert named["run"]["status"]["code"] == 1, "正常 span 应映射到 OK(1)"

    def test_the_whole_payload_passes_the_validator(self):
        assert validate_otlp(to_otlp(_fixture())) == [], "OTLP 结构校验报了问题 —— 载荷不合规"


class TestExportWithoutCollectorIsANoOp:
    """第 95 轮：没配 collector **不是错误**（判据同第 66/78/79/80 轮）。"""

    def test_export_without_endpoint_is_a_noop_not_an_error(self):
        result = export_trace(_fixture(), endpoint="")
        assert result["exported"] is False, "没配 endpoint 却报 exported=True"
        assert result.get("reason"), "no-op 回执缺 reason —— 调用方无从知道为什么没推"
        assert result.get("span_count") == 3, f"回执 span_count 对不上：{result}"

    def test_traces_url_appends_the_standard_path(self):
        assert traces_url("http://localhost:4318") == "http://localhost:4318/v1/traces"
        assert traces_url("http://localhost:4318/v1/traces") == "http://localhost:4318/v1/traces"


class TestExportRefusesInvalidPayload:
    """第 131 轮 W52：坏载荷不许发出去 —— 推送前必须过 `validate_otlp`。"""

    def test_invalid_payload_is_not_sent_and_reports_errors(self, monkeypatch):
        import app.monitoring.otlp as otlp

        monkeypatch.setattr(
            otlp,
            "to_otlp",
            lambda trace, service_name="aihub": {"resourceSpans": []},
        )

        def _boom(*args, **kwargs):
            raise AssertionError("不合规的 OTLP 载荷被发送出去了")

        monkeypatch.setattr(otlp.urllib.request, "urlopen", _boom)
        result = otlp.export_trace(_fixture(), endpoint="http://collector.invalid:4318")

        assert result["exported"] is False
        assert result["validation_errors"], "坏载荷没被校验器点名"
        assert "不合规" in result["reason"]


class TestTheValidatorHasTeeth:
    """第 95 轮：`validate_otlp` 不能恒返回 []（否则「合规」判据形同虚设）。"""

    def test_it_flags_a_short_trace_id(self):
        payload = to_otlp(_fixture())
        payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"] = "0123456789ab"
        assert validate_otlp(payload), "traceId 太短却没被抓 —— 校验器没有牙"

    def test_it_flags_a_missing_service_name(self):
        payload = to_otlp(_fixture())
        payload["resourceSpans"][0]["resource"]["attributes"] = []
        assert validate_otlp(payload), "resource 缺 service.name 却没被抓"

    def test_an_empty_payload_is_flagged(self):
        assert validate_otlp({}), "空载荷却判「合规」—— 非空性失效"


class TestTheRouteIsRegistered:
    """第 95 轮：导出能力必须**有入口**（有端点，才谈得上「导出」）。"""

    def test_the_otlp_route_is_registered_in_runtime_api(self):
        src = "\n".join(
            ln.split("#", 1)[0] if ln.lstrip().startswith("#") else ln
            for ln in RUNTIME_API.read_text(encoding="utf-8").splitlines()
        )
        assert '@router.get("/runs/{run_id}/trace/otlp")' in src, (
            "OTLP 只读导出路由没注册在 runtime_api.py —— 导出能力没有入口"
        )
        # 第 138 轮给推送路由加了 `dependencies=[Depends(require_admin)]`
        # （导出是运维动作，普通用户不该有），这条断言原先要求右括号紧跟
        # 字符串，于是路由明明在、守卫却说「没注册」（第 145 轮全量跑抓到，
        # 自第 138 轮起一直红）。这里放行装饰器的额外参数，但方法、路径、
        # 以及「有且只有一条」仍然钉住。
        push = re.findall(
            r'@router\.post\("/runs/\{run_id\}/trace/export"(?:\s*,|\s*\))', src
        )
        assert push, "OTLP 推送路由没注册在 runtime_api.py"
        assert len(push) == 1, f"推送路由注册了 {len(push)} 次（应当恰好一条）"


class TestTheRulerIsWiredIntoCi:
    """第 95 轮：尺子再准，不接线也只在本地活着。"""

    def test_exactly_one_job_runs_the_otlp_ruler(self):
        runners = [n for n, b in _jobs().items() if "scripts/check_otlp_export.py" in b]
        assert runners == ["otlp"], (
            f"跑 OTLP 尺子的 job 应当恰有一个（otlp），实得 {runners} —— "
            "少了没人跑（编码坏掉静默合入），多了口径就乱了"
        )

    def test_that_job_does_not_need_a_server(self):
        body = _jobs()["otlp"]
        assert "app.main" not in body and "/health" not in body, (
            "otlp job 不该起服务 —— 编码校验纯进程内，起服务只会让它变脆"
        )


class TestTheRulerIsRegisteredAsAHorizontalRuler:
    """第 95 轮：本地收尾（`final_sweep` 门 C）也要跑它。"""

    def test_the_ruler_is_registered_as_a_horizontal_ruler(self):
        from scripts import final_sweep as FS

        names = [n for n, _ in FS.HORIZONTAL]
        assert "check_otlp_export.py" in names, (
            "OTLP 尺子没进 `final_sweep.HORIZONTAL` —— 本地收尾不会跑它"
        )


class TestNoEnvIsNotReportedAsAFailure:
    """第 95 轮：编码器导入不了 = **没量成(4)**，不是「编码不合格(1)」。"""

    def test_the_encoder_import_is_lazy(self):
        """顶层不许 import `app` —— 依赖缺失时 ImportError 会在导入期抛 → 退出码 1（与失败同形）。"""
        tree = ast.parse(RULER.read_text(encoding="utf-8"))
        for node in tree.body:  # 只看**模块顶层**
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("app"):
                raise AssertionError(
                    f"顶层 import 了 {node.module!r} —— 依赖缺失时会在导入期抛，"
                    "退出码 1 与「编码不合格」同形（应改为函数内延迟导入）"
                )
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.startswith("app"):
                        raise AssertionError(f"顶层 import 了 {a.name!r}（见上）")

    def test_it_marks_no_env_when_the_encoder_is_unavailable(self):
        src = RULER.read_text(encoding="utf-8")
        assert "mark_no_env" in src, (
            "导入不了编码器时没有 `mark_no_env()` —— 「没量成」会被报成「编码不合格」"
        )
        assert "_load_encoder" in src, "没有把编码器导入收进 `_load_encoder()` 单一出口"


class TestTheRulerRunsGreenOnTheRepo:
    """第 95 轮：整把尺子跑一遍，退出码必须是 0。"""

    def test_the_declared_check_count_matches_the_verdict(self):
        payload = to_otlp(_fixture())
        result = export_trace(_fixture(), endpoint="")
        assert len(judge(payload, result, validate_otlp(payload))) == MIN_CHECKS, (
            f"判据条数与 MIN_CHECKS={MIN_CHECKS} 对不上 —— 严格档会报「下限陈旧」"
        )

    def test_the_repo_passes_its_own_otlp_ruler(self):
        proc = subprocess.run(
            [sys.executable, str(RULER)], cwd=str(ROOT),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=300,
        )
        assert proc.returncode == 0, (
            f"OTLP 尺子没通过（rc={proc.returncode}）：rc=1 是编码出问题，"
            f"rc=4 是编码器导入不了（没量成）。输出尾部：\n{proc.stdout[-800:]}\n{proc.stderr[-400:]}"
        )
