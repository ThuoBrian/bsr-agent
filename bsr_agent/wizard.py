"""
Interactive CLI Wizard for BSR Agent.

Step-by-step guided workflows for reconciliation, redaction,
configuration, and results viewing. Powered by InquirerPy and Rich.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional

from InquirerPy import inquirer
from InquirerPy.base import Choice
from InquirerPy.separator import Separator
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, MofNCompleteColumn, TimeElapsedColumn

from .models import (
    Account, AccountType, ReconciliationPeriod, ReconciliationException,
    SourceSystem, TransactionSide, MatchStatus, RiskTier, ReconciliationFrequency,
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
    CompositeMatcher, run_matching_pipeline,
    MatchingRuleConfig as MRConfig,
)
from .variance import BalanceComparator, VarianceCalculator, AgingCalculator
from .workpapers import WorkpaperBuilder, TickmarkApplier
from .workpapers import (
    create_standard_workbook, write_title_block, autosize_columns,
    style_header_row, style_data_cell, style_critical_cell,
)

console = Console()

# Anchor file discovery to the app folder so it works regardless of the
# working directory run.bat happens to launch from.
APP_ROOT = Path(__file__).resolve().parent.parent
INPUTS_DIR = APP_ROOT / "inputs"
MAPPINGS_DIR = APP_ROOT / "configs" / "mappings"

SL_TYPE_LABELS = {
    "ap": "Accounts Payable",
    "ar": "Accounts Receivable",
    "fixed_asset": "Fixed Assets",
    "inventory": "Inventory",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ACCOUNT_TYPE_LABELS = {
    AccountType.CASH: "Cash / Bank",
    AccountType.BANK: "Bank",
    AccountType.ACCOUNTS_RECEIVABLE: "Accounts Receivable",
    AccountType.ACCOUNTS_PAYABLE: "Accounts Payable",
    AccountType.PREPAID_EXPENSES: "Prepaid Expenses",
    AccountType.ACCRUED_EXPENSES: "Accrued Expenses",
    AccountType.FIXED_ASSETS: "Fixed Assets",
    AccountType.INVENTORY: "Inventory",
    AccountType.INTERCOMPANY_RECEIVABLE: "Intercompany Receivable",
    AccountType.INTERCOMPANY_PAYABLE: "Intercompany Payable",
    AccountType.OTHER_CURRENT_ASSET: "Other Current Asset",
    AccountType.OTHER_CURRENT_LIABILITY: "Other Current Liability",
    AccountType.LONG_TERM_DEBT: "Long Term Debt",
    AccountType.EQUITY: "Equity",
    AccountType.DEFERRED_REVENUE: "Deferred Revenue",
}

RISK_TIER_LABELS = {
    RiskTier.HIGH: "High (Cash/Bank — daily reconciliation)",
    RiskTier.MEDIUM: "Medium (AR/AP — monthly)",
    RiskTier.LOW: "Low (Fixed Assets — quarterly/annual)",
}

FREQUENCY_LABELS = {
    ReconciliationFrequency.DAILY: "Daily",
    ReconciliationFrequency.WEEKLY: "Weekly",
    ReconciliationFrequency.MONTHLY: "Monthly",
    ReconciliationFrequency.QUARTERLY: "Quarterly",
    ReconciliationFrequency.ANNUAL: "Annual",
}


def _detect_period(filename: str) -> Optional[str]:
    """Try to extract a YYYY-MM period from a filename."""
    patterns = [
        r"(\d{4})[-_](\d{2})",          # 2026-01 or 2026_01
        r"(\d{4})(\d{2})",               # 202601
        r"([A-Za-z]{3})[-_](\d{4})",     # jan-2026
    ]
    name = Path(filename).stem
    for pat in patterns:
        m = re.search(pat, name)
        if m:
            groups = m.groups()
            if len(groups) == 2:
                a, b = groups
                # Try YYYY-MM
                if len(a) == 4 and a.isdigit() and len(b) == 2 and b.isdigit():
                    month = int(b)
                    if 1 <= month <= 12:
                        return f"{a}-{b}"
                # Try MM-YYYY
                if len(b) == 4 and b.isdigit() and len(a) == 2 and a.isdigit():
                    month = int(a)
                    if 1 <= month <= 12:
                        return f"{b}-{a}"
    return None


def _detect_config_dirs() -> list[Path]:
    """Find existing config directories."""
    configs_path = Path("configs")
    if configs_path.exists():
        return sorted([d for d in configs_path.iterdir() if d.is_dir() and (d / "accounts.yaml").exists()])
    return []


def _find_files(pattern: str, directory: str = ".") -> list[str]:
    """Find files matching a glob pattern.

    Relative directories are resolved against the app folder (APP_ROOT) and
    absolute paths are returned, so the picked file opens correctly no matter
    what the current working directory is.
    """
    base = Path(directory)
    if not base.is_absolute():
        base = APP_ROOT / base
    return sorted(str(p) for p in base.glob(pattern))


def _browse_for_file(title: str, patterns: list[tuple[str, str]]) -> Optional[str]:
    """Open a native file-open dialog; return None if no GUI is available."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(
            title=title, filetypes=patterns, initialdir=str(APP_ROOT)
        )
        root.destroy()
        return path or None
    except Exception:
        return None


def _open_folder(path: Path) -> None:
    """Open a folder in the OS file browser, degrading to a printed path."""
    try:
        if sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
        elif sys.platform == "win32":
            os.startfile(str(path))
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
    except Exception:
        console.print(f"[dim]Output is at: {path}[/]")


def _latest_mapping() -> Optional[Path]:
    """Most recently saved mapping in configs/mappings/, or None."""
    files = [Path(f) for f in _find_files("*.xlsx", "configs/mappings")]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def _format_currency(amount: Decimal, currency: str = "USD") -> str:
    """Format a decimal amount with currency symbol."""
    symbols = {"USD": "$", "KES": "KES ", "EUR": "€", "GBP": "£"}
    sym = symbols.get(currency, currency + " ")
    return f"{sym}{amount:,.2f}"


def _format_pct(value: float) -> str:
    """Format a float as percentage."""
    return f"{value:.1%}"


# ---------------------------------------------------------------------------
# Main Menu
# ---------------------------------------------------------------------------

