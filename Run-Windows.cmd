@echo off
setlocal
cd /d "%~dp0"
if not exist ".shop-env\Scripts\python.exe" (
  python -m venv .shop-env
  if errorlevel 1 goto failed
)
set "PY=.shop-env\Scripts\python.exe"
"%PY%" -c "import tkinter, cryptography, reportlab, PIL, app.collective_desktop" 2>nul
if errorlevel 1 (
  "%PY%" -m pip install -r requirements.txt
  if errorlevel 1 goto failed
)
"%PY%" Start.py
if errorlevel 1 goto failed
exit /b 0
:failed
echo Please check the errors above. Use 64-bit Python 3.12 with Tcl/Tk enabled.
pause
exit /b 1
