"""
Data ingestion - loads GL, bank, and sub-ledger data, with COA mapping and validation.
"""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path
from typing import Optional, Literal
from dataclasses import dataclass, field
from decimal import Decimal
from datetime import date, datetime
from io import StringIO

import pandas as pd

from .models import Transaction, SourceSystem, TransactionSide, ReconciliationPeriod, Account, AccountType
from .config import load_coa_mappings


# --- GL Loader ---

EXPECTED_GL_COLUMNS = [
    "Transaction Date", "Transaction ID", "GL Code", "GL Name",
    "Debit", "Credit", "Memo", "Description",
]

REQUIRED_GL_COLUMNS = ["Transaction Date", "Transaction ID", "GL Code", "Debit", "Credit"]


class GLLoadError(Exception):
    pass


def load_gl_export(
    file_path: Path,
    sheet_name: Optional[str] = None,
    coa_mapping_path: Optional[Path] = None,
    period_end: Optional[date] = None,
) -> list[Transaction]:
    """Load a redacted GL export from NetSuite."""
    if not file_path.exists():
        raise GLLoadError(f"GL file not found: {file_path}")

    try:
        if sheet_name:
            df = pd.read_excel(file_path, sheet_name=sheet_name, dtype=str)
        else:
            df = pd.read_excel(file_path, dtype=str)
    except Exception as e:
        raise GLLoadError(f"Failed to read GL Excel file: {e}")

    df.columns = [str(c).strip() for c in df.columns]

    missing = [c for c in REQUIRED_GL_COLUMNS if c not in df.columns]
    if missing:
        raise GLLoadError(f"Missing required columns: {missing}. Found: {list(df.columns)}")

    df = df.fillna("")

    coa_mappings = {}
    if coa_mapping_path:
        all_mappings = load_coa_mappings(coa_mapping_path)
        coa_mappings = all_mappings.get(SourceSystem.NETSUITE_GL, {})

    transactions = []
    for idx, row in df.iterrows():
        try:
            txn = _parse_gl_row(row, idx, coa_mappings, period_end)
            if txn:
                transactions.append(txn)
        except Exception as e:
            print(f"WARNING: Skipping row {idx + 2}: {e}", file=__import__('sys').stderr)

    return transactions


def _parse_gl_row(row, row_idx, coa_mappings, period_end=None):
    date_str = str(row.get("Transaction Date", "")).strip()
    if not date_str:
        return None
    try:
        txn_date = date.fromisoformat(date_str.split()[0])
    except ValueError:
        for fmt in ["%m/%d/%Y", "%d/%m/%Y", "%Y-%m-%d", "%m-%d-%Y"]:
            try:
                txn_date = datetime.strptime(date_str, fmt).date()
                break
            except ValueError:
                continue
        else:
            return None

    if period_end and txn_date > period_end:
        return None

    gl_code = str(row.get("GL Code", "")).strip()
    if not gl_code:
        return None

    standard_code = coa_mappings.get(gl_code, gl_code)

    debit_str = str(row.get("Debit", "0")).strip().replace(",", "")
    credit_str = str(row.get("Credit", "0")).strip().replace(",", "")

    try:
        debit = Decimal(debit_str) if debit_str and debit_str != "nan" else Decimal("0")
        credit = Decimal(credit_str) if credit_str and credit_str != "nan" else Decimal("0")
    except Exception:
        return None

    if debit > 0 and credit > 0:
        net = debit - credit
        side = TransactionSide.DEBIT if net >= 0 else TransactionSide.CREDIT
        amount = abs(net)
        print(
            f"WARNING: Row {row_idx + 2} has both debit ({debit}) and credit ({credit}) "
            f"populated; using net {net}.",
            file=sys.stderr,
        )
    elif debit > 0:
        side = TransactionSide.DEBIT
        amount = debit
    elif credit > 0:
        side = TransactionSide.CREDIT
        amount = credit
    else:
        amount = Decimal("0")
        side = TransactionSide.DEBIT

    memo = str(row.get("Memo", "")).strip()
    description = str(row.get("Description", "")).strip()
    full_description = " | ".join(filter(None, [memo, description]))
    txn_id = str(row.get("Transaction ID", "")).strip()
    gl_name = str(row.get("GL Name", "")).strip()

    return Transaction(
        source_system=SourceSystem.NETSUITE_GL,
        source_id=txn_id,
        account_code=standard_code,
        account_name=gl_name,
        transaction_date=txn_date,
        side=side,
        amount=amount,
        currency="USD",
        description=full_description,
        reference=txn_id,
        raw_data=row.to_dict(),
    )


def validate_gl_export(file_path: Path, sheet_name: Optional[str] = None) -> dict:
    """Validate a GL export file without loading all transactions."""
    if not file_path.exists():
        return {"valid": False, "errors": [f"File not found: {file_path}"]}

    try:
        df = pd.read_excel(file_path, sheet_name=sheet_name, nrows=5, dtype=str) if sheet_name else pd.read_excel(file_path, nrows=5, dtype=str)
    except Exception as e:
        return {"valid": False, "errors": [f"Failed to read file: {e}"]}

    df.columns = [str(c).strip() for c in df.columns]
    errors = []
    warnings = []

    missing = [c for c in REQUIRED_GL_COLUMNS if c not in df.columns]
    if missing:
        errors.append(f"Missing required columns: {missing}")

    for col in EXPECTED_GL_COLUMNS:
        if col not in df.columns:
            warnings.append(f"Expected column not found: {col}")

    return {"valid": len(errors) == 0, "errors": errors, "warnings": warnings, "columns_found": list(df.columns)}