def interactive() -> int:
    """Main menu — select a workflow."""
    console.print()
    console.print(Panel("[bold blue]BSR Agent[/] — Balance Sheet Reconciliation Wizard", style="blue"))

    while True:
        console.print()
        action = inquirer.select(
            message="What would you like to do?",
            choices=[
                Choice(value="redact", name="🔒  Redact — Strip PII names from a GL export"),
                Choice(value="reconcile", name="🔄  Reconcile — Run the full reconciliation pipeline"),
                Choice(value="config", name="⚙️  Configure — Set up or edit a Country Office config"),
                Choice(value="results", name="📊  View Results — Browse reconciliation output"),
                Separator(),
                Choice(value="quit", name="❌  Quit"),
            ],
            default="redact",
        ).execute()

        if action == "quit":
            console.print("[dim]Goodbye![/]")
            return 0

        handlers = {
            "reconcile": wizard_reconcile,
            "redact": wizard_redact,
            "config": wizard_config,
            "results": wizard_results,
        }

        rc = handlers[action]()
        if rc == 0:
            console.print("[dim]Returning to main menu…[/]")
        elif rc == 1:
            console.print("[dim]Press Enter to return to the main menu…[/]")
            input()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _show_friendly_error(exc: Exception) -> None:
    """Show a plain-English error panel instead of a raw Python traceback."""
    import traceback as tb

    ERROR_MESSAGES: dict[str, tuple[str, str]] = {
        "GLLoadError": (
            "Could not read the GL export file.",
            "Check that the file is not open in Excel, and that it contains the required columns:\n"
            "  Transaction Date, Transaction ID, GL Code, Debit, Credit.",
        ),
        "FileNotFoundError": (
            "A required file was not found.",
            "Please check that all file paths are correct.",
        ),
        "PermissionError": (
            "A file is locked — it may be open in Excel.",
            "Close the file in Excel and try again.",
        ),
        "KeyError": (
            "A required configuration value is missing.",
            "Check your accounts.yaml for missing fields and compare against the Kenya example.",
        ),
        "ValidationError": (
            "The configuration file has a formatting error.",
            "Review your accounts.yaml — compare it against configs/kenya/accounts.yaml.",
        ),
    }

    exc_type = type(exc).__name__
    title, hint = ERROR_MESSAGES.get(
        exc_type,
        (
            "An unexpected error occurred.",
            "Please contact your BSR Agent support contact and share the error log.",
        ),
    )

    console.print()
    console.print(Panel(f"[bold]Something went wrong[/]\n\n{title}", style="red"))
    console.print(f"[yellow]What to do:[/] {hint}")

    try:
        save = inquirer.confirm(
            message="Save error details to bsr_error.log for support?",
            default=True,
        ).execute()
        if save:
            log_path = Path("bsr_error.log")
            log_path.write_text(tb.format_exc())
            console.print(f"[dim]Error log saved: {log_path.resolve()}[/]")
    except Exception:
        pass


def _preflight_checks(gl_path: Path, bank_files: list, config_path: Path, output_dir: str) -> bool:
    """Validate files and directories before starting the pipeline."""
    import openpyxl

    console.print()
    console.print("[bold]Pre-flight checks...[/]")
    ok = True

    # GL file readable
    try:
        wb = openpyxl.load_workbook(str(gl_path), read_only=True)
        wb.close()
        console.print("  [green]GL file — OK[/]")
    except Exception:
        console.print("  [red]GL file — cannot be read. Is it open in Excel?[/]")
        ok = False

    # Bank files readable
    for bf in bank_files:
        p = Path(bf)
        try:
            if p.suffix in (".xlsx", ".xls"):
                wb = openpyxl.load_workbook(str(p), read_only=True)
                wb.close()
            else:
                p.open("rb").close()
            console.print(f"  [green]Bank file {p.name} — OK[/]")
        except Exception:
            console.print(f"  [red]Bank file {p.name} — cannot be read[/]")
            ok = False

    # Config parses cleanly
    try:
        load_accounts_config(config_path / "accounts.yaml")
        console.print("  [green]Config (accounts.yaml) — OK[/]")
    except Exception as e:
        console.print(f"  [red]Config invalid: {e}[/]")
        ok = False

    # Output directory writable
    try:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        test_file = out / ".bsr_write_test"
        test_file.write_text("ok")
        test_file.unlink()
        console.print("  [green]Output directory — writable[/]")
    except Exception:
        console.print(f"  [red]Cannot write to output directory: {output_dir}[/]")
        ok = False

    if not ok:
        console.print()
        console.print(Panel(
            "[bold]Pre-flight checks failed.[/]\nPlease fix the issues above and try again.",
            style="red",
        ))

    return ok


# ---------------------------------------------------------------------------
# 1. Reconciliation Wizard
# ---------------------------------------------------------------------------

