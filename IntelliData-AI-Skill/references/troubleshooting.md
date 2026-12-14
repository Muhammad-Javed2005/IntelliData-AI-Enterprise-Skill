# Troubleshooting & Platform Notes

## 1. Common Issues & Resolutions

| Symptom | Cause | Resolution |
| :--- | :--- | :--- |
| `Access denied: path escapes approved workspace directory` | Input or output path points outside `--root` (or uses a symlink pointing outside). | Pass `--root <parent_directory>` explicitly or move the dataset inside your active workspace directory. |
| `Unsupported macro-enabled format '.xlsm'` | Workbook contains or allows VBA macros. | Export the data sheet to `.xlsx` (without macros) or `.csv` in Excel/LibreOffice first. |
| `Output file already exists` | Non-destructive protection prevents accidental overwrites. | Choose a new output filename or pass `--overwrite` after confirming with the user. |
| `XLSX export requires openpyxl` / `matplotlib` error | Optional package not yet installed in active Python environment. | Activate your `.venv` and run `pip install -r requirements.txt`, or export to `.csv`, `.json`, `.svg`, or `.html` which work in pure stdlib mode. |
| `Blocked SQL operation` or `Blocked SQL function` | Query attempted DDL/DML, multi-statement `;`, system catalogs, or direct `read_csv()` path access. | Rewrite as a single read-only `SELECT` / `WITH` query referencing the registered table alias (`data` or custom `alias=path`). |
| `Unable to decode file with supported encodings` | File uses UTF-16 or an uncommon legacy codepage. | Convert the file to UTF-8 CSV or inspect binary magic bytes before ingesting. |

## 2. Cross-Platform Notes

- **Windows 10/11 (PowerShell)**: If script execution policy blocks `.venv\Scripts\Activate.ps1`, either run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass; .venv\Scripts\Activate.ps1` or call `.venv\Scripts\python.exe` directly without activation. Quote file paths containing spaces.
- **macOS / Linux**: Ensure Python `3.11+` (`python3 --version`). Create and activate via `python3 -m venv .venv && source .venv/bin/activate`.
- **Dataset Size & Memory Guidance**: CSV/XLSX/JSON files up to 250 MB are permitted by default policy, while standard CLI scripts materialize parsed records in memory. On 8–16 GB RAM desktops, best interactive speed is within ~50–100 MB (hundreds of thousands of rows); use `--max-rows` or custom `iter_csv_chunks()` iteration for larger files.
- **Automated Test Note**: Run `python -m pytest -v -rs` from the Skill root. On Windows accounts lacking Developer Mode or `SeCreateSymbolicLinkPrivilege`, `test_symlink_escape_blocked` skips gracefully while unit-level symlink confinement checks still run and verify blocking logic.
