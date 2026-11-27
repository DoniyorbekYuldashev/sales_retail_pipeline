"""Pipeline behaviour tests (need the test database; see conftest.py).

Covered: idempotency (re-running any window), watermark logic (moves only after success, catch-up after a
missed interval, never backwards), validation failures (each check stops the run before core), the late-row
rebuild of old mart days, re-sent rows (upsert, no duplicates) and the personal-data whitelist.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from pipeline import extract
from pipeline.context import RunContext, last_complete_business_date, parse_ts
from pipeline.status import table_checksums
from pipeline.validate import ValidationError
from tests.conftest import DAY1, DAY2, INITIAL

STEPS_BEFORE_FINISH = ["extract", "validate", "load_core", "build_mart", "score", "train_forecast"]


# ---------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------

def watermarks(db) -> dict[str, datetime]:
    return dict(db.execute("SELECT dataset, loaded_until FROM meta.watermarks").fetchall())


def run_log(db, ctx) -> dict:
    row = db.execute("SELECT status, current_step, attempts, error, stats FROM meta.run_log WHERE batch_id = %s",
                     (ctx.batch_id,)).fetchone()
    return dict(zip(["status", "current_step", "attempts", "error", "stats"], row))


def add_audit(db, dataset: str, loaded_at: datetime, n: int = 1) -> None:
    db.execute(
        "INSERT INTO src_test.load_audit SELECT coalesce(max(id), 0) + 1, 'test', %s, NULL, NULL, %s, 0, %s "
        "FROM src_test.load_audit",
        (dataset, n, loaded_at + timedelta(seconds=1)),
    )


def add_order(db, order_id: str, *, ordered_at: datetime, loaded_at: datetime, store="S1", product="P1",
              qty=3, status="completed", total=30.0, payment=True, audit=True) -> None:
    """Insert one order line into the fake source, the way the producer would (plus payment and audit)."""
    db.execute(
        "INSERT INTO src_test.orders VALUES (%s, 'C01', %s, %s, %s, 10.00, 0, %s, 'in_store', %s, %s, %s)",
        (order_id, store, product, qty, total, status, ordered_at, loaded_at),
    )
    if audit:
        add_audit(db, "orders", loaded_at)
    if payment:
        db.execute("INSERT INTO src_test.payments VALUES (%s, %s, 'card', %s, 'USD', 'success', %s, %s)",
                   ("PAY-" + order_id, order_id, total, ordered_at, loaded_at))
        if audit:
            add_audit(db, "payments", loaded_at)


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------------------------------
# idempotency
# ---------------------------------------------------------------------------------------------------

def test_replay_then_rerun_every_window_changes_nothing(settings, db, run):
    for part in (INITIAL, DAY1, DAY2):
        run(part)
    before = table_checksums(db)
    assert before["ml.forecasts"][0] == 3 * 6 * 7  # 3 origins x 6 series x 7 days
    origins = [r[0] for r in db.execute("SELECT origin_date FROM ml.forecast_accuracy WHERE scope = 'ALL' "
                                        "ORDER BY 1")]
    assert origins == [date(2026, 11, 8), date(2026, 11, 15)]  # day 1 and day 2 scored the previous forecast

    run(DAY2)  # retry of the latest window
    assert table_checksums(db) == before
    ctx = run(DAY1)  # an older window, after newer data was loaded
    assert table_checksums(db) == before
    assert "skipped" in run_log(db, ctx)["stats"]["train_forecast"]  # kept the forecast made at the time
    run(INITIAL)
    assert table_checksums(db) == before
    assert db.execute("SELECT count(*) FROM meta.run_log").fetchone()[0] == 3  # retries update, never add
    assert run_log(db, ctx)["attempts"] == 2


def test_fresh_replay_reproduces_the_same_state(settings, db, run):
    for part in (INITIAL, DAY1, DAY2):
        run(part)
    first = table_checksums(db)
    from pipeline.db import reset_warehouse

    reset_warehouse(db)
    for part in (INITIAL, DAY1, DAY2):
        run(part)
    assert table_checksums(db) == first


# ---------------------------------------------------------------------------------------------------
# watermark logic
# ---------------------------------------------------------------------------------------------------

def test_watermark_moves_only_after_the_whole_run_succeeds(settings, db, run):
    run(INITIAL, steps=STEPS_BEFORE_FINISH)
    assert watermarks(db) == {}  # everything is loaded, but the bookmark waits for `finish`
    run(INITIAL, steps=["finish"])
    assert set(watermarks(db).values()) == {INITIAL[1]}


def test_first_run_loads_everything_then_windows_follow_the_watermark(settings, db, run):
    ctx = run(INITIAL)
    stats = run_log(db, ctx)["stats"]["extract"]
    assert stats["from"] is None and "initial load" in stats["reason"]
    ctx = run(DAY1)
    stats = run_log(db, ctx)["stats"]["extract"]
    assert parse_ts(stats["from"]) == DAY1[0] and "normal" in stats["reason"]


def test_missed_interval_is_caught_up_from_the_watermark(settings, db, run):
    run(INITIAL)
    ctx = run(DAY2)  # day 1 never ran
    stats = run_log(db, ctx)["stats"]["extract"]
    assert parse_ts(stats["from"]) == INITIAL[1] and "catch-up" in stats["reason"]
    missing = db.execute(
        "SELECT count(*) FROM src_test.orders s WHERE s.loaded_at <= %s "
        "AND NOT EXISTS (SELECT 1 FROM core.orders c WHERE c.order_id = s.order_id)", (DAY2[1],)
    ).fetchone()[0]
    assert missing == 0  # nothing from the skipped week was lost
    assert set(watermarks(db).values()) == {DAY2[1]}


def test_rerunning_an_old_window_never_moves_the_watermark_back(settings, db, run):
    for part in (INITIAL, DAY1, DAY2):
        run(part)
    run(DAY1)
    assert set(watermarks(db).values()) == {DAY2[1]}


def test_interval_after_the_frozen_cutoff_is_refused(settings):
    with pytest.raises(ValueError, match="cutoff"):
        RunContext(settings, parse_ts("2026-11-23"), parse_ts("2026-11-30"), "x")


# ---------------------------------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------------------------------

def _break_duplicate(db):
    db.execute("INSERT INTO src_test.orders SELECT * FROM src_test.orders WHERE loaded_at <= '2026-11-09' LIMIT 1")
    add_audit(db, "orders", utc("2026-11-01 10:00:05"))


def _break_quantity(db):
    add_order(db, "BAD-QTY", ordered_at=utc("2026-11-01 09:00"), loaded_at=utc("2026-11-01 10:00:05"), qty=9)


def _break_amount(db):
    add_order(db, "BAD-AMT", ordered_at=utc("2026-11-01 09:00"), loaded_at=utc("2026-11-01 10:00:05"), total=-5)


def _break_store(db):
    add_order(db, "BAD-STORE", ordered_at=utc("2026-11-01 09:00"), loaded_at=utc("2026-11-01 10:00:05"),
              store="S99")


def _break_product(db):
    add_order(db, "BAD-PROD", ordered_at=utc("2026-11-01 09:00"), loaded_at=utc("2026-11-01 10:00:05"),
              product="P99")


def _break_payment(db):
    db.execute("INSERT INTO src_test.payments VALUES ('PAY-ORPHAN', 'NO-SUCH-ORDER', 'card', 5, 'USD', 'success', "
               "'2026-11-01 09:00+00', '2026-11-01 10:00:05+00')")
    add_audit(db, "payments", utc("2026-11-01 10:00:05"))


def _break_audit(db):
    add_order(db, "NOT-AUDITED", ordered_at=utc("2026-11-01 09:00"), loaded_at=utc("2026-11-01 10:00:05"),
              audit=False)


@pytest.mark.parametrize("breaker, check", [
    (_break_duplicate, "orders: duplicate order_id"),
    (_break_quantity, "orders: quantity not in 1..5"),
    (_break_amount, "orders: negative or missing amount"),
    (_break_store, "orders: store_id not in stores"),
    (_break_product, "orders: product_id not in products"),
    (_break_payment, "payments: order_id not in orders"),
    (_break_audit, "orders: count differs from load_audit"),
])
def test_validation_failure_stops_the_run_before_core(settings, db, run, breaker, check):
    breaker(db)
    with pytest.raises(ValidationError, match=check.replace(".", r"\.")):
        run(INITIAL)
    ctx = RunContext(settings, *INITIAL, "x")
    log = run_log(db, ctx)
    assert log["status"] == "failed" and log["current_step"] == "validate"
    assert check in log["stats"]["validate"]["failed"]
    assert db.execute("SELECT count(*) FROM core.orders").fetchone()[0] == 0  # core untouched
    assert watermarks(db) == {}  # bookmark not moved
    assert db.execute("SELECT count(*) FROM stg.orders").fetchone()[0] > 0  # stg kept for debugging


def test_a_fixed_source_lets_the_failed_batch_succeed_on_retry(settings, db, run):
    _break_quantity(db)
    with pytest.raises(ValidationError):
        run(INITIAL)
    db.execute("UPDATE src_test.orders SET quantity = 2 WHERE order_id = 'BAD-QTY'")
    ctx = run(INITIAL)
    log = run_log(db, ctx)
    assert log["status"] == "success" and log["attempts"] == 2


# ---------------------------------------------------------------------------------------------------
# late rows and re-sent rows
# ---------------------------------------------------------------------------------------------------

def _mart_qty(db, store, category, day, column="qty_completed"):
    return db.execute(f"SELECT {column} FROM mart.daily_sales WHERE store_id = %s AND category = %s "
                      f"AND business_date = %s", (store, category, day)).fetchone()[0]


def test_late_row_rebuilds_its_old_day_and_its_score(settings, db, run):
    run(INITIAL)
    run(DAY1)
    day = date(2026, 11, 10)  # inside day 1's week, already in the mart
    before = _mart_qty(db, "S1", "Clothing", day)
    wape_before = db.execute("SELECT wape FROM ml.forecast_accuracy WHERE origin_date = '2026-11-08' "
                             "AND scope = 'ALL'").fetchone()[0]
    # placed on Nov 10 (Tashkent), arrives a week later, inside day 2's window
    add_order(db, "LATE-1", ordered_at=utc("2026-11-10 08:00"), loaded_at=utc("2026-11-17 03:00:05"), qty=5)
    ctx = run(DAY2)
    assert _mart_qty(db, "S1", "Clothing", day) == before + 5
    mart_stats = run_log(db, ctx)["stats"]["build_mart"]
    assert mart_stats["from"] == "2026-11-10" and mart_stats["old_days_fixed_by_late_rows"] == 6
    actual = db.execute("SELECT actual FROM ml.forecast_vs_actual WHERE origin_date = '2026-11-08' "
                        "AND store_id = 'S1' AND category = 'Clothing' AND target_date = %s", (day,)).fetchone()[0]
    assert actual == before + 5  # the old forecast is re-scored against the corrected actual
    wape_after = db.execute("SELECT wape FROM ml.forecast_accuracy WHERE origin_date = '2026-11-08' "
                            "AND scope = 'ALL'").fetchone()[0]
    assert wape_after != wape_before


def test_resent_row_updates_core_instead_of_duplicating(settings, db, run):
    run(INITIAL)
    order_id, day = db.execute(
        "SELECT order_id, business_date FROM core.orders WHERE status = 'completed' AND store_id = 'S2' "
        "AND product_id = 'P3' ORDER BY ordered_at DESC LIMIT 1").fetchone()
    returned_before = _mart_qty(db, "S2", "Electronics", day, "qty_returned")
    # the producer sends the same order again a few days later, now returned
    new_loaded = utc("2026-11-11 05:00:05")
    db.execute("UPDATE src_test.orders SET status = 'returned', loaded_at = %s WHERE order_id = %s",
               (new_loaded, order_id))
    db.execute("UPDATE src_test.payments SET loaded_at = %s WHERE order_id = %s", (new_loaded, order_id))
    for dataset in ("orders", "payments"):  # the audit log follows the rows
        db.execute("UPDATE src_test.load_audit SET row_count = row_count - 1 WHERE id = (SELECT min(id) FROM "
                   "src_test.load_audit WHERE dataset = %s AND row_count > 0 AND loaded_at < '2026-11-09')",
                   (dataset,))
        add_audit(db, dataset, new_loaded)
    run(DAY1)
    rows = db.execute("SELECT status FROM core.orders WHERE order_id = %s", (order_id,)).fetchall()
    assert rows == [("returned",)]  # one row, updated in place
    assert _mart_qty(db, "S2", "Electronics", day, "qty_returned") > returned_before


def test_older_copy_never_overwrites_a_newer_one(settings, db, run):
    run(INITIAL)
    order_id = db.execute("SELECT order_id FROM core.orders ORDER BY order_id LIMIT 1").fetchone()[0]
    db.execute("UPDATE core.orders SET status = 'returned', loaded_at = '2026-11-20 00:00+00' WHERE order_id = %s",
               (order_id,))  # pretend a newer version arrived later
    run(INITIAL)  # re-run: stg still has the older copy
    assert db.execute("SELECT status FROM core.orders WHERE order_id = %s", (order_id,)).fetchone()[0] == "returned"


# ---------------------------------------------------------------------------------------------------
# personal data, business dates
# ---------------------------------------------------------------------------------------------------

def test_personal_customer_columns_never_reach_the_warehouse(settings, db, run):
    run(INITIAL)
    cols = {r[0] for r in db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema IN ('stg', 'core', 'mart', 'ml')")}
    assert not cols & extract.PERSONAL_COLUMNS
    assert db.execute("SELECT count(*) FROM core.customers").fetchone()[0] == 10


def test_business_day_is_the_tashkent_date():
    # Nov 16 00:00 UTC is 05:00 in Tashkent: Nov 15 is the last complete business day
    assert last_complete_business_date(parse_ts("2026-11-16T00:00:00+00:00")) == date(2026, 11, 15)
    # 19:30 UTC on Nov 15 is already Nov 16 in Tashkent
    assert last_complete_business_date(parse_ts("2026-11-15T19:30:00Z")) == date(2026, 11, 15)


def test_order_late_in_the_utc_evening_counts_for_the_next_local_day(settings, db, run):
    add_order(db, "EVENING", ordered_at=utc("2026-11-03 20:30"), loaded_at=utc("2026-11-03 21:00:05"),
              store="S3", product="P4", qty=4)
    run(INITIAL)
    assert db.execute("SELECT business_date FROM core.orders WHERE order_id = 'EVENING'").fetchone()[0] == \
        date(2026, 11, 4)
