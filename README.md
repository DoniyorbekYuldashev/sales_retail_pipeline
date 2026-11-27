# sales_retail_pipeline

Learning project: a daily demand-forecasting pipeline on a live retail `sales` database
(25 stores in Uzbekistan, 200 products, orders arriving every hour), built as practice for the
T1 retail forecasting assignment. It forecasts **7 days of completed sales per store × category**.

```
 source `sales` (live, READ-ONLY)                       local PostgreSQL 16: database `sales_dw`
 ┌──────────────────────────┐   extract    ┌──────────────────────────────────────────────────────────────┐
 │ orders, payments,        │ ───────────▶ │ stg   raw copy per batch            (validate: stop if bad)  │
 │ customers (no PII cols), │  COPY by     │  │ upsert                                                    │
 │ products, stores,        │  loaded_at   │ core  one row per order/payment/...,  Tashkent business date │
 │ load_audit               │              │  │ rebuild from earliest date in batch                       │
 └──────────────────────────┘              │ mart  store × category × day, zero-filled, + features        │
                                           │  │ score previous forecast, train LightGBM, forecast 7 days  │
                                           │ ml    forecasts, forecast vs actual, WAPE / bias             │
                                           │ meta  watermarks, run log                                    │
                                           └──────────────────────────────────────────────────────────────┘
      MLflow server (Windows, :5000) ◀── params, metrics, model ──┘     Airflow (1 Docker container) runs
                                                                       the same CLI, one task per step
```

How each layer works, in plain words: [`docs/`](docs/) has one note per layer
([stg](docs/layer_1_stg.md), [core](docs/layer_2_core.md), [mart](docs/layer_3_mart.md),
[ml](docs/layer_4_ml.md), [meta](docs/layer_5_meta.md)), plus [MLflow](docs/mlflow.md) and
[Airflow](docs/airflow.md). What is in the source: [docs/source_findings.md](docs/source_findings.md).

## 1. One-time setup

