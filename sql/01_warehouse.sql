-- Warehouse layout for sales_dw. Idempotent: every statement is "IF NOT EXISTS", so the pipeline runs
-- this file before each step. To start from zero: python -m pipeline.run --reset --yes
--
-- Layers, in the order data flows:
--   stg  : raw copy of each batch (one batch = one run interval), exactly as extracted, no keys
--   core : clean tables, one row per business key, upserted
--   mart : store x category x business day, zero-filled, plus model features
--   ml   : forecasts, forecast vs actual, accuracy, training runs
--   meta : watermarks and the run log

CREATE SCHEMA IF NOT EXISTS stg;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS mart;
CREATE SCHEMA IF NOT EXISTS ml;
CREATE SCHEMA IF NOT EXISTS meta;

-- =====================================================================================================
-- meta
-- =====================================================================================================

-- The bookmark: "rows with loaded_at <= loaded_until are in the warehouse". Moves only forward,
-- and only after a whole run succeeded.
CREATE TABLE IF NOT EXISTS meta.watermarks (
    dataset        text PRIMARY KEY,
    loaded_until   timestamptz NOT NULL,   -- upper bound of the last successful extraction (an interval end)
    max_loaded_at  timestamptz,            -- newest source loaded_at actually seen (information only)
    batch_id       text NOT NULL           -- the batch that moved it last
);

-- One row per batch (= per interval). A retry updates the same row and counts attempts, so re-running
-- a window never adds rows here either.
CREATE TABLE IF NOT EXISTS meta.run_log (
    batch_id        text PRIMARY KEY,
    interval_start  timestamptz NOT NULL,
    interval_end    timestamptz NOT NULL,
    run_id          text NOT NULL,          -- who ran it last: manual__..., scheduled__..., backfill__...
    status          text NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    current_step    text,                   -- the step running now, or the one that failed
    attempts        int NOT NULL DEFAULT 1,
    started_at      timestamptz NOT NULL,
    finished_at     timestamptz,
    error           text,
    stats           jsonb NOT NULL DEFAULT '{}'::jsonb   -- per-step numbers: rows, checks, WAPE, ...
);

-- =====================================================================================================
-- stg: raw copies. No primary keys on purpose: duplicates must be visible so validation can catch them.
-- Each row carries its batch_id; re-running a batch deletes that batch and copies it again.
-- =====================================================================================================

CREATE TABLE IF NOT EXISTS stg.orders (
    batch_id text NOT NULL, order_id text, customer_id text, store_id text, product_id text,
    quantity int, unit_price numeric(12,2), discount_pct numeric(5,2), total_amount numeric(12,2),
    channel text, status text, ordered_at timestamptz, loaded_at timestamptz
);
CREATE INDEX IF NOT EXISTS orders_batch_idx ON stg.orders (batch_id);

CREATE TABLE IF NOT EXISTS stg.payments (
    batch_id text NOT NULL, payment_id text, order_id text, payment_method text, amount numeric(12,2),
    currency text, payment_status text, paid_at timestamptz, loaded_at timestamptz
);
CREATE INDEX IF NOT EXISTS payments_batch_idx ON stg.payments (batch_id);

-- Only non-personal columns. Names, e-mail, phone, gender and birth date never leave the source.
CREATE TABLE IF NOT EXISTS stg.customers (
    batch_id text NOT NULL, customer_id text, city text, segment text,
    created_at timestamptz, loaded_at timestamptz
);
CREATE INDEX IF NOT EXISTS customers_batch_idx ON stg.customers (batch_id);

CREATE TABLE IF NOT EXISTS stg.products (
    batch_id text NOT NULL, product_id text, sku text, product_name text, category text, brand text,
    unit_price numeric(12,2), cost_price numeric(12,2), is_active boolean, loaded_at timestamptz
);
CREATE INDEX IF NOT EXISTS products_batch_idx ON stg.products (batch_id);

