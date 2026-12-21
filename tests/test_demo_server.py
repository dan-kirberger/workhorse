from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load_script(name: str):
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


demo_server = _load_script("demo_server")
capture_ui = _load_script("capture_ui")


def test_demo_app_seeds_realistic_history_and_capabilities():
    app = demo_server.create_demo_app(seed=True)
    client = TestClient(app)

    health = client.get("/health").json()
    assert health["ok"] is True
    assert health["capabilities"] == ["cutout", "track", "transcribe"]
    assert health["gpu"] == demo_server.DEMO_GPU_NAME
    assert health["agent"]["fresh"] is True
    assert health["loaded"] == ["sam2", "whisper"]
    assert health["load"]["vram_total_gb"] == 32.0
    assert health["load"]["vram_ours_gb"] == 10.0

    jobs = client.get("/jobs").json()
    assert jobs["summary"]["done"] > 0
    assert jobs["summary"]["refused"] > 0
    assert jobs["summary"]["error"] > 0
    assert len(jobs["history"]) == len(demo_server.SEED_JOBS)
    ids = [item["id"] for item in jobs["history"]]
    assert ids == sorted(ids, reverse=True)
    statuses = {item["status"] for item in jobs["history"]}
    assert statuses == {"done", "refused", "error"}


def test_demo_simulated_tasks_run_fail_and_respect_pause():
    app = demo_server.create_demo_app(seed=False)
    client = TestClient(app)

    r1 = client.post("/track?duration=0.01&info=42%20frames")
    assert r1.status_code == 200
    assert r1.json() == {"ok": True, "task": "track", "demo": True, "info": "42 frames"}

    r2 = client.post("/cutout?duration=0.01")
    assert r2.status_code == 200
    assert r2.json()["info"] == "1280x720"

    r3 = client.post("/transcribe?duration=0.01")
    assert r3.status_code == 200

    assert client.post("/pause?reason=demo-check").status_code == 200
    refused = client.post("/cutout?duration=0.01")
    assert refused.status_code == 503
    assert refused.json()["busy"] == "paused"
    assert client.post("/resume").status_code == 200

    with pytest.raises(RuntimeError, match="custom boom"):
        client.post("/track?duration=0.01&fail=true&error=custom%20boom")

    snap = client.get("/jobs").json()
    assert snap["summary"]["done"] == 3
    assert snap["summary"]["refused"] == 1
    assert snap["summary"]["error"] == 1


def test_demo_gpu_reflects_loaded_models_and_gaming():
    app = demo_server.create_demo_app(seed=False)
    sched = app.state.sched
    gpu = app.state.demo_gpu

    idle_snap = gpu.snapshot()
    assert idle_snap["ours_gb"] == 0.0
    assert idle_snap["util"] == 8

    sched.models.get("sam2", lambda: object())
    loaded_snap = gpu.snapshot()
    assert loaded_snap["ours_gb"] == 6.0
    assert loaded_snap["vram_used_gb"] == 8.4

    sched.report({"gaming": True, "game": "DemoRacer", "gpu_util": 86})
    gaming_snap = gpu.snapshot()
    assert gaming_snap["util"] == 86
    assert gaming_snap["vram_used_gb"] > loaded_snap["vram_used_gb"]


def test_demo_server_runs_live_traffic_and_shuts_down_cleanly():
    t0 = time.monotonic()
    with demo_server.DemoServer(host="127.0.0.1", port=0, seed=True, traffic=True, target_inflight=3) as srv:
        assert srv.port > 0
        with urllib.request.urlopen(f"{srv.base_url}/", timeout=2.0) as resp:
            assert resp.status == 200
            assert "workhorse" in resp.read().decode("utf-8")
        with urllib.request.urlopen(f"{srv.base_url}/activity", timeout=2.0) as resp:
            assert resp.status == 200
            assert "Task queue" in resp.read().decode("utf-8")

        live = capture_ui.wait_for_live_traffic(srv.base_url, timeout=5.0)
        assert live["running"] is not None
        assert len(live["queued"]) >= 1
        assert live["summary"]["done"] >= 1

        with urllib.request.urlopen(f"{srv.base_url}/health", timeout=2.0) as resp:
            health = json.loads(resp.read().decode("utf-8"))
        assert health["state"] == "working"
        assert health["load"]["gpu_util"] >= 70

    assert time.monotonic() - t0 < 8.0


def test_error_collector_ignores_favicon_and_aborted_navigation():
    handlers = {}

    class FakePage:
        def on(self, event, fn):
            handlers[event] = fn

    col = capture_ui.ErrorCollector()
    col.attach(FakePage())

    handlers["console"](SimpleNamespace(type="log", text="hello"))
    handlers["requestfailed"](SimpleNamespace(method="GET", url="http://127.0.0.1/jobs", failure="net::ERR_ABORTED"))
    handlers["requestfailed"](SimpleNamespace(method="GET", url="http://127.0.0.1/favicon.ico", failure="net::ERR_FAILED"))
    handlers["response"](SimpleNamespace(status=404, url="http://127.0.0.1/favicon.ico"))
    handlers["response"](SimpleNamespace(status=200, url="http://127.0.0.1/jobs"))
    col.assert_clean("clean")

    handlers["console"](SimpleNamespace(type="error", text="boom"))
    handlers["pageerror"](RuntimeError("uncaught"))
    handlers["requestfailed"](SimpleNamespace(method="GET", url="http://127.0.0.1/health", failure="net::ERR_CONNECTION_REFUSED"))
    handlers["response"](SimpleNamespace(status=500, url="http://127.0.0.1/jobs"))

    with pytest.raises(AssertionError) as exc_info:
        col.assert_clean("broken")
    msg = str(exc_info.value)
    assert "console.error: boom" in msg
    assert "pageerror: uncaught" in msg
    assert "ERR_CONNECTION_REFUSED" in msg
    assert "500 http://127.0.0.1/jobs" in msg


def test_traffic_generator_stops_promptly():
    stop_event = threading.Event()
    app = demo_server.create_demo_app(seed=False, stop_event=stop_event)
    gen = demo_server.TrafficGenerator(
        app.state.sched,
        app.state.demo_gpu,
        stop_event,
        target_inflight=2,
        plan=(("cutout", "1280x720", 10.0, 30.0),),
    )
    gen.start()
    time.sleep(0.35)
    t0 = time.monotonic()
    gen.stop(timeout=3.0)
    assert time.monotonic() - t0 < 2.5
