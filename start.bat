@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PROJ=%~dp0"

rem ---- auto elevation ----
rem The game is started by an elevated launcher (manifest = highestAvailable),
rem so the game runs elevated too. Windows UIPI silently drops input sent from
rem a non-elevated process. So this tool must also be elevated.
rem (Same approach as YanYun Helper / March7th Assistant: requireAdministrator.)
if /i "%~1"=="--no-elevate" goto :skip_elevate
net session >nul 2>&1
if not errorlevel 1 goto :skip_elevate
rem No arguments: do NOT pass -ArgumentList (empty string breaks PowerShell).
if "%~1"=="" (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
) else (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
)
exit /b

:skip_elevate

rem ---- find python ----
set "PY_BIN="
if exist "%PROJ%_python.txt" (
    set /p PY_BIN=<"%PROJ%_python.txt"
)
if not defined PY_BIN goto :scan
if not exist "%PY_BIN%" goto :scan
goto :check

:scan
echo Looking for a usable Python interpreter...
py -3 -c "import cv2,yaml" >nul 2>nul
if %errorlevel%==0 (
    set "PY_BIN=py -3"
    goto :run
)
python -c "import cv2,yaml" >nul 2>nul
if %errorlevel%==0 (
    set "PY_BIN=python"
    goto :run
)
echo No Python with opencv installed. Try:
echo    python tools\deps.py --fetch
echo    python tools\deps.py --install
pause
exit /b 1

:check
"%PY_BIN%" -c "import cv2,yaml" >nul 2>nul
if errorlevel 1 (
    echo Cached interpreter %PY_BIN% lacks deps, rescanning...
    set "PY_BIN="
    goto :scan
)

:run
rem no args = GUI; with args = forward to CLI
if "%~1"=="" (
    rem 用 run 而不是 call：隐藏控制台窗口，bat 立刻结束，不再留一个黑框
    start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Process -WindowStyle Hidden -FilePath '%PY_BIN%' -ArgumentList '%PROJ%start.py'"
    goto :end
)

set "KNOWN=doctor collect probe-input run gui selftest dry-run calibrate ocr session onboard keytest accept versions admin preflight tool"
set "FIRST=%~1"
set "ISCLI="
for %%k in (%KNOWN%) do if /i "%%k"=="%FIRST%" set "ISCLI=1"
if defined ISCLI (
    "%PY_BIN%" -m bso_gi %*
) else (
    "%PY_BIN%" -m bso_gi tool %*
)

:end
if errorlevel 1 (
    echo.
    echo exit code: %errorlevel%
    pause
)
endlocal
