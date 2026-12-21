from __future__ import annotations

import time

import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient

from workhorse.app import create_app
from workhorse.config import Config
from workhorse.scheduler import Task
from workhorse.tasks import wait_s

TOKEN = "secret"


class FakeGpu:
    """Stands in for NVML: tests set free VRAM and utilisation directly."""

    def __init__(self):
        self.free = 20.0
        self.util = 5

    def snapshot(self):
        return {"name": "Fake GPU", "vram_total_gb": 32.0, "vram_used_gb": round(32 - self.free, 1),
                "vram_free_gb": self.free, "util": self.util, "ours_gb": 0.0}

    def free_gb(self):
        return self.free


def echo_task(sched) -> Task:
    """A GPU-free task: loads a fake model, optionally sleeps, returns the body length."""
    router = APIRouter()

    @router.post("/echo")
    async def echo(request: Request, sleep: float = 0, fail: bool = False):
        body = await request.body()

        def run():
            sched.models.get("echo-model", lambda: object())
            time.sleep(sleep)
            if fail:
                raise RuntimeError("boom")
            return {"len": len(body)}

        return await sched.run("echo", run, wait_s(request), info=f"{len(body)} B")

    return Task(name="echo", model="echo-model", vram_gb=4, router=router)


@pytest.fixture
def gpu():
    return FakeGpu()


@pytest.fixture
def cfg():
    return Config(token=TOKEN, agent_ttl_s=20, reserve_gb=2, tasks=[])


@pytest.fixture
def app(cfg, gpu):
    return create_app(cfg, builders=[echo_task], gpu=gpu, reaper=False)


@pytest.fixture
def sched(app):
    return app.state.sched


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def auth():
    return {"X-Token": TOKEN}
