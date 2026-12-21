"""Synthetic GPU-free demo server for workhorse UI development and Playwright captures.

Runs the real FastAPI app (GET /, GET /activity, GET /health, GET /jobs, controls) backed by a
fake NVML GPU, simulated track/transcribe/cutout tasks, seeded done/refused/error history, and
an optional live background traffic generator. All data is strictly synthetic.

Usage:
    uv run python scripts/demo_server.py
    uv run python scripts/demo_server.py --port 8771 --no-traffic
"""

from __future__ import annotations

import argparse
import itertools
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

import uvicorn
from fastapi import APIRouter, FastAPI, Request

from workhorse.app import create_app
from workhorse.config import Config
from workhorse.scheduler import Busy, Job, Scheduler, Task
from workhorse.tasks import wait_s

DEMO_GPU_NAME = "NVIDIA GeForce RTX 5090 (Demo)"

TASK_SPECS: dict[str, dict[str, Any]] = {
    "track": {"model": "sam2", "vram_gb": 6.0, "default_info": "180 frames"},
    "transcribe": {"model": "whisper", "vram_gb": 4.0, "default_info": "18.5s audio"},
    "cutout": {"model": "birefnet", "vram_gb": 3.0, "default_info": "1280x720"},
}

MODEL_VRAM_GB: dict[str, float] = {spec["model"]: float(spec["vram_gb"]) for spec in TASK_SPECS.values()}


@dataclass(frozen=True)
class SeedSpec:
    task: str
    status: str
    info: str
    ago_s: float
    wait_s: float
    run_s: float | None = None
    busy_reason: str | None = None
    detail: str | None = None


# Strictly synthetic history records (ordered oldest -> newest so newest appears first in /jobs).
SEED_JOBS: tuple[SeedSpec, ...] = (
    SeedSpec("cutout", "done", "1024x1024", ago_s=780, wait_s=0.0, run_s=1.15),
    SeedSpec("transcribe", "done", "24.0s audio", ago_s=640, wait_s=0.12, run_s=2.85),
    SeedSpec(
        "track",
        "refused",
        "240 frames",
        ago_s=520,
        wait_s=0.0,
        busy_reason="gaming",
        detail="GPU busy, someone's playing DemoRacer. Try again later",
    ),
    SeedSpec(
        "cutout",
        "refused",
        "1920x1080",
        ago_s=470,
        wait_s=0.0,
        busy_reason="paused",
        detail="GPU worker is paused (manual), try again later",
    ),
    SeedSpec(
        "track",
        "error",
        "96 frames",
        ago_s=360,
        wait_s=0.05,
        run_s=0.42,
        detail="422: couldn't find anything at that spot; try a box around the object",
    ),
    SeedSpec("track", "done", "180 frames", ago_s=240, wait_s=0.0, run_s=4.62),
    SeedSpec("transcribe", "done", "14.2s audio", ago_s=150, wait_s=0.84, run_s=1.94),
    SeedSpec("cutout", "done", "1280x720", ago_s=75, wait_s=0.0, run_s=1.38),
    SeedSpec("track", "done", "300 frames", ago_s=28, wait_s=1.15, run_s=5.40),
)

# Cycling synthetic jobs submitted while live traffic is enabled.
TRAFFIC_PLAN: tuple[tuple[str, str, float, float], ...] = (
    ("track", "150 frames", 2.6, 45.0),
    ("cutout", "1920x1080", 1.9, 30.0),
    ("transcribe", "19.6s audio", 2.2, 30.0),
    ("track", "210 frames", 2.8, 60.0),
    ("cutout", "1280x720", 1.8, 30.0),
    ("transcribe", "31.4s audio", 2.4, 45.0),
)


class DemoGpu:
    """Fake NVML GPU returning realistic synthetic VRAM and utilisation stats."""

    def __init__(self, name: str = DEMO_GPU_NAME, total_gb: float = 32.0, base_used_gb: float = 2.4):
        self.name = name
        self.total_gb = total_gb
        self.base_used_gb = base_used_gb
        self._sched: Scheduler | None = None
        self.free_override: float | None = None
        self.util_override: int | None = None

    def attach(self, sched: Scheduler) -> None:
        self._sched = sched

    def snapshot(self) -> dict[str, Any]:
        sched = self._sched
        loaded = sched.models.names() if sched else []
        running = sched.running if sched else None
        gaming = bool(sched.gaming()) if sched else False

        ours_gb = sum(MODEL_VRAM_GB.get(m, 2.0) for m in loaded)
        if running:
            ours_gb += 0.8
        ours_gb = round(ours_gb, 1)

        if self.free_override is not None:
            free_gb = round(max(0.0, min(self.total_gb, self.free_override)), 1)
            used_gb = round(max(0.0, self.total_gb - free_gb), 1)
        else:
            game_gb = 8.4 if gaming else 0.0
            used_gb = round(min(self.total_gb, self.base_used_gb + ours_gb + game_gb), 1)
            free_gb = round(max(0.0, self.total_gb - used_gb), 1)

        if self.util_override is not None:
            util = self.util_override
        elif gaming:
            util = 86
        elif running:
            # Smoothly vary between 76% and 89% while a simulated job runs.
            util = 76 + int(time.monotonic() * 2) % 14
        else:
            util = 8

        return {
            "name": self.name,
            "vram_total_gb": self.total_gb,
            "vram_used_gb": used_gb,
            "vram_free_gb": free_gb,
            "util": util,
            "ours_gb": ours_gb,
        }

    def free_gb(self) -> float:
        return float(self.snapshot()["vram_free_gb"])


