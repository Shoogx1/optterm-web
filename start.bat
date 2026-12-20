@echo off
rem optterm: one-command launch for Windows. Double-click, or run "start.bat seed" / "start.bat check-config".
setlocal
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
if not exist ".venv\Scripts\python.exe" (
  echo Setting up optterm ^(first run only^)...
  %PY% -m venv .venv || goto :nopython
)
".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 11))" || goto :nopython
if not exist ".venv\.installed" (
  ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
  ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || goto :failed
  type nul > ".venv\.installed"
)
if "%~1"=="" (".venv\Scripts\python.exe" -m optterm_server start) else (".venv\Scripts\python.exe" -m optterm_server %*)
goto :end
:nopython
echo optterm needs Python 3.11 or newer: https://www.python.org/downloads/
echo When installing, tick "Add python.exe to PATH". Then delete the .venv folder and run start.bat again.
goto :end
:failed
echo Installing optterm's Python packages failed. Check your internet connection and try again.
:end
pause
