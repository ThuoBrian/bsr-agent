"""
Data models for BSR Agent - all domain objects in one module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Optional
from uuid import uuid4


# --- Enums ---

class MatchStatus(Enum):
    UNMATCHED = "unmatched"
    EXACT_MATCH = "exact_match"
    FUZZY_MATCH = "fuzzy_match"
    MANUAL_MATCH = "manual_match"
    PARTIAL_MATCH = "partial_match"
    DISPUTED = "disputed"
    IGNORED = "ignored"


class MatchType(Enum):
    ONE_TO_ONE = "one_to_one"
    ONE_TO_MANY = "one_to_many"
    MANY_TO_ONE = "many_to_one"
    MANY_TO_MANY = "many_to_many"


class ExceptionType(Enum):
    TIMING_DIFFERENCE = "timing_difference"
    MISSING_DOCUMENTATION = "missing_documentation"
    DATA_ENTRY_ERROR = "data_entry_error"
    ROUNDING_DIFFERENCE = "rounding_difference"
    FX_DIFFERENCE = "fx_difference"
    UNAUTHORIZED_TRANSACTION = "unauthorized_transaction"
    DUPLICATE_ENTRY = "duplicate_entry"
    MISSING_ENTRY = "missing_entry"
    CLASSIFICATION_ERROR = "classification_error"
    OTHER = "other"


class ReviewState(Enum):
    """Review workflow states for reconciliation periods."""
    DRAFT = "draft"
    PREPARER_SUBMITTED = "preparer_submitted"
    REVIEWER_APPROVED = "reviewer_approved"
    APPROVER_SIGNED = "approver_signed"
    ARCHIVED = "archived"
    REJECTED = "rejected"


class AccountType(Enum):
    CASH = "cash"
    BANK = "bank"
    ACCOUNTS_RECEIVABLE = "accounts_receivable"
    ACCOUNTS_PAYABLE = "accounts_payable"
    PREPAID_EXPENSES = "prepaid_expenses"
    ACCRUED_EXPENSES = "accrued_expenses"
    FIXED_ASSETS = "fixed_assets"
    INVENTORY = "inventory"
    INTERCOMPANY_RECEIVABLE = "intercompany_receivable"
    INTERCOMPANY_PAYABLE = "intercompany_payable"
    DEFERRED_REVENUE = "deferred_revenue"
    OTHER_CURRENT_ASSET = "other_current_asset"
    OTHER_CURRENT_LIABILITY = "other_current_liability"
    LONG_TERM_DEBT = "long_term_debt"
    EQUITY = "equity"


class SourceSystem(Enum):
    NETSUITE_GL = "netsuite_gl"
    BANK_STATEMENT = "bank_statement"
    AP_SUBLEDGER = "ap_subledger"
    AR_SUBLEDGER = "ar_subledger"
    FIXED_ASSET_REGISTER = "fixed_asset_register"
    INVENTORY_SYSTEM = "inventory_system"
    PAYROLL = "payroll"
    TREASURY = "treasury"
    MANUAL = "manual"


class TransactionSide(Enum):
    DEBIT = "debit"
    CREDIT = "credit"


class ReconciliationFrequency(Enum):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    ANNUAL = "annual"


class RiskTier(Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


# --- Constants ---

DEFAULT_MATERIALITY_THRESHOLD: float = 0.05
DEFAULT_MATCH_TOLERANCE_AMOUNT: float = 0.01
DEFAULT_MATCH_TOLERANCE_DAYS: int = 1
DEFAULT_AGING_BUCKETS: list[int] = [0, 30, 60, 90, 180, 365]


# --- Transaction ---

@dataclass
class Transaction:
    """Unified transaction model from any source system."""
    id: str = field(default_factory=lambda: str(uuid4()))
    source_system: SourceSystem = SourceSystem.MANUAL
    source_id: str = ""
    account_code: str = ""
    account_name: str = ""
    transaction_date: date = field(default_factory=date.today)
    posting_date: Optional[date] = None
    side: TransactionSide = TransactionSide.DEBIT
    amount: Decimal = Decimal("0")
    currency: str = "USD"
    description: str = ""
    reference: str = ""
    secondary_reference: str = ""
    party_name: str = ""
    party_id: str = ""
    match_status: MatchStatus = MatchStatus.UNMATCHED
    match_type: Optional[MatchType] = None
    match_group_id: Optional[str] = None
    match_confidence: float = 0.0
    matched_to: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    raw_data: dict = field(default_factory=dict)

    def __post_init__(self):
        if isinstance(self.amount, (int, float, str)):
            self.amount = Decimal(str(self.amount))
        if isinstance(self.transaction_date, str):
            self.transaction_date = date.fromisoformat(self.transaction_date)
        if self.posting_date and isinstance(self.posting_date, str):
            self.posting_date = date.fromisoformat(self.posting_date)
        if isinstance(self.created_at, str):
            self.created_at = datetime.fromisoformat(self.created_at)
        if isinstance(self.updated_at, str):
            self.updated_at = datetime.fromisoformat(self.updated_at)

    @property
    def signed_amount(self) -> Decimal:
        return self.amount if self.side == TransactionSide.DEBIT else -self.amount

    @property
    def is_matched(self) -> bool:
        return self.match_status != MatchStatus.UNMATCHED

    @property
    def match_key(self) -> tuple:
        return (
            self.account_code,
            self.reference.strip().upper(),
            self.amount,
            self.transaction_date.isoformat(),
            self.side.value,
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_system": self.source_system.value,
            "source_id": self.source_id,
            "account_code": self.account_code,
            "account_name": self.account_name,
            "transaction_date": self.transaction_date.isoformat(),
            "posting_date": self.posting_date.isoformat() if self.posting_date else None,
            "side": self.side.value,
            "amount": str(self.amount),
            "currency": self.currency,
            "description": self.description,
            "reference": self.reference,
            "secondary_reference": self.secondary_reference,
            "party_name": self.party_name,
            "party_id": self.party_id,
            "match_status": self.match_status.value,
            "match_type": self.match_type.value if self.match_type else None,
            "match_group_id": self.match_group_id,
            "match_confidence": self.match_confidence,
            "matched_to": self.matched_to,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "raw_data": self.raw_data,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Transaction:
        if "source_system" in data and isinstance(data["source_system"], str):
            data["source_system"] = SourceSystem(data["source_system"])
        if "side" in data and isinstance(data["side"], str):
            data["side"] = TransactionSide(data["side"])
        if "match_status" in data and isinstance(data["match_status"], str):
            data["match_status"] = MatchStatus(data["match_status"])
        if "match_type" in data and data["match_type"] and isinstance(data["match_type"], str):
            data["match_type"] = MatchType(data["match_type"])
        return cls(**data)


@dataclass
class MatchGroup:
    """A group of matched transactions across source systems."""
    id: str = field(default_factory=lambda: str(uuid4()))
    transactions: list[Transaction] = field(default_factory=list)
    match_type: MatchType = MatchType.ONE_TO_ONE
    confidence: float = 0.0
    created_at: datetime = field(default_factory=datetime.now)
    reviewed: bool = False
    reviewer_notes: str = ""

    @property
    def source_systems(self) -> set[SourceSystem]:
        return {t.source_system for t in self.transactions}

    @property
    def net_amount(self) -> Decimal:
        return sum(t.signed_amount for t in self.transactions)

    @property
    def is_balanced(self) -> bool:
        return abs(self.net_amount) <= Decimal("0.01")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "transaction_ids": [t.id for t in self.transactions],
            "match_type": self.match_type.value,
            "confidence": self.confidence,
            "created_at": self.created_at.isoformat(),
            "reviewed": self.reviewed,
            "reviewer_notes": self.reviewer_notes,
            "net_amount": str(self.net_amount),
            "is_balanced": self.is_balanced,
        }


# --- Account ---

@dataclass
class Account:
    """Balance sheet account configuration."""
    code: str
    name: str
    account_type: AccountType
    currency: str = "USD"
    frequency: ReconciliationFrequency = ReconciliationFrequency.MONTHLY
    risk_tier: RiskTier = RiskTier.MEDIUM
    gl_account_codes: list[str] = field(default_factory=list)
    bank_account_ids: list[str] = field(default_factory=list)
    subledger_codes: dict[str, list[str]] = field(default_factory=dict)
    matching_rule_set: str = "default"
    materiality_threshold: Decimal = Decimal("0.05")
    materiality_floor: Decimal = Decimal("100")
    aging_buckets: list[int] = field(default_factory=lambda: [0, 30, 60, 90, 180, 365])
    staleness_threshold_days: int = 90
    preparer_role: str = "accountant"
    reviewer_role: str = "senior_accountant"
    approver_role: str = "controller"
    requires_dual_approval: bool = False
    is_active: bool = True
    is_reconciling: bool = True
    auto_certify_threshold: Optional[Decimal] = None
    description: str = ""
    notes: str = ""

    def __post_init__(self):
        if isinstance(self.materiality_threshold, (int, float, str)):
            self.materiality_threshold = Decimal(str(self.materiality_threshold))
        if isinstance(self.materiality_floor, (int, float, str)):
            self.materiality_floor = Decimal(str(self.materiality_floor))
        if isinstance(self.auto_certify_threshold, (int, float, str, type(None))) and self.auto_certify_threshold is not None:
            self.auto_certify_threshold = Decimal(str(self.auto_certify_threshold))

    def effective_materiality(self, balance: Decimal) -> Decimal:
        threshold_amount = abs(balance) * self.materiality_threshold
        return max(threshold_amount, self.materiality_floor)

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "name": self.name,
            "account_type": self.account_type.value,
            "currency": self.currency,
            "frequency": self.frequency.value,
            "risk_tier": self.risk_tier.value,
            "gl_account_codes": self.gl_account_codes,
            "bank_account_ids": self.bank_account_ids,
            "subledger_codes": self.subledger_codes,
            "matching_rule_set": self.matching_rule_set,
            "materiality_threshold": str(self.materiality_threshold),
            "materiality_floor": str(self.materiality_floor),
            "aging_buckets": self.aging_buckets,
            "staleness_threshold_days": self.staleness_threshold_days,
            "is_active": self.is_active,
            "is_reconciling": self.is_reconciling,
            "description": self.description,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Account:
        if "account_type" in data and isinstance(data["account_type"], str):
            data["account_type"] = AccountType(data["account_type"])
        if "frequency" in data and isinstance(data["frequency"], str):
            data["frequency"] = ReconciliationFrequency(data["frequency"])
        if "risk_tier" in data and isinstance(data["risk_tier"], str):
            data["risk_tier"] = RiskTier(data["risk_tier"])
        return cls(**data)


@dataclass
class AccountBalance:
    """Balance snapshot for an account."""
    account_code: str
    as_of_date: str
    gl_balance: Decimal = Decimal("0")
    subledger_balance: Decimal = Decimal("0")
    bank_balance: Decimal = Decimal("0")
    currency: str = "USD"

    @property
    def gl_vs_subledger_variance(self) -> Decimal:
        return self.gl_balance - self.subledger_balance

    @property
    def gl_vs_bank_variance(self) -> Decimal:
        return self.gl_balance - self.bank_balance

    @property
    def subledger_vs_bank_variance(self) -> Decimal:
        return self.subledger_balance - self.bank_balance


# --- Reconciliation ---

@dataclass
class ReconciliationPeriod:
    """A month-end reconciliation period."""
    id: str = field(default_factory=lambda: str(uuid4()))
    co_code: str = ""
    period_start: date = field(default_factory=date.today)
    period_end: date = field(default_factory=date.today)
    name: str = ""
    accounts_config_version: str = ""
    matching_rules_version: str = ""
    coa_mapping_version: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)

    def __post_init__(self):
        if isinstance(self.period_start, str):
            self.period_start = date.fromisoformat(self.period_start)
        if isinstance(self.period_end, str):
            self.period_end = date.fromisoformat(self.period_end)
        if isinstance(self.created_at, str):
            self.created_at = datetime.fromisoformat(self.created_at)
        if isinstance(self.updated_at, str):
            self.updated_at = datetime.fromisoformat(self.updated_at)

    @property
    def period_key(self) -> str:
        return f"{self.co_code}_{self.period_end.strftime('%Y-%m')}"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "co_code": self.co_code,
            "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
            "name": self.name,
            "accounts_config_version": self.accounts_config_version,
            "matching_rules_version": self.matching_rules_version,
            "coa_mapping_version": self.coa_mapping_version,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> ReconciliationPeriod:
        return cls(**data)


@dataclass
class ReconciliationException:
    """An exception/variance item requiring review."""
    id: str = field(default_factory=lambda: str(uuid4()))
    account_code: str = ""
    period_id: str = ""
    exception_type: ExceptionType = ExceptionType.OTHER
    description: str = ""
    amount: Decimal = Decimal("0")
    currency: str = "USD"
    transaction_ids: list[str] = field(default_factory=list)
    match_group_id: Optional[str] = None
    days_outstanding: int = 0
    aging_bucket: str = ""
    is_explained: bool = False
    explanation: str = ""
    resolution_action: str = ""
    identified_by: str = ""
    identified_at: datetime = field(default_factory=datetime.now)
    assigned_to: str = ""
    resolved_at: Optional[datetime] = None
    resolved_by: str = ""
    priority: str = "normal"

    def __post_init__(self):
        if isinstance(self.amount, (int, float, str)):
            self.amount = Decimal(str(self.amount))
        if isinstance(self.exception_type, str):
            self.exception_type = ExceptionType(self.exception_type)
        if isinstance(self.identified_at, str):
            self.identified_at = datetime.fromisoformat(self.identified_at)
        if self.resolved_at and isinstance(self.resolved_at, str):
            self.resolved_at = datetime.fromisoformat(self.resolved_at)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "account_code": self.account_code,
            "period_id": self.period_id,
            "exception_type": self.exception_type.value,
            "description": self.description,
            "amount": str(self.amount),
            "currency": self.currency,
            "transaction_ids": self.transaction_ids,
            "match_group_id": self.match_group_id,
            "days_outstanding": self.days_outstanding,
            "aging_bucket": self.aging_bucket,
            "is_explained": self.is_explained,
            "explanation": self.explanation,
            "resolution_action": self.resolution_action,
            "identified_by": self.identified_by,
            "identified_at": self.identified_at.isoformat(),
            "assigned_to": self.assigned_to,
            "resolved_at": self.resolved_at.isoformat() if self.resolved_at else None,
            "resolved_by": self.resolved_by,
            "priority": self.priority,
        }


@dataclass
class ReconciliationResult:
    """Result of reconciliation for a single account-period."""
    account_code: str = ""
    period_id: str = ""
    total_gl_transactions: int = 0
    total_other_transactions: int = 0
    total_matched_transactions: int = 0
    match_groups: list[MatchGroup] = field(default_factory=list)
    exceptions: list[ReconciliationException] = field(default_factory=list)

    @property
    def match_rate(self) -> float:
        if self.total_gl_transactions == 0:
            return 1.0
        return self.total_matched_transactions / self.total_gl_transactions