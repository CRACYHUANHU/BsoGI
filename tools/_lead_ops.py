from __future__ import annotations

import json
import os
import sys
import time

ROOT = r"F:\GAMES\BsoGI"
sys.path.insert(0, ROOT)


def cmd(action, args=None, timeout=30):
    cid = "lead-%d" % int(time.time() * 1000)
    json.dump({"id": cid, "action": action, "args": args or {}},
              open(os.path.join(ROOT, "logs", "gui_cmd.json"), "w", encoding="utf-8"))
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            r = json.load(open(os.path.join(ROOT, "logs", "gui_result.json"), encoding="utf-8"))
            if r.get("id") == cid:
                return r
        except Exception:
            pass
        time.sleep(0.25)
    return {"timeout": True}


def tool(script, *args, timeout=20, wait=True):
    return cmd("run_tool", {"script": script, "args": [str(a) for a in args]},
               timeout=timeout)


def click(x, y, settle=2.0):
    tool("admin_click.py", x, y)
    time.sleep(settle)


def key(vk, hold=0.1, settle=1.5):
    tool("admin_key.py", vk, hold)
    time.sleep(settle)


def shot(name):
    import cv2
    from bso_gi.capture import ScreenCapture
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window
    w = find_game_window(AZUR_PROMILIA)
    if not w:
        print("no game window")
        return None
    with ScreenCapture(w.hwnd) as cap:
        f = cap.grab()
        p = os.path.join(ROOT, "logs", name)
        cv2.imwrite(p, f.image)
        print("saved", p)
        return f.image