def wizard_reconcile() -> int:
    """Step-by-step reconciliation wizard."""
    console.print()
    console.print(Panel("[bold]Reconciliation Wizard[/]", style="green"))

    # Step 1: Select GL file
    xlsx_files = _find_files("*.xlsx") + _find_files("*.xls")
    if not xlsx_files:
        gl_file = inquirer.filepath(
            message="Enter path to GL export file (.xlsx):",
            validate=lambda x: Path(x).exists() and Path(x).suffix in (".xlsx", ".xls"),
        ).execute()
    else:
        choices = [Choice(value=f, name=Path(f).name) for f in xlsx_files]
        choices.append(Choice(value="__other__", name="Other file..."))
        selected = inquirer.select(
            message="Select GL export file:",
            choices=choices,
        ).execute()

        if selected == "__other__":
            gl_file = inquirer.filepath(
                message="Enter path to GL export file (.xlsx):",
                validate=lambda x: Path(x).exists(),
            ).execute()
        else:
            gl_file = selected

    gl_path = Path(gl_file)

    # Auto-detect period
    detected_period = _detect_period(gl_path.name)
    period_default = detected_period or ""

    # Step 2: Bank statements (optional)
    has_bank = inquirer.confirm(
        message="Do you have bank statement files to include?",
        default=True,
    ).execute()

    bank_files = []
    if has_bank:
        csv_files = _find_files("*.csv")
        xlsx_files_bank = _find_files("*.xlsx")
        all_bank = [f for f in csv_files + xlsx_files_bank
                     if "bank" in f.lower() or "statement" in f.lower() or Path(f).stem != Path(gl_path).stem]
        if all_bank:
            bank_files = inquirer.checkbox(
                message="Select bank statement files (space to toggle, enter to confirm):",
                choices=[Choice(value=f, name=Path(f).name) for f in all_bank],
            ).execute()
        if not bank_files:
            console.print("[dim]No bank files auto-detected. You can add paths manually.[/]")
            add_more = True
            while add_more:
                bf = inquirer.filepath(
                    message="Enter bank statement file path (or leave empty to skip):",
                ).execute()
                if bf and Path(bf).exists():
                    bank_files.append(bf)
                add_more = inquirer.confirm(message="Add another bank file?", default=False).execute()

    # Step 3: Sub-ledgers (optional)
    has_subledgers = inquirer.confirm(
        message="Do you have sub-ledger files (AP, AR, etc.)?",
        default=False,
    ).execute()

    subledger_args = []
    if has_subledgers:
        subledger_types = ["ap", "ar", "fixed_asset", "inventory"]
        add_more = True
        while add_more:
            sl_type = inquirer.select(
                message="Select sub-ledger type:",
                choices=[
                    Choice(value="ap", name="Accounts Payable"),
                    Choice(value="ar", name="Accounts Receivable"),
                    Choice(value="fixed_asset", name="Fixed Assets"),
                    Choice(value="inventory", name="Inventory"),
                ],
            ).execute()

            sl_xlsx = _find_files("*.xlsx")
            sl_choices = [Choice(value=f, name=Path(f).name) for f in sl_xlsx]
            sl_choices.append(Choice(value="__other__", name="Other file..."))

            sl_selected = inquirer.select(
                message=f"Select {SL_TYPE_LABELS[sl_type]} sub-ledger file:",
                choices=sl_choices,
            ).execute()

            if sl_selected == "__other__":
                sl_file = inquirer.filepath(
                    message=f"Enter path to {sl_type} sub-ledger file:",
                    validate=lambda x: Path(x).exists(),
                ).execute()
            else:
                sl_file = sl_selected

            subledger_args.append(f"{sl_type}={sl_file}")
            add_more = inquirer.confirm(message="Add another sub-ledger?", default=False).execute()

    # Step 4: Config directory
    config_dirs = _detect_config_dirs()
    if config_dirs:
        config_choices = [Choice(value=str(d), name=str(d)) for d in config_dirs]
        config_choices.append(Choice(value="__other__", name="Other directory..."))
        config_dir = inquirer.select(
            message="Select configuration directory:",
            choices=config_choices,
        ).execute()
        if config_dir == "__other__":
            config_dir = inquirer.filepath(
                message="Enter path to config directory:",
                validate=lambda x: Path(x).exists() and (Path(x) / "accounts.yaml").exists(),
            ).execute()
    else:
        config_dir = inquirer.filepath(
            message="Enter path to config directory (must contain accounts.yaml):",
            validate=lambda x: Path(x).exists() and (Path(x) / "accounts.yaml").exists(),
        ).execute()

    config_path = Path(config_dir)

    # Step 5: Period & CO code
    period = inquirer.text(
        message="Reconciliation period (YYYY-MM):",
        default=period_default,
        validate=lambda x: bool(re.match(r"^\d{4}-\d{2}$", x.strip())),
        invalid_message="Please enter a valid period in YYYY-MM format",
    ).execute()

    # Load config to get CO code
    try:
        accounts = load_accounts_config(config_path / "accounts.yaml")
        from .config import load_yaml_config, BSRConfig
        raw = load_yaml_config(config_path / "accounts.yaml")
        co_code = raw.get("co_code", "KE")
    except Exception:
        co_code = "KE"

    co_code = inquirer.text(
        message="Country Office code:",
        default=co_code,
    ).execute()

    # Step 6: Output directory
    output_dir = inquirer.text(
        message="Output directory:",
        default="./recon_output",
    ).execute()

    # Step 7: Confirmation summary
    console.print()
    console.print(Panel("[bold]Reconciliation Summary[/]", style="blue"))

    summary = Table(show_header=False, box=None)
    summary.add_row("GL File", str(gl_path))
    summary.add_row("Bank Statements", f"{len(bank_files)} file(s)" if bank_files else "None")
    summary.add_row("Sub-ledgers", f"{len(subledger_args)} file(s)" if subledger_args else "None")
    summary.add_row("Config", str(config_path))
    summary.add_row("Period", period)
    summary.add_row("CO Code", co_code)
    summary.add_row("Output", output_dir)
    console.print(summary)

    proceed = inquirer.select(
        message="Proceed?",
        choices=[
            Choice(value="run", name="✅  Yes, run reconciliation"),
            Choice(value="dry_run", name="🔍  Dry run (validate only, no output files)"),
            Choice(value="cancel", name="❌  Cancel"),
        ],
    ).execute()

    if proceed == "cancel":
        console.print("[dim]Cancelled.[/]")
        return 2
    is_dry_run = proceed == "dry_run"

    # Step 8: Run the pipeline
    console.print()
    period_start, period_end = _parse_period(period)

    if not is_dry_run and not _preflight_checks(gl_path, bank_files, config_path, output_dir):
        return 1

    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            task = progress.add_task("Loading configurations...", total=None)
            matching_rules = load_matching_rules(config_path / "accounts.yaml")
            aging_policy = load_aging_policy(config_path / "accounts.yaml")
            coa_mappings = load_coa_mappings(config_path / "accounts.yaml")
            coa_mapper = COAMapper(config_path / "accounts.yaml")

            progress.update(task, description="Loading GL export...")
            gl_transactions = load_gl_export(
                gl_path,
                coa_mapping_path=config_path / "accounts.yaml",
                period_end=period_end,
            )

            progress.update(task, description=f"Loaded {len(gl_transactions)} GL transactions")

            progress.update(task, description="Loading bank statements...")
            bank_transactions = load_bank_statements(
                [Path(f) for f in bank_files] if bank_files else [],
                coa_mapping_path=config_path / "accounts.yaml",
                period_end=period_end,
            )
            progress.update(task, description=f"Loaded {len(bank_transactions)} bank transactions")

            progress.update(task, description="Loading sub-ledgers...")
            subledger_map = _parse_subledgers(subledger_args)
            subledger_transactions = load_multiple_subledgers(
                subledger_map,
                coa_mapping_path=config_path / "accounts.yaml",
                period_end=period_end,
            )
            total_sl = sum(len(txns) for txns in subledger_transactions.values())
            progress.update(task, description=f"Loaded {total_sl} sub-ledger transactions")

            progress.update(task, description="Validating data...")
            all_transactions = gl_transactions + bank_transactions
            for txns in subledger_transactions.values():
                all_transactions.extend(txns)

            recon_period = ReconciliationPeriod(
                co_code=co_code,
                period_start=period_start,
                period_end=period_end,
                name=period,
            )

            validation_report = validate_transactions(all_transactions, recon_period, accounts)
            progress.update(task, description=f"Validation: {validation_report.error_count} errors, {validation_report.warning_count} warnings")

            if validation_report.error_count > 0:
                console.print("[red]Validation errors found:[/]")
                for issue in validation_report.issues:
                    if issue.severity == "error":
                        console.print(f"  [red]✗[/] {issue.message}")
                return 1

        # Show loaded data summary
        console.print()
        data_table = Table(title="Data Loaded", show_lines=True)
        data_table.add_column("Source", style="cyan")
        data_table.add_column("Transactions", justify="right")
        data_table.add_row("GL Export", str(len(gl_transactions)))
        data_table.add_row("Bank Statements", str(len(bank_transactions)))
        data_table.add_row("Sub-ledgers", str(total_sl))
        data_table.add_row("[bold]Total[/]", f"[bold]{len(all_transactions)}[/]")
        console.print(data_table)

        if is_dry_run:
            console.print()
            console.print(Panel("[bold]DRY RUN — No output files will be written[/]", style="yellow"))
            console.print(f"  Period: {period}")
            console.print(f"  CO: {co_code}")
            console.print(f"  Accounts to reconcile: {len([a for a in accounts if a.is_reconciling])}")
            console.print(f"  Validation: {validation_report.error_count} errors, {validation_report.warning_count} warnings")
            return 0

        # Run matching, variance, aging
        console.print()
        all_comparisons = []
        all_match_groups = []
        comparator = BalanceComparator()
        variance_calc = VarianceCalculator()
        aging_calc = AgingCalculator(aging_policy)

        reconciling_accounts = [a for a in accounts if a.is_reconciling]
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=console,
        ) as match_progress:
            match_task = match_progress.add_task(
                "Matching transactions...", total=len(reconciling_accounts)
            )
            for account in reconciling_accounts:
                match_progress.update(
                    match_task,
                    description=f"Matching {account.code} — {account.name}...",
                )

                rule = matching_rules.get(account.matching_rule_set) or matching_rules.get("default")

                other_txns = [t for t in bank_transactions if t.account_code == account.code]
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

                match_result = run_matching_pipeline(gl_txns, other_txns, rule_config, account.code)
                comparison = comparator.compare_balances(gl_txns, other_txns, [], account, period_end.isoformat())

                all_comparisons.append(comparison)
                all_match_groups.extend(match_result.match_groups)
                match_progress.advance(match_task)

        variances = variance_calc.calculate_variances(all_comparisons, accounts)

        aging_results = []
        for account in accounts:
            if not account.is_reconciling:
                continue
            unmatched = [t for t in all_transactions if t.account_code == account.code and not t.is_matched]
            if unmatched:
                aging = aging_calc.calculate_aging(unmatched, period_end, account)
                aging_results.append(aging)

        # Build workpapers
        console.print("[bold]Generating workpapers...[/]")
        builder = WorkpaperBuilder()

        all_exceptions = []
        for v in variances:
            all_exceptions.extend(v.exceptions)
        for aging in aging_results:
            for txn in aging.stale_items:
                all_exceptions.append(ReconciliationException(
                    account_code=aging.account_code, period_id=recon_period.id,
                    exception_type="timing_difference",
                    description=f"Stale unreconciled: {txn.reference}",
                    amount=txn.amount, currency=txn.currency,
                    transaction_ids=[txn.id], days_outstanding=(aging.period_end - txn.transaction_date).days,
                    aging_bucket="Stale", priority="high",
                ))
            for txn in aging.critical_items:
                all_exceptions.append(ReconciliationException(
                    account_code=aging.account_code, period_id=recon_period.id,
                    exception_type="timing_difference",
                    description=f"CRITICAL: {txn.reference}",
                    amount=txn.amount, currency=txn.currency,
                    transaction_ids=[txn.id], days_outstanding=(aging.period_end - txn.transaction_date).days,
                    aging_bucket="Critical", priority="critical",
                ))

        workpaper_data = builder.build_workpaper_data(
            recon_period, accounts, [], all_comparisons, variances,
            aging_results, all_transactions, all_match_groups,
        )
        workpaper_data.all_exceptions = all_exceptions

        # Write output
        output_base = Path(output_dir) / f"{co_code}_{period}"
        output_base.mkdir(parents=True, exist_ok=True)

        from .cli import _generate_lead_schedule, _generate_tickmark_legend, _generate_signoff_sheet, _generate_exceptions_summary
        _generate_lead_schedule(workpaper_data, output_base / "lead_schedule.xlsx")
        _generate_tickmark_legend(workpaper_data, output_base / "tickmark_legend.xlsx")
        _generate_signoff_sheet(workpaper_data, output_base / "signoff_sheet.xlsx")
        _generate_exceptions_summary(workpaper_data, output_base / "exceptions_summary.xlsx")

        # Show results
        console.print()
        console.print(Panel("[bold green]✓ Reconciliation Complete![/]", style="green"))
        console.print(f"  Output directory: {output_base}")
        console.print(f"  Accounts reconciled: {len([a for a in accounts if a.is_reconciling])}")
        console.print(f"  Total transactions: {len(all_transactions)}")
        console.print(f"  Total match groups: {len(all_match_groups)}")
        console.print(f"  Material variances: {sum(1 for v in variances if v.is_material)}")
        console.print(f"  Exceptions: {len(all_exceptions)}")

        # Offer to open output folder
        if inquirer.confirm(message="Open output folder?", default=True).execute():
            _open_folder(output_base)

        # Offer results viewer
        view = inquirer.confirm(message="View detailed results?", default=False).execute()
        if view:
            _show_results(workpaper_data, output_base)

        return 0

    except Exception as e:
        _show_friendly_error(e)
        return 1


