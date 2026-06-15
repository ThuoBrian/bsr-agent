#!/usr/bin/env python3
"""
BSR Agent CLI - Balance Sheet Reconciliation Pipeline

Commands:
  reconcile    Run full reconciliation pipeline
  init         Initialize new CO configuration
  validate-config  Validate configuration files
  redact       Redact PII names from GL exports
  wizard       Interactive step-by-step wizard
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from datetime import date
from decimal import Decimal

from .models import (
    ReconciliationPeriod, Account, Transaction, MatchStatus,
    SourceSystem, AccountType, RiskTier, ReconciliationFrequency,
    ReconciliationException, ExceptionType,
)
from .config import (
    load_accounts_config, load_matching_rules, load_aging_policy,
    load_coa_mappings, create_default_configs, MatchingRuleConfig,
)
from .ingestion import (
    load_gl_export, load_bank_statements, load_multiple_subledgers,
    COAMapper, validate_transactions,
)
from .matching import (
    CompositeMatcher, run_matching_pipeline, MatchingRuleConfig as MRConfig,
)
from .variance import BalanceComparator, VarianceCalculator, AgingCalculator
from .workpapers import (
    WorkpaperBuilder, TickmarkApplier,
    create_standard_workbook, write_title_block, autosize_columns,
    style_header_row, style_data_cell, style_critical_cell,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="BSR Agent - Balance Sheet Reconciliation Pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Full reconciliation pipeline
  bsr reconcile \\
    --gl-file kenya_gl_jan2026_redacted.xlsx \\
    --config-dir configs/kenya \\
    --period 2026-01 \\
    --output-dir ./recon_output

  # Initialize new CO configuration
  bsr init --co-code NG --output-dir configs/ng

  # Validate configuration
  bsr validate-config --config-dir configs/kenya

  # Redact PII from GL export (names and vendors auto-detected)
  bsr redact --gl-file raw_gl.xlsx --output-dir ./redacted/

  # Redact, reusing last month's generated mapping for consistent IDs
  bsr redact --gl-file raw_gl.xlsx --mapping last_month_generated_mapping.xlsx --output-dir ./redacted/

  # Interactive wizard (step-by-step guided workflow)
  bsr wizard
        """
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # reconcile
    recon_parser = subparsers.add_parser("reconcile", help="Run full reconciliation pipeline")
    recon_parser.add_argument("--gl-file", required=True, type=Path, help="Path to redacted GL export (.xlsx)")
    recon_parser.add_argument("--bank-statements", nargs="+", type=Path, help="Bank statement files")
    recon_parser.add_argument("--subledgers", nargs="+", help="Sub-ledger files (format: type=path)")
    recon_parser.add_argument("--config-dir", required=True, type=Path, help="Configuration directory")
    recon_parser.add_argument("--period", required=True, help="Reconciliation period (YYYY-MM)")
    recon_parser.add_argument("--output-dir", required=True, type=Path, help="Output directory")
    recon_parser.add_argument("--co-code", default="KE", help="Country Office code")
    recon_parser.add_argument("--dry-run", action="store_true", help="Validate input and print summary without writing files")
    recon_parser.add_argument("--interactive", "-i", action="store_true", help="Launch interactive wizard instead of direct CLI")

    # init
    init_parser = subparsers.add_parser("init", help="Initialize new CO configuration")
    init_parser.add_argument("--co-code", required=True, help="Country Office code (e.g., NG, UG, TZ)")
    init_parser.add_argument("--output-dir", required=True, type=Path)

    # validate-config
    validate_parser = subparsers.add_parser("validate-config", help="Validate configuration files")
    validate_parser.add_argument("--config-dir", required=True, type=Path)

    # redact
    redact_parser = subparsers.add_parser("redact", help="Redact PII names from GL exports")
    redact_parser.add_argument("--gl-file", required=True, type=Path, help="Path to raw GL export (.xlsx)")
    redact_parser.add_argument("--mapping", required=False, type=Path, default=None,
                               help="Prior Name-ID mapping (.xlsx) to merge so IDs stay consistent across runs. "
                                    "Names and vendors are always auto-detected (NER).")
    redact_parser.add_argument("--confidence", type=float, default=0.35,
                               help="Minimum NER confidence 0-1 (default: 0.35; higher values miss more vendors)")
    redact_parser.add_argument("--output-dir", required=True, type=Path, help="Output directory for redacted file")
    redact_parser.add_argument("--threshold", type=float, default=5.0, help="Max unresolved candidate percentage (default: 5)")
    redact_parser.add_argument("--no-fail", action="store_true", help="Write output even if threshold exceeded")
    redact_parser.add_argument("--redact-config", type=Path, default=None, metavar="PATH",
                               help="YAML redaction config for PII patterns and structured columns (default: configs/redaction_config.yaml)")

    # wizard
    wizard_parser = subparsers.add_parser("wizard", help="Interactive step-by-step wizard")

    return parser.parse_args()


