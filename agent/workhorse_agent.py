# /// script
# requires-python = ">=3.11"
# dependencies = ["psutil>=6"]
# ///
"""Desktop agent: tells the workhorse container when a game is running, and how busy the GPU is.

It runs on the Windows host (not in Docker), because only the host can see which processes are
running. Every few seconds it POSTs a heartbeat to the worker's /agent:

  {"gaming": true, "game": "Cyberpunk2077", "gpu_util": 97, "vram_used_mb": 14000, "vram_total_mb": 32607}

A game is any running process whose executable lives in a game library folder (Steam, Epic,
GOG, Xbox, ...) or whose name is in --games, minus --ignore. The worker decides what to do
with it (pause or share, see WORKHORSE_ON_GAMING).

  uv run agent/workhorse_agent.py                     # reads WORKHORSE_URL / WORKHORSE_TOKEN or .env
  uv run agent/workhorse_agent.py --once --dry-run    # print what it would send and exit
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from pathlib import Path

# Folders whose executables count as games (matched case-insensitively against the exe path).
GAME_DIRS = [
    "/steamapps/common/",
    "/epic games/",
    "/gog galaxy/games/",
    "/gog games/",
    "/xboxgames/",  # Game Pass / Xbox app default library
    "/riot games/",
    "/ea games/",
    "/ubisoft game launcher/games/",
]
# Launchers and background services that live inside those folders.
NOT_GAME_DIRS = [
    "/epic games/launcher/",
    "/epic games/epic online services/",
    "/riot games/riot client/",
    "/steamapps/common/steamworks shared/",
    "/steamapps/common/steamvr/",
    "/steamapps/common/wallpaper_engine/",
]
# Process names (lower case, no .exe) that are never games.
IGNORE = {"crashreportclient", "unrealcefsubprocess", "soundpad", "fpsmonitor", "lossless scaling"}


def find_game(procs: Iterable[tuple[str, str]], extra: set[str] = frozenset(), ignore: set[str] = frozenset()
              ) -> str | None:
    """procs: (name, exe path) pairs. Returns the name (no .exe) of the first game found."""
    skip = IGNORE | ignore
    for name, exe in procs:
        stem = name.lower().removesuffix(".exe")
        if stem in skip:
            continue
        if stem in extra:
            return name.removesuffix(".exe")
        path = (exe or "").lower().replace("\\", "/")
        if path and any(d in path for d in GAME_DIRS) and not any(d in path for d in NOT_GAME_DIRS):
            return name.removesuffix(".exe")
    return None


def running_processes() -> list[tuple[str, str]]:
    import psutil

    out = []
    for p in psutil.process_iter(["name", "exe"]):
        try:
            out.append((p.info["name"] or "", p.info["exe"] or ""))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return out


def gpu_stats() -> dict:
    """Whole-GPU load from the host's nvidia-smi (empty if unavailable)."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {}
    try:
        out = subprocess.run(
            [exe, "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip().splitlines()[0]
        util, used, total = (int(float(v)) for v in out.split(","))
        return {"gpu_util": util, "vram_used_mb": used, "vram_total_mb": total}
    except Exception:
        return {}


def load_env(path: Path) -> None:
    """Minimal .env reader so the agent can share the container's .env (doesn't override real env)."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def send(url: str, token: str, report: dict) -> dict:
    req = urllib.request.Request(url.rstrip("/") + "/agent", data=json.dumps(report).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Token": token})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def main() -> None:
    load_env(Path(__file__).resolve().parent.parent / ".env")
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", default=os.environ.get("WORKHORSE_URL", "http://localhost:8770"))
    ap.add_argument("--token", default=os.environ.get("WORKHORSE_TOKEN", ""))
    ap.add_argument("--interval", type=float, default=5, help="seconds between heartbeats")
    ap.add_argument("--games", default=os.environ.get("WORKHORSE_AGENT_GAMES", ""),
                    help="extra process names that count as games, comma-separated")
    ap.add_argument("--ignore", default=os.environ.get("WORKHORSE_AGENT_IGNORE", ""),
                    help="process names that are never games, comma-separated")
    ap.add_argument("--once", action="store_true", help="send one heartbeat and exit")
    ap.add_argument("--dry-run", action="store_true", help="print the heartbeat instead of sending it")
    a = ap.parse_args()
    split = lambda s: {x.strip().lower().removesuffix(".exe") for x in s.split(",") if x.strip()}  # noqa: E731
    extra, ignore = split(a.games), split(a.ignore)

    last_state = None
    while True:
        game = find_game(running_processes(), extra, ignore)
        report = {"gaming": game is not None, "game": game, "host": os.environ.get("COMPUTERNAME"), **gpu_stats()}
        if a.dry_run:
            print(json.dumps(report), flush=True)
        else:
            try:
                state = send(a.url, a.token, report).get("state")
                if state != last_state:
                    print(f"{time.strftime('%H:%M:%S')} worker: {state}" + (f" ({game})" if game else ""), flush=True)
                    last_state = state
            except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as e:
                if last_state != "unreachable":
                    print(f"{time.strftime('%H:%M:%S')} worker unreachable at {a.url}: {e}", file=sys.stderr,
                          flush=True)
                    last_state = "unreachable"
        if a.once:
            return
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
