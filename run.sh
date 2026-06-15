#!/usr/bin/env bash
set -euo pipefail

# BSR Agent - Balance Sheet Reconciliation (macOS/Linux launcher)

APPDIR="$(cd "$(dirname "$0")" && pwd)"

echo "BSR Agent - Balance Sheet Reconciliation"
echo "========================================="

# ── 1. Install uv if not already present ─────────────────────────────────────
if ! command -v uv &>/dev/null; then
    echo "Installing uv (one-time)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    if [ $? -ne 0 ]; then
        echo ""
        echo "ERROR: Could not install uv. Check your internet connection and try again."
        exit 1
    fi
    # Reload PATH so uv is available in this session
    export PATH="$HOME/.local/bin:$PATH"
fi

# ── 2. Create virtual environment and install dependencies ────────────────────
if [ ! -d "$APPDIR/.venv" ]; then
    echo "Setting up Python environment (one-time, this may take a minute)..."
    uv sync --python 3.12 --project "$APPDIR"
    if [ $? -ne 0 ]; then
        echo ""
        echo "ERROR: Could not set up Python environment."
        exit 1
    fi
fi

# ── 3. Download and install the language model ────────────────────────────────
# Runs every launch; it self-checks and is a no-op once the model is present.
# When missing, it downloads ~400 MB with a progress bar.
"$APPDIR/.venv/bin/python" -m bsr_agent.install_model
if [ $? -ne 0 ]; then
    echo ""
    echo "ERROR: Could not install the language model."
    exit 1
fi

# ── 4. Launch the wizard ──────────────────────────────────────────────────────
echo ""
echo "Starting BSR Agent. Press Ctrl+C to exit."
echo ""

if [ -f "$APPDIR/.venv/bin/bsr" ]; then
    "$APPDIR/.venv/bin/bsr" wizard
else
    "$APPDIR/.venv/bin/python" -m bsr_agent wizard
fi

if [ $? -ne 0 ]; then
    echo ""
    echo "BSR Agent exited with an error. See above for details."
fi