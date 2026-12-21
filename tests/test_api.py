from __future__ import annotations

import threading
import time

from workhorse.scheduler import Busy


def test_health_needs_no_token_and_lists_capabilities(client):
    h = client.get("/health").json()
    assert h["ok"] is True
    assert h["capabilities"] == ["echo"]
    assert h["state"] == "idle"
    assert h["api"] == 1
    assert h["auth"] is True
    assert h["gpu"] == "Fake GPU"  # older gifslop clients read this


def test_tasks_and_controls_need_the_token(client, auth):
    assert client.post("/echo", content=b"abc").status_code == 401
    assert client.post("/pause").status_code == 401
    assert client.post("/echo", content=b"abc", headers=auth).json() == {"len": 3}
    assert client.post("/echo", content=b"abc", headers={"Authorization": "Bearer secret"}).status_code == 200


def test_pause_refuses_jobs_with_readable_503(client, auth):
    client.post("/pause?reason=testing", headers=auth)
    r = client.post("/echo", content=b"x", headers=auth)
    assert r.status_code == 503
    assert r.headers["retry-after"]
    body = r.json()
    assert body["busy"] == "paused"
    assert "testing" in body["detail"]  # gifslop shows `detail` as-is
    assert client.get("/health").json()["state"] == "paused"

    client.post("/resume", headers=auth)
    assert client.post("/echo", content=b"x", headers=auth).status_code == 200


def test_pause_unloads_models(client, auth, sched):
    client.post("/echo", content=b"x", headers=auth)
    assert sched.models.names() == ["echo-model"]
    client.post("/pause", headers=auth)
    for _ in range(50):
        if not sched.models.names():
            break
        time.sleep(0.02)
    assert sched.models.names() == []


def test_gaming_pauses_by_default_and_share_mode_keeps_working(client, auth):
    client.post("/agent", json={"gaming": True, "game": "Doom", "gpu_util": 90}, headers=auth)
    h = client.get("/health").json()
    assert h["state"] == "gaming" and h["game"] == "Doom" and h["load"]["level"] == "gaming"
    r = client.post("/echo", content=b"x", headers=auth)
    assert r.status_code == 503 and r.json()["busy"] == "gaming" and "Doom" in r.json()["detail"]

    client.post("/mode?on_gaming=share", headers=auth)
    assert client.get("/health").json()["state"] == "sharing"
    assert client.post("/echo", content=b"x", headers=auth).status_code == 200

    client.post("/agent", json={"gaming": False}, headers=auth)
    client.post("/mode?on_gaming=pause", headers=auth)
    assert client.post("/echo", content=b"x", headers=auth).status_code == 200


def test_stale_agent_report_is_ignored(client, auth, sched):
    client.post("/agent", json={"gaming": True, "game": "Doom"}, headers=auth)
    sched._agent_at -= 60  # the agent went quiet a minute ago
    assert sched.gaming() is None
    assert client.post("/echo", content=b"x", headers=auth).status_code == 200


def test_not_enough_vram_is_busy_until_model_is_loaded(client, auth, gpu, sched):
    gpu.free = 5.0  # echo needs 4 + 2 reserve to load
    r = client.post("/echo", content=b"x", headers=auth)
    assert r.status_code == 503 and r.json()["busy"] == "vram"
    gpu.free = 10.0
    assert client.post("/echo", content=b"x", headers=auth).status_code == 200
    gpu.free = 3.0  # loaded now: only the reserve has to be free
    assert client.post("/echo", content=b"x", headers=auth).status_code == 200


def test_x_wait_rides_out_a_short_pause(client, auth, sched):
    sched.pause("brb")
    threading.Timer(1.2, sched.resume).start()
    t0 = time.monotonic()
    r = client.post("/echo", content=b"x", headers={**auth, "X-Wait": "10"})
    assert r.status_code == 200
    assert 1.0 < time.monotonic() - t0 < 5


def test_jobs_run_one_at_a_time_and_queue(client, auth, sched):
    results = []

    def call():
        results.append(client.post("/echo?sleep=0.3", content=b"x", headers=auth).status_code)

    threads = [threading.Thread(target=call) for _ in range(3)]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    time.sleep(0.1)
    load = client.get("/health").json()["load"]
    assert load["running"] == "echo"
    for t in threads:
        t.join()
    assert results == [200, 200, 200]
    assert time.monotonic() - t0 >= 0.85  # serialised, not parallel
    assert sched.done == 3


def test_health_stays_responsive_during_a_job(client, auth):
    t = threading.Thread(target=lambda: client.post("/echo?sleep=1", content=b"x", headers=auth))
    t.start()
    time.sleep(0.2)
    t0 = time.monotonic()
    assert client.get("/health").json()["state"] == "working"
    assert time.monotonic() - t0 < 0.5
    t.join()


def test_idle_models_are_reaped(client, auth, sched):
    client.post("/echo", content=b"x", headers=auth)
    sched.models.last_used -= sched.cfg.idle_s + 1
    sched.reap_idle()
    assert sched.models.names() == []


