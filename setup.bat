@echo off
rem =====================================================================
rem  FTR / TRM Transcriber - one-time setup (needs internet)
rem  Downloads ffmpeg, whisper.cpp and a speech model for offline use.
rem  Double-click this file. Safe to re-run.
rem =====================================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

call :find_python
if not defined PYCMD goto :no_python

echo Using Python: %PYCMD%
echo.
%PYCMD% "%~dp0setup_deps.py" %*
set EXITCODE=%ERRORLEVEL%
echo.
if "%EXITCODE%"=="0" (
    echo Setup finished. You can now double-click run.bat to transcribe.
) else (
    echo Setup did not complete ^(exit code %EXITCODE%^). See messages above.
)
echo.
pause
exit /b %EXITCODE%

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
echo Python 3 was not found on this computer.
echo.
echo   1. Install Python 3 from:  https://www.python.org/downloads/windows/
echo   2. On the first installer screen, tick "Add python.exe to PATH".
echo   3. Then run this setup.bat again.
echo.
pause
exit /b 1
