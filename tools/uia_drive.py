"""用 UI Automation 驱动管理员权限的 GUI（绕开 UIPI 对消息的限制）。

关键点：
    UIPI 只拦**窗口消息**（PostMessage / SendInput / SetCursorPos+MouseEvent）。
    但 UI Automation（UIA）走的是 **COM 跨进程调用**，不受 UIPI 限制 —— 
    对高权限窗口照样能读控件树、调 Invoke。

    这是"普通权限的进程如何操作管理员窗口"的正解。

用法::

    python tools/uia_drive.py dump           # 看 GUI 有哪些按钮
    python tools/uia_drive.py click "开始托管"  # 点某个按钮
"""
from __future__ import annotations

import ctypes
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def find_bso_gi_window() -> int:
    from bso_gi.win32 import api

    api.set_process_dpi_aware()
    for h in api.enum_windows(visible_only=True):
        t = api.get_window_text(h)
        if "BsoGI" in t or ("蓝色星原" in t and "助手" in t):
            return int(h)
    return 0


def get_uia_element(hwnd: int):
    """拿窗口的 UIA 根元素。"""
    import comtypes.client
    from comtypes import client

    UIA = comtypes.client.GetModule("UIAutomationCore.dll")
    iuia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}",
                                       interface=UIA.IUIAutomation)
    el = iuia.ElementFromHandle(hwnd)
    return iuia, el


def walk(el, depth: int = 0, out: list | None = None, max_depth: int = 6):
    if out is None:
        out = []
    if depth > max_depth:
        return out
    try:
        name = el.CurrentName
        ctype = el.CurrentControlType
        out.append((depth, name, ctype))
        kids = el.FindAll(2, None)  # TreeScope_Children = 2
        n = kids.Length
        for i in range(n):
            try:
                walk(kids.GetElement(i), depth + 1, out, max_depth)
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    return out


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    hwnd = find_bso_gi_window()
    if not hwnd:
        print("找不到 BsoGI 窗口")
        return 1
    print(f"窗口: 0x{hwnd:X}")

    try:
        iuia, root = get_uia_element(hwnd)
    except Exception as e:  # noqa: BLE001
        print(f"UIA 初始化失败: {e}")
        return 1

    if not argv or argv[0] == "dump":
        nodes = walk(root)
        print(f"共 {len(nodes)} 个控件")
        for d, name, ctype in nodes[:80]:
            if name:
                print(f"{'  '*d}[{ctype}] {name}")
        return 0

    if argv[0] == "click":
        target = argv[1] if len(argv) > 1 else ""
        nodes = walk(root)
        for el in ():
            pass
        # 找名字匹配的 Button
        def find_click(el, name_pat, depth=0):
            if depth > 8:
                return False
            try:
                nm = el.CurrentName or ""
                if name_pat in nm:
                    try:
                        el.GetCurrentPattern(10000)  # InvokePattern
                        el.Invoke()
                        print(f"已 Invoke: {nm}")
                        return True
                    except Exception:
                        pass
                kids = el.FindAll(2, None)
                for i in range(kids.Length):
                    if find_click(kids.GetElement(i), name_pat, depth + 1):
                        return True
            except Exception:  # noqa: BLE001
                pass
            return False

        if find_click(root, target):
            return 0
        print(f"没找到控件: {target}")
        return 1

    print("未知命令")
    return 1


if __name__ == "__main__":
    sys.exit(main())