def test_bad_mode_is_400(client, auth):
    assert client.post("/mode?on_gaming=yolo", headers=auth).status_code == 400


def test_status_page(client):
    r = client.get("/")
    assert r.status_code == 200 and "workhorse" in r.text and 'href="activity"' in r.text


def test_activity_page_and_empty_jobs(client):
    r = client.get("/activity")
    assert r.status_code == 200 and "Task queue" in r.text and "Recent history" in r.text
    j = client.get("/jobs").json()
    assert j["state"] == "idle"
    assert j["running"] is None
    assert j["queued"] == []
    assert j["history"] == []
    assert j["summary"] == {"running": 0, "queued": 0, "done": 0, "refused": 0, "error": 0, "history_limit": 200}


def test_jobs_tracks_live_queue_and_history_order(client, auth):
    def call():
        assert client.post("/echo?sleep=0.25", content=b"hello", headers=auth).status_code == 200

    threads = [threading.Thread(target=call) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(0.08)
    mid = client.get("/jobs").json()
    assert mid["running"] is not None
    assert mid["running"]["task"] == "echo"
    assert mid["running"]["status"] == "running"
    assert mid["running"]["info"] == "5 B"
    assert len(mid["queued"]) == 2
    assert all(q["status"] == "queued" and q["blocked_reason"] == "slot" for q in mid["queued"])
    for t in threads:
        t.join()

    after = client.get("/jobs").json()
    assert after["running"] is None
    assert after["queued"] == []
    assert after["summary"]["done"] == 3
    assert len(after["history"]) == 3
    # Newest finished first; each ran for ~0.25s.
    ids = [item["id"] for item in after["history"]]
    assert ids == sorted(ids, reverse=True)
    assert all(item["status"] == "done" and item["run_s"] >= 0.2 and item["info"] == "5 B" for item in after["history"])


def test_jobs_records_refused_and_failed_tasks(client, auth):
    client.post("/pause?reason=gaming-night", headers=auth)
    r = client.post("/echo", content=b"x", headers=auth)
    assert r.status_code == 503
    client.post("/resume", headers=auth)

    try:
        r2 = client.post("/echo?fail=true", content=b"xx", headers=auth)
        assert r2.status_code == 500
    except RuntimeError:
        pass  # TestClient re-raises unhandled server exceptions by default

    j = client.get("/jobs").json()
    assert j["summary"]["done"] == 0
    assert j["summary"]["refused"] == 1
    assert j["summary"]["error"] == 1
    assert [h["status"] for h in j["history"]] == ["error", "refused"]
    err, ref = j["history"]
    assert "boom" in err["detail"] and err["info"] == "2 B"
    assert ref["busy_reason"] == "paused" and "gaming-night" in ref["detail"] and ref["run_s"] is None


def test_jobs_shows_blocked_reason_while_waiting_out_pause(client, auth, sched):
    sched.pause("short-break")
    done_ev = threading.Event()
    status_holder = []

    def call():
        status_holder.append(client.post("/echo", content=b"hi", headers={**auth, "X-Wait": "10"}).status_code)
        done_ev.set()

    t = threading.Thread(target=call)
    t.start()
    time.sleep(0.15)
    snap = client.get("/jobs").json()
    assert len(snap["queued"]) == 1
    assert snap["queued"][0]["blocked_reason"] == "paused"
    assert snap["queued"][0]["wait_budget_s"] == 10.0

    sched.resume()
    assert done_ev.wait(timeout=5)
    t.join()
    assert status_holder == [200]
    final = client.get("/jobs").json()
    assert final["queued"] == []
    assert final["history"][0]["status"] == "done"
    assert final["history"][0]["wait_s"] > 0


def test_jobs_filters_and_history_limit(gpu):
    from conftest import TOKEN, echo_task
    from fastapi.testclient import TestClient

    from workhorse.app import create_app
    from workhorse.config import Config

    small_app = create_app(Config(token=TOKEN, history_size=2, tasks=[]), builders=[echo_task], gpu=gpu, reaper=False)
    c = TestClient(small_app)
    h = {"X-Token": TOKEN}
    for _ in range(3):
        assert c.post("/echo", content=b"a", headers=h).status_code == 200
    c.post("/pause", headers=h)
    assert c.post("/echo", content=b"b", headers=h).status_code == 503

    snap = c.get("/jobs").json()
    assert snap["summary"]["done"] == 3
    assert snap["summary"]["refused"] == 1
    assert snap["summary"]["history_limit"] == 2
    assert len(snap["history"]) == 2
    assert [x["status"] for x in snap["history"]] == ["refused", "done"]

    assert len(c.get("/jobs?status=refused").json()["history"]) == 1
    assert len(c.get("/jobs?task=echo&limit=1").json()["history"]) == 1
    assert c.get("/jobs?task=other").json()["history"] == []


def test_busy_carries_reason():
    b = Busy("gaming", "msg", 10)
    assert (b.reason, b.message, b.retry_after) == ("gaming", "msg", 10)
