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
    assert r.status_code == 200 and "workhorse" in r.text


def test_busy_carries_reason():
    b = Busy("gaming", "msg", 10)
    assert (b.reason, b.message, b.retry_after) == ("gaming", "msg", 10)
