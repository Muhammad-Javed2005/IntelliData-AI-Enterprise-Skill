"""Performance and scalability verification tests on synthetic medium/large datasets."""

from __future__ import annotations

import time
from pathlib import Path

from common import WorkspacePolicy
from inspect_data import iter_csv_chunks, load_dataset
from sql_engine import execute_sql_query


def test_chunked_csv_and_duckdb_aggregation_50k_rows(tmp_path: Path) -> None:
    csv_path = tmp_path / "large_50k.csv"
    lines = ["id,segment,amount"]
    for i in range(50_000):
        seg = ("Enterprise", "MidMarket", "SMB")[i % 3]
        lines.append(f"{i},{seg},{(i % 500) + 10}")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    t0 = time.perf_counter()
    chunk_count = 0
    total_rows = 0
    for _, chunk, _, _ in iter_csv_chunks(csv_path, encoding="utf-8", delimiter=",", chunk_size=10_000):
        chunk_count += 1
        total_rows += len(chunk)
    assert chunk_count == 5
    assert total_rows == 50_000

    policy = WorkspacePolicy.from_paths(allowed_root=tmp_path)
    ds = load_dataset(csv_path, policy=policy)
    res = execute_sql_query(
        {"data": ds},
        "SELECT segment, COUNT(*) AS cnt, SUM(amount) AS total FROM data GROUP BY segment ORDER BY total DESC",
    )
    elapsed = time.perf_counter() - t0
    assert res["row_count"] == 3
    assert elapsed < 15.0
