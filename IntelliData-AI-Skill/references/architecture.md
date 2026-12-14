# Architecture Reference

## 1. Local-First Design

IntelliData AI Enterprise Data Analytics Skill is architected as a self-contained Python 3.11+ CLI & library toolkit with **zero mandatory external service dependencies**. Every stage—file validation, ingestion, profiling, cleaning, declarative transforms, DuckDB SQL execution, statistical modeling, visualization, and reporting—executes inside the user's local workspace.

## 2. Module Map

| Module | Responsibility |
| :--- | :--- |
| `scripts/common.py` | `WorkspacePolicy`, path & symlink confinement, PII column/value masking, formula-injection neutralization, HTML escaping, PII-redacting logger, isolated temporary workspace cleanup. |
| `scripts/validate_input.py` | Extension allowlisting, macro-workbook rejection, ZIP signature & archive-bomb verification for `.xlsx`, encoding detection (`utf-8-sig`, `utf-8`, `cp1252`, `latin-1`), CSV delimiter sniffing, malformed JSON detection. |
| `scripts/inspect_data.py` | Chunk-based streaming CSV reader, header auto-detection, macro-free `openpyxl` `.xlsx` loader with stdlib XML fallback, nested JSON/NDJSON flattener, dataset profiler, prompt-injection scanner. |
| `scripts/clean_data.py` | Non-destructive cleaning (whitespace, casing, ISO-8601 dates, type casts, missing-value strategies, deduplication, renaming), `--preview` dry-run mode, formula-safe CSV/XLSX/JSON export. |
| `scripts/transform_data.py` | Safe recursive-descent expression parser (no `eval()`/`exec()`), declarative Transform IR (`select`, `rename`, `filter`, `derive`, `sort`, `group_by`, `join`, `limit`), multi-file joins, dataset comparison, schema validation. |
| `scripts/sql_engine.py` | Primary DuckDB in-memory analytical SQL engine (with read-only SQLite fallback), `sqlglot` AST validation, comment stripping, blocked filesystem/system functions, timeouts, and row limits. |
| `scripts/analyze_data.py` | Descriptive stats, percentiles/IQR, Pearson correlations, IQR/Z-score anomaly detection, monthly time-series & linear trend projections, quantile segmentation, and BI facts vs. recommendations. |
| `scripts/visualize_data.py` | Column-type chart recommender, standalone SVG generator, and optional `matplotlib` PNG/PDF rasterizer (`bar`, `horizontal_bar`, `line`, `time_series`, `pie`, `histogram`, `scatter`, `box`, `heatmap`, `kpi`). |
| `scripts/generate_report.py` | Automated report assembler producing XSS-escaped HTML (full multi-section report with embedded charts), JSON, formula-safe CSV/XLSX, and concise 1-page text summary PDFs (via `matplotlib`). |

## 3. Performance & Memory Boundaries

- **Chunked CSV Reading vs. In-Memory Analysis**: `iter_csv_chunks` streams CSV files in configurable batches (`DEFAULT_CSV_CHUNK_SIZE = 25,000` rows) for low-memory custom iteration. Standard CLI entry points (`inspect_data.py`, `analyze_data.py`, `clean_data.py`, `transform_data.py`, `sql_engine.py`) call `load_dataset()`, which materializes rows as Python dicts in RAM (and constructs a `pandas` DataFrame for DuckDB).
- **File Size Limits**: `DEFAULT_MAX_FILE_SIZE_BYTES = 250 MB` serves as a hard input ceiling; `.xlsx` archive decompression streams members up to `500 MB` and checks a `100:1` compression ratio ceiling. Practical comfort on 8–16 GB RAM laptops is ~50–100 MB (verified at 50,000 synthetic rows in <15s).
- **SQL Bounds**: Queries default to `DEFAULT_SQL_MAX_ROWS = 10,000` and `DEFAULT_QUERY_TIMEOUT_SEC = 15.0s` using in-memory DuckDB (or SQLite fallback when DuckDB is not installed).
- **Cross-Platform Path Handling**: All filesystem operations use `pathlib.Path`, supporting Windows 10/11, macOS, and Linux.
