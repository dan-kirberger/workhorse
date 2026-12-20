"""Grounding feasibility check: can a local VLM find "Bart's face" in Simpsons frames?

Runs inside the workhorse image (torch + transformers already there), next to the real worker:

    docker run --rm --gpus all -v workhorse_workhorse-models:/models -v D:/t3/workhorse/experiments/grounding:/work \
        --add-host host.docker.internal:host-gateway ghcr.io/dan-kirberger/workhorse:latest \
        python /work/ground.py Qwen/Qwen3-VL-8B-Instruct

It bypasses the scheduler, so it obeys the same rule by hand: it starts only when workhorse says
nobody is gaming and nothing is paused, and if that changes mid-run it frees the GPU and waits.
Results are resumable (out/results/<model>.json) and out/index.html compares every model run so far.
"""

from __future__ import annotations

import argparse
import gc
import html
import json
import re
import time
import urllib.request
from pathlib import Path

OUT = Path(__file__).parent / "out"
HEALTH = "http://host.docker.internal:8770/health"

PROMPTS = {
    "bart": (
        "Find Bart Simpson's face in this frame. Reply with JSON only: a list like "
        '[{"label": "Bart Simpson", "bbox_2d": [x1, y1, x2, y2]}] with a box around his head, '
        "or [] if Bart is not visible."
    ),
    "census": (
        "Name every character visible in this frame from The Simpsons. Reply with JSON only: a list like "
        '[{"label": "<character name>", "bbox_2d": [x1, y1, x2, y2]}] with a box around each character\'s head. '
        'Use "unknown" for anyone you can\'t name, and [] if nobody is visible.'
    ),
}
COLORS = ["#ff3b30", "#34c759", "#0a84ff", "#ffcc00", "#af52de", "#ff9500", "#5ac8fa", "#ff2d55"]


# ---------------------------------------------------------------------------- games win


def gpu_free_for_us() -> str | None:
    """None if we may use the GPU, else why not."""
    try:
        h = json.load(urllib.request.urlopen(HEALTH, timeout=5))
    except Exception as e:  # worker down: be conservative
        return f"workhorse unreachable ({e})"
    if h.get("paused"):
        return "workhorse is paused"
    if h.get("state") == "gaming" or (h.get("agent") or {}).get("gaming"):
        return f"gaming ({h.get('game') or 'a game'})"
    if (h.get("load") or {}).get("running"):
        return f"workhorse is running {h['load']['running']}"
    return None


def wait_for_gpu() -> None:
    said = None
    while why := gpu_free_for_us():
        if why != said:
            print(f"waiting: {why}", flush=True)
            said = why
        time.sleep(15)


# ---------------------------------------------------------------------------- model


class Vlm:
    def __init__(self, model_id: str):
        self.model_id = model_id
        self.model = None

    def load(self) -> None:
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor

        t = time.time()
        self.proc = AutoProcessor.from_pretrained(self.model_id)
        self.model = AutoModelForImageTextToText.from_pretrained(self.model_id, dtype=torch.bfloat16, device_map="cuda")
        self.model.eval()
        print(f"loaded {self.model_id} in {time.time() - t:.0f}s, {torch.cuda.memory_allocated() / 2**30:.1f} GB", flush=True)

    def unload(self) -> None:
        import torch

        self.model = None
        gc.collect()
        torch.cuda.empty_cache()

    def ask(self, image: Path, prompt: str) -> str:
        import torch

        msgs = [{"role": "user", "content": [{"type": "image", "image": str(image)}, {"type": "text", "text": prompt}]}]
        inputs = self.proc.apply_chat_template(
            msgs, tokenize=True, add_generation_prompt=True, return_dict=True, return_tensors="pt", enable_thinking=False
        ).to(self.model.device)
        with torch.inference_mode():
            out = self.model.generate(**inputs, max_new_tokens=400, do_sample=False)
        return self.proc.batch_decode(out[:, inputs["input_ids"].shape[1] :], skip_special_tokens=True)[0]