def _sleep_interruptible(duration: float, stop_event: threading.Event | None) -> None:
    if duration <= 0:
        return
    if stop_event is not None:
        stop_event.wait(duration)
    else:
        time.sleep(duration)


def _make_demo_task_builder(name: str, stop_event: threading.Event | None):
    spec = TASK_SPECS[name]
    model_key = str(spec["model"])
    vram_gb = float(spec["vram_gb"])
    default_info = str(spec["default_info"])

    def build(sched: Scheduler) -> Task:
        router = APIRouter()

        @router.post(f"/{name}")
        async def handle(
            request: Request,
            duration: float = 0.6,
            info: str = "",
            fail: bool = False,
            error: str = "simulated demo failure",
        ):
            job_info = info or default_info

            def run():
                sched.models.get(model_key, lambda: object())
                _sleep_interruptible(max(0.0, duration), stop_event)
                if fail:
                    raise RuntimeError(error)
                return {"ok": True, "task": name, "demo": True, "info": job_info}

            return await sched.run(name, run, wait_s(request), info=job_info)

        return Task(name=name, model=model_key, vram_gb=vram_gb, router=router)

    return build


def build_demo_task_builders(stop_event: threading.Event | None = None) -> list:
    """Return task builders for simulated track, transcribe, and cutout capabilities."""
    return [_make_demo_task_builder(name, stop_event) for name in TASK_SPECS]


def seed_demo_history(
    sched: Scheduler,
    now_wall: float | None = None,
    now_mono: float | None = None,
    specs: tuple[SeedSpec, ...] = SEED_JOBS,
) -> None:
    """Seed representative synthetic done/refused/error history and warm models."""
    wall = time.time() if now_wall is None else now_wall
    mono = time.monotonic() if now_mono is None else now_mono

    # Warm two models so /health and / show realistic loaded models immediately.
    sched.models.get("sam2", lambda: object())
    sched.models.get("whisper", lambda: object())

    with sched._state:
        for spec in specs:
            sched._next_job_id += 1
            queued_wall = wall - spec.ago_s
            queued_mono = mono - spec.ago_s
            if spec.status == "refused":
                started_wall = None
                started_mono = None
                finished_wall = queued_wall + spec.wait_s
                finished_mono = queued_mono + spec.wait_s
                sched.refused += 1
            else:
                run_s = spec.run_s or 0.0
                started_wall = queued_wall + spec.wait_s
                started_mono = queued_mono + spec.wait_s
                finished_wall = started_wall + run_s
                finished_mono = started_mono + run_s
                if spec.status == "done":
                    sched.done += 1
                else:
                    sched.failed += 1

            job = Job(
                id=sched._next_job_id,
                task=spec.task,
                status=spec.status,
                info=spec.info,
                queued_at=queued_wall,
                _queued_mono=queued_mono,
                wait_budget_s=0.0,
                started_at=started_wall,
                finished_at=finished_wall,
                _started_mono=started_mono,
                _finished_mono=finished_mono,
                busy_reason=spec.busy_reason,
                detail=spec.detail,
            )
            sched._record_history(job)

    sched.report({"gaming": False, "game": None})


def create_demo_app(
    *,
    seed: bool = True,
    token: str = "",
    version: str = "demo",
    stop_event: threading.Event | None = None,
) -> FastAPI:
    """Build a GPU-free FastAPI app configured with synthetic GPU, tasks, and optional seeded history."""
    stop = stop_event or threading.Event()
    gpu = DemoGpu()
    cfg = Config(token=token, tasks=[], version=version, agent_ttl_s=20, reserve_gb=2.0, history_size=200)
    app = create_app(cfg, builders=build_demo_task_builders(stop), gpu=gpu, reaper=False)
    sched: Scheduler = app.state.sched
    gpu.attach(sched)
    app.state.demo_gpu = gpu
    app.state.demo_stop_event = stop
    if seed:
        seed_demo_history(sched)
    else:
        sched.report({"gaming": False, "game": None})
    return app


