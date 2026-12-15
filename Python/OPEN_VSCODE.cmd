@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Project Python environment is missing.
  pause
  exit /b 1
)
set "PATH=%~dp0.venv\Scripts;%PATH%"
set "VIRTUAL_ENV=%~dp0.venv"
call code --new-window "%~dp0"
