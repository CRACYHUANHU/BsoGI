"""启靶子窗口的公共工具：处理"Store 版记事本是应用执行别名"这个坑。

问题：`subprocess.Popen(["notepad.exe"])` 返回的 pid 是**别名进程**的 pid，
它会立刻退出；真正开窗的是另一个 `Notepad.exe` 进程，pid 完全不同。
所以"按 pid 找窗口"一定失败。

解决：起进程前后各枚举一次窗口，**取新出现的那个记事本窗口**。

这个坑害过我好几次（`dry_run` 和 `test_key_modes` 都踩过），所以抽出来共用。
"""
from __future__ import annotations

import subprocess
import time
from typing import Optional

from ..win32 import api


def spawn_notepad(timeout: float = 8.0, foreground: bool = True
                  ) -> tuple[Optional[int], Optional[subprocess.Popen]]:
    """起一个记事本，返回 (窗口句柄, 进程对象)。找不到窗口就返回 (None, proc)。

    ``foreground=True`` 时会尝试把它提到前台——**SendInput 要求目标窗口是前台**，
    否则会被 `_check_focus` 拒绝。抢不到前台时也能返回窗口，
    只是调用方要做好"sendinput 用不了"的准备。
    """
    api.set_process_dpi_aware()
    before = set(api.enum_windows(visible_only=True))
    try:
        proc = subprocess.Popen(["notepad.exe"])
    except FileNotFoundError:
        return None, None

    hwnd = None
    deadline = time.time() + timeout
    while time.time() < deadline:
        after = set(api.enum_windows(visible_only=True))
        for h in after - before:
            try:
                cls = api.get_class_name(h)
                title = api.get_window_text(h)
                r = api.get_client_rect(h)
            except OSError:
                continue
            if r.width < 100 or r.height < 100:
                continue
            if "notepad" in cls.lower() or "记事本" in title or "Notepad" in title:
                hwnd = int(h)
                break
        if hwnd:
            break
        time.sleep(0.2)

    if hwnd and foreground:
        # 反复试几次：Windows 的前台锁在后台进程里经常一次不成
        for _ in range(10):
            if api.is_foreground(hwnd):
                break
            api.try_set_foreground(hwnd)
            time.sleep(0.12)
    return hwnd, proc


def kill(proc: Optional[subprocess.Popen], hwnd: Optional[int] = None) -> None:
    """关掉靶子：先按窗口 pid，再按进程对象。"""
    if hwnd:
        try:
            pid = api.get_window_process_id(hwnd)
            if pid:
                import ctypes

                h = ctypes.windll.kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
                if h:
                    ctypes.windll.kernel32.TerminateProcess(h, 1)
                    ctypes.windll.kernel32.CloseHandle(h)
        except Exception:  # noqa: BLE001
            pass
    if proc is not None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
