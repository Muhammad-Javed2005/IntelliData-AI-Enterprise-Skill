"""Read-only analytical SQL engine powered by DuckDB (with safe SQLite fallback).

Enforces defense-in-depth SQL security:
1. Quote-aware comment stripping.
2. AST-level validation via sqlglot (with structural fallback) rejecting DDL/DML/admin statements.
3. Blocking arbitrary filesystem/network table functions (read_csv, read_parquet, httpfs, etc.).
4. Table registration confined exclusively to pre-validated local datasets.
5. Row limits, execution timeouts, and formula-safe exports.

CLI usage:
    python scripts/sql_engine.py --file sales.csv --query "SELECT region, SUM(revenue) AS total FROM data GROUP BY region"
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any

from clean_data import export_records
from common import (
    DEFAULT_QUERY_TIMEOUT_SEC,
    DEFAULT_SQL_MAX_ROWS,
    SecurityError,
    ValidationError,
    WorkspacePolicy,
    get_logger,
    resolve_safe_output_path,
    write_json_stdout,
)
from inspect_data import LoadedDataset, _try_float, load_dataset

LOGGER = get_logger("intellidata.sql")

FORBIDDEN_STATEMENT_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|DETACH|COPY|EXPORT|IMPORT|"
    r"INSTALL|LOAD|PRAGMA|CALL|EXEC|EXECUTE|VACUUM|REINDEX|MERGE|TRUNCATE|"
    r"GRANT|REVOKE|INTO\s+OUTFILE|INTO\s+DUMPFILE)\b|^\s*(SET|USE)\b",
    re.IGNORECASE,
)

BLOCKED_FUNCTIONS = {
    "read_csv",
    "read_csv_auto",
    "read_csv_objects",
    "sniff_csv",
    "read_parquet",
    "read_json",
    "read_json_auto",
    "read_json_objects",
    "read_ndjson",
    "read_xlsx",
    "read_text",
    "read_blob",
    "glob",
    "ls",
    "parquet_scan",
    "sqlite_attach",
    "postgres_attach",
    "mysql_attach",
    "load_extension",
    "install_extension",
    "duckdb_secrets",
    "duckdb_settings",
    "duckdb_extensions",
    "duckdb_databases",
    "duckdb_tables",
    "pragma_version",
    "pragma_database_list",
    "sqlite_master",
    "sqlite_schema",
    "query_table",
    "http_get",
    "http_post",
    "sleep",
    "pg_sleep",
    "benchmark",
    "waitfor",
    "load_file",
    "xp_cmdshell",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "lo_import",
    "lo_export",
    "getenv",
    "current_setting",
}


def strip_sql_comments(sql: str) -> str:
    """Quote-aware SQL comment stripper preventing comment-hidden multi-statements."""
    out: list[str] = []
    i = 0
    n = len(sql)
    in_single = False
    in_double = False
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if not in_single and not in_double:
            if ch == "-" and nxt == "-":
                while i < n and sql[i] != "\n":
                    i += 1
                out.append(" ")
                continue
            if ch == "/" and nxt == "*":
                i += 2
                while i < n - 1 and not (sql[i] == "*" and sql[i + 1] == "/"):
                    i += 1
                i += 2
                out.append(" ")
                continue
            if ch == "#":
                while i < n and sql[i] != "\n":
                    i += 1
                out.append(" ")
                continue
        if ch == "'" and not in_double:
            if in_single and nxt == "'":
                out.append("''")
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            if in_double and nxt == '"':
                out.append('""')
                i += 2
                continue
            in_double = not in_double
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_string_literals(sql: str) -> str:
    """Replace quoted string literals with empty placeholders before keyword scanning."""
    out: list[str] = []
    i = 0
    n = len(sql)
    in_single = False
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "'":
            if in_single and nxt == "'":
                i += 2
                continue
            in_single = not in_single
            out.append("'")
            i += 1
            continue
        if not in_single:
            out.append(ch)
        i += 1
    return "".join(out)


def _classify_sql_limit(limit_node: Any) -> tuple[str, int | None]:
    """Inspect a sqlglot AST LIMIT/FETCH clause safely without regex guessing."""
    from sqlglot import exp

    if limit_node is None:
        return "none", None

    if isinstance(limit_node, exp.Limit):
        lim_expr = limit_node.args.get("expression")
        if isinstance(lim_expr, exp.Literal) and not lim_expr.is_string:
            raw_txt = str(lim_expr.this).strip()
            if raw_txt.isdigit():
                return "int", int(raw_txt)
        if isinstance(lim_expr, (exp.Neg, exp.Var, exp.Null)):
            return "unbounded", None
        return "dynamic", None

    if isinstance(limit_node, exp.Fetch):
        opts = limit_node.args.get("limit_options")
        is_percent = bool(opts and opts.args.get("percent"))
        cnt = limit_node.args.get("count")
        if not is_percent and isinstance(cnt, exp.Literal) and not cnt.is_string:
            raw_txt = str(cnt.this).strip()
            if raw_txt.isdigit():
                return "fetch_int", int(raw_txt)
        return "dynamic", None

    return "dynamic", None


def validate_read_only_sql(sql: str, max_rows: int = DEFAULT_SQL_MAX_ROWS) -> dict[str, Any]:
    """Validate SQL using AST parsing (sqlglot) + structural read-only security rules."""
    if not isinstance(max_rows, int) or isinstance(max_rows, bool) or max_rows < 1:
        raise ValidationError("max_rows must be a positive integer.")

    if not sql or not sql.strip():
        raise ValidationError("SQL query cannot be empty.")

    stripped = strip_sql_comments(sql).strip()
    if stripped.endswith(";"):
        stripped = stripped[:-1].strip()
    if not stripped:
        raise ValidationError("SQL query contains only comments.")

    unquoted = _strip_string_literals(stripped)
    if ";" in unquoted:
        raise SecurityError("Multiple SQL statements (semicolon stacking) are blocked.")

    if FORBIDDEN_STATEMENT_KEYWORDS.search(unquoted):
        raise SecurityError("Blocked SQL operation: only read-only SELECT/WITH queries are permitted.")

    referenced_tables: list[str] = []
    safe_max_rows = int(max_rows)
    bounded_sql: str
    limit_applied: int | None

    try:
        import sqlglot
        from sqlglot import exp

        parsed_list = sqlglot.parse(stripped, read="duckdb")
        if len(parsed_list) != 1 or parsed_list[0] is None:
            raise SecurityError("Only a single SELECT statement is allowed.")
        ast_tree = parsed_list[0]
        if not isinstance(ast_tree, (exp.Select, exp.Union, exp.Subquery)):
            raise SecurityError(
                f"Read-only SQL policy blocks statement type '{type(ast_tree).__name__}'. Only SELECT queries are allowed."
            )

        # Inspect every node in the AST for dangerous functions or forbidden commands
        for node in ast_tree.walk():
            if isinstance(
                node,
                (
                    exp.Insert,
                    exp.Update,
                    exp.Delete,
                    exp.Drop,
                    exp.Create,
                    exp.Alter,
                    exp.Command,
                    exp.Set,
                    exp.Use,
                    exp.Pragma,
                    exp.Attach,
                    exp.Detach,
                    exp.Copy,
                ),
            ):
                raise SecurityError(f"Blocked AST node: {type(node).__name__}.")
            if isinstance(node, exp.Anonymous):
                fn_name = (node.name or "").lower()
                if fn_name in BLOCKED_FUNCTIONS:
                    raise SecurityError(f"Blocked SQL function '{fn_name}' for filesystem/execution safety.")
            if isinstance(node, exp.Func):
                fn_name = node.sql_name().lower()
                if fn_name in BLOCKED_FUNCTIONS:
                    raise SecurityError(f"Blocked SQL function '{fn_name}' for filesystem/execution safety.")
            if isinstance(node, exp.Table):
                t_name = node.name
                t_low = (t_name or "").lower()
                if t_low in BLOCKED_FUNCTIONS or t_low.startswith(("sqlite_", "duckdb_", "pragma_")):
                    raise SecurityError(f"Blocked system table reference '{t_name}'.")
                if t_name and t_name not in referenced_tables:
                    referenced_tables.append(t_name)

        # Enforce max_rows as a hard upper bound on the top-level query AST while preserving OFFSET
        limit_kind, limit_val = _classify_sql_limit(ast_tree.args.get("limit"))
        if limit_kind in {"int", "fetch_int"} and limit_val is not None and limit_val <= safe_max_rows:
            bounded_sql = stripped if limit_kind == "int" else ast_tree.sql(dialect="duckdb")
            limit_applied = None
        elif limit_kind in {"none", "unbounded", "int", "fetch_int"}:
            ast_tree.set("limit", exp.Limit(expression=exp.Literal.number(safe_max_rows)))
            bounded_sql = ast_tree.sql(dialect="duckdb")
            limit_applied = safe_max_rows
        else:
            bounded_sql = f"SELECT * FROM ({stripped}) AS _intellidata_sub LIMIT {safe_max_rows}"
            limit_applied = safe_max_rows
    except ImportError:
        # Strict fallback when sqlglot is absent
        first_word = unquoted.lstrip("( ").split(None, 1)[0].upper() if unquoted.strip() else ""
        if first_word not in {"SELECT", "WITH"}:
            raise SecurityError("Only SELECT or WITH queries are permitted.")
        for fn in BLOCKED_FUNCTIONS:
            if re.search(rf"\b{re.escape(fn)}\s*\(", unquoted, re.IGNORECASE):
                raise SecurityError(f"Blocked SQL function '{fn}'.")
        if re.search(r"\b(sqlite_master|sqlite_schema|sqlite_temp_master|sqlite_temp_schema|duckdb_\w+|pragma_\w+)\b", unquoted, re.IGNORECASE):
            raise SecurityError("Blocked system catalog table reference.")
        bounded_sql = f"SELECT * FROM ({stripped}) AS _intellidata_sub LIMIT {safe_max_rows}"
        limit_applied = safe_max_rows

    return {
        "valid": True,
        "normalized_sql": bounded_sql,
        "original_sql": stripped,
        "sql_hash": hashlib.sha256(stripped.encode("utf-8")).hexdigest()[:16],
        "referenced_tables": referenced_tables,
        "limit_applied": limit_applied,
    }


def _infer_sql_value(val: Any) -> Any:
    if isinstance(val, (int, float, bool)) or val is None:
        return val
    num = _try_float(val)
    if num is not None:
        text = str(val).strip()
        if num.is_integer() and "." not in text and not text.startswith("0") or text == "0":
            return int(num)
        return num
    return str(val)


def _execute_with_duckdb(
    datasets: dict[str, LoadedDataset],
    bounded_sql: str,
    timeout_sec: float,
    max_rows: int = DEFAULT_SQL_MAX_ROWS,
) -> tuple[list[str], list[dict[str, Any]], str]:
    import duckdb
    import pandas as pd

    con = duckdb.connect(database=":memory:")
    timer: threading.Timer | None = None
    timed_out = False

    def _interrupt() -> None:
        nonlocal timed_out
        timed_out = True
        try:
            con.interrupt()
        except Exception:
            pass

    try:
        # Harden DuckDB local session: disable external access & community extensions
        con.execute("SET enable_external_access = false;")
        con.execute("SET lock_configuration = true;")

        for alias, ds in datasets.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
                raise ValidationError(f"Invalid SQL table alias '{alias}'.")
            typed_rows = [{c: _infer_sql_value(r.get(c)) for c in ds.columns} for r in ds.rows]
            df = pd.DataFrame(typed_rows, columns=ds.columns)
            con.register(alias, df)

        timer = threading.Timer(timeout_sec, _interrupt)
        timer.start()
        cursor = con.execute(bounded_sql)
        cols = [desc[0] for desc in (cursor.description or [])]
        raw_rows = cursor.fetchmany(int(max_rows))
        records = [{cols[i]: row[i] for i in range(len(cols))} for row in raw_rows]
        return cols, records, "duckdb"
    except Exception as exc:
        if timed_out:
            raise TimeoutError(f"SQL query exceeded timeout of {timeout_sec:.1f}s.") from exc
        raise ValidationError(f"SQL execution failed: {exc}") from exc
    finally:
        if timer:
            timer.cancel()
        con.close()


def _execute_with_sqlite_fallback(
    datasets: dict[str, LoadedDataset],
    bounded_sql: str,
    timeout_sec: float,
    max_rows: int = DEFAULT_SQL_MAX_ROWS,
) -> tuple[list[str], list[dict[str, Any]], str]:
    """Read-only in-memory SQLite analytical fallback when DuckDB is not installed."""
    con = sqlite3.connect(":memory:", check_same_thread=False)
    timed_out = False
    timer = threading.Timer(timeout_sec, lambda: (_set_timeout(), con.interrupt()))

    def _set_timeout() -> None:
        nonlocal timed_out
        timed_out = True

    try:
        con.execute("PRAGMA query_only = OFF;")
        for alias, ds in datasets.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
                raise ValidationError(f"Invalid SQL table alias '{alias}'.")
            col_defs: list[str] = []
            for c in ds.columns:
                safe_c = c.replace('"', '""')
                sample = [_infer_sql_value(r.get(c)) for r in ds.rows[:100] if r.get(c) is not None]
                if sample and all(isinstance(v, int) and not isinstance(v, bool) for v in sample):
                    ctype = "INTEGER"
                elif sample and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in sample):
                    ctype = "REAL"
                else:
                    ctype = "TEXT"
                col_defs.append(f'"{safe_c}" {ctype}')
            con.execute(f'CREATE TABLE "{alias}" ({", ".join(col_defs)})')
            placeholders = ", ".join(["?"] * len(ds.columns))
            col_list = ", ".join(f'"{c.replace(chr(34), chr(34)*2)}"' for c in ds.columns)
            values_batch = [
                tuple(_infer_sql_value(r.get(c)) for c in ds.columns)
                for r in ds.rows
            ]
            if values_batch:
                con.executemany(f'INSERT INTO "{alias}" ({col_list}) VALUES ({placeholders})', values_batch)

        con.execute("PRAGMA query_only = ON;")
        timer.start()
        cur = con.execute(bounded_sql)
        cols = [d[0] for d in (cur.description or [])]
        raw_rows = cur.fetchmany(int(max_rows))
        records = [{cols[i]: row[i] for i in range(len(cols))} for row in raw_rows]
        return cols, records, "sqlite_fallback"
    except Exception as exc:
        if timed_out:
            raise TimeoutError(f"SQL query exceeded timeout of {timeout_sec:.1f}s.") from exc
        raise ValidationError(f"SQL execution failed: {exc}") from exc
    finally:
        timer.cancel()
        con.close()


def execute_sql_query(
    datasets: dict[str, LoadedDataset],
    sql: str,
    *,
    max_rows: int = DEFAULT_SQL_MAX_ROWS,
    timeout_sec: float = DEFAULT_QUERY_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Validate and execute a read-only SQL query across registered local datasets."""
    validation = validate_read_only_sql(sql, max_rows=max_rows)
    allowed_tables = set(datasets.keys())
    for ref in validation["referenced_tables"]:
        # Allow CTE names that aren't in datasets; actual unknown tables fail cleanly during execution
        _ = ref

    try:
        cols, rows, engine = _execute_with_duckdb(
            datasets, validation["normalized_sql"], timeout_sec, max_rows=max_rows
        )
    except ImportError:
        cols, rows, engine = _execute_with_sqlite_fallback(
            datasets, validation["normalized_sql"], timeout_sec, max_rows=max_rows
        )

    return {
        "engine": engine,
        "sql_hash": validation["sql_hash"],
        "registered_tables": sorted(allowed_tables),
        "row_count": len(rows),
        "columns": cols,
        "rows": rows,
        "limit_applied": validation["limit_applied"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Execute read-only analytical SQL on local datasets.")
    parser.add_argument(
        "--file",
        action="append",
        required=True,
        help="Dataset file path (optionally alias=path/to/file.csv). Repeat for multi-dataset joins.",
    )
    parser.add_argument("--sheet", default=None, help="Worksheet name for single XLSX input.")
    parser.add_argument("--query", required=True, help="Read-only SELECT SQL query.")
    parser.add_argument("--max-rows", type=int, default=DEFAULT_SQL_MAX_ROWS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_QUERY_TIMEOUT_SEC)
    parser.add_argument("--output", default=None, help="Optional export path (.csv, .json, .xlsx).")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--root", default=None)
    args = parser.parse_args(argv)

    try:
        policy = WorkspacePolicy.from_paths(allowed_root=args.root)
        datasets: dict[str, LoadedDataset] = {}
        for idx, spec in enumerate(args.file):
            if "=" in spec and not Path(spec).exists():
                alias, fpath = spec.split("=", 1)
            else:
                alias = "data" if idx == 0 else f"data_{idx + 1}"
                fpath = spec
            datasets[alias.strip()] = load_dataset(fpath.strip(), policy=policy, sheet_name=args.sheet if idx == 0 else None)

        result = execute_sql_query(datasets, args.query, max_rows=args.max_rows, timeout_sec=args.timeout)
        if args.output:
            out_path = resolve_safe_output_path(args.output, policy=policy, overwrite=args.overwrite)
            export_records(result["columns"], result["rows"], out_path, neutralize_formulas=True)
            result["exported_to"] = str(out_path)
        write_json_stdout(result)
        return 0
    except Exception as exc:
        LOGGER.error("SQL engine error: %s", exc)
        write_json_stdout({"error": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
