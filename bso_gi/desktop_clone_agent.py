"""桌面分身子会话内 agent：跑在 RDP child session 里，自己截图 + 自己发 SendInput。

通信：文件目录（默认 <repo>/logs/clone_ipc/）：
  宿主写 req_<id>.json  →  agent 处理  →  agent 写 res_<id>.json（同目录 JSON）
命令：
  {"id":"1","cmd":"ping"}
  {"id":"2","cmd":"windows"}                                  # 本会话内可见窗口
  {"id":"3","cmd":"shot","path":"...png"}                     # GDI 全屏截图（本会话桌面）
  {"id":"4","cmd":"click","x":..,"y":..}                      # 屏幕坐标（会话内）
  {"id":"5","cmd":"click","hwnd":123,"x":..,"y":..}           # 窗口客户区坐标
  {"id":"6","cmd":"key","vk":27}
  {"id":"7","cmd":"exit"}

直接运行（一般由宿主用临时计划任务送进子会话）：
  python bso_gi/desktop_clone_agent.py --ipc <dir> [--log <file>]
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
import traceback
from ctypes import wintypes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.GetWindowTextW.restype = ctypes.c_int


def log_to(path, *a):
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("[%s] " % time.strftime("%H:%M:%S") + " ".join(str(x) for x in a) + "\n")
    except Exception:
        pass


def my_session_id() -> int:
    sid = wintypes.DWORD(0)
    try:
        _k32.ProcessIdToSessionId(_k32.GetCurrentProcessId(), ctypes.byref(sid))
    except Exception:
        pass
    return int(sid.value)


def list_windows() -> list:
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(h, _lp):
        if not _u32.IsWindowVisible(h):
            return True
        b = ctypes.create_unicode_buffer(256)
        _u32.GetWindowTextW(h, b, 256)
        if not b.value:
            return True
        pid = wintypes.DWORD(0)
        _u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        r = wintypes.RECT()
        _u32.GetWindowRect(h, ctypes.byref(r))
        out.append({"hwnd": int(h), "title": b.value, "pid": int(pid.value),
                    "rect": [r.left, r.top, r.right, r.bottom]})
        return True

    _u32.EnumWindows(_cb, 0)
    return out


def shot(path: str):
    """GDI 抓本会话桌面全屏（BitBlt 桌面窗口）。"""
    import cv2
    from bso_gi.capture.gdi import BitBltBackend

    be = BitBltBackend(_u32.GetDesktopWindow())
    be.start()
    try:
        f = be.grab()
    finally:
        be.stop()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    cv2.imwrite(path, f.image)
    return {"path": path, "w": int(f.image.shape[1]), "h": int(f.image.shape[0]),
            "mean": round(float(f.image.mean()), 2)}


def _raw_click_abs(sx: int, sy: int):
    from bso_gi.input.sendinput import _mouse_input, _send, abs_from_screen

    vs = (_u32.GetSystemMetrics(76), _u32.GetSystemMetrics(77),
          _u32.GetSystemMetrics(78), _u32.GetSystemMetrics(79))
    nx, ny = abs_from_screen(int(sx), int(sy), vs)
    _send(_mouse_input(0x0001 | 0x8000 | 0x4000, nx, ny))
    time.sleep(0.05)
    _send(_mouse_input(0x0002))
    time.sleep(0.05)
    _send(_mouse_input(0x0004))


def do_click(req: dict):
    from bso_gi.input.sendinput import SendInputBackend

    x, y = int(req.get("x", 0)), int(req.get("y", 0))
    hwnd = req.get("hwnd")
    if hwnd:
        be = SendInputBackend(int(hwnd))
        be.click(x, y)
        return {"clicked": True, "mode": "client", "hwnd": int(hwnd), "x": x, "y": y}
    _raw_click_abs(x, y)
    return {"clicked": True, "mode": "screen", "x": x, "y": y}


def do_key(req: dict):
    from bso_gi.input.sendinput import SendInputBackend

    be = SendInputBackend(0, require_foreground=False)
    be.key_press(int(req.get("vk", 0)))
    return {"key": int(req.get("vk", 0))}


def handle(req: dict) -> dict:
    cmd = str(req.get("cmd") or "")
    if cmd == "ping":
        return {"pid": os.getpid(), "session": my_session_id(), "user": os.environ.get("USERNAME", "")}
    if cmd == "windows":
        return {"windows": list_windows()}
    if cmd == "shot":
        return shot(str(req.get("path")))
    if cmd == "click":
        return do_click(req)
    if cmd == "key":
        return do_key(req)
    if cmd == "exit":
        return {"bye": True}
    return {"error": "unknown cmd %r" % cmd}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("desktop_clone_agent")
    ap.add_argument("--ipc", default=os.path.join(ROOT, "logs", "clone_ipc"))
    ap.add_argument("--log", default="")
    args = ap.parse_args(argv)
    ipc = os.path.abspath(args.ipc)
    os.makedirs(ipc, exist_ok=True)
    with open(os.path.join(ipc, "agent_ready.json"), "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "session": my_session_id(),
                   "user": os.environ.get("USERNAME", ""), "at": time.time()}, f)
    log_to(args.log, "agent start pid=%d session=%d user=%s" % (os.getpid(), my_session_id(), os.environ.get("USERNAME", "")))
    stop = False
    while not stop:
        try:
            names = sorted(n for n in os.listdir(ipc) if n.startswith("req_") and n.endswith(".json"))
        except Exception:
            names = []
        if not names:
            time.sleep(0.05)
            continue
        names.sort(key=lambda n: (len(n), n))
        for n in names:
            rid = n[4:-5]
            res_path = os.path.join(ipc, "res_%s.json" % rid)
            if os.path.exists(res_path):
                continue
            req_path = os.path.join(ipc, n)
            try:
                with open(req_path, encoding="utf-8") as f:
                    req = json.load(f)
            except Exception as e:
                req = {"id": rid, "error": "bad req json: %s" % e}
            try:
                res = handle(req)
            except Exception as e:
                res = {"error": "%s: %s" % (type(e).__name__, e), "tb": traceback.format_exc()[-600:]}
            res["id"] = rid
            res["ok"] = "error" not in res
            tmp = res_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False)
            os.replace(tmp, res_path)
            log_to(args.log, "res", rid, str(req.get("cmd")), "ok=%s" % res.get("ok"), str(res.get("error", ""))[:120])
            if str(req.get("cmd") or "") == "exit":
                stop = True
                break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