You need: Python 3.12 (`py`), [uv](https://docs.astral.sh/uv/), PostgreSQL 16 running on this PC, network
access to the source database, and (for Airflow only) Docker Desktop.

```powershell
cd "D:\All codes\AI\sales_retail_pipeline"
uv sync                                    # creates .venv with psycopg, pandas, LightGBM, MLflow, pytest
```

**Warehouse database** (asks for the `postgres` password, then twice for a new password for `sales_dw_user`):

```powershell
& "D:\Programmes\PostgreSQL\16\bin\psql.exe" -U postgres -h localhost -f sql\00_create_database.sql
```

It creates the role `sales_dw_user` and two databases it owns: `sales_dw` (the warehouse) and
`sales_dw_test` (pytest wipes and refills it).

**Credentials:** copy `.env.example` to `.env` and fill it in. `DB_*` = the read-only source,
`DW_*` = the warehouse you just created. `.env` is git-ignored; never commit it.

## 2. Run the pipeline from the command line

One run = one **data interval** `[start, end)` (UTC). The three replay parts (split by arrival time,
frozen at 2026-11-27 00:00 UTC):

| Part | Interval | Orders arriving | Late orders |
|---|---|---|---|
| initial | Oct 12 → Nov 9 | 24,587 | 0 |
| day 1 | Nov 9 → Nov 16 | 6,355 | 149 (Nov 8 outage) |
| day 2 | Nov 16 → Nov 23 | 6,125 | 4 |

```powershell
uv run python -m pipeline.run --reset --yes --replay        # empty the warehouse, run all three parts in order
uv run python -m pipeline.status                            # watermarks, run log, row counts, WAPE / bias
```

Or one interval at a time (each runs extract → validate → load_core → build_mart → score →
train_forecast → finish):

```powershell
uv run python -m pipeline.run --start 2026-10-12 --end 2026-11-09     # initial
uv run python -m pipeline.run --start 2026-11-09 --end 2026-11-16     # day 1  (same as --part day1)
uv run python -m pipeline.run --part day2
uv run python -m pipeline.run --part day1 --steps extract,validate    # only some steps
```

**Check idempotency yourself:** take checksums, re-run any part, compare. Every table except the run log
must be identical. The run log only counts the extra attempt.

```powershell
uv run python -m pipeline.status --checksums > before.txt
uv run python -m pipeline.run --part day1
uv run python -m pipeline.status --checksums > after.txt
Compare-Object (Get-Content before.txt) (Get-Content after.txt)       # no output = identical
```

Expected result of the replay: forecast made on Nov 8 → WAPE 0.356, bias −0.086 (scored by day 1);
made on Nov 15 → WAPE 0.348, bias +0.001 (scored by day 2). The naive "same weekday last week"
baseline scores 0.474 and 0.468.

## 3. MLflow

In a second terminal, keep the tracking server running:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\mlflow_server.ps1
```

UI: http://127.0.0.1:5000, experiment `sales_store_category_7d`. Each training run is tagged with
`pipeline_run_id` and `batch_id`. With `MLFLOW_TRACKING_URI=` (empty) in `.env`, the pipeline trains
without logging.

## 4. Airflow (one Docker container)

Start Docker Desktop, keep the MLflow server running, then:

```powershell
docker compose -f airflow/docker-compose.yml up -d --build      # first build downloads ~0.7 GB
```

UI: http://localhost:8080 (no login; only this PC can reach it). The DAG `sales_pipeline` starts paused.

**The replay is the backfill:** the DAG's schedule covers exactly the three parts (weekly intervals
starting Nov 2; the first run has no watermark, so it loads everything up to Nov 9). Start from an empty
warehouse, then un-pause:

```powershell
uv run python -m pipeline.run --reset --yes
docker compose -f airflow/docker-compose.yml exec airflow airflow dags unpause sales_pipeline
```

The scheduler then runs Nov 2 → Nov 9, Nov 9 → Nov 16, Nov 16 → Nov 23, in order. To re-run all three
(idempotency through Airflow):

```powershell
docker compose -f airflow/docker-compose.yml exec airflow airflow backfill create --dag-id sales_pipeline --from-date 2026-11-02 --to-date 2026-11-16 --reprocess-behavior completed
```

Stop: `docker compose -f airflow/docker-compose.yml down` (add `-v` to also delete Airflow's own history).

## 5. Run on the server (everything in Docker)

On a Linux server, `server/docker-compose.yml` runs all three parts as containers on one private network:
`warehouse` (PostgreSQL 16 = `sales_dw` + `sales_dw_test`), `mlflow` and `airflow` (which also contains the
pipeline CLI). They talk by service name, ports are bound to `127.0.0.1` only, and `server/stack.sh` wraps
the long docker commands.

```bash
git clone https://github.com/DoniyorbekYuldashev/sales_retail_pipeline.git && cd sales_retail_pipeline
# .env: the DB_* lines of the source, plus the warehouse lines (its password can be random)
grep -E '^(DW_NAME|DW_USER|DW_TEST_NAME)=' .env.example >> .env
echo "DW_PASSWORD=$(openssl rand -hex 16)" >> .env && chmod 600 .env
bash server/stack.sh up                          # build + start (first time: ~1.5 GB of downloads)
bash server/stack.sh check                       # source and warehouse reachable?
bash server/stack.sh cli --reset --yes --replay  # the CLI replay, inside the stack
bash server/stack.sh status
bash server/stack.sh test
bash server/stack.sh airflow dags unpause sales_pipeline   # the Airflow replay (after cli --reset --yes)
```

UIs from your laptop through an SSH tunnel:
`ssh -L 18080:localhost:18080 -L 15000:localhost:15000 <user>@<server>`, then open
http://localhost:18080 (Airflow) and http://localhost:15000 (MLflow).

## 6. Tests

```powershell
uv run pytest
```

The tests build a tiny fake source inside `sales_dw_test` and check: re-running any window leaves every
table identical; the watermark moves only after success, catches up after a missed interval and never
moves back; each validation check stops a bad batch before `core`; a late row rebuilds its old mart day
and re-scores the old forecast; a re-sent row updates `core` instead of duplicating; no personal column
reaches the warehouse.

## Repository layout

| Path | What it is |
|---|---|
| `pipeline/` | the pipeline: `run.py` (CLI), one module per step (`extract`, `validate`, `core`, `mart`, `score`, `train`, `meta`), `status.py` |
| `sql/00_create_database.sql` | one-time database + role setup (you run it as `postgres`) |
| `sql/01_warehouse.sql` | all schemas and tables (the pipeline runs it before every step; idempotent) |
| `airflow/` | Dockerfile, compose file, DAG |
| `scripts/mlflow_server.ps1` | starts the MLflow server on Windows |
| `tests/` | pytest suite and the fake source |
| `docs/` | source findings, one note per layer, MLflow, Airflow |
| `data_inventory/` | read-only scripts that produced the source findings |
| `model_comparison/` | earlier backtest of several boosting libraries (kept for reference; LightGBM was chosen) |

## Decisions

- **Source is read-only and live.** Work on a frozen cutoff: 2026-11-27 00:00 UTC (`REPLAY_CUTOFF`).
  An interval ending after it is refused.
- **Split A, by arrival time (`loaded_at`)**: 4 weeks of history + two weekly increments.
- **Business day** = local date in Asia/Tashkent (UTC+5).
- **Target** = quantity of `completed` order lines; cancelled and returned quantities kept separately.
- **Forecast** = store × category × day (150 series), 7 days ahead, one global LightGBM model, Tweedie loss.
- **Warehouse** = the native PostgreSQL 16 on this PC (`sales_dw`); MLflow on the host (SQLite + local
  artifacts); Airflow in one Docker container.

## Rules

- Credentials only in `.env` (git-ignored). The source connection is opened read-only.
- Run bounds come from the interval, never from `now()`. Every step is idempotent.
- Only time-based validation; never random K-fold.
- No personal data leaves the source: customer names, emails, phones, gender and birth dates are never copied.
