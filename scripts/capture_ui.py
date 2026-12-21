"""Playwright UI smoke check and media capture script for workhorse.

Boots the GPU-free synthetic demo server (scripts/demo_server.py), checks / and /activity in
headless Chromium for zero console/page/network errors and expected content, verifies live queue
updates and filter controls, and writes crisp screenshots plus a short walkthrough video into a
gitignored output directory (default: artifacts/ui-capture).

Playwright is kept out of core dependencies; invoke via uv:
    uv run --isolated --with playwright playwright install chromium   # once per machine
    uv run --isolated --with playwright python scripts/capture_ui.py
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Allow running from any working directory without installing scripts/ as a package.
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from demo_server import DEMO_GPU_NAME, DemoServer  # noqa: E402

DEFAULT_OUT = Path("artifacts") / "ui-capture"
VIEWPORT = {"width": 1280, "height": 800}


@dataclass
class ErrorCollector:
    """Collects console errors, uncaught page errors, failed requests, and HTTP >= 400 responses."""

    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    request_failures: list[str] = field(default_factory=list)
    http_errors: list[str] = field(default_factory=list)

    def attach(self, page: Any) -> None:
        def on_console(msg: Any) -> None:
            if msg.type == "error":
                self.console_errors.append(msg.text)

        def on_pageerror(exc: Any) -> None:
            self.page_errors.append(str(exc))

        def on_requestfailed(req: Any) -> None:
            raw_failure = req.failure
            failure = raw_failure.get("errorText", "") if isinstance(raw_failure, dict) else str(raw_failure or "")
            # Polling fetches aborted during page navigation are expected browser behavior.
            if "ERR_ABORTED" in failure or req.url.endswith("/favicon.ico"):
                return
            self.request_failures.append(f"{req.method} {req.url}: {failure}")

        def on_response(resp: Any) -> None:
            if resp.status >= 400 and not resp.url.endswith("/favicon.ico"):
                self.http_errors.append(f"{resp.status} {resp.url}")

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("requestfailed", on_requestfailed)
        page.on("response", on_response)

    def all_errors(self) -> list[str]:
        out: list[str] = []
        out.extend(f"console.error: {e}" for e in self.console_errors)
        out.extend(f"pageerror: {e}" for e in self.page_errors)
        out.extend(f"requestfailed: {e}" for e in self.request_failures)
        out.extend(f"http: {e}" for e in self.http_errors)
        return out

    def assert_clean(self, label: str) -> None:
        errors = self.all_errors()
        if errors:
            joined = "\n  - ".join(errors)
            raise AssertionError(f"{label} encountered browser errors:\n  - {joined}")


def wait_for_live_traffic(base_url: str, timeout: float = 6.0) -> dict[str, Any]:
    """Wait until the demo server has both a running job and at least one queued job."""
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        with urllib.request.urlopen(f"{base_url}/jobs", timeout=2.0) as resp:
            last = json.loads(resp.read().decode("utf-8"))
        if last.get("running") and last.get("queued"):
            return last
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for synthetic live traffic; last /jobs snapshot: {last}")


def _stub_favicon(context: Any) -> None:
    context.route("**/favicon.ico", lambda route: route.fulfill(status=204, body=""))


def assert_status_page(page: Any) -> None:
    """Verify expected content rendered on /."""
    page.wait_for_function(
        """() => {
            const st = document.getElementById('state')?.textContent?.trim();
            const vram = document.getElementById('vram')?.textContent || '';
            const foot = document.getElementById('foot')?.textContent || '';
            return st && st !== '…' && st !== 'Unreachable' && vram.includes('GB') && foot.includes('track');
        }""",
        timeout=8000,
    )
    heading = page.locator("h1").inner_text().strip()
    assert "workhorse" in heading, f"Unexpected status heading: {heading!r}"
    state_text = page.locator("#state").inner_text().strip()
    assert state_text in {"Idle", "Working", "Paused", "Stepped aside for a game", "Sharing with a game"}, (
        f"Unexpected state label: {state_text!r}"
    )
    util_text = page.locator("#util").inner_text().strip()
    assert "%" in util_text, f"Expected GPU util percentage, got: {util_text!r}"
    vram_text = page.locator("#vram").inner_text().strip()
    assert "GB" in vram_text, f"Expected VRAM usage in GB, got: {vram_text!r}"
    queue_text = page.locator("#queue").inner_text().strip()
    assert "waiting" in queue_text and "done" in queue_text, f"Unexpected queue summary: {queue_text!r}"
    foot_text = page.locator("#foot").inner_text().strip()
    assert DEMO_GPU_NAME in foot_text, f"Expected demo GPU name in footer, got: {foot_text!r}"
    for cap in ("cutout", "track", "transcribe"):
        assert cap in foot_text, f"Expected capability {cap!r} in footer, got: {foot_text!r}"
    assert page.locator('a.nav[href="activity"]').is_visible(), "Expected Activity link to be visible"


def assert_activity_page(page: Any) -> None:
    """Verify expected sections, pipeline cards, summary counts, and history table on /activity."""
    page.wait_for_selector("#runningBox .job-card.running", timeout=8000)
    page.wait_for_selector("#queuedList .job-card", timeout=8000)
    page.wait_for_selector("#recentList .job-card", timeout=8000)
    page.wait_for_function(
        """() => {
            const rows = document.querySelectorAll('#tbody tr');
            return rows.length >= 5 && !rows[0].querySelector('.empty-row');
        }""",
        timeout=8000,
    )
    heading = page.locator("h1").inner_text().strip()
    assert "workhorse" in heading and "Activity" in heading, f"Unexpected activity heading: {heading!r}"

    done_count = int(page.locator("#sDone").inner_text().strip())
    refused_count = int(page.locator("#sRefused").inner_text().strip())
    error_count = int(page.locator("#sError").inner_text().strip())
    assert done_count > 0, f"Expected seeded done jobs > 0, got {done_count}"
    assert refused_count > 0, f"Expected seeded refused jobs > 0, got {refused_count}"
    assert error_count > 0, f"Expected seeded error jobs > 0, got {error_count}"
    assert page.locator("#sAvg").inner_text().strip() != "–", "Expected non-empty average run duration"


def run_activity_interactions(page: Any, *, pace: bool) -> None:
    """Verify live polling updates and status/task/search filter controls on /activity."""
    pause = (lambda ms: page.wait_for_timeout(ms)) if pace else (lambda _ms: None)

    initial_done = int(page.locator("#sDone").inner_text().strip())
    pause(1200)
    # Confirm live 2s polling reflects newly completed jobs from the synthetic queue.
    page.wait_for_function(
        "(start) => parseInt(document.getElementById('sDone')?.textContent || '0', 10) > start",
        arg=initial_done,
        timeout=9000,
    )
    pause(1200)

    # Status filter: Refused
    page.click('#statusSeg button[data-status="refused"]')
    page.wait_for_function(
        """() => {
            const rows = Array.from(document.querySelectorAll('#tbody tr'));
            return rows.length > 0 && rows.every((r) => r.querySelector('.st-refused'));
        }""",
        timeout=5000,
    )
    assert page.locator("#shownNote").inner_text().startswith("Showing "), "Expected filtered shownNote for refused"
    pause(1100)

    # Status filter: Error
    page.click('#statusSeg button[data-status="error"]')
    page.wait_for_function(
        """() => {
            const rows = Array.from(document.querySelectorAll('#tbody tr'));
            return rows.length > 0 && rows.every((r) => r.querySelector('.st-error'));
        }""",
        timeout=5000,
    )
    pause(1100)

    # Status filter: Done
    page.click('#statusSeg button[data-status="done"]')
    page.wait_for_function(
        """() => {
            const rows = Array.from(document.querySelectorAll('#tbody tr'));
            return rows.length > 0 && rows.every((r) => r.querySelector('.st-done'));
        }""",
        timeout=5000,
    )
    pause(900)

    # Reset status filter to All
    page.click('#statusSeg button[data-status="all"]')
    page.wait_for_function(
        "() => (document.getElementById('shownNote')?.textContent || '').endsWith('recorded')",
        timeout=5000,
    )
    pause(600)

    # Task dropdown filter: track
    page.select_option("#taskFilter", "track")
    page.wait_for_function(
        """() => {
            const pills = Array.from(document.querySelectorAll('#tbody tr .task-pill'));
            return pills.length > 0 && pills.every((el) => el.textContent.trim() === 'track');
        }""",
        timeout=5000,
    )
    pause(1100)

    # Reset task dropdown
    page.select_option("#taskFilter", "")
    pause(500)

    # Free-text search filter
    page.fill("#search", "frames")
    page.wait_for_function(
        """() => {
            const rows = Array.from(document.querySelectorAll('#tbody tr'));
            return rows.length > 0 && rows.every((r) => r.textContent.toLowerCase().includes('frames'));
        }""",
        timeout=5000,
    )
    pause(1100)

    # Clear search filter
    page.fill("#search", "")
    page.wait_for_function(
        "() => (document.getElementById('shownNote')?.textContent || '').endsWith('recorded')",
        timeout=5000,
    )
    pause(1000)


def _transcode_mp4(webm_path: Path, mp4_path: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(webm_path),
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-crf",
        "23",
        str(mp4_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    return res.returncode == 0 and mp4_path.exists() and mp4_path.stat().st_size > 0


def capture_ui(
    out_dir: Path,
    *,
    video: bool = True,
    video_theme: str = "dark",
    mp4: bool = True,
    headed: bool = False,
) -> list[Path]:
    """Boot the demo server, run UI smoke assertions, and capture screenshots + walkthrough video."""
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed in this environment.\n"
            "Run with: uv run --isolated --with playwright python scripts/capture_ui.py"
        ) from exc

    out_dir.mkdir(parents=True, exist_ok=True)
    produced: list[Path] = []

    with DemoServer(host="127.0.0.1", port=0, seed=True, traffic=True) as srv:
        wait_for_live_traffic(srv.base_url)

        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=not headed)
            except PlaywrightError as exc:
                if "Executable doesn't exist" in str(exc):
                    raise RuntimeError(
                        "Playwright Chromium browser is not installed yet.\n"
                        "Install once with: uv run --isolated --with playwright playwright install chromium"
                    ) from exc
                raise

            try:
                # 1. Crisp 2x screenshots for both light and dark color schemes.
                for scheme in ("light", "dark"):
                    context = browser.new_context(
                        viewport=VIEWPORT,
                        device_scale_factor=2,
                        color_scheme=scheme,
                    )
                    _stub_favicon(context)
                    page = context.new_page()
                    errors = ErrorCollector()
                    errors.attach(page)

                    page.goto(f"{srv.base_url}/", wait_until="networkidle")
                    assert_status_page(page)
                    page.wait_for_timeout(300)
                    status_png = out_dir / f"status-{scheme}.png"
                    page.screenshot(path=str(status_png), full_page=True)
                    produced.append(status_png)

                    page.goto(f"{srv.base_url}/activity", wait_until="networkidle")
                    assert_activity_page(page)
                    page.wait_for_timeout(300)
                    activity_png = out_dir / f"activity-{scheme}.png"
                    page.screenshot(path=str(activity_png), full_page=True)
                    produced.append(activity_png)

                    errors.assert_clean(f"screenshots ({scheme})")
                    context.close()

                # 2. Walkthrough video + interactive smoke verification (/ -> /activity, live queue, filters).
                tmp_video_dir: Path | None = None
                context_kwargs: dict[str, Any] = {
                    "viewport": VIEWPORT,
                    "color_scheme": video_theme,
                }
                if video:
                    tmp_video_dir = Path(tempfile.mkdtemp(prefix="workhorse-video-"))
                    context_kwargs["record_video_dir"] = str(tmp_video_dir)
                    context_kwargs["record_video_size"] = VIEWPORT

                context = browser.new_context(**context_kwargs)
                _stub_favicon(context)
                page = context.new_page()
                errors = ErrorCollector()
                errors.attach(page)

                page.goto(f"{srv.base_url}/", wait_until="networkidle")
                assert_status_page(page)
                if video:
                    page.wait_for_timeout(1500)

                page.click('a.nav[href="activity"]')
                page.wait_for_url(f"{srv.base_url}/activity", timeout=8000)
                assert_activity_page(page)
                run_activity_interactions(page, pace=video)
                errors.assert_clean("walkthrough")

                recorded_video = page.video
                page.close()
                context.close()

                if video and recorded_video is not None:
                    raw_webm = Path(recorded_video.path())
                    target_webm = out_dir / "walkthrough.webm"
                    shutil.move(str(raw_webm), str(target_webm))
                    produced.append(target_webm)
                    if mp4:
                        target_mp4 = out_dir / "walkthrough.mp4"
                        if _transcode_mp4(target_webm, target_mp4):
                            produced.append(target_mp4)
                if tmp_video_dir is not None:
                    shutil.rmtree(tmp_video_dir, ignore_errors=True)
            finally:
                browser.close()

    return produced


def main() -> int:
    parser = argparse.ArgumentParser(description="Run workhorse Playwright UI smoke checks and capture media.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"Output directory (default: {DEFAULT_OUT})")
    parser.add_argument("--no-video", action="store_true", help="Skip video recording (still runs all smoke checks)")
    parser.add_argument("--no-mp4", action="store_true", help="Skip optional ffmpeg transcoding to walkthrough.mp4")
    parser.add_argument(
        "--video-theme",
        choices=("dark", "light"),
        default="dark",
        help="Color scheme for walkthrough video (default: dark)",
    )
    parser.add_argument("--headed", action="store_true", help="Run Chromium visibly instead of headless")
    args = parser.parse_args()

    try:
        files = capture_ui(
            args.out,
            video=not args.no_video,
            video_theme=args.video_theme,
            mp4=not args.no_mp4,
            headed=args.headed,
        )
    except Exception as exc:
        print(f"UI capture failed: {exc}", file=sys.stderr)
        return 1

    print("UI smoke checks passed. Generated media:")
    for path in files:
        size_kb = path.stat().st_size / 1024
        print(f"  - {path.resolve()} ({size_kb:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