def get_gl_summary(file_path: Path, sheet_name: Optional[str] = None) -> dict:
    """Get summary statistics for a GL export."""
    if not file_path.exists():
        return {"error": f"File not found: {file_path}"}

    try:
        df = pd.read_excel(file_path, sheet_name=sheet_name, dtype=str) if sheet_name else pd.read_excel(file_path, dtype=str)
    except Exception as e:
        return {"error": f"Failed to read file: {e}"}

    df.columns = [str(c).strip() for c in df.columns]
    df = df.fillna("")

    total_rows = len(df)
    gl_codes = df["GL Code"].unique().tolist() if "GL Code" in df.columns else []
    unique_refs = df["Transaction ID"].nunique() if "Transaction ID" in df.columns else 0

    return {
        "total_rows": total_rows,
        "unique_gl_codes": len(gl_codes),
        "gl_codes": gl_codes[:20],
        "unique_transaction_ids": unique_refs,
    }


# --- Bank Loader ---

class BankLoadError(Exception):
    pass


def load_bank_statements(
    file_paths, coa_mapping_path=None, period_end=None, account_id=None
) -> list[Transaction]:
    """Load bank statements from one or more files."""
    if isinstance(file_paths, Path):
        file_paths = [file_paths]

    coa_mappings = {}
    if coa_mapping_path:
        all_mappings = load_coa_mappings(coa_mapping_path)
        coa_mappings = all_mappings.get(SourceSystem.BANK_STATEMENT, {})

    all_transactions = []
    for file_path in file_paths:
        fp = Path(file_path)
        if not fp.exists():
            print(f"WARNING: Bank statement file not found: {fp}")
            continue

        if fp.suffix.lower() == ".csv":
            transactions = _load_csv_bank(fp, coa_mappings, period_end, account_id or fp.stem)
        elif fp.suffix.lower() in [".mt940", ".sta", ".swift"]:
            transactions = _load_mt940(fp, coa_mappings, period_end, account_id)
        elif fp.suffix.lower() in [".bai2", ".bai"]:
            transactions = _load_bai2(fp, coa_mappings, period_end, account_id)
        else:
            transactions = _load_csv_bank(fp, coa_mappings, period_end, account_id or fp.stem)

        all_transactions.extend(transactions)

    return all_transactions


def _detect_csv_columns(headers):
    """Detect standard column names from CSV headers."""
    if not headers:
        return {}

    column_map = {}
    headers_lower = [h.lower().strip() for h in headers]

    for i, h in enumerate(headers_lower):
        if any(kw in h for kw in ["date", "posted", "transaction date", "value date"]):
            column_map["date"] = headers[i]
            break

    for i, h in enumerate(headers_lower):
        if any(kw in h for kw in ["description", "memo", "details", "narration", "particulars"]):
            column_map["description"] = headers[i]
            break

    debit_col = credit_col = amount_col = None
    for i, h in enumerate(headers_lower):
        if any(kw in h for kw in ["debit", "withdrawal", "outgoing", "dr"]):
            debit_col = headers[i]
        elif any(kw in h for kw in ["credit", "deposit", "incoming", "cr"]):
            credit_col = headers[i]
        elif any(kw in h for kw in ["amount", "value", "transaction amount"]):
            amount_col = headers[i]

    if debit_col and credit_col:
        column_map["debit"] = debit_col
        column_map["credit"] = credit_col
    elif amount_col:
        column_map["amount"] = amount_col

    for i, h in enumerate(headers_lower):
        if any(kw in h for kw in ["reference", "ref", "check", "cheque", "serial", "txn id", "transaction id"]):
            column_map["reference"] = headers[i]
            break

    for i, h in enumerate(headers_lower):
        if "balance" in h:
            column_map["balance"] = headers[i]
            break

    return column_map


