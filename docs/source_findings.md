# `sales` source: inventory and pipeline split proposal

Checked 2026-11-27 around 10:05 UTC. Connection was read-only: the session ran with
`default_transaction_read_only=on`, so the server would refuse any write. Nothing was written.
Scripts: `data_inventory/inspect_source_db.py`, `profile_source.py`, `split_counts.py`
(run from that folder, e.g. `python inspect_source_db.py --env-file ../.env`).
Raw outputs (`inventory.json`, `profile.json`) are written next to the scripts and not committed.

## 1. What is in the database

PostgreSQL 16.15, database `sales`, schema `sales`, user `sales_reader`.

| Table | Rows | Time column | Range (UTC) | Notes |
|---|---:|---|---|---|
| `orders` | 40,650 | `ordered_at` | 2026-10-12 00:10 → 2026-11-27 09:59 | 1 row = 1 order line (1 product, qty 1–5, avg 1.74) |
| `payments` | 40,644 | `paid_at` | 2026-10-12 → 2026-11-27 | 1 per order; 6 orders have no payment yet |
| `customers` | 8,640 | `created_at` | 2026-10-12 → 2026-11-27 | Has names, emails, phones, birth dates (personal data) |
| `products` | 200 | – | snapshot | 6 categories: Clothing 44, Electronics 39, Home Appliances 38, Sports 29, Beauty 26, Groceries 24 |
| `stores` | 25 | `opened_date` | 2015 → 2024 | 12 Uzbek cities; mall 10, street 9, outlet 5, online 1 |
| `load_audit` | 5,570 | `window_start/end` | hourly windows | The producer's own log: 1 row per dataset per hourly run |

Every table has `loaded_at`: the moment the row arrived in this database.

**Order status:** completed 35,719 · cancelled 2,886 · returned 2,045 (returns are a status, not negative quantities).
**Channels:** in_store 20,314 · online 12,288 · mobile_app 8,048.

## 2. Important: the source is live

The assumption "no other system writes here" does not hold. A scheduler loads new data **every hour**:

