"""Automated tests for non-destructive data cleaning, safe transforms, joins, and schema validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from clean_data import clean_dataset
from common import ValidationError, WorkspacePolicy
from inspect_data import load_dataset
from transform_data import (
    SafeExpressionParser,
    apply_transform_plan,
    compare_datasets,
    validate_schema,
)


def test_cleaning_imputation_dedup_and_dates(tmp_path: Path) -> None:
    p = tmp_path / "dirty.csv"
    p.write_text(
        "id,name,joined,score\n"
        "1,  Alice ,01/15/2026,10\n"
        "1,  Alice ,01/15/2026,10\n"
        "2,Bob,2026-02-20,\n"
        "3,Charlie,2026/03/05,30\n",
        encoding="utf-8",
    )
    policy = WorkspacePolicy.from_paths(allowed_root=tmp_path)
    ds = load_dataset(p, policy=policy)
    cleaned, summary = clean_dataset(
        ds,
        trim_whitespace=True,
        drop_duplicates=True,
        missing_strategy="fill_median",
        missing_columns=["score"],
        normalize_dates=["joined"],
    )
    assert summary["duplicates_removed"] == 1
    assert len(cleaned.rows) == 3
    assert cleaned.rows[0]["name"] == "Alice"
    assert cleaned.rows[0]["joined"] == "2026-01-15"
    assert cleaned.rows[1]["score"] == 20.0


def test_transform_ir_filter_derive_groupby_and_join(tmp_path: Path) -> None:
    orders = tmp_path / "orders.csv"
    orders.write_text("order_id,cust_id,qty,price\n1,C1,2,50\n2,C2,1,20\n3,C1,3,40\n", encoding="utf-8")
    customers = tmp_path / "customers.csv"
    customers.write_text("cust_id,tier\nC1,Enterprise\nC2,Starter\n", encoding="utf-8")

    policy = WorkspacePolicy.from_paths(allowed_root=tmp_path)
    ds_orders = load_dataset(orders, policy=policy)
    ds_cust = load_dataset(customers, policy=policy)

    steps = [
        {"op": "derive", "target_column": "total", "expression": "qty * price"},
        {"op": "filter", "expression": "total >= 40"},
        {"op": "join", "right_file": str(customers), "left_on": "cust_id", "right_on": "cust_id", "how": "inner"},
        {
            "op": "group_by",
            "keys": ["tier"],
            "aggregations": [{"column": "total", "op": "sum", "as": "revenue"}],
        },
    ]
    out, audit = apply_transform_plan(ds_orders, steps, policy=policy)
    assert len(audit) == 4
    assert out.rows[0]["tier"] == "Enterprise"
    assert out.rows[0]["revenue"] == 220.0

    comp = compare_datasets(ds_orders, ds_cust)
    assert "cust_id" in comp["common_columns"]

    val = validate_schema(ds_orders, {"order_id": "integer", "price": "number"})
    assert val["valid"] is True


def test_expression_parser_blocks_code_injection() -> None:
    with pytest.raises(ValidationError):
        SafeExpressionParser("__import__('os').system('id')").parse()
    with pytest.raises(ValidationError):
        SafeExpressionParser("eval('1+1')").parse()


def test_cli_no_trim_and_confinement_guards(tmp_path: Path) -> None:
    import clean_data
    import transform_data

    src = tmp_path / "raw.csv"
    src.write_text("name,val\n  padded  ,10\n", encoding="utf-8")
    out = tmp_path / "intellidata_outputs" / "kept.csv"

    rc = clean_data.main(["--file", "raw.csv", "--no-trim-whitespace", "--output", "kept.csv", "--root", str(tmp_path)])
    assert rc == 0
    assert "  padded  " in out.read_text(encoding="utf-8")

    # Non-destructive check must reject overwriting source via relative paths when cwd != --root
    rc_overwrite = clean_data.main(["--file", "raw.csv", "--output", str(src), "--overwrite", "--root", str(tmp_path)])
    assert rc_overwrite == 1

    # Transform --plan pointing outside --root must be rejected
    outside_plan = tmp_path.parent / f"outside_plan_{tmp_path.name}.json"
    outside_plan.write_text('[{"op": "limit", "count": 1}]', encoding="utf-8")
    try:
        rc_plan = transform_data.main(["--file", "raw.csv", "--plan", str(outside_plan), "--root", str(tmp_path)])
        assert rc_plan == 1
    finally:
        outside_plan.unlink(missing_ok=True)
