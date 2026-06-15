"""
BSR Agent - Balance Sheet Reconciliation Agent
Built by Brian Thuo

End-to-end balance sheet reconciliation pipeline:
- Ingests redacted GL exports, bank statements, sub-ledgers
- Auto-matches transactions using configurable rules
- Performs variance analysis and aging of unreconciled items
- Generates standardized reconciliation workpapers with tickmarks
"""

__version__ = "1.0.0"