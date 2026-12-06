@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  python -m venv .venv
  if errorlevel 1 goto :failed
)
.venv\Scripts\python.exe -c "import customtkinter, pyatv, pyaudiowpatch, pycaw, pystray, PIL" >nul 2>&1
if errorlevel 1 (
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 goto :failed
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0src\main.py"
exit /b 0

:failed
echo.
echo AirRelay could not prepare its Python environment.
pause
exit /b 1