def parse(text: str) -> list[dict] | None:
    """The model's JSON list of {label, bbox_2d}; None if it didn't produce one."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    a, b = text.find("["), text.rfind("]")
    if a < 0 or b < a:
        return None
    try:
        items = json.loads(text[a : b + 1])
    except json.JSONDecodeError:
        return None
    out = []
    for it in items if isinstance(items, list) else []:
        box = it.get("bbox_2d") if isinstance(it, dict) else None
        if isinstance(box, list) and len(box) == 4 and all(isinstance(v, int | float) for v in box):
            out.append({"label": str(it.get("label", "?")), "box": [float(v) for v in box]})
    return out


# ---------------------------------------------------------------------------- run + report


def slug(model_id: str) -> str:
    return model_id.split("/")[-1]


def run(model_id: str, limit: int | None) -> None:
    frames = json.loads((OUT / "frames.json").read_text())[:limit]
    res_path = OUT / "results" / f"{slug(model_id)}.json"
    res_path.parent.mkdir(exist_ok=True)
    results = json.loads(res_path.read_text()) if res_path.exists() else {}
    todo = [(f, p) for f in frames for p in PROMPTS if p not in results.get(f["file"], {})]
    print(f"{model_id}: {len(todo)} calls to make", flush=True)
    if not todo:
        return

    vlm = Vlm(model_id)
    for n, (f, p) in enumerate(todo):
        if n % 5 == 0 and gpu_free_for_us():
            if vlm.model is not None:
                print("GPU wanted elsewhere: unloading", flush=True)
                vlm.unload()
            wait_for_gpu()
        if vlm.model is None:
            vlm.load()
        t = time.time()
        text = vlm.ask(OUT / "frames" / f["file"], PROMPTS[p])
        dt = time.time() - t
        results.setdefault(f["file"], {})[p] = {"raw": text, "items": parse(text), "s": round(dt, 2)}
        print(f"[{n + 1}/{len(todo)}] {f['file']} {p} {dt:.1f}s  {text.strip()[:120]!r}", flush=True)
        if n % 10 == 9 or n == len(todo) - 1:
            res_path.write_text(json.dumps(results, indent=1))
    vlm.unload()


def svg_boxes(items: list[dict] | None, w: int, h: int, scale: float) -> str:
    if not items:
        return ""
    parts = []
    for i, it in enumerate(items):
        x1, y1, x2, y2 = (v * scale for v in it["box"])
        c = COLORS[i % len(COLORS)]
        x1, x2, y1, y2 = x1 * w, x2 * w, y1 * h, y2 * h
        parts.append(
            f'<rect x="{x1:.0f}" y="{y1:.0f}" width="{x2 - x1:.0f}" height="{y2 - y1:.0f}" '
            f'fill="none" stroke="{c}" stroke-width="5"/>'
            f'<text x="{x1 + 6:.0f}" y="{y1 + 30:.0f}" fill="{c}" font-size="28" font-weight="700" '
            f'stroke="#000" stroke-width="1">{html.escape(it["label"])}</text>'
        )
    return "".join(parts)


def report(coord_scale: float) -> None:
    from PIL import Image

    frames = json.loads((OUT / "frames.json").read_text())
    runs = {p.stem: json.loads(p.read_text()) for p in sorted((OUT / "results").glob("*.json"))}
    rows = []
    for f in frames:
        w, h = Image.open(OUT / "frames" / f["file"]).size
        cells = []
        for res in runs.values():
            for p in PROMPTS:
                r = res.get(f["file"], {}).get(p)
                if not r:
                    cells.append("<td></td>")
                    continue
                boxes = svg_boxes(r["items"], w, h, coord_scale)
                bad = " bad" if r["items"] is None else ""
                cells.append(
                    f'<td><svg viewBox="0 0 {w} {h}"><image href="frames/{f["file"]}" width="{w}" height="{h}"/>{boxes}</svg>'
                    f'<div class="raw{bad}">{html.escape(r["raw"].strip()[:300])} <i>{r["s"]}s</i></div></td>'
                )
        rows.append(f"<tr><th>{f['file']}<br><small>{html.escape(f['episode'])}<br>@{f['t']}s</small></th>{''.join(cells)}</tr>")
    heads = "".join(f"<th>{html.escape(n)}<br>{p}</th>" for n in runs for p in PROMPTS)
    (OUT / "index.html").write_text(
        "<!doctype html><meta charset=utf-8><title>Grounding check</title><style>"
        "body{font:13px system-ui;background:#111;color:#ddd;margin:16px}table{border-collapse:collapse}"
        "th,td{border:1px solid #333;padding:4px;vertical-align:top}th{text-align:left;width:120px}"
        "td{width:420px}svg{width:420px;display:block}.raw{font:11px ui-monospace,monospace;white-space:pre-wrap;"
        "word-break:break-all;color:#aaa}.bad{color:#ff6b6b}</style>"
        f"<table><tr><th></th>{heads}</tr>{''.join(rows)}</table>"
    )
    print(f"report: {OUT / 'index.html'}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", help="HF model ids to run (none: just rebuild the report)")
    ap.add_argument("--limit", type=int, help="only the first N frames")
    ap.add_argument("--coord-scale", type=float, default=1 / 1000, help="model box units -> fraction of the frame")
    a = ap.parse_args()
    for m in a.models:
        wait_for_gpu()
        run(m, a.limit)
    report(a.coord_scale)


if __name__ == "__main__":
    main()
