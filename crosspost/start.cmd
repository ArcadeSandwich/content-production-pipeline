@echo off
rem Starts Crosspost and opens it in the browser. A second start just opens the running one.
rem It looks for a Python that has what the program needs, and installs nothing by itself.
setlocal
cd /d "%~dp0.."
set "NEEDS=import flask, cryptography"
set "PY="
if defined CROSSPOST_PYTHON (
    "%CROSSPOST_PYTHON%" -c "%NEEDS%" >nul 2>&1 && set "PY="%CROSSPOST_PYTHON%""
)
if not defined PY if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "%NEEDS%" >nul 2>&1 && set "PY=".venv\Scripts\python.exe""
)
if not defined PY (
    py -3 -c "%NEEDS%" >nul 2>&1 && set "PY=py -3"
)
if not defined PY (
    python -c "%NEEDS%" >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo Crosspost needs Python 3 with Flask and cryptography, and no Python on this computer has them.
    echo Install them with: python -m pip install -r requirements.txt
    pause
    exit /b 1
)
%PY% -m crosspost %*
if errorlevel 1 pause
