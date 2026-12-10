@echo off
rem SPDX-License-Identifier: AGPL-3.0-or-later
rem The release files in one run (docs/release-checklist.md, F): python -m k2c release, every argument passed on.
cd /d "%~dp0"
set "K2C_PY=%LOCALAPPDATA%\k2c\venv\Scripts\python.exe"
if not exist "%K2C_PY%" set "K2C_PY=py.exe"
"%K2C_PY%" -m k2c release %*
set "K2C_EXIT=%ERRORLEVEL%"
rem Started by a double click (no arguments): keep the window open to read the result.
if "%~1"=="" pause
exit /b %K2C_EXIT%
