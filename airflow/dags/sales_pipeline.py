"""
### sales_pipeline: the same CLI, one task per step

Every task runs the same command you run by hand, for this run's **data interval**:

    python -m pipeline.run --start <data_interval_start> --end <data_interval_end> --run-id <run_id> --steps <step>

`extract >> validate >> load_core >> build_mart >> score >> train_forecast >> finish`

**Schedule.** Weekly, Monday 00:00 UTC, with `CronDataIntervalTimetable`, so each run stands for the week
that just ended: `[data_interval_start, data_interval_end)`. (Airflow 3's default for a cron string,
`CronTriggerTimetable`, has a zero-width interval; this pipeline needs the real window.)

**The replay = the backfill.** `start_date` Nov 2 and `end_date` Nov 16 give exactly three runs:

| run (logical date) | data interval | what it loads |
|---|---|---|
| 2026-11-02 | Nov 2 -> Nov 9  | no watermark yet, so everything that arrived up to Nov 9 (= the initial part) |
| 2026-11-09 | Nov 9 -> Nov 16 | day 1 |
| 2026-11-16 | Nov 16 -> Nov 23 | day 2 |

`catchup=True`: un-pausing the DAG makes the scheduler create those three runs, oldest first.
`max_active_runs=1` + `depends_on_past=True`: a run starts only after the previous one succeeded.
Re-running is safe (idempotent):
`airflow backfill create --dag-id sales_pipeline --from-date 2026-11-02 --to-date 2026-11-16 --reprocess-behavior completed`.
"""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

try:  # where the class lives differs between Airflow 3 minor versions
    from airflow.sdk import CronDataIntervalTimetable
except ImportError:  # pragma: no cover
    from airflow.timetables.interval import CronDataIntervalTimetable

STEPS = ["extract", "validate", "load_core", "build_mart", "score", "train_forecast", "finish"]

# Jinja templates: Airflow fills them in for each run. Bounds come from the interval, never from now().
COMMAND = (
    "python -m pipeline.run "
    "--start '{{ data_interval_start.isoformat() }}' "
    "--end '{{ data_interval_end.isoformat() }}' "
    "--run-id '{{ run_id }}' "
    "--steps {step}"
)

with DAG(
    dag_id="sales_pipeline",
    description="sales source -> sales_dw (stg/core/mart/ml/meta) -> 7-day LightGBM forecast",
    schedule=CronDataIntervalTimetable("0 0 * * 1", timezone="UTC"),
    start_date=pendulum.datetime(2026, 11, 2, tz="UTC"),
    end_date=pendulum.datetime(2026, 11, 16, tz="UTC"),  # replay mode; move it (and REPLAY_CUTOFF) for live mode
    catchup=True,
    max_active_runs=1,
    default_args={
        "depends_on_past": True,
        "retries": 1,  # a retry is safe because every step is idempotent
        "retry_delay": timedelta(minutes=1),
    },
    tags=["sales", "practice"],
    doc_md=__doc__,
) as dag:
    previous = None
    for step in STEPS:
        task = BashOperator(
            task_id=step,
            bash_command=COMMAND.format(step=step),
            cwd="/opt/pipeline",
        )
        if previous is not None:
            previous >> task
        previous = task
