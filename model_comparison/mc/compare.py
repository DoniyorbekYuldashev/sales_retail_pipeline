"""Compare forecasting models on a time-based backtest.

    python -m mc.compare                                   # all models, GPU where enabled
    python -m mc.compare --device cpu --quick              # fast smoke test
    python -m mc.compare --models lgbm,catboost --run-name lgbm_vs_cat

For every model: try each config in its grid on the validation week (tune_origin) and keep
the best by WAPE; then, for each test week, retrain that config on everything known before
the week and score it. Outputs go to results/<run-name>/.
"""

from __future__ import annotations

import argparse
import gc
import json
import platform
import subprocess
import sys
from datetime import datetime
from importlib import metadata
from pathlib import Path

import numpy as np
import pandas as pd

from .config import load_config
from .features import FrameBuilder, feature_columns, load_dataset
from .metrics import score
from .models import ENSEMBLES, REGISTRY, FeatureSpec
from .resources import ResourceMonitor, gpu_name


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def md_table(df: pd.DataFrame, floatfmt: str = ".4f") -> str:
    def fmt(v):
        if isinstance(v, (float, np.floating)):
            return "" if np.isnan(v) else format(v, floatfmt)
        return "" if v is None else str(v)

    head = "| " + " | ".join(map(str, df.columns)) + " |"
    sep = "|" + "|".join("---" for _ in df.columns) + "|"
    rows = ["| " + " | ".join(fmt(v) for v in r) + " |" for r in df.itertuples(index=False)]
    return "\n".join([head, sep, *rows])


