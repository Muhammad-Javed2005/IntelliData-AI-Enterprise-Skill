# IntelliData AI – Enterprise Data Analytics Skill

A standalone, locally executing AI Agent Skill for enterprise-grade data ingestion, profiling, cleaning, declarative ETL transformation, read-only DuckDB analytical SQL, statistical EDA, visualization, and automated executive reporting.

## Key Capabilities

- **Multi-Format Ingestion**: Chunked CSV/TSV reading (`iter_csv_chunks` for custom streaming consumers) plus `load_dataset` with automatic delimiter, header, and encoding detection (`utf-8-sig`, `utf-8`, `cp1252`, `latin-1`), macro-free multi-sheet Excel (`.xlsx` via `openpyxl` or pure-Python XML fallback), and JSON / nested JSON / NDJSON with optional flattening.
- **Automated Data Profiling**: Row/column counts, type inference, missing values, duplicates, numeric distributions, date ranges, identifier detection, PII flagging, and prompt-injection pattern alerts across headers and sampled cells.
- **Non-Destructive Cleaning & Transform IR**: Dry-run preview mode, configurable missing-value imputation, deduplication, ISO-8601 date normalization, safe AST-based expression filtering/derivation (no `eval`), multi-file joins, dataset comparison, and schema validation.
- **Local DuckDB Analytical SQL Engine**: In-memory DuckDB SQL querying (with read-only SQLite fallback) across single or multiple local files with `sqlglot` AST read-only validation, `enable_external_access = false`, timeouts, and row caps.
- **Advanced Analytics & BI**: Descriptive statistics, percentiles/IQR, Pearson correlation matrices, IQR & Z-score outlier detection, monthly time-series growth & linear trend projections, quantile segmentation, and evidence-based insights.
- **Local Visualizations & Automated Reports**: Native SVG + optional `matplotlib` PNG/PDF charts (`bar`, `horizontal_bar`, `line`, `time_series`, `pie`, `histogram`, `scatter`, `box`, `heatmap`, `kpi`) and self-contained HTML, JSON, CSV, XLSX reports, plus a concise 1-page summary PDF report.

## Installation

1. Ensure **Python 3.11+** is installed (`python3 --version` on macOS/Linux; `python --version` or `py -3 --version` on Windows).
2. Unzip `IntelliData-AI-Enterprise-Skill.zip` into your agent's skills folder (e.g., `.claude/skills/intellidata-ai-enterprise-analytics/`, `.codex/skills/`, `.cursor/skills/`), or upload directly to Agensi.
3. Install Python dependencies in a virtual environment:

```bash
# Linux / macOS
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

```powershell
# Windows PowerShell
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
# Or run without activating: .venv\Scripts\python.exe scripts\inspect_data.py --file .\sales.csv --root .
```

## Quick Usage Examples

```bash
# 1. Inspect and profile a CSV or Excel sheet
python scripts/inspect_data.py --file ./sales.csv --root .

# 2. Query with read-only DuckDB SQL
python scripts/sql_engine.py --file data=./sales.csv --query "SELECT region, SUM(revenue) AS total FROM data GROUP BY region ORDER BY total DESC LIMIT 5" --root .

# 3. Clean data safely (preview first, write to separate file)
python scripts/clean_data.py --file ./sales.csv --drop-duplicates --missing-strategy fill_median --output ./intellidata_outputs/sales_clean.csv --root .

# 4. Generate an HTML executive report with embedded charts
python scripts/generate_report.py --file ./sales.csv --format html --output ./intellidata_outputs/report.html --root .
```

## Security Model

- **Zero External Uploads**: All files stay strictly on your machine; no telemetry or hosted APIs are used.
- **Path & Symlink Confinement**: Input, transform-plan, and output files must resolve within `--root`, and symlinks are blocked.
- **SQL Read-Only Guardrails**: Multi-statements, DDL/DML/session commands (`DROP`, `DELETE`, `INSERT`, `COPY`, `ATTACH`, `PRAGMA`, `SET`, `USE`), system catalog tables (`sqlite_master`, `duckdb_*`), and file/network SQL functions (`read_csv`, `read_csv_objects`, `sniff_csv`, `glob`, `http_get`) are blocked at AST validation time.
- **Export Hardening**: HTML reports and SVG charts escape all dataset strings against XSS; CSV/XLSX exports neutralize spreadsheet formula prefixes (`=`, `+`, `-`, `@`, `\t`, `\r`, including after leading whitespace).

## Practical Limitations

- **File Size & Memory Model**: Default security limit is **250 MB** per input file (`DEFAULT_MAX_FILE_SIZE_BYTES`), configurable via `WorkspacePolicy`. Note that while `iter_csv_chunks()` streams CSV files in 25,000-row batches, the standard CLI commands (`inspect_data.py`, `analyze_data.py`, `clean_data.py`, `transform_data.py`, and `sql_engine.py`) call `load_dataset()` and materialize rows in memory (and as a `pandas` DataFrame for DuckDB). Practical comfort on typical 8–16 GB RAM machines is ~50–100 MB (hundreds of thousands of rows, verified in tests at 50,000 rows in <15s); multi-hundred-MB files require sufficient host RAM or `--max-rows` / custom `iter_csv_chunks()` streaming.
- **Optional Dependencies**: Pure Python 3.11+ stdlib mode supports CSV/TSV/JSON/NDJSON/XLSX reading, SQLite fallback SQL queries, statistics, SVG charts, and HTML/JSON/CSV reports. Exporting `.xlsx` requires `openpyxl`; `.png`/`.jpg`/`.pdf` exports require `matplotlib`.
- **PDF Output Scope**: `generate_report.py --format pdf` renders a concise 1-page text summary (`Measured Facts` and `Recommendations`); use `--format html` for the full multi-section report with statistics tables and embedded SVG charts.

## Output Structure

All generated artifacts are placed in `./intellidata_outputs/` (or your explicit `--output` path within `--root`), leaving original input files untouched.

## Running Automated Tests

```bash
python -m pytest -v -rs
```

> **Windows Test Note**: `test_symlink_escape_blocked` in `tests/test_file_security.py` attempts to create a real OS symlink via `os.symlink`. On Windows accounts without Developer Mode or `SeCreateSymbolicLinkPrivilege`, that OS-level test skips (`pytest.skip`) while deterministic policy-level symlink unit tests run unconditionally on all platforms.
