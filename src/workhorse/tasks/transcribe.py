"""transcribe: timed lines of speech with Whisper.

POST /transcribe?language=   body: 16-bit mono WAV (16 kHz is what Whisper wants)
-> {"segments": [{"start", "end", "text"}], "duration"}"""

from __future__ import annotations

import io
import os
import wave

import numpy as np
import torch
from fastapi import APIRouter, HTTPException, Request

from ..scheduler import Scheduler, Task
from . import wait_s

WHISPER_MODEL = os.environ.get("WORKHORSE_WHISPER_MODEL", "openai/whisper-large-v3-turbo")


def build(sched: Scheduler) -> Task:
    router = APIRouter()

    @router.post("/transcribe")
    async def transcribe(request: Request, language: str = ""):
        body = await request.body()
        try:
            with wave.open(io.BytesIO(body)) as w:
                if w.getsampwidth() != 2 or w.getnchannels() != 1:
                    raise HTTPException(400, "need 16-bit mono WAV")
                sr = w.getframerate()
                audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
        except (wave.Error, EOFError) as e:
            raise HTTPException(400, f"bad wav: {e}") from None
        dur = len(audio) / sr
        if dur < 0.1:
            return {"segments": [], "duration": dur}

        def run():
            pipe = sched.models.get("whisper", _whisper)
            kw = {"task": "transcribe"}
            if language:
                kw["language"] = language
            return pipe({"raw": audio, "sampling_rate": sr}, return_timestamps=True, chunk_length_s=30, batch_size=8,
                        generate_kwargs=kw)

        out = await sched.run("transcribe", run, wait_s(request), info=f"{dur:.1f}s audio")
        segs = []
        for c in out.get("chunks", []):
            a, b = c["timestamp"]
            text = c["text"].strip()
            if not text:
                continue
            a = max(0.0, float(a or 0))
            b = min(dur, float(b if b is not None else dur))
            if b > a:
                segs.append({"start": round(a, 2), "end": round(b, 2), "text": text})
        return {"segments": segs, "duration": round(dur, 2)}

    return Task(name="transcribe", model="whisper", vram_gb=4, router=router)


def _whisper():
    from transformers import pipeline

    return pipeline("automatic-speech-recognition", model=WHISPER_MODEL, torch_dtype=torch.float16, device="cuda:0")
