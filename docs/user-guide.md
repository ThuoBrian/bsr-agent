# BSR Agent — User Guide

BSR Agent (Balance Sheet Reconciliation Agent) automates reconciliation of GL exports, bank statements, and sub-ledgers, and produces audit-ready Excel workpapers. Everything happens on your laptop; data is never sent remotely.

## Before You Start

You will need:

- The `bsr-agent` folder (ask your GRDS/MIST contact or the person who shared this tool for the folder if you do not have it)

- An internet connection for the **first run only** (to download required software, approximately 600 MB including the language model used for name detection). After that the tool works offline.

- Windows 11+

## Starting the App

1. Open the `bsr-agent` folder on your computer.

2. Double-click the file called **`run.bat`**.

   > A black window will appear. This is normal — it is setting up the tool in the background. **Do not close it.**

3. The first time you run the tool, setup may take **3 to 5 minutes** while it downloads the required software. You will see messages like:

   - *Installing uv...*

   - *Setting up Python environment...*

   - *Downloading language model...*

4. When setup is complete, the **interactive wizard will appear in the same window**. Use the arrow keys to move between options and press **Enter** to select.

5. On future runs, the app will be ready in **a few seconds**.

> **To stop the app:** close the black window, or choose Exit from the wizard menu.

---

## Using the Wizard

The wizard offers four workflows:

- **Reconcile** — Run the full reconciliation pipeline: load your GL export, bank statements, and sub-ledgers, match transactions, analyze variances, and generate Excel workpapers (lead schedule, exceptions summary, tickmark legend, sign-off sheet) in the `recon_output` folder.

- **Redact** — Automatically detect and remove people's names and vendor names from a GL export before sharing. The tool scans the file, shows you everything it found so you can uncheck false positives, and replaces each name with a consistent ID (e.g. `PRSN-001`, `VEND-002`). Redacted files, an audit log, and the generated name mapping are saved in the `redacted` folder. **Review the audit log's "Unresolved Candidates" sheet** for possible names the tool was unsure about, and reuse the saved mapping next month (via "Auto-detect + reuse a previous mapping") so the same person keeps the same ID.

- **Configure** — Set up or validate a Country Office configuration (chart of accounts, matching rules, materiality thresholds).

- **View Results** — Browse the output of previous reconciliation runs.

For step-by-step instructions with screenshots, see **`docs/training-guide.md`** inside this folder.

## Frequently Asked Questions

**Does my data get sent to the internet?** No. All processing happens on your laptop. The tool does not connect to any server when you use it (only the first-run setup downloads software, never your data).

**Where do my output files go?** Reconciliation workpapers are saved to the `recon_output` folder and redacted files to the `redacted` folder, both inside the `bsr-agent` folder.

**The black window closed with an error message. What do I do?** Make sure you have an internet connection, then try double-clicking `run.bat` again. If the problem continues, contact [researchsupport@poverty-action.org](mailto:researchsupport@poverty-action.org).

**Can I move the folder?** Yes. The tool is self-contained; you can move or copy the folder anywhere on your computer and `run.bat` will keep working.

---

## Data Classification Reminder

This tool runs entirely on your laptop, so processing data locally with it does not share data externally. However, you remain responsible for handling files according to IPA's data classification policy. Review reconciliation outputs and redacted files carefully before sharing them, and do not upload **Confidential** or **Highly Confidential** data to online tools that are not approved for it.

If you have questions, contact [researchsupport@poverty-action.org](mailto:researchsupport@poverty-action.org).
