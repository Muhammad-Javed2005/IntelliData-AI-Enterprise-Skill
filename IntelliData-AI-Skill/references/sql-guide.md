# Local DuckDB SQL Engine Guide

## 1. Registered Table Naming

- When passing a single file (`--file sales.csv`), the dataset is registered as table **`data`**.
- When passing multiple files, specify explicit aliases:
  ```bash
  python scripts/sql_engine.py \
    --file orders=data/orders.csv \
    --file customers=data/customers.xlsx \
    --query "SELECT c.segment, COUNT(*) AS orders, ROUND(SUM(o.amount), 2) AS revenue FROM orders o JOIN customers c ON o.customer_id = c.customer_id GROUP BY c.segment ORDER BY revenue DESC" \
    --root .
  ```

## 2. Supported Read-Only SQL Features

- Single `SELECT` statements and `WITH` Common Table Expressions (CTEs).
- Joins (`INNER`, `LEFT`, `RIGHT`, `FULL`), `GROUP BY`, `HAVING`, `ORDER BY`, `LIMIT`, subqueries, `CASE WHEN`, and DuckDB analytical/window functions (`ROW_NUMBER()`, `RANK()`, `SUM(...) OVER (...)`).

## 3. Security Rules Enforced Automatically

- **Blocked Statements**: `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `ATTACH`, `DETACH`, `COPY`, `EXPORT`, `IMPORT`, `PRAGMA`, `INSTALL`, `LOAD`, `SET`, `USE`, `VACUUM`, `MERGE`, `TRUNCATE`, `GRANT`, `REVOKE`, `CALL`, `EXEC` (`SELECT REPLACE(...)` string functions remain allowed).
- **Blocked Functions & System Catalogs**: `read_csv`, `read_csv_auto`, `read_csv_objects`, `sniff_csv`, `read_parquet`, `read_json`, `read_json_objects`, `glob`, `ls`, `load_extension`, `install_extension`, `duckdb_secrets`, `duckdb_settings`, `sqlite_master`, `sqlite_schema`, `http_get`, `http_post`, `sleep`, `pg_sleep`, `load_file`, `xp_cmdshell`.
- **Row Cap, Timeout & Fallback**: Unbounded queries are automatically wrapped with `LIMIT 10000` (configurable via `--max-rows`), aborted if execution exceeds `--timeout` (default `15.0s`), and fall back to read-only in-memory SQLite (`PRAGMA query_only = ON`) if `duckdb` or `pandas` is not installed.
