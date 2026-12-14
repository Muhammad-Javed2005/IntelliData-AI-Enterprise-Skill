"""Automated tests for statistical accuracy, correlations, outliers, and time-series analysis."""

from __future__ import annotations

from pathlib import Path

from analyze_data import compute_descriptive_stats, run_comprehensive_analysis
from common import WorkspacePolicy
from inspect_data import load_dataset


def test_descriptive_statistics_exact_values() -> None:
    stats = compute_descriptive_stats([10.0, 20.0, 20.0, 30.0, 40.0])
    assert stats["count"] == 5
    assert stats["min"] == 10.0
    assert stats["max"] == 40.0
    assert stats["range"] == 30.0
    assert stats["mean"] == 24.0
    assert stats["median"] == 20.0
    assert stats["mode"] == 20.0
    assert stats["percentiles"]["p50"] == 20.0


def test_correlation_outliers_and_time_series(tmp_path: Path) -> None:
    csv_path = tmp_path / "metrics.csv"
    rows = [
        "date,category,units,revenue",
        "2026-01-05,Cloud,10,100",
        "2026-01-20,Cloud,12,120",
        "2026-02-10,Cloud,15,150",
        "2026-02-18,Retail,20,200",
        "2026-03-04,Cloud,25,250",
        "2026-03-19,Retail,30,300",
        "2026-04-02,Cloud,35,350",
        "2026-04-14,Retail,40,400",
        "2026-04-28,Retail,999,9990",
    ]
    csv_path.write_text("\n".join(rows), encoding="utf-8")

    policy = WorkspacePolicy.from_paths(allowed_root=tmp_path)
    ds = load_dataset(csv_path, policy=policy)
    res = run_comprehensive_analysis(ds, target_col="revenue", date_col="date", group_by="category")
    data = res["data"]

    corr = data["correlations"]["matrix"]["units"]["revenue"]
    assert corr is not None and corr > 0.99
    assert "revenue" in data["outliers"]
    assert data["time_series"]["trend_direction"] == "upward"
    assert len(data["time_series"]["forecast"]) == 3
    assert data["group_comparison"]["top_categories"][0]["category"] == "Retail"
