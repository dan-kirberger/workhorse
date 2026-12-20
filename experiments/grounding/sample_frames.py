# /// script
# requires-python = ">=3.11"
# dependencies = ["opencv-python-headless>=4.10"]
# ///
"""Pull test frames out of episodes for the grounding check (CPU only, runs on Windows).

    uv run --script experiments/grounding/sample_frames.py "V:/TV/The Simpsons" experiments/grounding/out

Writes out/frames/*.jpg (1280 px wide) and out/frames.json:
  - `--singles` random frames from random episodes (variety: who's on screen, angles, crowds)
  - `--clips` random 10 s windows sampled at 2 fps (what a gifslop clip looks like: cuts, motion)
Intro and credits are skipped. Same --seed, same frames.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

import cv2

WIDTH = 1280
SKIP_START_S = 90
SKIP_END_S = 60


def episodes(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.suffix.lower() in {".mkv", ".mp4", ".avi", ".m4v"})


def grab(cap: cv2.VideoCapture, t: float):
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, frame = cap.read()
    if not ok:
        return None
    h, w = frame.shape[:2]
    return cv2.resize(frame, (WIDTH, round(h * WIDTH / w)), interpolation=cv2.INTER_AREA)


def duration(cap: cv2.VideoCapture) -> float:
    fps = cap.get(cv2.CAP_PROP_FPS) or 24
    return cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--singles", type=int, default=30)
    ap.add_argument("--clips", type=int, default=3)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()

    rng = random.Random(a.seed)
    eps = episodes(a.root)
    if not eps:
        raise SystemExit(f"no videos under {a.root}")
    (a.out / "frames").mkdir(parents=True, exist_ok=True)
    # (tag, episode, offsets from a random start): singles are one frame, clips 10 s at 2 fps
    plan = [(f"s{i:02d}", rng.choice(eps), [0.0]) for i in range(a.singles)]
    plan += [(f"c{i}", rng.choice(eps), [n * 0.5 for n in range(20)]) for i in range(a.clips)]

    frames = []
    for tag, ep, offsets in plan:
        cap = cv2.VideoCapture(str(ep))
        t0 = rng.uniform(SKIP_START_S, max(SKIP_START_S + 1, duration(cap) - SKIP_END_S - 10))
        for n, dt in enumerate(offsets):
            t = t0 + dt
            img = grab(cap, t)
            if img is None:
                continue
            name = f"{tag}_{n:02d}.jpg" if len(offsets) > 1 else f"{tag}.jpg"
            cv2.imwrite(str(a.out / "frames" / name), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
            frames.append({"file": name, "group": tag, "episode": ep.name, "t": round(t, 2)})
        cap.release()
        print(f"{tag}: {ep.name} @ {t0:.0f}s")
    (a.out / "frames.json").write_text(json.dumps(frames, indent=1))
    print(f"{len(frames)} frames -> {a.out / 'frames'}")


if __name__ == "__main__":
    main()
