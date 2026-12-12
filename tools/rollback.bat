@echo off
REM Go back from a newer Sapphire to this one: finds a Python and runs tools\rollback.py.
REM Stop Sapphire first (launcher Stop). Pass-through args: --status  --abort  --yes  --code-only
setlocal
set "ROOT=%~dp0.."
set "PY="
for %%P in ("%USERPROFILE%\miniconda3\envs\sapphire\python.exe" "%USERPROFILE%\Miniconda3\envs\sapphire\python.exe" "%USERPROFILE%\anaconda3\envs\sapphire\python.exe" "%LOCALAPPDATA%\miniconda3\envs\sapphire\python.exe") do (
    if not defined PY if exist %%P set "PY=%%~P"
)
if not defined PY (
    python -c "import sys" >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo Could not find Python. Open an Anaconda Prompt, "conda activate sapphire",
    echo then run:  python tools\rollback.py %*
    pause
    exit /b 2
)
cd /d "%ROOT%"
"%PY%" tools\rollback.py %*
echo.
pause