def _parse_date(date_str):
    """Parse date string in various formats."""
    if not date_str:
        return None
    date_str = date_str.strip()
    for fmt in ["%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%m-%d-%Y", "%d-%m-%Y", "%Y%m%d", "%b %d, %Y", "%d %b %Y"]:
        try:
            return datetime.strptime(date_str, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(date_str.replace("Z", "+00:00")).date()
    except Exception:
        return None


def _load_csv_bank(file_path, coa_mappings, period_end, account_id):
    """Load bank statement from CSV format."""
    transactions = []

    with open(file_path, "r", encoding="utf-8-sig") as f:
        sample = f.read(2048)
        f.seek(0)
        sniffer = csv.Sniffer()
        try:
            dialect = sniffer.sniff(sample)
            has_header = sniffer.has_header(sample)
        except Exception:
            dialect = csv.excel
            has_header = True

        reader = csv.DictReader(f, dialect=dialect) if has_header else csv.reader(f, dialect=dialect)

        if has_header and reader.fieldnames:
            column_map = _detect_csv_columns(reader.fieldnames)
            for idx, row in enumerate(reader):
                txn = _parse_csv_row_mapped(row, column_map, idx, coa_mappings, period_end, account_id)
                if txn:
                    transactions.append(txn)
        else:
            rows = list(csv.reader(f, dialect=dialect))
            for idx, row in enumerate(rows):
                txn = _parse_csv_row_positional(row, idx, coa_mappings, period_end, account_id)
                if txn:
                    transactions.append(txn)

    return transactions


def _parse_csv_row_mapped(row, column_map, row_idx, coa_mappings, period_end, account_id):
    """Parse a CSV row using detected column mapping."""
    date_str = str(row.get(column_map.get("date", ""), "")).strip() if "date" in column_map else ""
    if not date_str:
        return None

    txn_date = _parse_date(date_str)
    if not txn_date or (period_end and txn_date > period_end):
        return None

    description = str(row.get(column_map.get("description", ""), "")).strip() if "description" in column_map else ""
    reference = str(row.get(column_map.get("reference", ""), "")).strip() if "reference" in column_map else f"BANK-{row_idx}"

    debit = credit = Decimal("0")
    if "debit" in column_map and "credit" in column_map:
        d_str = str(row.get(column_map["debit"], "0")).strip().replace(",", "").replace("(", "-").replace(")", "")
        c_str = str(row.get(column_map["credit"], "0")).strip().replace(",", "").replace("(", "-").replace(")", "")
        try:
            debit = Decimal(d_str) if d_str and d_str != "nan" else Decimal("0")
            credit = Decimal(c_str) if c_str and c_str != "nan" else Decimal("0")
        except Exception:
            pass
    elif "amount" in column_map:
        a_str = str(row.get(column_map["amount"], "0")).strip().replace(",", "").replace("(", "-").replace(")", "")
        try:
            amount = Decimal(a_str) if a_str and a_str != "nan" else Decimal("0")
            if amount >= 0:
                credit = amount
            else:
                debit = abs(amount)
        except Exception:
            pass

    if debit > 0 and credit == 0:
        side = TransactionSide.DEBIT
        amount = debit
    elif credit > 0 and debit == 0:
        side = TransactionSide.CREDIT
        amount = credit
    elif debit > 0 and credit > 0:
        side = TransactionSide.DEBIT if debit >= credit else TransactionSide.CREDIT
        amount = abs(debit - credit)
    else:
        return None

    standard_code = coa_mappings.get(account_id, "1000")

    return Transaction(
        source_system=SourceSystem.BANK_STATEMENT,
        source_id=reference,
        account_code=standard_code,
        account_name=f"Bank - {account_id}",
        transaction_date=txn_date,
        side=side,
        amount=amount,
        currency="USD",
        description=description,
        reference=reference,
        raw_data=dict(row) if isinstance(row, dict) else {"row": row},
    )


def _parse_csv_row_positional(row, row_idx, coa_mappings, period_end, account_id):
    """Parse CSV row without headers."""
    if len(row) < 3:
        return None

    date_str = str(row[0]).strip()
    description = str(row[1]).strip() if len(row) > 1 else ""
    amount_str = str(row[2]).strip().replace(",", "").replace("(", "-").replace(")", "")
    reference = str(row[3]).strip() if len(row) > 3 else f"BANK-{row_idx}"

    txn_date = _parse_date(date_str)
    if not txn_date or (period_end and txn_date > period_end):
        return None

    try:
        amount = Decimal(amount_str) if amount_str else Decimal("0")
    except Exception:
        return None

    if amount >= 0:
        side = TransactionSide.CREDIT
        abs_amount = amount
    else:
        side = TransactionSide.DEBIT
        abs_amount = abs(amount)

    standard_code = coa_mappings.get(account_id, "1000")

    return Transaction(
        source_system=SourceSystem.BANK_STATEMENT,
        source_id=reference,
        account_code=standard_code,
        account_name=f"Bank - {account_id}",
        transaction_date=txn_date,
        side=side,
        amount=abs_amount,
        currency="USD",
        description=description,
        reference=reference,
        raw_data={"row": row},
    )


def _load_mt940(file_path, coa_mappings, period_end, account_id):
    """Load MT940 format bank statement."""
    transactions = []
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()

    txn_pattern = re.compile(r":61:(\d{6})([CD])(\d{6})?(//\w+)?(.*?)(?=:61:|:62F:|:65:|$)", re.DOTALL)

    for match in txn_pattern.finditer(content):
        try:
            date_str = match.group(1)
            dc_mark = match.group(2)
            details = match.group(5).strip()
            year = 2000 + int(date_str[:2])
            month = int(date_str[2:4])
            day = int(date_str[4:6])
            txn_date = date(year, month, day)

            if period_end and txn_date > period_end:
                continue

            amount_match = re.search(r"(\d+[,.]\d{2})", details)
            if not amount_match:
                continue

            amount = Decimal(amount_match.group(1).replace(",", "."))
            side = TransactionSide.CREDIT if dc_mark == "C" else TransactionSide.DEBIT

            ref_match = re.search(r"(?:REF|REMI|INV|CHQ)[:\s]+(\S+)", details, re.IGNORECASE)
            reference = ref_match.group(1) if ref_match else f"MT940-{txn_date.isoformat()}"

            standard_code = coa_mappings.get(account_id or "DEFAULT", "1000")

            transactions.append(Transaction(
                source_system=SourceSystem.BANK_STATEMENT,
                source_id=reference,
                account_code=standard_code,
                account_name=f"Bank - {account_id or 'MT940'}",
                transaction_date=txn_date,
                side=side,
                amount=amount,
                currency="USD",
                description=details[:200],
                reference=reference,
                raw_data={"mt940_raw": match.group(0)},
            ))
        except Exception:
            continue

    return transactions


def _load_bai2(file_path, coa_mappings, period_end, account_id):
    """Load BAI2 format bank statement."""
    transactions = []
    with open(file_path, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("16,"):
                txn = _parse_bai2_transaction(line, coa_mappings, period_end, account_id)
                if txn:
                    transactions.append(txn)
    return transactions


def _parse_bai2_transaction(line, coa_mappings, period_end, account_id):
    parts = line.split(",")
    if len(parts) < 5:
        return None

    try:
        type_code = parts[1]
        amount = Decimal(parts[2]) / Decimal("100")
    except Exception:
        return None

    side = TransactionSide.CREDIT if type_code.startswith("1") else TransactionSide.DEBIT
    description = parts[6] if len(parts) > 6 else ""
    reference = parts[7] if len(parts) > 7 else f"BAI2-{type_code}"
    standard_code = coa_mappings.get(account_id or "DEFAULT", "1000")

    return Transaction(
        source_system=SourceSystem.BANK_STATEMENT,
        source_id=reference,
        account_code=standard_code,
        account_name=f"Bank - {account_id or 'BAI2'}",
        transaction_date=date.today(),
        side=side,
        amount=amount,
        currency="USD",
        description=description,
        reference=reference,
        raw_data={"bai2_raw": line},
    )


def validate_bank_statement(file_path: Path) -> dict:
    """Validate a bank statement file."""
    if not file_path.exists():
        return {"valid": False, "errors": [f"File not found: {file_path}"]}

    errors = []
    warnings = []

    if file_path.suffix.lower() == ".csv":
        try:
            with open(file_path, "r", encoding="utf-8-sig") as f:
                sample = f.read(2048)
                f.seek(0)
                sniffer = csv.Sniffer()
                dialect = sniffer.sniff(sample)
                has_header = sniffer.has_header(sample)
                reader = csv.reader(f, dialect=dialect)
                rows = list(reader)
                if has_header and rows:
                    headers = rows[0]
                    column_map = _detect_csv_columns(headers)
                    if not column_map.get("date"):
                        warnings.append("Could not detect date column")
        except Exception as e:
            errors.append(f"Failed to parse CSV: {e}")

    return {"valid": len(errors) == 0, "errors": errors, "warnings": warnings, "format": file_path.suffix.lower()}


# --- Sub-Ledger Loader ---

SubLedgerType = Literal["ap", "ar", "fixed_asset", "inventory", "payroll", "treasury"]


class SubLedgerLoadError(Exception):
    pass


def load_subledger(file_path, ledger_type, sheet_name=None, coa_mapping_path=None, period_end=None):
    """Load a sub-ledger export."""
    file_path = Path(file_path)
    if not file_path.exists():
        raise SubLedgerLoadError(f"Sub-ledger file not found: {file_path}")

    coa_mappings = {}
    if coa_mapping_path:
        all_mappings = load_coa_mappings(coa_mapping_path)
        source_system = _ledger_type_to_source_system(ledger_type)
        coa_mappings = all_mappings.get(source_system, {})

    try:
        if file_path.suffix.lower() == ".csv":
            df = pd.read_csv(file_path, dtype=str)
        else:
            df = pd.read_excel(file_path, sheet_name=sheet_name, dtype=str)
    except Exception as e:
        raise SubLedgerLoadError(f"Failed to read sub-ledger file: {e}")

    df.columns = [str(c).strip() for c in df.columns]
    df = df.fillna("")

    source_system = _ledger_type_to_source_system(ledger_type)
    transactions = []
    for idx, row in df.iterrows():
        try:
            txn = _parse_subledger_row(row, idx, ledger_type, coa_mappings, period_end, source_system)
            if txn:
                transactions.append(txn)
        except Exception as e:
            print(f"WARNING: Skipping sub-ledger row {idx + 2}: {e}")

    return transactions


def load_multiple_subledgers(file_paths, coa_mapping_path=None, period_end=None):
    """Load multiple sub-ledgers at once."""
    if isinstance(file_paths, dict):
        # Dict format: {ledger_type: path_or_paths}
        results = {}
        for ledger_type, paths in file_paths.items():
            if isinstance(paths, (str, Path)):
                paths = [Path(paths)]
            else:
                paths = [Path(p) for p in paths]
            all_txns = []
            for path in paths:
                txns = load_subledger(path, ledger_type, coa_mapping_path=coa_mapping_path, period_end=period_end)
                all_txns.extend(txns)
            results[ledger_type] = all_txns
        return results
    return {}


def _ledger_type_to_source_system(ledger_type):
    mapping = {
        "ap": SourceSystem.AP_SUBLEDGER,
        "ar": SourceSystem.AR_SUBLEDGER,
        "fixed_asset": SourceSystem.FIXED_ASSET_REGISTER,
        "inventory": SourceSystem.INVENTORY_SYSTEM,
        "payroll": SourceSystem.PAYROLL,
        "treasury": SourceSystem.TREASURY,
    }
    return mapping.get(ledger_type, SourceSystem.MANUAL)


def _parse_subledger_row(row, row_idx, ledger_type, coa_mappings, period_end, source_system):
    """Parse a sub-ledger row."""
    date_cols = ["Invoice Date", "Date", "Posting Date", "Transaction Date"]
    txn_date = _find_date(row, date_cols)
    if not txn_date or (period_end and txn_date > period_end):
        return None

    if ledger_type == "ap":
        return _parse_ap_row(row, row_idx, coa_mappings, txn_date, source_system)
    elif ledger_type == "ar":
        return _parse_ar_row(row, row_idx, coa_mappings, txn_date, source_system)
    elif ledger_type == "fixed_asset":
        return _parse_fixed_asset_row(row, row_idx, coa_mappings, txn_date, source_system)
    elif ledger_type == "inventory":
        return _parse_inventory_row(row, row_idx, coa_mappings, txn_date, source_system)
    else:
        return _parse_generic_row(row, row_idx, ledger_type, coa_mappings, txn_date, source_system)


def _find_date(row, date_cols):
    """Find and parse date from row."""
    for col in date_cols:
        if col in row.index:
            val = str(row[col]).strip()
            if val and val.lower() not in ["nan", "nat", "none", ""]:
                parsed = _parse_date(val)
                if parsed:
                    return parsed
    return None


def _parse_ap_row(row, row_idx, coa_mappings, txn_date, source_system):
    reference = str(row.get("Invoice #", row.get("Invoice Number", row.get("Reference", f"AP-{row_idx}")))).strip()
    vendor = str(row.get("Vendor", row.get("Vendor Name", row.get("Payee", "")))).strip()
    vendor_id = str(row.get("Vendor ID", row.get("Supplier ID", ""))).strip()

    amount_str = str(row.get("Amount", row.get("Invoice Amount", row.get("Total", "0")))).strip().replace(",", "")
    try:
        amount = Decimal(amount_str) if amount_str else Decimal("0")
    except Exception:
        amount = Decimal("0")
    if amount == 0:
        return None

    txn_type = str(row.get("Type", row.get("Transaction Type", ""))).strip().lower()
    side = TransactionSide.DEBIT if "payment" in txn_type or "paid" in txn_type else TransactionSide.CREDIT

    gl_code = str(row.get("GL Account", row.get("Account Code", "2000"))).strip()
    standard_code = coa_mappings.get(gl_code, gl_code)
    description = str(row.get("Description", row.get("Memo", row.get("Notes", "")))).strip()

    return Transaction(
        source_system=source_system,
        source_id=reference,
        account_code=standard_code,
        account_name=f"AP - {vendor}",
        transaction_date=txn_date,
        side=side,
        amount=amount,
        currency="USD",
        description=description,
        reference=reference,
        party_name=vendor,
        party_id=vendor_id,
        raw_data=row.to_dict(),
    )


def _parse_ar_row(row, row_idx, coa_mappings, txn_date, source_system):
    reference = str(row.get("Invoice #", row.get("Invoice Number", row.get("Reference", f"AR-{row_idx}")))).strip()
    customer = str(row.get("Customer", row.get("Customer Name", row.get("Client", "")))).strip()
    customer_id = str(row.get("Customer ID", row.get("Client ID", ""))).strip()

    amount_str = str(row.get("Amount", row.get("Invoice Amount", row.get("Total", "0")))).strip().replace(",", "")
    try:
        amount = Decimal(amount_str) if amount_str else Decimal("0")
    except Exception:
        amount = Decimal("0")
    if amount == 0:
        return None

    txn_type = str(row.get("Type", row.get("Transaction Type", ""))).strip().lower()
    side = TransactionSide.CREDIT if "payment" in txn_type or "receipt" in txn_type or "collected" in txn_type else TransactionSide.DEBIT

    gl_code = str(row.get("GL Account", row.get("Account Code", "1200"))).strip()
    standard_code = coa_mappings.get(gl_code, gl_code)
    description = str(row.get("Description", row.get("Memo", row.get("Notes", "")))).strip()

    return Transaction(
        source_system=source_system,
        source_id=reference,
        account_code=standard_code,
        account_name=f"AR - {customer}",
        transaction_date=txn_date,
        side=side,
        amount=amount,
        currency="USD",
        description=description,
        reference=reference,
        party_name=customer,
        party_id=customer_id,
        raw_data=row.to_dict(),
    )


def _parse_fixed_asset_row(row, row_idx, coa_mappings, txn_date, source_system):
    reference = str(row.get("Asset ID", row.get("Asset #", row.get("Reference", f"FA-{row_idx}")))).strip()
    asset_name = str(row.get("Asset Name", row.get("Description", ""))).strip()

    amount_str = str(row.get("Cost", row.get("Acquisition Cost", row.get("Amount", "0")))).strip().replace(",", "")
    try:
        amount = Decimal(amount_str) if amount_str else Decimal("0")
    except Exception:
        amount = Decimal("0")
    if amount == 0:
        return None

    gl_code = str(row.get("GL Account", row.get("Asset Account", "1800"))).strip()
    standard_code = coa_mappings.get(gl_code, gl_code)

    return Transaction(
        source_system=source_system,
        source_id=reference,
        account_code=standard_code,
        account_name=f"FA - {asset_name}",
        transaction_date=txn_date,
        side=TransactionSide.DEBIT,
        amount=amount,
        currency="USD",
        description=f"{asset_name} - {str(row.get('Category', row.get('Asset Type', '')))}",
        reference=reference,
        raw_data=row.to_dict(),
    )


def _parse_inventory_row(row, row_idx, coa_mappings, txn_date, source_system):
    reference = str(row.get("Reference", row.get("Doc #", row.get("Transaction ID", f"INV-{row_idx}")))).strip()
    item = str(row.get("Item", row.get("Product", row.get("SKU", "")))).strip()

    qty_str = str(row.get("Quantity", row.get("Qty", "0"))).strip().replace(",", "")
    cost_str = str(row.get("Unit Cost", row.get("Cost", row.get("Amount", "0")))).strip().replace(",", "")

    try:
        qty = Decimal(qty_str) if qty_str else Decimal("0")
        unit_cost = Decimal(cost_str) if cost_str else Decimal("0")
        amount = qty * unit_cost
    except Exception:
        amount = Decimal("0")
    if amount == 0:
        return None

    txn_type = str(row.get("Type", row.get("Movement Type", ""))).strip().lower()
    side = TransactionSide.CREDIT if "issue" in txn_type or "sale" in txn_type or "out" in txn_type else TransactionSide.DEBIT

    gl_code = str(row.get("GL Account", row.get("Inventory Account", "1300"))).strip()
    standard_code = coa_mappings.get(gl_code, gl_code)

    return Transaction(
        source_system=source_system,
        source_id=reference,
        account_code=standard_code,
        account_name=f"Inventory - {item}",
        transaction_date=txn_date,
        side=side,
        amount=amount,
        currency="USD",
        description=f"{item} - {txn_type} - Qty: {qty_str}",
        reference=reference,
        raw_data=row.to_dict(),
    )


def _parse_generic_row(row, row_idx, ledger_type, coa_mappings, txn_date, source_system):
    reference = str(row.get("Reference", row.get("ID", row.get("Transaction ID", f"{ledger_type.upper()}-{row_idx}")))).strip()

    amount_str = str(row.get("Amount", row.get("Value", "0"))).strip().replace(",", "")
    try:
        amount = Decimal(amount_str) if amount_str else Decimal("0")
    except Exception:
        amount = Decimal("0")
    if amount == 0:
        return None

    side_str = str(row.get("Side", row.get("Type", "debit"))).strip().lower()
    side = TransactionSide.CREDIT if side_str in ["credit", "cr", "c"] else TransactionSide.DEBIT

    gl_code = str(row.get("GL Account", row.get("Account", "9999"))).strip()
    standard_code = coa_mappings.get(gl_code, gl_code)
    description = str(row.get("Description", row.get("Memo", ""))).strip()

    return Transaction(
        source_system=source_system,
        source_id=reference,
        account_code=standard_code,
        account_name=f"{ledger_type.upper()} - {reference}",
        transaction_date=txn_date,
        side=side,
        amount=amount,
        currency="USD",
        description=description,
        reference=reference,
        raw_data=row.to_dict(),
    )


# --- COA Mapper ---

@dataclass
class MappingResult:
    """Result of a COA mapping operation."""
    source_code: str
    source_system: SourceSystem
    standard_code: str
    account_type: AccountType
    mapped: bool
    confidence: float = 1.0
    notes: str = ""


class COAMapper:
    """Maps source system account codes to standard COA codes."""

    def __init__(self, mapping_path=None):
        self.mappings: dict[SourceSystem, dict[str, str]] = {}
        self.reverse_mappings: dict[SourceSystem, dict[str, str]] = {}
        self.default_types: dict[SourceSystem, AccountType] = {}

        if mapping_path:
            self.load_mappings(Path(mapping_path))

    def load_mappings(self, mapping_path):
        loaded = load_coa_mappings(mapping_path)
        for source_system, mapping_dict in loaded.items():
            self.mappings[source_system] = mapping_dict
            self.reverse_mappings[source_system] = {v: k for k, v in mapping_dict.items()}
            if mapping_dict:
                self.default_types[source_system] = self._default_type_for_source(source_system)

    def _default_type_for_source(self, source):
        defaults = {
            SourceSystem.NETSUITE_GL: AccountType.OTHER_CURRENT_ASSET,
            SourceSystem.BANK_STATEMENT: AccountType.CASH,
            SourceSystem.AP_SUBLEDGER: AccountType.ACCOUNTS_PAYABLE,
            SourceSystem.AR_SUBLEDGER: AccountType.ACCOUNTS_RECEIVABLE,
            SourceSystem.FIXED_ASSET_REGISTER: AccountType.FIXED_ASSETS,
            SourceSystem.INVENTORY_SYSTEM: AccountType.INVENTORY,
            SourceSystem.PAYROLL: AccountType.ACCRUED_EXPENSES,
            SourceSystem.TREASURY: AccountType.CASH,
        }
        return defaults.get(source, AccountType.OTHER_CURRENT_ASSET)

    def map_code(self, source_code, source_system):
        if not source_code:
            return MappingResult(
                source_code=source_code, source_system=source_system,
                standard_code="", account_type=self.default_types.get(source_system, AccountType.OTHER_CURRENT_ASSET),
                mapped=False, confidence=0.0, notes="Empty source code",
            )

        source_code = str(source_code).strip()
        mappings = self.mappings.get(source_system, {})

        if source_code in mappings:
            return MappingResult(
                source_code=source_code, source_system=source_system,
                standard_code=mappings[source_code],
                account_type=self._infer_account_type(mappings[source_code]),
                mapped=True, confidence=1.0,
            )

        for src_pattern, std_code in mappings.items():
            if source_code.startswith(src_pattern):
                return MappingResult(
                    source_code=source_code, source_system=source_system,
                    standard_code=std_code,
                    account_type=self._infer_account_type(std_code),
                    mapped=True, confidence=0.8,
                    notes=f"Fuzzy matched to {src_pattern}",
                )

        return MappingResult(
            source_code=source_code, source_system=source_system,
            standard_code=source_code,
            account_type=self.default_types.get(source_system, AccountType.OTHER_CURRENT_ASSET),
            mapped=False, confidence=0.0,
            notes="No mapping found - using source code",
        )

    def _infer_account_type(self, standard_code):
        try:
            code_num = int(standard_code[:4]) if standard_code[:4].isdigit() else 0
        except Exception:
            code_num = 0

        type_map = [
            (1000, 1100, AccountType.CASH), (1100, 1200, AccountType.BANK),
            (1200, 1300, AccountType.ACCOUNTS_RECEIVABLE), (1300, 1400, AccountType.INVENTORY),
            (1400, 1500, AccountType.OTHER_CURRENT_ASSET), (1500, 1600, AccountType.PREPAID_EXPENSES),
            (1600, 2000, AccountType.FIXED_ASSETS), (2000, 2100, AccountType.ACCOUNTS_PAYABLE),
            (2100, 2200, AccountType.ACCRUED_EXPENSES), (2200, 2500, AccountType.OTHER_CURRENT_LIABILITY),
            (2500, 3000, AccountType.LONG_TERM_DEBT), (3000, 5000, AccountType.EQUITY),
        ]
        for low, high, at in type_map:
            if low <= code_num < high:
                return at
        return AccountType.OTHER_CURRENT_ASSET

    def get_reverse_mapping(self, standard_code, source_system):
        return self.reverse_mappings.get(source_system, {}).get(standard_code)

    def validate_mapping_coverage(self, source_codes, source_system):
        results = {"total": len(source_codes), "mapped": 0, "unmapped": [], "coverage_pct": 0.0}
        for code in source_codes:
            result = self.map_code(code, source_system)
            if result.mapped:
                results["mapped"] += 1
            else:
                results["unmapped"].append(code)
        results["coverage_pct"] = (results["mapped"] / results["total"] * 100) if results["total"] > 0 else 100.0
        return results


def create_mapper_from_config(config_path):
    """Factory function to create COAMapper from config file."""
    return COAMapper(config_path)


# --- Validator ---

@dataclass
class ValidationIssue:
    severity: str
    code: str
    message: str
    transaction_id: Optional[str] = None
    field: Optional[str] = None
    value: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "transaction_id": self.transaction_id,
            "field": self.field,
            "value": self.value,
        }


@dataclass
class ValidationReport:
    total_transactions: int = 0
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "warning")

    @property
    def is_valid(self) -> bool:
        return self.error_count == 0

    def add_error(self, code, message, **kwargs):
        self.issues.append(ValidationIssue(severity="error", code=code, message=message, **kwargs))

    def add_warning(self, code, message, **kwargs):
        self.issues.append(ValidationIssue(severity="warning", code=code, message=message, **kwargs))

    def add_info(self, code, message, **kwargs):
        self.issues.append(ValidationIssue(severity="info", code=code, message=message, **kwargs))

    def to_dict(self) -> dict:
        return {
            "total_transactions": self.total_transactions,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "is_valid": self.is_valid,
            "issues": [i.to_dict() for i in self.issues],
        }


