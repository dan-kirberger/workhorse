"""HTTP API. Run with: uvicorn workhorse.app:create_app --factory --host 0.0.0.0 --port 8770

  GET  /            status page with pause/resume (for humans)
  GET  /activity    visual task queue and recent job history (for humans)
  GET  /health      version, capabilities, state and GPU load; no token needed
  GET  /jobs        active queue, running job, and recent job history (JSON); no token needed
  POST /pause       ?reason=   stop taking jobs and unload models (after the running job)
  POST /resume
  POST /mode        ?on_gaming=pause|share
  POST /agent       desktop-agent heartbeat (JSON)
  POST /track, /transcribe, /cutout   the tasks (see workhorse/tasks/)

Busy answers are 503 with a Retry-After header and
{"detail": "<readable message>", "busy": "paused|gaming|vram", "retry_after": <s>}."""

from __future__ import annotations

import hmac
import logging
from collections.abc import Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from . import API_VERSION, tasks
from .config import Config
from .gpuinfo import GpuInfo
from .models import Models
from .page import ACTIVITY_PAGE, PAGE
from .scheduler import Busy, Scheduler, Task

log = logging.getLogger("workhorse")


def create_app(cfg: Config | None = None, builders: list[Callable[[Scheduler], Task]] | None = None,
               gpu: GpuInfo | None = None, reaper: bool = True) -> FastAPI:
    """builders: task constructors (default: the tasks named in WORKHORSE_TASKS)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = cfg or Config.from_env()
    sched = Scheduler(cfg, gpu or GpuInfo(), Models())
    task_list = tasks.load(cfg.tasks, sched) if builders is None else [b(sched) for b in builders]
    if not cfg.token:
        log.warning("WORKHORSE_TOKEN is not set: anyone who can reach this port can use the GPU")

    def auth(x_token: str = Header(""), authorization: str = Header("")):
        if not cfg.token:
            return
        given = x_token or authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given, cfg.token):
            raise HTTPException(401, "bad token")

    app = FastAPI(title="workhorse", version=cfg.version)
    app.state.sched = sched

    @app.exception_handler(Busy)
    async def busy(_req: Request, e: Busy):
        return JSONResponse({"detail": e.message, "busy": e.reason, "retry_after": e.retry_after},
                            status_code=503, headers={"Retry-After": str(e.retry_after)})

    for t in task_list:
        sched.tasks[t.name] = t
        app.include_router(t.router, dependencies=[Depends(auth)])

    @app.get("/health")
    def health():
        load = sched.load()
        return {
            "ok": load["vram_total_gb"] is not None and bool(sched.tasks),
            "version": cfg.version,
            "api": API_VERSION,
            "capabilities": sorted(sched.tasks),
            "state": sched.state(),
            "paused": {"reason": sched.paused.reason, "since": sched.paused.since} if sched.paused else None,
            "mode": sched.mode,
            "game": sched.gaming(),
            "load": load,
            "loaded": sched.models.names(),
            "agent": sched.agent_status(),
            "auth": bool(cfg.token),
            # kept for older gifslop clients
            "gpu": (sched.gpu.snapshot() or {}).get("name"),
            "vram_free_gb": load["vram_free_gb"],
            "vram_total_gb": load["vram_total_gb"],
        }

    @app.post("/pause", dependencies=[Depends(auth)])
    def pause(reason: str = "manual"):
        sched.pause(reason)
        return {"state": sched.state()}

    @app.post("/resume", dependencies=[Depends(auth)])
    def resume():
        sched.resume()
        return {"state": sched.state()}

    @app.post("/mode", dependencies=[Depends(auth)])
    def mode(on_gaming: str):
        try:
            sched.set_mode(on_gaming)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return {"mode": sched.mode, "state": sched.state()}

    @app.post("/agent", dependencies=[Depends(auth)])
    async def agent(request: Request):
        data = await request.json()
        if not isinstance(data, dict):
            raise HTTPException(400, "expected a JSON object")
        sched.report(data)
        return {"state": sched.state(), "mode": sched.mode}

    @app.get("/jobs")
    def jobs(limit: int | None = None, task: str | None = None, status: str | None = None):
        return sched.jobs_snapshot(limit=limit, task=task, status=status)

    @app.get("/", response_class=HTMLResponse)
    def page():
        return PAGE

    @app.get("/activity", response_class=HTMLResponse)
    def activity_page():
        return ACTIVITY_PAGE

    if reaper:
        sched.start_reaper()
    return app
