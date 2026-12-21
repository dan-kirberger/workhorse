"""Who gets the GPU: one job at a time, nothing while paused or (by default) while a game runs.

A job either runs, queues behind the running job, or is refused with Busy (HTTP 503) so the
caller can show "GPU busy, try later". Callers that would rather wait out a pause send an
X-Wait header (seconds)."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from fastapi import APIRouter
from starlette.concurrency import run_in_threadpool

from .config import Config
from .gpuinfo import GpuInfo
from .models import Models

log = logging.getLogger("workhorse")
T = TypeVar("T")


class Busy(Exception):
    """The GPU can't take a job right now. `reason` is machine-readable: paused | gaming | vram."""

    def __init__(self, reason: str, message: str, retry_after: int = 60):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.retry_after = retry_after


@dataclass
class Task:
    """A capability the worker offers (e.g. "track"), with its HTTP routes."""

    name: str
    model: str  # key in Models; a job needs `vram_gb` free only when this isn't loaded yet
    vram_gb: float  # rough peak VRAM for load + one job
    router: APIRouter


@dataclass
class Pause:
    reason: str
    since: float  # wall clock


@dataclass
class Job:
    """Lifecycle record for a single scheduled job (queued -> running -> done|error, or refused)."""

    id: int
    task: str
    status: str  # queued | running | done | refused | error
    queued_at: float  # wall clock
    _queued_mono: float
    info: str = ""
    wait_budget_s: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    _started_mono: float | None = None
    _finished_mono: float | None = None
    blocked_reason: str | None = None  # slot | paused | gaming | vram (while queued)
    busy_reason: str | None = None  # paused | gaming | vram (when refused)
    detail: str | None = None  # human-readable refusal or error summary

    def to_dict(self, now_mono: float) -> dict:
        if self.status == "queued":
            wait_s = max(0.0, now_mono - self._queued_mono)
            run_s = None
            total_s = wait_s
        elif self.status == "running":
            start = self._started_mono if self._started_mono is not None else now_mono
            wait_s = max(0.0, start - self._queued_mono)
            run_s = max(0.0, now_mono - start)
            total_s = max(0.0, now_mono - self._queued_mono)
        elif self.status == "refused":
            end = self._finished_mono if self._finished_mono is not None else now_mono
            wait_s = max(0.0, end - self._queued_mono)
            run_s = None
            total_s = wait_s
        else:
            start = self._started_mono if self._started_mono is not None else self._queued_mono
            end = self._finished_mono if self._finished_mono is not None else now_mono
            wait_s = max(0.0, start - self._queued_mono)
            run_s = max(0.0, end - start)
            total_s = max(0.0, end - self._queued_mono)
        return {
            "id": self.id,
            "task": self.task,
            "status": self.status,
            "info": self.info or None,
            "queued_at": round(self.queued_at, 3),
            "started_at": round(self.started_at, 3) if self.started_at is not None else None,
            "finished_at": round(self.finished_at, 3) if self.finished_at is not None else None,
            "wait_s": round(wait_s, 2),
            "run_s": round(run_s, 2) if run_s is not None else None,
            "total_s": round(total_s, 2),
            "wait_budget_s": self.wait_budget_s,
            "blocked_reason": self.blocked_reason,
            "busy_reason": self.busy_reason,
            "detail": self.detail,
        }


def _err_detail(exc: BaseException) -> str:
    detail = getattr(exc, "detail", None)
    text = str(detail) if detail else f"{type(exc).__name__}: {exc}"
    return text[:200]


