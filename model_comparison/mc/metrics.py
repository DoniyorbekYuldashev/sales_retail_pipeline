"""Metrics, computed the same way as the T1 evaluation: zero-sale days included.

WAPE is minimised by the median. When most store x product days are 0 (as here), the median
is 0, so WAPE rewards forecasting nothing. That is why we also report WAPE after aggregating
to store x category x day and store x week, plus RMSE, which rewards getting the mean right.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _wape(y, p) -> float:
    return float(np.abs(y - p).sum() / y.sum())


def score(frame: pd.DataFrame, yhat, cat_col: str = "category") -> dict:
    y = frame["y"].to_numpy(dtype="float64")
    p = np.clip(np.asarray(yhat, dtype="float64"), 0, None)
    total = y.sum()
    res = {
        "wape": _wape(y, p),                                # sum|y - yhat| / sum y
        "bias": float((p.sum() - total) / total),           # (sum yhat - sum y) / sum y
        "mae": float(np.abs(y - p).mean()),
        "rmse": float(np.sqrt(np.mean((y - p) ** 2))),
        "y_sum": float(total),
        "yhat_sum": float(p.sum()),
    }
    col = cat_col if cat_col in frame.columns else "item_id"
    df = pd.DataFrame({
        "s": frame["store_id"].astype(str).to_numpy(),
        "c": frame[col].astype(str).to_numpy(),
        "d": frame["day"].to_numpy(),
        "y": y, "p": p,
    })
    scd = df.groupby(["s", "c", "d"])[["y", "p"]].sum()
    res["wape_store_cat_day"] = _wape(scd["y"].to_numpy(), scd["p"].to_numpy())
    sw = df.groupby("s")[["y", "p"]].sum()   # one forecast week per origin
    res["wape_store_week"] = _wape(sw["y"].to_numpy(), sw["p"].to_numpy())
    cat = df.assign(e=np.abs(y - p)).groupby("c")[["e", "y"]].sum()
    res["by_category"] = (cat["e"] / cat["y"].replace(0, np.nan)).to_dict()
    return res
