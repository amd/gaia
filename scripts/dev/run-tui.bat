@echo off
REM Run this checkout's terminal UI. PATH also exposes the gaia-agent compatibility shim.
REM Set GAIA_GAIACPP_PATH to an absolute path to use a local native build.
setlocal
set REPO=%~dp0..\..\
set PYTHONPATH=%REPO%src;%REPO%hub\agents\gaia\python
set PATH=%REPO%scripts\dev\bin;%PATH%
cd /d "%REPO%"
if not exist "%REPO%tui\bin\gaia-cli.exe" (
  echo Terminal UI not built. Run:
  echo     cd tui ^&^& go build -o bin/gaia-cli.exe ./cmd/gaia
  exit /b 1
)
"%REPO%tui\bin\gaia-cli.exe" %*
