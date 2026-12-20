"""Tasks: one module per capability, each exposing `build(sched) -> Task`.

A task whose ML dependencies fail to import is skipped and left out of /health's
capabilities, so callers only offer features that actually work here."""

from __future__ import annotations

import importlib
import logging

from fastapi import Request

from ..scheduler import Scheduler, Task

log = logging.getLogger("workhorse")


def load(names: list[str], sched: Scheduler) -> list[Task]:
    tasks = []
    for name in names:
        try:
            mod = importlib.import_module(f"{__name__}.{name}")
            tasks.append(mod.build(sched))
        except Exception as e:
            log.warning("task %s unavailable: %s", name, e)
    return tasks


def wait_s(request: Request) -> float:
    """Seconds the caller is willing to wait out a pause (X-Wait header); 0 = fail fast."""
    try:
        return max(0.0, float(request.headers.get("x-wait", "0")))
    except ValueError:
        return 0.0
