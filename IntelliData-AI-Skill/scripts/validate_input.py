"""Input validation, magic-byte inspection, encoding detection, and security checks.

CLI usage:
    python scripts/validate_input.py --file path/to/data.csv [--root .]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from common import (
    BLOCKED_MACRO_EXTENSIONS,
    DEFAULT_MAX_UNZIPPED_BYTES,
    DEFAULT_MAX_ZIP_RATIO,
    SUPPORTED_EXTENSIONS,
    ValidationError,
    WorkspacePolicy,
    get_logger,
    resolve_safe_input_path,
    write_json_stdout,
)

LOGGER = get_logger("intellidata.validate")

CANDIDATE_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")


@dataclass
class ValidationReport:
    valid: bool
    file_name: str
    extension: str
    detected_format: str
    file_size_bytes: int
    encoding: str | None
    is_empty: bool
    warnings: list[str]
    errors: list[str]
    metadata: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def detect_encoding(path: Path, sample_bytes: int = 65536) -> str:
    """Detect readable text encoding across UTF-8, UTF-8-SIG, CP1252, and Latin-1."""
    raw = path.read_bytes()[:sample_bytes]
    if b"\x00" in raw:
        raise ValidationError("Binary NUL bytes detected inside text dataset.")
    for enc in CANDIDATE_ENCODINGS:
        try:
            raw.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    raise ValidationError("Unable to decode file with supported encodings (UTF-8, CP1252, Latin-1).")


def _validate_xlsx_zip_safety(path: Path) -> dict[str, Any]:
    """Validate XLSX container structure, block VBA macros, and defend against archive bombs."""
    with path.open("rb") as fh:
        magic = fh.read(4)
    if magic[:2] != b"PK":
        raise ValidationError("Invalid XLSX file signature (not a valid ZIP container).")

    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            total_uncompressed = 0
            total_compressed = 0
            has_workbook = False
            has_macros = False
            sheet_entries = 0

            total_actual_read = 0
            for info in infos:
                # Reject path traversal inside archive members
                if ".." in Path(info.filename).parts or info.filename.startswith("/"):
                    raise ValidationError(f"Unsafe archive member path in XLSX: {info.filename}")

                total_uncompressed += info.file_size
                total_compressed += max(info.compress_size, 1)

                if total_uncompressed > DEFAULT_MAX_UNZIPPED_BYTES:
                    raise ValidationError("XLSX uncompressed size exceeds safety ceiling (zip bomb protection).")

                lower = info.filename.lower()
                if "vbaproject.bin" in lower or (lower.endswith(".bin") and "vba" in lower):
                    has_macros = True
                if lower == "xl/workbook.xml":
                    has_workbook = True
                if lower.startswith("xl/worksheets/sheet") and lower.endswith(".xml"):
                    sheet_entries += 1

                # Stream-read actual bytes to catch spoofed ZIP header file_size bombs and XML entity declarations
                with zf.open(info, "r") as member:
                    head_chunk = member.read(65536)
                    total_actual_read += len(head_chunk)
                    if lower.endswith(".xml") and (b"<!DOCTYPE" in head_chunk.upper() or b"<!ENTITY" in head_chunk.upper()):
                        raise ValidationError(f"Unsafe XML declaration (DOCTYPE/ENTITY) rejected in {info.filename}.")
                    while True:
                        chunk = member.read(65536)
                        if not chunk:
                            break
                        total_actual_read += len(chunk)
                        if total_actual_read > DEFAULT_MAX_UNZIPPED_BYTES:
                            raise ValidationError("XLSX decompressed stream exceeds safety ceiling (zip bomb protection).")

            ratio = max(total_uncompressed, total_actual_read) / max(total_compressed, 1)
            if ratio > DEFAULT_MAX_ZIP_RATIO and max(total_uncompressed, total_actual_read) > 10 * 1024 * 1024:
                raise ValidationError("XLSX compression ratio exceeds safety threshold.")
            if has_macros:
                raise ValidationError("Macro-enabled content detected inside workbook; macro execution is prohibited.")
            if not has_workbook:
                raise ValidationError("Malformed XLSX: missing xl/workbook.xml.")

            return {
                "archive_entries": len(infos),
                "uncompressed_bytes": total_actual_read,
                "worksheet_xml_count": sheet_entries,
            }
    except zipfile.BadZipFile as exc:
        raise ValidationError("Corrupted XLSX archive: unable to open ZIP structure.") from exc


def _validate_csv_sample(path: Path, encoding: str) -> dict[str, Any]:
    """Check CSV delimiter sniffing and malformed row consistency."""
    sample_lines: list[str] = []
    with path.open("r", encoding=encoding, errors="strict", newline="") as fh:
        for _ in range(100):
            line = fh.readline()
            if not line:
                break
            sample_lines.append(line)

    non_empty = [ln for ln in sample_lines if ln.strip()]
    if not non_empty:
        return {"empty_content": True, "delimiter": ",", "malformed_rows_sampled": 0}

    sample_text = "".join(non_empty[:25])
    delimiter = ","
    if path.suffix.lower() == ".tsv":
        delimiter = "\t"
    else:
        try:
            dialect = csv.Sniffer().sniff(sample_text, delimiters=",;\t|")
            delimiter = dialect.delimiter
        except csv.Error:
            # Fallback frequency heuristic
            counts = {d: non_empty[0].count(d) for d in (",", ";", "\t", "|")}
            best = max(counts.items(), key=lambda x: x[1])
            if best[1] > 0:
                delimiter = best[0]

    reader = csv.reader(non_empty, delimiter=delimiter)
    rows = list(reader)
    expected_cols = len(rows[0]) if rows else 0
    malformed = sum(1 for r in rows[1:] if len(r) != expected_cols)
    return {
        "empty_content": False,
        "delimiter": delimiter,
        "sample_columns": expected_cols,
        "malformed_rows_sampled": malformed,
    }


def _validate_json_sample(path: Path, encoding: str, is_lines: bool) -> dict[str, Any]:
    """Validate JSON or NDJSON/JSONL structure safely."""
    text = path.read_text(encoding=encoding, errors="strict").strip()
    if not text:
        return {"empty_content": True, "json_kind": "empty"}

    if is_lines:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        bad_lines = 0
        for idx, line in enumerate(lines[:200], start=1):
            try:
                json.loads(line)
            except json.JSONDecodeError:
                bad_lines += 1
        if bad_lines == len(lines[:200]):
            raise ValidationError("Invalid NDJSON/JSONL: no valid JSON lines found.")
        return {"empty_content": False, "json_kind": "ndjson", "bad_lines_sampled": bad_lines}

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        # Check if user accidentally gave NDJSON with .json extension
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if len(lines) > 1:
            try:
                json.loads(lines[0])
                json.loads(lines[1])
                return {"empty_content": False, "json_kind": "ndjson_in_json_ext", "bad_lines_sampled": 0}
            except json.JSONDecodeError:
                pass
        raise ValidationError(f"Malformed JSON file: {exc.msg} at line {exc.lineno}.") from exc

    kind = "array" if isinstance(parsed, list) else "object" if isinstance(parsed, dict) else "scalar"
    if kind == "scalar":
        raise ValidationError("JSON root must be an object or array of records.")
    return {"empty_content": False, "json_kind": kind}


def validate_file(file_path: str | Path, policy: WorkspacePolicy | None = None) -> ValidationReport:
    """Validate an input dataset file for safety, format integrity, and encoding."""
    warnings: list[str] = []
    errors: list[str] = []
    metadata: dict[str, Any] = {}

    resolved = resolve_safe_input_path(file_path, policy=policy)
    ext = resolved.suffix.lower()
    size = resolved.stat().st_size

    if ext in BLOCKED_MACRO_EXTENSIONS:
        raise ValidationError(
            f"Unsupported macro-enabled format '{ext}'. Convert to .xlsx without macros or .csv."
        )
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValidationError(
            f"Unsupported file extension '{ext}'. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}."
        )

    if size == 0:
        return ValidationReport(
            valid=False,
            file_name=resolved.name,
            extension=ext,
            detected_format=ext.lstrip("."),
            file_size_bytes=0,
            encoding=None,
            is_empty=True,
            warnings=["File is 0 bytes (empty)."],
            errors=["Dataset file is empty."],
            metadata={},
        )

    encoding: str | None = None
    detected_format = "csv"
    is_empty = False

    if ext == ".xlsx":
        detected_format = "xlsx"
        metadata = _validate_xlsx_zip_safety(resolved)
        if metadata.get("worksheet_xml_count", 0) == 0:
            is_empty = True
            warnings.append("Workbook contains no worksheets.")
    elif ext in {".csv", ".tsv", ".txt"}:
        detected_format = "tsv" if ext == ".tsv" else "csv"
        encoding = detect_encoding(resolved)
        metadata = _validate_csv_sample(resolved, encoding)
        is_empty = bool(metadata.get("empty_content"))
        if is_empty:
            warnings.append("CSV file contains no non-empty rows.")
        if metadata.get("malformed_rows_sampled", 0) > 0:
            warnings.append(
                f"Detected {metadata['malformed_rows_sampled']} rows with inconsistent column counts in sample."
            )
    elif ext in {".json", ".jsonl", ".ndjson"}:
        detected_format = "ndjson" if ext in {".jsonl", ".ndjson"} else "json"
        encoding = detect_encoding(resolved)
        metadata = _validate_json_sample(resolved, encoding, is_lines=(ext in {".jsonl", ".ndjson"}))
        is_empty = bool(metadata.get("empty_content"))
        if metadata.get("json_kind") == "ndjson_in_json_ext":
            detected_format = "ndjson"
            warnings.append("File has .json extension but contains JSON Lines / NDJSON records.")
        if metadata.get("bad_lines_sampled", 0) > 0:
            warnings.append(f"Detected {metadata['bad_lines_sampled']} malformed JSON lines in sample.")

    if is_empty:
        errors.append("Dataset contains no records.")

    return ValidationReport(
        valid=len(errors) == 0,
        file_name=resolved.name,
        extension=ext,
        detected_format=detected_format,
        file_size_bytes=size,
        encoding=encoding,
        is_empty=is_empty,
        warnings=warnings,
        errors=errors,
        metadata=metadata,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a dataset file before ingestion.")
    parser.add_argument("--file", required=True, help="Path to input CSV, XLSX, or JSON/NDJSON file.")
    parser.add_argument("--root", default=None, help="Approved workspace root directory.")
    args = parser.parse_args(argv)

    try:
        policy = WorkspacePolicy.from_paths(allowed_root=args.root)
        report = validate_file(args.file, policy=policy)
        write_json_stdout(report.to_dict())
        return 0 if report.valid else 2
    except Exception as exc:
        LOGGER.error("Validation failed: %s", exc)
        write_json_stdout({"valid": False, "error": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
