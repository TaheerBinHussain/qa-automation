#!/bin/sh
# Runs once, when the Postgres volume is created. Tests get their own role and database:
# the role owns only qa_test and cannot even connect to the real database (qa).
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<SQL
CREATE ROLE qa_test_runner LOGIN PASSWORD '${QA_TEST_DB_PASSWORD:-qa_test_runner}' NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE DATABASE qa_test OWNER qa_test_runner;
REVOKE CONNECT ON DATABASE qa FROM PUBLIC;
SQL
