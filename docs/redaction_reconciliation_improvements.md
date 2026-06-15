# Proposed Improvements for Redaction and Reconciliation

## Overview
This document outlines suggested enhancements to the redaction and reconciliation pipelines in the BSR Agent project to improve PII security, matching accuracy, and configuration flexibility.

---

## 1. Redaction Enhancements

### Current State
The redaction process uses a three-stage pipeline: structured column replacement, regex-based typed PII patterns, and name-based mapping via Excel.

### Recommended Improvements
- **Dynamic Stop Words**: Move the `STOP_WORDS` list from `bsr_agent/redact.py` to `configs/redaction_config.yaml`. This allows regional or project-specific terminology to be handled without modifying code.
- **Improved Name Detection**: 
    - Update `NAME_SHAPED_PATTERN` to handle varied casing (e.g., supporting Title Case and All Caps more robustly).
    - Refine the candidate detection logic to reduce false positives based on financial terminology.
- **ID Collision Prevention**: Standardize the ID generation mechanism to ensure that `COL-`, `PRSN-`, and `STF-` prefixes never overlap, even in very large datasets.

---

## 2. Reconciliation & Matching Enhancements

### Current State
Matching utilizes a `CompositeMatcher` with exact, fuzzy, and many-to-many (greedy 3-way) strategies. Variance analysis handles balance comparison and aging.

### Recommended Improvements
- **Advanced Netting Logic**: 
    - Replace the current greedy search for pairs and triples in `bsr_agent/matching.py` with a more robust subset-sum algorithm or recursive search. This will enable the detection of larger zero-sum groups (4+ transactions), which are common in complex payroll or bulk payment scenarios.
- **Non-Linear Match Scoring**:
    - Transition the fuzzy match scoring from linear decay to a sigmoid or exponential decay for amount and date variances. This ensures that near-perfect matches have significantly higher confidence scores while penalizing larger discrepancies more steeply.
- **Configuration-Driven Aging**:
    - Move hardcoded thresholds, such as `critical_threshold_days` (currently 180), into a configuration file or the `Account` model to allow for different risk profiles across different accounts.
- **Standardized Side Handling**:
    - Refactor "side" (Debit/Credit) handling into a preprocessing transformation layer to ensure consistency across different data sources before the matching process begins.

---

## Summary Table of Impact

| Feature | Improvement | Expected Impact |
| :--- | :--- | :--- |
| **Redaction** | Dynamic Stop Words | $\uparrow$ Flexibility, $\downarrow$ False Positives |
| **Redaction** | Better Name Patterns | $\uparrow$ PII Coverage |
| **Matching** | Subset-Sum Netting | $\uparrow$ Match Rate for Complex Batches |
| **Matching** | Non-Linear Scoring | $\uparrow$ Precision of Fuzzy Matches |
| **Reconciliation** | Configurable Aging | $\uparrow$ Customizability per Risk Tier |