def parse_period(period_str: str) -> tuple[date, date]:
    """Parse YYYY-MM period string to start/end dates."""
    year, month = map(int, period_str.split("-"))
    from calendar import monthrange
    last_day = monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def parse_subledgers(subledger_args: list[str]) -> dict[str, list[Path]]:
    """Parse subledger arguments (type=path)."""
    result = {}
    for arg in subledger_args or []:
        if "=" not in arg:
            print(f"WARNING: Invalid subledger format: {arg} (expected type=path)")
            continue
        ledger_type, path_str = arg.split("=", 1)
        path = Path(path_str)
        if ledger_type not in result:
            result[ledger_type] = []
        result[ledger_type].append(path)
    return result


def run_reconcile(args: argparse.Namespace) -> int:
    """Run full reconciliation pipeline."""
    # If --interactive flag, launch the wizard
    if getattr(args, 'interactive', False):
        from .wizard import wizard_reconcile
        return wizard_reconcile()

    print(f"Starting BSR Agent reconciliation for period {args.period}")

    # Parse period
    period_start, period_end = parse_period(args.period)

    # Load configurations
    print("Loading configurations...")
    accounts = load_accounts_config(args.config_dir / "accounts.yaml")
    matching_rules = load_matching_rules(args.config_dir / "accounts.yaml")
    aging_policy = load_aging_policy(args.config_dir / "accounts.yaml")
    coa_mappings = load_coa_mappings(args.config_dir / "accounts.yaml")

    # Create COA mapper
    coa_mapper = COAMapper(args.config_dir / "accounts.yaml")

    # Create period object
    period = ReconciliationPeriod(
        co_code=args.co_code,
        period_start=period_start,
        period_end=period_end,
        name=args.period,
        accounts_config_version="1.0",
        matching_rules_version="1.0",
        coa_mapping_version="1.0",
    )

    # Load data
    print("Loading GL export...")
    gl_transactions = load_gl_export(
        args.gl_file,
        coa_mapping_path=args.config_dir / "accounts.yaml",
        period_end=period_end,
    )
    print(f"  Loaded {len(gl_transactions)} GL transactions")

    print("Loading bank statements...")
    bank_transactions = load_bank_statements(
        args.bank_statements or [],
        coa_mapping_path=args.config_dir / "accounts.yaml",
        period_end=period_end,
    )
    print(f"  Loaded {len(bank_transactions)} bank transactions")

    print("Loading sub-ledgers...")
    subledger_map = parse_subledgers(args.subledgers or [])
    subledger_transactions = load_multiple_subledgers(
        subledger_map,
        coa_mapping_path=args.config_dir / "accounts.yaml",
        period_end=period_end,
    )
    total_sl = sum(len(txns) for txns in subledger_transactions.values())
    print(f"  Loaded {total_sl} sub-ledger transactions")

    # Validate
    print("Validating data...")
    all_transactions = gl_transactions + bank_transactions
    for txns in subledger_transactions.values():
        all_transactions.extend(txns)

    validation_report = validate_transactions(all_transactions, period, accounts)
    print(f"  Validation: {validation_report.error_count} errors, {validation_report.warning_count} warnings")
    if validation_report.error_count > 0:
        for issue in validation_report.issues:
            if issue.severity == "error":
                print(f"    ERROR: {issue.message}")
        return 1

    # Dry run: print summary and stop
    if args.dry_run:
        print("\n--- DRY RUN SUMMARY ---")
        print(f"  Period: {args.period}")
        print(f"  CO: {args.co_code}")
        print(f"  GL transactions: {len(gl_transactions)}")
        print(f"  Bank transactions: {len(bank_transactions)}")
        print(f"  Sub-ledger transactions: {total_sl}")
        print(f"  Accounts to reconcile: {len([a for a in accounts if a.is_reconciling])}")
        print(f"  Validation: {validation_report.error_count} errors, {validation_report.warning_count} warnings")
        print("--- END DRY RUN ---")
        return 0

    # Run matching per account
    print("Running transaction matching...")
    all_comparisons = []
    all_match_groups = []

    comparator = BalanceComparator()
    variance_calc = VarianceCalculator()
    aging_calc = AgingCalculator(aging_policy)

    for account in accounts:
        if not account.is_reconciling:
            continue

        print(f"  Reconciling {account.code} - {account.name}...")

        rule = matching_rules.get(account.matching_rule_set)
        if not rule:
            print(f"    WARNING: No matching rule for {account.matching_rule_set}, using default")
            rule = matching_rules.get("default")

        other_txns = []
        other_txns.extend([t for t in bank_transactions if t.account_code == account.code])
        for sl_txns in subledger_transactions.values():
            other_txns.extend([t for t in sl_txns if t.account_code == account.code])

        gl_txns = [t for t in gl_transactions if t.account_code == account.code]

        rule_config = MRConfig(
            name=rule.name,
            account_types=[account.account_type],
            exact_match_fields=rule.exact_match_fields,
            fuzzy_amount_tolerance=rule.fuzzy_amount_tolerance,
            fuzzy_date_tolerance_days=rule.fuzzy_date_tolerance_days,
            description_similarity_threshold=rule.description_similarity_threshold,
            min_confidence_for_auto_match=rule.min_confidence_for_auto_match,
            allow_many_to_many=rule.allow_many_to_many,
            require_same_currency=rule.require_same_currency,
        )

        match_result = run_matching_pipeline(
            gl_txns, other_txns, rule_config, account.code
        )

        comparison = comparator.compare_balances(
            gl_txns, other_txns, [], account, period_end.isoformat()
        )

        all_comparisons.append(comparison)
        all_match_groups.extend(match_result.match_groups)

    # Calculate variances
    print("Calculating variances...")
    variances = variance_calc.calculate_variances(all_comparisons, accounts)

    # Calculate aging
    print("Calculating aging...")
    aging_results = []
    for account in accounts:
        if not account.is_reconciling:
            continue

        unmatched = [txn for txn in all_transactions if txn.account_code == account.code and not txn.is_matched]
        if unmatched:
            aging = aging_calc.calculate_aging(unmatched, period_end, account)
            aging_results.append(aging)

    # Build workpapers
    print("Generating workpapers...")
    builder = WorkpaperBuilder()

    # Collect all exceptions from variance results
    all_exceptions = []
    for v in variances:
        all_exceptions.extend(v.exceptions)
    for aging in aging_results:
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

    workpaper_data = builder.build_workpaper_data(
        period, accounts, [], all_comparisons, variances,
        aging_results, all_transactions, all_match_groups
    )
    # Patch in exceptions since build_workpaper_data doesn't have an exceptions param
    workpaper_data.all_exceptions = all_exceptions

    # Write output
    args.output_dir.mkdir(parents=True, exist_ok=True)
    output_base = args.output_dir / f"{args.co_code}_{args.period}"
    output_base.mkdir(exist_ok=True)

    _generate_lead_schedule(workpaper_data, output_base / "lead_schedule.xlsx")
    _generate_detail_sheets(workpaper_data, output_base)
    _generate_tickmark_legend(workpaper_data, output_base / "tickmark_legend.xlsx")
    _generate_signoff_sheet(workpaper_data, output_base / "signoff_sheet.xlsx")
    _generate_exceptions_summary(workpaper_data, output_base / "exceptions_summary.xlsx")

    print(f"\nReconciliation complete! Output in: {output_base}")
    print(f"  Accounts reconciled: {len([a for a in accounts if a.is_reconciling])}")
    print(f"  Total transactions: {len(all_transactions)}")
    print(f"  Total match groups: {len(all_match_groups)}")
    print(f"  Material variances: {sum(1 for v in variances if v.is_material)}")

    return 0


