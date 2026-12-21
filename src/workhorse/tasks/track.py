"""track: follow an object through a run of frames with SAM 2.1.

POST /track?ref=&box=x0,y0,x1,y1|point=x,y&fps=&smooth=   body: zip of 00000.jpg, 00001.jpg, ...
-> per frame: centre (x, y), size (s, fraction of frame height), rotation (r, degrees clockwise),
   bbox (b) and whether the object is visible (ok). Coordinates are fractions of the frame."""

from __future__ import annotations

import io
import math
import os
import tempfile
import time
import zipfile
from pathlib import Path

import cv2
import numpy as np
import torch
from fastapi import APIRouter, HTTPException, Request

from ..scheduler import Scheduler, Task
from . import wait_s

SAM_MODEL = os.environ.get("WORKHORSE_SAM_MODEL", "facebook/sam2.1-hiera-large")
MAX_FRAMES = 900


def build(sched: Scheduler) -> Task:
    router = APIRouter()

    @router.post("/track")
    async def track(request: Request, ref: int = 0, box: str = "", point: str = "", fps: float = 15,
                    smooth: bool = True):
        body = await request.body()
        with tempfile.TemporaryDirectory(prefix="track-") as tmp:
            try:
                with zipfile.ZipFile(io.BytesIO(body)) as z:
                    names = sorted(n for n in z.namelist() if n.lower().endswith((".jpg", ".jpeg")))
                    if not names or len(names) > MAX_FRAMES:
                        raise HTTPException(400, f"need 1..{MAX_FRAMES} jpg frames, got {len(names)}")
                    for i, n in enumerate(names):
                        (Path(tmp) / f"{i:05d}.jpg").write_bytes(z.read(n))
            except zipfile.BadZipFile:
                raise HTTPException(400, "body must be a zip of jpg frames") from None
            if not 0 <= ref < len(names):
                raise HTTPException(400, "ref frame out of range")
            if not box and not point:
                raise HTTPException(400, "give box=x0,y0,x1,y1 or point=x,y (fractions of the frame)")
            pred = lambda: sched.models.get("sam2", _sam)  # noqa: E731
            return await sched.run(
                "track",
                lambda: _track(pred(), Path(tmp), len(names), ref, box, point, fps, smooth),
                wait_s(request),
                info=f"{len(names)} frames",
            )

    return Task(name="track", model="sam2", vram_gb=6, router=router)


def _sam():
    from sam2.sam2_video_predictor import SAM2VideoPredictor

    return SAM2VideoPredictor.from_pretrained(SAM_MODEL, device="cuda")


def _largest_blob(mask: np.ndarray) -> np.ndarray:
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    if n <= 2:
        return mask
    keep = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    return labels == keep


_KERNEL = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))


def _spin(a: np.ndarray, b: np.ndarray, mask: np.ndarray) -> float | None:
    """Rotation (degrees, clockwise on screen) of the masked region from frame a to frame b."""
    m = cv2.dilate(mask.astype(np.uint8) * 255, _KERNEL)  # outlines carry most corners in cartoons
    pts = cv2.goodFeaturesToTrack(a, maxCorners=300, qualityLevel=0.01, minDistance=4, mask=m)
    if pts is None or len(pts) < 8:
        return None
    lk = dict(winSize=(21, 21), maxLevel=3, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))
    nxt, st, _ = cv2.calcOpticalFlowPyrLK(a, b, pts, None, **lk)
    back, st2, _ = cv2.calcOpticalFlowPyrLK(b, a, nxt, None, **lk)
    good = (st[:, 0] == 1) & (st2[:, 0] == 1) & (np.linalg.norm((back - pts)[:, 0], axis=1) < 1.0)
    if good.sum() < 8:
        return None
    M, inliers = cv2.estimateAffinePartial2D(pts[good], nxt[good], method=cv2.RANSAC, ransacReprojThreshold=2.0)
    if M is None or inliers is None or inliers.sum() < 6:
        return None
    ang = math.degrees(math.atan2(M[1, 0], M[0, 0]))
    return ang if abs(ang) < 12 else None  # bigger jumps between neighbours are noise, not a head tilt


