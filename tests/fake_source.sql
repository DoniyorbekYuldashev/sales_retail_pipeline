-- A tiny, deterministic stand-in for the real `sales` source, built inside the TEST database.
-- Same tables and columns as the real one (including the personal customer columns, so the tests can
-- prove they are never copied). orders has NO primary key here on purpose: the tests insert duplicates.
--
-- Shape: 3 stores x 4 products (2 categories), an order line every 4 hours per store x product
-- (about half kept, more on weekends), Oct 12 -> Nov 22 2026. Each row "arrives" (loaded_at) at the next
-- full hour + 5 s, like the real hourly loader; load_audit has one row per dataset per load.

DROP SCHEMA IF EXISTS src_test CASCADE;
CREATE SCHEMA src_test;

CREATE TABLE src_test.stores (
    store_id text PRIMARY KEY, store_name text NOT NULL, city text NOT NULL, store_type text NOT NULL,
    opened_date date, loaded_at timestamptz NOT NULL
);
INSERT INTO src_test.stores VALUES
    ('S1', 'Store One', 'Tashkent', 'mall', '2020-01-01', '2026-11-26 12:00+00'),
    ('S2', 'Store Two', 'Samarkand', 'street', '2021-06-01', '2026-11-26 12:00+00'),
    ('S3', 'Online', 'Tashkent', 'online', '2022-03-01', '2026-11-26 12:00+00');

CREATE TABLE src_test.products (
    product_id text PRIMARY KEY, sku text NOT NULL, product_name text NOT NULL, category text NOT NULL,
    brand text NOT NULL, unit_price numeric(12,2) NOT NULL, cost_price numeric(12,2) NOT NULL,
    is_active boolean NOT NULL, loaded_at timestamptz NOT NULL
);
INSERT INTO src_test.products VALUES
    ('P1', 'SKU-1', 'Shirt', 'Clothing', 'B1', 10.00, 6.00, true, '2026-11-26 12:00+00'),
    ('P2', 'SKU-2', 'Jeans', 'Clothing', 'B1', 25.00, 15.00, true, '2026-11-26 12:00+00'),
    ('P3', 'SKU-3', 'Phone', 'Electronics', 'B2', 200.00, 150.00, true, '2026-11-26 12:00+00'),
    ('P4', 'SKU-4', 'Cable', 'Electronics', 'B2', 5.00, 2.00, true, '2026-11-26 12:00+00');

CREATE TABLE src_test.customers (
    customer_id text PRIMARY KEY, first_name text NOT NULL, last_name text NOT NULL, email text NOT NULL,
    phone text, gender text, birth_date date, city text, segment text NOT NULL,
    created_at timestamptz NOT NULL, loaded_at timestamptz NOT NULL
);
INSERT INTO src_test.customers
SELECT 'C' || lpad(i::text, 2, '0'), 'First' || i, 'Last' || i, 'c' || i || '@example.com', '+998000000' || i,
       'f', date '1990-01-01' + i, 'Tashkent', 'regular', '2026-10-01 00:00+00', '2026-10-12 01:00:05+00'
FROM generate_series(1, 10) i;

CREATE TABLE src_test.orders (
    order_id text NOT NULL, customer_id text NOT NULL, store_id text NOT NULL, product_id text NOT NULL,
    quantity int NOT NULL, unit_price numeric(12,2) NOT NULL, discount_pct numeric(5,2) NOT NULL,
    total_amount numeric(12,2) NOT NULL, channel text NOT NULL, status text NOT NULL,
    ordered_at timestamptz NOT NULL, loaded_at timestamptz NOT NULL
);
INSERT INTO src_test.orders
SELECT o.order_id,
       'C' || lpad((1 + abs(o.h) % 10)::text, 2, '0'),
       o.store_id, o.product_id,
       1 + abs(o.h) % 5,
       p.unit_price, 0, (1 + abs(o.h) % 5) * p.unit_price,
       'in_store',
       CASE (abs(o.h) / 7) % 20 WHEN 0 THEN 'cancelled' WHEN 1 THEN 'returned' ELSE 'completed' END,
       o.ts,
       date_trunc('hour', o.ts) + interval '1 hour 5 seconds'
FROM (
    SELECT format('O-%s-%s-%s', s.store_id, p.product_id, to_char(t.ts, 'YYYYMMDDHH24')) AS order_id,
           s.store_id, p.product_id, t.ts + interval '17 minutes' AS ts,
           hashtext(s.store_id || p.product_id || t.ts::text)::bigint AS h
    FROM generate_series(timestamptz '2026-10-12 02:00+00', timestamptz '2026-11-22 14:00+00', interval '4 hours') t(ts)
    CROSS JOIN src_test.stores s
    CROSS JOIN src_test.products p
) o
JOIN src_test.products p USING (product_id)
WHERE abs(o.h) % 10 < CASE WHEN extract(isodow FROM o.ts AT TIME ZONE 'Asia/Tashkent') IN (6, 7) THEN 8 ELSE 5 END;

CREATE TABLE src_test.payments (
    payment_id text PRIMARY KEY, order_id text NOT NULL, payment_method text NOT NULL, amount numeric(12,2) NOT NULL,
    currency character(3) NOT NULL, payment_status text NOT NULL, paid_at timestamptz NOT NULL,
    loaded_at timestamptz NOT NULL
);
INSERT INTO src_test.payments
SELECT 'PAY-' || order_id, order_id, 'card', total_amount, 'USD', 'success', ordered_at + interval '1 minute', loaded_at
FROM src_test.orders;

CREATE TABLE src_test.load_audit (
    id bigint PRIMARY KEY, dag_run_id text NOT NULL, dataset text NOT NULL, window_start timestamptz,
    window_end timestamptz, row_count int NOT NULL, rejected_count int NOT NULL, loaded_at timestamptz NOT NULL
);
INSERT INTO src_test.load_audit
SELECT row_number() OVER (ORDER BY loaded_at, dataset), 'scheduled__' || (loaded_at - interval '1 hour 5 seconds'),
       dataset, loaded_at - interval '1 hour 5 seconds', loaded_at - interval '5 seconds', n, 0,
       loaded_at + interval '1 second'
FROM (
    SELECT 'orders' AS dataset, loaded_at, count(*) AS n FROM src_test.orders GROUP BY loaded_at
    UNION ALL SELECT 'payments', loaded_at, count(*) FROM src_test.payments GROUP BY loaded_at
    UNION ALL SELECT 'customers', loaded_at, count(*) FROM src_test.customers GROUP BY loaded_at
) a;
