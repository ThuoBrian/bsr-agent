@echo off
setlocal
title BSR Agent - Balance Sheet Reconciliation

echo BSR Agent - Balance Sheet Reconciliation
echo =========================================

:: ── 1. Install uv if not already present ─────────────────────────────────────
where uv >nul 2>&1
if %errorlevel% neq 0 (
    echo Installing uv ^(one-time^)...
    powershell -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    if %errorlevel% neq 0 (
        echo.
        echo ERROR: Could not install uv. Check your internet connection and try again.
        pause
        exit /b 1
    )
    :: Reload PATH so uv is available in this session
    for /f "tokens=*" %%i in ('powershell -Command "[System.Environment]::GetEnvironmentVariable(\"PATH\",\"User\")"') do set "PATH=%%i;%PATH%"
)

:: ── 2. Create virtual environment and install dependencies ────────────────────
:: Strip trailing backslash from %~dp0 before passing to --project
set "APPDIR=%~dp0"
if "%APPDIR:~-1%"=="\" set "APPDIR=%APPDIR:~0,-1%"

if not exist "%APPDIR%\.venv" (
    echo Setting up Python environment ^(one-time, this may take a minute^)...
    uv sync --python 3.12 --project "%APPDIR%"
    if %errorlevel% neq 0 (
        echo.
        echo ERROR: Could not set up Python environment.
        pause
        exit /b 1
    )
)

:: ── 3. Download and install the language model ────────────────────────────────
:: Runs every launch; it self-checks and is a no-op once the model is present.
:: When missing, it downloads ~400 MB with a progress bar.
"%APPDIR%\.venv\Scripts\python.exe" -m bsr_agent.install_model
if %errorlevel% neq 0 (
    echo.
    echo ERROR: Could not install the language model.
    pause
    exit /b 1
)

:: ── 4. Launch the wizard ──────────────────────────────────────────────────────
echo.
echo Starting BSR Agent. Close this window to exit.
echo.
if exist "%APPDIR%\.venv\Scripts\bsr.exe" (
    "%APPDIR%\.venv\Scripts\bsr.exe" wizard
) else (
    "%APPDIR%\.venv\Scripts\python.exe" -m bsr_agent wizard
)

if errorlevel 1 (
    echo.
    echo BSR Agent exited with an error. See above for details.
    pause
)

endlocal
