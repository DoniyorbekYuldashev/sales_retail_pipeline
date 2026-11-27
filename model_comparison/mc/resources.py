"""Wall time, peak RAM and peak GPU memory of a block of code (sampled in a background thread)."""

from __future__ import annotations

import os
import threading
import time

import psutil

_GPU_INDEX = int(os.environ.get("MC_NVML_INDEX", "0"))


def _nvml_handle():
    try:
        import pynvml

        pynvml.nvmlInit()
        if pynvml.nvmlDeviceGetCount() == 0:
            return None
        return pynvml.nvmlDeviceGetHandleByIndex(_GPU_INDEX)
    except Exception:
        return None


def gpu_available() -> bool:
    return _nvml_handle() is not None


def gpu_name() -> str | None:
    h = _nvml_handle()
    if h is None:
        return None
    import pynvml

    name = pynvml.nvmlDeviceGetName(h)
    return name.decode() if isinstance(name, bytes) else name


def _gpu_used_mb(handle) -> float:
    import pynvml

    return pynvml.nvmlDeviceGetMemoryInfo(handle).used / 1_048_576


class ResourceMonitor:
    """GPU memory is device-wide (all processes); the delta from the start is what this block added.
    Note: CatBoost on GPU pre-allocates most of the GPU memory, so its number shows the reservation."""

    def __init__(self, interval: float = 0.05):
        self.interval = interval
        self.proc = psutil.Process()
        self.gpu = _nvml_handle()
        self.seconds = 0.0
        self.peak_rss_mb = 0.0
        self.delta_rss_mb = 0.0
        self.peak_gpu_delta_mb = None

    def _sample(self) -> None:
        rss = self.proc.memory_info().rss / 1_048_576
        self._peak_rss = max(self._peak_rss, rss)
        if self.gpu is not None:
            self._peak_gpu = max(self._peak_gpu, _gpu_used_mb(self.gpu))

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self._sample()

    def __enter__(self) -> "ResourceMonitor":
        self._start_rss = self.proc.memory_info().rss / 1_048_576
        self._peak_rss = self._start_rss
        self._start_gpu = _gpu_used_mb(self.gpu) if self.gpu is not None else 0.0
        self._peak_gpu = self._start_gpu
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._t0 = time.perf_counter()
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.seconds = time.perf_counter() - self._t0
        self._stop.set()
        self._thread.join()
        self._sample()
        self.peak_rss_mb = self._peak_rss
        self.delta_rss_mb = self._peak_rss - self._start_rss
        if self.gpu is not None:
            self.peak_gpu_delta_mb = self._peak_gpu - self._start_gpu
