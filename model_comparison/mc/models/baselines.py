"""Reference forecasts: any real model has to beat these."""

from __future__ import annotations

import numpy as np

from .base import BaseModel, FitInfo


class ZeroForecast(BaseModel):
    """Always 0. On very sparse series its WAPE is exactly 1.0: a useful sanity line."""

    name = "zero"

    def fit(self, train, valid=None, n_rounds=None):
        return FitInfo(None, "cpu", len(train))

    def predict(self, frame):
        return np.zeros(len(frame))


class SeasonalNaive(BaseModel):
    """Tomorrow's Monday = last Monday."""

    name = "snaive"

    def fit(self, train, valid=None, n_rounds=None):
        return FitInfo(None, "cpu", len(train))

    def predict(self, frame):
        return frame["lag_1w"].fillna(0).to_numpy(dtype="float64")


class DowMean(BaseModel):
    """Average of the same weekday over the last 4 weeks."""

    name = "dow_mean"

    def fit(self, train, valid=None, n_rounds=None):
        return FitInfo(None, "cpu", len(train))

    def predict(self, frame):
        return np.asarray(frame["pair_dow_mean_4w"].fillna(0), dtype="float64")
