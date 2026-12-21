"""Settings, all from WORKHORSE_* environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import __version__

ALL_TASKS = ("track", "transcribe", "cutout")


def _env(name: str, default: str) -> str:
    return os.environ.get(f"WORKHORSE_{name}", default)


@dataclass
class Config:
    token: str = ""
    # Seconds without jobs before models are unloaded, freeing VRAM.
    idle_s: float = 300
    # VRAM (GB) to always leave free for everything else on the PC when starting a job.
    reserve_gb: float = 2.0
    # What to do while the desktop agent reports a game running: "pause" refuses jobs and
    # unloads models; "share" keeps working as long as there is VRAM headroom.
    on_gaming: str = "pause"
    # An agent report older than this is ignored (agent stopped, PC asleep, ...).
    agent_ttl_s: float = 20
    # Upper bound for a caller's X-Wait (seconds to wait out a pause instead of failing fast).
    max_wait_s: float = 3600
    # Number of finished/refused/failed jobs kept in memory for the /activity view.
    history_size: int = 200
    tasks: list[str] = field(default_factory=lambda: list(ALL_TASKS))
    version: str = __version__

    @classmethod
    def from_env(cls) -> Config:
        tasks = [t.strip() for t in _env("TASKS", ",".join(ALL_TASKS)).split(",") if t.strip()]
        on_gaming = _env("ON_GAMING", "pause")
        if on_gaming not in ("pause", "share"):
            raise ValueError(f"WORKHORSE_ON_GAMING must be pause or share, not {on_gaming!r}")
        return cls(
            token=_env("TOKEN", ""),
            idle_s=float(_env("IDLE", "300")),
            reserve_gb=float(_env("RESERVE_GB", "2")),
            on_gaming=on_gaming,
            agent_ttl_s=float(_env("AGENT_TTL", "20")),
            max_wait_s=float(_env("MAX_WAIT", "3600")),
            history_size=max(0, int(_env("HISTORY", "200"))),
            tasks=tasks,
        )