def _generate_lead_schedule(data, output_path: Path) -> None:
    """Generate lead schedule workpaper."""
    wb = create_standard_workbook()
    ws = wb.active
    ws.title = "Lead Schedule"

    next_row = write_title_block(ws, "Balance Sheet Reconciliation - Lead Schedule",
                                  f"Period: {data.period.name} | CO: {data.period.co_code}",
                                  data.period.name, data.period.co_code, start_row=1)

    headers = [
        "Account Code", "Account Name", "Type", "Currency", "Risk Tier",
        "GL Balance", "Sub-ledger Balance", "Bank Balance",
        "GL vs SL Variance", "GL vs Bank Variance", "Material?",
        "Variance %", "Match Rate", "Total Txns", "Matched Txns",
        "Unreconciled Amt", "Oldest (days)", "Exceptions", "Status"
    ]

    for col_idx, header in enumerate(headers, 1):
        ws.cell(row=next_row, column=col_idx, value=header)
    style_header_row(ws, next_row, len(headers))
    next_row += 1

    summaries = builder.get_account_summary(data) if hasattr(data, 'builder') else []
    # TODO: Fill in summary data rows

    wb.save(output_path)


def _generate_detail_sheets(data, output_dir: Path) -> None:
    """Generate detail sheets for each account."""
    pass  # TODO: Implement


