"""Test fixtures.

Everything runs in the TEST database (DW_TEST_NAME, default sales_dw_test), never in sales_dw:
- the fake source is the schema src_test in that database (tests/fake_source.sql);
- the pipeline writes its stg/core/mart/ml/meta schemas into the same database;
- MLflow is off and LightGBM uses few rounds, so the whole suite runs in well under a minute.
Each test starts from an empty warehouse and a freshly built fake source.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest

from pipeline.config import load_settings, load_values
from pipeline.context import parse_ts
from pipeline.db import connect_dw, reset_warehouse
from pipeline.run import run_interval

FAKE_SOURCE_SQL = Path(__file__).with_name("fake_source.sql").read_text(encoding="utf-8")

INITIAL = (parse_ts("2026-10-12"), parse_ts("2026-11-09"))
DAY1 = (parse_ts("2026-11-09"), parse_ts("2026-11-16"))
DAY2 = (parse_ts("2026-11-16"), parse_ts("2026-11-23"))


@pytest.fixture(scope="session")
def base_settings():
    try:
        s = load_settings(test_db=True)
    except SystemExit as e:  # DW_* not filled in yet
        pytest.skip(str(e))
    real_dw = load_values().get("DW_NAME") or "sales_dw"
    assert s.dw["dbname"] != real_dw, "the tests wipe their database: DW_TEST_NAME must differ from DW_NAME"
    try:
        psycopg.connect(**s.dw, connect_timeout=5).close()
    except psycopg.OperationalError as e:
        pytest.skip(f"test database {s.dw['dbname']} not reachable: {str(e).splitlines()[0]}")
    params = dict(s.lgbm_params, min_data_in_leaf=5)
    return dataclasses.replace(
        s,
        src=dict(s.dw),  # the fake source lives in the same test database...
        src_schema="src_test",  # ...in its own schema
        mlflow_uri=None,
        lgbm_rounds=20,
        lgbm_params=params,
        replay_cutoff=datetime(2026, 11, 27, tzinfo=timezone.utc),
    )


@pytest.fixture()
def settings(base_settings):
    """Fresh fake source + empty warehouse for every test."""
    with connect_dw(base_settings) as conn:
        conn.execute(FAKE_SOURCE_SQL)
        conn.commit()
        reset_warehouse(conn)
    return base_settings


@pytest.fixture()
def db(settings):
    """A plain connection to the test database, for assertions and for editing the fake source."""
    with connect_dw(settings) as conn:
        conn.autocommit = True
        yield conn


@pytest.fixture()
def run(settings):
    """run(INTERVAL, steps=None) -> RunContext, with a deterministic run id."""

    def _run(interval, steps=None):
        start, end = interval
        return run_interval(settings, start, end, run_id=f"test__{end:%Y%m%d}", steps=steps)

    return _run
