# BSR Agent — Balance Sheet Reconciliation Tool

**Built by Brian Thuo | Balance Sheet Reconciliation**

The BSR Agent helps finance staff reconcile balance sheets faster. You give it your GL export, bank statements, and sub-ledger files, and it matches transactions, identifies variances, and produces ready-to-review Excel workpapers.

> **Finance team:** See [docs/Training_Guide.md](docs/Training_Guide.md) for a full walkthrough with screenshots and tips.

---

## For Finance Staff (Windows)

### Step 1 — Launch the tool

Double-click **`launch_bsr.bat`** in the project folder.

The wizard opens in a terminal window. Use the **arrow keys** to navigate menus and **Enter** to confirm. No typing commands is required.

> To add a shortcut to your Desktop: right-click `launch_bsr.bat` > **Create Shortcut**, then drag the shortcut to your Desktop.

### Step 2 — What you will need

Have these files ready before you start:

| File | Example name | Required? |
|------|-------------|-----------|
| GL export (redacted) | `kenya_gl_jan2026_redacted.xlsx` | Yes |
| Bank statement(s) | `bank_jan2026.csv` | Optional |
| Sub-ledger files (AP, AR) | `ap_jan2026.xlsx` | Optional |
| Country Office config folder | `configs/kenya/` | Yes (ask IT if missing) |

### Step 3 — Choose a workflow

When the wizard opens, you will see four options:

| Option | What it does |
|--------|-------------|
| **Reconcile** | Runs the full reconciliation. Walks you through file selection and produces the output workpapers. |
| **Redact** | Removes staff and vendor names from a raw GL export before reconciling. Run this first if your GL contains personal names. |
| **Configure** | Set up or check the configuration for a Country Office. |
| **View Results** | Browse a previous reconciliation without re-running it. |

### Step 4 — Review the output files

After reconciliation, the output folder opens automatically. You will find four Excel files:

| File | What it contains |
|------|-----------------|
| `lead_schedule.xlsx` | Summary of every account: opening balance, transactions, closing balance, and variance vs. bank |
| `exceptions_summary.xlsx` | Items that need your attention: unmatched transactions, balances that differ by more than the materiality threshold |
| `tickmark_legend.xlsx` | Key to the symbols used in workpapers (matched, unmatched, stale, etc.) |
| `signoff_sheet.xlsx` | Preparer, reviewer, and approver signature lines |

---

## Redacting PII Before Reconciling

If your GL export contains staff or vendor names, run **Redact** first. The wizard will:

1. Scan your GL for name-shaped text
2. Show you the names it found and let you remove any false positives
3. Replace names with coded IDs (for example, `PRSN-001`) and produce a clean file for reconciliation
4. Save an audit log of every substitution made

The redacted file and audit log are saved to the `redacted/` folder. Use the redacted file as your GL input when you run Reconcile.

---

## Getting Help

- Training guide: [docs/Training_Guide.md](docs/Training_Guide.md)
- Contact: Brian Thuo (bthuo@poverty-action.org)
- If the tool shows an error, it will offer to save a `bsr_error.log` file. Attach that file when contacting support.

---

---

## For IT and Developers

### Installation (first-time setup)

**Windows:**
```powershell
python -m venv .venv-win
.venv-win\Scripts\activate
pip install -e ".[dev]"
```

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### CLI Commands

| Command | Description |
|---------|-------------|
| `bsr wizard` | Interactive step-by-step wizard (recommended for all users) |
| `bsr reconcile` | Full reconciliation pipeline via flags |
| `bsr reconcile -i` | Interactive reconciliation wizard |
| `bsr redact` | Strip PII names from GL exports |
| `bsr init` | Create default configuration for a new Country Office |
| `bsr validate-config` | Validate configuration files |

#### Example: full reconciliation run

