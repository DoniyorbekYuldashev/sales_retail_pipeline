# Layer 2: `core` (clean tables)

**What it is:** one row per business key: `core.orders` (one row per order line), `core.payments`,
`core.customers` (non-personal columns only), `core.products`, `core.stores`. Primary keys, foreign keys
and CHECK constraints make wrong data impossible to store, not just unlikely.

**Code:** `pipeline/core.py`. Tables: `sql/01_warehouse.sql`.

## Upsert: insert new keys, update known ones

```sql
INSERT INTO core.orders AS t (...) SELECT ... FROM stg.orders WHERE batch_id = %(b)s
ON CONFLICT (order_id) DO UPDATE SET status = EXCLUDED.status, ...
WHERE t.loaded_at <= EXCLUDED.loaded_at
```

- A new `order_id` is inserted.
- An `order_id` we already have is **updated in place**. If the producer sends an order again (say it was
  returned), we get one row with the new status, not two rows.
- `WHERE t.loaded_at <= EXCLUDED.loaded_at`: the update happens only when the incoming copy is at least
  as new. Re-running an *old* batch can therefore never overwrite a newer version of the row.
- `RETURNING (xmax = 0)` tells which rows were inserted (`xmax` is 0 for a brand-new row version) and
  which were updated. Those counts go to the run log.

For the full-refresh tables (`products`, `stores`) the update also requires that something really changed.
`batch_id` then keeps pointing at the batch that last changed the row.

All five tables load in **one transaction**: core is never half-updated.

## Business date

```sql
business_date date GENERATED ALWAYS AS ((ordered_at AT TIME ZONE 'Asia/Tashkent')::date) STORED
```

Timestamps are UTC; the stores are in Uzbekistan (UTC+5). An order at 20:30 UTC on Nov 3 happened at
01:30 on **Nov 4** in Tashkent, so it belongs to Nov 4. A *generated column* is computed by Postgres
itself, so it can never disagree with `ordered_at`.

## Status handling

`status` is cleaned (`lower(btrim(...))`) and constrained to `completed / cancelled / returned`. Returns
are a status of the original line, not negative quantities. Nothing is dropped here: the mart decides what
counts (completed quantity is the target; cancelled and returned are kept as separate columns).

## Why a separate clean layer

`stg` answers "what did the source send in batch X?". `core` answers "what is true now?", with each
order once, in its latest version. The mart and any analysis read `core`, so they never have to think
about batches, duplicates or arrival order.