def run_info(args, cfg) -> dict:
    versions = {}
    for pkg in ("numpy", "pandas", "lightgbm", "xgboost", "catboost", "torch"):
        try:
            versions[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            versions[pkg] = None
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                                cwd=Path(__file__).parent).stdout.strip() or None
    except OSError:
        commit = None
    try:
        import torch

        cuda = torch.cuda.is_available()
    except ImportError:
        cuda = None
    return {"args": vars(args), "python": sys.version.split()[0], "platform": platform.platform(),
            "gpu": gpu_name(), "torch_cuda": cuda, "versions": versions, "git_commit": commit,
            "backtest": cfg["backtest"], "level": cfg.get("level")}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--models", default="zero,snaive,dow_mean,lgbm,xgb,catboost,mlp",
                    help=f"comma-separated, from: {','.join(REGISTRY)}")
    ap.add_argument("--device", choices=["gpu", "cpu"], default="gpu")
    ap.add_argument("--level", choices=["store_product", "store_category"], default=None,
                    help="override `level` from the config")
    ap.add_argument("--run-name", default=None)
    ap.add_argument("--quick", action="store_true", help="smoke test: 30 items, 1 config per model, few rounds")
    ap.add_argument("--out-dir", default="results")
    args = ap.parse_args(argv)

    cfg, base = load_config(args.config)
    if args.level:
        cfg["level"] = args.level
    names = [m.strip() for m in args.models.split(",") if m.strip()]
    unknown = [m for m in names if m not in REGISTRY]
    if unknown:
        ap.error(f"unknown models: {unknown}")
    run_name = args.run_name or (f"{datetime.now():%Y%m%d_%H%M%S}_{cfg.get('level', 'store_product')}"
                                 f"_{args.device}{'_quick' if args.quick else ''}")
    out = base / args.out_dir / run_name
    out.mkdir(parents=True, exist_ok=True)
    info = run_info(args, cfg)
    log(f"run {run_name} | device={args.device} | gpu={info['gpu']} | torch_cuda={info['torch_cuda']}")

    ds = load_dataset(cfg, base)
    if args.quick:
        ds = ds.subset_items(int(cfg.get("quick", {}).get("items", 30)))
    log(f"data: {len(ds.demand):,} demand rows, {ds.demand['day'].min():%Y-%m-%d} .. {ds.demand['day'].max():%Y-%m-%d}, "
        f"{len(ds.stores)} stores x {len(ds.items)} items ({ds.level})")

    bt = cfg["backtest"]
    builder = FrameBuilder(ds, bt["horizon_days"], bt["warmup_days"], bt.get("train_origin_stride_days", 1))
    tune_o = pd.Timestamp(bt["tune_origin"])
    test_os = [pd.Timestamp(o) for o in bt["test_origins"]]
    origins = [tune_o] + test_os
    evals, trains = {}, {}
    for o in origins:
        evals[o] = builder.eval_frame(o)
        trains[o] = builder.train_frame(o)
        tr = builder.training_origins(o)
        log(f"origin {o:%Y-%m-%d}: train {len(trains[o]):,} rows from {len(tr)} origins "
            f"({tr[0]:%m-%d}..{tr[-1]:%m-%d}); eval {len(evals[o]):,} rows, actual demand {evals[o]['y'].sum():,.0f}")
    info["train_rows"] = {str(o.date()): len(trains[o]) for o in origins}
    cat, num = feature_columns(evals[tune_o])
    spec = FeatureSpec(cat, num)
    cat_col = "category" if "category" in evals[tune_o].columns else "item_id"
    log(f"features: {len(cat)} categorical + {len(num)} numeric")
    seed = int(cfg.get("seed", 42))
    select_metric = bt.get("select_metric", "wape")

    metric_rows, cat_rows, tune_rows = [], [], []
    preds: dict[tuple[str, pd.Timestamp], np.ndarray] = {}

    def record(model, role, origin, yhat, params, config_id, fit=None, mon=None):
        m = score(evals[origin], yhat, cat_col)
        by_cat = m.pop("by_category")
        metric_rows.append({
            "model": model, "role": role, "origin": str(origin.date()), **m,
            "config": config_id, "params": json.dumps(params),
            "best_iteration": fit.best_iteration if fit else None,
            "device_used": fit.device_used if fit else None,
            "n_train_rows": fit.n_train_rows if fit else None,
            "train_seconds": mon.seconds if mon else None,
            "peak_rss_mb": mon.peak_rss_mb if mon else None,
            "delta_rss_mb": mon.delta_rss_mb if mon else None,
            "peak_gpu_delta_mb": mon.peak_gpu_delta_mb if mon else None,
        })
        for c, w in by_cat.items():
            cat_rows.append({"model": model, "role": role, "origin": str(origin.date()), "category": c, "wape": w})
        preds[(model, origin)] = np.clip(np.asarray(yhat, dtype="float64"), 0, None)
        log(f"  {model:<9} {role:<4} {origin:%Y-%m-%d}  WAPE {m['wape']:.4f}  "
            f"store-cat-day {m['wape_store_cat_day']:.4f}  bias {m['bias']:+.4f}"
            + (f"  {mon.seconds:6.1f}s  RAM {mon.peak_rss_mb:,.0f} MB" if mon else ""))

    for name in names:
        cls = REGISTRY[name]
        mcfg = (cfg.get("models") or {}).get(name) or {}
        grid = mcfg.get("grid") or [{}]
        if args.quick:
            grid = grid[:1]
        log(f"== {name}: {len(grid)} config(s)")
        best = None
        for i, params in enumerate(grid):
            model = cls(spec, params, mcfg, args.device, seed, args.quick)
            with ResourceMonitor() as mon:
                fit = model.fit(trains[tune_o], evals[tune_o])
            yhat = model.predict(evals[tune_o])
            m = score(evals[tune_o], yhat, cat_col)
            tune_rows.append({"model": name, "config": i, "params": json.dumps(params), "wape": m["wape"],
                              "wape_store_cat_day": m["wape_store_cat_day"], "bias": m["bias"],
                              "best_iteration": fit.best_iteration, "train_seconds": mon.seconds,
                              "peak_rss_mb": mon.peak_rss_mb, "device_used": fit.device_used})
            log(f"  config {i} {params}: WAPE {m['wape']:.4f}  store-cat-day {m['wape_store_cat_day']:.4f}  "
                f"iters {fit.best_iteration}  {mon.seconds:.1f}s  [{fit.device_used}]")
            if best is None or m[select_metric] < best["score"]:
                best = {"i": i, "params": params, "score": m[select_metric], "fit": fit, "mon": mon, "yhat": yhat}
            del model
            gc.collect()
        record(name, "tune", tune_o, best["yhat"], best["params"], best["i"], best["fit"], best["mon"])
        for o in test_os:
            model = cls(spec, best["params"], mcfg, args.device, seed, args.quick)
            with ResourceMonitor() as mon:
                fit = model.fit(trains[o], None, n_rounds=best["fit"].best_iteration)
            record(name, "test", o, model.predict(evals[o]), best["params"], best["i"], fit, mon)
            del model
            gc.collect()

    for ens, members in ENSEMBLES.items():
        avail = [m for m in members if m in names]
        if len(avail) < 2 or ("mlp" in members and "mlp" not in avail):
            continue
        log(f"== {ens}: mean of {avail}")
        for role, o in [("tune", tune_o)] + [("test", o) for o in test_os]:
            record(ens, role, o, np.mean([preds[(m, o)] for m in avail], axis=0), {"members": avail}, None)

    # ---- outputs -------------------------------------------------------------------
    metrics = pd.DataFrame(metric_rows)
    metrics.to_csv(out / "metrics.csv", index=False)
    pd.DataFrame(tune_rows).to_csv(out / "tuning.csv", index=False)
    cats = pd.DataFrame(cat_rows)
    cats.to_csv(out / "wape_by_category.csv", index=False)
    pred_parts = []
    for (model, o), yhat in preds.items():
        f = evals[o][["store_id", "item_id", "day", "y"]].copy()
        f["store_id"], f["item_id"] = f["store_id"].astype(str), f["item_id"].astype(str)
        f.insert(0, "origin", o)
        f.insert(0, "model", model)
        f["yhat"] = yhat.astype("float32")
        pred_parts.append(f)
    pd.concat(pred_parts, ignore_index=True).to_parquet(out / "predictions.parquet", index=False)
    (out / "run_info.json").write_text(json.dumps(info, indent=2, default=str), encoding="utf-8")

    summary = build_summary(metrics, cats, pd.DataFrame(tune_rows), test_os, info, run_name, select_metric)
    (out / "summary.md").write_text(summary, encoding="utf-8")
    print("\n" + summary, flush=True)
    log(f"saved to {out}")


