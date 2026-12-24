@echo off
rem Starts Aegis locally: checks Docker Desktop, makes sure .env has a signing
rem key, builds and starts compose, waits for the API, optionally starts ngrok.
setlocal EnableExtensions
cd /d "%~dp0"

docker info >nul 2>&1
if errorlevel 1 (
  echo [aegis] Docker Desktop is not running. Start it, wait until it says "running", then run this again.
  exit /b 1
)

if not exist ".env" (
  copy /y ".env.example" ".env" >nul
  echo [aegis] Created .env from .env.example
)

rem 48 random bytes, URL-safe base64, as key k1. Only written when the key is empty.
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p='.env'; $lines=@(Get-Content -LiteralPath $p);" ^
  "if (-not ($lines | Where-Object { $_ -match '^AEGIS_SIGNING_KEYS=\S' })) {" ^
  "  $b=New-Object byte[] 48; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b);" ^
  "  $k='k1:' + ([Convert]::ToBase64String($b).TrimEnd('=').Replace('+','-').Replace('/','_'));" ^
  "  $lines=@($lines | Where-Object { $_ -notmatch '^AEGIS_SIGNING_KEYS=' }) + ('AEGIS_SIGNING_KEYS=' + $k);" ^
  "  Set-Content -LiteralPath $p -Value $lines -Encoding ascii; Write-Output '[aegis] Generated a signing key in .env' }"
rem Random Postgres password, only written when empty.
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p='.env'; $lines=@(Get-Content -LiteralPath $p);" ^
  "if (-not ($lines | Where-Object { $_ -match '^POSTGRES_PASSWORD=\S' })) {" ^
  "  $b=New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b);" ^
  "  $k=([Convert]::ToBase64String($b).TrimEnd('=').Replace('+','-').Replace('/','_'));" ^
  "  $lines=@($lines | Where-Object { $_ -notmatch '^POSTGRES_PASSWORD=' }) + ('POSTGRES_PASSWORD=' + $k);" ^
  "  Set-Content -LiteralPath $p -Value $lines -Encoding ascii; Write-Output '[aegis] Generated a Postgres password in .env' }"
if errorlevel 1 (
  echo [aegis] Could not prepare .env
  exit /b 1
)

echo [aegis] Building and starting services. The first run takes several minutes.
docker compose up -d --build
if errorlevel 1 (
  echo [aegis] docker compose failed. See the output above.
  exit /b 1
)

set "AEGIS_WEB_PORT=3300"
set "AEGIS_API_PORT=8300"
set "AEGIS_PROXY_PORT=8090"
for %%v in (AEGIS_WEB_PORT AEGIS_API_PORT AEGIS_PROXY_PORT) do (
  for /f "usebackq tokens=1,* delims==" %%a in (`findstr /b /c:"%%v=" ".env"`) do if not "%%b"=="" set "%%a=%%b"
)

echo [aegis] Waiting for the API
set /a tries=0
:wait_api
curl -fsS http://localhost:%AEGIS_API_PORT%/healthz >nul 2>&1
if not errorlevel 1 goto api_up
set /a tries+=1
if %tries% geq 90 (
  echo [aegis] The API did not become healthy. Run: docker compose logs api
  exit /b 1
)
rem ping waits without a console; timeout /t fails when stdin is redirected.
ping -n 3 127.0.0.1 >nul
goto wait_api
:api_up

set "NGROK_DOMAIN="
for /f "usebackq tokens=1,* delims==" %%a in (`findstr /b /c:"NGROK_DOMAIN=" ".env"`) do set "NGROK_DOMAIN=%%b"
if defined NGROK_DOMAIN (
  where ngrok >nul 2>&1
  if errorlevel 1 (
    echo [aegis] NGROK_DOMAIN is set but ngrok is not installed or not on PATH. Skipping public access.
  ) else (
    start "aegis-ngrok" /min ngrok http --url=%NGROK_DOMAIN% %AEGIS_PROXY_PORT%
    echo [aegis] ngrok started for https://%NGROK_DOMAIN%
  )
)

echo.
echo [aegis] Aegis is running
echo [aegis]   Open Aegis:      http://localhost:%AEGIS_WEB_PORT%
echo [aegis]   API:             http://localhost:%AEGIS_API_PORT%/api/status
echo [aegis]   Demo app proxy:  http://localhost:%AEGIS_PROXY_PORT%/app/
if defined NGROK_DOMAIN echo [aegis]   Public address:  https://%NGROK_DOMAIN%
echo [aegis] Stop everything with stop-aegis.bat
exit /b 0
