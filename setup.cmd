@echo off
rem One-step setup of TwistedPair (see tools\setup.ps1). Safe to run again.
rem ExecutionPolicy Bypass applies to this one script run only.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\setup.ps1" %*
if errorlevel 1 pause