def _generate_tickmark_legend(data, output_path: Path) -> None:
    """Generate tickmark legend sheet."""
    wb = create_standard_workbook()
    ws = wb.active
    ws.title = "Tickmark Legend"

    write_title_block(ws, "Tickmark Legend", "", data.period.name, data.period.co_code, start_row=1)

    headers = ["Symbol", "Description"]
    for col_idx, header in enumerate(headers, 1):
        ws.cell(row=5, column=col_idx, value=header)
    style_header_row(ws, 5, len(headers))

    applier = TickmarkApplier()
    for group in data.all_match_groups:
        applier.apply_to_match_groups([group])
    for txn in data.all_transactions:
        if not txn.is_matched:
            applier.apply_to_unmatched([txn])
    for exc in data.all_exceptions:
        applier.apply_to_exceptions([exc])

    legend = applier.get_tickmark_legend()
    for row_idx, item in enumerate(legend, 6):
        ws.cell(row=row_idx, column=1, value=item["symbol"])
        ws.cell(row=row_idx, column=2, value=item["description"])
        style_data_cell(ws, row_idx, 1, row_idx % 2 == 0)
        style_data_cell(ws, row_idx, 2, row_idx % 2 == 0)

    autosize_columns(ws)
    wb.save(output_path)


def _generate_signoff_sheet(data, output_path: Path) -> None:
    """Generate sign-off sheet."""
    wb = create_standard_workbook()
    ws = wb.active
    ws.title = "Sign-off"

    write_title_block(ws, "Reconciliation Sign-off", "", data.period.name, data.period.co_code, start_row=1)

    ws.cell(row=6, column=1, value="Role")
    ws.cell(row=6, column=2, value="Name")
    ws.cell(row=6, column=3, value="Signature")
    ws.cell(row=6, column=4, value="Date")
    style_header_row(ws, 6, 4)

    roles = [("Preparer", ""), ("Reviewer", ""), ("Approver", "")]
    for row_idx, (role, name) in enumerate(roles, 7):
        ws.cell(row=row_idx, column=1, value=role)
        ws.cell(row=row_idx, column=2, value=name)
        ws.cell(row=row_idx, column=3, value="")
        ws.cell(row=row_idx, column=4, value="")
        for col in range(1, 5):
            style_data_cell(ws, row_idx, col, row_idx % 2 == 0)

    autosize_columns(ws)
    wb.save(output_path)


