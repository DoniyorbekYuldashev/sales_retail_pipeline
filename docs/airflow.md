# Airflow: the scheduler around the same CLI

**What it adds:** Airflow decides *which interval* runs *when*, runs the steps in order, retries a failed
step, and shows all of it in a UI. It does **not** contain pipeline logic. Each task runs the same command
you run by hand:

```
python -m pipeline.run --start '{{ data_interval_start }}' --end '{{ data_interval_end }}' --run-id '{{ run_id }}' --steps <step>
```

`extract >> validate >> load_core >> build_mart >> score >> train_forecast >> finish`

**Files:** `airflow/Dockerfile`, `airflow/docker-compose.yml`, `airflow/dags/sales_pipeline.py`.

## One light container

- Image: pinned Airflow 3.3.2 on Python 3.12. The laptop uses the "slim" flavour
  (`apache/airflow:slim-3.3.2-python3.12`, ~0.5 GB instead of 1.1 GB). The server uses the full
  `apache/airflow:3.3.2-python3.12`, because it was already there, so there's nothing to download. On top of
  that come LightGBM, pandas, psycopg and the MLflow client (`mlflow-skinny`). They are installed with
  Airflow's own constraints file, so they cannot break Airflow's dependencies.
- `airflow standalone` runs the API server/UI, scheduler, DAG processor and triggerer in one container on
  SQLite. Parallelism 1, one API worker, one parsing process, capped at 2 GB.
- Airflow's state (SQLite DB, logs) lives in a Docker **named volume**: SQLite locking is unreliable on a
  Windows folder mounted into Linux.
- The repository is mounted read-only at `/opt/pipeline`: the container always runs the code you see.
- The UI is at http://localhost:8080 with no login (`SIMPLE_AUTH_MANAGER_ALL_ADMINS`). That's acceptable
  only because the port is bound to `127.0.0.1`.

## Reaching Windows from the container

Inside a container, `localhost` is the container itself. Docker Desktop provides the name
**`host.docker.internal`** for "the Windows machine". The compose file sets
`DW_HOST=host.docker.internal` and `MLFLOW_TRACKING_URI=http://host.docker.internal:5000`. All other
credentials come from the same `.env`.

## Data intervals and the schedule

Every run stands for a slice of time `[data_interval_start, data_interval_end)` and starts *after* that
slice ends. The pipeline takes its bounds from the slice, never from `now()`, so a run gives the same result
whether it runs on time, a week late, or twice.

The DAG uses `CronDataIntervalTimetable("0 0 * * 1")` (weekly, Monday 00:00 UTC). Airflow 3's default for
a plain cron string (`CronTriggerTimetable`) gives runs a zero-length interval, which would extract nothing.

## The replay is the backfill

`start_date=2026-11-02`, `end_date=2026-11-16`, `catchup=True` → exactly three runs:

| Logical date | Data interval | Loads |
|---|---|---|
| 2026-11-02 | Nov 2 → Nov 9 | no watermark yet, so everything that arrived up to Nov 9: the **initial** part |
| 2026-11-09 | Nov 9 → Nov 16 | **day 1** (incl. 149 late orders) |
| 2026-11-16 | Nov 16 → Nov 23 | **day 2** |

The CLI names the initial part `[Oct 12, Nov 9)` and Airflow names it `[Nov 2, Nov 9)`, but both copy the
same rows: the first run has no watermark, so its lower bound is "the beginning".

- **Un-pausing** the DAG makes the scheduler create the three runs, oldest first. That's catchup, i.e. a
  backfill done by the scheduler.
- `max_active_runs=1` and `depends_on_past=True`: run N+1 starts only after run N succeeded.
- To **re-run** all three (an idempotency test through Airflow):
  `airflow backfill create --dag-id sales_pipeline --from-date 2026-11-02 --to-date 2026-11-16 --reprocess-behavior completed`
- `end_date` stops the DAG at the frozen replay cutoff. For live mode later, move `end_date` and
  `REPLAY_CUTOFF` forward together.

## Retries

Each task retries once after a minute. That's safe only because every step is idempotent: a retried
`load_core` upserts the same rows, a retried `build_mart` rebuilds the same days.