```bash
bsr reconcile \
  --gl-file kenya_gl_jan2026_redacted.xlsx \
  --bank-statements bank_jan2026/*.csv \
  --subledgers ap=ap_jan2026.xlsx ar=ar_jan2026.xlsx \
  --config-dir configs/kenya \
  --period 2026-01 \
  --output-dir ./recon_output
```

#### Example: redact PII

```bash
bsr redact \
  --gl-file raw_gl.xlsx \
  --mapping name_id_mapping.xlsx \
  --output-dir ./redacted/ \
  --redact-config configs/redaction_config.yaml
```

### Configuration

Each Country Office has a config folder under `configs/<co-code>/`. The main file is `accounts.yaml`:

```yaml
co_code: KE
co_name: Kenya Country Office
base_currency: USD

accounts:
  - code: "1000"
    name: "Cash - USD"
    account_type: cash
    currency: USD
    frequency: daily
    risk_tier: high
    gl_account_codes: ["1000", "1001"]
    bank_account_ids: ["MAIN-USD"]
    matching_rule_set: cash
    materiality_threshold: 0.01
    materiality_floor: 10.0

matching_rules:
  - name: cash
    account_types: [cash, bank]
    exact_match_fields: [reference, amount, date]
    fuzzy_amount_tolerance: 0.0
    fuzzy_date_tolerance_days: 1
    min_confidence_for_auto_match: 95.0
```

To create a new CO config:
```bash
bsr init --co-code NG --output-dir configs/ng
```

### How the Pipeline Works

```
GL Export (redacted)  --+
Bank Statements --------+--> Ingest --> Match --> Variance --> Aging --> Workpapers
Sub-ledgers (AP/AR) ----+
```

1. **Ingest** — Loads GL exports (xlsx), bank statements (CSV/MT940/BAI2), and sub-ledgers
2. **Match** — Exact, fuzzy, and many-to-many transaction matching with configurable rules
3. **Variance** — Compares GL vs. bank vs. sub-ledger balances against materiality thresholds
4. **Aging** — Buckets unmatched items by age (0-30, 31-60, 61-90, 90+ days)
5. **Workpapers** — Generates formatted Excel files with tickmarks and sign-off sheets

### Redaction Config (`configs/redaction_config.yaml`)

Controls which PII patterns are detected in free-text columns:

```yaml
version: 1
structured_pii_columns: []   # columns whose entire value is PII
scan_columns:
  - Memo
  - Description
pii_patterns:
  phone_ke:   '\b(?:\+?254|0)[17]\d{8}\b'
  email:      '[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}'
  kra_pin:    '\b[AP]\d{9}[A-Z]\b'
```

### Requirements

- Python 3.10+
- pandas >= 2.0, openpyxl >= 3.1, PyYAML >= 6.0, pydantic >= 2.0
- InquirerPy >= 0.3.4, rich >= 13.0

Dev: pytest, hypothesis, black, ruff, mypy

### Development

```bash
pytest tests/           # run all tests
pytest tests/test_matching.py -v
black bsr_agent/
ruff check bsr_agent/
```

### Project Structure

```
launch_bsr.bat              Windows double-click launcher
configs/
  kenya/accounts.yaml       Kenya CO configuration
  redaction_config.yaml     PII pattern definitions

bsr_agent/
  cli.py                    CLI entry points
  wizard.py                 Interactive wizard (InquirerPy + Rich)
  config.py                 YAML config loading + Pydantic validation
  models.py                 Data models (Transaction, Account, MatchGroup...)
  ingestion.py              GL, bank, sub-ledger loaders + COA mapping
  matching.py               Exact / fuzzy / many-to-many matching
  variance.py               Balance comparison, variance classification, aging
  workpapers.py             Excel workpaper generation + tickmarks
  redact.py                 GL Name Redactor (PII stripping)
  utils.py                  Decimal/date parsing helpers

tests/
  test_config.py
  test_ingestion.py
  test_matching.py
  test_models.py
  test_variance_aging.py
```

---

*Built and maintained by Brian Thuo*
