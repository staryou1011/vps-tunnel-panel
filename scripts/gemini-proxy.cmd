@echo off
setlocal
set "PANEL_PYTHON=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PANEL_PYTHON%" (
    echo Set up the panel virtual environment first. 1>&2
    exit /b 2
)
"%PANEL_PYTHON%" -B "%~dp0run_cli.py" gemini %*
exit /b %ERRORLEVEL%
