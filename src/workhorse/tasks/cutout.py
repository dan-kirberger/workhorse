"""cutout: remove an image's background with BiRefNet.

POST /cutout   body: any image  -> PNG of the subject with a transparent background, trimmed to it"""

from __future__ import annotations

import io
import os

import numpy as np
import torch
from fastapi import APIRouter, HTTPException, Request, Response
from PIL import Image, ImageOps

from ..scheduler import Scheduler, Task
from . import wait_s

CUTOUT_MODEL = os.environ.get("WORKHORSE_CUTOUT_MODEL", "ZhengPeng7/BiRefNet")


def build(sched: Scheduler) -> Task:
    router = APIRouter()

    @router.post("/cutout")
    async def cutout(request: Request):
        body = await request.body()
        try:
            img = Image.open(io.BytesIO(body))
            img.load()
        except Exception:
            raise HTTPException(400, "not an image") from None
        img = ImageOps.exif_transpose(img).convert("RGB")  # phone photos: match what the browser shows
        if max(img.size) > 2048:
            img.thumbnail((2048, 2048))
        x = np.asarray(img.resize((1024, 1024), Image.BILINEAR), np.float32) / 255.0
        x = (x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]

        def run():
            model = sched.models.get("birefnet", _cutout)
            t = torch.from_numpy(x.transpose(2, 0, 1)).unsqueeze(0).to("cuda", torch.float16)
            with torch.inference_mode():
                return model(t)[-1].sigmoid()[0, 0].float().cpu().numpy()

        pred = await sched.run("cutout", run, wait_s(request), info=f"{img.width}x{img.height}")
        alpha = Image.fromarray((pred * 255).clip(0, 255).astype(np.uint8)).resize(img.size, Image.BILINEAR)
        out = img.convert("RGBA")
        out.putalpha(alpha)
        box = alpha.point(lambda a: 255 if a > 16 else 0).getbbox()
        if box:  # trim to the subject, with a little room for an outline
            pad = round(0.03 * max(img.size))
            out = out.crop((max(0, box[0] - pad), max(0, box[1] - pad),
                            min(img.width, box[2] + pad), min(img.height, box[3] + pad)))
        buf = io.BytesIO()
        out.save(buf, "PNG")
        return Response(buf.getvalue(), media_type="image/png")

    return Task(name="cutout", model="birefnet", vram_gb=3, router=router)


def _cutout():
    from transformers import AutoModelForImageSegmentation

    m = AutoModelForImageSegmentation.from_pretrained(CUTOUT_MODEL, trust_remote_code=True)
    return m.to("cuda").eval().half()
