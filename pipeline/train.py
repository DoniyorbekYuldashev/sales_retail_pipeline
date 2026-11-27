"""Step 6, train + forecast: one global LightGBM model (Tweedie loss) for all store x category series.

Training rows = mart.features up to the origin day T (the last complete business day).
Forecast rows = mart.features for T+1 .. T+7 (the future rows the mart prepared).
The forecast is saved in ml.forecasts with the batch, the pipeline run id and the MLflow run id.

Why Tweedie: the target is a count with many small values; Tweedie (between Poisson and Gamma) models
the mean of such data well and never predicts below zero.
Why deterministic=True with fixed seed and threads: the same data gives the same model and the same
forecast, so re-running a batch leaves ml.forecasts unchanged.

Re-running an OLD interval after newer data was loaded would retrain with hindsight (rows that arrived
later). In that case the forecast made at the time is kept and training is skipped.
"""

from __future__ import annotations

import time
import urllib.request
from datetime import timedelta

import lightgbm as lgb
import numpy as np
import pandas as pd
import psycopg
from psycopg.types.json import Jsonb

from . import meta
from .config import HORIZON_DAYS
from .context import RunContext

CATEGORICAL = ["store_id", "category", "store_type", "city"]
NUMERIC = ["dow", "is_weekend", "day_of_month", "lag_7", "lag_14", "lag_21", "lag_28", "mean_7_lag7",
           "mean_28_lag7", "same_dow_mean_4w", "cancel_share_28_lag7"]
FEATURES = CATEGORICAL + NUMERIC
FEATURE_SQL = f"""
    SELECT business_date, target, {", ".join(FEATURES)}
    FROM mart.features
    WHERE {{where}}
    ORDER BY store_id, category, business_date
"""


def _frame(dw: psycopg.Connection, where: str, params: dict) -> pd.DataFrame:
    cur = dw.execute(FEATURE_SQL.format(where=where), params)
    df = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    for c in NUMERIC:
        df[c] = pd.to_numeric(df[c].astype("float64"), errors="coerce")
    return df


