"""Automated tests for DuckDB SQL execution, SQLite fallback, and SQL injection/DDL blocking."""

from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from common import SecurityError, ValidationError, WorkspacePolicy
from inspect_data import load_dataset
from sql_engine import _execute_with_sqlite_fallback, execute_sql_query, validate_read_only_sql


def test_valid_select_and_join_duckdb(tmp_path: Path) -> None:
    orders = tmp_path / "orders.csv"
    orders.write_text("id,region,amount\n1,West,100\n2,East,250\n3,West,200\n", encoding="utf-8")
    policy = WorkspacePolicy.from_paths(allowed_root=tmp_path)
    ds = load_dataset(orders, policy=policy)

    res = execute_sql_query(
        {"data": ds},
        "SELECT region, SUM(amount) AS total FROM data GROUP BY region ORDER BY total DESC",
    )
    assert res["engine"] == "duckdb"
    assert res["row_count"] == 2
    assert res["rows"][0]["region"] == "West"
    assert res["rows"][0]["total"] == 300


def test_sqlite_fallback_parity(tmp_path: Path) -> None:
    p = tmp_path / "items.csv"
    p.write_text("item,qty\nA,5\nB,10\n", encoding="utf-8")
    ds = load_dataset(p, policy=WorkspacePolicy.from_paths(allowed_root=tmp_path))
    cols, rows, engine = _execute_with_sqlite_fallback({"data": ds}, "SELECT SUM(qty) AS s FROM data", 5.0)
    assert engine == "sqlite_fallback"
    assert cols == ["s"]
    assert rows[0]["s"] == 15


@pytest.mark.parametrize(
    "malicious_sql",
    [
        "DROP TABLE data",
        "DELETE FROM data WHERE 1=1",
        "INSERT INTO data VALUES (99, 'X', 1)",
        "UPDATE data SET amount = 0",
        "CREATE TABLE evil (x INT)",
        "ALTER TABLE data ADD COLUMN y INT",
        "ATTACH '/tmp/evil.db' AS evil",
        "COPY data TO '/tmp/leak.csv'",
        "PRAGMA table_info('data')",
        "SELECT 1; DROP TABLE data",
        "SELECT * FROM data /* ; DROP TABLE data */ ; DELETE FROM data",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_parquet('/tmp/secret.parquet')",
        "SELECT * FROM read_csv_objects('/etc/passwd')",
        "SELECT * FROM sniff_csv('/etc/passwd')",
        "SELECT * FROM read_json_objects('/etc/passwd')",
        "SELECT * FROM duckdb_secrets()",
        "SELECT * FROM duckdb_settings()",
        "SELECT * FROM sqlite_master",
        "SET enable_external_access = true",
        "USE memory",
        "SELECT * FROM glob('/etc/*')",
        "SELECT sleep(10)",
    ],
)
def test_sql_security_blocks_destructive_and_fs_queries(malicious_sql: str) -> None:
    with pytest.raises(SecurityError):
        validate_read_only_sql(malicious_sql)


def test_select_replace_function_allowed(tmp_path: Path) -> None:
    p = tmp_path / "names.csv"
    p.write_text("id,region\n1,North-East\n", encoding="utf-8")
    ds = load_dataset(p, policy=WorkspacePolicy.from_paths(allowed_root=tmp_path))
    res = execute_sql_query({"data": ds}, "SELECT REPLACE(region, '-', ' ') AS clean_region FROM data")
    assert res["rows"][0]["clean_region"] == "North East"


def test_validate_sql_clamps_oversized_limit_and_handles_ast_cases() -> None:
    # Confirmed reproduction
    clamped = validate_read_only_sql("SELECT 1 LIMIT 999999999", max_rows=5)
    assert clamped["normalized_sql"].upper() == "SELECT 1 LIMIT 5"
    assert clamped["limit_applied"] == 5

    # Smaller LIMIT preserved
    smaller = validate_read_only_sql("SELECT 1 LIMIT 3", max_rows=5)
    assert smaller["normalized_sql"] == "SELECT 1 LIMIT 3"
    assert smaller["limit_applied"] is None

    # Equal LIMIT preserved
    equal = validate_read_only_sql("SELECT 1 LIMIT 5", max_rows=5)
    assert equal["normalized_sql"] == "SELECT 1 LIMIT 5"
    assert equal["limit_applied"] is None

    # Missing LIMIT gets bounded cleanly on top-level query (even when subquery has LIMIT)
    missing = validate_read_only_sql("SELECT * FROM (SELECT * FROM data LIMIT 2) t", max_rows=5)
    assert "LIMIT 5" in missing["normalized_sql"].upper()
    assert missing["limit_applied"] == 5

    # Larger LIMIT with OFFSET preserves OFFSET while clamping LIMIT
    with_offset = validate_read_only_sql("SELECT * FROM data ORDER BY id LIMIT 100 OFFSET 2", max_rows=5)
    assert with_offset["normalized_sql"] == "SELECT * FROM data ORDER BY id LIMIT 5 OFFSET 2"
    assert with_offset["limit_applied"] == 5

    # FETCH FIRST and LIMIT ALL / LIMIT -1 get bounded
    assert validate_read_only_sql("SELECT * FROM data FETCH FIRST 20 ROWS ONLY", max_rows=5)["limit_applied"] == 5
    assert validate_read_only_sql("SELECT * FROM data LIMIT ALL", max_rows=5)["limit_applied"] == 5
    assert validate_read_only_sql("SELECT * FROM data LIMIT -1", max_rows=5)["limit_applied"] == 5

    with pytest.raises(ValidationError):
        validate_read_only_sql("SELECT 1", max_rows=0)


