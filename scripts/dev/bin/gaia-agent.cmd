@echo off
REM Run the checkout's Python compatibility launcher for gaiacpp.
REM Set GAIA_GAIACPP_PATH to an absolute path to use a local native build.
setlocal
set REPO=%~dp0..\..\..
set PYTHONPATH=%REPO%\src;%REPO%\hub\agents\gaia\python
if "%GAIA_DEV_PYTHON%"=="" set GAIA_DEV_PYTHON=python
"%GAIA_DEV_PYTHON%" -m gaiapy %*
