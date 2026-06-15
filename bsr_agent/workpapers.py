"""
Workpaper module - Assembles, formats, and tickmarks reconciliation workpapers.

Merged from:
  - workpapers/builder.py (WorkpaperData, WorkpaperBuilder)
  - workpapers/formatter.py (WorkpaperStyles, formatting functions)
  - workpapers/tickmark_applier.py (Tickmark, TickmarkApplier)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from datetime import date, datetime
from typing import Optional
from pathlib import Path
from collections import defaultdict

from openpyxl import Workbook
from openpyxl.styles import (
    Font, PatternFill, Alignment, Border, Side, numbers
)
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.dimensions import ColumnDimension

from .models import (
    ReconciliationPeriod, ReconciliationResult, ReconciliationException,
    Account, Transaction, MatchGroup, MatchStatus, MatchType,
    ReviewState, ExceptionType, AccountType, SourceSystem
)
from .variance import BalanceComparison, VarianceResult, AgingResult


# ---------------------------------------------------------------------------
# WorkpaperData & WorkpaperBuilder (from builder.py)
# ---------------------------------------------------------------------------

@dataclass
class WorkpaperData:
    """Aggregated data for workpaper generation."""
    period: ReconciliationPeriod
    accounts: list[Account]
    results: list[ReconciliationResult]
    comparisons: list[BalanceComparison]
    variances: list[VarianceResult]
    aging_results: list[AgingResult]
    all_transactions: list[Transaction]
    all_match_groups: list[MatchGroup]
    all_exceptions: list[ReconciliationException]


class WorkpaperBuilder:
    """
    Builds reconciliation workpapers from reconciliation results.
    """

    def __init__(self):
        pass

    def build_workpaper_data(
        self,
        period: ReconciliationPeriod,
        accounts: list[Account],
        results: list[ReconciliationResult],
        comparisons: list[BalanceComparison],
        variances: list[VarianceResult],
        aging_results: list[AgingResult],
        all_transactions: list[Transaction],
        all_match_groups: list[MatchGroup],
    ) -> WorkpaperData:
        """Aggregate all reconciliation data for workpaper generation."""

        # Collect all exceptions
        all_exceptions = []
        for result in results:
            all_exceptions.extend(result.exceptions)
        for aging in aging_results:
            # Add stale/critical items as exceptions
            for txn in aging.stale_items:
                exc = ReconciliationException(
                    account_code=aging.account_code,
                    period_id=period.id,
                    exception_type=ExceptionType.TIMING_DIFFERENCE,
                    description=f"Stale unreconciled item: {txn.reference} - {txn.description[:100]}",
                    amount=txn.amount,
                    currency=txn.currency,
                    transaction_ids=[txn.id],
                    days_outstanding=(aging.period_end - txn.transaction_date).days,
                    aging_bucket="Stale",
                    priority="high",
                )
                all_exceptions.append(exc)
            for txn in aging.critical_items:
                exc = ReconciliationException(
                    account_code=aging.account_code,
                    period_id=period.id,
                    exception_type=ExceptionType.TIMING_DIFFERENCE,
                    description=f"CRITICAL: Long-outstanding unreconciled item: {txn.reference} - {txn.description[:100]}",
                    amount=txn.amount,
                    currency=txn.currency,
                    transaction_ids=[txn.id],
                    days_outstanding=(aging.period_end - txn.transaction_date).days,
                    aging_bucket="Critical",
                    priority="critical",
                )
                all_exceptions.append(exc)

        return WorkpaperData(
            period=period,
            accounts=accounts,
            results=results,
            comparisons=comparisons,
            variances=variances,
            aging_results=aging_results,
            all_transactions=all_transactions,
            all_match_groups=all_match_groups,
            all_exceptions=all_exceptions,
        )

    def get_account_summary(self, data: WorkpaperData) -> list[dict]:
        """Get summary data for lead schedule."""
        summaries = []

        for account in data.accounts:
            if not account.is_reconciling:
                continue

            result = next((r for r in data.results if r.account_code == account.code), None)
            comparison = next((c for c in data.comparisons if c.account_code == account.code), None)
            variance = next((v for v in data.variances if v.account_code == account.code), None)
            aging = next((a for a in data.aging_results if a.account_code == account.code), None)

            summary = {
                "account_code": account.code,
                "account_name": account.name,
                "account_type": account.account_type.value,
                "currency": account.currency,
                "risk_tier": account.risk_tier.value,
                "gl_balance": str(comparison.gl_balance) if comparison else "0",
                "subledger_balance": str(comparison.subledger_balance) if comparison else "0",
                "bank_balance": str(comparison.bank_balance) if comparison else "0",
                "gl_vs_sl_variance": str(comparison.gl_vs_sl_variance) if comparison else "0",
                "gl_vs_bank_variance": str(comparison.gl_vs_bank_variance) if comparison else "0",
                "is_material_variance": variance.is_material if variance else False,
                "variance_pct": variance.variance_pct if variance else 0,
                "match_rate": result.match_rate if result else 0,
                "total_transactions": result.total_gl_transactions if result else 0,
                "matched_transactions": result.total_matched_transactions if result else 0,
                "unreconciled_amount": str(aging.total_unreconciled) if aging else "0",
                "oldest_days": aging.oldest_item_days if aging else 0,
                "exception_count": len([e for e in data.all_exceptions if e.account_code == account.code]),
                "status": result.status if result else "pending",
            }
            summaries.append(summary)

        return summaries

    def get_account_detail(self, data: WorkpaperData, account_code: str) -> Optional[dict]:
        """Get detailed data for a single account reconciliation."""
        account = next((a for a in data.accounts if a.code == account_code), None)
        if not account:
            return None

        result = next((r for r in data.results if r.account_code == account_code), None)
        comparison = next((c for c in data.comparisons if c.account_code == account_code), None)
        variance = next((v for v in data.variances if v.account_code == account_code), None)
        aging = next((a for a in data.aging_results if a.account_code == account_code), None)

        # Get transactions for this account
        account_txns = [t for t in data.all_transactions if t.account_code == account_code]
        gl_txns = [t for t in account_txns if t.source_system == SourceSystem.NETSUITE_GL]
        sl_txns = [t for t in account_txns if t.source_system in [
            SourceSystem.AP_SUBLEDGER, SourceSystem.AR_SUBLEDGER,
            SourceSystem.FIXED_ASSET_REGISTER, SourceSystem.INVENTORY_SYSTEM,
        ]]
        bank_txns = [t for t in account_txns if t.source_system == SourceSystem.BANK_STATEMENT]

        # Get match groups for this account
        match_groups = [g for g in data.all_match_groups if any(t.account_code == account_code for t in g.transactions)]

        # Get exceptions
        exceptions = [e for e in data.all_exceptions if e.account_code == account_code]

        return {
            "account": account,
            "result": result,
            "comparison": comparison,
            "variance": variance,
            "aging": aging,
            "gl_transactions": gl_txns,
            "subledger_transactions": sl_txns,
            "bank_transactions": bank_txns,
            "match_groups": match_groups,
            "exceptions": exceptions,
        }

    def get_tickmark_data(self, data: WorkpaperData) -> list[dict]:
        """Get tickmark legend and application data."""
        # Standard tickmarks
        tickmarks = [
            {"symbol": "✓", "description": "Matched - Exact match on reference, amount, and date"},
            {"symbol": "≈", "description": "Matched - Fuzzy match within tolerance"},
            {"symbol": "⟳", "description": "Matched - Many-to-many (batched/netted)"},
            {"symbol": "✗", "description": "Unmatched - No corresponding transaction found"},
            {"symbol": "◐", "description": "Partially matched - Multiple transactions to one"},
            {"symbol": "△", "description": "Exception - Variance requiring investigation"},
            {"symbol": "★", "description": "Critical - Stale item exceeding policy threshold"},
            {"symbol": "✎", "description": "Manual match - Reviewer matched manually"},
        ]

        return tickmarks


# ---------------------------------------------------------------------------
# Tickmark & TickmarkApplier (from tickmark_applier.py)
# ---------------------------------------------------------------------------

@dataclass
class Tickmark:
    """A single tickmark applied to a transaction."""
    transaction_id: str
    symbol: str
    description: str
    applied_by: str = ""
    applied_at: str = ""
    confidence: float = 0.0


class TickmarkApplier:
    """
    Applies standard tickmarks to matched and unmatched transactions.
    """

    # Standard tickmark definitions
    TICKMARK_DEFINITIONS = {
        "✓": "Matched - Exact match on reference, amount, and date",
        "≈": "Matched - Fuzzy match within tolerance",
        "⟳": "Matched - Many-to-many (batched/netted)",
        "✗": "Unmatched - No corresponding transaction found",
        "◐": "Partially matched - Multiple transactions to one",
        "△": "Exception - Variance requiring investigation",
        "★": "Critical - Stale item exceeding policy threshold",
        "✎": "Manual match - Reviewer matched manually",
    }

    def __init__(self):
        self.tickmarks: dict[str, Tickmark] = {}

    def apply_to_match_groups(self, match_groups: list[MatchGroup]) -> dict[str, Tickmark]:
        """Apply tickmarks based on match groups."""
        for group in match_groups:
            symbol = self._get_symbol_for_match_type(group.match_type, group.confidence)

            for txn in group.transactions:
                tickmark = Tickmark(
                    transaction_id=txn.id,
                    symbol=symbol,
                    description=self.TICKMARK_DEFINITIONS.get(symbol, ""),
                    confidence=group.confidence,
                )
                self.tickmarks[txn.id] = tickmark

        return self.tickmarks

    def apply_to_unmatched(self, transactions: list[Transaction]) -> dict[str, Tickmark]:
        """Apply unmatched tickmarks to unmatched transactions."""
        for txn in transactions:
            if not txn.is_matched:
                tickmark = Tickmark(
                    transaction_id=txn.id,
                    symbol="✗",
                    description=self.TICKMARK_DEFINITIONS["✗"],
                    confidence=0.0,
                )
                self.tickmarks[txn.id] = tickmark

        return self.tickmarks

    def apply_to_exceptions(self, exceptions: list[ReconciliationException]) -> dict[str, Tickmark]:
        """Apply exception tickmarks."""
        for exc in exceptions:
            for txn_id in exc.transaction_ids:
                if txn_id in self.tickmarks:
                    # Upgrade existing tickmark
                    existing = self.tickmarks[txn_id]
                    if exc.priority == "critical":
                        existing.symbol = "★"
                        existing.description = self.TICKMARK_DEFINITIONS["★"]
                    elif existing.symbol not in ["★"]:
                        existing.symbol = "△"
                        existing.description = self.TICKMARK_DEFINITIONS["△"]
                else:
                    # New tickmark for exception
                    symbol = "★" if exc.priority == "critical" else "△"
                    tickmark = Tickmark(
                        transaction_id=txn_id,
                        symbol=symbol,
                        description=self.TICKMARK_DEFINITIONS[symbol],
                        confidence=0.0,
                    )
                    self.tickmarks[txn_id] = tickmark

        return self.tickmarks

    def _get_symbol_for_match_type(self, match_type: MatchType, confidence: float) -> str:
        """Determine tickmark symbol based on match type and confidence."""
        if match_type == MatchType.ONE_TO_ONE:
            if confidence >= 99.0:
                return "✓"
            else:
                return "≈"
        elif match_type == MatchType.ONE_TO_MANY or match_type == MatchType.MANY_TO_ONE:
            return "◐"
        elif match_type == MatchType.MANY_TO_MANY:
            return "⟳"
        return "✓"

    def get_tickmark_for_transaction(self, transaction_id: str) -> Optional[Tickmark]:
        """Get tickmark for a specific transaction."""
        return self.tickmarks.get(transaction_id)

    def get_tickmark_symbol(self, transaction_id: str) -> str:
        """Get tickmark symbol for a transaction (empty if none)."""
        tm = self.tickmarks.get(transaction_id)
        return tm.symbol if tm else ""

    def get_tickmark_legend(self) -> list[dict]:
        """Get the tickmark legend for workpaper."""
        legend = []
        for symbol, desc in self.TICKMARK_DEFINITIONS.items():
            # Only include symbols that were actually used
            if any(tm.symbol == symbol for tm in self.tickmarks.values()):
                legend.append({"symbol": symbol, "description": desc})
        return legend

    def reset(self) -> None:
        """Clear all tickmarks."""
        self.tickmarks.clear()


# ---------------------------------------------------------------------------
# WorkpaperStyles & formatting functions (from formatter.py)
# ---------------------------------------------------------------------------

# Colour palette
DARK_BLUE = "1F4E78"
LIGHT_BLUE = "D6E4F0"
ACCENT_BLUE = "2E75B6"
WHITE = "FFFFFF"
BLACK = "000000"
RED = "C00000"
GREEN = "548235"
YELLOW = "FFC000"
GRAY = "D9D9D9"
DARK_GRAY = "7F7F7F"

# Standard fills
HEADER_FILL = PatternFill("solid", fgColor=DARK_BLUE)
HEADER_FONT = Font(bold=True, color=WHITE, name="Calibri", size=11)
SUBHEADER_FILL = PatternFill("solid", fgColor=LIGHT_BLUE)
SUBHEADER_FONT = Font(bold=True, color=DARK_BLUE, name="Calibri", size=11)
DATA_FILL_EVEN = PatternFill("solid", fgColor="F2F2F2")
DATA_FILL_ODD = PatternFill("solid", fgColor="FFFFFF")
MATERIAL_FILL = PatternFill("solid", fgColor="FFC7CE")
MATERIAL_FONT = Font(color="9C0006")
CRITICAL_FILL = PatternFill("solid", fgColor="FFC7CE")
CRITICAL_FONT = Font(bold=True, color="9C0006")
TOTAL_FILL = PatternFill("solid", fgColor=LIGHT_BLUE)
TOTAL_FONT = Font(bold=True, color=DARK_BLUE)

# Borders
THIN_BORDER = Border(
    left=Side(style="thin", color="B4C6E7"),
    right=Side(style="thin", color="B4C6E7"),
    top=Side(style="thin", color="B4C6E7"),
    bottom=Side(style="thin", color="B4C6E7"),
)
BOTTOM_BORDER = Border(bottom=Side(style="medium", color=DARK_BLUE))
DOUBLE_BOTTOM_BORDER = Border(bottom=Side(style="double", color=DARK_BLUE))


def style_header_row(ws, row: int, max_col: int, height: int = 22) -> None:
    """Apply header styling to a row."""
    for col in range(1, max_col + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER
    ws.row_dimensions[row].height = height
    ws.freeze_panes = f"A{row + 1}"


def style_subheader_row(ws, row: int, max_col: int) -> None:
    """Apply subheader styling to a row."""
    for col in range(1, max_col + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill = SUBHEADER_FILL
        cell.font = SUBHEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER


def style_data_cell(ws, row: int, col: int, is_even: bool = True, number_format: Optional[str] = None) -> None:
    """Apply standard data cell styling."""
    cell = ws.cell(row=row, column=col)
    cell.fill = DATA_FILL_EVEN if is_even else DATA_FILL_ODD
    cell.border = THIN_BORDER
    cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    if number_format:
        cell.number_format = number_format


def style_material_cell(ws, row: int, col: int) -> None:
    """Style a material variance cell."""
    cell = ws.cell(row=row, column=col)
    cell.fill = MATERIAL_FILL
    cell.font = MATERIAL_FONT
    cell.border = THIN_BORDER


def style_critical_cell(ws, row: int, col: int) -> None:
    """Style a critical item cell."""
    cell = ws.cell(row=row, column=col)
    cell.fill = CRITICAL_FILL
    cell.font = CRITICAL_FONT
    cell.border = THIN_BORDER


def style_total_row(ws, row: int, max_col: int) -> None:
    """Style a total/summary row."""
    for col in range(1, max_col + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill = TOTAL_FILL
        cell.font = TOTAL_FONT
        cell.border = DOUBLE_BOTTOM_BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def autosize_columns(ws, min_width: int = 10, max_width: int = 60) -> None:
    """Auto-size columns based on content."""
    for col_idx in range(1, ws.max_column + 1):
        max_length = 0
        col_letter = get_column_letter(col_idx)

        for row in ws.iter_rows(min_col=col_idx, max_col=col_idx, values_only=False):
            for cell in row:
                if cell.value:
                    length = len(str(cell.value))
                    if length > max_length:
                        max_length = length

        # Add padding
        adjusted_width = min(max_length + 4, max_width)
        adjusted_width = max(adjusted_width, min_width)
        ws.column_dimensions[col_letter].width = adjusted_width


def set_column_widths(ws, widths: dict[int, int]) -> None:
    """Set specific column widths."""
    for col_idx, width in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width


def write_title_block(ws, title: str, subtitle: str, period: str, co_name: str, start_row: int = 1) -> int:
    """Write standard title block at top of sheet."""
    # Title
    ws.merge_cells(start_row=start_row, start_column=1, end_row=start_row, end_column=6)
    cell = ws.cell(row=start_row, column=1, value=title)
    cell.font = Font(bold=True, size=16, color=DARK_BLUE, name="Calibri")
    cell.alignment = Alignment(horizontal="left", vertical="center")

    # Subtitle
    ws.merge_cells(start_row=start_row+1, start_column=1, end_row=start_row+1, end_column=6)
    cell = ws.cell(row=start_row+1, column=1, value=subtitle)
    cell.font = Font(size=12, color=DARK_GRAY, name="Calibri")
    cell.alignment = Alignment(horizontal="left", vertical="center")

    # Period and CO
    ws.merge_cells(start_row=start_row+2, start_column=1, end_row=start_row+2, end_column=3)
    cell = ws.cell(row=start_row+2, column=1, value=f"Period: {period}")
    cell.font = Font(bold=True, size=11, color=DARK_BLUE, name="Calibri")

    ws.merge_cells(start_row=start_row+2, start_column=4, end_row=start_row+2, end_column=6)
    cell = ws.cell(row=start_row+2, column=4, value=f"Country Office: {co_name}")
    cell.font = Font(bold=True, size=11, color=DARK_BLUE, name="Calibri")
    cell.alignment = Alignment(horizontal="right")

    # Generated timestamp
    ws.merge_cells(start_row=start_row+3, start_column=1, end_row=start_row+3, end_column=6)
    cell = ws.cell(row=start_row+3, column=1, value=f"Generated: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}")
    cell.font = Font(italic=True, size=9, color=DARK_GRAY, name="Calibri")

    return start_row + 4  # Return next available row


def format_currency(cell, value: Decimal, currency: str = "USD") -> None:
    """Format a cell as currency."""
    cell.value = float(value)
    if currency == "USD":
        cell.number_format = '$#,##0.00'
    elif currency == "KES":
        cell.number_format = 'KES #,##0.00'
    else:
        cell.number_format = '#,##0.00'


def format_pct(cell, value: float) -> None:
    """Format a cell as percentage."""
    cell.value = value
    cell.number_format = '0.00%'


def format_date(cell, value: date) -> None:
    """Format a cell as date."""
    cell.value = value
    cell.number_format = 'YYYY-MM-DD'


def add_data_validation(ws, col_letter: str, max_row: int, validation_type: str) -> None:
    """Add data validation to a column."""
    from openpyxl.worksheet.datavalidation import DataValidation

    if validation_type == "tickmark":
        dv = DataValidation(type="list", formula1='"✓,≈,⟳,✗,◐,△,★,✎"', allow_blank=True)
        dv.error = "Please select a valid tickmark"
        dv.errorTitle = "Invalid Tickmark"
    elif validation_type == "status":
        dv = DataValidation(type="list", formula1='"Open,In Progress,Resolved,Closed"', allow_blank=True)
    elif validation_type == "priority":
        dv = DataValidation(type="list", formula1='"Low,Normal,High,Critical"', allow_blank=True)
    elif validation_type == "boolean":
        dv = DataValidation(type="list", formula1='"Yes,No"', allow_blank=True)
    else:
        return

    dv.add(f"{col_letter}2:{col_letter}{max_row}")
    ws.add_data_validation(dv)


def create_standard_workbook() -> Workbook:
    """Create a workbook with standard settings."""
    wb = Workbook()
    # Set default font
    wb.template = False
    return wb


def write_audit_sheet(ws, audit_events: list[dict], start_row: int = 1) -> None:
    """Write audit log to a worksheet."""
    headers = ["Timestamp", "User", "Action", "Account", "Transaction IDs", "Details"]
    for col_idx, header in enumerate(headers, 1):
        ws.cell(row=start_row, column=col_idx, value=header)
    style_header_row(ws, start_row, len(headers))

    for row_idx, event in enumerate(audit_events, start_row + 1):
        is_even = (row_idx % 2 == 0)
        ws.cell(row=row_idx, column=1, value=event.get("timestamp", ""))
        ws.cell(row=row_idx, column=2, value=event.get("user", ""))
        ws.cell(row=row_idx, column=3, value=event.get("action", ""))
        ws.cell(row=row_idx, column=4, value=event.get("account", ""))
        ws.cell(row=row_idx, column=5, value=", ".join(event.get("transaction_ids", [])))
        ws.cell(row=row_idx, column=6, value=event.get("details", ""))

        for col in range(1, len(headers) + 1):
            style_data_cell(ws, row_idx, col, is_even)

    autosize_columns(ws)


class WorkpaperStyles:
    """Container for reusable style objects."""

    @staticmethod
    def header():
        return {
            "fill": HEADER_FILL,
            "font": HEADER_FONT,
            "alignment": Alignment(horizontal="center", vertical="center", wrap_text=True),
            "border": THIN_BORDER,
        }

    @staticmethod
    def subheader():
        return {
            "fill": SUBHEADER_FILL,
            "font": SUBHEADER_FONT,
            "alignment": Alignment(horizontal="left", vertical="center", wrap_text=True),
            "border": THIN_BORDER,
        }

    @staticmethod
    def data(even: bool = True):
        return {
            "fill": DATA_FILL_EVEN if even else DATA_FILL_ODD,
            "border": THIN_BORDER,
            "alignment": Alignment(horizontal="left", vertical="center", wrap_text=True),
        }

    @staticmethod
    def material():
        return {
            "fill": MATERIAL_FILL,
            "font": MATERIAL_FONT,
            "border": THIN_BORDER,
        }

    @staticmethod
    def critical():
        return {
            "fill": CRITICAL_FILL,
            "font": CRITICAL_FONT,
            "border": THIN_BORDER,
        }

    @staticmethod
    def total():
        return {
            "fill": TOTAL_FILL,
            "font": TOTAL_FONT,
            "border": DOUBLE_BOTTOM_BORDER,
            "alignment": Alignment(horizontal="center", vertical="center", wrap_text=True),
        }

    @staticmethod
    def currency(currency: str = "USD"):
        if currency == "USD":
            return "$#,##0.00"
        elif currency == "KES":
            return "KES #,##0.00"
        else:
            return "#,##0.00"

    @staticmethod
    def pct():
        return "0.00%"

    @staticmethod
    def date_fmt():
        return "YYYY-MM-DD"


__all__ = [
    # Classes
    "WorkpaperData",
    "WorkpaperBuilder",
    "Tickmark",
    "TickmarkApplier",
    "WorkpaperStyles",
    # Formatting functions
    "style_header_row",
    "style_subheader_row",
    "style_data_cell",
    "style_material_cell",
    "style_critical_cell",
    "style_total_row",
    "autosize_columns",
    "set_column_widths",
    "write_title_block",
    "format_currency",
    "format_pct",
    "format_date",
    "add_data_validation",
    "create_standard_workbook",
    "write_audit_sheet",
]