# ---------------------------------------------------------------------------
# 2. Redaction Wizard
# ---------------------------------------------------------------------------

def wizard_redact() -> int:
    """Step-by-step redaction wizard."""
    from .redact import (
        load_mapping, load_gl_export, build_pattern_list, process_dataframe,
        write_excel, write_audit_log, auto_detect_names, generate_auto_mapping,
        load_redaction_config, _build_pii_patterns,
    )
    from . import ner
    from datetime import datetime, timezone

    console.print()
    console.print(Panel("[bold]PII Redaction Wizard[/]", style="green"))

    # Step 1: GL file — drop files into inputs/, or pick from the app folder, or browse.
    INPUTS_DIR.mkdir(parents=True, exist_ok=True)
    input_files = _find_files("*.xlsx", "inputs")
    root_files = [f for f in _find_files("*.xlsx")
                  if "redact" not in f.lower() and f not in input_files]

    gl_choices = []
    if input_files:
        gl_choices.append(Separator("── inputs/ ──"))
        gl_choices += [Choice(value=f, name=Path(f).name) for f in input_files]
    if root_files:
        gl_choices.append(Separator("── app folder ──"))
        gl_choices += [Choice(value=f, name=Path(f).name) for f in root_files]
    if not input_files and not root_files:
        console.print(
            f"[dim]No .xlsx files found. Drop your GL export into "
            f"[bold]{INPUTS_DIR}[/], or choose Browse.[/]"
        )
    gl_choices.append(Choice(value="__browse__", name="📂  Browse for a file…"))

    gl_file = inquirer.select(message="Select GL export to redact:", choices=gl_choices).execute()
    if gl_file == "__browse__":
        gl_file = _browse_for_file(
            "Select GL export", [("Excel files", "*.xlsx *.xls"), ("All files", "*.*")]
        )
        if not gl_file:
            gl_file = inquirer.filepath(
                message="Enter path to GL export (.xlsx):",
                validate=lambda x: Path(x).exists() and Path(x).suffix in (".xlsx", ".xls"),
            ).execute()

    # Step 2: Detection mode
    ner_available = ner.is_model_available()
    if not ner_available:
        console.print(Panel(
            f"[bold]NLP model not installed[/]\n\n{ner.MODEL_INSTALL_HINT}\n\n"
            "Falling back to the basic Title Case scan.",
            style="yellow",
        ))
    mode_choices = []
    if ner_available:
        mode_choices.append(Choice(
            value="ner",
            name="Smart scan (recommended) — uses AI to find people and company names automatically",
        ))
        mode_choices.append(Choice(
            value="ner_merge",
            name="Smart scan + keep existing IDs — reuses a previous month's mapping so the same person keeps the same code",
        ))
    mode_choices.append(Choice(
        value="regex",
        name="Simple scan (no AI) — finds names that start with a capital letter, no model download needed",
    ))

    # Auto-carry: if a previous mapping exists, default to reusing it so IDs stay consistent.
    prior = _latest_mapping() if ner_available else None
    if prior:
        console.print(
            f"[dim]Found a previous mapping ([bold]{prior.name}[/]) — "
            "'keep existing IDs' will reuse it so the same people keep the same codes.[/]"
        )
    mapping_mode = inquirer.select(
        message="How should the tool find names to redact?",
        choices=mode_choices,
        default="ner_merge" if prior else None,
    ).execute()

    # Load GL now so we can show real column names for selection
    try:
        gl = load_gl_export(Path(gl_file))
    except ValueError as e:
        console.print(Panel(f"[bold]GL file error[/]\n\n{e}", style="red"))
        console.print("[yellow]What to do:[/] Check that the file exists and is not open in Excel.")
        return 1

    # Step 3: Select columns to scan (multi-select; pre-check Memo and Description)
    gl_columns = list(gl.columns)
    default_scan = {"Memo", "Description"}
    col_choices = [
        Choice(value=col, name=col, enabled=(col in default_scan))
        for col in gl_columns
    ]
    selected_scan_cols = inquirer.checkbox(
        message="Select columns to scan for PII (space to toggle, enter to confirm):",
        choices=col_choices,
        validate=lambda result: len(result) > 0,
        invalid_message="Select at least one column.",
    ).execute()

    # Step 3b: Optional redaction config (patterns + structured columns)
    default_cfg_path = Path("configs/redaction_config.yaml")
    if default_cfg_path.exists():
        cfg_hint = f" Config found at {default_cfg_path}"
    else:
        cfg_hint = " No config file found — only names will be redacted."
    use_cfg = inquirer.confirm(
        message=f"Load redaction rules for sensitive data (phone numbers, emails, tax IDs)?{cfg_hint}",
        default=default_cfg_path.exists(),
    ).execute()

    redact_cfg_path = None
    if use_cfg:
        if default_cfg_path.exists():
            redact_cfg_path = inquirer.select(
                message="Redaction config file:",
                choices=[
                    Choice(value=str(default_cfg_path), name=str(default_cfg_path)),
                    Choice(value="__other__", name="Other file..."),
                ],
            ).execute()
        else:
            redact_cfg_path = "__other__"
        if redact_cfg_path == "__other__":
            redact_cfg_path = _browse_for_file(
                "Select redaction config", [("YAML files", "*.yaml *.yml"), ("All files", "*.*")]
            )
            if not redact_cfg_path:
                redact_cfg_path = inquirer.filepath(
                    message="Enter path to redaction config (.yaml):",
                    validate=lambda x: Path(x).exists(),
                ).execute()

    redact_cfg = load_redaction_config(Path(redact_cfg_path) if redact_cfg_path else None)
    pii_patterns = _build_pii_patterns(redact_cfg.get("pii_patterns", {}))
    structured_columns = [c for c in redact_cfg.get("structured_pii_columns", []) if c in gl_columns]

    if pii_patterns:
        console.print(f"[dim]Pattern types active: {', '.join(p.label for p in pii_patterns)}[/]")
    if structured_columns:
        console.print(f"[dim]Structured PII columns: {', '.join(structured_columns)}[/]")

    # Step 4: Detection
    mapping_file = None
    auto_mapping_df = None
    confidence = None
    persons_detected = vendors_detected = 0

    # Step 4a: prior mapping for merge mode
    prior_mapping_df = None
    if mapping_mode == "ner_merge":
        dedicated = _find_files("*.xlsx", "configs/mappings")
        root_mappings = [f for f in _find_files("*.xlsx")
                         if "mapping" in Path(f).name.lower() or "name" in Path(f).name.lower()]
        seen = set(dedicated)
        mapping_choices = []
        if dedicated:
            mapping_choices.append(Separator("── configs/mappings/ ──"))
            mapping_choices += [Choice(value=f, name=Path(f).name) for f in dedicated]
        if [f for f in root_mappings if f not in seen]:
            mapping_choices.append(Separator("── app folder ──"))
            mapping_choices += [Choice(value=f, name=Path(f).name) for f in root_mappings if f not in seen]
        mapping_choices.append(Choice(value="__other__", name="📂  Browse for a file…"))

        # Auto-carry: default to the most recent saved mapping so IDs stay consistent.
        latest = _latest_mapping()
        mapping_file = inquirer.select(
            message="Select the previous mapping file to reuse:",
            choices=mapping_choices,
            default=str(latest) if latest else None,
        ).execute()
        if mapping_file == "__other__":
            mapping_file = _browse_for_file(
                "Select previous mapping", [("Excel files", "*.xlsx"), ("All files", "*.*")]
            )
            if not mapping_file:
                mapping_file = inquirer.filepath(
                    message="Enter path to mapping file (.xlsx):",
                    validate=lambda x: Path(x).exists() and Path(x).suffix == ".xlsx",
                ).execute()
        try:
            prior_mapping_df = load_mapping(Path(mapping_file))
        except ValueError as e:
            console.print()
            console.print(Panel(f"[bold]Mapping file error[/]\n\n{e}", style="red"))
            console.print(
                "[yellow]What to do:[/] Check that your mapping file has columns named exactly "
                "[bold]Name[/], [bold]Type[/], and [bold]ID[/], and that Type values are one of: "
                "Staff, Vendor, Third Party."
            )
            return 1
        console.print(f"[dim]Prior mapping loaded: {len(prior_mapping_df)} names (their IDs will be kept).[/]")

    # Step 4b: NER auto-detection
    if mapping_mode in ("ner", "ner_merge"):
        confidence = float(inquirer.text(
            message=(
                "How strict should name detection be?\n"
                "  Enter 0.1–0.9 — higher = fewer false matches, lower = catches more names.\n"
                "  Tip: 0.35 is a good starting point — it finds most real names while skipping common words."
            ),
            default="0.35",
            validate=lambda x: 0 < float(x) <= 1,
            invalid_message="Enter a value between 0.1 and 0.9 (e.g. 0.35)",
        ).execute())

        try:
            with console.status(
                "[bold]Loading NLP model and scanning for names…[/]\n"
                "[dim]This may take a minute on large files.[/]"
            ):
                entities = ner.detect_entities(gl, selected_scan_cols, confidence=confidence)
        except ner.NerModelNotAvailable as e:
            console.print(Panel(f"[bold]NLP model not available[/]\n\n{e}", style="red"))
            return 1

        if not entities:
            if prior_mapping_df is not None:
                console.print("[yellow]No new names detected — proceeding with the prior mapping only.[/]")
                auto_mapping_df = ner.generate_ner_mapping([], prior_mapping=prior_mapping_df)
            else:
                console.print(Panel(
                    "[bold]No names or vendors detected[/]\n\n"
                    "Try lowering the confidence, or use the basic Title Case scan.",
                    style="yellow",
                ))
                return 1
        else:
            detected_table = Table(title=f"Detected {len(entities)} entit(ies)", show_lines=True)
            detected_table.add_column("Name", style="cyan")
            detected_table.add_column("Type")
            detected_table.add_column("Confidence", justify="right")
            detected_table.add_column("Occurrences", justify="right")
            for e in entities[:50]:
                kind = "Person" if e.entity_type == "PERSON" else "Vendor/Org"
                detected_table.add_row(e.text, kind, f"{e.max_score:.2f}", str(e.count))
            if len(entities) > 50:
                detected_table.add_row(f"[dim]... and {len(entities) - 50} more[/]", "", "", "")
            console.print(detected_table)

            review = inquirer.confirm(
                message="Review and remove false positives before redacting?",
                default=True,
            ).execute()

            if review:
                confirmed_indices = inquirer.checkbox(
                    message="Uncheck any false positives — e.g. place/project names (space to toggle, enter to confirm):",
                    long_instruction="Spacebar toggles a name on/off · Enter confirms · everything starts checked",
                    choices=[
                        Choice(
                            value=i,
                            name=f"{e.text}  [{'Person' if e.entity_type == 'PERSON' else 'Vendor/Org'}]  ({e.count}x, {e.max_score:.2f})",
                            enabled=True,
                        )
                        for i, e in enumerate(entities)
                    ],
                ).execute()
                confirmed = [entities[i] for i in confirmed_indices]
                if not confirmed and prior_mapping_df is None:
                    console.print("[yellow]No names selected — nothing to redact.[/]")
                    return 2
                removed = len(entities) - len(confirmed)
                if removed:
                    console.print(f"[dim]Removed {removed} false positive(s). Proceeding with {len(confirmed)} entit(ies).[/]")
            else:
                confirmed = entities

            persons_detected = sum(1 for e in confirmed if e.entity_type == "PERSON")
            vendors_detected = sum(1 for e in confirmed if e.entity_type == "ORGANIZATION")
            auto_mapping_df = ner.generate_ner_mapping(confirmed, prior_mapping=prior_mapping_df)

    # Step 4c: Basic Title Case scan (no model)
    else:
        console.print("\n[bold]Scanning GL for name-shaped text...[/]")

        candidates = auto_detect_names(gl, selected_scan_cols)

        if not candidates:
            console.print(Panel(
                "[bold]No names detected[/]\n\n"
                "The tool found no Title Case name-shaped text in the selected columns.\n"
                "Try the NER auto-detect mode instead.",
                style="yellow",
            ))
            return 1

        # Show detection results
        console.print()
        detected_table = Table(title=f"Detected {len(candidates)} potential name(s)", show_lines=True)
        detected_table.add_column("Name", style="cyan")
        detected_table.add_column("Occurrences", justify="right")
        for name, count in candidates[:50]:
            detected_table.add_row(name, str(count))
        if len(candidates) > 50:
            detected_table.add_row(f"[dim]... and {len(candidates) - 50} more[/]", "[dim]...[/]")
        console.print(detected_table)

        # Offer false-positive review
        review = inquirer.confirm(
            message="Review and remove false positives before redacting?",
            default=True,
        ).execute()

        if review:
            confirmed_names = inquirer.checkbox(
                message="Uncheck any false positives — e.g. place/project names (space to toggle, enter to confirm):",
                long_instruction="Spacebar toggles a name on/off · Enter confirms · everything starts checked",
                choices=[
                    Choice(value=name, name=f"{name}  ({count}x)", enabled=True)
                    for name, count in candidates
                ],
            ).execute()
            if not confirmed_names:
                console.print("[yellow]No names selected — nothing to redact.[/]")
                return 2
            removed = len(candidates) - len(confirmed_names)
            if removed:
                console.print(f"[dim]Removed {removed} false positive(s). Proceeding with {len(confirmed_names)} name(s).[/]")
        else:
            confirmed_names = [name for name, _ in candidates]

        # Classification and ID prefix
        default_type = inquirer.select(
            message="Classify all detected names as:",
            choices=[
                Choice(value="Staff", name="Staff"),
                Choice(value="Vendor", name="Vendor"),
                Choice(value="Third Party", name="Third Party"),
            ],
        ).execute()

        id_prefix = inquirer.text(
            message="ID prefix (e.g. PRSN gives PRSN-001, PRSN-002…):",
            default="PRSN",
            validate=lambda x: bool(x.strip()),
        ).execute()

        auto_mapping_df = generate_auto_mapping(
            confirmed_names,
            default_type=default_type,
            prefix=id_prefix.strip().upper(),
        )

    # Step 5: Threshold
    threshold_pct = float(inquirer.text(
        message=(
            "What percentage of cells may remain unresolved before the tool warns you?\n"
            "  Enter 0–100 (e.g. 5 means up to 5% of cells can have uncertain matches).\n"
            "  Tip: 5% is typical — raise this only if you expect many unusual names."
        ),
        default="5",
        validate=lambda x: 0 <= float(x) <= 100,
        invalid_message="Enter a percentage between 0 and 100 (e.g. 5)",
    ).execute())
    threshold = str(threshold_pct / 100)

    # Step 6: Output directory
    output_dir = inquirer.text(message="Output directory:", default="./redacted/").execute()

    # Confirmation summary
    console.print()
    console.print(Panel("[bold]Redaction Summary[/]", style="blue"))
    summary = Table(show_header=False, box=None)
    summary.add_row("GL File", gl_file)
    if mapping_mode == "ner":
        summary.add_row("Mapping", f"Auto-detected: {persons_detected} person(s), {vendors_detected} vendor(s)")
    elif mapping_mode == "ner_merge":
        summary.add_row(
            "Mapping",
            f"{len(prior_mapping_df)} prior + auto-detected: {persons_detected} person(s), {vendors_detected} vendor(s)",
        )
    else:
        summary.add_row("Mapping", f"Title Case scan ({len(auto_mapping_df)} names)")
    summary.add_row("Columns", ", ".join(selected_scan_cols))
    summary.add_row("Threshold", f"{threshold_pct:.0f}%")
    summary.add_row("Output", output_dir)
    console.print(summary)

    if not inquirer.confirm(message="Proceed with redaction?", default=True).execute():
        console.print("[dim]Cancelled.[/]")
        return 2

    # All modes produce a generated mapping DataFrame
    mapping = auto_mapping_df

    target_columns = selected_scan_cols

    console.print(f"\nLoaded mapping with [bold]{len(mapping)}[/] names")
    console.print(f"Loaded GL with [bold]{len(gl)}[/] rows, scanning: {', '.join(target_columns)}")

    try:
        patterns = build_pattern_list(mapping)
        total_cols = len(structured_columns or []) + len(target_columns)
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("Redacting PII…", total=total_cols)

            def on_progress(stage, current, total):
                progress.update(task, description=stage, completed=current)

            cleaned, audit_rows, unresolved_rows = process_dataframe(
                gl, target_columns, patterns,
                pii_patterns=pii_patterns,
                structured_columns=structured_columns,
                progress_callback=on_progress,
            )
    except Exception as e:
        _show_friendly_error(e)
        return 1

    total_cells = len(gl) * len(target_columns)
    unresolved_rate = len(unresolved_rows) / max(total_cells, 1)

    console.print(f"\nSubstitutions applied: [bold]{len(audit_rows)}[/]")
    console.print(f"Unresolved candidates: [bold]{len(unresolved_rows)}[/] ({unresolved_rate:.1%})")

    output_path = Path(output_dir)
    try:
        output_path.mkdir(parents=True, exist_ok=True)
    except Exception:
        console.print(f"[red]Cannot create output directory: {output_dir}[/]")
        return 1

    stem = Path(gl_file).stem
    redacted_path = output_path / f"{stem}_redacted.xlsx"
    audit_path = output_path / f"{stem}_audit_log.xlsx"
    auto_mapping_path = output_path / f"{stem}_generated_mapping.xlsx"

    # Warn before clobbering a previous run's output for this GL.
    existing = [p for p in (redacted_path, audit_path, auto_mapping_path) if p.exists()]
    if existing:
        console.print("[yellow]These output files already exist and will be overwritten:[/]")
        for p in existing:
            console.print(f"  • {p.name}")
        if not inquirer.confirm(message="Overwrite existing redacted output?", default=False).execute():
            console.print("[dim]Cancelled — pick a different output folder or move the old files.[/]")
            return 2

    detection_engine = {
        "ner": "NER (presidio+spacy)",
        "ner_merge": f"NER (presidio+spacy) merged with prior: {mapping_file}",
        "regex": "Title Case scan",
    }[mapping_mode]

    metadata = {
        "Run Timestamp (UTC)": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "GL File": str(gl_file),
        "Detection Engine": detection_engine,
        "Confidence Threshold": f"{confidence:.2f}" if confidence is not None else "n/a",
        "Persons Detected": persons_detected,
        "Vendors Detected": vendors_detected,
        "Generated Mapping File": str(auto_mapping_path),
        "Mapping Names Loaded": len(mapping),
        "GL Rows Processed": len(gl),
        "Free-Text Columns Scanned": ", ".join(target_columns),
        "Structured PII Columns": ", ".join(structured_columns) if structured_columns else "none",
        "Pattern Types Active": ", ".join(p.label for p in pii_patterns) if pii_patterns else "none",
        "Substitutions Applied": len(audit_rows),
        "Unresolved Candidates": len(unresolved_rows),
        "Unresolved Rate": f"{unresolved_rate:.4f}",
        "Threshold": f"{float(threshold):.4f}",
    }

    try:
        with console.status("[bold]Writing audit log…[/]"):
            write_audit_log(audit_rows, unresolved_rows, metadata, audit_path)
        console.print(f"Audit log: {audit_path}")
    except Exception as e:
        console.print(f"[yellow]Warning: could not write audit log ({e})[/]")

    if unresolved_rate > float(threshold):
        console.print(
            f"\n[red]⚠ THRESHOLD EXCEEDED: {len(unresolved_rows)} unresolved candidates "
            f"({unresolved_rate:.1%}) > {float(threshold):.0%}[/]"
        )
        console.print(
            "[dim]Tip: open the audit log Unresolved Candidates sheet, add any missed names "
            "to your mapping, and re-run.[/]"
        )
        force = inquirer.confirm(message="Write the redacted file anyway?", default=False).execute()
        if not force:
            console.print("[yellow]Redacted file NOT written.[/]")
            return 2

    try:
        with console.status("[bold]Writing redacted file…[/]"):
            write_excel(cleaned, redacted_path)
    except PermissionError:
        console.print(f"[red]Cannot write {redacted_path.name} — is the file open in Excel?[/]")
        return 1

    # Save the generated mapping alongside output for audit and reuse
    try:
        with console.status("[bold]Writing mapping file…[/]"):
            write_excel(mapping, auto_mapping_path, sheet_name="Name Mapping")
        console.print(f"Generated mapping saved: {auto_mapping_path}")
    except Exception:
        pass

    # Also save to the canonical mappings folder so next month's run can
    # auto-detect it and keep IDs consistent with no manual effort.
    try:
        MAPPINGS_DIR.mkdir(parents=True, exist_ok=True)
        write_excel(mapping, MAPPINGS_DIR / f"{stem}_generated_mapping.xlsx", sheet_name="Name Mapping")
        console.print(
            "[dim]Next month, just choose 'Smart scan + keep existing IDs' (the default) — "
            "this mapping will be reused automatically so the same people keep the same codes.[/]"
        )
    except Exception:
        pass

    console.print(f"\n[bold green]✓ Redacted file written: {redacted_path}[/]")
    if inquirer.confirm(message="Open output folder?", default=True).execute():
        _open_folder(output_path)
    return 0


