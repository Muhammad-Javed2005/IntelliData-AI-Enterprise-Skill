"""Declarative data transformation, safe expression evaluation, joins, diffing, and schema validation.

Inspired by IntelliData-AI's Transform IR & safe recursive-descent expression parser:
zero eval(), zero exec(), zero arbitrary attribute access.

CLI usage:
    python scripts/transform_data.py --file data.csv --plan plan.json --output transformed.csv
"""

from __future__ import annotations

import argparse
import json
import operator
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from clean_data import export_records
from common import (
    ValidationError,
    WorkspacePolicy,
    get_logger,
    resolve_safe_input_path,
    resolve_safe_output_path,
    write_json_stdout,
)
from inspect_data import LoadedDataset, _try_float, _try_parse_date, load_dataset

LOGGER = get_logger("intellidata.transform")

FORBIDDEN_IDENTIFIERS = {
    "__proto__",
    "__class__",
    "__globals__",
    "__builtins__",
    "eval",
    "exec",
    "import",
    "open",
    "os",
    "sys",
    "subprocess",
}


class SafeExpressionParser:
    """Safe recursive-descent expression compiler for filter and derive steps."""

    def __init__(self, expr: str) -> None:
        self.tokens = self._tokenize(expr)
        self.pos = 0

    @staticmethod
    def _tokenize(expr: str) -> list[tuple[str, Any]]:
        tokens: list[tuple[str, Any]] = []
        i = 0
        n = len(expr)
        while i < n:
            ch = expr[i]
            if ch.isspace():
                i += 1
                continue
            if ch in "[]{};`$\\":
                raise ValidationError(f"Prohibited character '{ch}' in transform expression.")
            if ch == "(":
                tokens.append(("LPAREN", "("))
                i += 1
                continue
            if ch == ")":
                tokens.append(("RPAREN", ")"))
                i += 1
                continue
            if ch == ",":
                tokens.append(("COMMA", ","))
                i += 1
                continue
            if ch in ("'", '"'):
                quote = ch
                i += 1
                chars: list[str] = []
                closed = False
                while i < n:
                    if expr[i] == "\\" and i + 1 < n:
                        chars.append(expr[i + 1])
                        i += 2
                        continue
                    if expr[i] == quote:
                        closed = True
                        i += 1
                        break
                    chars.append(expr[i])
                    i += 1
                if not closed:
                    raise ValidationError("Unterminated string literal in expression.")
                tokens.append(("STR", "".join(chars)))
                continue
            two = expr[i : i + 2]
            if two in {"==", "!=", ">=", "<=", "&&", "||"}:
                tokens.append(("OP", two))
                i += 2
                continue
            if ch in "+-*/><!":
                tokens.append(("OP", ch))
                i += 1
                continue
            if ch.isdigit() or (ch == "." and i + 1 < n and expr[i + 1].isdigit()):
                start = i
                has_dot = ch == "."
                i += 1
                while i < n and (expr[i].isdigit() or (expr[i] == "." and not has_dot)):
                    if expr[i] == ".":
                        has_dot = True
                    i += 1
                raw_num = expr[start:i]
                tokens.append(("NUM", float(raw_num) if "." in raw_num else int(raw_num)))
                continue
            if ch.isalpha() or ch == "_":
                start = i
                i += 1
                while i < n and (expr[i].isalnum() or expr[i] in "_."):
                    i += 1
                ident = expr[start:i]
                low = ident.lower()
                if low in FORBIDDEN_IDENTIFIERS:
                    raise ValidationError(f"Forbidden identifier '{ident}' in expression.")
                if low == "true":
                    tokens.append(("BOOL", True))
                elif low == "false":
                    tokens.append(("BOOL", False))
                elif low == "null":
                    tokens.append(("NULL", None))
                elif low in {"and", "or", "not"}:
                    tokens.append(("KW", low))
                else:
                    tokens.append(("IDENT", ident))
                continue
            raise ValidationError(f"Unexpected token '{ch}' in expression.")
        return tokens

    def _peek(self) -> tuple[str, Any] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _consume(self) -> tuple[str, Any]:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse(self) -> Any:
        node = self._parse_or()
        if self._peek() is not None:
            raise ValidationError(f"Unexpected trailing token in expression: {self._peek()}")
        return node

    def _parse_or(self) -> Any:
        left = self._parse_and()
        while (tok := self._peek()) and (tok == ("OP", "||") or tok == ("KW", "or")):
            self._consume()
            left = ("or", left, self._parse_and())
        return left

    def _parse_and(self) -> Any:
        left = self._parse_cmp()
        while (tok := self._peek()) and (tok == ("OP", "&&") or tok == ("KW", "and")):
            self._consume()
            left = ("and", left, self._parse_cmp())
        return left

    def _parse_cmp(self) -> Any:
        left = self._parse_add()
        while (tok := self._peek()) and tok[0] == "OP" and tok[1] in {"==", "!=", ">", ">=", "<", "<="}:
            op = self._consume()[1]
            left = ("cmp", op, left, self._parse_add())
        return left

    def _parse_add(self) -> Any:
        left = self._parse_mul()
        while (tok := self._peek()) and tok[0] == "OP" and tok[1] in {"+", "-"}:
            op = self._consume()[1]
            left = ("bin", op, left, self._parse_mul())
        return left

    def _parse_mul(self) -> Any:
        left = self._parse_unary()
        while (tok := self._peek()) and tok[0] == "OP" and tok[1] in {"*", "/"}:
            op = self._consume()[1]
            left = ("bin", op, left, self._parse_unary())
        return left

    def _parse_unary(self) -> Any:
        tok = self._peek()
        if tok and (tok == ("OP", "!") or tok == ("KW", "not") or tok == ("OP", "-")):
            self._consume()
            return ("unary", tok[1], self._parse_unary())
        return self._parse_primary()

    def _parse_primary(self) -> Any:
        tok = self._peek()
        if tok is None:
            raise ValidationError("Unexpected end of expression.")
        kind, val = self._consume()
        if kind in {"NUM", "STR", "BOOL", "NULL"}:
            return ("lit", val)
        if kind == "LPAREN":
            inner = self._parse_or()
            if self._peek() != ("RPAREN", ")"):
                raise ValidationError("Missing closing parenthesis in expression.")
            self._consume()
            return inner
        if kind == "IDENT":
            if self._peek() == ("LPAREN", "("):
                self._consume()
                args: list[Any] = []
                if self._peek() != ("RPAREN", ")"):
                    args.append(self._parse_or())
                    while self._peek() == ("COMMA", ","):
                        self._consume()
                        args.append(self._parse_or())
                if self._peek() != ("RPAREN", ")"):
                    raise ValidationError("Missing closing parenthesis in function call.")
                self._consume()
                return ("call", val.lower(), args)
            return ("ident", val)
        raise ValidationError(f"Invalid expression token: {tok}")


