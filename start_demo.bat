@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title Magic Link Demo

echo === Magic Link Demo ===

where python >nul 2>nul
if errorlevel 1 (
  echo [LOI] Chua cai Python 3.11+. Chay: winget install Python.Python.3.12
  echo       roi mo lai file nay.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/4] Tao moi truong Python rieng...
  python -m venv .venv || goto :fail
)
set "PY=.venv\Scripts\python.exe"

if not exist ".venv\.deps_ok" (
  echo [2/4] Cai thu vien...
  "%PY%" -m pip install --upgrade pip >nul
  "%PY%" -m pip install -r requirements.txt || goto :fail
  echo ok> ".venv\.deps_ok"
)

set "OLLAMA=ollama"
where ollama >nul 2>nul
if errorlevel 1 (
  if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
    set "OLLAMA=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
  ) else (
    set "OLLAMA="
    call :shared_ollama
  )
)

rem Ollama rieng cho embedding bge-m3 (cong 11435, mo hinh nam trong models\ollama).
if exist "scripts\start_embed_ollama.ps1" (
  %PY% -c "import urllib.request as u;u.urlopen('http://127.0.0.1:11435/api/tags',timeout=3)" >nul 2>nul
  if errorlevel 1 (
    echo Bat Ollama embedding bge-m3 ...
    powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\start_embed_ollama.ps1" >nul
    %PY% -c "import json,urllib.request as u;m=[x['name'] for x in json.load(u.urlopen('http://127.0.0.1:11435/api/tags',timeout=5))['models']];raise SystemExit(0 if any(n.startswith('bge-m3') for n in m) else 1)" >nul 2>nul
    if errorlevel 1 powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\start_embed_ollama.ps1" -Pull
  )
)

rem Mo hinh lay tu config.toml; chi tai neu may chua co.
if defined OLLAMA (
  for /f "usebackq delims=" %%m in (`%PY% -c "import tomllib;a=tomllib.load(open('config.toml','rb'))['ai'];print(a['chat_model']);print(a['embed_model'])"`) do call :ensure_model "%%m"
)

for /f %%p in ('%PY% -c "import tomllib;print(tomllib.load(open('config.toml','rb'))['server']['port'])"') do set "PORT=%%p"
echo [4/4] Khoi dong ung dung tai http://localhost:%PORT%
start "" "http://localhost:%PORT%"
"%PY%" -m app.main
pause
exit /b 0

rem Dung chung Ollama portable cua du an VOV_AI (mo hinh nam trong I:\VOV_AI\models).
:shared_ollama
set "SHARED=I:\VOV_AI\scripts\start_ollama.ps1"
if not exist "%SHARED%" (
  echo [CANH BAO] Khong tim thay Ollama. Ung dung van chay nhung chua boc tach duoc bang AI.
  exit /b 0
)
%PY% -c "import urllib.request as u;u.urlopen('http://127.0.0.1:11434/api/tags',timeout=3)" >nul 2>nul
if errorlevel 1 (
  echo Bat Ollama dung chung tu I:\VOV_AI ...
  powershell -NoProfile -ExecutionPolicy Bypass -File "%SHARED%" >nul
  timeout /t 6 /nobreak >nul
) else (
  echo Ollama dung chung (VOV_AI^) dang chay.
)
exit /b 0

:ensure_model
"%OLLAMA%" list 2>nul | findstr /b /c:"%~1" >nul
if errorlevel 1 (
  echo [3/4] Tai mo hinh AI %~1 (lan dau, vai GB^)...
  "%OLLAMA%" pull %~1
)
exit /b 0

:fail
echo.
echo [LOI] Cai dat that bai. Xem thong bao phia tren.
pause
exit /b 1
