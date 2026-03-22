@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Virtual environment not found.
  echo Create it first with: python -m venv .venv
  pause
  exit /b 1
)

set "PORT=5000"
set "FLASK_DEBUG=0"

echo Cleaning stale listeners on ports 5000 and 5050...
powershell -NoProfile -Command "$ports=@(5000,5050); foreach($port in $ports){ $conns=Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue; foreach($conn in $conns){ Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue } }"

if not exist "logs" mkdir logs

echo Starting AI Email Assistant on port %PORT%...
start "AI Email Assistant" /B ".venv\Scripts\python.exe" "assistant.py" > "logs\server.log" 2>&1

echo Waiting for server health check...
set "READY=0"
for /L %%i in (1,1,25) do (
  powershell -NoProfile -Command "try { $r=Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 http://127.0.0.1:%PORT%/auth/me; if($r.StatusCode -eq 200){ exit 0 } else { exit 1 } } catch { exit 1 }"
  if not errorlevel 1 (
    set "READY=1"
    goto :ready
  )
  timeout /t 1 /nobreak >nul
)

:ready
if "%READY%"=="1" (
  echo Server is ready at http://127.0.0.1:%PORT%
  start "" "http://127.0.0.1:%PORT%"
  exit /b 0
)

echo Failed to start server. Check logs\server.log for details.
pause
exit /b 1
