"""Automated multi-format analytical report generator (HTML, JSON, CSV, XLSX, PDF).

Enforces strict HTML XSS escaping on all untrusted dataset values and formula-injection
neutralization on tabular exports. Clearly separates measured facts from recommendations.

CLI usage:
    python scripts/generate_report.py --file sales.csv --format html --output reports/sales_report.html
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

from analyze_data import run_comprehensive_analysis
from clean_data import export_records
from common import (
    ValidationError,
    WorkspacePolicy,
    escape_html_text,
    get_logger,
    resolve_safe_output_path,
    write_json_stdout,
)
from inspect_data import load_dataset, profile_dataset
from visualize_data import generate_chart

LOGGER = get_logger("intellidata.report")

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "report-template.html"


def _build_html_report(
    title: str,
    profile_payload: dict[str, Any],
    analysis_payload: dict[str, Any],
    chart_svgs: list[dict[str, str]],
) -> str:
    """Render an XSS-safe self-contained HTML analytical report."""
    prof = profile_payload["data"]
    anal = analysis_payload["data"]
    overview = anal["dataset_overview"]

    kpi_cards_html = "".join(
        f'<div class="kpi"><div class="kpi-label">{escape_html_text(lbl)}</div>'
        f'<div class="kpi-value">{escape_html_text(val)}</div></div>'
        for lbl, val in [
            ("Total Rows", f"{prof['row_count']:,}"),
            ("Columns", str(prof["column_count"])),
            ("Duplicate Rows", f"{prof['duplicate_rows']:,}"),
            ("PII Flagged Cols", str(len(prof["potential_pii_columns"]))),
        ]
    )

    facts_html = "".join(f"<li>{escape_html_text(f)}</li>" for f in anal["measured_facts"])
    recs_html = "".join(f"<li>{escape_html_text(r)}</li>" for r in anal["recommendations"])
    limits_html = "".join(f"<li>{escape_html_text(l)}</li>" for l in anal["limitations_and_methodology"])
    warnings_html = (
        "".join(f"<li>{escape_html_text(w)}</li>" for w in prof["quality_warnings"])
        or "<li>No critical structural or quality warnings detected.</li>"
    )

    stats_rows = []
    for col_name, st in anal["descriptive_statistics"].items():
        stats_rows.append(
            "<tr>"
            f"<td>{escape_html_text(col_name)}</td>"
            f"<td class='num'>{st['count']:,}</td>"
            f"<td class='num'>{st['mean']:,.4f}</td>"
            f"<td class='num'>{st['median']:,.4f}</td>"
            f"<td class='num'>{st['std_dev']:,.4f}</td>"
            f"<td class='num'>{st['min']:,.4f}</td>"
            f"<td class='num'>{st['max']:,.4f}</td>"
            "</tr>"
        )
    stats_table = "".join(stats_rows) or "<tr><td colspan='7'>No numeric columns available.</td></tr>"

    anomaly_items: list[str] = []
    for col_name, info in anal["outliers"].items():
        anomaly_items.append(
            f"<li><strong>{escape_html_text(col_name)}</strong>: "
            f"{info['iqr_outlier_count']} IQR outliers (bounds [{info['iqr_bounds']['lower']}, {info['iqr_bounds']['upper']}]), "
            f"{info['z_score_outlier_count']} Z-score (&ge;3&sigma;) outliers.</li>"
        )
    anomalies_html = "".join(anomaly_items) or "<li>No statistical outliers detected under IQR or Z-score thresholds.</li>"

    charts_html = "".join(
        f'<div class="chart-card"><h3>{escape_html_text(c["title"])}</h3>{c["svg"]}</div>'
        for c in chart_svgs
    )

    if TEMPLATE_PATH.exists():
        template = TEMPLATE_PATH.read_text(encoding="utf-8")
    else:
        template = (
            "<!doctype html><html><head><meta charset='utf-8'><title>{{REPORT_TITLE}}</title></head>"
            "<body><h1>{{REPORT_TITLE}}</h1>{{KPI_CARDS}}<ul>{{MEASURED_FACTS}}</ul>"
            "<table>{{STATS_ROWS}}</table><ul>{{ANOMALIES}}</ul>{{CHARTS}}<ul>{{RECOMMENDATIONS}}</ul>"
            "<ul>{{QUALITY_WARNINGS}}</ul><ul>{{LIMITATIONS}}</ul></body></html>"
        )

    replacements = {
        "{{REPORT_TITLE}}": escape_html_text(title),
        "{{GENERATED_AT}}": escape_html_text(dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")),
        "{{SOURCE_FORMAT}}": escape_html_text(str(prof["source_format"]).upper()),
        "{{KPI_CARDS}}": kpi_cards_html,
        "{{MEASURED_FACTS}}": facts_html,
        "{{QUALITY_WARNINGS}}": warnings_html,
        "{{STATS_ROWS}}": stats_table,
        "{{ANOMALIES}}": anomalies_html,
        "{{CHARTS}}": charts_html,
        "{{RECOMMENDATIONS}}": recs_html,
        "{{LIMITATIONS}}": limits_html,
        "{{NUMERIC_COLS}}": escape_html_text(", ".join(overview["numeric_columns"]) or "None"),
        "{{CATEGORICAL_COLS}}": escape_html_text(", ".join(overview["categorical_columns"]) or "None"),
    }
    rendered = template
    for key, val in replacements.items():
        rendered = rendered.replace(key, val)
    return rendered


def generate_report(
    file_path: str | Path,
    *,
    output_path: str | Path,
    output_format: str = "html",
    policy: WorkspacePolicy | None = None,
    sheet_name: str | None = None,
    target_col: str | None = None,
    date_col: str | None = None,
    group_by: str | None = None,
    title: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate a complete analytical report in HTML, JSON, CSV, XLSX, or PDF."""
    ds = load_dataset(file_path, policy=policy, sheet_name=sheet_name)
    prof = profile_dataset(ds)
    anal = run_comprehensive_analysis(ds, target_col=target_col, date_col=date_col, group_by=group_by)

    out_resolved = resolve_safe_output_path(output_path, policy=policy, overwrite=overwrite)
    report_title = title or f"IntelliData Analytical Report — {Path(file_path).name}"
    fmt = output_format.lower()

    if fmt == "json":
        bundle = {
            "title": report_title,
            "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "profile": prof["data"],
            "analysis": anal["data"],
        }
        out_resolved.write_text(json.dumps(bundle, indent=2, default=str, ensure_ascii=False), encoding="utf-8")

    elif fmt in {"csv", "xlsx"}:
        stats_cols = ["column", "count", "mean", "median", "std_dev", "min", "max", "iqr"]
        stats_rows = [
            {"column": col, **{k: v for k, v in st.items() if k in stats_cols}}
            for col, st in anal["data"]["descriptive_statistics"].items()
        ]
        export_records(stats_cols, stats_rows, out_resolved, neutralize_formulas=True)

    elif fmt == "html":
        chart_svgs: list[dict[str, str]] = []
        try:
            auto_chart = generate_chart(ds, chart_type="auto")
            chart_svgs.append({"title": auto_chart["title"], "svg": auto_chart["svg"]})
        except Exception:
            pass
        if len(anal["data"]["dataset_overview"]["numeric_columns"]) >= 2:
            try:
                hm = generate_chart(ds, chart_type="heatmap", title="Numeric Correlation Matrix")
                chart_svgs.append({"title": hm["title"], "svg": hm["svg"]})
            except Exception:
                pass
        html_doc = _build_html_report(report_title, prof, anal, chart_svgs)
        out_resolved.write_text(html_doc, encoding="utf-8")

    elif fmt == "pdf":
        # Render concise 1-page summary PDF via matplotlib PdfPages (zero external binary required)
        try:
            import matplotlib

            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            from matplotlib.backends.backend_pdf import PdfPages
        except ImportError as exc:
            raise RuntimeError(
                "PDF report export requires matplotlib. Install dependencies with: pip install -r requirements.txt"
            ) from exc

        with PdfPages(out_resolved) as pdf:
            fig = plt.figure(figsize=(8.27, 11.69))
            fig.text(0.08, 0.94, report_title, fontsize=15, fontweight="bold")
            y = 0.88
            for line in ["Measured Facts:"] + [f"• {f}" for f in anal["data"]["measured_facts"]] + ["", "Recommendations:"] + [f"• {r}" for r in anal["data"]["recommendations"]]:
                fig.text(0.08, y, line[:105], fontsize=10)
                y -= 0.032
                if y < 0.08:
                    break
            pdf.savefig(fig)
            plt.close(fig)
    else:
        raise ValidationError(f"Unsupported report format '{fmt}'. Use html, json, csv, xlsx, or pdf.")

    return {
        "status": "generated",
        "format": fmt,
        "output_file": str(out_resolved),
        "rows_analyzed": prof["data"]["row_count"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate formatted analytical reports.")
    parser.add_argument("--file", required=True)
    parser.add_argument("--sheet", default=None)
    parser.add_argument("--format", choices=["html", "json", "csv", "xlsx", "pdf"], default="html")
    parser.add_argument("--output", required=True)
    parser.add_argument("--target", default=None)
    parser.add_argument("--date-col", default=None)
    parser.add_argument("--group-by", default=None)
    parser.add_argument("--title", default=None)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--root", default=None)
    args = parser.parse_args(argv)

    try:
        policy = WorkspacePolicy.from_paths(allowed_root=args.root)
        res = generate_report(
            args.file,
            output_path=args.output,
            output_format=args.format,
            policy=policy,
            sheet_name=args.sheet,
            target_col=args.target,
            date_col=args.date_col,
            group_by=args.group_by,
            title=args.title,
            overwrite=args.overwrite,
        )
        write_json_stdout(res)
        return 0
    except Exception as exc:
        LOGGER.error("Report generation failed: %s", exc)
        write_json_stdout({"error": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
