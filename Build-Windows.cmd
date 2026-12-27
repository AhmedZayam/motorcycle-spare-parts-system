@echo off
setlocal
cd /d "%~dp0"
if exist "dist\MotorcycleSpareParts" goto exists
if exist "installer_output\MotorcycleSpareParts_Setup.exe" goto exists
if not exist ".shop-env\Scripts\python.exe" (
  python -m venv .shop-env
  if errorlevel 1 goto failed
)
set "PY=.shop-env\Scripts\python.exe"
"%PY%" -m pip install -r requirements-build.txt
if errorlevel 1 goto failed
"%PY%" -c "from app.runtime_paths import _validate_clean_template,template_database_path; _validate_clean_template(template_database_path())"
if errorlevel 1 goto failed
"%PY%" -m PyInstaller MSPS_Collective.spec
if errorlevel 1 goto failed
if not exist "dist\MotorcycleSpareParts\MotorcycleSpareParts.exe" goto failed
"%PY%" -c "from pathlib import Path; from app.runtime_paths import _validate_clean_template,template_database_path; d=Path('dist/MotorcycleSpareParts/_internal'); t=d/'database'/template_database_path().name; _validate_clean_template(t); assert t.read_bytes()==template_database_path().read_bytes(); assert (d/'app/fonts/Jameel.ttf').is_file()"
if errorlevel 1 goto failed
echo Standalone application created. Now building installer.
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File ".\Build_MSPS_Installer.ps1"
if errorlevel 1 goto failed
explorer.exe "%CD%\installer_output"
pause
exit /b 0
:exists
echo Existing output found. Extract into a fresh folder to build again.
:failed
echo Build stopped. Review errors above.
pause
exit /b 1
