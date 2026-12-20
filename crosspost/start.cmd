@echo off
rem Starts Crosspost and opens it in the browser. A second start just opens the running one.
cd /d "%~dp0.."
python -m crosspost %*
if errorlevel 1 pause
