@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  if exist "C:\Users\Admin\AppData\Local\Programs\Python\Python312\python.exe" (
    "C:\Users\Admin\AppData\Local\Programs\Python\Python312\python.exe" -m venv .venv
  ) else (
    python -m venv .venv
  )
  if errorlevel 1 goto failed
)
set "VENV_PY=%CD%\.venv\Scripts\python.exe"
if not defined SMARTDOOR_PORT set "SMARTDOOR_PORT=8000"
set "SMARTDOOR_HOST=0.0.0.0"

echo.
echo ===== SmartDoor AIoT =====
echo ESP32-S3 tich hop tu tim SmartDoor tren mang LAN qua UDP 42100.
echo Dia chi LAN de mo dashboard tu thiet bi khac:
powershell -NoProfile -Command "Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {$_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' -and $_.InterfaceAlias -notmatch 'Loopback|vEthernet|WSL|Bluetooth'} | Select-Object -ExpandProperty IPAddress -Unique | ForEach-Object {Write-Output ('  ' + $_)}"
echo Dashboard: http://127.0.0.1:%SMARTDOOR_PORT%/
echo =========================
echo.

"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 goto failed

set SERVER_ALREADY_RUNNING=0
powershell -NoProfile -Command "try {$r=Invoke-WebRequest -UseBasicParsing ('http://127.0.0.1:' + $env:SMARTDOOR_PORT + '/api/status') -TimeoutSec 2; if($r.StatusCode -eq 200){exit 0}}catch{};exit 1" >nul 2>nul
if not errorlevel 1 set SERVER_ALREADY_RUNNING=1
if "%SERVER_ALREADY_RUNNING%"=="0" (
  start "SmartDoor AIoT Server" /D "%CD%" "%VENV_PY%" -m uvicorn app:app --host %SMARTDOOR_HOST% --port %SMARTDOOR_PORT%
  powershell -NoProfile -Command "$ok=$false; for($i=0;$i -lt 45;$i++){try{$r=Invoke-WebRequest -UseBasicParsing ('http://127.0.0.1:' + $env:SMARTDOOR_PORT + '/api/status') -TimeoutSec 1;if($r.StatusCode -eq 200){$ok=$true;break}}catch{};Start-Sleep 1};if($ok){exit 0}else{exit 1}"
  if errorlevel 1 goto failed
) else (
  echo SmartDoor server is already running.
)
start "" "http://127.0.0.1:%SMARTDOOR_PORT%/"
echo Dashboard is open. Server console is in the separate SmartDoor window.
goto done

:failed
echo.
echo SmartDoor setup/start failed. Review the error above.
pause
:done
endlocal
