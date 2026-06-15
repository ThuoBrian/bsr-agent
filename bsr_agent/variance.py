"""
Variance analysis - balance comparison, variance calculation, aging, and staleness detection.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from .config import AgingConfig
from .models import (
    Account,
    AccountType,
    ExceptionType,
    ReconciliationException,
    SourceSystem,
    Transaction,
)


__all__ = [
    "AgingBucket",
    "AgingCalculator",
    "AgingResult",
    "BalanceComparison",
    "BalanceComparator",
    "StalenessDetector",
    "StalenessResult",
    "VarianceCalculator",
    "VarianceResult",
]


# ---------------------------------------------------------------------------
# Balance comparison
# ---------------------------------------------------------------------------


@dataclass
class BalanceComparison:
    """Result of comparing balances across sources."""

    account_code: str
    period_end: str
    currency: str

    gl_balance: Decimal = Decimal("0")
    subledger_balance: Decimal = Decimal("0")
    bank_balance: Decimal = Decimal("0")

    # Source breakdown
    gl_debits: Decimal = Decimal("0")
    gl_credits: Decimal = Decimal("0")
    sl_debits: Decimal = Decimal("0")
    sl_credits: Decimal = Decimal("0")
    bank_debits: Decimal = Decimal("0")
    bank_credits: Decimal = Decimal("0")

    # Variances
    gl_vs_sl_variance: Decimal = Decimal("0")
    gl_vs_bank_variance: Decimal = Decimal("0")
    sl_vs_bank_variance: Decimal = Decimal("0")

    # Transaction counts
    gl_transaction_count: int = 0
    sl_transaction_count: int = 0
    bank_transaction_count: int = 0

    # Matched counts
    matched_gl_count: int = 0
    matched_sl_count: int = 0
    matched_bank_count: int = 0


class BalanceComparator:
    """
    Compares balances across GL, sub-ledgers, and bank statements.
    """

    def __init__(self):
        pass

    def compare_balances(
        self,
        gl_transactions: list[Transaction],
        subledger_transactions: list[Transaction],
        bank_transactions: list[Transaction],
        account: Account,
        period_end: str,
    ) -> BalanceComparison:
        """
        Compare balances for a single account across all sources.

        Args:
            gl_transactions: GL transactions for the account
            subledger_transactions: Sub-ledger transactions for the account
            bank_transactions: Bank transactions for the account
            account: Account configuration
            period_end: Period end date

        Returns:
            BalanceComparison with all balances and variances
        """
        # Filter by account
        gl_txns = [t for t in gl_transactions if t.account_code == account.code]
        sl_txns = [t for t in subledger_transactions if t.account_code == account.code]
        bank_txns = [t for t in bank_transactions if t.account_code == account.code]

        # Calculate GL balance
        gl_debits = sum(t.amount for t in gl_txns if t.side.value == "debit")
        gl_credits = sum(t.amount for t in gl_txns if t.side.value == "credit")
        gl_balance = gl_debits - gl_credits

        # Calculate sub-ledger balance
        sl_debits = sum(t.amount for t in sl_txns if t.side.value == "debit")
        sl_credits = sum(t.amount for t in sl_txns if t.side.value == "credit")
        sl_balance = sl_debits - sl_credits

        # Calculate bank balance
        # Bank statements use opposite sign convention to GL for cash/bank accounts:
        # a deposit is a credit on the bank statement but a debit on the GL.
        bank_debits = sum(t.amount for t in bank_txns if t.side.value == "debit")
        bank_credits = sum(t.amount for t in bank_txns if t.side.value == "credit")
        if account.account_type in (AccountType.CASH, AccountType.BANK):
            bank_balance = bank_credits - bank_debits
        else:
            bank_balance = bank_debits - bank_credits

        # Count matched transactions
        matched_gl = sum(1 for t in gl_txns if t.is_matched)
        matched_sl = sum(1 for t in sl_txns if t.is_matched)
        matched_bank = sum(1 for t in bank_txns if t.is_matched)

        comparison = BalanceComparison(
            account_code=account.code,
            period_end=period_end,
            currency=account.currency,
            gl_balance=gl_balance,
            subledger_balance=sl_balance,
            bank_balance=bank_balance,
            gl_debits=gl_debits,
            gl_credits=gl_credits,
            sl_debits=sl_debits,
            sl_credits=sl_credits,
            bank_debits=bank_debits,
            bank_credits=bank_credits,
            gl_vs_sl_variance=gl_balance - sl_balance,
            gl_vs_bank_variance=gl_balance - bank_balance,
            sl_vs_bank_variance=sl_balance - bank_balance,
            gl_transaction_count=len(gl_txns),
            sl_transaction_count=len(sl_txns),
            bank_transaction_count=len(bank_txns),
            matched_gl_count=matched_gl,
            matched_sl_count=matched_sl,
            matched_bank_count=matched_bank,
        )

        return comparison

    def compare_all_accounts(
        self,
        gl_transactions: list[Transaction],
        subledger_transactions: list[Transaction],
        bank_transactions: list[Transaction],
        accounts: list[Account],
        period_end: str,
    ) -> list[BalanceComparison]:
        """Compare balances for all accounts."""
        comparisons = []
        for account in accounts:
            if account.is_reconciling:
                comp = self.compare_balances(
                    gl_transactions, subledger_transactions, bank_transactions,
                    account, period_end
                )
                comparisons.append(comp)
        return comparisons


@dataclass
class VarianceResult:
    """Result of variance analysis for an account."""

    account_code: str
    account_name: str
    comparison: BalanceComparison

    # Materiality
    materiality_threshold: Decimal
    is_material: bool = False

    # Variance breakdown
    variance_amount: Decimal = Decimal("0")
    variance_pct: float = 0.0

    # Classification
    variance_type: str = ""  # "timing", "permanent", "error", "unknown"

    # Exceptions generated
    exceptions: list[ReconciliationException] = field(default_factory=list)


class VarianceCalculator:
    """
    Calculates and classifies variances between GL and sub-ledger/bank balances.
    """

    def __init__(self, default_materiality: Decimal = Decimal("0.05"), default_floor: Decimal = Decimal("100")):
        self.default_materiality = default_materiality
        self.default_floor = default_floor

    def calculate_variances(
        self,
        comparisons: list[BalanceComparison],
        accounts: list[Account],
    ) -> list[VarianceResult]:
        """
        Calculate variances for all accounts.

        Args:
            comparisons: Balance comparisons from BalanceComparator
            accounts: Account configurations with materiality settings

        Returns:
            List of VarianceResult objects
        """
        results = []
        account_map = {a.code: a for a in accounts}

        for comp in comparisons:
            account = account_map.get(comp.account_code)
            if not account:
                continue

            # Determine which variance to use based on account type
            if account.account_type.value in ["cash", "bank"]:
                primary_variance = comp.gl_vs_bank_variance
                primary_balance = comp.bank_balance
            elif account.account_type.value in ["accounts_receivable", "accounts_payable"]:
                primary_variance = comp.gl_vs_sl_variance
                primary_balance = comp.subledger_balance
            else:
                primary_variance = comp.gl_vs_sl_variance
                primary_balance = comp.subledger_balance if comp.subledger_balance != 0 else comp.gl_balance

            # Calculate materiality
            materiality_threshold = account.effective_materiality(primary_balance)

            # Variance percentage
            variance_pct = 0.0
            if primary_balance != 0:
                variance_pct = float(abs(primary_variance) / abs(primary_balance))

            is_material = abs(primary_variance) >= materiality_threshold

            # Classify variance
            variance_type = self._classify_variance(
                comp, account, primary_variance, is_material
            )

            result = VarianceResult(
                account_code=comp.account_code,
                account_name=account.name,
                comparison=comp,
                materiality_threshold=materiality_threshold,
                is_material=is_material,
                variance_amount=primary_variance,
                variance_pct=variance_pct,
                variance_type=variance_type,
            )

            # Generate exceptions for material variances
            if is_material:
                exc = self._create_exception(result, comp, account)
                result.exceptions.append(exc)

            results.append(result)

        return results

    def _classify_variance(
        self,
        comp: BalanceComparison,
        account: Account,
        variance: Decimal,
        is_material: bool,
    ) -> str:
        """Classify the type of variance."""
        if not is_material:
            return "immaterial"

        # Check if it's a timing difference (matched transactions account for it)
        matched_gl_pct = 0.0
        if comp.gl_transaction_count > 0:
            matched_gl_pct = comp.matched_gl_count / comp.gl_transaction_count

        if matched_gl_pct >= 0.9:
            return "timing"

        # Check if sub-ledger vs bank matches (suggests GL error)
        if comp.sl_vs_bank_variance == 0 and comp.gl_vs_sl_variance != 0:
            return "gl_error"

        # Check if GL vs bank matches (suggests sub-ledger error)
        if comp.gl_vs_bank_variance == 0 and comp.gl_vs_sl_variance != 0:
            return "subledger_error"

        return "unknown"

    def _create_exception(
        self,
        result: VarianceResult,
        comp: BalanceComparison,
        account: Account,
    ) -> ReconciliationException:
        """Create a ReconciliationException for a material variance."""
        # Determine exception type
        exc_type_map = {
            "timing": ExceptionType.TIMING_DIFFERENCE,
            "gl_error": ExceptionType.DATA_ENTRY_ERROR,
            "subledger_error": ExceptionType.DATA_ENTRY_ERROR,
            "unknown": ExceptionType.OTHER,
        }
        exc_type = exc_type_map.get(result.variance_type, ExceptionType.OTHER)

        # Determine priority
        if account.risk_tier.value == "high":
            priority = "critical"
        elif account.risk_tier.value == "medium":
            priority = "high"
        else:
            priority = "normal"

        # Create description
        desc_parts = [
            f"Material variance in {account.name} ({account.code}):",
            f"GL Balance: {comp.gl_balance:,.2f} {comp.currency}",
        ]

        if account.account_type.value in ["cash", "bank"]:
            desc_parts.append(f"Bank Balance: {comp.bank_balance:,.2f} {comp.currency}")
            desc_parts.append(f"Variance (GL vs Bank): {result.variance_amount:,.2f} {comp.currency}")
        else:
            desc_parts.append(f"Sub-ledger Balance: {comp.subledger_balance:,.2f} {comp.currency}")
            desc_parts.append(f"Variance (GL vs Sub-ledger): {result.variance_amount:,.2f} {comp.currency}")

        desc_parts.append(f"Variance %: {result.variance_pct:.2%}")
        desc_parts.append(f"Materiality Threshold: {result.materiality_threshold:,.2f} {comp.currency}")

        return ReconciliationException(
            account_code=comp.account_code,
            period_id="",  # Set by caller
            exception_type=exc_type,
            description="\n".join(desc_parts),
            amount=abs(result.variance_amount),
            currency=comp.currency,
            days_outstanding=0,
            aging_bucket="Current",
            priority=priority,
        )


# ---------------------------------------------------------------------------
# Aging calculation
# ---------------------------------------------------------------------------


@dataclass
class AgingBucket:
    """Represents an aging bucket with its transactions."""

    label: str
    min_days: int
    max_days: Optional[int]  # None for open-ended
    amount: Decimal = Decimal("0")
    count: int = 0
    transactions: list[Transaction] = field(default_factory=list)


@dataclass
class AgingResult:
    """Complete aging analysis for an account."""

    account_code: str
    period_end: date
    buckets: list[AgingBucket] = field(default_factory=list)
    total_unreconciled: Decimal = Decimal("0")
    total_count: int = 0
    oldest_item_days: int = 0
    stale_items: list[Transaction] = field(default_factory=list)
    critical_items: list[Transaction] = field(default_factory=list)


class AgingCalculator:
    """
    Calculates aging of unreconciled transactions.
    """

    def __init__(self, config: Optional[AgingConfig] = None):
        self.config = config or AgingConfig(
            name="default",
            buckets=[0, 30, 60, 90, 180, 365],
            staleness_threshold_days=90,
            critical_threshold_days=180,
        )

    def calculate_aging(
        self,
        unmatched_transactions: list[Transaction],
        period_end: date,
        account: Optional[Account] = None,
    ) -> AgingResult:
        """
        Calculate aging for a list of unmatched transactions.

        Args:
            unmatched_transactions: Transactions that are not matched
            period_end: Period end date for aging calculation
            account: Optional account config for policy overrides

        Returns:
            AgingResult with bucketed transactions
        """
        # Use account-specific aging policy if available
        buckets_config = self.config.buckets
        staleness_threshold = self.config.staleness_threshold_days
        critical_threshold = self.config.critical_threshold_days

        if account and account.aging_buckets:
            buckets_config = account.aging_buckets
            staleness_threshold = account.staleness_threshold_days

        # Create aging buckets
        buckets = self._create_buckets(buckets_config)

        # Age each transaction
        for txn in unmatched_transactions:
            days_outstanding = (period_end - txn.transaction_date).days
            if days_outstanding < 0:
                days_outstanding = 0  # Future-dated transactions

            # Find appropriate bucket
            bucket = self._find_bucket(buckets, days_outstanding)
            if bucket:
                bucket.amount += txn.amount
                bucket.count += 1
                bucket.transactions.append(txn)

        # Calculate totals
        total_amount = sum(b.amount for b in buckets)
        total_count = sum(b.count for b in buckets)

        # Identify stale and critical items
        stale_items = []
        critical_items = []
        oldest_days = 0

        for txn in unmatched_transactions:
            days = (period_end - txn.transaction_date).days
            if days > oldest_days:
                oldest_days = days

            if days >= critical_threshold:
                critical_items.append(txn)
            elif days >= staleness_threshold:
                stale_items.append(txn)

        return AgingResult(
            account_code=unmatched_transactions[0].account_code if unmatched_transactions else "",
            period_end=period_end,
            buckets=buckets,
            total_unreconciled=total_amount,
            total_count=total_count,
            oldest_item_days=oldest_days,
            stale_items=stale_items,
            critical_items=critical_items,
        )

    def _create_buckets(self, bucket_boundaries: list[int]) -> list[AgingBucket]:
        """Create aging buckets from boundary list."""
        buckets = []
        for i in range(len(bucket_boundaries) - 1):
            min_days = bucket_boundaries[i]
            max_days = bucket_boundaries[i + 1] - 1
            if min_days == 0:
                label = f"0-{max_days}"
            else:
                label = f"{min_days}-{max_days}"
            buckets.append(AgingBucket(label=label, min_days=min_days, max_days=max_days))

        # Open-ended bucket
        last_min = bucket_boundaries[-1]
        buckets.append(AgingBucket(
            label=f"{last_min}+",
            min_days=last_min,
            max_days=None,
        ))

        return buckets

    def _find_bucket(self, buckets: list[AgingBucket], days: int) -> Optional[AgingBucket]:
        """Find the appropriate bucket for a given number of days."""
        for bucket in buckets:
            if bucket.max_days is None:
                if days >= bucket.min_days:
                    return bucket
            else:
                if bucket.min_days <= days <= bucket.max_days:
                    return bucket
        return buckets[-1] if buckets else None

    def calculate_aging_by_party(
        self,
        unmatched_transactions: list[Transaction],
        period_end: date,
    ) -> dict[str, AgingResult]:
        """Calculate aging grouped by party (vendor/customer)."""
        by_party = defaultdict(list)
        for txn in unmatched_transactions:
            party = txn.party_name.strip().upper() if txn.party_name else "UNKNOWN"
            by_party[party].append(txn)

        results = {}
        for party, txns in by_party.items():
            results[party] = self.calculate_aging(txns, period_end)

        return results


@dataclass
class StalenessResult:
    """Result of staleness detection."""

    account_code: str
    period_end: date
    staleness_threshold_days: int
    critical_threshold_days: int
    stale_items: list[Transaction] = field(default_factory=list)
    critical_items: list[Transaction] = field(default_factory=list)
    exceptions: list[ReconciliationException] = field(default_factory=list)


class StalenessDetector:
    """
    Detects stale and critical unreconciled items and creates exceptions.
    """

    def __init__(self):
        pass

    def detect_staleness(
        self,
        aging_result: AgingResult,
        account: Account,
        period_id: str,
    ) -> StalenessResult:
        """
        Detect stale items and create exceptions.

        Args:
            aging_result: Result from AgingCalculator
            account: Account configuration
            period_id: Reconciliation period ID

        Returns:
            StalenessResult with exceptions
        """
        result = StalenessResult(
            account_code=aging_result.account_code,
            period_end=aging_result.period_end,
            staleness_threshold_days=account.staleness_threshold_days,
            critical_threshold_days=180,  # Default
        )

        # Use account's thresholds if configured
        staleness_threshold = account.staleness_threshold_days
        critical_threshold = 180  # Could be from aging policy

        result.stale_items = aging_result.stale_items
        result.critical_items = aging_result.critical_items

        # Create exceptions for stale items
        for txn in aging_result.stale_items:
            days = (aging_result.period_end - txn.transaction_date).days
            exc = ReconciliationException(
                account_code=aging_result.account_code,
                period_id=period_id,
                exception_type=ExceptionType.TIMING_DIFFERENCE,
                description=f"Stale unreconciled item: {txn.reference} - {txn.description[:100]}",
                amount=txn.amount,
                currency=txn.currency,
                transaction_ids=[txn.id],
                days_outstanding=days,
                aging_bucket=self._get_bucket_label(days, account.aging_buckets),
                priority="high" if account.risk_tier.value == "high" else "normal",
            )
            result.exceptions.append(exc)

        # Create exceptions for critical items
        for txn in aging_result.critical_items:
            days = (aging_result.period_end - txn.transaction_date).days
            exc = ReconciliationException(
                account_code=aging_result.account_code,
                period_id=period_id,
                exception_type=ExceptionType.TIMING_DIFFERENCE,
                description=f"CRITICAL: Long-outstanding unreconciled item: {txn.reference} - {txn.description[:100]}",
                amount=txn.amount,
                currency=txn.currency,
                transaction_ids=[txn.id],
                days_outstanding=days,
                aging_bucket=self._get_bucket_label(days, account.aging_buckets),
                priority="critical",
            )
            result.exceptions.append(exc)

        return result

    def _get_bucket_label(self, days: int, bucket_boundaries: list[int]) -> str:
        """Get aging bucket label for days."""
        for i in range(len(bucket_boundaries) - 1):
            if bucket_boundaries[i] <= days < bucket_boundaries[i + 1]:
                return f"{bucket_boundaries[i]}-{bucket_boundaries[i + 1] - 1}"
        return f"{bucket_boundaries[-1]}+"