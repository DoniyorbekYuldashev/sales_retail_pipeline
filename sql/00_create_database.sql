-- One-time setup of the local warehouse. Run it yourself as the Postgres superuser:
--
--   & "D:\Programmes\PostgreSQL\16\bin\psql.exe" -U postgres -h localhost -f sql\00_create_database.sql
--
-- What it does:
--   1. creates the login role  sales_dw_user  (psql asks you for its password twice, hidden;
--      \password hashes it on your side, so the plain password never travels to the server or a log)
--   2. creates the database  sales_dw       (the warehouse the pipeline writes to)
--   3. creates the database  sales_dw_test  (a throw-away copy that pytest wipes and refills)
-- Both databases are owned by sales_dw_user, so the pipeline can create its own schemas there
-- without any superuser rights. Running the script again is safe: existing objects are skipped
-- (it only asks for the password again).

\set ON_ERROR_STOP on

SELECT 'CREATE ROLE sales_dw_user LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_dw_user') \gexec

\echo 'Type a new password for sales_dw_user (it goes into DW_PASSWORD in your .env):'
\password sales_dw_user

SELECT 'CREATE DATABASE sales_dw OWNER sales_dw_user'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'sales_dw') \gexec

SELECT 'CREATE DATABASE sales_dw_test OWNER sales_dw_user'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'sales_dw_test') \gexec

\echo 'Done: role sales_dw_user, databases sales_dw and sales_dw_test.'
