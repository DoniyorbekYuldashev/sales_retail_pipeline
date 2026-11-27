# Layer 3: `mart` (what the model reads)

**What it is:**
- `mart.daily_sales`: one row per **store × category × business day** (25 × 6 = 150 series):
  `qty_completed` (the forecast target), `qty_cancelled`, `qty_returned`, completed lines and revenue.
- `mart.features`: the same grain plus model features, and **7 extra future days** per series
  (`is_future = true`, target empty). The model predicts exactly those rows.

**Code:** `pipeline/mart.py`.

## Zero-fill

First a grid of *every* store × category × day is built (`CROSS JOIN` + `generate_series`), then the sales
are `LEFT JOIN`ed onto it and missing ones become 0. Why it matters:
- a day where a store sold no Groceries is a real zero, and the model must see it;
- window functions such as `LAG(qty, 7)` count rows, not days. With a missing row "7 rows back" would be
  8 days back.

## Which days are rebuilt: late rows fix old days

Each run rebuilds the days `[from_date, to_date]`:
- `to_date` = the last **complete** Tashkent day at the interval end. The interval ends at 00:00 UTC =
  05:00 in Tashkent, so the day before is complete;
- `from_date` = the **earliest business date among the orders in this batch** (or the day after the current
  mart end, if that is earlier).

Rebuild = `DELETE` those days + `INSERT` them again from `core`, in one transaction.

Real example: the producer was down on Nov 8. 149 orders placed on Nov 8 arrived on Nov 9–10, in the
day 1 batch. So day 1 rebuilt from **Nov 8**, and Nov 8 went from too low to correct. Without this rule
Nov 8 would stay wrong forever, and every "same day last week" feature that looks at it would be wrong too.

## Features (window functions)

Per series (`PARTITION BY store_id, category ORDER BY business_date`):

| Feature | Meaning |
|---|---|
| `lag_7`, `lag_14`, `lag_21`, `lag_28` | sales on the same weekday 1–4 weeks earlier |
| `mean_7_lag7` | mean of the 7 days ending 7 days earlier (`ROWS BETWEEN 13 PRECEDING AND 7 PRECEDING`) |
| `mean_28_lag7` | mean of the 28 days ending 7 days earlier |
| `same_dow_mean_4w` | mean of the four weekly lags |
| `cancel_share_28_lag7` | cancelled / (completed + cancelled) over those 28 days |
| `dow`, `is_weekend`, `day_of_month` | calendar (weekends sell ~30% more) |
| `store_id`, `category`, `store_type`, `city` | who and what (categorical) |

**Every lag is at least 7 days.** On the forecast day all features of the next 7 days are therefore
already known, so one model can forecast all 7 days directly, with no recursion and no guessing of inputs.
In the real runs the strongest features were `lag_7`, `same_dow_mean_4w` and `mean_7_lag7`.

## Idempotency

Same days + same `core` → same rows. Re-running deletes and re-inserts identical data.
