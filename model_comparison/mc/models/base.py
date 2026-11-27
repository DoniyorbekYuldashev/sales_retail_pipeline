from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..resources import gpu_available


@dataclass
class FeatureSpec:
    cat_cols: list[str]
    num_cols: list[str]

    @property
    def columns(self) -> list[str]:
        return self.cat_cols + self.num_cols


@dataclass
class FitInfo:
    best_iteration: int | None   # trees (boosting) or epochs (mlp); None for baselines
    device_used: str
    n_train_rows: int


class BaseModel:
    """fit(train, valid) tunes with early stopping on valid; fit(train, n_rounds=k) refits a fixed size."""

    name = "base"

    def __init__(self, spec: FeatureSpec, params: dict, settings: dict, device: str, seed: int, quick: bool = False):
        self.spec = spec
        self.params = dict(params or {})
        self.settings = settings or {}
        self.seed = seed
        self.quick = quick
        self.base = dict(self.settings.get("base", {}))
        self.max_rounds = int(self.settings.get("quick_rounds" if quick else "max_rounds", 100 if quick else 1000))
        self.early_stopping = int(self.settings.get("early_stopping_rounds", 100))
        if quick:
            self.early_stopping = min(self.early_stopping, 20)
        self.want_gpu = device == "gpu" and bool(self.settings.get("use_gpu", True))
        self.gpu_ok = self.want_gpu and gpu_available()

    def device_label(self) -> str:
        if not self.want_gpu:
            return "cpu"
        return "gpu" if self.gpu_ok else "cpu (no GPU found)"

    def fit(self, train: pd.DataFrame, valid: pd.DataFrame | None = None, n_rounds: int | None = None) -> FitInfo:
        raise NotImplementedError

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        raise NotImplementedError
