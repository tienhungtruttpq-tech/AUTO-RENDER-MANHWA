@echo off
REM Convenience wrapper: activates the venv and runs the pipeline.
REM Forwards all arguments to pipeline.py.
REM
REM Examples:
REM   run.bat .\my_project
REM   run.bat .\my_project --clean
REM   run.bat --detect-encoder

setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [run] .venv missing. Run install.ps1 first. 1>&2
    exit /b 1
)

".venv\Scripts\python.exe" pipeline.py %*