def validate_transactions(transactions, period=None, accounts=None):
    """Validate a list of transactions for completeness and quality."""
    report = ValidationReport(total_transactions=len(transactions))

    valid_account_codes = set()
    if accounts:
        valid_account_codes = {a.code for a in accounts if a.is_active}

    seen_ids = set()
    seen_source_ids = {}

    for txn in transactions:
        if txn.id in seen_ids:
            report.add_error("DUPLICATE_TRANSACTION_ID", f"Duplicate transaction ID: {txn.id}", transaction_id=txn.id)
        else:
            seen_ids.add(txn.id)

        source_key = txn.source_system.value
        if source_key not in seen_source_ids:
            seen_source_ids[source_key] = set()
        if txn.source_id and txn.source_id in seen_source_ids[source_key]:
            report.add_warning("DUPLICATE_SOURCE_ID", f"Duplicate source ID in {source_key}: {txn.source_id}", transaction_id=txn.id, field="source_id", value=txn.source_id)
        else:
            seen_source_ids[source_key].add(txn.source_id)

        if not txn.account_code:
            report.add_error("MISSING_ACCOUNT_CODE", "Transaction missing account code", transaction_id=txn.id, field="account_code")

        if not txn.reference:
            report.add_warning("MISSING_REFERENCE", "Transaction missing reference", transaction_id=txn.id, field="reference")

        if txn.account_code and valid_account_codes and txn.account_code not in valid_account_codes:
            report.add_warning("UNKNOWN_ACCOUNT_CODE", f"Account code not in configured accounts: {txn.account_code}", transaction_id=txn.id, field="account_code", value=txn.account_code)

        if txn.amount < 0:
            report.add_error("NEGATIVE_AMOUNT", f"Transaction has negative amount: {txn.amount}", transaction_id=txn.id, field="amount", value=str(txn.amount))
        elif txn.amount == 0:
            report.add_warning("ZERO_AMOUNT", "Transaction has zero amount", transaction_id=txn.id, field="amount", value="0")

        if period:
            if txn.transaction_date > period.period_end:
                report.add_error("DATE_AFTER_PERIOD", f"Transaction date after period end: {txn.transaction_date}", transaction_id=txn.id, field="transaction_date", value=txn.transaction_date.isoformat())

        if not txn.description:
            report.add_info("EMPTY_DESCRIPTION", "Transaction has empty description", transaction_id=txn.id, field="description")

        if not txn.currency or len(txn.currency) != 3:
            report.add_warning("INVALID_CURRENCY", f"Currency code may be invalid: {txn.currency}", transaction_id=txn.id, field="currency", value=txn.currency)

    _validate_cross_transaction(transactions, report, period)
    return report


