"""
Download and install the spaCy NER language model with a progress bar.

The ~400 MB ``en_core_web_lg`` model is intentionally not a `uv sync`
dependency (see pyproject.toml). This module fetches the wheel from the spaCy
release page, showing a rich progress bar (size / % / speed / ETA), then
installs it into the current environment with ``uv pip install``.

Runnable as a module::

    python -m bsr_agent.install_model

It is idempotent: if the model is already importable it prints a notice and
exits 0, so run.bat / run.sh can call it on every launch.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

# MODEL_NAME must match bsr_agent.ner._MODEL_NAME (the importable package name).
MODEL_NAME = "en_core_web_lg"
MODEL_VERSION = "3.8.0"
MODEL_WHEEL_URL = (
    "https://github.com/explosion/spacy-models/releases/download/"
    f"{MODEL_NAME}-{MODEL_VERSION}/{MODEL_NAME}-{MODEL_VERSION}-py3-none-any.whl"
)

_CHUNK_SIZE = 256 * 1024  # 256 KB
_console = Console()


def is_model_installed() -> bool:
    """Cheap check that the model package is importable (no model load)."""
    return importlib.util.find_spec(MODEL_NAME) is not None


def _download(url: str, dest: Path) -> None:
    """Download ``url`` to ``dest`` rendering a rich progress bar."""
    request = urllib.request.Request(url, headers={"User-Agent": "bsr-agent-installer"})
    # urllib follows GitHub's redirect to the CDN automatically.
    with urllib.request.urlopen(request) as response:  # noqa: S310 (trusted URL)
        total = int(response.headers.get("Content-Length", 0)) or None
        with Progress(
            TextColumn("[bold blue]{task.description}"),
            BarColumn(),
            "[progress.percentage]{task.percentage:>3.0f}%",
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=_console,
        ) as progress:
            task = progress.add_task("Downloading language model", total=total)
            with dest.open("wb") as out:
                while chunk := response.read(_CHUNK_SIZE):
                    out.write(chunk)
                    progress.update(task, advance=len(chunk))


def _install(wheel: Path) -> None:
    """Install the downloaded wheel into the current environment via uv."""
    # --no-deps is safe: spacy (the model's only dependency) is already present
    # from `uv sync`. sys.executable is this venv's python, so the model lands
    # in the right place. `uv` is on PATH (run.bat / run.sh ensure it).
    subprocess.run(
        ["uv", "pip", "install", "--python", sys.executable, "--no-deps", str(wheel)],
        check=True,
    )


def install_model() -> int:
    """Ensure the NER model is installed. Returns a process exit code."""
    if is_model_installed():
        _console.print(f"[green]Language model ({MODEL_NAME}) already installed.[/green]")
        return 0

    _console.print(f"Installing language model [bold]{MODEL_NAME}[/bold] (~400 MB, one-time)...")
    try:
        with tempfile.TemporaryDirectory(prefix="bsr-model-") as tmp:
            wheel = Path(tmp) / f"{MODEL_NAME}-{MODEL_VERSION}-py3-none-any.whl"
            _download(MODEL_WHEEL_URL, wheel)
            _console.print("Download complete. Installing...")
            _install(wheel)
    except (OSError, urllib.error.URLError) as exc:
        _console.print(f"[red]ERROR: Could not download the language model: {exc}[/red]")
        _console.print("Check your internet connection and try again.")
        return 1
    except subprocess.CalledProcessError as exc:
        _console.print(f"[red]ERROR: Could not install the language model (exit {exc.returncode}).[/red]")
        return 1

    _console.print(f"[green]Language model ({MODEL_NAME}) installed successfully.[/green]")
    return 0


if __name__ == "__main__":
    sys.exit(install_model())
