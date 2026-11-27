"""Step 5, score: compare earlier forecasts with the actuals that have arrived since.

A forecast made at origin day T covers T+1 .. T+7. Once the mart contains all 7 of those days, every
forecast row gets its actual next to it (ml.forecast_vs_actual) and the accuracy is summarised
(ml.forecast_accuracy):

    WAPE = sum |forecast - actual| / sum actual      0 = perfect; 0.35 = off by 35% of the volume
    bias = (sum forecast - sum actual) / sum actual  > 0 over-forecast, < 0 under-forecast
    wape_naive = WAPE of the baseline "same weekday last week" (lag 7): the model should beat it

The two tables are recomputed for ALL complete forecasts on every run. They are small, and this way late
rows that fix an old actual also fix its score, and re-running gives the same numbers.
"""

from __future__ import annotations

import psycopg

from . import meta
from .config import HORIZON_DAYS
from .context import RunContext, last_complete_business_date

FVA_SQL = """
INSERT INTO ml.forecast_vs_actual (origin_date, store_id, category, target_date, horizon, yhat, actual, naive_lag7)
SELECT f.origin_date, f.store_id, f.category, f.target_date, f.horizon, f.yhat, d.qty_completed, ft.lag_7
FROM ml.forecasts f
JOIN mart.daily_sales d
  ON d.store_id = f.store_id AND d.category = f.category AND d.business_date = f.target_date
LEFT JOIN mart.features ft
  ON ft.store_id = f.store_id AND ft.category = f.category AND ft.business_date = f.target_date
WHERE f.origin_date + %(h)s <= %(mart_end)s          -- only forecasts whose 7 days are all known
"""

ACCURACY_SQL = """
INSERT INTO ml.forecast_accuracy (origin_date, scope, n_rows, sum_actual, sum_forecast, wape, bias, wape_naive)
SELECT origin_date,
       coalesce(category, 'ALL'),
       count(*),
       sum(actual),
       sum(yhat),
       sum(abs(yhat - actual)) / nullif(sum(actual), 0),
       (sum(yhat) - sum(actual)) / nullif(sum(actual), 0),
       -- ::float8 matters: int / int is INTEGER division in SQL (4514 / 9527 = 0)
       sum(abs(naive_lag7 - actual))::float8 / nullif(sum(actual), 0)
FROM ml.forecast_vs_actual
-- GROUPING SETS = two GROUP BYs in one pass: per origin (category NULL -> 'ALL') and per origin x category
GROUP BY GROUPING SETS ((origin_date), (origin_date, category))
"""


def run(dw: psycopg.Connection, ctx: RunContext) -> dict:
    mart_end = dw.execute("SELECT max(business_date) FROM mart.daily_sales").fetchone()[0]
    dw.execute("DELETE FROM ml.forecast_vs_actual")
    dw.execute("DELETE FROM ml.forecast_accuracy")
    if mart_end is not None:
        dw.execute(FVA_SQL, {"h": HORIZON_DAYS, "mart_end": mart_end})
        dw.execute(ACCURACY_SQL)
    rows = dw.execute(
        "SELECT origin_date, wape, bias, wape_naive, sum_actual FROM ml.forecast_accuracy "
        "WHERE scope = 'ALL' ORDER BY origin_date"
    ).fetchall()
    scored = {str(o): {"wape": w, "bias": b, "wape_naive": n, "actual_units": a} for o, w, b, n, a in rows}

    # "the previous forecast" = the one made at the end of the previous interval
    prev_origin = last_complete_business_date(ctx.start)
    stats = {"origins_scored": len(scored), "previous_origin": str(prev_origin),
             "previous": scored.get(str(prev_origin))}
    meta.add_stats(dw, ctx, "score", stats)
    dw.commit()
    if not scored:
        print("  no complete forecast to score yet (the first run has nothing to compare)")
    for origin, s in scored.items():
        mark = "  <- previous forecast" if origin == str(prev_origin) else ""
        print(f"  origin {origin}: WAPE {s['wape']:.3f}  bias {s['bias']:+.3f}  "
              f"naive WAPE {s['wape_naive']:.3f}{mark}")
    return stats
