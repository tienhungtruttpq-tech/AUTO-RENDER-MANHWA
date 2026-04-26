@echo off
REM Launch the Tkinter GUI on Windows. Activates .venv first.

setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [gui] .venv missing. Run install.ps1 first. 1>&2
    exit /b 1
)

REM pythonw.exe runs without an attached console window.
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" gui.py
) else (
    ".venv\Scripts\python.exe" gui.py
)