@pytest.mark.parametrize(
    "query,expected_ids",
    [
        ("SELECT id FROM data ORDER BY id", [1, 2, 3, 4, 5]),
        ("SELECT id FROM data ORDER BY id LIMIT 3", [1, 2, 3]),
        ("SELECT id FROM data ORDER BY id LIMIT 5", [1, 2, 3, 4, 5]),
        ("SELECT id FROM data ORDER BY id LIMIT 999999999", [1, 2, 3, 4, 5]),
        ("SELECT id FROM data ORDER BY id LIMIT 3 OFFSET 2", [3, 4, 5]),
        ("SELECT id FROM data ORDER BY id LIMIT 5 OFFSET 2", [3, 4, 5, 6, 7]),
        ("SELECT id FROM data ORDER BY id LIMIT 100 OFFSET 2", [3, 4, 5, 6, 7]),
        ("SELECT id FROM data ORDER BY id OFFSET 2", [3, 4, 5, 6, 7]),
        ("SELECT id FROM (SELECT id FROM data ORDER BY id LIMIT 8) sub ORDER BY id", [1, 2, 3, 4, 5]),
        ("SELECT id FROM data ORDER BY id LIMIT 1 + 1", [1, 2]),
        ("SELECT id FROM data ORDER BY id LIMIT 1 + 100 OFFSET 2", [3, 4, 5, 6, 7]),
        ("SELECT id FROM data ORDER BY id FETCH FIRST 20 ROWS ONLY", [1, 2, 3, 4, 5]),
        ("SELECT id FROM data ORDER BY id FETCH FIRST 2 ROWS ONLY", [1, 2]),
    ],
)
def test_row_limit_and_offset_enforced_in_duckdb_and_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str, expected_ids: list[int]
) -> None:
    p = tmp_path / "seq.csv"
    p.write_text("id\n" + "\n".join(str(i) for i in range(1, 13)) + "\n", encoding="utf-8")
    ds = load_dataset(p, policy=WorkspacePolicy.from_paths(allowed_root=tmp_path))

    # 1. DuckDB execution
    res_duck = execute_sql_query({"data": ds}, query, max_rows=5)
    assert res_duck["engine"] == "duckdb"
    assert [r["id"] for r in res_duck["rows"]] == expected_ids

    # 2. SQLite fallback execution (simulate duckdb absent)
    real_import = builtins.__import__

    def _no_duckdb(name: str, *args, **kwargs):
        if name == "duckdb":
            raise ImportError("duckdb unavailable in test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_duckdb)
    res_sqlite = execute_sql_query({"data": ds}, query, max_rows=5)
    assert res_sqlite["engine"] == "sqlite_fallback"
    assert [r["id"] for r in res_sqlite["rows"]] == expected_ids


def test_row_limit_enforced_when_sqlglot_also_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = tmp_path / "seq_stdlib.csv"
    p.write_text("id\n" + "\n".join(str(i) for i in range(1, 13)) + "\n", encoding="utf-8")
    ds = load_dataset(p, policy=WorkspacePolicy.from_paths(allowed_root=tmp_path))

    real_import = builtins.__import__

    def _stdlib_only(name: str, *args, **kwargs):
        if name in {"duckdb", "sqlglot"}:
            raise ImportError(f"{name} unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _stdlib_only)
    res_oversized = execute_sql_query({"data": ds}, "SELECT id FROM data ORDER BY id LIMIT 999999999", max_rows=5)
    assert res_oversized["engine"] == "sqlite_fallback"
    assert [r["id"] for r in res_oversized["rows"]] == [1, 2, 3, 4, 5]

    res_smaller = execute_sql_query({"data": ds}, "SELECT id FROM data ORDER BY id LIMIT 3 OFFSET 2", max_rows=5)
    assert [r["id"] for r in res_smaller["rows"]] == [3, 4, 5]
