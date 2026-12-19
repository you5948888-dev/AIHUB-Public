"""H3 并发取证脚本的纯函数与本地化守卫。

这些用例不发真实上游请求：只用本地假服务与本机回环地址，保证
``pytest`` 与四道门不会因为容量脚本而外呼。
"""

import json
import urllib.request

from scripts.concurrency_drill import (
    Sample,
    _verdict,
    build_app_env,
    percentile,
    render_report,
    scenario_jobs,
    start_fake_upstream,
    summarize_level,
)


def test_percentile_uses_nearest_rank():
    assert percentile([], 95) == 0.0
    assert percentile([5], 99) == 5
    assert percentile([10, 20, 30, 40], 50) == 20
    assert percentile([10, 20, 30, 40], 95) == 40


def test_scenario_jobs_are_deterministic_and_weighted():
    jobs = scenario_jobs(60)
    assert jobs == scenario_jobs(60)
    assert len(jobs) == 60
    counts = {name: jobs.count(name) for name in ("login", "list", "rag", "stream", "create")}
    assert counts == {"login": 9, "list": 21, "rag": 15, "stream": 9, "create": 6}


def test_summarize_level_reports_percentiles_and_failures_by_scenario():
    samples = [
        Sample("list", True, 10),
        Sample("list", True, 30),
        Sample("rag", False, 50),
        Sample("rag", True, 70),
    ]
    row = summarize_level(4, samples, 1000.0)

    assert row["requests"] == 4
    assert row["rps"] == 4.0
    assert row["p50_ms"] == 30
    assert row["p95_ms"] == 70
    assert row["error_rate"] == 0.25
    assert row["failures"] == {"rag": 1}
    assert row["scenario"]["rag"]["failures"] == 1
    assert row["scenario"]["rag"]["requests"] == 2
    assert row["scenario"]["list"]["failures"] == 0


def _run(levels, locks=0, pool=0, scheme="sqlite"):
    defaults = {
        "requests": 10,
        "wall_ms": 1000.0,
        "rps": 10.0,
        "p50_ms": 100,
        "p95_ms": 200,
        "p99_ms": 300,
        "error_rate": 0.0,
        "failures": {},
        "scenario": {},
        "locks": 0,
        "pool": 0,
    }
    run = {
        "label": "test",
        "url_scheme": scheme,
        "levels": [{**defaults, **row} for row in levels],
        "log_markers": {"lock": locks, "pool": pool},
        "log_path": "logs/test.log",
        "ok": True,
    }
    run["verdict"] = _verdict(run)
    return run


def test_verdict_marks_sqlite_switch_threshold_on_lock():
    run = _run(
        [
            {"concurrency": 1, "error_rate": 0.0, "p95_ms": 200, "locks": 0, "pool": 0},
            {"concurrency": 4, "error_rate": 0.0, "p95_ms": 500, "locks": 3, "pool": 0},
        ],
        locks=3,
    )

    assert run["verdict"]["sustainable"] == 4
    assert run["verdict"]["switch_threshold"] == 4
    assert run["verdict"]["db_signal"] is True

    report = render_report([run], [1, 4], 10)
    assert "必须切 PostgreSQL 的阈值：并发 ≥ 4" in report


def test_verdict_without_db_signal_points_at_application_layer():
    run = _run(
        [
            {"concurrency": 1, "error_rate": 0.0, "p95_ms": 200, "locks": 0, "pool": 0},
            {"concurrency": 4, "error_rate": 0.0, "p95_ms": 900, "locks": 0, "pool": 0},
        ]
    )

    assert run["verdict"]["switch_threshold"] is None
    assert run["verdict"]["db_signal"] is False
    report = render_report([run], [1, 4], 10)
    assert "本轮未观察到 `database is locked`" in report
    assert "瓶颈在应用层" in report


def test_build_app_env_pins_every_upstream_to_the_local_fake():
    env = build_app_env("sqlite:///tmp/capacity.db", 43210, "drill-password", 8080)

    for name in ("COMPANY_TEXT_URL", "EMBEDDING_URL", "COMPANY_EMBED_URL"):
        assert env[name] == "http://127.0.0.1:43210", f"{name} 没有钉在本地假上游"
    for name in ("SPARSE_URL", "COMPANY_M3_URL", "RERANK_URL"):
        assert env[name] == "", f"{name} 必须清空，否则 .env 里的真实服务会混进压测"
    assert env["DATABASE_URL"] == "sqlite:///tmp/capacity.db"
    assert env["PORT"] == "8080"


def test_fake_upstream_stream_frames_and_closes():
    server, port = start_fake_upstream()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps({"stream": True}).encode("utf-8"),
            # 显式要求 keep-alive：urllib 默认会带 close，那会把「服务端不关连接」
            # 这个缺陷掩盖掉（客户端自己要求关，读流当然能结束）。
            headers={"Content-Type": "application/json", "Connection": "keep-alive"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            assert (response.headers.get("Connection") or "").lower() == "close", (
                "SSE 响应没有显式关连接：客户端要求 keep-alive 时会一直等下一帧直到超时"
            )
            body = response.read().decode("utf-8")

        assert body.rstrip().endswith("data: [DONE]")
        events = [line for line in body.splitlines() if line.startswith("data:")]
        assert len(events) >= 5
        assert any("容量" in line for line in events)
    finally:
        server.shutdown()
        server.server_close()
