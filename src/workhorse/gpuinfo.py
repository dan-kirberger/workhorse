"""What the GPU is doing right now, via NVML.

Inside Docker Desktop (WSL2) NVML sees whole-GPU memory and utilisation but not which Windows
processes use it, so naming a game needs the desktop agent; this only measures load."""

from __future__ import annotations

import sys
import threading
import time


class GpuInfo:
    def __init__(self, index: int = 0):
        self.index = index
        self._lock = threading.Lock()
        self._cache: tuple[float, dict | None] = (0.0, None)
        self._nvml = None
        self._handle = None
        try:
            import pynvml

            pynvml.nvmlInit()
            self._handle = pynvml.nvmlDeviceGetHandleByIndex(index)
            self._nvml = pynvml
        except Exception:  # no driver / no GPU (CI, laptops): report nothing
            self._nvml = None

    def snapshot(self) -> dict | None:
        """Cached for a second; None when there is no usable GPU."""
        with self._lock:
            at, value = self._cache
            if time.monotonic() - at < 1.0:
                return value
            value = self._read()
            self._cache = (time.monotonic(), value)
            return value

    def free_gb(self) -> float | None:
        s = self.snapshot()
        return s["vram_free_gb"] if s else None

    def _read(self) -> dict | None:
        if self._nvml is None:
            return None
        n = self._nvml
        try:
            mem = n.nvmlDeviceGetMemoryInfo(self._handle)
            try:
                util = n.nvmlDeviceGetUtilizationRates(self._handle).gpu
            except n.NVMLError:
                util = None
            name = n.nvmlDeviceGetName(self._handle)
        except Exception:
            return None
        return {
            "name": name.decode() if isinstance(name, bytes) else name,
            "vram_total_gb": round(mem.total / 2**30, 1),
            "vram_used_gb": round(mem.used / 2**30, 1),
            "vram_free_gb": round(mem.free / 2**30, 1),
            "util": util,
            "ours_gb": _ours_gb(),
        }


def _ours_gb() -> float:
    """VRAM held by this process's PyTorch allocator (0 if torch isn't loaded)."""
    torch = sys.modules.get("torch")
    if torch is None or not torch.cuda.is_available():
        return 0.0
    return round(torch.cuda.memory_reserved() / 2**30, 1)
