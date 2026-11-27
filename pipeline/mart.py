"""Step 4, rebuild mart: daily sales per store x category x business day, then the model features.

Which days are rebuilt?  [from_date, to_date]
- to_date   = last complete Tashkent business day at the interval end;
- from_date = the EARLIEST business day among the orders of this batch (or the day after the current
  mart end, if that is earlier). A late row from Nov 8 that arrived on Nov 10 makes from_date = Nov 8,
  so Nov 8 is recomputed and becomes correct. This is the "late rows fix old days" rule.
Rebuild = DELETE those days + INSERT them again from core, inside one transaction. Doing it twice gives
the same rows, which makes the step idempotent.

Zero-fill: the grid "every store x every category x every day" is built first and the sales are
LEFT JOINed onto it, so a day with no sales is a row with 0, not a missing row. Without that, LAG(qty, 7)
would jump to the wrong day.

Features use window functions over each series (PARTITION BY store, category ORDER BY day). All lags are
>= 7 days, so the features of the next 7 (future) days are already known today: the mart also holds those
7 future rows (is_future = true, target NULL), and the model predicts exactly those rows.
"""

from __future__ import annotations

from datetime import date, timedelta

import psycopg

from . import meta
from .config import BUSINESS_TZ, HORIZON_DAYS
from .context import RunContext, last_complete_business_date

DAILY_SALES_SQL = """
INSERT INTO mart.daily_sales (store_id, category, business_date, qty_completed, qty_cancelled, qty_returned,
                              lines_completed, revenue_completed)
WITH grid AS (                      -- every store x category x day: the zero-fill
    SELECT s.store_id, c.category, d::date AS business_date
    FROM core.stores s
    CROSS JOIN (SELECT DISTINCT category FROM core.products) c
    CROSS JOIN generate_series(%(from)s::date, %(to)s::date, interval '1 day') d
),
sales AS (                          -- what really sold, by status
    SELECT o.store_id, p.category, o.business_date,
           sum(o.quantity) FILTER (WHERE o.status = 'completed')     AS qty_completed,
           sum(o.quantity) FILTER (WHERE o.status = 'cancelled')     AS qty_cancelled,
           sum(o.quantity) FILTER (WHERE o.status = 'returned')      AS qty_returned,
           count(*)        FILTER (WHERE o.status = 'completed')     AS lines_completed,
           sum(o.total_amount) FILTER (WHERE o.status = 'completed') AS revenue_completed
    FROM core.orders o
    JOIN core.products p USING (product_id)
    WHERE o.business_date BETWEEN %(from)s AND %(to)s
    GROUP BY 1, 2, 3
)
SELECT g.store_id, g.category, g.business_date,
       coalesce(s.qty_completed, 0), coalesce(s.qty_cancelled, 0), coalesce(s.qty_returned, 0),
       coalesce(s.lines_completed, 0), coalesce(s.revenue_completed, 0)
FROM grid g
LEFT JOIN sales s USING (store_id, category, business_date)
"""

