"""Non-destructive data cleaning engine with dry-run preview and audit trail.

Never overwrites original input files automatically. Writes cleaned datasets to a
separate output file and neutralizes CSV/Excel formula injection on export.

CLI usage:
    python scripts/clean_data.py --file data.csv --output cleaned.csv --drop-duplicates --trim-whitespace --preview
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from common import (
    ValidationError,
    WorkspacePolicy,
    get_logger,
    neutralize_formula_injection,
    resolve_safe_input_path,
    resolve_safe_output_path,
    write_json_stdout,
)
from inspect_data import LoadedDataset, _try_float, _try_parse_date, load_dataset

LOGGER = get_logger("intellidata.clean")

VALID_MISSING_STRATEGIES = {"none", "drop_rows", "fill_mean", "fill_median", "fill_mode", "fill_value"}


def _is_missing(val: Any) -> bool:
    return val is None or (isinstance(val, str) and val.strip() == "")


def export_records(
    columns: list[str],
    rows: list[dict[str, Any]],
    output_path: Path,
    neutralize_formulas: bool = True,
) -> Path:
    """Safely export tabular records to CSV, JSON, NDJSON, or XLSX."""
    ext = output_path.suffix.lower()
    if ext == ".csv":
        with output_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow([neutralize_formula_injection(c) if neutralize_formulas else c for c in columns])
            for row in rows:
                writer.writerow(
                    [
                        neutralize_formula_injection(row.get(c)) if neutralize_formulas else row.get(c)
                        for c in columns
                    ]
                )
        return output_path

    if ext == ".json":
        payload = [{c: row.get(c) for c in columns} for row in rows]
        output_path.write_text(json.dumps(payload, indent=2, default=str, ensure_ascii=False), encoding="utf-8")
        return output_path

    if ext in {".jsonl", ".ndjson"}:
        lines = [json.dumps({c: row.get(c) for c in columns}, default=str, ensure_ascii=False) for row in rows]
        output_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return output_path

    if ext == ".xlsx":
        try:
            import openpyxl
        except ImportError as exc:
            raise RuntimeError("XLSX export requires openpyxl. Install dependencies or export to .csv/.json.") from exc

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "CleanedData"
        ws.append([neutralize_formula_injection(c) if neutralize_formulas else c for c in columns])
        for row in rows:
            ws.append(
                [
                    neutralize_formula_injection(row.get(c)) if neutralize_formulas else row.get(c)
                    for c in columns
                ]
            )
        wb.save(output_path)
        wb.close()
        return output_path

    raise ValidationError(f"Unsupported output format '{ext}'. Use .csv, .json, .ndjson, or .xlsx.")


def clean_dataset(
    dataset: LoadedDataset,
    *,
    trim_whitespace: bool = True,
    string_case: str | None = None,
    drop_duplicates: bool = False,
    duplicate_subset: list[str] | None = None,
    missing_strategy: str = "none",
    missing_fill_value: Any = None,
    missing_columns: list[str] | None = None,
    normalize_dates: list[str] | None = None,
    type_casts: dict[str, str] | None = None,
    rename_map: dict[str, str] | None = None,
) -> tuple[LoadedDataset, dict[str, Any]]:
    """Apply deterministic cleaning rules and return cleaned dataset plus change audit."""
    if missing_strategy not in VALID_MISSING_STRATEGIES:
        raise ValidationError(
            f"Unsupported missing-value strategy '{missing_strategy}'. Valid: {sorted(VALID_MISSING_STRATEGIES)}"
        )

    columns = list(dataset.columns)
    rows = [dict(r) for r in dataset.rows]
    initial_rows = len(rows)
    operations_log: list[str] = []

    # 1. Trim whitespace & string case normalization
    if trim_whitespace or string_case:
        trimmed_cells = 0
        for row in rows:
            for col in columns:
                val = row.get(col)
                if isinstance(val, str):
                    updated = val.strip() if trim_whitespace else val
                    if string_case == "lower":
                        updated = updated.lower()
                    elif string_case == "upper":
                        updated = updated.upper()
                    elif string_case == "title":
                        updated = updated.title()
                    if updated != val:
                        trimmed_cells += 1
                    row[col] = updated if updated != "" else None
        operations_log.append(f"Normalized {trimmed_cells} string cells (trim={trim_whitespace}, case={string_case or 'unchanged'}).")

    # 2. Date normalization to ISO-8601 (YYYY-MM-DD)
    if normalize_dates:
        for col in normalize_dates:
            if col not in columns:
                raise ValidationError(f"Cannot normalize dates: unknown column '{col}'.")
            converted = 0
            failed = 0
            for row in rows:
                val = row.get(col)
                if _is_missing(val):
                    continue
                parsed = _try_parse_date(val)
                if parsed is not None:
                    row[col] = parsed.isoformat()
                    converted += 1
                else:
                    failed += 1
            operations_log.append(f"Normalized dates in '{col}': {converted} parsed to ISO-8601, {failed} unparseable.")

    # 3. Explicit data type conversions
    if type_casts:
        for col, target_type in type_casts.items():
            if col not in columns:
                raise ValidationError(f"Cannot cast unknown column '{col}'.")
            cast_ok = 0
            cast_fail = 0
            for row in rows:
                val = row.get(col)
                if _is_missing(val):
                    row[col] = None
                    continue
                if target_type in {"float", "number"}:
                    num = _try_float(val)
                    if num is not None:
                        row[col] = num
                        cast_ok += 1
                    else:
                        row[col] = None
                        cast_fail += 1
                elif target_type in {"int", "integer"}:
                    num = _try_float(val)
                    if num is not None:
                        row[col] = int(round(num))
                        cast_ok += 1
                    else:
                        row[col] = None
                        cast_fail += 1
                elif target_type in {"bool", "boolean"}:
                    s = str(val).strip().lower()
                    if s in {"true", "1", "yes", "y"}:
                        row[col] = True
                        cast_ok += 1
                    elif s in {"false", "0", "no", "n"}:
                        row[col] = False
                        cast_ok += 1
                    else:
                        row[col] = None
                        cast_fail += 1
                elif target_type == "string":
                    row[col] = str(val)
                    cast_ok += 1
                elif target_type == "date":
                    d = _try_parse_date(val)
                    if d is not None:
                        row[col] = d.isoformat()
                        cast_ok += 1
                    else:
                        row[col] = None
                        cast_fail += 1
                else:
                    raise ValidationError(f"Unsupported cast type '{target_type}'.")
            operations_log.append(f"Cast column '{col}' to {target_type}: {cast_ok} converted, {cast_fail} nulled.")

    # 4. Duplicate detection & removal (run before imputation so duplicates do not skew mean/median/mode)
    duplicates_removed = 0
    if drop_duplicates:
        dedup_cols = duplicate_subset if duplicate_subset else columns
        for col in dedup_cols:
            if col not in columns:
                raise ValidationError(f"Duplicate subset column '{col}' not found.")
        seen: set[tuple[Any, ...]] = set()
        unique_rows: list[dict[str, Any]] = []
        for r in rows:
            key = tuple(None if _is_missing(r.get(c)) else str(r.get(c)) for c in dedup_cols)
            if key in seen:
                duplicates_removed += 1
            else:
                seen.add(key)
                unique_rows.append(r)
        rows = unique_rows
        operations_log.append(f"Removed {duplicates_removed} duplicate rows (subset={dedup_cols}).")

    # 5. Missing-value handling
    target_cols = missing_columns if missing_columns else columns
    for col in target_cols:
        if col not in columns:
            raise ValidationError(f"Missing-value target column '{col}' does not exist.")

    if missing_strategy == "drop_rows":
        before = len(rows)
        rows = [r for r in rows if not any(_is_missing(r.get(c)) for c in target_cols)]
        operations_log.append(f"Dropped {before - len(rows)} rows containing missing values in {target_cols}.")
    elif missing_strategy in {"fill_mean", "fill_median", "fill_mode", "fill_value"}:
        filled_total = 0
        for col in target_cols:
            non_null = [r.get(col) for r in rows if not _is_missing(r.get(col))]
            if not non_null and missing_strategy != "fill_value":
                continue
            replacement: Any = None
            if missing_strategy == "fill_value":
                replacement = missing_fill_value
            elif missing_strategy in {"fill_mean", "fill_median"}:
                nums = [n for n in (_try_float(v) for v in non_null) if n is not None]
                if not nums:
                    continue
                replacement = round(statistics.fmean(nums) if missing_strategy == "fill_mean" else statistics.median(nums), 4)
            elif missing_strategy == "fill_mode":
                replacement = Counter(non_null).most_common(1)[0][0]

            col_filled = 0
            for r in rows:
                if _is_missing(r.get(col)):
                    r[col] = replacement
                    col_filled += 1
            filled_total += col_filled
        operations_log.append(f"Filled {filled_total} missing cells using strategy '{missing_strategy}'.")

    # 6. Column renaming
    if rename_map:
        for old_name in rename_map.keys():
            if old_name not in columns:
                raise ValidationError(f"Cannot rename unknown column '{old_name}'.")
        new_columns = [rename_map.get(c, c) for c in columns]
        if len(set(new_columns)) != len(new_columns):
            raise ValidationError("Column rename mapping produces duplicate column names.")
        renamed_rows: list[dict[str, Any]] = []
        for r in rows:
            renamed_rows.append({rename_map.get(c, c): r.get(c) for c in columns})
        columns = new_columns
        rows = renamed_rows
        operations_log.append(f"Renamed columns: {rename_map}.")

    cleaned = LoadedDataset(
        columns=columns,
        rows=rows,
        source_format=dataset.source_format,
        sheet_names=dataset.sheet_names,
        active_sheet=dataset.active_sheet,
        encoding=dataset.encoding,
        malformed_rows=dataset.malformed_rows,
        skipped_records=dataset.skipped_records,
        warnings=dataset.warnings,
    )
    summary = {
        "rows_before": initial_rows,
        "rows_after": len(rows),
        "rows_removed": initial_rows - len(rows),
        "duplicates_removed": duplicates_removed,
        "columns_after": columns,
        "operations": operations_log,
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    return cleaned, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Clean a dataset non-destructively.")
    parser.add_argument("--file", required=True, help="Input dataset file.")
    parser.add_argument("--sheet", default=None, help="Worksheet name for XLSX.")
    parser.add_argument("--output", default=None, help="Output file path (.csv, .json, .xlsx).")
    parser.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output file (never overwrites input).")
    parser.add_argument("--preview", action="store_true", help="Dry-run preview without writing files.")
    parser.add_argument("--trim-whitespace", action=argparse.BooleanOptionalAction, default=True, help="Trim leading/trailing whitespace.")
    parser.add_argument("--case", choices=["lower", "upper", "title"], default=None, help="Normalize string casing.")
    parser.add_argument("--drop-duplicates", action="store_true", help="Drop exact duplicate rows.")
    parser.add_argument("--missing-strategy", choices=sorted(VALID_MISSING_STRATEGIES), default="none")
    parser.add_argument("--fill-value", default=None, help="Constant fill value when --missing-strategy fill_value.")
    parser.add_argument("--normalize-dates", nargs="*", default=None, help="Columns to normalize to YYYY-MM-DD.")
    parser.add_argument("--casts-json", default=None, help='JSON object mapping column -> type (e.g. \'{"price":"float"}\').')
    parser.add_argument("--rename-json", default=None, help='JSON object mapping old_col -> new_col.')
    parser.add_argument("--root", default=None, help="Approved workspace root.")
    args = parser.parse_args(argv)

    try:
        policy = WorkspacePolicy.from_paths(allowed_root=args.root)
        ds = load_dataset(args.file, policy=policy, sheet_name=args.sheet)
        casts = json.loads(args.casts_json) if args.casts_json else None
        renames = json.loads(args.rename_json) if args.rename_json else None

        cleaned, summary = clean_dataset(
            ds,
            trim_whitespace=args.trim_whitespace,
            string_case=args.case,
            drop_duplicates=args.drop_duplicates,
            missing_strategy=args.missing_strategy,
            missing_fill_value=args.fill_value,
            normalize_dates=args.normalize_dates,
            type_casts=casts,
            rename_map=renames,
        )

        if args.preview or not args.output:
            summary["mode"] = "preview_only"
            summary["preview_sample"] = cleaned.rows[:5]
            write_json_stdout(summary)
            return 0

        input_resolved = resolve_safe_input_path(args.file, policy=policy)
        out_path = resolve_safe_output_path(args.output, policy=policy, overwrite=args.overwrite)
        if out_path == input_resolved:
            raise ValidationError("Refusing to overwrite original source file. Choose a separate output path.")

        export_records(cleaned.columns, cleaned.rows, out_path, neutralize_formulas=True)
        summary["mode"] = "written"
        summary["output_file"] = str(out_path)
        write_json_stdout(summary)
        return 0
    except Exception as exc:
        LOGGER.error("Cleaning failed: %s", exc)
        write_json_stdout({"error": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
