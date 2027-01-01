@echo off
rem Start Updraft (needs Ollama running). Ctrl+Alt+Space shows the bar, hold F8 to talk.
cd /d "%~dp0.."
where pyw >nul 2>&1
if %errorlevel%==0 (
  start "" pyw -3.12 -m updraft %*
) else (
  start "Updraft" /min py -3.12 -m updraft %*
)
