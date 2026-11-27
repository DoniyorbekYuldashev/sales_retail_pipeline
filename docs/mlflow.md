# MLflow: the model's lab notebook

**What it is:** a server that remembers every training run: parameters, metrics, tags and the model file.
The warehouse stores *forecasts*; MLflow stores *how each model was made*.

**Where it runs:** on Windows, not in Docker (saves ~0.5 GB of RAM):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\mlflow_server.ps1
```

| Part | Where | Holds |
|---|---|---|
| backend store | `mlflow/mlflow.db` (SQLite) | experiments, runs, params, metrics, tags |
| artifact store | `mlflow/artifacts/` | model files, `features.json`, `feature_importance_gain.json` |
| UI + REST API | http://127.0.0.1:5000 | browse and compare runs |

`--serve-artifacts`: clients never write to `mlflow/artifacts/` themselves; they upload over HTTP and the
server writes the file. That's why the Airflow container needs no shared folder for MLflow, only the URL
`http://host.docker.internal:5000`. `--allowed-hosts` lists that name, because the server refuses unknown
`Host` headers (a protection against DNS-rebinding attacks).

## What each training run logs (`pipeline/train.py`)

- **Experiment:** `sales_store_category_7d`. **Run name:** `origin <date> (<pipeline run id>)`.
- **Tags:** `pipeline_run_id`, `batch_id`, `origin_date`, `interval_start`, `interval_end`. The tags link
  an MLflow run to `meta.run_log` and `ml.forecasts` (which also store `mlflow_run_id`).
- **Params:** every LightGBM parameter, number of rounds, training date range and row count.
- **Metrics:** `train_wape` (in-sample, a sanity check only), `train_seconds`, `forecast_units_total`, and
  from day 1 on `prev_forecast_wape`, `prev_forecast_bias`, `prev_naive_wape`: the accuracy of the
  previous model, measured on the actuals that arrived in this interval.
- **Model:** `mlflow.lightgbm.log_model`, with explicit pip requirements (otherwise MLflow loads the model
  in a separate process to guess them, which is slow and uses RAM).

## Things to try in the UI

- Experiment `sales_store_category_7d` → select the runs → **Compare**: `prev_forecast_wape` per origin.
- Open a run → **Artifacts** → `feature_importance_gain.json`.
- Open a run → the **Models** link → the logged LightGBM model and its requirements.

## Turning it off

Set `MLFLOW_TRACKING_URI=` (empty) in `.env`: training still runs and saves forecasts, it just logs
nothing. When the URI is set but the server is down, the training step fails with a clear message
instead of silently losing the record.
