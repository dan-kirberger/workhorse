"""Who gets the GPU: one job at a time, nothing while paused or (by default) while a game runs.

A job either runs, queues behind the running job, or is refused with Busy (HTTP 503) so the
caller can show "GPU busy, try later". Callers that would rather wait out a pause send an
X-Wait header (seconds)."""

from __future__ import annotations

import logging
import threading
import time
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
        self.waiting = 0
        self.running: str | None = None
        self._running_since = 0.0
        self.done = 0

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

    def run_sync(self, name: str, fn: Callable[[], T], wait_s: float = 0.0) -> T:
        """Run fn holding the GPU. Queues behind a running job; raises Busy once wait_s is used up."""
        task = self.tasks[name]
        deadline = time.monotonic() + max(0.0, min(wait_s, self.cfg.max_wait_s))

        def refuse_or_wait(busy: Busy) -> None:
            if time.monotonic() >= deadline:
                raise busy
            time.sleep(1)

        with self._state:
            self.waiting += 1
        try:
            while True:
                # Pauses fail fast even while queued; VRAM is only judged once the slot is ours
                # (the running job's VRAM would otherwise count against us).
                busy = self.blocked(task, check_vram=False)
                if busy:
                    refuse_or_wait(busy)
                    continue
                if not self._slot.acquire(timeout=1):
                    continue
                busy = self.blocked(task)
                if busy:
                    self._slot.release()
                    refuse_or_wait(busy)
                    continue
                break
        finally:
            with self._state:
                self.waiting -= 1
        self.running, self._running_since = name, time.monotonic()
        try:
            return fn()
        finally:
            self.running = None
            self.done += 1
            self.models.touch()
            self._slot.release()

    async def run(self, name: str, fn: Callable[[], T], wait_s: float = 0.0) -> T:
        """run_sync off the event loop, so /health stays responsive during jobs."""
        return await run_in_threadpool(self.run_sync, name, fn, wait_s)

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
        if self.gaming():
            level = "gaming"
        elif util is None:
            level = "unknown"
        elif self.running:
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
            "running": self.running,
            "running_s": round(time.monotonic() - self._running_since, 1) if self.running else None,
            "queued": self.waiting,
            "done": self.done,
        }

    def _agent_fresh(self) -> bool:
        return self.agent is not None and time.monotonic() - self._agent_at <= self.cfg.agent_ttl_s

    def agent_status(self) -> dict | None:
        if self.agent is None:
            return None
        return {**self.agent, "age_s": round(time.monotonic() - self._agent_at, 1), "fresh": self._agent_fresh()}
