"""重写 start.bat：修掉混合换行和乱码，加上自动提权。

用 Python 写（UTF-8 无 BOM + 全 CRLF），不依赖 PowerShell 的编码行为。
"""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CONTENT = r'''@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PROJ=%~dp0"

rem ⓪ 自动提权
rem    游戏由管理员权限的启动器拉起（launcher.exe 的 manifest 是 highestAvailable，
rem    本机是管理员账户所以自动变管理员），所以游戏也是管理员权限。
 rem    Windows 的 UIPI 会静默丢弃普通进程发给高权限窗口的一切输入（点了没反应）。
 rem    本工具也必须是管理员 —— 这里检查，不是就提权重开。
 rem    和燕云小助手 / 三月七小助手 一样（它们 manifest 直接 requireAdministrator）。
if /i "%~1"=="--no-elevate" goto :skip_elevate
net session >nul 2>&1
if not errorlevel 1 goto :skip_elevate
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
exit /b

:skip_elevate

rem ① 读 _python.txt（tools/find_python.py 生成的"装了 cv2 的解释器"）
set "PY_BIN="
if exist "%PROJ%_python.txt" (
    set /p PY_BIN=<"%PROJ%_python.txt"
)
if not defined PY_BIN goto :scan
if not exist "%PY_BIN%" goto :scan
goto :check

:scan
echo 正在寻找可用的 Python 解释器……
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
echo 没找到装好依赖的 Python。请先跑：
echo    python tools\deps.py --fetch    ^(下载^)
echo    python tools\deps.py --install  ^(安装^)
pause
exit /b 1

:check
"%PY_BIN%" -c "import cv2,yaml" >nul 2>nul
if errorlevel 1 (
    echo 缓存的解释器 %PY_BIN% 缺少依赖，重新扫描……
    set "PY_BIN="
    goto :scan
)

:run
rem ② 无参数 = 开图形界面；带参数 = 转发给 CLI
if "%~1"=="" (
    "%PY_BIN%" "%PROJ%start.py"
    goto :end
)

rem ③ 让短命令也能用：all-checks / bench / readiness 等转发给 CLI tool
set "KNOWN=doctor collect probe-input run gui selftest dry-run calibrate ocr session onboard keytest accept versions admin tool"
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
    echo 退出码: %errorlevel%
    pause
)
endlocal
'''


def main() -> int:
    path = os.path.join(ROOT, "start.bat")
    data = CONTENT.replace("\r\n", "\n").replace("\n", "\r\n")
    with open(path, "wb") as f:
        f.write(data.encode("utf-8"))
    size = os.path.getsize(path)
    print(f"已写 {path}  ({size} 字节, UTF-8 无 BOM, CRLF)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