def _fmt_cols(df: pd.DataFrame, cols, fmt: str) -> pd.DataFrame:
    df = df.copy()
    for c in cols:
        df[c] = [("" if pd.isna(v) else format(float(v), fmt)) for v in df[c]]
    return df


def build_summary(metrics, cats, tuning, test_os, info, run_name, select_metric="wape") -> str:
    test = metrics[metrics["role"] == "test"]
    tune = metrics[metrics["role"] == "tune"].set_index("model")
    rows = []
    for model, g in test.groupby("model", sort=False):
        row = {"model": model, "val WAPE": tune.loc[model, "wape"]}
        for o in test_os:
            r = g[g["origin"] == str(o.date())]
            row[f"WAPE {o:%m-%d}"] = float(r["wape"].iloc[0]) if len(r) else np.nan
        row["mean test WAPE"] = g["wape"].mean()
        row["store-cat-day WAPE"] = g["wape_store_cat_day"].mean()
        row["store-week WAPE"] = g["wape_store_week"].mean()
        row["RMSE"] = g["rmse"].mean()
        row["bias"] = g["bias"].mean()
        row["train s"] = g["train_seconds"].mean()
        row["peak RAM MB"] = g["peak_rss_mb"].max()
        row["GPU +MB"] = g["peak_gpu_delta_mb"].max()
        row["device"] = g["device_used"].iloc[0]
        row["best config"] = g["params"].iloc[0]
        rows.append(row)
    sort_col = "store-cat-day WAPE" if select_metric == "wape_store_cat_day" else "mean test WAPE"
    table = pd.DataFrame(rows).sort_values(sort_col)
    table = _fmt_cols(table, ["train s", "peak RAM MB", "GPU +MB"], ".1f")
    table = _fmt_cols(table, ["bias"], "+.4f")

    cat_table = (cats[cats["role"] == "test"].groupby(["model", "category"])["wape"].mean()
                 .unstack("category").reindex(table["model"]).reset_index())

    tuning_table = tuning[["model", "config", "params", "wape", "wape_store_cat_day", "bias", "best_iteration",
                           "train_seconds", "device_used"]].copy()
    tuning_table = _fmt_cols(tuning_table, ["train_seconds"], ".1f")
    tuning_table = _fmt_cols(tuning_table, ["best_iteration"], ".0f")
    tuning_table = _fmt_cols(tuning_table, ["bias"], "+.4f")

    lines = [
        f"# Model comparison: {run_name}",
        "",
        f"GPU: {info['gpu']} · torch CUDA: {info['torch_cuda']} · Python {info['python']} · "
        f"level: {info['level']} · train rows per origin: {info['train_rows']}",
        "",
        f"Sorted by {sort_col} on the test weeks (lower is better). `val WAPE` is the validation week; the config",
        f"with the lowest `{select_metric}` there was kept. Test weeks are scored after retraining on everything",
        "known before each week.",
        "`store-cat-day WAPE` and `store-week WAPE` aggregate forecasts and actuals first; on sparse series they rank",
        "models more fairly than plain WAPE, which rewards forecasting zero. Bias > 0 means over-forecasting.",
        "Train seconds and RAM are for the test refits.",
        "",
        md_table(table),
        "",
        "## WAPE by category (mean of test weeks)",
        "",
        md_table(cat_table),
        "",
        "## Tuning grid (validation week)",
        "",
        md_table(tuning_table),
        "",
        "Versions: " + ", ".join(f"{k} {v}" for k, v in info["versions"].items()),
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
