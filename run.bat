@echo off
rem =====================================================================
rem  FTR / TRM Transcriber - launch the drag-and-drop app (offline)
rem  Double-click this file to open the transcriber window.
rem =====================================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem Prefer the windowed launcher so no console box lingers behind the app.
call :find_python
if not defined PYCMD goto :no_python

if not exist "%~dp0.setup_complete.json" (
    echo First run detected - launching one-time setup...
    echo.
    call "%~dp0setup.bat"
)

start "" %PYCMD% "%~dp0trm_stt_app.py"
exit /b 0

:find_python
set PYCMD=
where pyw >nul 2>nul && set "PYCMD=pyw -3"
if not defined PYCMD (
    where pythonw >nul 2>nul && set "PYCMD=pythonw"
)
if not defined PYCMD (
    where py >nul 2>nul && set "PYCMD=py -3"
)
if not defined PYCMD (
    where python >nul 2>nul && set "PYCMD=python"
)
goto :eof

:no_python
echo Python 3 was not found. Run setup.bat first ^(it explains how to install Python^).
pause
exit /b 1