def _encode(train: pd.DataFrame, future: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Pandas 'category' columns with the SAME category list in both frames, so codes match."""
    cats = {c: sorted(set(train[c]) | set(future[c])) for c in CATEGORICAL}
    out = []
    for df in (train, future):
        X = df[FEATURES].copy()
        for c in CATEGORICAL:
            X[c] = pd.Categorical(X[c], categories=cats[c])
        out.append(X)
    return out[0], out[1], cats


def _wape(y: np.ndarray, yhat: np.ndarray) -> float:
    return float(np.abs(yhat - y).sum() / max(y.sum(), 1e-9))


def _mlflow_reachable(uri: str) -> None:
    if not uri.startswith("http"):
        return
    try:
        urllib.request.urlopen(uri.rstrip("/") + "/health", timeout=5).read()
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(
            f"MLflow server not reachable at {uri} ({e}). Start it (see README), or set MLFLOW_TRACKING_URI= "
            f"(empty) in .env to train without MLflow logging."
        ) from e


def _log_to_mlflow(ctx: RunContext, booster: lgb.Booster, info: dict, cats: dict, importance: dict,
                   prev: dict | None) -> str:
    import mlflow  # imported only when tracking is on: it is a heavy import
    import mlflow.lightgbm

    s = ctx.settings
    _mlflow_reachable(s.mlflow_uri)
    mlflow.set_tracking_uri(s.mlflow_uri)
    mlflow.set_experiment(s.mlflow_experiment)
    tags = {"pipeline_run_id": ctx.run_id, "batch_id": ctx.batch_id, "origin_date": str(ctx.origin_date),
            "interval_start": ctx.start.isoformat(), "interval_end": ctx.end.isoformat()}
    with mlflow.start_run(run_name=f"origin {ctx.origin_date} ({ctx.run_id})", tags=tags) as run:
        mlflow.log_params({**s.lgbm_params, "num_boost_round": s.lgbm_rounds, "train_from": info["train_from"],
                           "train_to": info["train_to"], "train_rows": info["train_rows"],
                           "n_features": len(FEATURES), "horizon_days": HORIZON_DAYS})
        metrics = {"train_wape": info["train_wape"], "train_seconds": info["train_seconds"],
                   "forecast_units_total": info["forecast_units_total"]}
        if prev:  # accuracy of the PREVIOUS forecast, measured in this run: the monitoring number
            metrics |= {"prev_forecast_wape": prev["wape"], "prev_forecast_bias": prev["bias"],
                        "prev_naive_wape": prev["wape_naive"]}
        mlflow.log_metrics({k: float(v) for k, v in metrics.items() if v is not None})
        mlflow.log_dict({"features": FEATURES, "categorical": CATEGORICAL, "categories": cats}, "features.json")
        mlflow.log_dict(importance, "feature_importance_gain.json")
        mlflow.lightgbm.log_model(
            booster, name="model",
            # explicit requirements: otherwise MLflow loads the model in a subprocess to guess them (slow, RAM)
            pip_requirements=[f"lightgbm=={lgb.__version__}", f"pandas=={pd.__version__}",
                              f"numpy=={np.__version__}"],
        )
        return run.info.run_id


def run(dw: psycopg.Connection, ctx: RunContext) -> dict:
    origin = ctx.origin_date
    s = ctx.settings
    have = dw.execute("SELECT count(*) FROM ml.forecasts WHERE origin_date = %s", (origin,)).fetchone()[0]
    newer_loaded = any(ts > ctx.end for ts in meta.get_watermarks(dw).values())
    if have and newer_loaded:
        stats = {"skipped": "newer data is already loaded; kept the forecast made at the time (no hindsight)",
                 "origin": str(origin)}
        meta.add_stats(dw, ctx, "train_forecast", stats)
        dw.commit()
        print(f"  {stats['skipped']}")
        return stats

    last = origin + timedelta(days=HORIZON_DAYS)
    train = _frame(dw, "business_date <= %(t)s AND target IS NOT NULL AND lag_7 IS NOT NULL", {"t": origin})
    future = _frame(dw, "business_date > %(t)s AND business_date <= %(last)s", {"t": origin, "last": last})
    n_series = dw.execute("SELECT count(*) FROM (SELECT DISTINCT store_id, category FROM mart.daily_sales) s"
                          ).fetchone()[0]
    if train.empty:
        raise RuntimeError(f"no training rows up to {origin}: run build_mart first")
    if len(future) != n_series * HORIZON_DAYS:
        raise RuntimeError(f"expected {n_series * HORIZON_DAYS} future feature rows after {origin}, "
                           f"found {len(future)}: run build_mart for this interval first")

    X, Xf, cats = _encode(train, future)
    y = train["target"].astype("float64").to_numpy()
    t0 = time.perf_counter()
    booster = lgb.train(s.lgbm_params, lgb.Dataset(X, y, categorical_feature=CATEGORICAL),
                        num_boost_round=s.lgbm_rounds)
    train_seconds = round(time.perf_counter() - t0, 2)
    yhat = np.clip(booster.predict(Xf), 0, None)
    train_wape = _wape(y, np.clip(booster.predict(X), 0, None))
    importance = {f: round(float(g), 2) for f, g in
                  sorted(zip(FEATURES, booster.feature_importance("gain")), key=lambda p: -p[1])}
    info = {"train_from": str(train["business_date"].min()), "train_to": str(train["business_date"].max()),
            "train_rows": len(train), "train_wape": round(train_wape, 4), "train_seconds": train_seconds,
            "forecast_units_total": round(float(yhat.sum()), 1)}

    prev = meta.get_stats(dw, ctx).get("score", {}).get("previous")
    mlflow_run_id = _log_to_mlflow(ctx, booster, info, cats, importance, prev) if s.mlflow_uri else None

    # Save: replace this origin's forecast (delete + insert in one transaction = idempotent)
    dw.execute("DELETE FROM ml.forecasts WHERE origin_date = %s", (origin,))
    with dw.cursor() as cur, cur.copy(
        "COPY ml.forecasts (origin_date, store_id, category, target_date, horizon, yhat, batch_id, run_id, "
        "mlflow_run_id) FROM STDIN"
    ) as cp:
        for (store, cat, day), value in zip(future[["store_id", "category", "business_date"]].itertuples(index=False),
                                            yhat):
            cp.write_row((origin, store, cat, day, (day - origin).days, float(value), ctx.batch_id, ctx.run_id,
                          mlflow_run_id))
    dw.execute(
        """
        INSERT INTO ml.training_runs (origin_date, batch_id, run_id, mlflow_run_id, train_from, train_to, train_rows,
                                      num_rounds, params, features, train_wape, feature_importance)
        VALUES (%(o)s, %(b)s, %(r)s, %(m)s, %(f)s, %(t)s, %(n)s, %(k)s, %(p)s, %(feat)s, %(w)s, %(imp)s)
        ON CONFLICT (origin_date) DO UPDATE SET
            batch_id = EXCLUDED.batch_id, run_id = EXCLUDED.run_id, mlflow_run_id = EXCLUDED.mlflow_run_id,
            train_from = EXCLUDED.train_from, train_to = EXCLUDED.train_to, train_rows = EXCLUDED.train_rows,
            num_rounds = EXCLUDED.num_rounds, params = EXCLUDED.params, features = EXCLUDED.features,
            train_wape = EXCLUDED.train_wape, feature_importance = EXCLUDED.feature_importance
        """,
        {"o": origin, "b": ctx.batch_id, "r": ctx.run_id, "m": mlflow_run_id, "f": info["train_from"],
         "t": info["train_to"], "n": info["train_rows"], "k": s.lgbm_rounds, "p": Jsonb(s.lgbm_params),
         "feat": Jsonb(FEATURES), "w": info["train_wape"], "imp": Jsonb(importance)},
    )
    stats = {"origin": str(origin), "forecast_rows": len(future), "mlflow_run_id": mlflow_run_id, **info,
             "top_features": list(importance)[:5]}
    meta.add_stats(dw, ctx, "train_forecast", stats)
    dw.commit()
    print(f"  trained on {info['train_rows']} rows ({info['train_from']} .. {info['train_to']}) in "
          f"{train_seconds}s, in-sample WAPE {train_wape:.3f}; forecast {origin + timedelta(days=1)} .. {last}: "
          f"{info['forecast_units_total']:.0f} units" + (f"; MLflow run {mlflow_run_id}" if mlflow_run_id else ""))
    return stats
