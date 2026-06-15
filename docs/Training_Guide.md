# BSR Agent — Finance Team Training Guide

**Balance Sheet Reconciliation Tool | Built by Brian Thuo**

This guide walks you through running a monthly balance sheet reconciliation using the BSR Agent. No technical background is required.

---

## What Does This Tool Do?

The BSR Agent reads your GL export, bank statements, and sub-ledgers, then automatically:

- Matches GL transactions against bank and sub-ledger records
- Flags variances that exceed your materiality thresholds
- Identifies unmatched items and sorts them by age (0–30 days, 31–60, 61–90, 90+)
- Produces ready-to-review Excel workpapers for sign-off

**You provide the files. The tool does the matching and generates the workpapers.**

---

## What You Need Before Starting

Gather these files for the period you are reconciling:

| File | Format | Required? |
|------|--------|-----------|
| GL export (redacted — no staff names) | `.xlsx` | Yes |
| Bank statement(s) | `.csv` or `.xlsx` | Recommended |
| Accounts Payable sub-ledger | `.xlsx` | If applicable |
| Accounts Receivable sub-ledger | `.xlsx` | If applicable |

> **Important:** The GL export must be the **redacted** version — staff names replaced with IDs. If you have not redacted it yet, use the **Redact** workflow first (see [Redacting PII](#4-redacting-pii-from-a-gl-export)).

Your IT team or country focal point will have set up the configuration file for your country office. You do not need to create or edit it.

---

## 1. Launching the Tool

**On Windows:**

1. Open the `Finance_Agent_Tool` project folder.
2. Double-click **`launch_bsr.bat`**.
3. A window opens with the BSR Agent main menu.

> To make this easier to find, right-click `launch_bsr.bat`, select **Create Shortcut**, and move the shortcut to your Desktop.

You will see a menu like this:

```
? What would you like to do?
  > Reconcile
    Redact
    Configure
    View Results
    Quit
```

Use the **arrow keys** to move up and down. Press **Enter** to select.

---

## 2. Running a Monthly Reconciliation

Select **Reconcile** from the main menu. The wizard walks you through seven steps.

### Step 1 — Select your GL export file

The tool looks for `.xlsx` files in the current folder and shows a list. Use the arrow keys to highlight your GL file and press **Enter**.

If your file is in a different folder, choose **Other file...** and type the full path.

### Step 2 — Select bank statement files

When asked *"Do you have bank statement files to include?"*, press **Enter** to confirm **Yes**.

The tool shows any `.csv` or `.xlsx` files it found that look like bank statements. Press **Space** to tick each one, then **Enter** to confirm.

If no files are listed automatically, choose to add them manually and type the file path.

### Step 3 — Select sub-ledger files (optional)

When asked about sub-ledgers (AP, AR, Fixed Assets, Inventory), select **Yes** if you have them for this period, or **No** to skip.

If yes, choose the sub-ledger type (e.g. Accounts Payable), then select the file.

### Step 4 — Select your configuration

The tool detects configuration folders automatically. Select your country office (e.g. `configs/kenya`) and press **Enter**.

### Step 5 — Confirm the period

The tool guesses the reconciliation period from your filename (e.g. `2026-01`). If correct, press **Enter** to accept. Otherwise, type the correct period in `YYYY-MM` format.

### Step 6 — Review the summary

A summary shows everything you selected:

```
GL File          kenya_gl_jan2026_redacted.xlsx
Bank Statements  2 file(s)
Sub-ledgers      None
Config           configs/kenya
Period           2026-01
Output           ./recon_output
```

Check this carefully. Then choose one of:

- **Yes, run reconciliation** — starts the full run
- **Dry run (validate only)** — checks your files for errors without producing output. Useful as a first check.
- **Cancel** — goes back to the main menu

### Step 7 — Pre-flight checks

Before the pipeline starts, the tool verifies:

- Your GL file is not locked (e.g. open in Excel)
- Bank files are readable
- The configuration file is valid
- The output folder can be written to

Each item shows **OK** in green or an error in red. If anything fails, close any open Excel files and try again.

### While it runs

The tool shows a progress bar during matching:

```
Matching 3/9 — Cash USD...  ████████░░░░  3/9  0:00:14
```

This is the slowest step and may take a minute or two depending on the number of transactions.

### When it finishes

A summary appears:

```
Reconciliation Complete!
  Output directory:    ./recon_output/KE_2026-01
  Accounts reconciled: 9
  Total transactions:  2,430
  Total match groups:  1,050
  Material variances:  2
  Exceptions:          7
```

You will then be asked: **"Open output folder?"** — press **Enter** to open the results in Windows Explorer.

---

## 3. Reviewing Your Output Files

Open the output folder (`recon_output/KE_2026-01/` or similar). You will find four Excel files:

### `lead_schedule.xlsx` — Start Here

The main summary workpaper. One row per reconciling account, showing:

| Column | What it means |
|--------|---------------|
| GL Balance | Closing balance per the GL |
| Bank Balance | Closing balance per the bank statement |
| GL vs Bank Variance | Difference between the two |
| Material? | YES if the variance exceeds your threshold |
| Match Rate | % of transactions successfully matched |
| Exceptions | Count of items flagged for review |
| Status | reconciled / needs review / unreconciled |

Accounts with **Material? = YES** or **Status = needs review** require your attention first.

### `exceptions_summary.xlsx` — Items Needing Follow-Up

Lists every flagged item in detail:

| Column | What it means |
|--------|---------------|
| Account | Which account the exception belongs to |
| Type | Why it was flagged (e.g. timing difference, missing entry) |
| Amount | Value of the unmatched or variance item |
| Days Outstanding | How long the item has been unresolved |
| Aging Bucket | 0–30 / 31–60 / 61–90 / 90–180 / 180+ days |
| Priority | critical / high / medium / low |

Sort by **Priority** (critical first) and **Days Outstanding** (oldest first) to work through items.

### `signoff_sheet.xlsx` — Sign-Off Workflow

Contains three rows for **Preparer**, **Reviewer**, and **Approver**. Fill in your name, date, and any comments, then route to your reviewer as per your office's process.

### `tickmark_legend.xlsx` — Reference

Explains the tickmark symbols used in workpapers (e.g. a tick mark means exact match, a tilde means fuzzy match). Keep this open while reviewing detail sheets.

---

## 4. Redacting PII from a GL Export

Before reconciling, all staff names and personally identifiable information must be removed from the GL export. Use the **Redact** workflow:

1. From the main menu, select **Redact**.
2. Select your raw GL export file.
3. Choose how names are detected:
   - **Auto-detect names and vendors (recommended)** — the tool scans the file with a language model and finds people's names and vendor/organization names automatically. No mapping file needed.
   - **Auto-detect + reuse a previous mapping** — same as above, but the tool first loads last month's generated mapping so the same person or vendor keeps the same ID across months. Use this from your second month onward.
   - **Basic Title Case scan** — a simpler fallback that works without the language model.
4. Review the detected names and **uncheck any false positives** (e.g. place names or project names) before proceeding.
5. Confirm the unresolved threshold (default 5% — if more than 5% of cells still contain possible names after redaction, the tool will warn you before writing output).
6. The tool produces:
   - A redacted GL file (safe to use in reconciliation)
   - An audit log of all substitutions made, including a sheet of possible names it was unsure about
   - A generated mapping file (`*_generated_mapping.xlsx`) — **keep this** and reuse it next month

Review the Unresolved Candidates sheet in the audit log; if real names appear there, lower the detection confidence or add them to your saved mapping and re-run.

---

## 5. Common Issues and What To Do

### "GL file — cannot be read. Is it open in Excel?"

Close the GL file in Excel and click **Yes, run reconciliation** again. Windows locks files that are open in another application.

### "Config invalid"

Your `accounts.yaml` configuration file has an error. Contact your IT team or country focal point — do not edit the file yourself.

### The tool shows "Something went wrong"

Read the message on screen. You will be asked whether to save the error details to `bsr_error.log`. Select **Yes**, then email that file to your support contact (see [Getting Help](#getting-help)) along with a description of what you were doing.

### The output folder is empty or files are missing

This usually means the reconciliation was interrupted. Check for any error messages in the window, close any open Excel files, and re-run.

### Match rate is lower than expected (e.g. below 80%)

This is not an error — it means many transactions could not be automatically matched. Open `exceptions_summary.xlsx` and review the unmatched items. Common causes:
- Bank statement missing transactions for the period
- Reference numbers differ between GL and bank (speak to your IT team about updating the matching rules)
- Transactions are in the wrong period

---

## 6. Keyboard Reference

| Key | What it does |
|-----|-------------|
| Arrow Up / Arrow Down | Move through a menu |
| Enter | Confirm a selection |
| Space | Tick / untick a checkbox item |
| Tab | Autocomplete a file path |
| Ctrl + C | Cancel and exit at any point |

---

## Getting Help

| Issue | Who to contact |
|-------|---------------|
| Cannot launch the tool | IT support — `bthuo@poverty-action.org` |
| Configuration errors | Your country IT focal point |
| Unexpected results or match issues | Your supervisor or the Finance Systems team |
| Tool crashes with an error | Save `bsr_error.log` and email it to `bthuo@poverty-action.org` |

Include in your email: your country office, the reconciliation period, and what you were doing when the problem occurred.

---

## Quick Reference Card

```
1. Double-click launch_bsr.bat
2. Select Reconcile
3. Pick GL file  →  bank statements  →  sub-ledgers (if any)  →  config  →  period
4. Review summary  →  Run
5. Watch pre-flight checks and progress bar
6. Open output folder when prompted
7. Review lead_schedule.xlsx  →  exceptions_summary.xlsx
8. Complete signoff_sheet.xlsx and route for review
```

---

*BSR Agent v1.1.0 | Built by Brian Thuo | Last updated: June 2026*
