"""修 start.bat：解决"双击黑框一闪就没"。

根因（实测）：
  1. `Start-Process -ArgumentList '%*'` 在**无参数**时传了空字符串，
     PowerShell 报 "Cannot validate argument on parameter 'ArgumentList'"，
     提权失败，脚本 `exit /b` 直接退出 —— 表现就是"黑框一闪就没了"。
  2. `rem` 里的中文在 `chcp 65001` 生效前被 cmd 按 GBK 解释，
     出现 `'鍜岀嚂浜戝皬鍔╂墜' is not recognized` 这种噪声。

修法：
  - 提权时**不带参数原样转发**：用 `wt`/`Start-Process` 时把参数拼进字符串，
    无参数就不写 -ArgumentList。
  - 中文注释全部改 ASCII（bat 里的注释尽量用英文，避免编码坑）。
"""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CONTENT = r'''@echo off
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
    "%PY_BIN%" "%PROJ%start.py"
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
'''


def main() -> int:
    path = os.path.join(ROOT, "start.bat")
    data = CONTENT.replace("\r\n", "\n").replace("\n", "\r\n")
    with open(path, "wb") as f:
        f.write(data.encode("utf-8"))
    print(f"已写 {path}  ({os.path.getsize(path)} 字节, UTF-8 无 BOM, CRLF)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
