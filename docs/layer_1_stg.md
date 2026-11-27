# Layer 1: `stg` (staging)

**What it is:** a raw copy of what arrived in the source during one run interval, exactly as it was
extracted. One "batch" = one interval, named by its bounds, e.g. `20261109T0000_20261116T0000`.

**Code:** `pipeline/extract.py` (fills it), `pipeline/validate.py` (checks it).

## What a run copies

| Source table | How | Why |
|---|---|---|
| `orders`, `payments`, `customers` | only rows with `loaded_at` in `(lower bound, interval end]` | big, growing tables: **incremental** |
| `products`, `stores` | the whole table | 200 and 25 rows: a **full refresh** is simpler than tracking changes |
| `load_audit` | the producer's log rows for the same window | to **reconcile** counts |

`loaded_at` is the moment a row *arrived* in the source, not when the sale happened (`ordered_at`).
Filtering on arrival time is what lets late rows in: the 149 orders from the Nov 8 outage arrived on
Nov 9–10, so they land in the day 1 batch, and the mart then fixes Nov 8 (see `layer_3_mart.md`).

The lower bound comes from the watermark (`layer_5_meta.md`):
- the very first run has no watermark, so it loads everything that arrived up to its end (the initial load);
- normally it is the interval start;
- if the watermark is *behind* the start (an interval never finished), it starts at the watermark and catches up.

## How the rows move

`COPY (SELECT ...) TO STDOUT` on the source streams text lines; `COPY stg.orders FROM STDIN` on the
warehouse reads the same stream. No pandas, no Python object per row, so 40k rows take a few seconds.

The source side runs in **one `REPEATABLE READ, READ ONLY` transaction**. The hourly loader keeps writing
while we read; a single snapshot means orders, payments and the audit log all describe the same moment.

The source connection is opened with `default_transaction_read_only=on`, so Postgres itself would refuse
any write, even one made by a bug.

## Personal data

`customers` in the source has names, e-mail, phone, gender and birth date. Only a **whitelist** of columns
is ever selected (`customer_id, city, segment, created_at, loaded_at`), so personal columns never leave the
source. A test checks that no such column exists anywhere in the warehouse.

## Why no primary keys here

Staging must show the data as it came, including its mistakes. With a primary key a duplicate `order_id`
would crash the copy; without one, validation can count it and report it.

## Validation (the gate between `stg` and `core`)

Each check is one SQL query that **counts bad rows** in the batch. All checks run, then the run stops if
any count is above zero:

- keys unique in the batch (order, payment, customer, product, store);
- `quantity` between 1 and 5; prices and amounts ≥ 0; status is completed / cancelled / returned;
- every order's store and product exist; every payment has an order (in this batch or already in core);
- the reference tables are not empty;
- **reconciliation:** rows copied = sum of `load_audit.row_count` for the same arrival window, per dataset.
  In the real replay: initial 24,587 = 24,587 orders, day 1 6,355 = 6,355, day 2 6,125 = 6,125.

A failed batch never reaches `core`, and the watermark stays where it was. The batch stays in `stg` so you
can look at it. The run log records which checks failed.

## Idempotency

Re-running a batch first deletes that batch from each `stg` table, then copies again, inside one
transaction. A re-run also reuses the lower bound its first attempt used (stored in the run log), so it
copies the same rows.
