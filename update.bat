@echo off
rem =====================================================================
rem  FTR / TRM Transcriber - update to the latest version (needs internet)
rem  Close the transcriber window, then double-click this file.
rem  Your speech engine, models and settings are kept.
rem =====================================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

call :find_python
if not defined PYCMD goto :no_python

rem The update may replace this very file, and cmd re-reads a .bat from disk
rem line by line. Keeping run + pause + exit on ONE line means cmd never reads
rem the (possibly new) file again after the update.
%PYCMD% "%~dp0update_app.py" %* & echo. & pause & exit /b

:find_python
set PYCMD=
where py >nul 2>nul && (
    py -3 -c "import sys" >nul 2>nul && set "PYCMD=py -3"
)
if not defined PYCMD (
    where python >nul 2>nul && set "PYCMD=python"
)
goto :eof

:no_python
echo.
echo Python 3 was not found on this computer. Run setup.bat first.
echo.
pause
exit /b 1