FEATURES_SQL = """
INSERT INTO mart.features (store_id, category, business_date, is_future, target, store_type, city, dow,
                           is_weekend, day_of_month, lag_7, lag_14, lag_21, lag_28, mean_7_lag7, mean_28_lag7,
                           same_dow_mean_4w, cancel_share_28_lag7)
WITH series AS (
    SELECT DISTINCT store_id, category FROM mart.daily_sales
),
base AS (
    -- history: 34 extra days before from_date, because the longest window looks 34 days back
    SELECT store_id, category, business_date, qty_completed AS qty, qty_cancelled AS cancelled,
           false AS is_future
    FROM mart.daily_sales
    WHERE business_date BETWEEN %(from)s::date - 34 AND %(to)s
    UNION ALL
    -- the next HORIZON days: no sales yet (NULL), but their lag features are already known
    SELECT s.store_id, s.category, d::date, NULL, NULL, true
    FROM series s
    CROSS JOIN generate_series(%(to)s::date + 1, %(to)s::date + %(h)s, interval '1 day') d
),
w AS (
    SELECT b.*,
           lag(qty, 7)  OVER win AS lag_7,
           lag(qty, 14) OVER win AS lag_14,
           lag(qty, 21) OVER win AS lag_21,
           lag(qty, 28) OVER win AS lag_28,
           avg(qty) OVER (win ROWS BETWEEN 13 PRECEDING AND 7 PRECEDING)::float8 AS mean_7_lag7,
           avg(qty) OVER (win ROWS BETWEEN 34 PRECEDING AND 7 PRECEDING)::float8 AS mean_28_lag7,
           sum(cancelled) OVER (win ROWS BETWEEN 34 PRECEDING AND 7 PRECEDING) AS cancelled_28,
           sum(qty)       OVER (win ROWS BETWEEN 34 PRECEDING AND 7 PRECEDING) AS completed_28
    FROM base b
    WINDOW win AS (PARTITION BY store_id, category ORDER BY business_date)
)
SELECT w.store_id, w.category, w.business_date, w.is_future, w.qty, st.store_type, st.city,
       extract(isodow FROM w.business_date)::smallint,
       extract(isodow FROM w.business_date) IN (6, 7),
       extract(day FROM w.business_date)::smallint,
       w.lag_7, w.lag_14, w.lag_21, w.lag_28, w.mean_7_lag7, w.mean_28_lag7,
       (SELECT avg(x)::float8 FROM (VALUES (w.lag_7), (w.lag_14), (w.lag_21), (w.lag_28)) v(x)),
       w.cancelled_28::float8 / nullif(w.cancelled_28 + w.completed_28, 0)
FROM w
JOIN core.stores st USING (store_id)
WHERE w.business_date >= %(from)s
"""


def rebuild_range(dw: psycopg.Connection, ctx: RunContext) -> tuple[date | None, date, date | None]:
    """(from_date, to_date, current mart end). from_date is None when the mart has nothing to build."""
    to_date = last_complete_business_date(meta.knowledge_end(dw, ctx))
    earliest_in_batch = dw.execute(
        "SELECT min((ordered_at AT TIME ZONE %s)::date) FROM stg.orders WHERE batch_id = %s",
        (BUSINESS_TZ, ctx.batch_id),
    ).fetchone()[0]
    mart_end = dw.execute("SELECT max(business_date) FROM mart.daily_sales").fetchone()[0]
    if mart_end is None:  # first build: start at the first business day we have
        from_date = dw.execute("SELECT min(business_date) FROM core.orders").fetchone()[0]
    else:
        # never shrink the mart: if a later batch already built further (and then failed before moving
        # the watermark), core holds that data, so keep covering it
        to_date = max(to_date, mart_end)
        candidates = [mart_end + timedelta(days=1)]
        if earliest_in_batch is not None:
            candidates.append(earliest_in_batch)
        from_date = min(candidates)
    return from_date, to_date, mart_end


def run(dw: psycopg.Connection, ctx: RunContext) -> dict:
    from_date, to_date, mart_end = rebuild_range(dw, ctx)
    if from_date is None or from_date > to_date:
        stats = {"from": None, "to": to_date, "note": "no complete business day to (re)build"}
        meta.add_stats(dw, ctx, "build_mart", stats)
        dw.commit()
        print("  nothing to rebuild")
        return stats
    params = {"from": from_date, "to": to_date, "h": HORIZON_DAYS}

    dw.execute("DELETE FROM mart.daily_sales WHERE business_date >= %(from)s", params)
    daily_rows = dw.execute(DAILY_SALES_SQL, params).rowcount
    dw.execute("DELETE FROM mart.features WHERE business_date >= %(from)s", params)
    feature_rows = dw.execute(FEATURES_SQL, params).rowcount

    days_fixed = 0 if mart_end is None else max(0, (mart_end - from_date).days + 1)
    stats = {
        "from": from_date.isoformat(),
        "to": to_date.isoformat(),
        "days_rebuilt": (to_date - from_date).days + 1,
        "old_days_fixed_by_late_rows": days_fixed,  # days that existed already and were recomputed
        "daily_sales_rows": daily_rows,
        "feature_rows": feature_rows,
        "future_days": [(to_date + timedelta(days=h)).isoformat() for h in (1, HORIZON_DAYS)],
    }
    meta.add_stats(dw, ctx, "build_mart", stats)
    dw.commit()
    print(f"  rebuilt {from_date} .. {to_date} ({stats['days_rebuilt']} days, {days_fixed} old days recomputed), "
          f"{daily_rows} daily rows, {feature_rows} feature rows incl. {HORIZON_DAYS} future days")
    return stats
