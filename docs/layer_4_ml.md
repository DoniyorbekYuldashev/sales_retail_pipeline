# Layer 4: `ml` (forecasts and how good they were)

**Tables:**
- `ml.forecasts`: one row per origin day × series × target day (7 days ahead), with `batch_id`,
  pipeline `run_id` and `mlflow_run_id`;
- `ml.training_runs`: one row per trained model: training dates, rows, params, feature importance;
- `ml.forecast_vs_actual`: each forecast next to what really sold, plus the naive baseline;
- `ml.forecast_accuracy`: WAPE and bias per origin, overall (`ALL`) and per category.

**Code:** `pipeline/score.py` (runs first), `pipeline/train.py`.

## Order of the two steps

1. **Score** the forecasts whose 7 target days are now all in the mart. This is the monitoring step:
   "how good was last week's forecast?".
2. **Train** a new model on everything up to today and **forecast** the next 7 days.

Scoring comes first on purpose: the accuracy of the *previous* forecast is logged with the *new* model
in MLflow (`prev_forecast_wape`), so one MLflow run shows both.

## The model

One **global LightGBM** model for all 150 series, **Tweedie** loss:
- one model learns patterns shared across stores and categories (weekends, weekly rhythm), and the
  categorical features let it adjust per store and category;
- Tweedie suits counts: many small values, some zeros, never negative;
- `deterministic=True`, a fixed seed and a fixed number of threads: the same data gives the same model, so
  a re-run gives the same forecast.

Training rows = mart rows up to the origin day that have a `lag_7`. Forecast rows = the 7 future rows the
mart prepared.

## Metrics

```
WAPE = Σ|forecast − actual| / Σ actual    0 = perfect, 0.35 = off by 35% of the volume
bias = (Σ forecast − Σ actual) / Σ actual  > 0 over-forecast, < 0 under-forecast
```

WAPE weights big series more than tiny ones, so it reads as "share of the volume we got wrong".
`wape_naive` is the same metric for the baseline "same weekday last week" (`lag_7`): a model that cannot
beat it is not worth running.

Real replay results (store × category × day):

| Forecast made on | Scored in | WAPE | bias | naive WAPE |
|---|---|---|---|---|
| Nov 8 (initial) | day 1 | 0.356 | −0.086 | 0.474 |
| Nov 15 (day 1) | day 2 | 0.348 | +0.001 | 0.468 |

The model beats the naive baseline by about a quarter. The first forecast under-shot (−8.6%): its last
training day was Nov 8, which still looked low because the outage's late rows had not arrived yet.

## Re-scoring and re-runs

Both scoring tables are recomputed from scratch on every run. They are small, and a late row that corrects
an old actual also corrects its old score.

If an *older* interval is re-run after newer data was loaded, training is **skipped** and the forecast made
at the time is kept. Retraining it would use rows that arrived later (hindsight), and the history of
forecasts would no longer be honest.