- the latest load was 10:00 UTC today, and 1,780 orders arrived in the last 24 hours;
- `load_audit.dag_run_id` looks like `scheduled__2026-10-12T01:00:00+00:00`, the format Airflow uses for scheduled runs;
- each hourly run loads `orders`, `payments`, `customers` incrementally (only that hour's window) and reloads `products` and `stores` in full (200 × 1,114 runs = 222,800 product rows loaded in total).

Consequences:
1. A replay must freeze a **cutoff**, otherwise counts change between runs. Proposed cutoff: 2026-11-27 00:00 UTC.
2. After the replay, the same pipeline can run **live** on real new days.

## 3. Real-world messiness already in the data (good for learning)

- **Backfill:** loading started on 2026-10-15 and caught up 4 days at once (475 loads for windows Oct 12–15).
- **Outages and catch-up:** the producer stopped on Oct 22 (80 loads instead of 120), Nov 8 (85) and Nov 25 (35), then caught up the next day (160, 155, 205 loads).
- **Late-arriving rows:** median delay from order to arrival is 32 minutes, p90 57 minutes, p99 26.6 hours, max 34 hours. 1,167 orders arrived on a later calendar day than they were placed.
- **Strong weekly pattern:** weekends ~1,000–1,100 orders/day, weekdays ~800 (+30%).
- **Time zone:** timestamps are UTC; the stores are in Uzbekistan (UTC+5). Orders peak 07:00–15:00 UTC = 12:00–20:00 local. A business "day" should probably be the local date; this needs a decision.

## 4. Split proposal (each part = one simulated pipeline "day")

Counts are `by event time / by arrival time / late rows`. "Late rows" arrived in this part but happened in an earlier part. Boundaries are UTC midnights, end exclusive.

### Option A (recommended): 4 weeks of history + 2 weekly increments

| Part | Dates | Orders | Payments | Customers |
|---|---|---|---|---|
| 1, initial load | Oct 12 (Mon) → Nov 9 | 24,736 / 24,587 / 0 | 24,736 / 24,580 / 0 | 5,321 / 5,277 / 0 |
| 2, "day 1" | Nov 9 → Nov 16 | 6,210 / 6,355 / **149** | 6,210 / 6,361 / 156 | 1,229 / 1,269 / 44 |
| 3, "day 2" | Nov 16 → Nov 23 | 6,127 / 6,125 / 4 | 6,127 / 6,126 / 5 | 1,276 / 1,268 / 4 |
| left over → live mode | Nov 23 → Nov 27 | 3,240 / 3,242 / 6 | 3,240 / 3,241 / 6 | 738 / 746 / 12 |

Why: the first model gets 4 full weeks (4 weekly cycles); each new part is one whole week, so a 7-day forecast made in one run is fully checked by the next run. Part 2 contains the 149 orders that arrived late after the Nov 8 outage, so the pipeline has to handle real late data.

### Option B: three equal 2-week parts

| Part | Dates | Orders | Payments | Customers |
|---|---|---|---|---|
| 1, initial load | Oct 12 → Oct 26 | 12,266 / 12,261 / 0 | 12,265 / 12,260 / 0 | 2,899 / 2,888 / 0 |
| 2, "day 1" | Oct 26 → Nov 9 | 12,470 / 12,326 / 5 | 12,471 / 12,320 / 5 | 2,422 / 2,389 / 11 |
| 3, "day 2" | Nov 9 → Nov 23 | 12,337 / 12,480 / 149 | 12,337 / 12,487 / 156 | 2,505 / 2,537 / 44 |
| left over → live mode | Nov 23 → Nov 27 | 3,240 / 3,242 / 6 | 3,240 / 3,241 / 6 | 738 / 746 / 12 |

Balanced parts, but the first model learns from only 2 weeks.

**Split by arrival time (`loaded_at`), not event time.** That is what a real pipeline sees: on each run it gets what arrived since the last run, including late rows from earlier days.

## 5. Concepts, in plain words

**Watermark (high-water mark).** A bookmark saying "I have loaded everything up to here". Stored in a small table such as `meta.watermarks(dataset, last_loaded_at)`. Each run reads rows with `loaded_at > watermark AND loaded_at <= run end`, and moves the bookmark forward only after the load succeeds. Use the arrival column (`loaded_at`), not the business column (`ordered_at`): with `ordered_at`, the 149 late orders from Nov 8 would be skipped forever.

**Airflow logical date and data interval.** Every scheduled run stands for a slice of time `[data_interval_start, data_interval_end)` and runs *after* that slice ends. The producer here shows it: run `scheduled__2026-10-12T01:00:00+00:00` loaded the window 00:00–01:00. In the replay, run "day 1" has the interval Nov 9 → Nov 16. Code should take its time bounds from the interval, never from `now()`, so a run gives the same result whenever it executes.

**Idempotent re-run.** Running the same run twice leaves the same final state, with no duplicates. Two standard ways: delete the slice and insert it again inside one transaction, or upsert on the primary key (`INSERT ... ON CONFLICT (order_id) DO UPDATE`). Needed because runs fail and get retried.

**Backfill.** Running the pipeline for past intervals, one after another. The producer did it on Oct 15 and after each outage. In our replay, running Part 1 → Part 2 → Part 3 in order *is* a backfill.

**Full refresh vs incremental.** Small reference tables (`products`, `stores`) are simply reloaded whole each run; big fact tables (`orders`, `payments`) are loaded incrementally by watermark.

**Reconciliation.** Compare what you pulled with what the source says it loaded: `load_audit.row_count` for the same windows. If the numbers differ, the run fails loudly instead of silently losing rows.

### What one "day" run does

1. **Extract:** pull rows with `loaded_at` in (watermark, interval end] into staging tables; reload `products` and `stores` whole.
2. **Validate:** unique `order_id`; quantity 1–5; amounts ≥ 0; every order's store and product exist; every payment has an order; counts match `load_audit`.
3. **Load:** upsert into clean tables, then move the watermark.
4. **Features:** rebuild daily sales tables as of the interval end.
5. **Check the previous forecast:** compare last run's forecast with the actuals that just arrived (WAPE, bias), and save the result. This is monitoring.
6. **Train or reuse the model, then forecast** the next 7 days and save the forecast with the run id.
7. **Log** parameters, metrics and the model to MLflow.

## 6. Where the pipeline writes (the source is read-only)

Data volume is tiny: about 40k orders, around 20 MB in total. Memory is decided by the services, not by the data.

| | Native PostgreSQL 16 (already running here) | DuckDB / parquet files |
|---|---|---|
| Extra RAM | ~0, already running as a Windows service | ~0, it is a library, no server |
| Same SQL as source | Yes, both are Postgres 16 | Mostly; small dialect differences |
| Several writers (Airflow tasks, notebook, MLflow) | Yes | No: one process can write to the file at a time |
| Idempotent upserts and constraints | Native (`ON CONFLICT`, primary keys) | Supported, less common in tutorials |
| Reachable from Airflow in Docker | Yes, via `host.docker.internal:5432` (needs `pg_hba.conf` and `listen_addresses` set) | File shared through a bind mount; file locking across Docker and Windows is fragile |
| Practice value | Same layout as the T1 project (raw / sandbox / ml) | Great for fast local analysis |

**Recommendation:** use the native PostgreSQL 16 as the local warehouse. You create a database and user yourself (for example `sales_dw`); credentials go into a separate local `.env`, never into code. Proposed schemas: `stg` (raw copies per batch), `core` (clean tables, customers without personal columns), `mart` (daily aggregates and features), `ml` (forecasts, forecast vs actual), `meta` (watermarks, run log). Parquet only as an optional export for model training.

## 7. Notes for the forecasting part (later)

- 4,930 store × product pairs and ~880 orders/day means ~0.18 orders per pair per day: store × product × day would be ~85% zeros. Store × category × day (25 × 6 = 150 series) or product × day are better first targets.
- The target needs a definition: completed quantity only, or net of returns and cancellations.
- Personal columns in `customers` (names, email, phone, birth date) are not needed for forecasting and should not be copied locally.