# ---------------------------------------------------------------------------
# 3. Config Setup Wizard
# ---------------------------------------------------------------------------

def wizard_config() -> int:
    """Step-by-step config setup wizard."""
    console.print()
    console.print(Panel("[bold]Configuration Wizard[/]", style="green"))

    action = inquirer.select(
        message="What would you like to do?",
        choices=[
            Choice(value="create", name="📝  Create new Country Office config"),
            Choice(value="validate", name="✅  Validate existing config"),
            Choice(value="back", name="←  Back to main menu"),
        ],
    ).execute()

    if action == "back":
        return 2

    if action == "validate":
        config_dirs = _detect_config_dirs()
        if not config_dirs:
            config_dir = inquirer.filepath(
                message="Enter path to config directory:",
                validate=lambda x: Path(x).exists() and (Path(x) / "accounts.yaml").exists(),
            ).execute()
        else:
            choices = [Choice(value=str(d), name=str(d)) for d in config_dirs]
            config_dir = inquirer.select(message="Select config directory:", choices=choices).execute()

        try:
            accounts = load_accounts_config(Path(config_dir) / "accounts.yaml")
            rules = load_matching_rules(Path(config_dir) / "accounts.yaml")
            aging = load_aging_policy(Path(config_dir) / "accounts.yaml")
            coa = load_coa_mappings(Path(config_dir) / "accounts.yaml")

            console.print()
            table = Table(title="Configuration Valid ✓", show_lines=True)
            table.add_column("Item", style="cyan")
            table.add_column("Count", justify="right")
            table.add_row("Accounts", str(len(accounts)))
            table.add_row("Matching Rules", str(len(rules)))
            table.add_row("Aging Policies", str(len([aging])))
            table.add_row("COA Mappings", f"{len(coa)} source systems")
            console.print(table)

            # Show accounts
            acct_table = Table(title="Accounts", show_lines=True)
            acct_table.add_column("Code", style="bold")
            acct_table.add_column("Name")
            acct_table.add_column("Type")
            acct_table.add_column("Currency")
            acct_table.add_column("Risk")
            for acct in accounts:
                acct_table.add_row(
                    acct.code, acct.name,
                    ACCOUNT_TYPE_LABELS.get(acct.account_type, acct.account_type.value),
                    acct.currency,
                    acct.risk_tier.value,
                )
            console.print(acct_table)
            return 0

        except Exception as e:
            console.print(f"[red]Configuration INVALID: {e}[/]")
            return 1

    # Create new config
    co_code = inquirer.text(
        message="Country Office code (e.g., KE, NG, UG):",
        validate=lambda x: len(x.strip()) >= 2,
        invalid_message="Enter a 2+ letter code",
    ).execute().upper()

    co_name = inquirer.text(
        message="Country Office name:",
        default=f"{co_code} Country Office",
    ).execute()

    base_currency = inquirer.select(
        message="Base currency:",
        choices=[
            Choice(value="USD", name="USD — US Dollar"),
            Choice(value="KES", name="KES — Kenyan Shilling"),
            Choice(value="UGX", name="UGX — Ugandan Shilling"),
            Choice(value="TZS", name="TZS — Tanzanian Shilling"),
            Choice(value="EUR", name="EUR — Euro"),
            Choice(value="GBP", name="GBP — British Pound"),
        ],
    ).execute()

    output_dir = inquirer.text(
        message="Output directory:",
        default=f"configs/{co_code.lower()}",
    ).execute()

    # Create default configs
    create_default_configs(Path(output_dir), co_code)

    console.print()
    console.print(Panel(f"[bold green]✓ Configuration created in {output_dir}[/]", style="green"))
    console.print(f"  CO Code: {co_code}")
    console.print(f"  CO Name: {co_name}")
    console.print(f"  Base Currency: {base_currency}")
    console.print()
    console.print("[dim]You can now edit the accounts.yaml file to customize accounts, matching rules, and COA mappings.[/]")
    console.print(f"[dim]File: {output_dir}/accounts.yaml[/]")

    return 0


