# sales_retail_pipeline

Learning project: a daily demand-forecasting pipeline on a live retail `sales` database
(25 stores in Uzbekistan, 200 products, orders arriving every hour), built as practice
for the T1 retail forecasting assignment.

## Repository layout

| Path | What it is |
|---|---|
| `docs/source_findings.md` | What is in the source database: tables, row counts, late data, outages, the 3-part split, pipeline concepts |
| `data_inventory/` | Read-only scripts that produced those findings |
| `model_comparison/` | Backtest of LightGBM vs CatBoost vs XGBoost vs an embedding MLP (GPU), plus baselines. See its README |
| `.env.example` | Template for the read-only database credentials (`.env` itself is never committed) |

## Decisions so far

- **Source is read-only**, and new data arrives hourly. Work on a frozen snapshot: rows with `loaded_at` before 2026-11-27 00:00 UTC.
- **Split A** for the simulated pipeline days: history Oct 12 → Nov 9, then two weekly increments (Nov 9–16, Nov 16–23). Split by arrival time (`loaded_at`), so late rows behave as in production.
- **Business day** = local date in Asia/Tashkent (UTC+5).
- **Local sink** for the pipeline: the native PostgreSQL 16 on the laptop (schemas `stg`, `core`, `mart`, `ml`, `meta`). Not built yet.
- **Model choice**: decided by `model_comparison/`.

## Quick start (model comparison on the GPU server)

```bash
git clone https://github.com/DoniyorbekYuldashev/sales_retail_pipeline.git
cd sales_retail_pipeline
cp .env.example .env && nano .env      # fill in the read-only DB credentials
cd model_comparison
bash run_server.sh --quick             # smoke test
bash run_server.sh                     # full run; results in model_comparison/results/
```

## Rules

- Credentials only in `.env` (git-ignored). The source connection is opened read-only.
- Only time-based validation; never random K-fold.
- No personal data leaves the source: customer names, emails and phones are never exported.
