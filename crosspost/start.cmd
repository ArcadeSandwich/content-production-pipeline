@echo off
rem Starts Crosspost and opens it in the browser. A second start just opens the running one.
rem It looks for a Python that has what the program needs, and installs nothing by itself.
rem No parenthesised blocks here: a bracket in a path, as in "Program Files (x86)", would break them.
setlocal EnableExtensions
cd /d "%~dp0.."
set "NEEDS=import flask, cryptography"
set "PY="
set "PYARGS="
if not defined CROSSPOST_PYTHON goto venv
"%CROSSPOST_PYTHON%" -c "%NEEDS%" >nul 2>&1
if errorlevel 1 goto venv
set "PY=%CROSSPOST_PYTHON%"
goto run
:venv
if not exist ".venv\Scripts\python.exe" goto launcher
".venv\Scripts\python.exe" -c "%NEEDS%" >nul 2>&1
if errorlevel 1 goto launcher
set "PY=%CD%\.venv\Scripts\python.exe"
goto run
:launcher
py -3 -c "%NEEDS%" >nul 2>&1
if errorlevel 1 goto plain
set "PY=py"
set "PYARGS=-3"
goto run
:plain
python -c "%NEEDS%" >nul 2>&1
if errorlevel 1 goto none
set "PY=python"
goto run
:none
echo Crosspost needs Python 3 with Flask and cryptography, and no Python on this computer has them.
echo Install them with: python -m pip install -r requirements.txt
pause
exit /b 1
:run
"%PY%" %PYARGS% -m crosspost %*
if errorlevel 1 pause