def eval_safe_ast(node: Any, row: dict[str, Any]) -> Any:
    """Evaluate a compiled SafeExpressionParser AST against a single row."""
    tag = node[0]
    if tag == "lit":
        return node[1]
    if tag == "ident":
        return row.get(node[1])
    if tag == "unary":
        op, sub = node[1], eval_safe_ast(node[2], row)
        if op in {"!", "not"}:
            return not bool(sub)
        num = _try_float(sub)
        return -num if num is not None else None
    if tag == "or":
        return bool(eval_safe_ast(node[1], row)) or bool(eval_safe_ast(node[2], row))
    if tag == "and":
        return bool(eval_safe_ast(node[1], row)) and bool(eval_safe_ast(node[2], row))
    if tag == "cmp":
        op, lv, rv = node[1], eval_safe_ast(node[2], row), eval_safe_ast(node[3], row)
        ln, rn = _try_float(lv), _try_float(rv)
        if ln is not None and rn is not None:
            lv, rv = ln, rn
        if lv is None or rv is None:
            if op == "==":
                return lv == rv
            if op == "!=":
                return lv != rv
            return False
        ops = {"==": operator.eq, "!=": operator.ne, ">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}
        return bool(ops[op](lv, rv))
    if tag == "bin":
        op, lv, rv = node[1], eval_safe_ast(node[2], row), eval_safe_ast(node[3], row)
        if op == "+" and (isinstance(lv, str) or isinstance(rv, str)) and (_try_float(lv) is None or _try_float(rv) is None):
            return f"{'' if lv is None else lv}{'' if rv is None else rv}"
        ln, rn = _try_float(lv), _try_float(rv)
        if ln is None or rn is None:
            return None
        if op == "+":
            return ln + rn
        if op == "-":
            return ln - rn
        if op == "*":
            return ln * rn
        if op == "/":
            return None if rn == 0 else ln / rn
    if tag == "call":
        fn, args = node[1], [eval_safe_ast(a, row) for a in node[2]]
        if fn == "lower":
            return str(args[0]).lower() if args and args[0] is not None else None
        if fn == "upper":
            return str(args[0]).upper() if args and args[0] is not None else None
        if fn == "trim":
            return str(args[0]).strip() if args and args[0] is not None else None
        if fn == "abs":
            n = _try_float(args[0]) if args else None
            return abs(n) if n is not None else None
        if fn == "round":
            n = _try_float(args[0]) if args else None
            nd = int(_try_float(args[1]) or 0) if len(args) > 1 else 0
            return round(n, nd) if n is not None else None
        if fn == "coalesce":
            for a in args:
                if a is not None and a != "":
                    return a
            return None
        if fn == "contains":
            return len(args) >= 2 and args[0] is not None and str(args[1]).lower() in str(args[0]).lower()
        raise ValidationError(f"Unsupported expression function '{fn}'.")
    raise ValidationError(f"Unknown AST node: {tag}")


def join_datasets(
    left: LoadedDataset,
    right: LoadedDataset,
    left_on: str,
    right_on: str,
    how: str = "inner",
) -> LoadedDataset:
    """Perform inner or left hash join between two datasets."""
    if left_on not in left.columns:
        raise ValidationError(f"Left join key '{left_on}' not found.")
    if right_on not in right.columns:
        raise ValidationError(f"Right join key '{right_on}' not found.")
    if how not in {"inner", "left"}:
        raise ValidationError(f"Unsupported join type '{how}'. Use 'inner' or 'left'.")

    right_cols = [c for c in right.columns if c != right_on]
    renamed_right = {c: (f"{c}_right" if c in left.columns else c) for c in right_cols}
    out_cols = list(left.columns) + [renamed_right[c] for c in right_cols]

    index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in right.rows:
        key = r.get(right_on)
        if key is not None and str(key) != "":
            index[str(key)].append(r)

    joined_rows: list[dict[str, Any]] = []
    for lr in left.rows:
        key = lr.get(left_on)
        matches = index.get(str(key), []) if key is not None else []
        if matches:
            for mr in matches:
                combined = dict(lr)
                for rc in right_cols:
                    combined[renamed_right[rc]] = mr.get(rc)
                joined_rows.append(combined)
        elif how == "left":
            combined = dict(lr)
            for rc in right_cols:
                combined[renamed_right[rc]] = None
            joined_rows.append(combined)

    return LoadedDataset(
        columns=out_cols,
        rows=joined_rows,
        source_format=left.source_format,
        sheet_names=[],
        active_sheet=None,
        encoding=left.encoding,
        malformed_rows=0,
        skipped_records=[],
        warnings=[],
    )


def compare_datasets(
    left: LoadedDataset,
    right: LoadedDataset,
    key_column: str | None = None,
) -> dict[str, Any]:
    """Compare schemas, row counts, and optionally key overlap between two datasets."""
    left_set, right_set = set(left.columns), set(right.columns)
    result: dict[str, Any] = {
        "left_rows": len(left.rows),
        "right_rows": len(right.rows),
        "row_delta": len(right.rows) - len(left.rows),
        "common_columns": [c for c in left.columns if c in right_set],
        "only_in_left": [c for c in left.columns if c not in right_set],
        "only_in_right": [c for c in right.columns if c not in left_set],
    }
    if key_column:
        if key_column not in left_set or key_column not in right_set:
            raise ValidationError(f"Comparison key '{key_column}' must exist in both datasets.")
        left_keys = {str(r.get(key_column)) for r in left.rows if r.get(key_column) is not None}
        right_keys = {str(r.get(key_column)) for r in right.rows if r.get(key_column) is not None}
        result["key_comparison"] = {
            "key_column": key_column,
            "shared_keys": len(left_keys & right_keys),
            "only_in_left_count": len(left_keys - right_keys),
            "only_in_right_count": len(right_keys - left_keys),
            "sample_only_left": sorted(left_keys - right_keys)[:10],
            "sample_only_right": sorted(right_keys - left_keys)[:10],
        }
    return result


def validate_schema(dataset: LoadedDataset, expected_schema: dict[str, str]) -> dict[str, Any]:
    """Validate dataset columns and basic type conformance against expected_schema."""
    missing_cols = [c for c in expected_schema if c not in dataset.columns]
    extra_cols = [c for c in dataset.columns if c not in expected_schema]
    type_mismatches: list[dict[str, Any]] = []

    for col, exp_type in expected_schema.items():
        if col not in dataset.columns:
            continue
        bad_count = 0
        for row in dataset.rows:
            val = row.get(col)
            if val is None or (isinstance(val, str) and val.strip() == ""):
                continue
            if exp_type in {"number", "float", "integer", "int"} and _try_float(val) is None:
                bad_count += 1
            elif exp_type == "date" and _try_parse_date(val) is None:
                bad_count += 1
        if bad_count > 0:
            type_mismatches.append({"column": col, "expected_type": exp_type, "invalid_values": bad_count})

    return {
        "valid": not missing_cols and not type_mismatches,
        "missing_columns": missing_cols,
        "extra_columns": extra_cols,
        "type_mismatches": type_mismatches,
    }


def apply_transform_plan(
    dataset: LoadedDataset,
    steps: list[dict[str, Any]],
    policy: WorkspacePolicy | None = None,
) -> tuple[LoadedDataset, list[str]]:
    """Execute a validated sequence of declarative transform steps."""
    columns = list(dataset.columns)
    rows = [dict(r) for r in dataset.rows]
    audit: list[str] = []

    for idx, step in enumerate(steps, start=1):
        op = step.get("op")
        if op == "select":
            req = step["columns"]
            for c in req:
                if c not in columns:
                    raise ValidationError(f"Step {idx} (select): unknown column '{c}'.")
            columns = list(req)
            rows = [{c: r.get(c) for c in columns} for r in rows]
            audit.append(f"select({len(columns)} cols)")

        elif op == "rename":
            mapping = step["mapping"]
            for old in mapping:
                if old not in columns:
                    raise ValidationError(f"Step {idx} (rename): unknown column '{old}'.")
            columns = [mapping.get(c, c) for c in columns]
            rows = [{mapping.get(k, k): v for k, v in r.items()} for r in rows]
            audit.append(f"rename({len(mapping)} cols)")

        elif op == "filter":
            ast_node = SafeExpressionParser(step["expression"]).parse()
            before = len(rows)
            rows = [r for r in rows if bool(eval_safe_ast(ast_node, r))]
            audit.append(f"filter({before} -> {len(rows)} rows)")

        elif op == "derive":
            target = step["target_column"]
            ast_node = SafeExpressionParser(step["expression"]).parse()
            for r in rows:
                r[target] = eval_safe_ast(ast_node, r)
            if target not in columns:
                columns.append(target)
            audit.append(f"derive('{target}')")

        elif op == "sort":
            by_list = step["by"]
            for item in reversed(by_list):
                col = item["column"]
                if col not in columns:
                    raise ValidationError(f"Step {idx} (sort): unknown column '{col}'.")
                desc = item.get("direction", "asc") == "desc"
                rows.sort(
                    key=lambda r, c=col: (
                        r.get(c) is None,
                        _try_float(r.get(c)) if _try_float(r.get(c)) is not None else str(r.get(c) or ""),
                    ),
                    reverse=desc,
                )
            audit.append(f"sort({len(by_list)} keys)")

        elif op == "group_by":
            keys = step.get("keys", [])
            aggs = step["aggregations"]
            for k in keys:
                if k not in columns:
                    raise ValidationError(f"Step {idx} (group_by): unknown key '{k}'.")
            groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
            for r in rows:
                groups[tuple(r.get(k) for k in keys)].append(r)
            out_cols = list(keys) + [a["as"] for a in aggs]
            out_rows: list[dict[str, Any]] = []
            for key_vals, grp in groups.items():
                rec: dict[str, Any] = {keys[i]: key_vals[i] for i in range(len(keys))}
                for agg in aggs:
                    col = agg["column"]
                    fn = agg["op"]
                    alias = agg["as"]
                    if col != "*" and col not in columns:
                        raise ValidationError(f"Step {idx} (group_by): unknown agg column '{col}'.")
                    if fn == "count":
                        rec[alias] = len(grp) if col == "*" else sum(1 for g in grp if g.get(col) is not None)
                    else:
                        nums = [n for n in (_try_float(g.get(col)) for g in grp) if n is not None]
                        if not nums:
                            rec[alias] = None
                        elif fn == "sum":
                            rec[alias] = round(sum(nums), 4)
                        elif fn == "avg":
                            rec[alias] = round(statistics.fmean(nums), 4)
                        elif fn == "min":
                            rec[alias] = min(nums)
                        elif fn == "max":
                            rec[alias] = max(nums)
                        else:
                            raise ValidationError(f"Unsupported aggregation '{fn}'.")
                out_rows.append(rec)
            columns = out_cols
            rows = out_rows
            audit.append(f"group_by({len(out_rows)} groups)")

        elif op == "join":
            right_file = step["right_file"]
            right_ds = load_dataset(right_file, policy=policy, sheet_name=step.get("right_sheet"))
            cur_ds = LoadedDataset(columns, rows, dataset.source_format, [], None, dataset.encoding, 0, [], [])
            joined = join_datasets(cur_ds, right_ds, step["left_on"], step["right_on"], how=step.get("how", "inner"))
            columns, rows = joined.columns, joined.rows
            audit.append(f"join({step.get('how', 'inner')}, {len(rows)} rows)")

        elif op == "limit":
            count = int(step["count"])
            rows = rows[: max(0, count)]
            audit.append(f"limit({count})")

        else:
            raise ValidationError(f"Unsupported transform step op '{op}'.")

    result = LoadedDataset(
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
    return result, audit


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Transform, join, compare, or validate dataset schemas.")
    parser.add_argument("--file", required=True, help="Primary input dataset.")
    parser.add_argument("--sheet", default=None, help="Worksheet name for XLSX.")
    parser.add_argument("--plan", default=None, help="JSON transform plan file or inline JSON string.")
    parser.add_argument("--compare-with", default=None, help="Second dataset to compare against.")
    parser.add_argument("--compare-sheet", default=None, help="Worksheet name for second XLSX dataset.")
    parser.add_argument("--compare-key", default=None, help="Optional key column for row-level key diff.")
    parser.add_argument("--validate-schema", default=None, help='JSON schema dict e.g. \'{"id":"integer","amount":"number"}\'.')
    parser.add_argument("--output", default=None, help="Output file path.")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--root", default=None)
    args = parser.parse_args(argv)

    try:
        policy = WorkspacePolicy.from_paths(allowed_root=args.root)
        ds = load_dataset(args.file, policy=policy, sheet_name=args.sheet)

        if args.compare_with:
            right_ds = load_dataset(args.compare_with, policy=policy, sheet_name=args.compare_sheet)
            write_json_stdout(compare_datasets(ds, right_ds, key_column=args.compare_key))
            return 0

        if args.validate_schema:
            schema = json.loads(args.validate_schema)
            write_json_stdout(validate_schema(ds, schema))
            return 0

        if not args.plan:
            raise ValidationError("Provide --plan, --compare-with, or --validate-schema.")

        stripped_plan = args.plan.strip()
        if stripped_plan.startswith("{") or stripped_plan.startswith("["):
            raw_plan = json.loads(stripped_plan)
        else:
            plan_path = resolve_safe_input_path(stripped_plan, policy=policy)
            raw_plan = json.loads(plan_path.read_text(encoding="utf-8"))
        steps = raw_plan["steps"] if isinstance(raw_plan, dict) else raw_plan

        transformed, audit = apply_transform_plan(ds, steps, policy=policy)
        payload: dict[str, Any] = {
            "rows_before": len(ds.rows),
            "rows_after": len(transformed.rows),
            "columns": transformed.columns,
            "steps_applied": audit,
        }
        if args.preview or not args.output:
            payload["mode"] = "preview_only"
            payload["preview_rows"] = transformed.rows[:10]
            write_json_stdout(payload)
            return 0

        input_resolved = resolve_safe_input_path(args.file, policy=policy)
        out_path = resolve_safe_output_path(args.output, policy=policy, overwrite=args.overwrite)
        if out_path == input_resolved:
            raise ValidationError("Refusing to overwrite original input file.")
        export_records(transformed.columns, transformed.rows, out_path, neutralize_formulas=True)
        payload["mode"] = "written"
        payload["output_file"] = str(out_path)
        write_json_stdout(payload)
        return 0
    except Exception as exc:
        LOGGER.error("Transform failed: %s", exc)
        write_json_stdout({"error": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
