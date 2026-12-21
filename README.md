# workhorse

A GPU worker for the house. It runs in Docker on the gaming PC (RTX 5090) and other machines,
mainly the Unraid server, send it ML jobs over HTTP. When someone starts a game it steps aside,
and you can pause it by hand from a browser.

Current tasks, moved over from [gifslop](https://github.com/dan-kirberger/gifslop):

| Capability   | Route              | Model                          | What it does                                 |
|--------------|--------------------|--------------------------------|----------------------------------------------|
| `track`      | `POST /track`      | SAM 2.1 (hiera-large)          | follows an object through a zip of frames    |
| `transcribe` | `POST /transcribe` | Whisper large-v3-turbo         | WAV in, timed lines of speech out            |
| `cutout`     | `POST /cutout`     | BiRefNet                       | image in, PNG with the background removed    |

Models download on first use (about 5 GB, kept in a Docker volume) and unload after 5 idle
minutes, so VRAM is free when nobody is using them.

## How it decides whether to take a job

- **One job at a time.** Others queue behind it.
- **Paused** (button on the status page, or `POST /pause`): new jobs get `503`, loaded models
  are dropped as soon as the running job ends.
- **A game is running** (reported by the desktop agent, below): by default the same as paused.
  Switch to **share** mode (`WORKHORSE_ON_GAMING=share`, or the button on the status page) to
  keep working during games as long as there's VRAM to spare.
- **Not enough free VRAM** for the model it would load (plus a 2 GB reserve): `503`.

A refusal is `503` with a `Retry-After` header and a readable message:

```json
{"detail": "GPU busy, someone's playing Cyberpunk2077. Try again later", "busy": "gaming", "retry_after": 60}
```

A caller that would rather wait than fail sends `X-Wait: <seconds>`; the job then waits out a
pause or game for up to that long.

`GET /health` (no token needed) says what the worker can do and how busy it is:

```json
{
  "ok": true, "version": "2026.12.19-1800", "api": 1,
  "capabilities": ["cutout", "track", "transcribe"],
  "state": "idle",              // idle | working | paused | gaming | sharing
  "mode": "pause", "game": null,
  "load": {"level": "light", "gpu_util": 23, "vram_free_gb": 27.1, "vram_used_gb": 5.5,
           "vram_total_gb": 31.8, "vram_ours_gb": 0.0, "running": null, "queued": 0, "done": 12},
  "loaded": [], "agent": {"gaming": false, "age_s": 2.1, "fresh": true, ...}
}
```

`load.level` is a first guess (`idle` / `light` / `heavy` by GPU utilisation, or `gaming` /
`working`) to tune once we see real numbers.

## Desktop setup

1. **Docker Desktop** with the WSL 2 backend and "Start Docker Desktop when you sign in" on.
   NVIDIA's normal Windows driver is enough; nothing to install inside WSL.
2. Copy `.env.example` to `.env` and set `WORKHORSE_TOKEN` (any long random string;
   the callers use the same one).
3. `docker compose up -d`. This pulls `ghcr.io/dan-kirberger/workhorse:latest`; use
   `docker compose up -d --build` to build locally instead.
4. Open <http://localhost:8770/> for the status page, or <http://localhost:8770/activity>
   (linked from the status page) for a live queue and recent job history table (`GET /jobs` for JSON).
5. **Desktop agent** (detects games): needs [uv](https://docs.astral.sh/uv/).
   `powershell -ExecutionPolicy Bypass -File agent\install.ps1` registers it to start at logon
   with no window. Try it first with `uv run agent/workhorse_agent.py --once --dry-run`.
   A game is any process running from a Steam, Epic, GOG, Xbox, Riot, EA or Ubisoft
   library folder. Add others with `WORKHORSE_AGENT_GAMES=blender,obs64` and exclude false
   positives with `WORKHORSE_AGENT_IGNORE=...` in `.env`.

The container itself can't see Windows processes (Docker Desktop runs it in a VM), which is why
game detection is a separate little program on the host. Without the agent everything still
works; it just won't notice games, and `/health` says so.

### Networking

#### Tailscale sidecar (recommended for remote / phone access)

`compose.yaml` includes an optional `tailscale` sidecar that registers workhorse as its own
tailnet device (`https://workhorse.<your-tailnet>.ts.net`) with automatic HTTPS and no port number,
so you can manage its ACLs/tags separately from the gaming PC and bypass Windows Firewall rules:

1. In the Tailscale admin console, make sure **MagicDNS** and **HTTPS Certificates** are enabled
   (DNS settings).
2. In `.env`, uncomment `COMPOSE_PROFILES=tailscale` (and optionally set `TS_HOSTNAME` or an
   auth key `TS_AUTHKEY=tskey-auth-...` for unattended/tagged login).
3. Run `docker compose up -d`. If you didn't set `TS_AUTHKEY`, run `docker logs workhorse-tailscale`
   and open the `https://login.tailscale.com/a/...` URL to register the device (and disable key
   expiry in Tailscale admin if you don't want to re-auth later). State persists in the
   `workhorse-ts-state` volume across restarts.

The desktop agent (`localhost:8770`) and LAN callers keep working alongside it.

#### LAN / host port

By default the port is published on every interface and the token keeps strangers out. To keep
it on the tailnet only without the sidecar, set `WORKHORSE_BIND` in `.env` to the PC's Tailscale IP
(`100.x.y.z`), or `127.0.0.1` if only the desktop agent and Tailscale sidecar should reach it.
Docker Desktop needs a non-loopback address to exist when the container starts, so if Tailscale is
slow to come up after boot, leave it at `0.0.0.0` and firewall the port instead.

Windows Firewall only lets Docker Desktop's port through on networks whose profile its
"Docker Desktop Backend" rule allows (by default, Public). Check with
`Get-NetConnectionProfile` if a caller can't connect: on the owner's PC, Ethernet is Public (works)
and Tailscale is Private (blocked), so callers use the LAN address. Give the PC a DHCP reservation
so that address doesn't change.

### Callers

Send the token as `X-Token: <token>` (or `Authorization: Bearer <token>`). In gifslop:
`GIFSLOP_GPU_URL=http://<desktop>:8770`, `GIFSLOP_GPU_TOKEN=<token>`.

## Configuration

All optional except the token. See `.env.example`.

| Variable                 | Default    | Meaning                                                  |
|--------------------------|------------|----------------------------------------------------------|
| `WORKHORSE_TOKEN`        |            | shared secret for tasks and controls                     |
| `WORKHORSE_ON_GAMING`    | `pause`    | `pause` or `share` while a game runs                     |
| `WORKHORSE_IDLE`         | `300`      | seconds idle before models unload                        |
| `WORKHORSE_RESERVE_GB`   | `2`        | VRAM always left free when starting a job                |
| `WORKHORSE_TASKS`        | all        | comma-separated capabilities to enable                   |
| `WORKHORSE_AGENT_TTL`    | `20`       | seconds after which a silent agent is ignored            |
| `WORKHORSE_MAX_WAIT`     | `3600`     | cap on a caller's `X-Wait`                               |
| `WORKHORSE_HISTORY`      | `200`      | recent finished/refused jobs kept in memory (`/activity`)|
| `WORKHORSE_BIND`         | `0.0.0.0`  | host address the port is published on (compose)          |
| `WORKHORSE_*_MODEL`      |            | override `SAM`, `WHISPER` or `CUTOUT` model ids          |
| `COMPOSE_PROFILES`       |            | set to `tailscale` to enable the Tailscale sidecar       |
| `TS_AUTHKEY`             |            | optional Tailscale auth key (omit for browser login)     |
| `TS_HOSTNAME`            | `workhorse`| Tailscale device name for the sidecar                    |

## Development

See [AGENTS.md](AGENTS.md).

### Secret scanning (gitleaks)

This repo uses a tracked Git pre-commit hook (`.githooks/pre-commit`) to block accidental secret commits on Windows, macOS, and Linux, plus a CI check (`.github/workflows/gitleaks.yml`).

- Install `gitleaks`: `winget install Gitleaks.Gitleaks` (Windows), `brew install gitleaks` (macOS), or from [gitleaks releases](https://github.com/gitleaks/gitleaks/releases) (Linux).
- Enable hooks once per clone: `git config core.hooksPath .githooks`.
- Emergency bypass: `SKIP_GITLEAKS=1 git commit ...`.
