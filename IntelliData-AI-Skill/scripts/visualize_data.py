"""Local chart recommender and SVG/PNG visualization generator.

Supports bar, horizontal_bar, line, time_series, pie, histogram, scatter, box,
heatmap, and kpi_card visualizations. Generates crisp standalone SVG locally with
zero external binaries, plus high-DPI PNG export via matplotlib when available.

CLI usage:
    python scripts/visualize_data.py --file sales.csv --chart bar --x region --y revenue --output charts/rev_by_region.svg
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from analyze_data import _quantile, compute_correlations
from common import (
    ValidationError,
    WorkspacePolicy,
    escape_html_text,
    get_logger,
    mask_sensitive_value,
    resolve_safe_output_path,
    write_json_stdout,
)
from inspect_data import LoadedDataset, _try_float, _try_parse_date, load_dataset

LOGGER = get_logger("intellidata.visualize")

PALETTE = ("#0F766E", "#1D4ED8", "#D97706", "#DC2626", "#4F46E5", "#059669", "#7C3AED", "#DB2777")
SUPPORTED_CHARTS = {
    "auto",
    "bar",
    "horizontal_bar",
    "line",
    "time_series",
    "pie",
    "histogram",
    "scatter",
    "box",
    "heatmap",
    "kpi",
}


def recommend_chart_spec(dataset: LoadedDataset) -> dict[str, Any]:
    """Select an appropriate chart type based on column types."""
    numeric_cols: list[str] = []
    date_cols: list[str] = []
    cat_cols: list[str] = []
    for col in dataset.columns:
        sample = [r.get(col) for r in dataset.rows[:200] if r.get(col) is not None and str(r.get(col)).strip() != ""]
        if not sample:
            continue
        if sum(1 for v in sample if _try_float(v) is not None) / len(sample) >= 0.8 and not col.lower().endswith("id"):
            numeric_cols.append(col)
        elif sum(1 for v in sample if _try_parse_date(v) is not None) / len(sample) >= 0.8:
            date_cols.append(col)
        else:
            cat_cols.append(col)

    if date_cols and numeric_cols:
        return {"chart": "time_series", "x": date_cols[0], "y": numeric_cols[0], "title": f"{numeric_cols[0]} Over Time"}
    if cat_cols and numeric_cols:
        return {"chart": "bar", "x": cat_cols[0], "y": numeric_cols[0], "title": f"{numeric_cols[0]} by {cat_cols[0]}"}
    if len(numeric_cols) >= 2:
        return {"chart": "scatter", "x": numeric_cols[0], "y": numeric_cols[1], "title": f"{numeric_cols[1]} vs {numeric_cols[0]}"}
    if numeric_cols:
        return {"chart": "histogram", "x": numeric_cols[0], "y": None, "title": f"Distribution of {numeric_cols[0]}"}
    raise ValidationError("No suitable numeric or date columns found for meaningful visualization.")


def _svg_header(width: int, height: int, title: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="{escape_html_text(title)}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="48" y="34" font-family="system-ui, -apple-system, sans-serif" font-size="17" font-weight="600" fill="#0F172A">{escape_html_text(title)}</text>',
    ]


def _render_bar_svg(labels: list[str], values: list[float], title: str, x_label: str, y_label: str, horizontal: bool = False) -> str:
    w, h = 760, 440
    lines = _svg_header(w, h, title)
    ml, mr, mt, mb = (160 if horizontal else 72), 32, 58, 72
    pw, ph = w - ml - mr, h - mt - mb
    max_v = max(max(values), 0.0) if values else 1.0
    min_v = min(min(values), 0.0) if values else 0.0
    span = max(max_v - min_v, 1e-9)

    if not horizontal:
        n = max(1, len(labels))
        slot = pw / n
        bar_w = max(10.0, min(56.0, slot * 0.65))
        zero_y = mt + ph * (max_v / span)
        lines.append(f'<line x1="{ml}" y1="{zero_y:.1f}" x2="{w - mr}" y2="{zero_y:.1f}" stroke="#CBD5E1" stroke-width="1"/>')
        for i, (lbl, val) in enumerate(zip(labels, values)):
            bh = abs(val) / span * ph
            bx = ml + i * slot + (slot - bar_w) / 2
            by = zero_y - bh if val >= 0 else zero_y
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{max(bh, 1.0):.1f}" rx="3" fill="{PALETTE[0]}"/>')
            short = lbl[:14] + ("…" if len(lbl) > 14 else "")
            lines.append(f'<text x="{bx + bar_w / 2:.1f}" y="{h - mb + 18}" text-anchor="middle" font-family="system-ui, sans-serif" font-size="11" fill="#475569">{escape_html_text(short)}</text>')
            lines.append(f'<text x="{bx + bar_w / 2:.1f}" y="{by - 6:.1f}" text-anchor="middle" font-family="monospace" font-size="10" fill="#0F172A">{val:,.2f}</text>')
    else:
        n = max(1, len(labels))
        slot = ph / n
        bar_h = max(10.0, min(32.0, slot * 0.65))
        for i, (lbl, val) in enumerate(zip(labels, values)):
            bw = max(0.0, val) / max(max_v, 1e-9) * pw
            by = mt + i * slot + (slot - bar_h) / 2
            lines.append(f'<rect x="{ml}" y="{by:.1f}" width="{max(bw, 2.0):.1f}" height="{bar_h:.1f}" rx="3" fill="{PALETTE[1]}"/>')
            short = lbl[:20] + ("…" if len(lbl) > 20 else "")
            lines.append(f'<text x="{ml - 8}" y="{by + bar_h / 2 + 4:.1f}" text-anchor="end" font-family="system-ui, sans-serif" font-size="11" fill="#334155">{escape_html_text(short)}</text>')
            lines.append(f'<text x="{ml + bw + 6:.1f}" y="{by + bar_h / 2 + 4:.1f}" font-family="monospace" font-size="10" fill="#0F172A">{val:,.2f}</text>')

    lines.append(f'<text x="{w / 2:.1f}" y="{h - 14}" text-anchor="middle" font-family="system-ui, sans-serif" font-size="12" fill="#475569">{escape_html_text(x_label if not horizontal else y_label)}</text>')
    lines.append("</svg>")
    return "\n".join(lines)


def _render_line_svg(labels: list[str], values: list[float], title: str, x_label: str, y_label: str) -> str:
    w, h = 760, 420
    lines = _svg_header(w, h, title)
    ml, mr, mt, mb = 72, 32, 58, 64
    pw, ph = w - ml - mr, h - mt - mb
    min_v = min(values) if values else 0.0
    max_v = max(values) if values else 1.0
    if max_v == min_v:
        max_v += 1.0
    span = max_v - min_v
    n = len(values)
    pts: list[tuple[float, float]] = []
    for i, val in enumerate(values):
        x = ml + (i / max(1, n - 1)) * pw
        y = mt + ph - ((val - min_v) / span) * ph
        pts.append((x, y))

    lines.append(f'<line x1="{ml}" y1="{mt + ph}" x2="{w - mr}" y2="{mt + ph}" stroke="#CBD5E1" stroke-width="1"/>')
    lines.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt + ph}" stroke="#CBD5E1" stroke-width="1"/>')
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    lines.append(f'<polyline fill="none" stroke="{PALETTE[0]}" stroke-width="2.5" points="{poly}"/>')

    step = max(1, n // 8)
    for i, (x, y) in enumerate(pts):
        lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="{PALETTE[0]}"/>')
        if i % step == 0 or i == n - 1:
            lines.append(f'<text x="{x:.1f}" y="{mt + ph + 18}" text-anchor="middle" font-family="system-ui, sans-serif" font-size="10" fill="#475569">{escape_html_text(labels[i][:12])}</text>')

    lines.append(f'<text x="{ml - 8}" y="{mt + 8}" text-anchor="end" font-family="monospace" font-size="10" fill="#475569">{max_v:,.1f}</text>')
    lines.append(f'<text x="{ml - 8}" y="{mt + ph}" text-anchor="end" font-family="monospace" font-size="10" fill="#475569">{min_v:,.1f}</text>')
    lines.append(f'<text x="{w / 2:.1f}" y="{h - 14}" text-anchor="middle" font-family="system-ui, sans-serif" font-size="12" fill="#475569">{escape_html_text(x_label)} vs {escape_html_text(y_label)}</text>')
    lines.append("</svg>")
    return "\n".join(lines)


def _render_scatter_svg(xs: list[float], ys: list[float], title: str, x_label: str, y_label: str) -> str:
    w, h = 760, 420
    lines = _svg_header(w, h, title)
    ml, mr, mt, mb = 72, 32, 58, 64
    pw, ph = w - ml - mr, h - mt - mb
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    sx = max(max_x - min_x, 1e-9)
    sy = max(max_y - min_y, 1e-9)

    lines.append(f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#F8FAFC" stroke="#E2E8F0"/>')
    # Downsample if huge
    stride = max(1, len(xs) // 800)
    for xv, yv in list(zip(xs, ys))[::stride]:
        cx = ml + ((xv - min_x) / sx) * pw
        cy = mt + ph - ((yv - min_y) / sy) * ph
        lines.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3.5" fill="{PALETTE[1]}" fill-opacity="0.72"/>')

    lines.append(f'<text x="{w / 2:.1f}" y="{h - 14}" text-anchor="middle" font-family="system-ui, sans-serif" font-size="12" fill="#475569">{escape_html_text(x_label)} / {escape_html_text(y_label)}</text>')
    lines.append("</svg>")
    return "\n".join(lines)


def _render_pie_svg(labels: list[str], values: list[float], title: str) -> str:
    w, h = 720, 400
    lines = _svg_header(w, h, title)
    total = sum(max(v, 0.0) for v in values) or 1.0
    cx, cy, r = 210, 215, 130
    angle = -math.pi / 2
    for i, (lbl, val) in enumerate(zip(labels, values)):
        frac = max(val, 0.0) / total
        if frac <= 0:
            continue
        sweep = frac * 2 * math.pi
        if frac >= 0.9999:
            lines.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{PALETTE[i % len(PALETTE)]}"/>')
        else:
            x1, y1 = cx + r * math.cos(angle), cy + r * math.sin(angle)
            x2, y2 = cx + r * math.cos(angle + sweep), cy + r * math.sin(angle + sweep)
            large = 1 if sweep > math.pi else 0
            lines.append(
                f'<path d="M {cx} {cy} L {x1:.2f} {y1:.2f} A {r} {r} 0 {large} 1 {x2:.2f} {y2:.2f} Z" fill="{PALETTE[i % len(PALETTE)]}"/>'
            )
        angle += sweep
        ly = 90 + i * 26
        lines.append(f'<rect x="390" y="{ly - 10}" width="12" height="12" rx="2" fill="{PALETTE[i % len(PALETTE)]}"/>')
        lines.append(f'<text x="410" y="{ly}" font-family="system-ui, sans-serif" font-size="12" fill="#1E293B">{escape_html_text(lbl[:24])} ({frac * 100:.1f}%)</text>')
    lines.append("</svg>")
    return "\n".join(lines)


def _render_heatmap_svg(matrix: dict[str, dict[str, float | None]], title: str) -> str:
    cols = list(matrix.keys())[:8]
    n = len(cols)
    cell = 52
    ml, mt = 140, 80
    w, h = ml + n * cell + 40, mt + n * cell + 60
    lines = _svg_header(w, h, title)
    for r_idx, rc in enumerate(cols):
        lines.append(f'<text x="{ml - 8}" y="{mt + r_idx * cell + cell / 2 + 4:.1f}" text-anchor="end" font-family="system-ui, sans-serif" font-size="11" fill="#334155">{escape_html_text(rc[:16])}</text>')
        for c_idx, cc in enumerate(cols):
            val = matrix.get(rc, {}).get(cc)
            if r_idx == 0:
                lines.append(f'<text x="{ml + c_idx * cell + cell / 2:.1f}" y="{mt - 10}" text-anchor="middle" font-family="system-ui, sans-serif" font-size="10" fill="#334155">{escape_html_text(cc[:10])}</text>')
            if val is None:
                fill = "#F1F5F9"
                txt = "N/A"
            else:
                alpha = min(0.85, max(0.12, abs(val)))
                fill = f"rgba(15, 118, 110, {alpha:.2f})" if val >= 0 else f"rgba(220, 38, 38, {alpha:.2f})"
                txt = f"{val:.2f}"
            x, y = ml + c_idx * cell, mt + r_idx * cell
            lines.append(f'<rect x="{x}" y="{y}" width="{cell - 2}" height="{cell - 2}" rx="3" fill="{fill}"/>')
            lines.append(f'<text x="{x + (cell - 2) / 2:.1f}" y="{y + (cell - 2) / 2 + 4:.1f}" text-anchor="middle" font-family="monospace" font-size="11" fill="#0F172A">{txt}</text>')
    lines.append("</svg>")
    return "\n".join(lines)


def _render_box_svg(col: str, values: list[float], title: str) -> str:
    w, h = 680, 320
    lines = _svg_header(w, h, title)
    s = sorted(values)
    q1, med, q3 = _quantile(s, 0.25), statistics.median(s), _quantile(s, 0.75)
    iqr = q3 - q1
    w_lo = max(s[0], q1 - 1.5 * iqr)
    w_hi = min(s[-1], q3 + 1.5 * iqr)
    span = max(s[-1] - s[0], 1e-9)
    ml, pw = 64, w - 128

    def sx(v: float) -> float:
        return ml + ((v - s[0]) / span) * pw

    cy = 170
    lines.append(f'<line x1="{sx(w_lo):.1f}" y1="{cy}" x2="{sx(w_hi):.1f}" y2="{cy}" stroke="#475569" stroke-width="2"/>')
    lines.append(f'<rect x="{sx(q1):.1f}" y="{cy - 32}" width="{max(2.0, sx(q3) - sx(q1)):.1f}" height="64" fill="#CCFBF1" stroke="#0F766E" stroke-width="2"/>')
    lines.append(f'<line x1="{sx(med):.1f}" y1="{cy - 32}" x2="{sx(med):.1f}" y2="{cy + 32}" stroke="#0F172A" stroke-width="2.5"/>')
    lines.append(f'<text x="{sx(s[0]):.1f}" y="{cy + 58}" text-anchor="middle" font-family="monospace" font-size="11" fill="#475569">min {s[0]:,.2f}</text>')
    lines.append(f'<text x="{sx(med):.1f}" y="{cy - 44}" text-anchor="middle" font-family="monospace" font-size="11" fill="#0F172A">median {med:,.2f}</text>')
    lines.append(f'<text x="{sx(s[-1]):.1f}" y="{cy + 58}" text-anchor="middle" font-family="monospace" font-size="11" fill="#475569">max {s[-1]:,.2f}</text>')
    lines.append("</svg>")
    return "\n".join(lines)


def generate_chart(
    dataset: LoadedDataset,
    *,
    chart_type: str = "auto",
    x_col: str | None = None,
    y_col: str | None = None,
    title: str | None = None,
    output_path: Path | None = None,
    top_n: int = 12,
) -> dict[str, Any]:
    """Generate a local SVG (and optionally PNG via matplotlib) visualization."""
    if chart_type not in SUPPORTED_CHARTS:
        raise ValidationError(f"Unsupported chart type '{chart_type}'.")

    if chart_type == "auto":
        rec = recommend_chart_spec(dataset)
        chart_type = rec["chart"]
        x_col = x_col or rec["x"]
        y_col = y_col or rec["y"]
        title = title or rec["title"]

    chart_title = title or f"{chart_type.replace('_', ' ').title()} ({x_col or ''} {y_col or ''})".strip()
    svg_content = ""

    if chart_type in {"bar", "horizontal_bar", "pie"}:
        if not x_col or not y_col:
            raise ValidationError(f"Chart '{chart_type}' requires both --x and --y columns.")
        groups: dict[str, float] = defaultdict(float)
        for r in dataset.rows:
            k = r.get(x_col)
            v = _try_float(r.get(y_col))
            if k is not None and v is not None:
                groups[str(mask_sensitive_value(x_col, k))] += v
        sorted_items = sorted(groups.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
        labels = [k for k, _ in sorted_items]
        vals = [round(v, 4) for _, v in sorted_items]
        if chart_type == "pie":
            svg_content = _render_pie_svg(labels, vals, chart_title)
        else:
            svg_content = _render_bar_svg(labels, vals, chart_title, x_col, y_col, horizontal=(chart_type == "horizontal_bar"))

    elif chart_type in {"line", "time_series"}:
        if not x_col or not y_col:
            raise ValidationError(f"Chart '{chart_type}' requires both --x and --y columns.")
        agg: dict[str, float] = defaultdict(float)
        for r in dataset.rows:
            xv = r.get(x_col)
            yv = _try_float(r.get(y_col))
            if xv is not None and yv is not None:
                d = _try_parse_date(xv)
                key = f"{d.year:04d}-{d.month:02d}" if (chart_type == "time_series" and d is not None) else str(xv)
                agg[key] += yv
        ordered = sorted(agg.items(), key=lambda kv: kv[0])
        svg_content = _render_line_svg([k for k, _ in ordered], [round(v, 4) for _, v in ordered], chart_title, x_col, y_col)

    elif chart_type == "histogram":
        col = x_col or y_col
        if not col:
            raise ValidationError("Histogram requires --x column.")
        nums = [n for n in (_try_float(r.get(col)) for r in dataset.rows) if n is not None]
        if not nums:
            raise ValidationError(f"Column '{col}' has no numeric values.")
        lo, hi = min(nums), max(nums)
        bins = min(12, max(5, int(math.sqrt(len(nums)))))
        width = max((hi - lo) / bins, 1e-9)
        counts = [0] * bins
        for v in nums:
            idx = min(bins - 1, int((v - lo) / width))
            counts[idx] += 1
        labels = [f"{lo + i * width:.1f}" for i in range(bins)]
        svg_content = _render_bar_svg(labels, [float(c) for c in counts], chart_title, col, "Frequency")

    elif chart_type == "scatter":
        if not x_col or not y_col:
            raise ValidationError("Scatter plot requires --x and --y numeric columns.")
        xs, ys = [], []
        for r in dataset.rows:
            xv, yv = _try_float(r.get(x_col)), _try_float(r.get(y_col))
            if xv is not None and yv is not None:
                xs.append(xv)
                ys.append(yv)
        if not xs:
            raise ValidationError("No valid numeric pairs found for scatter plot.")
        svg_content = _render_scatter_svg(xs, ys, chart_title, x_col, y_col)

    elif chart_type == "box":
        col = x_col or y_col
        if not col:
            raise ValidationError("Box plot requires --x numeric column.")
        nums = [n for n in (_try_float(r.get(col)) for r in dataset.rows) if n is not None]
        if not nums:
            raise ValidationError(f"Column '{col}' has no numeric values.")
        svg_content = _render_box_svg(col, nums, chart_title)

    elif chart_type == "heatmap":
        num_cols = [
            c
            for c in dataset.columns
            if sum(1 for r in dataset.rows[:100] if _try_float(r.get(c)) is not None) >= max(3, int(len(dataset.rows[:100]) * 0.7))
        ]
        if len(num_cols) < 2:
            raise ValidationError("Heatmap requires at least 2 numeric columns.")
        corr = compute_correlations(dataset, num_cols)
        svg_content = _render_heatmap_svg(corr["matrix"], chart_title)

    elif chart_type == "kpi":
        col = y_col or x_col
        if not col:
            raise ValidationError("KPI card requires --y numeric column.")
        nums = [n for n in (_try_float(r.get(col)) for r in dataset.rows) if n is not None]
        total = sum(nums) if nums else 0.0
        mean_v = statistics.fmean(nums) if nums else 0.0
        svg_content = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 440 180" width="440" height="180">'
            f'<rect width="100%" height="100%" rx="8" fill="#0F172A"/>'
            f'<text x="28" y="42" font-family="system-ui, sans-serif" font-size="14" fill="#94A3B8">{escape_html_text(chart_title)}</text>'
            f'<text x="28" y="96" font-family="monospace" font-size="34" font-weight="700" fill="#F8FAFC">{total:,.2f}</text>'
            f'<text x="28" y="138" font-family="system-ui, sans-serif" font-size="13" fill="#CBD5E1">Mean: {mean_v:,.2f} across {len(nums)} records</text>'
            f'</svg>'
        )

    out_written: str | None = None
    if output_path is not None:
        ext = output_path.suffix.lower()
        if ext == ".svg":
            output_path.write_text(svg_content, encoding="utf-8")
            out_written = str(output_path)
        elif ext in {".png", ".jpg", ".pdf"}:
            _export_matplotlib_raster(dataset, chart_type, x_col, y_col, chart_title, output_path, top_n)
            out_written = str(output_path)
        else:
            raise ValidationError(f"Unsupported image format '{ext}'. Use .svg, .png, or .pdf.")

    return {
        "chart_type": chart_type,
        "title": chart_title,
        "output_file": out_written,
        "svg": svg_content,
    }


def _export_matplotlib_raster(
    dataset: LoadedDataset,
    chart_type: str,
    x_col: str | None,
    y_col: str | None,
    title: str,
    output_path: Path,
    top_n: int,
) -> None:
    """Export PNG/PDF using matplotlib Agg backend when installed."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise RuntimeError(
            "Raster PNG/PDF chart export requires matplotlib. Install dependencies with: pip install -r requirements.txt"
        ) from exc

    fig, ax = plt.subplots(figsize=(8.5, 4.8), dpi=140)
    if chart_type in {"bar", "horizontal_bar"} and x_col and y_col:
        groups: dict[str, float] = defaultdict(float)
        for r in dataset.rows:
            k, v = r.get(x_col), _try_float(r.get(y_col))
            if k is not None and v is not None:
                groups[str(mask_sensitive_value(x_col, k))] += v
        items = sorted(groups.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
        labels, vals = [k for k, _ in items], [v for _, v in items]
        if chart_type == "horizontal_bar":
            ax.barh(labels[::-1], vals[::-1], color=PALETTE[1])
            ax.set_xlabel(y_col)
        else:
            ax.bar(labels, vals, color=PALETTE[0])
            ax.set_ylabel(y_col)
            plt.xticks(rotation=25, ha="right")
    elif chart_type == "scatter" and x_col and y_col:
        xs, ys = [], []
        for r in dataset.rows:
            xv, yv = _try_float(r.get(x_col)), _try_float(r.get(y_col))
            if xv is not None and yv is not None:
                xs.append(xv)
                ys.append(yv)
        ax.scatter(xs, ys, alpha=0.7, color=PALETTE[1])
        ax.set_xlabel(x_col)
        ax.set_ylabel(y_col)
    elif chart_type in {"line", "time_series"} and x_col and y_col:
        agg: dict[str, float] = defaultdict(float)
        for r in dataset.rows:
            xv, yv = r.get(x_col), _try_float(r.get(y_col))
            if xv is not None and yv is not None:
                d = _try_parse_date(xv)
                key = f"{d.year:04d}-{d.month:02d}" if (chart_type == "time_series" and d is not None) else str(xv)
                agg[key] += yv
        ordered = sorted(agg.items(), key=lambda kv: kv[0])
        ax.plot([k for k, _ in ordered], [v for _, v in ordered], marker="o", color=PALETTE[0])
        plt.xticks(rotation=30, ha="right")
        ax.set_ylabel(y_col)
    elif chart_type == "pie" and x_col and y_col:
        groups: dict[str, float] = defaultdict(float)
        for r in dataset.rows:
            k, v = r.get(x_col), _try_float(r.get(y_col))
            if k is not None and v is not None and v > 0:
                groups[str(mask_sensitive_value(x_col, k))] += v
        items = sorted(groups.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
        labels, vals = [k for k, _ in items], [v for _, v in items]
        if vals:
            ax.pie(vals, labels=labels, autopct="%1.1f%%", colors=list(PALETTE[: len(vals)]))
    elif chart_type == "box":
        col = x_col or y_col
        nums = [n for n in (_try_float(r.get(col)) for r in dataset.rows) if n is not None] if col else []
        ax.boxplot(nums, vert=False)
        ax.set_xlabel(col or "Value")
    elif chart_type == "heatmap":
        num_cols = [
            c
            for c in dataset.columns
            if sum(1 for r in dataset.rows[:100] if _try_float(r.get(c)) is not None) >= max(3, int(len(dataset.rows[:100]) * 0.7))
        ][:8]
        corr = compute_correlations(dataset, num_cols)["matrix"]
        mat = [[(corr[rc][cc] if corr[rc][cc] is not None else 0.0) for cc in num_cols] for rc in num_cols]
        im = ax.imshow(mat, vmin=-1.0, vmax=1.0, cmap="RdYlGn")
        ax.set_xticks(range(len(num_cols)), labels=num_cols, rotation=25, ha="right")
        ax.set_yticks(range(len(num_cols)), labels=num_cols)
        fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    elif chart_type == "kpi":
        col = y_col or x_col
        nums = [n for n in (_try_float(r.get(col)) for r in dataset.rows) if n is not None] if col else []
        total = sum(nums) if nums else 0.0
        mean_v = statistics.fmean(nums) if nums else 0.0
        ax.axis("off")
        ax.text(0.05, 0.58, f"{total:,.2f}", fontsize=28, fontweight="bold", color="#0F172A")
        ax.text(0.05, 0.30, f"Mean: {mean_v:,.2f} across {len(nums)} records", fontsize=12, color="#475569")
    else:
        col = x_col or y_col
        nums = [n for n in (_try_float(r.get(col)) for r in dataset.rows) if n is not None] if col else []
        ax.hist(nums, bins=12, color=PALETTE[0], edgecolor="white")
        ax.set_xlabel(col or "Value")
        ax.set_ylabel("Frequency")

    ax.set_title(title, fontsize=13, fontweight="bold")
    fig.tight_layout()
    fig.savefig(output_path)
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate local visualizations from datasets.")
    parser.add_argument("--file", required=True)
    parser.add_argument("--sheet", default=None)
    parser.add_argument("--chart", choices=sorted(SUPPORTED_CHARTS), default="auto")
    parser.add_argument("--x", default=None)
    parser.add_argument("--y", default=None)
    parser.add_argument("--title", default=None)
    parser.add_argument("--output", default=None, help="Output .svg or .png path.")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--root", default=None)
    args = parser.parse_args(argv)

    try:
        policy = WorkspacePolicy.from_paths(allowed_root=args.root)
        ds = load_dataset(args.file, policy=policy, sheet_name=args.sheet)
        out_path = resolve_safe_output_path(args.output, policy=policy, overwrite=args.overwrite) if args.output else None
        res = generate_chart(
            ds,
            chart_type=args.chart,
            x_col=args.x,
            y_col=args.y,
            title=args.title,
            output_path=out_path,
        )
        # Avoid printing massive SVG raw markup when saved to file
        if out_path is not None:
            res = {k: v for k, v in res.items() if k != "svg"}
        write_json_stdout(res)
        return 0
    except Exception as exc:
        LOGGER.error("Visualization failed: %s", exc)
        write_json_stdout({"error": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