# ---------------------------------------------------------------------------
# 4. Results Viewer
# ---------------------------------------------------------------------------

def wizard_results() -> int:
    """Browse and view reconciliation results."""
    console.print()
    console.print(Panel("[bold]Results Viewer[/]", style="green"))

    # Step 1: Find output directories
    output_base = inquirer.text(
        message="Reconciliation output directory:",
        default="./recon_output",
    ).execute()

    base_path = Path(output_base)
    if not base_path.exists():
        console.print(f"[red]Directory not found: {base_path}[/]")
        console.print("[dim]Run a reconciliation first with 'bsr reconcile' or the wizard.[/]")
        return 1

    # Find period subdirectories
    period_dirs = sorted([d for d in base_path.iterdir() if d.is_dir()])
    if not period_dirs:
        console.print(f"[red]No reconciliation results found in {base_path}[/]")
        return 1

    period_dir = inquirer.select(
        message="Select reconciliation period:",
        choices=[Choice(value=str(d), name=d.name) for d in period_dirs],
    ).execute()

    result_path = Path(period_dir)

    # Check what files exist
    files_found = {f.name: f for f in result_path.iterdir() if f.is_file() and f.suffix == ".xlsx"}

    if not files_found:
        console.print(f"[red]No Excel files found in {result_path}[/]")
        return 1

    console.print()
    console.print(f"[bold]Available files in {result_path.name}:[/]")
    for fname in sorted(files_found.keys()):
        console.print(f"  • {fname}")

    # Step 2: Try to load and display results from the workpaper data
    # Since workpaper_data is not persisted between runs, we show what we can from the files
    console.print()
    action = inquirer.select(
        message="What would you like to do?",
        choices=[
            Choice(value="summary", name="📋  Show account summary"),
            Choice(value="exceptions", name="⚠️  Show exceptions"),
            Choice(value="open", name="📂  Open workpapers in Excel"),
            Choice(value="files", name="📄  Show file paths"),
            Choice(value="back", name="←  Back to main menu"),
        ],
    ).execute()

    if action == "back":
        return 2

    if action == "open":
        import subprocess
        for f in files_found.values():
            try:
                if sys.platform == "darwin":
                    subprocess.run(["open", str(f)], check=False)
                elif sys.platform == "win32":
                    os.startfile(str(f))
                else:
                    subprocess.run(["xdg-open", str(f)], check=False)
            except Exception:
                console.print(f"  {f}")
        console.print("[green]Opened workpapers[/]")
        return 0

    if action == "files":
        for fname, fpath in sorted(files_found.items()):
            console.print(f"  {fpath}")
        return 0

    if action == "summary":
        # Read the lead schedule if it exists
        if "lead_schedule.xlsx" in files_found:
            import pandas as pd
            try:
                df = pd.read_excel(files_found["lead_schedule.xlsx"])
                table = Table(title="Account Summary", show_lines=True)
                for col in df.columns:
                    table.add_column(str(col))
                for _, row in df.iterrows():
                    table.add_row(*[str(v) for v in row])
                console.print(table)
            except Exception as e:
                console.print(f"[red]Error reading file: {e}[/]")
        else:
            console.print("[yellow]lead_schedule.xlsx not found[/]")
        return 0

    if action == "exceptions":
        if "exceptions_summary.xlsx" in files_found:
            import pandas as pd
            try:
                df = pd.read_excel(files_found["exceptions_summary.xlsx"], skiprows=3)
                table = Table(title="Exceptions", show_lines=True)
                for col in df.columns[:6]:  # Show first 6 columns
                    table.add_column(str(col))
                for _, row in df.iterrows():
                    table.add_row(*[str(v)[:50] for v in row[:6]])
                console.print(table)
            except Exception as e:
                console.print(f"[red]Error reading file: {e}[/]")
        else:
            console.print("[yellow]exceptions_summary.xlsx not found[/]")
        return 0

    return 0


