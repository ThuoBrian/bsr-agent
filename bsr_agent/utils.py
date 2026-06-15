"""
Utility functions for BSR Agent.
"""

from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP
from datetime import date, datetime
from typing import Optional, Union


def parse_decimal(value: Union[str, int, float, Decimal]) -> Decimal:
    """Safely parse a value to Decimal."""
    if isinstance(value, Decimal):
        return value
    if value is None:
        return Decimal("0")
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").replace("(", "-").replace(")", "").replace("$", "").replace("KES", "").replace("USD", "")
        if not cleaned or cleaned.lower() in ["nan", "none", "null", ""]:
            return Decimal("0")
        try:
            return Decimal(cleaned)
        except Exception:
            return Decimal("0")
    return Decimal("0")


def parse_date_flexible(value: Union[str, date, datetime]) -> Optional[date]:
    """Parse date from various formats."""
    if value is None:
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        value = value.strip().split()[0]
        if not value:
            return None
        formats = [
            "%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y",
            "%m-%d-%Y", "%d-%m-%Y", "%Y%m%d",
            "%b %d, %Y", "%d %b %Y", "%B %d, %Y", "%d %B %Y",
        ]
        for fmt in formats:
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        except Exception:
            pass
    return None


def round_decimal(value: Decimal, places: int = 2) -> Decimal:
    """Round decimal to specified places."""
    if places < 0:
        return value
    quantizer = Decimal("0.1") ** places
    return value.quantize(quantizer, rounding=ROUND_HALF_UP)


def normalize_reference(ref: str) -> str:
    """Normalize a reference string for matching."""
    if not ref:
        return ""
    return re.sub(r"[^A-Z0-9\-_]", "", ref.upper().strip())


def normalize_description(desc: str) -> str:
    """Normalize description for comparison."""
    if not desc:
        return ""
    return re.sub(r"\s+", " ", desc.lower().strip())


def format_currency_display(amount: Decimal, currency: str = "USD") -> str:
    """Format amount for display with currency symbol."""
    symbols = {"USD": "$", "KES": "KES ", "EUR": "€", "GBP": "£"}
    symbol = symbols.get(currency, currency + " ")
    return f"{symbol}{amount:,.2f}"


def format_pct_display(value: float) -> str:
    """Format percentage for display."""
    return f"{value:.2%}"


def sanitize_sheet_name(name: str, max_length: int = 31) -> str:
    """Sanitize a string for use as Excel sheet name."""
    return re.sub(r"[\\/*?:\[\]]", "_", name)[:max_length]


def generate_run_id(prefix: str = "BSR") -> str:
    """Generate a unique run ID."""
    from datetime import timezone
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"{prefix}_{timestamp}"