def validate_reconciliation_period(period):
    report = ValidationReport(total_transactions=0)
    if not period.co_code:
        report.add_error("MISSING_CO_CODE", "Reconciliation period missing CO code")
    if not period.name:
        report.add_error("MISSING_PERIOD_NAME", "Reconciliation period missing name")
    if period.period_start > period.period_end:
        report.add_error("INVALID_PERIOD_DATES", "Period start is after period end")
    if period.period_end > date.today():
        report.add_warning("FUTURE_PERIOD", "Period end is in the future")
    return report


def validate_account_config(account):
    report = ValidationReport(total_transactions=0)
    if not account.code:
        report.add_error("MISSING_ACCOUNT_CODE", "Account missing code")
    if not account.name:
        report.add_error("MISSING_ACCOUNT_NAME", "Account missing name")
    if not account.gl_account_codes and not account.bank_account_ids and not account.subledger_codes:
        report.add_warning("NO_SOURCE_MAPPINGS", f"Account {account.code} has no source system mappings")
    if account.materiality_threshold <= 0 or account.materiality_threshold > 1:
        report.add_error("INVALID_MATERIALITY", "Materiality threshold must be between 0 and 1")
    if account.materiality_floor < 0:
        report.add_error("INVALID_MATERIALITY_FLOOR", "Materiality floor cannot be negative")
    return report


def _validate_cross_transaction(transactions, report, period=None):
    """Cross-transaction validations."""
    account_balances = {}
    for txn in transactions:
        if txn.account_code not in account_balances:
            account_balances[txn.account_code] = Decimal("0")
        account_balances[txn.account_code] += txn.signed_amount

    for account_code, balance in account_balances.items():
        if balance != 0:
            report.add_info("ACCOUNT_NOT_BALANCED", f"Account {account_code} has net balance of {balance} (debits != credits)", field="account_code", value=f"{account_code}: {balance}")

    unmatched = [t for t in transactions if not t.is_matched]
    if unmatched:
        report.add_info("UNMATCHED_TRANSACTIONS", f"{len(unmatched)} transactions are unmatched", value=str(len(unmatched)))

    if transactions and period:
        dates = [t.transaction_date for t in transactions]
        if min(dates) < period.period_start:
            report.add_warning("DATA_BEFORE_PERIOD", f"Earliest transaction date ({min(dates)}) is before period start ({period.period_start})")
        if max(dates) > period.period_end:
            report.add_warning("DATA_AFTER_PERIOD", f"Latest transaction date ({max(dates)}) is after period end ({period.period_end})")