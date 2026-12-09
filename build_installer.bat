@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set APPVER=1.0.0

echo.
echo ===== UBT Token Widget : Setup.exe build =====
echo.

echo [1/4] Installing Python packages...
python -m pip install -r requirements.txt pyinstaller -q
if errorlevel 1 goto :err

echo [2/4] Building hook helper (PyInstaller)...
python -m PyInstaller --noconfirm --clean --onedir --console --name ubt-hook --distpath dist_hook --workpath build_hook --specpath build_hook hook.py
if errorlevel 1 goto :err

echo [3/4] Building app (PyInstaller)...
python -m PyInstaller --noconfirm --clean --onedir --windowed --name UBTTokenWidget --icon icon.ico ^
  --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets ^
  --exclude-module PySide6.Qt3DCore --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml ^
  --exclude-module PySide6.QtMultimedia --exclude-module PySide6.QtCharts widget.py
if errorlevel 1 goto :err

echo [4/4] Making installer (Inno Setup)...
set ISCC=
for %%P in ("%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe") do if exist %%P set ISCC=%%~P
if not defined ISCC (
  echo Inno Setup not found. Installing with winget...
  winget install --id JRSoftware.InnoSetup -e --silent --accept-package-agreements --accept-source-agreements
  for %%P in ("%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe") do if exist %%P set ISCC=%%~P
)
if not defined ISCC (
  echo Inno Setup install failed. Install it from https://jrsoftware.org/isdl.php and run this file again.
  goto :err
)
"%ISCC%" /DAppVersion=%APPVER% installer.iss
if errorlevel 1 goto :err

echo.
echo ===== DONE =====
echo Installer: %~dp0installer_out\AI-Token-Monitoring-Setup.exe
start "" "%~dp0installer_out"
pause
exit /b 0

:err
echo.
echo ***** BUILD FAILED. Copy the messages above and send them to Claude. *****
pause
exit /b 1
