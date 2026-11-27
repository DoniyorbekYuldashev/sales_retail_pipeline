#!/bin/bash
# Runs once, when the warehouse volume is created: adds the database that pytest wipes and refills.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -c "CREATE DATABASE \"${DW_TEST_NAME:-sales_dw_test}\" OWNER \"$POSTGRES_USER\""
