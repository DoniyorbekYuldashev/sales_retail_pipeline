# Layer 5: `meta` (bookkeeping)

**Tables:** `meta.watermarks`, `meta.run_log`. **Code:** `pipeline/meta.py`.

## Watermark: the bookmark

`meta.watermarks` has one row per incremental dataset (orders, payments, customers):
`loaded_until` = "every row with `loaded_at <= loaded_until` is in the warehouse".

Rules:
1. It moves **only in the last step** (`finish`), after the whole run succeeded. If anything fails
   (validation, training, MLflow), the bookmark stays and nothing is skipped next time.
2. It moves to the **interval end**, a value that comes from the interval, not from the clock.
3. It **never moves back**: `GREATEST(old, new)`. Re-running an old interval cannot rewind it.
4. It decides the next extraction's lower bound (see `layer_1_stg.md`): none on the first run, the
   interval start normally, the watermark itself when an interval was missed (catch-up).

Why `loaded_at` and not `ordered_at`: a bookmark on `ordered_at` would say "everything before Nov 9 is in"
and never look back. The 149 orders placed on Nov 8 that arrived on Nov 10 would be lost forever.

## Run log

`meta.run_log` has **one row per batch** (= per interval). A retry updates the same row:

| Column | Meaning |
|---|---|
| `status` | running / success / failed |
| `current_step` | the step running now, or the one that failed |
| `attempts` | how many times the batch was started (counts at `extract`) |
| `run_id` | who ran it last: `cli__...`, `scheduled__...`, `backfill__...` |
| `stats` | JSON per step: extraction bounds and row counts, failed checks, inserted vs updated, rebuilt days, WAPE, training rows, MLflow run id |
| `error` | the error message of a failed step |

`python -m pipeline.status` prints watermarks, the run log, row counts and accuracy.

## Idempotency: what "same final state" means here

Every table except `meta.run_log` comes out **byte-for-byte identical** after re-running any interval:
`python -m pipeline.status --checksums` prints an md5 per table, so you can compare before and after.
The run log is the one place that is *supposed* to change: it records that you ran the batch again.

How each layer achieves it:

| Layer | Technique |
|---|---|
| stg | delete the batch, copy again, same bounds as the first attempt |
| core | upsert on the primary key; the newer `loaded_at` wins |
| mart | delete the day range, insert again from core |
| ml | delete the origin, insert again (deterministic model); scores recomputed |
| meta | `GREATEST` for watermarks; run log keyed by batch |

One process at a time: each pipeline step takes a Postgres **advisory lock**. A second process
(say, a CLI run while Airflow is running) fails immediately instead of mixing writes.