CREATE TABLE IF NOT EXISTS stg.stores (
    batch_id text NOT NULL, store_id text, store_name text, city text, store_type text,
    opened_date date, loaded_at timestamptz
);
CREATE INDEX IF NOT EXISTS stores_batch_idx ON stg.stores (batch_id);

-- The producer's own log of what it loaded, for the same arrival window: used to reconcile counts.
CREATE TABLE IF NOT EXISTS stg.load_audit (
    batch_id text NOT NULL, id bigint, dag_run_id text, dataset text, window_start timestamptz,
    window_end timestamptz, row_count int, rejected_count int, loaded_at timestamptz
);
CREATE INDEX IF NOT EXISTS load_audit_batch_idx ON stg.load_audit (batch_id);

-- =====================================================================================================
-- core: one row per business key. Loaded with INSERT ... ON CONFLICT DO UPDATE (upsert), so a row that
-- is sent again updates the existing one instead of creating a duplicate.
-- =====================================================================================================

CREATE TABLE IF NOT EXISTS core.stores (
    store_id text PRIMARY KEY, store_name text NOT NULL, city text NOT NULL, store_type text NOT NULL,
    opened_date date, loaded_at timestamptz NOT NULL, batch_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS core.products (
    product_id text PRIMARY KEY, sku text NOT NULL, product_name text NOT NULL, category text NOT NULL,
    brand text NOT NULL, unit_price numeric(12,2) NOT NULL, cost_price numeric(12,2) NOT NULL,
    is_active boolean NOT NULL, loaded_at timestamptz NOT NULL, batch_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS core.customers (
    customer_id text PRIMARY KEY, city text, segment text NOT NULL, created_at timestamptz NOT NULL,
    loaded_at timestamptz NOT NULL, batch_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS core.orders (
    order_id      text PRIMARY KEY,
    customer_id   text NOT NULL,
    store_id      text NOT NULL REFERENCES core.stores,
    product_id    text NOT NULL REFERENCES core.products,
    quantity      int NOT NULL CHECK (quantity BETWEEN 1 AND 5),
    unit_price    numeric(12,2) NOT NULL CHECK (unit_price >= 0),
    discount_pct  numeric(5,2) NOT NULL,
    total_amount  numeric(12,2) NOT NULL CHECK (total_amount >= 0),
    channel       text NOT NULL,
    status        text NOT NULL CHECK (status IN ('completed', 'cancelled', 'returned')),
    ordered_at    timestamptz NOT NULL,
    -- The business day: local date in Tashkent. A generated column is computed by the database itself,
    -- so it can never disagree with ordered_at.
    business_date date GENERATED ALWAYS AS ((ordered_at AT TIME ZONE 'Asia/Tashkent')::date) STORED,
    loaded_at     timestamptz NOT NULL,     -- when the row arrived in the SOURCE (its arrival time)
    batch_id      text NOT NULL             -- the batch that wrote this version of the row
);
CREATE INDEX IF NOT EXISTS orders_business_date_idx ON core.orders (business_date);

CREATE TABLE IF NOT EXISTS core.payments (
    payment_id     text PRIMARY KEY,
    order_id       text NOT NULL REFERENCES core.orders,
    payment_method text NOT NULL,
    amount         numeric(12,2) NOT NULL CHECK (amount >= 0),
    currency       text NOT NULL,
    payment_status text NOT NULL,
    paid_at        timestamptz NOT NULL,
    loaded_at      timestamptz NOT NULL,
    batch_id       text NOT NULL
);

-- =====================================================================================================
-- mart: what the model and the analysts read
-- =====================================================================================================

-- Every store x category x business day, with 0 when nothing sold (a missing row would hide a real zero).
CREATE TABLE IF NOT EXISTS mart.daily_sales (
    store_id          text NOT NULL,
    category          text NOT NULL,
    business_date     date NOT NULL,
    qty_completed     int NOT NULL,          -- the forecast target
    qty_cancelled     int NOT NULL,          -- kept for analysis, not part of the target
    qty_returned      int NOT NULL,
    lines_completed   int NOT NULL,
    revenue_completed numeric(14,2) NOT NULL,
    PRIMARY KEY (store_id, category, business_date)
);

-- One row per series and day, for history AND for the next 7 days (is_future = true, target NULL).
-- All lags are >= 7 days, so every feature of a future day is already known on the forecast day.
CREATE TABLE IF NOT EXISTS mart.features (
    store_id         text NOT NULL,
    category         text NOT NULL,
    business_date    date NOT NULL,
    is_future        boolean NOT NULL,
    target           int,                    -- qty_completed; NULL for future days
    store_type       text NOT NULL,
    city             text NOT NULL,
    dow              smallint NOT NULL,      -- ISO day of week: 1 = Monday ... 7 = Sunday
    is_weekend       boolean NOT NULL,
    day_of_month     smallint NOT NULL,
    lag_7            int,                    -- sales 7 days earlier (same weekday last week)
    lag_14           int,
    lag_21           int,
    lag_28           int,
    mean_7_lag7      double precision,       -- mean of the 7 days ending 7 days earlier
    mean_28_lag7     double precision,       -- mean of the 28 days ending 7 days earlier
    same_dow_mean_4w double precision,       -- mean of lag_7, lag_14, lag_21, lag_28
    cancel_share_28_lag7 double precision,   -- cancelled / (completed + cancelled) over those 28 days
    PRIMARY KEY (store_id, category, business_date)
);

-- =====================================================================================================
-- ml
-- =====================================================================================================

-- origin_date = the last complete business day when the forecast was made; horizon 1..7 days after it.
CREATE TABLE IF NOT EXISTS ml.forecasts (
    origin_date   date NOT NULL,
    store_id      text NOT NULL,
    category      text NOT NULL,
    target_date   date NOT NULL,
    horizon       smallint NOT NULL,
    yhat          double precision NOT NULL,
    batch_id      text NOT NULL,
    run_id        text NOT NULL,
    mlflow_run_id text,
    PRIMARY KEY (origin_date, store_id, category, target_date)
);

-- One row per trained model (per forecast origin).
CREATE TABLE IF NOT EXISTS ml.training_runs (
    origin_date    date PRIMARY KEY,
    batch_id       text NOT NULL,
    run_id         text NOT NULL,
    mlflow_run_id  text,
    train_from     date NOT NULL,
    train_to       date NOT NULL,
    train_rows     int NOT NULL,
    num_rounds     int NOT NULL,
    params         jsonb NOT NULL,
    features       jsonb NOT NULL,
    train_wape     double precision,          -- in-sample, only a sanity check
    feature_importance jsonb
);

-- Each forecast next to what really happened (filled once all 7 target days are in the mart).
CREATE TABLE IF NOT EXISTS ml.forecast_vs_actual (
    origin_date  date NOT NULL,
    store_id     text NOT NULL,
    category     text NOT NULL,
    target_date  date NOT NULL,
    horizon      smallint NOT NULL,
    yhat         double precision NOT NULL,
    actual       int NOT NULL,
    naive_lag7   int,                          -- baseline: "same weekday last week"
    PRIMARY KEY (origin_date, store_id, category, target_date)
);

-- WAPE = sum|forecast - actual| / sum(actual).  bias = (sum forecast - sum actual) / sum(actual).
-- scope = 'ALL' or one category.
CREATE TABLE IF NOT EXISTS ml.forecast_accuracy (
    origin_date   date NOT NULL,
    scope         text NOT NULL,
    n_rows        int NOT NULL,
    sum_actual    double precision NOT NULL,
    sum_forecast  double precision NOT NULL,
    wape          double precision,
    bias          double precision,
    wape_naive    double precision,
    PRIMARY KEY (origin_date, scope)
);