class Scheduler:
    def __init__(self, cfg: Config, gpu: GpuInfo, models: Models):
        self.cfg = cfg
        self.gpu = gpu
        self.models = models
        self.tasks: dict[str, Task] = {}
        self.mode = cfg.on_gaming
        self.paused: Pause | None = None
        self.agent: dict | None = None  # last desktop-agent report
        self._agent_at = 0.0
        self._slot = threading.Lock()  # the GPU: held while a job runs or models unload
        self._state = threading.Lock()
        self._next_job_id = 0
        self._queued: list[Job] = []
        self._running_job: Job | None = None
        self._history: deque[Job] = deque(maxlen=cfg.history_size)
        self.running: str | None = None
        self._running_since = 0.0
        self.done = 0
        self.refused = 0
        self.failed = 0

    @property
    def waiting(self) -> int:
        with self._state:
            return len(self._queued)

    # ------------------------------------------------------------------ controls

    def pause(self, reason: str = "manual") -> None:
        self.paused = Pause(reason=reason or "manual", since=time.time())
        log.info("paused (%s)", self.paused.reason)
        self._unload_soon()

    def resume(self) -> None:
        if self.paused:
            log.info("resumed")
        self.paused = None

    def set_mode(self, mode: str) -> None:
        if mode not in ("pause", "share"):
            raise ValueError("mode must be pause or share")
        self.mode = mode
        if mode == "pause" and self.gaming():
            self._unload_soon()

    def report(self, data: dict) -> None:
        """A desktop-agent heartbeat: {"gaming": bool, "game": str?, "gpu_util": int?, ...}."""
        was = self.gaming()
        self.agent = data
        self._agent_at = time.monotonic()
        now = self.gaming()
        if now != was:
            log.info("agent: %s", f"gaming ({now})" if now else "no game")
        if now and not was and self.mode == "pause":
            self._unload_soon()

    def gaming(self) -> str | None:
        """Name of the game the agent sees running (None if none, or the agent went quiet)."""
        a = self.agent
        if not a or time.monotonic() - self._agent_at > self.cfg.agent_ttl_s or not a.get("gaming"):
            return None
        return str(a.get("game") or "a game")

    # ------------------------------------------------------------------ admission

    def blocked(self, task: Task, check_vram: bool = True) -> Busy | None:
        if self.paused:
            return Busy("paused", f"GPU worker is paused ({self.paused.reason}), try again later")
        game = self.gaming()
        if game and self.mode == "pause":
            return Busy("gaming", f"GPU busy, someone's playing {game}. Try again later")
        if check_vram:
            free = self.gpu.free_gb()
            need = (0.0 if self.models.loaded(task.model) else task.vram_gb) + self.cfg.reserve_gb
            if free is not None and free < need:
                return Busy("vram", f"GPU busy: {free:.1f} GB VRAM free, {task.name} needs about {need:.0f} GB",
                            retry_after=30)
        return None

    def _remove_queued(self, job: Job) -> None:
        try:
            self._queued.remove(job)
        except ValueError:
            pass

    def _record_history(self, job: Job) -> None:
        if self.cfg.history_size > 0:
            self._history.appendleft(job)

    def run_sync(self, name: str, fn: Callable[[], T], wait_s: float = 0.0, info: str = "") -> T:
        """Run fn holding the GPU. Queues behind a running job; raises Busy once wait_s is used up."""
        task = self.tasks[name]
        budget = max(0.0, min(wait_s, self.cfg.max_wait_s))
        now_wall = time.time()
        now_mono = time.monotonic()
        deadline = now_mono + budget

        with self._state:
            self._next_job_id += 1
            job = Job(
                id=self._next_job_id,
                task=name,
                status="queued",
                info=info,
                queued_at=now_wall,
                wait_budget_s=round(budget, 2),
                _queued_mono=now_mono,
            )
            self._queued.append(job)

        def refuse_or_wait(busy: Busy) -> None:
            if time.monotonic() >= deadline:
                raise busy
            with self._state:
                job.blocked_reason = busy.reason
            time.sleep(1)

        acquired = False
        try:
            while True:
                # Pauses fail fast even while queued; VRAM is only judged once the slot is ours
                # (the running job's VRAM would otherwise count against us).
                busy = self.blocked(task, check_vram=False)
                if busy:
                    refuse_or_wait(busy)
                    continue
                with self._state:
                    job.blocked_reason = "slot"
                if not self._slot.acquire(timeout=1):
                    continue
                busy = self.blocked(task)
                if busy:
                    self._slot.release()
                    refuse_or_wait(busy)
                    continue
                acquired = True
                break
        except Busy as e:
            with self._state:
                self._remove_queued(job)
                job.status = "refused"
                job.blocked_reason = None
                job.busy_reason = e.reason
                job.detail = e.message
                job.finished_at = time.time()
                job._finished_mono = time.monotonic()
                self._record_history(job)
                self.refused += 1
            raise
        except BaseException as e:
            with self._state:
                self._remove_queued(job)
                job.status = "error"
                job.blocked_reason = None
                job.detail = _err_detail(e)
                job.finished_at = time.time()
                job._finished_mono = time.monotonic()
                self._record_history(job)
                self.failed += 1
            raise
        finally:
            if not acquired:
                with self._state:
                    self._remove_queued(job)

        try:
            start_wall = time.time()
            start_mono = time.monotonic()
            with self._state:
                self._remove_queued(job)
                job.status = "running"
                job.blocked_reason = None
                job.started_at = start_wall
                job._started_mono = start_mono
                self._running_job = job
                self.running = name
                self._running_since = start_mono
            result = fn()
        except BaseException as e:
            end_wall = time.time()
            end_mono = time.monotonic()
            with self._state:
                self._running_job = None
                self.running = None
                job.status = "error"
                job.detail = _err_detail(e)
                job.finished_at = end_wall
                job._finished_mono = end_mono
                self._record_history(job)
                self.failed += 1
            raise
        else:
            end_wall = time.time()
            end_mono = time.monotonic()
            with self._state:
                self._running_job = None
                self.running = None
                job.status = "done"
                job.finished_at = end_wall
                job._finished_mono = end_mono
                self._record_history(job)
                self.done += 1
            return result
        finally:
            with self._state:
                if self._running_job is job:
                    self._running_job = None
                    self.running = None
            self.models.touch()
            self._slot.release()

    async def run(self, name: str, fn: Callable[[], T], wait_s: float = 0.0, info: str = "") -> T:
        """run_sync off the event loop, so /health stays responsive during jobs."""
        return await run_in_threadpool(self.run_sync, name, fn, wait_s, info)

    # ------------------------------------------------------------------ unloading

    def _unload_soon(self) -> None:
        """Unload models as soon as the running job (if any) finishes."""

        def go():
            with self._slot:
                self.models.unload_all()

        threading.Thread(target=go, daemon=True).start()

    def reap_idle(self) -> None:
        if self.models.names() and time.monotonic() - self.models.last_used > self.cfg.idle_s:
            if self._slot.acquire(blocking=False):
                try:
                    self.models.unload_all()
                finally:
                    self._slot.release()

    def start_reaper(self) -> None:
        def loop():
            while True:
                time.sleep(15)
                try:
                    self.reap_idle()
                except Exception:
                    log.exception("idle reaper")

        threading.Thread(target=loop, daemon=True, name="reaper").start()

    # ------------------------------------------------------------------ reporting

    def state(self) -> str:
        if self.paused:
            return "paused"
        if self.gaming():
            return "gaming" if self.mode == "pause" else "sharing"
        return "working" if self.running else "idle"

    def load(self) -> dict:
        """How busy the GPU is, for callers deciding whether to send work and for humans."""
        snap = self.gpu.snapshot() or {}
        a = self.agent if self._agent_fresh() else None
        util = snap.get("util")
        if a and a.get("gpu_util") is not None:
            util = a["gpu_util"]  # the host's view is the more trustworthy one under WSL2
        with self._state:
            running = self.running
            running_since = self._running_since
            queued = len(self._queued)
            done = self.done
        if self.gaming():
            level = "gaming"
        elif util is None:
            level = "unknown"
        elif running:
            level = "working"
        else:
            level = "idle" if util < 15 else "light" if util < 60 else "heavy"
        return {
            "level": level,
            "gpu_util": util,
            "vram_free_gb": snap.get("vram_free_gb"),
            "vram_used_gb": snap.get("vram_used_gb"),
            "vram_total_gb": snap.get("vram_total_gb"),
            "vram_ours_gb": snap.get("ours_gb"),
            "running": running,
            "running_s": round(time.monotonic() - running_since, 1) if running else None,
            "queued": queued,
            "done": done,
        }

    def jobs_snapshot(self, limit: int | None = None, task: str | None = None, status: str | None = None) -> dict:
        """Active queue, currently running job, and recent job history (newest first)."""
        now_wall = time.time()
        now_mono = time.monotonic()
        with self._state:
            running = self._running_job.to_dict(now_mono) if self._running_job else None
            queued = [j.to_dict(now_mono) for j in self._queued]
            history_items = list(self._history)
            summary = {
                "running": 1 if self._running_job else 0,
                "queued": len(self._queued),
                "done": self.done,
                "refused": self.refused,
                "error": self.failed,
                "history_limit": self.cfg.history_size,
            }
        if task:
            history_items = [j for j in history_items if j.task == task]
        if status:
            history_items = [j for j in history_items if j.status == status]
        if limit is not None:
            history_items = history_items[: max(0, limit)]
        return {
            "now": round(now_wall, 3),
            "state": self.state(),
            "game": self.gaming(),
            "paused": {"reason": self.paused.reason, "since": self.paused.since} if self.paused else None,
            "capabilities": sorted(self.tasks),
            "summary": summary,
            "running": running,
            "queued": queued,
            "history": [j.to_dict(now_mono) for j in history_items],
        }

    def _agent_fresh(self) -> bool:
        return self.agent is not None and time.monotonic() - self._agent_at <= self.cfg.agent_ttl_s

    def agent_status(self) -> dict | None:
        if self.agent is None:
            return None
        return {**self.agent, "age_s": round(time.monotonic() - self._agent_at, 1), "fresh": self._agent_fresh()}
