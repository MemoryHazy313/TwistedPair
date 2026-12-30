@echo off
rem Launcher: runs TwistedPair from this folder's virtual environment.
rem   twistedpair            the terminal UI
rem   twistedpair status     any CLI command (see app\twistedpair\__main__.py)
setlocal
set "PYTHONPATH=%~dp0app"
rem Python looks for its modules in the current folder first: ours, not the one this was typed in
cd /d "%~dp0app"

rem The UI is drawn for Windows Terminal. Started from anywhere else (the Run
rem dialog, Explorer, a classic console window), hand over to `open`, which
rem focuses an open UI or opens one in Windows Terminal where it was last time.
rem CLI commands run wherever they were typed.
if not defined WT_SESSION (
    if "%~1"=="" goto :reopen
    if /i "%~1"=="ui" goto :reopen
)
goto :run

:reopen
start "" "%~dp0.venv\Scripts\pythonw.exe" -m twistedpair open
exit /b

:run
if "%~1"=="" title TwistedPair
if /i "%~1"=="ui" title TwistedPair
"%~dp0.venv\Scripts\python.exe" -m twistedpair %*