def _generate_exceptions_summary(data, output_path: Path) -> None:
    """Generate exceptions summary."""
    wb = create_standard_workbook()
    ws = wb.active
    ws.title = "Exceptions"

    write_title_block(ws, "Reconciliation Exceptions Summary", "", data.period.name, data.period.co_code, start_row=1)

    headers = ["Account", "Type", "Description", "Amount", "Currency", "Days Outstanding", "Aging Bucket", "Priority", "Status"]
    for col_idx, header in enumerate(headers, 1):
        ws.cell(row=5, column=col_idx, value=header)
    style_header_row(ws, 5, len(headers))

    for row_idx, exc in enumerate(data.all_exceptions, 6):
        ws.cell(row=row_idx, column=1, value=exc.account_code)
        ws.cell(row=row_idx, column=2, value=exc.exception_type.value)
        ws.cell(row=row_idx, column=3, value=exc.description[:200])
        ws.cell(row=row_idx, column=4, value=float(exc.amount))
        ws.cell(row=row_idx, column=5, value=exc.currency)
        ws.cell(row=row_idx, column=6, value=exc.days_outstanding)
        ws.cell(row=row_idx, column=7, value=exc.aging_bucket)
        ws.cell(row=row_idx, column=8, value=exc.priority)
        ws.cell(row=row_idx, column=9, value="Open" if not exc.is_explained else "Explained")

        for col in range(1, 10):
            if exc.priority == "critical":
                style_critical_cell(ws, row_idx, col)
            else:
                style_data_cell(ws, row_idx, col, row_idx % 2 == 0)

    autosize_columns(ws)
    wb.save(output_path)


def run_init(args: argparse.Namespace) -> int:
    """Initialize new CO configuration."""
    print(f"Creating default configuration for {args.co_code}...")
    create_default_configs(args.output_dir, args.co_code)
    print(f"Done! Configuration created in {args.output_dir}")
    return 0


def run_validate_config(args: argparse.Namespace) -> int:
    """Validate configuration files."""
    print(f"Validating configuration in {args.config_dir}...")
    try:
        accounts = load_accounts_config(args.config_dir / "accounts.yaml")
        matching_rules = load_matching_rules(args.config_dir / "accounts.yaml")
        aging_policy = load_aging_policy(args.config_dir / "accounts.yaml")
        coa_mappings = load_coa_mappings(args.config_dir / "accounts.yaml")

        print(f"  Accounts: {len(accounts)} loaded")
        print(f"  Matching rules: {len(matching_rules)} loaded")
        print(f"  Aging policy: {aging_policy.name}")
        print(f"  COA mappings: {len(coa_mappings)} source systems")
        print("  Configuration VALID")
        return 0
    except Exception as e:
        print(f"  Configuration INVALID: {e}")
        return 1


def run_wizard(args: argparse.Namespace) -> int:
    """Launch the interactive wizard."""
    from .wizard import interactive
    return interactive()


def run_redact(args: argparse.Namespace) -> int:
    """Redact PII names from GL exports."""
    try:
        # Import the standalone redactor
        from .redact import redact_gl_export
        return redact_gl_export(args)
    except ImportError:
        # Fall back to running the standalone script
        print("GL Name Redactor module not available as sub-command.")
        print("Use: python gl_name_redactor.py --gl-file ... --mapping ... --output-dir ...")
        return 1


def main() -> int:
    args = parse_args()

    if not args.command:
        print("Error: No command specified. Use --help for usage.")
        return 1

    commands = {
        "reconcile": run_reconcile,
        "init": run_init,
        "validate-config": run_validate_config,
        "redact": run_redact,
        "wizard": run_wizard,
    }

    handler = commands.get(args.command)
    if not handler:
        print(f"Error: Unknown command '{args.command}'")
        return 1

    return handler(args)


if __name__ == "__main__":
    sys.exit(main())