# AGENTS.md: working on workhorse

workhorse is a home GPU worker. It runs as a Docker container (CUDA 12.8, PyTorch) on the
owner's Windows gaming PC (RTX 5090, Docker Desktop on WSL 2). Other machines, mainly an Unraid
server running [gifslop](https://github.com/dan-kirberger/gifslop), send it ML jobs over HTTP
across a Tailscale tailnet. It must get out of the way when the owner games: a small agent on the
Windows host reports running games, and the worker pauses (or shares, if configured).

`README.md` is the user-facing overview (setup, API, config). Read it before changing behaviour
that callers or the owner see.

## Layout

```
src/workhorse/
  app.py          FastAPI app factory: /health, /pause, /resume, /mode, /agent, status page, task routers
  scheduler.py    who gets the GPU: one job at a time, pause/gaming/VRAM admission, Busy -> 503, idle unload
  models.py       loaded-model registry (lazy load, unload all)
  gpuinfo.py      NVML snapshot (VRAM, utilisation); None when there's no GPU
  config.py       WORKHORSE_* env vars
  page.py         the status page (inline HTML/JS, no build step)
  tasks/          one module per capability, each exposing build(sched) -> Task
    track.py      SAM 2.1 object following        (ported from gifslop gpu/worker.py)
    transcribe.py Whisper speech-to-text
    cutout.py     BiRefNet background removal
agent/
  workhorse_agent.py  Windows host agent (uv inline-script, psutil): game detection + host GPU stats
  install.ps1         registers the agent as a logon scheduled task (uvw, no window)
scripts/
  demo_server.py      GPU-free synthetic demo server (fake NVML GPU, simulated tasks, live traffic)
  capture_ui.py       Playwright UI smoke check + screenshot/video capture (writes to artifacts/ui-capture/)
tests/            pytest; a fake GPU and a GPU-free "echo" task (conftest.py)
Dockerfile, compose.yaml, requirements-gpu.txt   the CUDA image; ML deps live only there
```

## Commands

```sh
uv sync                                   # core deps + dev tools (no torch, no CUDA)
uv run ruff check .
uv run pytest -q
uv run python -m compileall -q src agent  # the GPU tasks can't be imported without torch
uv run --script agent/workhorse_agent.py --once --dry-run   # what the agent sees right now

# GPU-free UI demo & Playwright capture (Playwright stays out of core deps / uv.lock):
uv run python scripts/demo_server.py                                  # interactive synthetic demo on :8771
uv run --isolated --with playwright playwright install chromium       # once per machine
uv run --isolated --with playwright python scripts/capture_ui.py      # smoke checks + screenshots/video -> artifacts/ui-capture/

docker compose up -d --build              # build + run the real thing (GPU PC only)
curl -s localhost:8770/health
```

CI (`.github/workflows/ci.yml`) runs the first four on every push and PR. `image.yml` builds the
CUDA image and publishes it to GHCR on pushes to main; on PRs it only builds, and only when the
Dockerfile or `requirements-gpu.txt` change. Keep CI green.

## Design rules

- **Two dependency worlds.** `pyproject.toml` holds only what the API/scheduler need, so tests
  run anywhere without a GPU. The ML stack (torch from the base image, transformers, sam2,
  opencv) is in `requirements-gpu.txt` and the Dockerfile. Task modules import heavy libraries
  at the top; `tasks.load` skips a task whose imports fail, and `/health` capabilities only list
  tasks that loaded.
- **All GPU work goes through `sched.run(name, fn, wait_s(request))`**, and `fn` loads models
  via `sched.models.get(...)` inside it. That's what serialises jobs, enforces pause/gaming/VRAM
  checks, keeps the event loop free (so `/health` answers mid-job) and lets the reaper unload.
  Never touch CUDA from a request handler directly.
- **Refusals are `Busy`**, which becomes `503` + `Retry-After` +
  `{"detail": <readable sentence>, "busy": <reason>, "retry_after": <s>}`. Callers show `detail`
  to people as-is, so write it for a human.
- **Callers depend on the API.** gifslop's client (`server/gifslop/gpu.py` there) uses
  `/health`, `/track`, `/transcribe`, `/cutout` and the `X-Token` header. Keep request and response
  shapes backward compatible, or bump `API_VERSION` in `__init__.py` and update gifslop with it.
- **Adding a task**: new module in `tasks/` with `build(sched) -> Task` (name = capability,
  model key, rough `vram_gb`), add its name to `ALL_TASKS` in `config.py`, its deps to
  `requirements-gpu.txt`, a row to the README table. Test the routing with a fake if you can.
- **The container can't see Windows processes** (Docker Desktop runs it in a VM, and WDDM hides
  per-process VRAM anyway). Anything about *which* program uses the GPU belongs in the agent;
  the container only measures totals via NVML.
- **The agent must stay tiny and dependency-light**: one file, stdlib + psutil, runnable with
  `uv run --script`. It reports facts (game name, GPU load); the worker decides policy.
- **Safe by default.** Games win: default mode is pause, and a token is required in compose.

## Gotchas

- Windows dev box: use `uv run python`, not bare `python` (the Store alias shadows it).
- Base image Python is 3.11; keep code 3.11-compatible (ruff `target-version` enforces syntax).
- RTX 50-series needs CUDA 12.8 wheels (`cu128`); don't swap the base image for an older CUDA.
- First request after a model unload takes 20 to 40 s (model load); later ones a few seconds.
- An agent heartbeat older than `WORKHORSE_AGENT_TTL` (20 s) is ignored, so a crashed agent
  can't leave the worker stuck in "gaming".

## Session workflow

- **Wrap up cleanly**: always commit, push, and open (or update) a PR when wrapping up a session.
- **UI PR proof**: for changes to `/` or `/activity`, run `uv run --isolated --with playwright python scripts/capture_ui.py`
  to smoke-test the pages and generate fresh screenshots + walkthrough video under the gitignored `artifacts/ui-capture/`
  directory (attach or link them in the PR; never commit `artifacts/`).
- **Keep status clear**: regularly communicate what's in flight (uncommitted changes, unpushed
  commits, running background jobs/containers, open PRs) so the owner knows when it's safe to
  pull the plug and end a session.