class TrafficGenerator:
    """Submits synthetic jobs through the scheduler so / and /activity show live queue activity."""

    def __init__(
        self,
        sched: Scheduler,
        gpu: DemoGpu,
        stop_event: threading.Event,
        *,
        target_inflight: int = 3,
        plan: tuple[tuple[str, str, float, float], ...] = TRAFFIC_PLAN,
    ):
        self.sched = sched
        self.gpu = gpu
        self.stop_event = stop_event
        self.target_inflight = max(1, target_inflight)
        self._cycle = itertools.cycle(plan)
        self._lock = threading.Lock()
        self._inflight = 0
        self._workers: list[threading.Thread] = []
        self._coord: threading.Thread | None = None

    def start(self) -> None:
        if self._coord is not None:
            return
        self._coord = threading.Thread(target=self._loop, daemon=True, name="demo-traffic")
        self._coord.start()

    def stop(self, timeout: float = 5.0) -> None:
        self.stop_event.set()
        if self._coord is not None:
            self._coord.join(timeout=timeout)
        with self._lock:
            workers = list(self._workers)
        for worker in workers:
            worker.join(timeout=timeout)

    def _spawn_job(self) -> None:
        task_name, info, duration_s, wait_budget_s = next(self._cycle)
        model_key = str(TASK_SPECS[task_name]["model"])

        def worker() -> None:
            try:
                def run():
                    self.sched.models.get(model_key, lambda: object())
                    _sleep_interruptible(duration_s, self.stop_event)
                    return {"ok": True}

                self.sched.run_sync(task_name, run, wait_s=wait_budget_s, info=info)
            except Busy:
                pass
            finally:
                with self._lock:
                    self._inflight -= 1

        t = threading.Thread(target=worker, daemon=True, name=f"demo-job-{task_name}")
        with self._lock:
            self._inflight += 1
            self._workers = [w for w in self._workers if w.is_alive()]
            self._workers.append(t)
        t.start()

    def _loop(self) -> None:
        last_heartbeat = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            if now - last_heartbeat >= 3.0:
                self.sched.report({"gaming": False, "game": None})
                last_heartbeat = now

            if not self.sched.paused and not self.sched.gaming():
                with self._lock:
                    needed = self.target_inflight - self._inflight
                for _ in range(max(0, needed)):
                    if self.stop_event.is_set():
                        break
                    self._spawn_job()
                    # Small stagger preserves deterministic queue ordering and readable wait times.
                    self.stop_event.wait(0.12)

            self.stop_event.wait(0.25)


class DemoServer:
    """Context manager that runs the synthetic demo app in a background uvicorn thread."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        seed: bool = True,
        traffic: bool = True,
        target_inflight: int = 3,
        token: str = "",
    ):
        self.host = host
        self.requested_port = port
        self.port = port
        self.seed = seed
        self.enable_traffic = traffic
        self.target_inflight = target_inflight
        self.token = token
        self.stop_event = threading.Event()
        self.app: FastAPI | None = None
        self.sched: Scheduler | None = None
        self.traffic: TrafficGenerator | None = None
        self._sock: socket.socket | None = None
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _wait_ready(self, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        url = f"{self.base_url}/health"
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=1.0) as resp:
                    if resp.status == 200:
                        return
            except (urllib.error.URLError, TimeoutError, OSError):
                time.sleep(0.05)
        raise RuntimeError(f"Demo server failed to respond on {url} within {timeout:.1f}s")

    def __enter__(self) -> DemoServer:
        self.app = create_demo_app(seed=self.seed, token=self.token, stop_event=self.stop_event)
        self.sched = self.app.state.sched
        gpu: DemoGpu = self.app.state.demo_gpu

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.requested_port))
        sock.listen(64)
        self._sock = sock
        self.port = int(sock.getsockname()[1])

        config = uvicorn.Config(self.app, host=self.host, port=self.port, log_level="warning", access_log=False)
        self._server = uvicorn.Server(config)
        self._server.install_signal_handlers = lambda: None
        self._thread = threading.Thread(
            target=self._server.run,
            kwargs={"sockets": [sock]},
            daemon=True,
            name="demo-uvicorn",
        )
        self._thread.start()
        self._wait_ready()

        if self.enable_traffic:
            self.traffic = TrafficGenerator(
                self.sched,
                gpu,
                self.stop_event,
                target_inflight=self.target_inflight,
            )
            self.traffic.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop_event.set()
        if self.traffic is not None:
            self.traffic.stop(timeout=5.0)
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a GPU-free synthetic workhorse demo server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8771, help="TCP port (default: 8771)")
    parser.add_argument("--no-seed", action="store_true", help="Start with empty job history")
    parser.add_argument("--no-traffic", action="store_true", help="Disable synthetic live queue traffic")
    parser.add_argument("--token", default="", help="Optional WORKHORSE_TOKEN for testing auth")
    args = parser.parse_args()

    with DemoServer(
        host=args.host,
        port=args.port,
        seed=not args.no_seed,
        traffic=not args.no_traffic,
        token=args.token,
    ) as srv:
        print(f"workhorse demo server listening on {srv.base_url}/ and {srv.base_url}/activity (Ctrl+C to stop)")
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            print("\nStopping demo server...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
