@echo off
REM ======================================================================
REM  build_windows_stage_only.bat  -  Stages the app WITHOUT building the
REM  Inno Setup installer. Output is a runnable folder at:
REM      Installers\_stage\
REM
REM  Run this on a WINDOWS PC, in the project folder. Needs:
REM    - Python 3.11+ (python.org, "Add to PATH")
REM    - the face model downloaded once: run the app once so
REM      %USERPROFILE%\.insightface\models\buffalo_l exists
REM ======================================================================
setlocal enableextensions
cd /d "%~dp0"
set /p VERSION=<VERSION
set STAGE=Installers\_stage

echo ==> Staging Super Search Desktop %VERSION% for Windows (no installer)

if not exist .venv\Scripts\python.exe (
  echo ==> Creating virtual environment...
  python -m venv .venv || py -m venv .venv || goto :fail
)
echo ==> Installing/updating dependencies...
.venv\Scripts\python -m pip install --upgrade pip -q || goto :fail
.venv\Scripts\python -m pip install -r requirements_desktop.txt -q || goto :fail

set VPY=.venv\Scripts\python.exe

REM Resolve Python base prefix (for bundling the runtime)
for /f "delims=" %%i in ('%VPY% -c "import sys;print(sys.base_prefix)"') do set CPY=%%i

REM Resolve site-packages path (avoid single-quote issues in for-loop by using a temp file)
%VPY% -c "import sysconfig; print(sysconfig.get_paths()['purelib'])" > "%TEMP%\ss_sp.txt" 2>&1 || goto :fail
set /p SP=<"%TEMP%\ss_sp.txt"
del "%TEMP%\ss_sp.txt" >nul 2>nul

set IF=%USERPROFILE%\.insightface\models\buffalo_l
if not exist "%IF%" ( echo ERROR: face model not found at %IF% - run the app once. & goto :fail )

echo ==> Icon
%VPY% -c "from PIL import Image; Image.open('webui/logo.png').convert('RGBA').save('packaging/icon.ico', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])" || goto :fail

echo ==> Staging app files
if exist "%STAGE%" rmdir /s /q "%STAGE%"
if not exist "Installers" mkdir "Installers"
mkdir "%STAGE%\app" "%STAGE%\runtime"
robocopy . "%STAGE%\app" /E /NFL /NDL /NJH /NJS /XD .venv .git .claude .appwindow Installers packaging cache __pycache__ inputs output bin temp_frames temp_annotated "Mac Exif Tools" /XF *.db *.db-wal *.db-shm *.log app_state.json session.json *.zip *.command *.sh build_windows.bat build_windows_stage_only.bat .env README.txt "Player Recognition Model V1.joblib" "Player Recognition Model V2.joblib" "Player Recognition Model V3*.joblib" "Correction Model V*.joblib" face_corrections.npz >nul
if errorlevel 8 goto :fail
copy /y .env.template "%STAGE%\app\.env.template" >nul
powershell -NoProfile -Command "(Get-Content .env.template) -replace '^GEMINI_API_KEYS=.*','GEMINI_API_KEYS=' | Set-Content '%STAGE%\app\.env'"

echo ==> Bundling Python runtime + libraries (this takes a few minutes)
robocopy "%CPY%" "%STAGE%\runtime\cpython" /E /NFL /NDL /NJH /NJS /XD __pycache__ >nul
if errorlevel 8 goto :fail
robocopy "%SP%" "%STAGE%\runtime\site-packages" /E /NFL /NDL /NJH /NJS /XD __pycache__ pip >nul
if errorlevel 8 goto :fail
robocopy "%IF%" "%STAGE%\app\models\insightface\models\buffalo_l" /E /NFL /NDL /NJH /NJS >nul
if errorlevel 8 goto :fail
copy /y packaging\launcher.vbs "%STAGE%\launcher.vbs" >nul
copy /y packaging\icon.ico "%STAGE%\app\icon.ico" >nul 2>nul

echo.
echo DONE  -^>  %STAGE%\
echo Run the app with:  wscript "%STAGE%\launcher.vbs"
exit /b 0

:fail
echo.
echo BUILD FAILED
exit /b 1