# ---------------------------------------------------------------------------
# Results display helper (used after reconciliation)
# ---------------------------------------------------------------------------

def _show_results(data, output_base: Path) -> None:
    """Show detailed results after a reconciliation run."""
    console.print()
    console.print(Panel("[bold]Reconciliation Results[/]", style="blue"))

    # Account summary
    acct_table = Table(title="Account Summary", show_lines=True)
    acct_table.add_column("Code", style="bold")
    acct_table.add_column("Name")
    acct_table.add_column("GL Balance", justify="right")
    acct_table.add_column("Bank Balance", justify="right", style="green")
    acct_table.add_column("Variance", justify="right")
    acct_table.add_column("Material?", justify="center")

    for comp in data.comparisons:
        acct = next((a for a in data.accounts if a.code == comp.account_code), None)
        var = next((v for v in data.variances if v.account_code == comp.account_code), None)
        variance_str = _format_currency(abs(var.variance_amount), comp.currency) if var else "—"
        material_str = "[red]YES[/]" if var and var.is_material else "[green]No[/]"
        acct_table.add_row(
            comp.account_code,
            acct.name if acct else comp.account_code,
            _format_currency(comp.gl_balance, comp.currency),
            _format_currency(comp.bank_balance, comp.currency),
            variance_str,
            material_str,
        )
    console.print(acct_table)

    # Exception summary
    if data.all_exceptions:
        exc_table = Table(title=f"Exceptions ({len(data.all_exceptions)})", show_lines=True)
        exc_table.add_column("Account", style="bold")
        exc_table.add_column("Type")
        exc_table.add_column("Amount", justify="right")
        exc_table.add_column("Priority", justify="center")

        for exc in sorted(data.all_exceptions, key=lambda e: {"critical": 0, "high": 1, "normal": 2}.get(e.priority, 3)):
            priority_style = "red" if exc.priority == "critical" else ("yellow" if exc.priority == "high" else "")
            exc_table.add_row(
                exc.account_code,
                exc.exception_type.value,
                _format_currency(exc.amount, exc.currency),
                f"[{priority_style}]{exc.priority}[/{priority_style}]" if priority_style else exc.priority,
            )
        console.print(exc_table)
    else:
        console.print("[green]No exceptions found![/]")

    # Match rate summary
    total_gl = sum(len([t for t in data.all_transactions if t.source_system == SourceSystem.NETSUITE_GL]), 0)
    matched_gl = sum(len([t for t in data.all_transactions if t.source_system == SourceSystem.NETSUITE_GL and t.is_matched]), 0)
    if total_gl > 0:
        console.print(f"\nOverall match rate: [bold]{_format_pct(matched_gl / total_gl)}[/] ({matched_gl}/{total_gl} GL transactions)")

    # Show output files
    console.print(f"\n[bold]Output files:[/]")
    for f in sorted(output_base.iterdir()):
        if f.is_file() and f.suffix == ".xlsx":
            console.print(f"  • {f.name}")


# ---------------------------------------------------------------------------
# Utility: parse period
# ---------------------------------------------------------------------------

def _parse_period(period_str: str) -> tuple:
    """Parse YYYY-MM period string."""
    from calendar import monthrange
    year, month = map(int, period_str.split("-"))
    last_day = monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _parse_subledgers(subledger_args: list[str]) -> dict:
    """Parse subledger arguments (type=path)."""
    result = {}
    for arg in subledger_args or []:
        if "=" not in arg:
            continue
        ledger_type, path_str = arg.split("=", 1)
        path = Path(path_str)
        if ledger_type not in result:
            result[ledger_type] = []
        result[ledger_type].append(path)
    return result