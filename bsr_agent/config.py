"""
Configuration loader with validation for BSR Agent.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, TypeVar, Type

import yaml
from pydantic import BaseModel, ValidationError, Field

from .models import (
    Account, AccountType, SourceSystem,
    ReconciliationFrequency, RiskTier,
)

T = TypeVar("T", bound=BaseModel)


class AccountConfig(BaseModel):
    """Pydantic model for account configuration validation."""
    code: str
    name: str
    account_type: AccountType
    currency: str = "USD"
    frequency: ReconciliationFrequency = ReconciliationFrequency.MONTHLY
    risk_tier: RiskTier = RiskTier.MEDIUM
    gl_account_codes: list[str] = Field(default_factory=list)
    bank_account_ids: list[str] = Field(default_factory=list)
    subledger_codes: dict[str, list[str]] = Field(default_factory=dict)
    matching_rule_set: str = "default"
    materiality_threshold: float = Field(default=0.05, ge=0, le=1)
    materiality_floor: float = 100.0
    aging_buckets: list[int] = Field(default_factory=lambda: [0, 30, 60, 90, 180, 365])
    staleness_threshold_days: int = 90
    preparer_role: str = "accountant"
    reviewer_role: str = "senior_accountant"
    approver_role: str = "controller"
    requires_dual_approval: bool = False
    is_active: bool = True
    is_reconciling: bool = True
    auto_certify_threshold: float | None = None
    description: str = ""
    notes: str = ""


class MatchingRuleConfig(BaseModel):
    """Pydantic model for matching rule configuration."""
    name: str
    account_types: list[AccountType]
    exact_match_fields: list[str] = Field(default_factory=lambda: ["reference", "amount", "date"])
    fuzzy_amount_tolerance: float = 0.01
    fuzzy_date_tolerance_days: int = 1
    description_similarity_threshold: float = 0.8
    min_confidence_for_auto_match: float = 90.0
    allow_many_to_many: bool = False
    require_same_currency: bool = True


class AgingConfig(BaseModel):
    """Pydantic model for aging configuration."""
    name: str
    buckets: list[int] = Field(default_factory=lambda: [0, 30, 60, 90, 180, 365])
    staleness_threshold_days: int = 90
    critical_threshold_days: int = 180


class COAMappingConfig(BaseModel):
    """Pydantic model for COA mapping configuration."""
    source_system: SourceSystem
    mappings: dict[str, str]
    default_account_type: AccountType = AccountType.OTHER_CURRENT_ASSET


class BSRConfig(BaseModel):
    """Root configuration model."""
    co_code: str
    co_name: str
    base_currency: str = "USD"
    accounts: list[AccountConfig] = Field(default_factory=list)
    matching_rules: list[MatchingRuleConfig] = Field(default_factory=list)
    aging_policies: list[AgingConfig] = Field(default_factory=list)
    coa_mappings: list[COAMappingConfig] = Field(default_factory=list)


_config_cache: dict[Path, dict] = {}


def load_yaml_config(path: Path) -> dict[str, Any]:
    """Load and parse a YAML configuration file. Results are cached per path."""
    if path not in _config_cache:
        if not path.exists():
            raise FileNotFoundError(f"Configuration file not found: {path}")
        with open(path, "r") as f:
            _config_cache[path] = yaml.safe_load(f) or {}
    return _config_cache[path]


def validate_config(config_dict: dict, model_class: Type[T]) -> T:
    """Validate configuration dictionary against Pydantic model."""
    try:
        return model_class(**config_dict)
    except ValidationError as e:
        errors = []
        for error in e.errors():
            loc = " -> ".join(str(x) for x in error["loc"])
            errors.append(f"{loc}: {error['msg']}")
        raise ValueError(f"Configuration validation failed:\n" + "\n".join(errors))


def load_accounts_config(path: Path) -> list[Account]:
    """Load and validate accounts configuration."""
    config = load_yaml_config(path)
    validated = validate_config(config, BSRConfig)
    accounts = []
    for acc_config in validated.accounts:
        account = Account(
            code=acc_config.code,
            name=acc_config.name,
            account_type=acc_config.account_type,
            currency=acc_config.currency,
            frequency=acc_config.frequency,
            risk_tier=acc_config.risk_tier,
            gl_account_codes=acc_config.gl_account_codes,
            bank_account_ids=acc_config.bank_account_ids,
            subledger_codes=acc_config.subledger_codes,
            matching_rule_set=acc_config.matching_rule_set,
            materiality_threshold=acc_config.materiality_threshold,
            materiality_floor=acc_config.materiality_floor,
            aging_buckets=acc_config.aging_buckets,
            staleness_threshold_days=acc_config.staleness_threshold_days,
            preparer_role=acc_config.preparer_role,
            reviewer_role=acc_config.reviewer_role,
            approver_role=acc_config.approver_role,
            requires_dual_approval=acc_config.requires_dual_approval,
            is_active=acc_config.is_active,
            is_reconciling=acc_config.is_reconciling,
            auto_certify_threshold=acc_config.auto_certify_threshold,
            description=acc_config.description,
            notes=acc_config.notes,
        )
        accounts.append(account)
    return accounts


def load_matching_rules(path: Path) -> dict[str, MatchingRuleConfig]:
    """Load and validate matching rules configuration."""
    config = load_yaml_config(path)
    validated = validate_config(config, BSRConfig)
    return {rule.name: rule for rule in validated.matching_rules}


def load_aging_policy(path: Path, policy_name: str = "default") -> AgingConfig:
    """Load and validate aging policy configuration."""
    config = load_yaml_config(path)
    validated = validate_config(config, BSRConfig)
    for policy in validated.aging_policies:
        if policy.name == policy_name:
            return policy
    return AgingConfig(name="default")


def load_coa_mappings(path: Path) -> dict[SourceSystem, dict[str, str]]:
    """Load and validate COA mappings."""
    config = load_yaml_config(path)
    validated = validate_config(config, BSRConfig)
    mappings = {}
    for mapping in validated.coa_mappings:
        mappings[mapping.source_system] = mapping.mappings
    return mappings


def create_default_configs(output_dir: Path, co_code: str = "KE") -> None:
    """Create default configuration files for a new CO."""
    output_dir.mkdir(parents=True, exist_ok=True)

    accounts_config = {
        "co_code": co_code,
        "co_name": f"{co_code} Country Office",
        "base_currency": "USD",
        "accounts": [
            {
                "code": "1000",
                "name": "Cash - USD",
                "account_type": "cash",
                "currency": "USD",
                "frequency": "daily",
                "risk_tier": "high",
                "gl_account_codes": ["1000", "1001"],
                "bank_account_ids": ["MAIN-USD", "OPERATING-USD"],
                "matching_rule_set": "cash",
                "materiality_threshold": 0.01,
                "materiality_floor": 10.0,
            },
            {
                "code": "1010",
                "name": "Cash - Local Currency",
                "account_type": "cash",
                "currency": "KES",
                "frequency": "daily",
                "risk_tier": "high",
                "gl_account_codes": ["1010", "1011"],
                "bank_account_ids": ["MAIN-KES", "OPERATING-KES"],
                "matching_rule_set": "cash",
                "materiality_threshold": 0.01,
                "materiality_floor": 1000.0,
            },
            {
                "code": "1200",
                "name": "Accounts Receivable",
                "account_type": "accounts_receivable",
                "currency": "USD",
                "frequency": "monthly",
                "risk_tier": "medium",
                "gl_account_codes": ["1200"],
                "subledger_codes": {"ar": ["1200-AR"]},
                "matching_rule_set": "ar",
                "materiality_threshold": 0.05,
                "materiality_floor": 500.0,
            },
            {
                "code": "2000",
                "name": "Accounts Payable",
                "account_type": "accounts_payable",
                "currency": "USD",
                "frequency": "monthly",
                "risk_tier": "medium",
                "gl_account_codes": ["2000"],
                "subledger_codes": {"ap": ["2000-AP"]},
                "matching_rule_set": "ap",
                "materiality_threshold": 0.05,
                "materiality_floor": 500.0,
            },
            {
                "code": "1500",
                "name": "Prepaid Expenses",
                "account_type": "prepaid_expenses",
                "currency": "USD",
                "frequency": "monthly",
                "risk_tier": "low",
                "gl_account_codes": ["1500"],
                "matching_rule_set": "prepaid",
                "materiality_threshold": 0.10,
                "materiality_floor": 1000.0,
            },
        ],
        "matching_rules": [
            {
                "name": "cash",
                "account_types": ["cash", "bank"],
                "exact_match_fields": ["reference", "amount", "date"],
                "fuzzy_amount_tolerance": 0.0,
                "fuzzy_date_tolerance_days": 1,
                "min_confidence_for_auto_match": 95.0,
            },
            {
                "name": "ar",
                "account_types": ["accounts_receivable"],
                "exact_match_fields": ["reference", "amount"],
                "fuzzy_amount_tolerance": 0.01,
                "fuzzy_date_tolerance_days": 3,
                "description_similarity_threshold": 0.7,
                "min_confidence_for_auto_match": 85.0,
            },
            {
                "name": "ap",
                "account_types": ["accounts_payable"],
                "exact_match_fields": ["reference", "amount"],
                "fuzzy_amount_tolerance": 0.01,
                "fuzzy_date_tolerance_days": 3,
                "description_similarity_threshold": 0.7,
                "min_confidence_for_auto_match": 85.0,
            },
            {
                "name": "prepaid",
                "account_types": ["prepaid_expenses", "accrued_expenses"],
                "exact_match_fields": ["reference", "amount"],
                "fuzzy_amount_tolerance": 0.01,
                "fuzzy_date_tolerance_days": 7,
                "min_confidence_for_auto_match": 80.0,
            },
            {
                "name": "default",
                "account_types": ["other_current_asset", "other_current_liability", "fixed_assets", "inventory", "intercompany_receivable", "intercompany_payable", "deferred_revenue", "long_term_debt", "equity"],
                "exact_match_fields": ["reference", "amount", "date"],
                "fuzzy_amount_tolerance": 0.01,
                "fuzzy_date_tolerance_days": 5,
                "min_confidence_for_auto_match": 80.0,
            },
        ],
        "aging_policies": [
            {
                "name": "default",
                "buckets": [0, 30, 60, 90, 180, 365],
                "staleness_threshold_days": 90,
                "critical_threshold_days": 180,
            },
            {
                "name": "cash",
                "buckets": [0, 1, 3, 7, 30],
                "staleness_threshold_days": 3,
                "critical_threshold_days": 7,
            },
        ],
        "coa_mappings": [
            {
                "source_system": "netsuite_gl",
                "mappings": {
                    "1000": "1000", "1001": "1000", "1010": "1010", "1011": "1010",
                    "1200": "1200", "2000": "2000", "1500": "1500",
                },
                "default_account_type": "other_current_asset",
            },
            {
                "source_system": "bank_statement",
                "mappings": {
                    "MAIN-USD": "1000", "OPERATING-USD": "1000",
                    "MAIN-KES": "1010", "OPERATING-KES": "1010",
                },
                "default_account_type": "cash",
            },
        ],
    }

    with open(output_dir / "accounts.yaml", "w") as f:
        yaml.dump(accounts_config, f, default_flow_style=False, sort_keys=False)

    print(f"Created default configurations in {output_dir}")