def _smooth(v: np.ndarray, ok: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian smoothing inside each run of tracked frames (never across a gap)."""
    out = v.copy()
    if sigma <= 0:
        return out
    r = max(1, int(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    i = 0
    while i < len(v):
        if not ok[i]:
            i += 1
            continue
        j = i
        while j < len(v) and ok[j]:
            j += 1
        seg = v[i:j]
        if len(seg) > 2:
            out[i:j] = np.convolve(np.pad(seg, r, mode="edge"), k, mode="valid")
        i = j
    return out


def _fill_gaps(ok: np.ndarray, cols: list[np.ndarray], max_gap: int) -> None:
    """Short dropouts (the object blinked behind something) are interpolated; long ones stay off."""
    n = len(ok)
    i = 0
    while i < n:
        if ok[i]:
            i += 1
            continue
        j = i
        while j < n and not ok[j]:
            j += 1
        a, b = i - 1, j  # neighbours that are tracked (if in range)
        if a >= 0 and b < n and j - i <= max_gap:
            for c in cols:
                c[i:j] = np.interp(np.arange(i, j), [a, b], [c[a], c[b]])
            ok[i:j] = True
        else:  # hold the nearest known value so the sticker doesn't jump when it reappears
            src = a if a >= 0 else (b if b < n else None)
            if src is not None:
                for c in cols:
                    c[i:j] = c[src]
        i = j


def _track(pred, d: Path, n: int, ref: int, box: str, point: str, fps: float, smooth: bool = True) -> dict:
    t0 = time.time()
    first = cv2.imread(str(d / f"{ref:05d}.jpg"))
    H, W = first.shape[:2]
    masks: dict[int, np.ndarray] = {}
    with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
        state = pred.init_state(video_path=str(d), offload_video_to_cpu=n > 300)
        try:
            if box:
                x0, y0, x1, y1 = (float(v) for v in box.split(","))
                pred.add_new_points_or_box(state, frame_idx=ref, obj_id=1,
                                           box=np.array([x0 * W, y0 * H, x1 * W, y1 * H], np.float32))
            else:
                x, y = (float(v) for v in point.split(","))
                pred.add_new_points_or_box(state, frame_idx=ref, obj_id=1,
                                           points=np.array([[x * W, y * H]], np.float32), labels=np.array([1], np.int32))
            for reverse in (False, True):
                if reverse and ref == 0:
                    continue
                for idx, _ids, logits in pred.propagate_in_video(state, start_frame_idx=ref, reverse=reverse):
                    masks[idx] = (logits[0, 0] > 0).cpu().numpy()
        finally:
            pred.reset_state(state)
    t_sam = time.time() - t0

    # Per-frame position + size from the mask.
    cx, cy, size = np.zeros(n), np.zeros(n), np.zeros(n)
    bx0, by0, bx1, by1 = np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n)  # mask bounding box
    ok = np.zeros(n, bool)
    clean: dict[int, np.ndarray] = {}
    for i in range(n):
        m = masks.get(i)
        if m is None or not m.any():
            continue
        m = _largest_blob(m)
        clean[i] = m
        ys, xs = np.nonzero(m)
        cx[i], cy[i], size[i] = xs.mean() / W, ys.mean() / H, math.sqrt(len(xs)) / H
        bx0[i], by0[i], bx1[i], by1[i] = xs.min() / W, ys.min() / H, (xs.max() + 1) / W, (ys.max() + 1) / H
    ref_size = size[ref] if ref in clean else 0
    if ref_size == 0:
        raise HTTPException(422, "couldn't find anything at that spot; try a box around the object")
    for i in clean:
        # a sliver of what we started with means the object is (mostly) gone
        ok[i] = size[i] > 0.35 * ref_size

    # Rotation: track corners inside the mask frame to frame, outward from the reference frame.
    gray: dict[int, np.ndarray] = {}

    def g(i: int) -> np.ndarray:
        if i not in gray:
            gray[i] = cv2.imread(str(d / f"{i:05d}.jpg"), cv2.IMREAD_GRAYSCALE)
        return gray[i]

    rot = np.zeros(n)
    for step in (1, -1):
        i = ref
        while 0 <= i + step < n:
            j = i + step
            dr = _spin(g(i), g(j), clean[i]) if ok[i] and ok[j] else None
            rot[j] = float(np.clip(rot[i] + (dr or 0.0), -60, 60))
            gray.pop(i - step, None)
            i = j

    cols = [cx, cy, size, rot, bx0, by0, bx1, by1]
    _fill_gaps(ok, cols, max_gap=max(2, round(0.3 * fps)))
    if smooth:  # older clients; newer ones smooth themselves
        cx, cy = _smooth(cx, ok, 1.0), _smooth(cy, ok, 1.0)
        size, rot = _smooth(size, ok, 2.0), _smooth(rot, ok, 1.5)

    ys, xs = np.nonzero(clean[ref])
    return {
        "frames": [
            {"x": round(float(cx[i]), 5), "y": round(float(cy[i]), 5), "s": round(float(size[i]), 5),
             "r": round(float(rot[i]), 2), "ok": bool(ok[i]),
             "b": [round(float(bx0[i]), 4), round(float(by0[i]), 4), round(float(bx1[i]), 4), round(float(by1[i]), 4)]}
            for i in range(n)
        ],
        "raw": not smooth,
        "ref": ref,
        "ref_box": [round(xs.min() / W, 4), round(ys.min() / H, 4), round((xs.max() + 1) / W, 4),
                    round((ys.max() + 1) / H, 4)],
        "coverage": round(float(ok.mean()), 3),
        "timing": {"sam": round(t_sam, 2), "total": round(time.time() - t0, 2)},
    }
