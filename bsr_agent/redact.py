"""
GL Name Redactor - PII stripping for GL transaction exports.

Wraps the standalone redactor as a BSR Agent sub-command.
Removes personally identifiable names from the Memo and Description columns
of a NetSuite GL transaction export, replacing them with deterministic IDs.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


# ---------------------------------------------------------------------------
# Configuration constants
# ---------------------------------------------------------------------------

ID_PATTERNS = [
    re.compile(r"\bSTF-\d+\b", re.IGNORECASE),
    re.compile(r"\bVND-\d+\b", re.IGNORECASE),
    re.compile(r"\bPRSN-\d+\b", re.IGNORECASE),
    re.compile(r"\bVEND-\d+\b", re.IGNORECASE),
    re.compile(r"\bINV-[A-Z0-9-]+\b", re.IGNORECASE),
    re.compile(r"\bGRN-[A-Z0-9-]+\b", re.IGNORECASE),
    re.compile(r"\bPO-[A-Z0-9-]+\b", re.IGNORECASE),
    re.compile(r"\bJE-\d+\b", re.IGNORECASE),
]

STOP_WORDS = {
    "field", "advance", "salary", "petty", "cash", "expense", "expenses",
    "reimbursement", "payment", "payments", "receipt", "receipts", "invoice",
    "credit", "debit", "transfer", "refund", "accrual", "prepayment",
    "adjustment", "journal", "entry", "reversal", "deposit", "withdrawal",
    "project", "program", "grant", "office", "country", "department",
    "branch", "ledger", "account", "balance", "opening", "closing",
    "monthly", "quarterly", "annual", "total", "subtotal", "report",
    "summary", "schedule", "voucher", "cheque", "check", "memo",
    "kes", "ugx", "tzs", "zmw", "rwf", "ghs", "ngn", "usd", "eur", "gbp",
    "mxn", "pen", "cop", "php", "bdt", "mmk", "vat", "tax", "paye",
    "nssf", "nhif", "nita", "withholding",
    "ipa", "innovations", "poverty", "action",
    "kenya", "uganda", "tanzania", "rwanda", "ghana", "philippines",
    "mexico", "zambia", "malawi", "nigeria", "bangladesh", "myanmar",
    "colombia", "peru", "burkina", "faso", "cote", "ivoire", "mali",
    "liberia", "sierra", "leone", "nairobi", "mombasa", "kisumu",
    "kampala", "accra", "manila", "north", "south", "east", "west",
    "central", "regional", "headquarters", "head", "hq",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept",
    "oct", "nov", "dec",
    "to", "for", "from", "via", "and", "the", "of", "in", "on", "by",
    "ltd", "limited", "company", "co", "inc", "corp", "group", "services",
    "agency", "bank", "limited",
}

NAME_SHAPED_PATTERN = re.compile(
    r"\b([A-Z][a-z]{1,}(?:\s+[A-Z][a-z]{1,}){1,3})\b"
)

MAPPING_REQUIRED_COLUMNS = ["Name", "Type", "ID"]
MAPPING_VALID_TYPES = {"Staff", "Vendor", "Third Party"}


# ---------------------------------------------------------------------------
# PII pattern types and config loader
# ---------------------------------------------------------------------------

@dataclass
class PiiPattern:
    """A typed regex pattern for non-name PII found in free-text fields."""
    label: str          # e.g. "phone_ke" — used as PII_Type in audit log
    pattern: re.Pattern
    token: str          # replacement token, e.g. "[PHONE_KE]"


def load_redaction_config(path: "Path | None") -> dict:
    """Load YAML redaction config; return safe defaults when no file is given."""
    defaults: dict = {
        "structured_pii_columns": [],
        "scan_columns": ["Memo", "Description"],
        "pii_patterns": {},
    }
    if path is None or not Path(path).exists():
        return defaults
    try:
        import yaml
        with open(path, "r") as f:
            data = yaml.safe_load(f) or {}
        return {**defaults, **data}
    except Exception as exc:
        print(f"WARNING: Could not load redaction config {path}: {exc}", file=sys.stderr)
        return defaults


def _build_pii_patterns(patterns_dict: dict) -> list[PiiPattern]:
    """Compile PiiPattern objects from the pii_patterns config dict."""
    result = []
    for label, raw_pattern in patterns_dict.items():
        try:
            compiled = re.compile(raw_pattern)
            token = f"[{label.upper().replace('_', '-')}]"
            result.append(PiiPattern(label=label, pattern=compiled, token=token))
        except re.error as exc:
            print(f"WARNING: Invalid PII pattern '{label}': {exc}", file=sys.stderr)
    return result


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------

def load_mapping(path: Path) -> pd.DataFrame:
    """Load and validate the Name to ID mapping table."""
    if not path.exists():
        raise ValueError(f"Mapping file not found: {path}")

    df = pd.read_excel(path)
    df.columns = [str(c).strip() for c in df.columns]

    missing = [c for c in MAPPING_REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Mapping file is missing required columns: {missing}. Expected: {MAPPING_REQUIRED_COLUMNS}")

    df = df.dropna(subset=["Name", "ID"], how="all").copy()
    df["Name"] = df["Name"].astype(str).str.strip()
    df["Type"] = df["Type"].astype(str).str.strip()
    df["ID"] = df["ID"].astype(str).str.strip()

    blank_names = df["Name"].eq("") | df["Name"].str.lower().eq("nan")
    blank_ids = df["ID"].eq("") | df["ID"].str.lower().eq("nan")
    if blank_names.any() or blank_ids.any():
        bad = df[blank_names | blank_ids]
        raise ValueError(f"Mapping file has {len(bad)} rows with blank Name or ID.")

    invalid_types = df[~df["Type"].isin(MAPPING_VALID_TYPES)]
    if len(invalid_types):
        bad_values = invalid_types["Type"].unique().tolist()
        raise ValueError(f"Mapping file has invalid Type values: {bad_values}. Allowed: {sorted(MAPPING_VALID_TYPES)}")

    df["_name_lower"] = df["Name"].str.lower()
    dup_mask = df["_name_lower"].duplicated(keep=False)
    if dup_mask.any():
        dups = df.loc[dup_mask, "Name"].unique().tolist()
        raise ValueError(f"Mapping file has duplicate names: {dups}")
    df = df.drop(columns=["_name_lower"])
    return df


def load_gl_export(path: Path, sheet=0) -> pd.DataFrame:
    """Load the GL export. Reads the first sheet by default."""
    if not path.exists():
        raise ValueError(f"GL file not found: {path}")
    result = pd.read_excel(path, sheet_name=sheet, dtype=str)
    if isinstance(result, dict):
        result = next(iter(result.values()))
    df = result.fillna("")
    return df


# ---------------------------------------------------------------------------
# Core redaction logic
# ---------------------------------------------------------------------------

def build_pattern_list(mapping: pd.DataFrame) -> list[tuple]:
    """Build regex patterns sorted by name length descending."""
    rows = mapping.to_dict("records")
    rows.sort(key=lambda r: len(r["Name"]), reverse=True)
    patterns = []
    for r in rows:
        escaped = re.escape(r["Name"])
        pattern = re.compile(rf"\b{escaped}\b", re.IGNORECASE)
        patterns.append((pattern, r["ID"], r["Name"]))
    return patterns


def mask_id_strings(text: str) -> tuple:
    """Temporarily replace existing IDs with placeholders."""
    placeholders = []
    def _replace(match):
        placeholders.append(match.group(0))
        return f"__IDPLACEHOLDER_{len(placeholders) - 1}__"
    masked = text
    for pat in ID_PATTERNS:
        masked = pat.sub(_replace, masked)
    return masked, placeholders


def restore_id_strings(text: str, placeholders: list) -> str:
    """Put the original IDs back."""
    for idx, original in enumerate(placeholders):
        text = text.replace(f"__IDPLACEHOLDER_{idx}__", original)
    return text


def redact_text(text: str, patterns: list) -> tuple:
    """Apply all patterns to a single text cell."""
    if not text or not isinstance(text, str):
        return text, []
    masked, placeholders = mask_id_strings(text)
    substitutions = []
    for pattern, replacement_id, original_name in patterns:
        if pattern.search(masked):
            count = len(pattern.findall(masked))
            masked = pattern.sub(replacement_id, masked)
            substitutions.append({
                "original_name": original_name, "replaced_with": replacement_id,
                "occurrences": count,
            })
    result = restore_id_strings(masked, placeholders)
    return result, substitutions


def flag_candidates(text: str) -> list:
    """Return name-shaped strings that remain after redaction."""
    if not text or not isinstance(text, str):
        return []
    candidates = []
    for match in NAME_SHAPED_PATTERN.finditer(text):
        candidate = match.group(1)
        words = candidate.split()
        if any(w.lower() in STOP_WORDS for w in words):
            continue
        candidates.append(candidate)
    return candidates


# ---------------------------------------------------------------------------
# Auto-detection helpers
# ---------------------------------------------------------------------------

def auto_detect_names(df: pd.DataFrame, target_columns: list) -> list[tuple[str, int]]:
    """Scan target columns and return unique name-shaped candidates with occurrence counts."""
    from collections import Counter
    counts: Counter = Counter()
    for col in target_columns:
        if col not in df.columns:
            continue
        for text in df[col]:
            for candidate in flag_candidates(str(text)):
                counts[candidate] += 1
    return sorted(counts.items(), key=lambda x: (-x[1], x[0]))


def generate_auto_mapping(
    names: list[str],
    default_type: str = "Staff",
    prefix: str = "PRSN",
) -> pd.DataFrame:
    """Build a mapping DataFrame from detected names with auto-assigned IDs."""
    rows = [
        {"Name": name, "Type": default_type, "ID": f"{prefix}-{i:03d}"}
        for i, name in enumerate(names, start=1)
    ]
    return pd.DataFrame(rows, columns=["Name", "Type", "ID"])


def redact_pii_patterns(text: str, pii_patterns: list[PiiPattern]) -> tuple:
    """Replace typed PII (phones, emails, tax IDs) in a text cell before name matching.

    Returns (redacted_text, list[dict]) where each dict has pii_type, token, occurrences.
    Runs before name-matching so PII tokens don't accidentally trigger name detection.
    """
    if not text or not isinstance(text, str) or not pii_patterns:
        return text, []
    result = text
    hits = []
    for p in pii_patterns:
        matches = p.pattern.findall(result)
        if matches:
            count = len(matches)
            result = p.pattern.sub(p.token, result)
            hits.append({"pii_type": p.label, "token": p.token, "occurrences": count})
    return result, hits


def redact_structured_column(
    series: "pd.Series",
    col_name: str,
    id_counter: int = 1,
) -> tuple:
    """Replace every cell in a structured PII column with a deterministic ID.

    Returns (new_series, substitution_rows, next_counter).
    Each unique non-empty value gets a stable ID like 'COL-001'.
    """
    value_to_id: dict = {}
    new_values = []
    substitution_rows = []
    counter = id_counter

    for idx, val in series.items():
        text = str(val).strip()
        if not text or text.lower() in ("nan", "none", ""):
            new_values.append(val)
            continue
        if text not in value_to_id:
            value_to_id[text] = f"COL-{counter:03d}"
            counter += 1
        replacement = value_to_id[text]
        new_values.append(replacement)
        substitution_rows.append({
            "Row": idx + 2,
            "Column": col_name,
            "Original_Snippet": _short(text),
            "Substitution": f"[structured] -> {replacement}",
            "Occurrences": 1,
            "PII_Type": "structured",
        })

    import pandas as _pd
    return _pd.Series(new_values, index=series.index), substitution_rows, counter


# ---------------------------------------------------------------------------
# Processing pipeline
# ---------------------------------------------------------------------------

def process_dataframe(df, target_columns, patterns,
                      pii_patterns=None, structured_columns=None,
                      progress_callback=None):
    """Run the three-layer redaction pipeline.

    Stage 1: structured_columns — entire column value replaced with deterministic ID.
    Stage 2: pii_patterns — typed regex (phone, email, tax ID) applied before names.
    Stage 3: patterns — name-based mapping replacement (existing behaviour).

    Args:
        progress_callback: Optional callable(stage: str, current: int, total: int)
            called at the start of each column to report progress.
    """
    cleaned = df.copy()
    audit_rows = []
    unresolved_rows = []

    structured_cols = list(structured_columns or [])
    target_cols = [c for c in target_columns if c in cleaned.columns]
    total_cols = len(structured_cols) + len(target_cols)
    col_idx = 0

    # Stage 1 — structured PII columns
    col_id_counter = 1
    for col in structured_cols:
        if col not in cleaned.columns:
            print(f"WARNING: structured PII column '{col}' not found. Skipping.", file=sys.stderr)
            continue
        if progress_callback:
            col_idx += 1
            progress_callback(f"Structured: {col}", col_idx, total_cols)
        new_series, struct_rows, col_id_counter = redact_structured_column(
            cleaned[col], col, col_id_counter
        )
        cleaned[col] = new_series
        audit_rows.extend(struct_rows)

    # Stage 2 + 3 — free-text columns
    for col in target_cols:
        if progress_callback:
            col_idx += 1
            progress_callback(f"Redacting: {col}", col_idx, total_cols)
        for idx, original in cleaned[col].items():
            cell = str(original)

            # Stage 2: typed PII patterns (phone, email, tax ID)
            cell, pii_hits = redact_pii_patterns(cell, pii_patterns or [])
            for h in pii_hits:
                audit_rows.append({
                    "Row": idx + 2, "Column": col,
                    "Original_Snippet": _short(original),
                    "Substitution": f"[{h['pii_type']}] -> {h['token']}",
                    "Occurrences": h["occurrences"],
                    "PII_Type": h["pii_type"],
                })

            # Stage 3: name mapping
            cell, subs = redact_text(cell, patterns)
            for s in subs:
                audit_rows.append({
                    "Row": idx + 2, "Column": col,
                    "Original_Snippet": _short(original),
                    "Substitution": f"{s['original_name']} -> {s['replaced_with']}",
                    "Occurrences": s["occurrences"],
                    "PII_Type": "Name",
                })

            cleaned.at[idx, col] = cell

            # Unresolved name candidates
            masked_cell, _ = mask_id_strings(cell)
            for c in flag_candidates(masked_cell):
                unresolved_rows.append({
                    "Row": idx + 2, "Column": col,
                    "Candidate": c, "Surrounding_Text": _short(cell),
                })

    return cleaned, audit_rows, unresolved_rows


def _short(text, length=120):
    text = str(text).replace("\n", " ").replace("\r", " ").strip()
    return text[:length - 3] + "..." if len(text) > length else text


# ---------------------------------------------------------------------------
# Output writers
# ---------------------------------------------------------------------------

def _style_header(ws, ncols):
    fill = PatternFill("solid", fgColor="1F4E78")
    font = Font(bold=True, color="FFFFFF", name="Arial", size=11)
    align = Alignment(horizontal="left", vertical="center", wrap_text=True)
    for col_idx in range(1, ncols + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = fill
        cell.font = font
        cell.alignment = align
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"


def _autosize_columns(ws, df, max_width=60):
    for i, col in enumerate(df.columns, start=1):
        max_len = max([len(str(col))] + [len(str(v)) for v in df[col].astype(str).tolist()])
        ws.column_dimensions[get_column_letter(i)].width = min(max_len + 2, max_width)


def write_excel(df, path, sheet_name="Data"):
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]
    for j, col in enumerate(df.columns, start=1):
        ws.cell(row=1, column=j, value=str(col))
    for i, row in enumerate(df.itertuples(index=False), start=2):
        for j, val in enumerate(row, start=1):
            ws.cell(row=i, column=j, value=val if val != "" else None)
    _style_header(ws, len(df.columns))
    _autosize_columns(ws, df)
    wb.save(path)


def write_audit_log(audit_rows, unresolved_rows, metadata, path):
    wb = Workbook()
    ws_meta = wb.active
    ws_meta.title = "Run Metadata"
    ws_meta.cell(row=1, column=1, value="Field")
    ws_meta.cell(row=1, column=2, value="Value")
    for i, (k, v) in enumerate(metadata.items(), start=2):
        ws_meta.cell(row=i, column=1, value=k)
        ws_meta.cell(row=i, column=2, value=str(v))
    _style_header(ws_meta, 2)
    ws_meta.column_dimensions["A"].width = 28
    ws_meta.column_dimensions["B"].width = 60

    ws_sub = wb.create_sheet("Substitutions")
    sub_cols = ["Row", "Column", "PII_Type", "Original_Snippet", "Substitution", "Occurrences"]
    for j, c in enumerate(sub_cols, start=1):
        ws_sub.cell(row=1, column=j, value=c)
    for i, r in enumerate(audit_rows, start=2):
        for j, c in enumerate(sub_cols, start=1):
            ws_sub.cell(row=i, column=j, value=r.get(c, ""))
    _style_header(ws_sub, len(sub_cols))

    ws_un = wb.create_sheet("Unresolved Candidates")
    un_cols = ["Row", "Column", "Candidate", "Surrounding_Text"]
    for j, c in enumerate(un_cols, start=1):
        ws_un.cell(row=1, column=j, value=c)
    for i, r in enumerate(unresolved_rows, start=2):
        for j, c in enumerate(un_cols, start=1):
            ws_un.cell(row=i, column=j, value=r.get(c, ""))
    _style_header(ws_un, len(un_cols))
    wb.save(path)


# ---------------------------------------------------------------------------
# CLI integration
# ---------------------------------------------------------------------------

def redact_gl_export(args) -> int:
    """Entry point for the 'bsr redact' CLI command."""
    # Load redaction config — try explicit arg, then default path
    cfg_path = getattr(args, "redact_config", None)
    if cfg_path is None:
        default_cfg = Path("configs/redaction_config.yaml")
        if default_cfg.exists():
            cfg_path = default_cfg
    redact_cfg = load_redaction_config(cfg_path)

    try:
        gl = load_gl_export(args.gl_file)
    except ValueError as e:
        print(f"ERROR loading GL file: {e}", file=sys.stderr)
        return 1

    # Column resolution: explicit wizard selection > config > legacy args
    if getattr(args, "target_columns", None):
        scan_cols = args.target_columns
    else:
        scan_cols = redact_cfg["scan_columns"]

    present = [c for c in scan_cols if c in gl.columns]
    if not present:
        print(f"ERROR: None of {scan_cols} found in GL columns: {list(gl.columns)}", file=sys.stderr)
        return 1

    # Mapping resolution: NER auto-detection generates the mapping; a prior
    # mapping (if given) is merged so entities keep their IDs across runs.
    # A pre-built mapping DataFrame (from the wizard) bypasses detection.
    prior_mapping = None
    if getattr(args, "mapping", None) is not None:
        try:
            prior_mapping = load_mapping(args.mapping)
        except ValueError as e:
            print(f"ERROR loading mapping: {e}", file=sys.stderr)
            return 1

    generated_mapping_path = None
    detection_engine = "Prior mapping only"
    confidence = getattr(args, "confidence", None)
    persons_detected = vendors_detected = 0

    if getattr(args, "prebuilt_mapping", None) is not None:
        mapping = args.prebuilt_mapping
        detection_engine = getattr(args, "detection_engine", "Wizard-reviewed")
    else:
        from . import ner

        if confidence is None:
            confidence = ner.DEFAULT_CONFIDENCE
        try:
            print("Detecting names and vendors (NER)...")
            entities = ner.detect_entities(gl, present, confidence=confidence)
        except ner.NerModelNotAvailable as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 1
        mapping = ner.generate_ner_mapping(entities, prior_mapping=prior_mapping)
        persons_detected = sum(1 for e in entities if e.entity_type == "PERSON")
        vendors_detected = sum(1 for e in entities if e.entity_type == "ORGANIZATION")
        detection_engine = (
            "NER (presidio+spacy) merged with prior mapping"
            if prior_mapping is not None else "NER (presidio+spacy)"
        )
        if len(mapping) == 0:
            print("WARNING: no names or vendors detected; only pattern/structured redaction will apply.", file=sys.stderr)

    pii_patterns = _build_pii_patterns(redact_cfg.get("pii_patterns", {}))
    structured_columns = [c for c in redact_cfg.get("structured_pii_columns", []) if c in gl.columns]

    print(f"Mapping contains {len(mapping)} names.")
    print(f"Loaded GL file with {len(gl)} rows")
    print(f"Scanning free-text columns: {present}")
    if structured_columns:
        print(f"Structured PII columns: {structured_columns}")
    if pii_patterns:
        print(f"Pattern types active: {[p.label for p in pii_patterns]}")

    patterns = build_pattern_list(mapping)
    cleaned, audit_rows, unresolved_rows = process_dataframe(
        gl, present, patterns,
        pii_patterns=pii_patterns,
        structured_columns=structured_columns,
    )

    total_cells_scanned = len(gl) * len(present)
    unresolved_rate = len(unresolved_rows) / max(total_cells_scanned, 1)
    # --threshold is documented as a percentage (default 5) but compared
    # against a 0-1 rate; accept either form.
    threshold = args.threshold / 100 if args.threshold > 1 else args.threshold
    threshold_exceeded = unresolved_rate > threshold

    args.output_dir.mkdir(parents=True, exist_ok=True)
    stem = args.gl_file.stem
    redacted_path = args.output_dir / f"{stem}_redacted.xlsx"
    audit_path = args.output_dir / f"{stem}_audit_log.xlsx"

    if detection_engine.startswith("NER") and len(mapping):
        generated_mapping_path = args.output_dir / f"{stem}_generated_mapping.xlsx"
        write_excel(mapping, generated_mapping_path, sheet_name="Mapping")
        print(f"Generated mapping written: {generated_mapping_path}")
        print("Tip: pass this file via --mapping next month to keep IDs consistent.")

    metadata = {
        "Run Timestamp (UTC)": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "GL File": str(args.gl_file),
        "Prior Mapping File": str(args.mapping) if getattr(args, "mapping", None) else "none",
        "Detection Engine": detection_engine,
        "Confidence Threshold": f"{confidence:.2f}" if confidence is not None else "n/a",
        "Persons Detected": persons_detected,
        "Vendors Detected": vendors_detected,
        "Generated Mapping File": str(generated_mapping_path) if generated_mapping_path else "none",
        "Redaction Config": str(cfg_path) if cfg_path else "(defaults)",
        "Mapping Names Loaded": len(mapping),
        "GL Rows Processed": len(gl),
        "Free-Text Columns Scanned": ", ".join(present),
        "Structured PII Columns": ", ".join(structured_columns) if structured_columns else "none",
        "Pattern Types Active": ", ".join(p.label for p in pii_patterns) if pii_patterns else "none",
        "Substitutions Applied": len(audit_rows),
        "Unresolved Candidates": len(unresolved_rows),
        "Unresolved Rate": f"{unresolved_rate:.4f}",
        "Threshold": f"{threshold:.4f}",
        "Threshold Exceeded": threshold_exceeded,
        "Force Flag Used": getattr(args, 'no_fail', False),
        "Redacted File Written": (not threshold_exceeded) or getattr(args, 'no_fail', False),
    }

    write_audit_log(audit_rows, unresolved_rows, metadata, audit_path)
    print(f"Audit log written: {audit_path}")

    if threshold_exceeded and not getattr(args, 'no_fail', False):
        print(f"\nTHRESHOLD EXCEEDED: {len(unresolved_rows)} unresolved candidates ({unresolved_rate:.2%}) above threshold ({threshold:.2%}). Redacted file NOT written.", file=sys.stderr)
        return 2

    write_excel(cleaned, redacted_path, sheet_name="GL Redacted")
    print(f"Redacted GL written:  {redacted_path}")
    print(f"Substitutions applied:  {len(audit_rows)}")
    print(f"Unresolved candidates:  {len(unresolved_rows)}")
    print(f"Unresolved rate:        {unresolved_rate:.2%}")
    return 0