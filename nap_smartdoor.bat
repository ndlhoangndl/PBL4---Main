@echo off
setlocal
cd /d "%~dp0"

set "SMARTDOOR_CLI=%~dp0.build\arduino-cli\arduino-cli.exe"
set "SMARTDOOR_IDE_CONFIG=%USERPROFILE%\.arduinoIDE\arduino-cli.yaml"
set "SMARTDOOR_BUILD=%~dp0.build\ide-s3-cam-build"
set "SMARTDOOR_FQBN=esp32:esp32:esp32s3:PartitionScheme=huge_app,FlashSize=16M,PSRAM=opi"

if not exist "%SMARTDOOR_CLI%" (
    echo Khong tim thay Arduino CLI cua du an.
    exit /b 1
)
if not exist "%SMARTDOOR_IDE_CONFIG%" (
    echo Khong tim thay cau hinh Arduino IDE.
    exit /b 1
)
if not exist "%~dp0sketch_nov9a\wifi_config.h" (
    echo Thieu sketch_nov9a\wifi_config.h.
    exit /b 1
)

echo [SmartDoor] ESP32-S3 - Huge APP 3MB, Flash 16MB, OPI PSRAM
"%SMARTDOOR_CLI%" --config-file "%SMARTDOOR_IDE_CONFIG%" --no-color compile --jobs 8 --fqbn "%SMARTDOOR_FQBN%" --build-path "%SMARTDOOR_BUILD%" "%~dp0sketch_nov9a"
if errorlevel 1 (
    if /i not "%~1"=="--verify" pause
    exit /b 1
)

if /i "%~1"=="--verify" exit /b 0

echo.
echo Chuyen day theo README truoc khi nap. Chon cong USB-UART CH343 cua ESP32-S3.
"%SMARTDOOR_CLI%" --config-file "%SMARTDOOR_IDE_CONFIG%" --no-color board list
set "SMARTDOOR_COM="
set /p "SMARTDOOR_COM=Nhap cong COM de nap, hoac nhan Enter de dung: "
if not defined SMARTDOOR_COM exit /b 0

powershell.exe -NoProfile -Command "if ($env:SMARTDOOR_COM -notmatch '^COM[1-9][0-9]{0,2}$' -or $env:SMARTDOOR_COM -notin [System.IO.Ports.SerialPort]::GetPortNames()) { exit 1 }"
if errorlevel 1 (
    echo Cong COM khong hop le hoac Windows chua nhan board.
    pause
    exit /b 1
)

"%SMARTDOOR_CLI%" --config-file "%SMARTDOOR_IDE_CONFIG%" --no-color upload --port "%SMARTDOOR_COM%" --fqbn "%SMARTDOOR_FQBN%,UploadSpeed=115200" --input-dir "%SMARTDOOR_BUILD%" "%~dp0sketch_nov9a"
if errorlevel 1 (
    pause
    exit /b 1
)
pause

