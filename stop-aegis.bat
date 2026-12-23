@echo off
rem Stops Aegis: ngrok, any running testbed, then the Aegis services. Data volumes are kept.
setlocal EnableExtensions
cd /d "%~dp0"

taskkill /fi "WINDOWTITLE eq aegis-ngrok*" /t /f >nul 2>&1

docker info >nul 2>&1
if errorlevel 1 (
  echo [aegis] Docker Desktop is not running, so nothing else is running either.
  exit /b 0
)

rem Testbeds first: they hold the aegis-edge network open.
docker compose -p aegis-tb-voting down --remove-orphans >nul 2>&1
docker compose -p aegis-tb-boutique down --remove-orphans >nul 2>&1
docker compose down
echo [aegis] Stopped. Start again with start-aegis.bat
exit /b 0
