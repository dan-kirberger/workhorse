"""Loaded models, keyed by name. Load on first use; unload all at once to free VRAM."""

from __future__ import annotations

import gc
import logging
import sys
import threading
import time
from collections.abc import Callable

log = logging.getLogger("workhorse")


class Models:
    def __init__(self):
        self._models: dict[str, object] = {}
        self._lock = threading.Lock()
        self.last_used = time.monotonic()

    def get(self, name: str, load: Callable[[], object]) -> object:
        """Call only while holding the scheduler's GPU slot."""
        self.touch()
        m = self._models.get(name)
        if m is None:
            t0 = time.time()
            m = load()
            with self._lock:
                self._models[name] = m
            log.info("loaded %s in %.1fs", name, time.time() - t0)
        return m

    def touch(self) -> None:
        self.last_used = time.monotonic()

    def loaded(self, name: str) -> bool:
        return name in self._models

    def names(self) -> list[str]:
        return sorted(self._models)

    def unload_all(self) -> list[str]:
        """Call only while holding the scheduler's GPU slot."""
        with self._lock:
            gone = sorted(self._models)
            self._models.clear()
        if gone:
            gc.collect()
            torch = sys.modules.get("torch")
            if torch is not None and torch.cuda.is_available():
                torch.cuda.empty_cache()
            log.info("unloaded %s", ", ".join(gone))
        return gone
