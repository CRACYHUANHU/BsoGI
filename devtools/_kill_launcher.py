"""一次性：杀掉残留的 launcher.exe 进程（管理员 GUI 通道调用）。"""
from __future__ import annotations

import subprocess
import time


def main() -> int:
    r = subprocess.run(["taskkill", "/F", "/IM", "launcher.exe"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r.stdout.strip()[-300:])
    time.sleep(0.5)
    r2 = subprocess.run(["tasklist", "/FI", "IMAGENAME eq launcher.exe"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r2.stdout.strip()[-300:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
