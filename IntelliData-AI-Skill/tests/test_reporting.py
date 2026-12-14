"""Automated tests for SVG/PNG visualizations and HTML/JSON/CSV/XLSX/PDF report generation."""

from __future__ import annotations

from pathlib import Path

from common import WorkspacePolicy
from generate_report import generate_report
from inspect_data import load_dataset
from visualize_data import generate_chart


def test_visualizations_and_reports(tmp_path: Path) -> None:
    csv_path = tmp_path / "data.csv"
    csv_path.write_text(
        "region,date,revenue,cost\n"
        "North,2026-01-10,500,200\n"
        "South,2026-02-10,700,300\n"
        "East,2026-03-10,900,350\n"
        "<script>alert(1)</script>,2026-03-15,100,40\n",
        encoding="utf-8",
    )
    policy = WorkspacePolicy.from_paths(allowed_root=tmp_path, output_dir=tmp_path / "out")
    ds = load_dataset(csv_path, policy=policy)

    svg_out = tmp_path / "out" / "bar.svg"
    svg_out.parent.mkdir(parents=True, exist_ok=True)
    generate_chart(ds, chart_type="bar", x_col="region", y_col="revenue", output_path=svg_out)
    assert svg_out.exists()
    assert "<svg" in svg_out.read_text(encoding="utf-8")

    png_out = tmp_path / "out" / "bar.png"
    generate_chart(ds, chart_type="bar", x_col="region", y_col="revenue", output_path=png_out)
    assert png_out.exists() and png_out.stat().st_size > 1000

    for ctype, kw in [("pie", {"x_col": "region", "y_col": "revenue"}), ("heatmap", {}), ("kpi", {"y_col": "revenue"})]:
        c_out = tmp_path / "out" / f"{ctype}.png"
        generate_chart(ds, chart_type=ctype, output_path=c_out, **kw)
        assert c_out.exists() and c_out.stat().st_size > 1000

    html_out = tmp_path / "out" / "report.html"
    generate_report(csv_path, output_path=html_out, output_format="html", policy=policy)
    html_text = html_out.read_text(encoding="utf-8")
    assert "Executive Summary" in html_text
    assert "<script>alert(1)</script>" not in html_text

    for fmt, ext in [("json", "json"), ("csv", "csv"), ("xlsx", "xlsx"), ("pdf", "pdf")]:
        out_f = tmp_path / "out" / f"rep.{ext}"
        res = generate_report(csv_path, output_path=out_f, output_format=fmt, policy=policy)
        assert res["status"] == "generated"
        assert out_f.exists() and out_f.stat().st_size > 0
