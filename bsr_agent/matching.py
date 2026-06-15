"""
Matching module - Merged flat module containing all matching strategies.

Provides exact matching, fuzzy matching, many-to-many matching,
scoring/ranking, and the composite matching pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional
from decimal import Decimal
from datetime import date, timedelta
from collections import defaultdict
import difflib
import re

from .models import Transaction, MatchStatus, MatchType, MatchGroup, SourceSystem, AccountType
from .config import MatchingRuleConfig


# ---------------------------------------------------------------------------
# Exact Matcher
# ---------------------------------------------------------------------------

@dataclass
class ExactMatchConfig:
    """Configuration for exact matching."""
    match_fields: list[str] = field(default_factory=lambda: ["reference", "amount", "date", "side"])
    require_same_currency: bool = True
    group_by_account: bool = True


class ExactMatcher:
    """
    Matches transactions on exact field values.
    """

    def __init__(self, config: Optional[ExactMatchConfig] = None):
        self.config = config or ExactMatchConfig()

    def match(
        self,
        transactions: list[Transaction],
        account_code: Optional[str] = None,
    ) -> list[MatchGroup]:
        """
        Find exact matches among transactions.

        Args:
            transactions: List of transactions to match
            account_code: Optional account code to filter by

        Returns:
            List of MatchGroup objects
        """
        # Filter by account if specified
        if account_code:
            transactions = [t for t in transactions if t.account_code == account_code]

        # Group by match key
        groups = defaultdict(list)

        for txn in transactions:
            if txn.is_matched:
                continue  # Skip already matched

            key = self._get_match_key(txn)
            groups[key].append(txn)

        # Build match groups
        match_groups = []

        for key, txns in groups.items():
            if len(txns) >= 2:
                # Check if they balance (debits = credits)
                net = sum(t.signed_amount for t in txns)
                if net == 0:
                    group = self._create_match_group(txns, MatchType.ONE_TO_ONE, 100.0)
                    match_groups.append(group)
                    # Mark as matched
                    for t in txns:
                        t.match_status = MatchStatus.EXACT_MATCH
                        t.match_group_id = group.id
                        t.matched_to = [other.id for other in txns if other.id != t.id]

        return match_groups

    def _get_match_key(self, txn: Transaction, include_side: bool = True) -> tuple:
        """Generate match key from transaction fields.

        For cross-system matching, side should NOT be included since GL debit
        typically matches bank credit (opposite sides).
        """
        key_parts = []

        if "reference" in self.config.match_fields:
            key_parts.append(txn.reference.strip().upper())
        if "amount" in self.config.match_fields:
            key_parts.append(str(txn.amount))
        if "date" in self.config.match_fields:
            key_parts.append(txn.transaction_date.isoformat())
        if "side" in self.config.match_fields and include_side:
            key_parts.append(txn.side.value)
        if self.config.require_same_currency:
            key_parts.append(txn.currency)

        return tuple(key_parts)

    def _create_match_group(
        self,
        transactions: list[Transaction],
        match_type: MatchType,
        confidence: float,
    ) -> MatchGroup:
        """Create a MatchGroup from matched transactions."""
        return MatchGroup(
            transactions=transactions,
            match_type=match_type,
            confidence=confidence,
        )

    def match_cross_system(
        self,
        gl_transactions: list[Transaction],
        other_transactions: list[Transaction],
        account_code: Optional[str] = None,
    ) -> list[MatchGroup]:
        """
        Match GL transactions against another source system (bank, sub-ledger).

        Args:
            gl_transactions: Transactions from GL
            other_transactions: Transactions from other system (bank, AP, AR)
            account_code: Optional account code to filter by

        Returns:
            List of MatchGroup objects
        """
        # Filter by account
        if account_code:
            gl_transactions = [t for t in gl_transactions if t.account_code == account_code]
            other_transactions = [t for t in other_transactions if t.account_code == account_code]

        # Build lookup for other transactions
        other_by_key = defaultdict(list)
        for txn in other_transactions:
            if txn.is_matched:
                continue
            # For cross-system matching, don't include side in key
            key = self._get_match_key(txn, include_side=False)
            other_by_key[key].append(txn)

        match_groups = []

        for gl_txn in gl_transactions:
            if gl_txn.is_matched:
                continue

            # For cross-system matching, don't include side in key
            # (GL debit = bank credit, opposite sides should match)
            key = self._get_match_key(gl_txn, include_side=False)
            candidates = other_by_key.get(key, [])

            if len(candidates) == 1:
                # Exact one-to-one match
                other_txn = candidates[0]
                group = MatchGroup(
                    transactions=[gl_txn, other_txn],
                    match_type=MatchType.ONE_TO_ONE,
                    confidence=100.0,
                )
                match_groups.append(group)

                # Mark both as matched
                gl_txn.match_status = MatchStatus.EXACT_MATCH
                gl_txn.match_group_id = group.id
                gl_txn.matched_to = [other_txn.id]

                other_txn.match_status = MatchStatus.EXACT_MATCH
                other_txn.match_group_id = group.id
                other_txn.matched_to = [gl_txn.id]

                # Remove from candidates to prevent re-matching
                other_by_key[key].remove(other_txn)

            elif len(candidates) > 1:
                # One-to-many - create group with all
                all_txns = [gl_txn] + candidates
                net = sum(t.signed_amount for t in all_txns)
                if net == 0:
                    group = MatchGroup(
                        transactions=all_txns,
                        match_type=MatchType.ONE_TO_MANY,
                        confidence=95.0,  # Slightly lower for one-to-many
                    )
                    match_groups.append(group)

                    for t in all_txns:
                        t.match_status = MatchStatus.EXACT_MATCH
                        t.match_group_id = group.id
                        t.matched_to = [o.id for o in all_txns if o.id != t.id]

                    # Clear candidates
                    other_by_key[key] = []

        return match_groups


# ---------------------------------------------------------------------------
# Fuzzy Matcher
# ---------------------------------------------------------------------------

@dataclass
class FuzzyMatchConfig:
    """Configuration for fuzzy matching."""
    amount_tolerance: Decimal = Decimal("0.01")
    date_tolerance_days: int = 1
    description_similarity_threshold: float = 0.7
    min_confidence_for_match: float = 80.0
    require_same_currency: bool = True
    allow_many_to_many: bool = False
    weight_amount: float = 0.4
    weight_date: float = 0.3
    weight_description: float = 0.3


class FuzzyMatcher:
    """
    Matches transactions with configurable tolerances.
    """

    def __init__(self, config: Optional[FuzzyMatchConfig] = None):
        self.config = config or FuzzyMatchConfig()

    def match(
        self,
        transactions: list[Transaction],
        account_code: Optional[str] = None,
    ) -> list[MatchGroup]:
        """
        Find fuzzy matches among transactions within the same list.

        Args:
            transactions: List of transactions to match
            account_code: Optional account code to filter by

        Returns:
            List of MatchGroup objects
        """
        if account_code:
            transactions = [t for t in transactions if t.account_code == account_code]

        # Only consider unmatched transactions
        unmatched = [t for t in transactions if not t.is_matched]

        match_groups = []
        used = set()

        for i, txn1 in enumerate(unmatched):
            if txn1.id in used:
                continue

            best_matches = []
            best_score = 0.0

            for txn2 in unmatched[i+1:]:
                if txn2.id in used:
                    continue

                score = self._calculate_match_score(txn1, txn2)
                if score >= self.config.min_confidence_for_match:
                    if score > best_score:
                        best_score = score
                        best_matches = [txn2]
                    elif score == best_score:
                        best_matches.append(txn2)

            if best_matches:
                # Take the first best match (deterministic)
                txn2 = best_matches[0]

                # Check if they balance
                net = txn1.signed_amount + txn2.signed_amount
                if abs(net) <= self.config.amount_tolerance:
                    group = MatchGroup(
                        transactions=[txn1, txn2],
                        match_type=MatchType.ONE_TO_ONE,
                        confidence=best_score,
                    )
                    match_groups.append(group)

                    txn1.match_status = MatchStatus.FUZZY_MATCH
                    txn1.match_group_id = group.id
                    txn1.match_confidence = best_score
                    txn1.matched_to = [txn2.id]

                    txn2.match_status = MatchStatus.FUZZY_MATCH
                    txn2.match_group_id = group.id
                    txn2.match_confidence = best_score
                    txn2.matched_to = [txn1.id]

                    used.add(txn1.id)
                    used.add(txn2.id)

        return match_groups

    def match_cross_system(
        self,
        gl_transactions: list[Transaction],
        other_transactions: list[Transaction],
        account_code: Optional[str] = None,
    ) -> list[MatchGroup]:
        """
        Match GL transactions against another source system using fuzzy logic.

        Args:
            gl_transactions: Transactions from GL
            other_transactions: Transactions from other system
            account_code: Optional account code to filter by

        Returns:
            List of MatchGroup objects
        """
        if account_code:
            gl_transactions = [t for t in gl_transactions if t.account_code == account_code]
            other_transactions = [t for t in other_transactions if t.account_code == account_code]

        # Only unmatched
        gl_unmatched = [t for t in gl_transactions if not t.is_matched]
        other_unmatched = [t for t in other_transactions if not t.is_matched]

        match_groups = []
        other_used = set()

        for gl_txn in gl_unmatched:
            best_match = None
            best_score = 0.0

            for other_txn in other_unmatched:
                if other_txn.id in other_used:
                    continue

                score = self._calculate_match_score(gl_txn, other_txn)
                if score >= self.config.min_confidence_for_match and score > best_score:
                    best_score = score
                    best_match = other_txn

            if best_match:
                # Check if they balance
                net = gl_txn.signed_amount + best_match.signed_amount
                if abs(net) <= self.config.amount_tolerance:
                    group = MatchGroup(
                        transactions=[gl_txn, best_match],
                        match_type=MatchType.ONE_TO_ONE,
                        confidence=best_score,
                    )
                    match_groups.append(group)

                    gl_txn.match_status = MatchStatus.FUZZY_MATCH
                    gl_txn.match_group_id = group.id
                    gl_txn.match_confidence = best_score
                    gl_txn.matched_to = [best_match.id]

                    best_match.match_status = MatchStatus.FUZZY_MATCH
                    best_match.match_group_id = group.id
                    best_match.match_confidence = best_score
                    best_match.matched_to = [gl_txn.id]

                    other_used.add(best_match.id)

        return match_groups

    def _calculate_match_score(self, txn1: Transaction, txn2: Transaction) -> float:
        """
        Calculate match confidence score (0-100) between two transactions.
        """
        scores = []

        # Amount score
        amount_diff = abs(txn1.amount - txn2.amount)
        if amount_diff <= self.config.amount_tolerance:
            amount_score = 100.0
        else:
            # Linear decay beyond tolerance
            amount_score = max(0.0, 100.0 - (float(amount_diff) / float(self.config.amount_tolerance) * 50))
        scores.append(("amount", amount_score, self.config.weight_amount))

        # Date score
        date_diff = abs((txn1.transaction_date - txn2.transaction_date).days)
        if date_diff <= self.config.date_tolerance_days:
            date_score = 100.0
        else:
            date_score = max(0.0, 100.0 - (date_diff - self.config.date_tolerance_days) * 10)
        scores.append(("date", date_score, self.config.weight_date))

        # Description similarity
        desc_score = self._description_similarity(txn1.description, txn2.description) * 100
        scores.append(("description", desc_score, self.config.weight_description))

        # Reference similarity (bonus)
        ref_score = self._reference_similarity(txn1.reference, txn2.reference) * 100
        scores.append(("reference", ref_score, 0.1))

        # Currency check
        if self.config.require_same_currency and txn1.currency != txn2.currency:
            return 0.0

        # Side check (should be opposite for cross-system matching)
        # For same-system matching, sides should be opposite
        # For cross-system, typically opposite (GL debit = bank credit)
        if txn1.side == txn2.side:
            # Same side - reduce score unless it's a reversal
            pass  # Allow but don't boost

        # Weighted average
        total_weight = sum(w for _, _, w in scores)
        weighted_score = sum(s * w for _, s, w in scores) / total_weight if total_weight > 0 else 0

        return weighted_score

    def _description_similarity(self, desc1: str, desc2: str) -> float:
        """Calculate description similarity using difflib."""
        if not desc1 or not desc2:
            return 0.0

        # Normalize
        d1 = desc1.lower().strip()
        d2 = desc2.lower().strip()

        if d1 == d2:
            return 1.0

        # Use SequenceMatcher
        matcher = difflib.SequenceMatcher(None, d1, d2)
        return matcher.ratio()

    def _reference_similarity(self, ref1: str, ref2: str) -> float:
        """Calculate reference similarity."""
        if not ref1 or not ref2:
            return 0.0

        r1 = ref1.upper().strip()
        r2 = ref2.upper().strip()

        if r1 == r2:
            return 1.0

        # Check if one contains the other
        if r1 in r2 or r2 in r1:
            return 0.8

        # Use sequence matcher
        matcher = difflib.SequenceMatcher(None, r1, r2)
        return matcher.ratio()


@dataclass
class ManyToManyMatchConfig:
    """Configuration for many-to-many matching."""
    amount_tolerance: Decimal = Decimal("0.01")
    date_tolerance_days: int = 3
    min_group_size: int = 2
    max_group_size: int = 10


class ManyToManyMatcher:
    """
    Matches groups of transactions that net to zero (many-to-many).
    Useful for: bank batches, payroll batches, bulk payments.
    """

    def __init__(self, config: Optional[ManyToManyMatchConfig] = None):
        self.config = config or ManyToManyMatchConfig()

    def match(
        self,
        transactions: list[Transaction],
        account_code: Optional[str] = None,
    ) -> list[MatchGroup]:
        """
        Find many-to-many matches (groups that net to zero).

        Args:
            transactions: List of transactions to match
            account_code: Optional account code to filter by

        Returns:
            List of MatchGroup objects
        """
        if account_code:
            transactions = [t for t in transactions if t.account_code == account_code]

        unmatched = [t for t in transactions if not t.is_matched]

        # Group by date range
        date_groups = defaultdict(list)
        for txn in unmatched:
            date_key = txn.transaction_date.isoformat()[:7]  # Year-month
            date_groups[date_key].append(txn)

        match_groups = []

        for date_key, txns in date_groups.items():
            if len(txns) < self.config.min_group_size:
                continue

            # Try to find subsets that net to zero
            groups = self._find_zero_sum_groups(txns)
            for group_txns in groups:
                if len(group_txns) >= self.config.min_group_size:
                    group = MatchGroup(
                        transactions=group_txns,
                        match_type=MatchType.MANY_TO_MANY,
                        confidence=90.0,
                    )
                    match_groups.append(group)

                    for t in group_txns:
                        t.match_status = MatchStatus.FUZZY_MATCH
                        t.match_group_id = group.id
                        t.match_confidence = 90.0
                        t.matched_to = [o.id for o in group_txns if o.id != t.id]

        return match_groups

    def _find_zero_sum_groups(self, transactions: list[Transaction]) -> list[list[Transaction]]:
        """Find subsets of transactions that sum to zero (within tolerance)."""
        groups = []
        used = set()

        # Sort by amount
        txns = sorted(transactions, key=lambda t: t.signed_amount)

        # Simple greedy approach: find pairs/triples that net to zero
        for i, txn1 in enumerate(txns):
            if txn1.id in used:
                continue

            for txn2 in txns[i+1:]:
                if txn2.id in used:
                    continue

                net = txn1.signed_amount + txn2.signed_amount
                if abs(net) <= self.config.amount_tolerance:
                    groups.append([txn1, txn2])
                    used.add(txn1.id)
                    used.add(txn2.id)
                    break

                # Try three-way
                for txn3 in txns[i+2:]:
                    if txn3.id in used:
                        continue
                    net = txn1.signed_amount + txn2.signed_amount + txn3.signed_amount
                    if abs(net) <= self.config.amount_tolerance:
                        groups.append([txn1, txn2, txn3])
                        used.add(txn1.id)
                        used.add(txn2.id)
                        used.add(txn3.id)
                        break

        return groups


# ---------------------------------------------------------------------------
# Match Scorer
# ---------------------------------------------------------------------------

@dataclass
class ScoringWeights:
    """Weights for different match criteria."""
    amount: float = 0.4
    date: float = 0.3
    description: float = 0.2
    reference: float = 0.1
    party: float = 0.0  # Vendor/customer name match


@dataclass
class MatchCandidate:
    """A potential match with its score."""
    gl_transaction: Transaction
    other_transaction: Transaction
    score: float = 0.0
    score_breakdown: dict[str, float] = field(default_factory=dict)
    is_exact: bool = False


class MatchScorer:
    """
    Scores potential matches between GL and other transactions.
    """

    def __init__(
        self,
        weights: Optional[ScoringWeights] = None,
        amount_tolerance: Decimal = Decimal("0.01"),
        date_tolerance_days: int = 1,
        description_threshold: float = 0.7,
    ):
        self.weights = weights or ScoringWeights()
        self.amount_tolerance = amount_tolerance
        self.date_tolerance_days = date_tolerance_days
        self.description_threshold = description_threshold

    def score_candidates(
        self,
        gl_transactions: list[Transaction],
        other_transactions: list[Transaction],
    ) -> list[MatchCandidate]:
        """
        Score all potential match pairs.

        Args:
            gl_transactions: GL transactions
            other_transactions: Other system transactions

        Returns:
            List of MatchCandidate objects sorted by score descending
        """
        candidates = []

        for gl_txn in gl_transactions:
            if gl_txn.is_matched:
                continue

            for other_txn in other_transactions:
                if other_txn.is_matched:
                    continue

                candidate = self._score_pair(gl_txn, other_txn)
                if candidate.score > 0:
                    candidates.append(candidate)

        # Sort by score descending
        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates

    def _score_pair(self, gl_txn: Transaction, other_txn: Transaction) -> MatchCandidate:
        """Score a single pair of transactions."""
        breakdown = {}

        # Amount score
        amount_diff = abs(gl_txn.amount - other_txn.amount)
        if amount_diff <= self.amount_tolerance:
            amount_score = 100.0
        else:
            # Exponential decay
            amount_score = max(0.0, 100.0 * (1 - float(amount_diff) / float(self.amount_tolerance * 10)))
        breakdown["amount"] = amount_score

        # Date score
        date_diff = abs((gl_txn.transaction_date - other_txn.transaction_date).days)
        if date_diff <= self.date_tolerance_days:
            date_score = 100.0
        else:
            date_score = max(0.0, 100.0 - date_diff * 10)
        breakdown["date"] = date_score

        # Description score
        desc_score = self._description_similarity(gl_txn.description, other_txn.description) * 100
        breakdown["description"] = desc_score

        # Reference score
        ref_score = self._reference_similarity(gl_txn.reference, other_txn.reference) * 100
        breakdown["reference"] = ref_score

        # Party score (for AP/AR)
        party_score = 0.0
        if gl_txn.party_name and other_txn.party_name:
            party_score = self._party_similarity(gl_txn.party_name, other_txn.party_name) * 100
        breakdown["party"] = party_score

        # Currency penalty
        if gl_txn.currency != other_txn.currency:
            currency_penalty = 0.5
        else:
            currency_penalty = 1.0

        # Side check - should be opposite for cross-system
        side_bonus = 1.0
        if gl_txn.side == other_txn.side:
            side_bonus = 0.8  # Reduce but don't eliminate (could be reversals)

        # Weighted score
        total_weight = (
            self.weights.amount +
            self.weights.date +
            self.weights.description +
            self.weights.reference +
            self.weights.party
        )

        weighted_score = (
            amount_score * self.weights.amount +
            date_score * self.weights.date +
            desc_score * self.weights.description +
            ref_score * self.weights.reference +
            party_score * self.weights.party
        ) / total_weight if total_weight > 0 else 0

        # Apply penalties/bonuses
        final_score = weighted_score * currency_penalty * side_bonus

        # Check for exact match
        is_exact = (
            amount_diff == 0 and
            date_diff == 0 and
            gl_txn.reference.strip().upper() == other_txn.reference.strip().upper() and
            gl_txn.currency == other_txn.currency
        )

        return MatchCandidate(
            gl_transaction=gl_txn,
            other_transaction=other_txn,
            score=final_score,
            score_breakdown=breakdown,
            is_exact=is_exact,
        )

    def _description_similarity(self, desc1: str, desc2: str) -> float:
        """Calculate description similarity."""
        if not desc1 or not desc2:
            return 0.0

        d1 = desc1.lower().strip()
        d2 = desc2.lower().strip()

        if d1 == d2:
            return 1.0

        # Check for containment
        if d1 in d2 or d2 in d1:
            return 0.9

        # Token-based similarity
        tokens1 = set(d1.split())
        tokens2 = set(d2.split())
        if tokens1 and tokens2:
            intersection = tokens1 & tokens2
            union = tokens1 | tokens2
            jaccard = len(intersection) / len(union)
            if jaccard > 0.5:
                return jaccard

        # Sequence matcher
        matcher = difflib.SequenceMatcher(None, d1, d2)
        return matcher.ratio()

    def _reference_similarity(self, ref1: str, ref2: str) -> float:
        """Calculate reference similarity."""
        if not ref1 or not ref2:
            return 0.0

        r1 = ref1.upper().strip()
        r2 = ref2.upper().strip()

        if r1 == r2:
            return 1.0

        if r1 in r2 or r2 in r1:
            return 0.8

        # Check for common patterns (e.g., invoice numbers)
        # Extract alphanumeric parts
        parts1 = re.findall(r'[A-Z0-9]+', r1)
        parts2 = re.findall(r'[A-Z0-9]+', r2)

        common = set(parts1) & set(parts2)
        if common:
            return 0.7

        matcher = difflib.SequenceMatcher(None, r1, r2)
        return matcher.ratio()

    def _party_similarity(self, party1: str, party2: str) -> float:
        """Calculate party name similarity."""
        if not party1 or not party2:
            return 0.0

        p1 = party1.lower().strip()
        p2 = party2.lower().strip()

        if p1 == p2:
            return 1.0

        # Token-based for names
        tokens1 = set(p1.split())
        tokens2 = set(p2.split())

        if tokens1 and tokens2:
            intersection = tokens1 & tokens2
            union = tokens1 | tokens2
            return len(intersection) / len(union)

        return 0.0


def select_best_matches(
    candidates: list[MatchCandidate],
    min_score: float = 80.0,
    max_per_gl: int = 1,
) -> list[MatchCandidate]:
    """
    Select best matches from candidates using greedy algorithm.

    Args:
        candidates: Scored match candidates
        min_score: Minimum score threshold
        max_per_gl: Maximum matches per GL transaction

    Returns:
        Selected matches
    """
    selected = []
    used_gl = set()
    used_other = set()
    gl_match_count = defaultdict(int)

    for candidate in candidates:
        if candidate.score < min_score:
            break

        gl_id = candidate.gl_transaction.id
        other_id = candidate.other_transaction.id

        if gl_id in used_gl or other_id in used_other:
            continue

        if gl_match_count[gl_id] >= max_per_gl:
            continue

        selected.append(candidate)
        used_gl.add(gl_id)
        used_other.add(other_id)
        gl_match_count[gl_id] += 1

    return selected


# ---------------------------------------------------------------------------
# Composite Matcher
# ---------------------------------------------------------------------------

@dataclass
class CompositeMatchConfig:
    """Configuration for composite matching."""
    # Strategy enablement
    use_exact_match: bool = True
    use_fuzzy_match: bool = True
    use_many_to_many: bool = True

    # Exact match config
    exact_match_fields: list[str] = field(default_factory=lambda: ["reference", "amount", "date", "side"])
    exact_require_same_currency: bool = True

    # Fuzzy match config
    fuzzy_amount_tolerance: Decimal = Decimal("0.01")
    fuzzy_date_tolerance_days: int = 1
    fuzzy_description_threshold: float = 0.7
    fuzzy_min_confidence: float = 80.0
    fuzzy_require_same_currency: bool = True

    # Many-to-many config
    m2m_amount_tolerance: Decimal = Decimal("0.01")
    m2m_date_tolerance_days: int = 3
    m2m_min_group_size: int = 2

    # Account-type specific overrides
    account_type_overrides: dict[AccountType, dict] = field(default_factory=dict)


class CompositeMatcher:
    """
    Orchestrates multiple matching strategies in priority order:
    1. Exact match (highest confidence)
    2. Fuzzy match (configurable confidence)
    3. Many-to-many match (batch netting)
    """

    def __init__(self, config: Optional[CompositeMatchConfig] = None):
        self.config = config or CompositeMatchConfig()
        self.exact_matcher: Optional[ExactMatcher] = None
        self.fuzzy_matcher: Optional[FuzzyMatcher] = None
        self.m2m_matcher: Optional[ManyToManyMatcher] = None
        self._initialize_matchers()

    def _initialize_matchers(self) -> None:
        """Initialize sub-matchers with config."""
        if self.config.use_exact_match:
            self.exact_matcher = ExactMatcher(ExactMatchConfig(
                match_fields=self.config.exact_match_fields,
                require_same_currency=self.config.exact_require_same_currency,
            ))

        if self.config.use_fuzzy_match:
            self.fuzzy_matcher = FuzzyMatcher(FuzzyMatchConfig(
                amount_tolerance=self.config.fuzzy_amount_tolerance,
                date_tolerance_days=self.config.fuzzy_date_tolerance_days,
                description_similarity_threshold=self.config.fuzzy_description_threshold,
                min_confidence_for_match=self.config.fuzzy_min_confidence,
                require_same_currency=self.config.fuzzy_require_same_currency,
            ))

        if self.config.use_many_to_many:
            self.m2m_matcher = ManyToManyMatcher(ManyToManyMatchConfig(
                amount_tolerance=self.config.m2m_amount_tolerance,
                date_tolerance_days=self.config.m2m_date_tolerance_days,
                min_group_size=self.config.m2m_min_group_size,
            ))

    @classmethod
    def from_matching_rule(cls, rule: MatchingRuleConfig) -> "CompositeMatcher":
        """Create CompositeMatcher from MatchingRuleConfig."""
        config = CompositeMatchConfig(
            use_exact_match=True,
            use_fuzzy_match=True,
            use_many_to_many=rule.allow_many_to_many,
            exact_match_fields=rule.exact_match_fields,
            exact_require_same_currency=rule.require_same_currency,
            fuzzy_amount_tolerance=Decimal(str(rule.fuzzy_amount_tolerance)),
            fuzzy_date_tolerance_days=rule.fuzzy_date_tolerance_days,
            fuzzy_description_threshold=rule.description_similarity_threshold,
            fuzzy_min_confidence=rule.min_confidence_for_auto_match,
            fuzzy_require_same_currency=rule.require_same_currency,
        )
        return cls(config)

    def match_all(
        self,
        gl_transactions: list[Transaction],
        other_transactions: list[Transaction],
        account_code: Optional[str] = None,
    ) -> list[MatchGroup]:
        """
        Run all matching strategies in sequence.

        Args:
            gl_transactions: GL transactions to match
            other_transactions: Other system transactions (bank, AP, AR, etc.)
            account_code: Optional account code filter

        Returns:
            List of all MatchGroup objects found
        """
        all_groups = []

        # Strategy 1: Exact match
        if self.exact_matcher:
            exact_groups = self.exact_matcher.match_cross_system(
                gl_transactions, other_transactions, account_code
            )
            all_groups.extend(exact_groups)

        # Strategy 2: Fuzzy match
        if self.fuzzy_matcher:
            fuzzy_groups = self.fuzzy_matcher.match_cross_system(
                gl_transactions, other_transactions, account_code
            )
            all_groups.extend(fuzzy_groups)

        # Strategy 3: Many-to-many (within each system)
        if self.m2m_matcher:
            # Check GL for many-to-many
            gl_groups = self.m2m_matcher.match(gl_transactions, account_code)
            all_groups.extend(gl_groups)

            # Check other for many-to-many
            other_groups = self.m2m_matcher.match(other_transactions, account_code)
            all_groups.extend(other_groups)

        return all_groups

    def match_within(
        self,
        transactions: list[Transaction],
        account_code: Optional[str] = None,
    ) -> list[MatchGroup]:
        """
        Run matching within a single transaction list (e.g., GL self-matching).

        Args:
            transactions: Transactions to match
            account_code: Optional account code filter

        Returns:
            List of MatchGroup objects
        """
        all_groups = []

        if self.exact_matcher:
            exact_groups = self.exact_matcher.match(transactions, account_code)
            all_groups.extend(exact_groups)

        if self.fuzzy_matcher:
            fuzzy_groups = self.fuzzy_matcher.match(transactions, account_code)
            all_groups.extend(fuzzy_groups)

        if self.m2m_matcher:
            m2m_groups = self.m2m_matcher.match(transactions, account_code)
            all_groups.extend(m2m_groups)

        return all_groups

    def get_unmatched(
        self,
        gl_transactions: list[Transaction],
        other_transactions: list[Transaction],
    ) -> tuple[list[Transaction], list[Transaction]]:
        """Get unmatched transactions from both sets."""
        gl_unmatched = [t for t in gl_transactions if not t.is_matched]
        other_unmatched = [t for t in other_transactions if not t.is_matched]
        return gl_unmatched, other_unmatched


@dataclass
class MatchResult:
    """Complete result of a matching operation."""
    match_groups: list[MatchGroup] = field(default_factory=list)
    gl_unmatched: list[Transaction] = field(default_factory=list)
    other_unmatched: list[Transaction] = field(default_factory=list)
    total_gl: int = 0
    total_other: int = 0
    matched_gl: int = 0
    matched_other: int = 0

    @property
    def gl_match_rate(self) -> float:
        if self.total_gl == 0:
            return 1.0
        return self.matched_gl / self.total_gl

    @property
    def other_match_rate(self) -> float:
        if self.total_other == 0:
            return 1.0
        return self.matched_other / self.total_other

    @property
    def overall_match_rate(self) -> float:
        total = self.total_gl + self.total_other
        if total == 0:
            return 1.0
        return (self.matched_gl + self.matched_other) / total


def run_matching_pipeline(
    gl_transactions: list[Transaction],
    other_transactions: list[Transaction],
    rule: MatchingRuleConfig,
    account_code: Optional[str] = None,
) -> MatchResult:
    """
    Run the complete matching pipeline for a single account.

    Args:
        gl_transactions: GL transactions
        other_transactions: Other system transactions
        rule: Matching rule configuration
        account_code: Account code being reconciled

    Returns:
        MatchResult with all match groups and unmatched transactions
    """
    matcher = CompositeMatcher.from_matching_rule(rule)
    groups = matcher.match_all(gl_transactions, other_transactions, account_code)

    gl_unmatched, other_unmatched = matcher.get_unmatched(gl_transactions, other_transactions)

    matched_gl_ids = set()
    matched_other_ids = set()
    for group in groups:
        for txn in group.transactions:
            if txn.source_system == SourceSystem.NETSUITE_GL:
                matched_gl_ids.add(txn.id)
            else:
                matched_other_ids.add(txn.id)

    return MatchResult(
        match_groups=groups,
        gl_unmatched=gl_unmatched,
        other_unmatched=other_unmatched,
        total_gl=len(gl_transactions),
        total_other=len(other_transactions),
        matched_gl=len(matched_gl_ids),
        matched_other=len(matched_other_ids),
    )


__all__ = [
    # Exact Matcher
    "ExactMatcher",
    "ExactMatchConfig",
    # Fuzzy Matcher
    "FuzzyMatcher",
    "FuzzyMatchConfig",
    "ManyToManyMatcher",
    "ManyToManyMatchConfig",
    # Match Scorer
    "MatchScorer",
    "ScoringWeights",
    "MatchCandidate",
    "select_best_matches",
    # Composite Matcher
    "CompositeMatcher",
    "CompositeMatchConfig",
    "MatchResult",
    "run_matching_pipeline",
]