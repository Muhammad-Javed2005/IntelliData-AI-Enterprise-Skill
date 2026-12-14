"""Statistical, exploratory, anomaly, segmentation, forecasting, and BI analytics engine.

All numerical metrics are computed strictly from actual dataset values.
Clearly separates measured facts from analytical recommendations and highlights
correlation-vs-causation limitations.

CLI usage:
    python scripts/analyze_data.py --file sales.csv [--target revenue] [--date-col order_date] [--group-by region]
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
from collections import Counter, defaultdict
from typing import Any

from common import (
    ValidationError,
    WorkspacePolicy,
    get_logger,
    mask_sensitive_value,
    wrap_untrusted_data_block,
    write_json_stdout,
)
from inspect_data import LoadedDataset, _try_float, _try_parse_date, load_dataset

LOGGER = get_logger("intellidata.analyze")


def _quantile(sorted_vals: list[float], q: float) -> float:
    """Linear-interpolation quantile matching standard statistical definitions."""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def compute_descriptive_stats(values: list[float]) -> dict[str, Any]:
    """Compute full descriptive statistics for a numeric series."""
    if not values:
        return {}
    s = sorted(values)
    n = len(s)
    mean_v = statistics.fmean(s)
    median_v = statistics.median(s)
    counts = Counter(s)
    top_val, top_freq = counts.most_common(1)[0]
    mode_val = top_val if top_freq > 1 else None
    var_v = statistics.variance(s) if n > 1 else 0.0
    std_v = math.sqrt(var_v)
    q1 = _quantile(s, 0.25)
    q3 = _quantile(s, 0.75)

    return {
        "count": n,
        "min": round(s[0], 4),
        "max": round(s[-1], 4),
        "range": round(s[-1] - s[0], 4),
        "sum": round(sum(s), 4),
        "mean": round(mean_v, 4),
        "median": round(median_v, 4),
        "mode": mode_val,
        "variance": round(var_v, 4),
        "std_dev": round(std_v, 4),
        "percentiles": {
            "p5": round(_quantile(s, 0.05), 4),
            "p25": round(q1, 4),
            "p50": round(median_v, 4),
            "p75": round(q3, 4),
            "p90": round(_quantile(s, 0.90), 4),
            "p95": round(_quantile(s, 0.95), 4),
            "p99": round(_quantile(s, 0.99), 4),
        },
        "iqr": round(q3 - q1, 4),
    }


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    mx = statistics.fmean(xs)
    my = statistics.fmean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den_x = math.sqrt(sum((x - mx) ** 2 for x in xs))
    den_y = math.sqrt(sum((y - my) ** 2 for y in ys))
    if den_x == 0 or den_y == 0:
        return None
    return round(num / (den_x * den_y), 4)


def compute_correlations(dataset: LoadedDataset, numeric_cols: list[str]) -> dict[str, Any]:
    """Compute pairwise Pearson correlations and highlight strong relationships."""
    matrix: dict[str, dict[str, float | None]] = {c: {} for c in numeric_cols}
    strong_pairs: list[dict[str, Any]] = []

    for i, c1 in enumerate(numeric_cols):
        matrix[c1][c1] = 1.0
        for c2 in numeric_cols[i + 1 :]:
            xs: list[float] = []
            ys: list[float] = []
            for row in dataset.rows:
                vx = _try_float(row.get(c1))
                vy = _try_float(row.get(c2))
                if vx is not None and vy is not None:
                    xs.append(vx)
                    ys.append(vy)
            r = _pearson(xs, ys)
            matrix[c1][c2] = r
            matrix[c2][c1] = r
            if r is not None and abs(r) >= 0.5:
                strong_pairs.append(
                    {
                        "column_a": c1,
                        "column_b": c2,
                        "pearson_r": r,
                        "sample_pairs": len(xs),
                        "strength": "strong" if abs(r) >= 0.75 else "moderate",
                        "direction": "positive" if r > 0 else "negative",
                    }
                )
    strong_pairs.sort(key=lambda item: abs(item["pearson_r"]), reverse=True)
    return {"matrix": matrix, "notable_relationships": strong_pairs}


def detect_outliers(dataset: LoadedDataset, numeric_cols: list[str]) -> dict[str, Any]:
    """Detect outliers using both IQR fences (1.5*IQR) and Z-score (|z| >= 3.0)."""
    findings: dict[str, Any] = {}
    for col in numeric_cols:
        indexed_vals: list[tuple[int, float]] = []
        for idx, row in enumerate(dataset.rows, start=1):
            num = _try_float(row.get(col))
            if num is not None:
                indexed_vals.append((idx, num))
        if len(indexed_vals) < 6:
            continue
        nums = [v for _, v in indexed_vals]
        s = sorted(nums)
        q1 = _quantile(s, 0.25)
        q3 = _quantile(s, 0.75)
        iqr = q3 - q1
        lower_fence = q1 - 1.5 * iqr
        upper_fence = q3 + 1.5 * iqr
        mean_v = statistics.fmean(nums)
        std_v = statistics.stdev(nums) if len(nums) > 1 else 0.0

        iqr_outliers: list[dict[str, Any]] = []
        z_outliers: list[dict[str, Any]] = []
        for row_idx, val in indexed_vals:
            if iqr > 0 and (val < lower_fence or val > upper_fence):
                iqr_outliers.append({"row": row_idx, "value": val})
            if std_v > 0:
                z = (val - mean_v) / std_v
                if abs(z) >= 3.0:
                    z_outliers.append({"row": row_idx, "value": val, "z_score": round(z, 2)})

        if iqr_outliers or z_outliers:
            findings[col] = {
                "iqr_bounds": {"lower": round(lower_fence, 4), "upper": round(upper_fence, 4)},
                "iqr_outlier_count": len(iqr_outliers),
                "z_score_outlier_count": len(z_outliers),
                "sample_outliers": (z_outliers or iqr_outliers)[:10],
            }
    return findings


def analyze_time_series(
    dataset: LoadedDataset,
    date_col: str,
    metric_col: str,
    forecast_periods: int = 3,
) -> dict[str, Any]:
    """Aggregate monthly time-series metrics, growth rates, and linear trend forecast."""
    if date_col not in dataset.columns or metric_col not in dataset.columns:
        raise ValidationError("Specified date_col or metric_col not present in dataset.")

    monthly: dict[str, list[float]] = defaultdict(list)
    for row in dataset.rows:
        d = _try_parse_date(row.get(date_col))
        v = _try_float(row.get(metric_col))
        if d is not None and v is not None:
            monthly[f"{d.year:04d}-{d.month:02d}"].append(v)

    if not monthly:
        return {"periods": [], "note": "No valid date + metric pairs found."}

    ordered_months = sorted(monthly.keys())
    series: list[dict[str, Any]] = []
    prev_sum: float | None = None
    for m in ordered_months:
        vals = monthly[m]
        total = round(sum(vals), 4)
        pct_change = None
        if prev_sum is not None and prev_sum != 0:
            pct_change = round(((total - prev_sum) / abs(prev_sum)) * 100.0, 2)
        series.append(
            {
                "period": m,
                "sum": total,
                "mean": round(statistics.fmean(vals), 4),
                "count": len(vals),
                "mom_change_pct": pct_change,
            }
        )
        prev_sum = total

    forecast: list[dict[str, Any]] = []
    trend_direction = "insufficient_periods"
    if len(series) >= 3:
        ys = [p["sum"] for p in series]
        xs = list(range(len(ys)))
        mx = statistics.fmean(xs)
        my = statistics.fmean(ys)
        denom = sum((x - mx) ** 2 for x in xs)
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom if denom > 0 else 0.0
        intercept = my - slope * mx
        trend_direction = "upward" if slope > 0 else "downward" if slope < 0 else "flat"

        last_y, last_m = map(int, ordered_months[-1].split("-"))
        for step in range(1, forecast_periods + 1):
            nm = last_m + step
            ny = last_y + (nm - 1) // 12
            nm = ((nm - 1) % 12) + 1
            pred = intercept + slope * (len(ys) - 1 + step)
            forecast.append(
                {
                    "period": f"{ny:04d}-{nm:02d}",
                    "projected_sum": round(pred, 2),
                    "method": "ordinary_least_squares_linear_trend",
                }
            )

    return {
        "date_column": date_col,
        "metric_column": metric_col,
        "periods": series,
        "trend_direction": trend_direction,
        "forecast": forecast,
        "forecast_caveat": "Simple linear extrapolation from historical monthly totals; does not model seasonality or external shocks.",
    }


def analyze_group_comparison(
    dataset: LoadedDataset,
    group_col: str,
    metric_col: str,
    top_n: int = 10,
) -> list[dict[str, Any]]:
    """Compute grouped sum, mean, count, and share-of-total across categories."""
    if group_col not in dataset.columns or metric_col not in dataset.columns:
        raise ValidationError("Invalid group_by or target metric column.")
    groups: dict[str, list[float]] = defaultdict(list)
    for row in dataset.rows:
        g = row.get(group_col)
        v = _try_float(row.get(metric_col))
        if g is not None and str(g).strip() != "" and v is not None:
            groups[str(mask_sensitive_value(group_col, g))].append(v)

    grand_total = sum(sum(vals) for vals in groups.values())
    rows: list[dict[str, Any]] = []
    for k, vals in groups.items():
        s = sum(vals)
        rows.append(
            {
                "category": k,
                "count": len(vals),
                "sum": round(s, 4),
                "mean": round(statistics.fmean(vals), 4),
                "median": round(statistics.median(vals), 4),
                "share_pct": round((s / grand_total) * 100.0, 2) if grand_total != 0 else 0.0,
            }
        )
    rows.sort(key=lambda r: r["sum"], reverse=True)
    return rows[:top_n]


def run_comprehensive_analysis(
    dataset: LoadedDataset,
    *,
    target_col: str | None = None,
    date_col: str | None = None,
    group_by: str | None = None,
) -> dict[str, Any]:
    """Run descriptive statistics, EDA, outlier detection, segmentation, and BI summary."""
    numeric_cols: list[str] = []
    date_cols: list[str] = []
    categorical_cols: list[str] = []

    for col in dataset.columns:
        vals = [r.get(col) for r in dataset.rows[:1000] if r.get(col) is not None and str(r.get(col)).strip() != ""]
        if not vals:
            continue
        num_hits = sum(1 for v in vals if _try_float(v) is not None)
        date_hits = sum(1 for v in vals if _try_parse_date(v) is not None)
        if num_hits / len(vals) >= 0.8 and not (col.lower() == "id" or col.lower().endswith("_id")):
            numeric_cols.append(col)
        elif date_hits / len(vals) >= 0.8:
            date_cols.append(col)
        else:
            categorical_cols.append(col)

    descriptive: dict[str, Any] = {}
    for col in numeric_cols:
        nums = [n for n in (_try_float(r.get(col)) for r in dataset.rows) if n is not None]
        if nums:
            descriptive[col] = compute_descriptive_stats(nums)

    freq_distributions: dict[str, list[dict[str, Any]]] = {}
    for col in categorical_cols[:8]:
        counts = Counter(str(mask_sensitive_value(col, r.get(col))) for r in dataset.rows if r.get(col) is not None)
        total_non_null = sum(counts.values())
        freq_distributions[col] = [
            {
                "value": k,
                "count": c,
                "pct": round((c / total_non_null) * 100.0, 2) if total_non_null > 0 else 0.0,
            }
            for k, c in counts.most_common(10)
        ]

    correlations = compute_correlations(dataset, numeric_cols) if len(numeric_cols) >= 2 else {"matrix": {}, "notable_relationships": []}
    outliers = detect_outliers(dataset, numeric_cols)

    active_target = target_col if target_col in numeric_cols else (numeric_cols[0] if numeric_cols else None)
    active_date = date_col if date_col in dataset.columns else (date_cols[0] if date_cols else None)
    active_group = group_by if group_by in dataset.columns else (categorical_cols[0] if categorical_cols else None)

    time_series = analyze_time_series(dataset, active_date, active_target) if active_date and active_target else None
    group_comparison = analyze_group_comparison(dataset, active_group, active_target) if active_group and active_target else None

    # Quantile segmentation on active_target
    segmentation: dict[str, int] | None = None
    if active_target and active_target in descriptive:
        p25 = descriptive[active_target]["percentiles"]["p25"]
        p75 = descriptive[active_target]["percentiles"]["p75"]
        tiers = {"low_quartile": 0, "mid_interquartile": 0, "top_quartile": 0}
        for r in dataset.rows:
            v = _try_float(r.get(active_target))
            if v is None:
                continue
            if v <= p25:
                tiers["low_quartile"] += 1
            elif v >= p75:
                tiers["top_quartile"] += 1
            else:
                tiers["mid_interquartile"] += 1
        segmentation = tiers

    # Measured BI facts vs Recommendations
    measured_facts: list[str] = [
        f"Analyzed {len(dataset.rows)} records across {len(dataset.columns)} columns ({len(numeric_cols)} numeric, {len(date_cols)} date, {len(categorical_cols)} categorical)."
    ]
    recommendations: list[str] = []

    if active_target and active_target in descriptive:
        st = descriptive[active_target]
        measured_facts.append(
            f"Primary metric '{active_target}': total={st['sum']}, mean={st['mean']}, median={st['median']}, range=[{st['min']}, {st['max']}]."
        )
    if group_comparison:
        top_cat = group_comparison[0]
        measured_facts.append(
            f"Top segment by '{active_target}' in '{active_group}' is '{top_cat['category']}' contributing {top_cat['sum']} ({top_cat['share_pct']}% of total)."
        )
        if top_cat["share_pct"] >= 50.0:
            recommendations.append(
                f"Evaluate concentration risk: '{top_cat['category']}' accounts for {top_cat['share_pct']}% of '{active_target}'."
            )
    if correlations["notable_relationships"]:
        rel = correlations["notable_relationships"][0]
        measured_facts.append(
            f"Observed {rel['strength']} {rel['direction']} linear correlation (r={rel['pearson_r']}) between '{rel['column_a']}' and '{rel['column_b']}'."
        )
    if outliers:
        outlier_cols = ", ".join(outliers.keys())
        measured_facts.append(f"Statistical outliers (IQR/Z-score) detected in: {outlier_cols}.")
        recommendations.append(
            f"Inspect flagged outlier rows in ({outlier_cols}) to distinguish data-entry errors from genuine extreme events before modeling."
        )
    if time_series and time_series.get("periods"):
        measured_facts.append(
            f"Time-series over {len(time_series['periods'])} monthly periods for '{active_target}' shows a {time_series['trend_direction']} linear trend."
        )

    if not recommendations:
        recommendations.append("Continue monitoring segment distributions and run periodic data quality checks as new records arrive.")

    return wrap_untrusted_data_block(
        {
            "dataset_overview": {
                "rows": len(dataset.rows),
                "columns": len(dataset.columns),
                "numeric_columns": numeric_cols,
                "date_columns": date_cols,
                "categorical_columns": categorical_cols,
            },
            "descriptive_statistics": descriptive,
            "frequency_distributions": freq_distributions,
            "correlations": correlations,
            "outliers": outliers,
            "time_series": time_series,
            "group_comparison": {
                "group_column": active_group,
                "metric_column": active_target,
                "top_categories": group_comparison,
            }
            if group_comparison is not None
            else None,
            "segmentation": segmentation,
            "measured_facts": measured_facts,
            "recommendations": recommendations,
            "limitations_and_methodology": [
                "Pearson correlation measures linear association only; correlation does not imply causation.",
                "Outlier flags use 1.5*IQR fences and |Z| >= 3.0 thresholds and require domain verification.",
                "Missing values are excluded pairwise/column-wise rather than fabricated.",
            ],
        }
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run statistical, EDA, anomaly, and BI analysis.")
    parser.add_argument("--file", required=True, help="Input dataset file.")
    parser.add_argument("--sheet", default=None, help="Worksheet name for XLSX.")
    parser.add_argument("--target", default=None, help="Primary numeric metric column.")
    parser.add_argument("--date-col", default=None, help="Date column for time-series analysis.")
    parser.add_argument("--group-by", default=None, help="Category column for group comparison.")
    parser.add_argument("--root", default=None, help="Approved workspace root.")
    args = parser.parse_args(argv)

    try:
        policy = WorkspacePolicy.from_paths(allowed_root=args.root)
        ds = load_dataset(args.file, policy=policy, sheet_name=args.sheet)
        result = run_comprehensive_analysis(
            ds,
            target_col=args.target,
            date_col=args.date_col,
            group_by=args.group_by,
        )
        write_json_stdout(result)
        return 0
    except Exception as exc:
        LOGGER.error("Analysis failed: %s", exc)
        write_json_stdout({"error": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
