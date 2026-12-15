"""实机演示录屏：录「订单看板」任务（订单看板 → 材料图标 → 跳转 → 按数量生产 → 刷新）。

用法：python tools/record_order_demo.py [输出前缀]
输出：logs/rec/<prefix>_<时分秒>.mp4（原始），随后用 ffmpeg 剪出可用片段。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = r"F:\GAMES\BsoGI"
sys.path.insert(0, ROOT)
FF = r"F:\comfyui\ffmpeg\bin\ffmpeg.exe"
OUT_DIR = os.path.join(ROOT, "logs", "rec")
os.makedirs(OUT_DIR, exist_ok=True)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def chan(action, args=None, timeout=30):
    cid = "rec-%d" % int(time.time() * 1000)
    with open(os.path.join(ROOT, "logs", "gui_cmd.json"), "w", encoding="utf-8") as f:
        json.dump({"id": cid, "action": action, "args": args or {}}, f)
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with open(os.path.join(ROOT, "logs", "gui_result.json"), encoding="utf-8") as f:
                r = json.load(f)
            if r.get("id") == cid:
                return r
        except Exception:
            pass
        time.sleep(0.25)
    return {"timeout": True, "id": cid}


def tool(script, *args, timeout=30):
    return chan("run_tool", {"script": script, "args": [str(a) for a in args]}, timeout=timeout)


prefix = sys.argv[1] if len(sys.argv) > 1 else "order_board"
OUT = os.path.join(OUT_DIR, f"{prefix}_{time.strftime('%H%M%S')}.mp4")

log(f"focus game -> {tool('admin_focus.py')}")
time.sleep(1.0)

log(f"ffmpeg -> {OUT}")
ff = subprocess.Popen(
    [FF, "-y", "-f", "gdigrab", "-framerate", "10", "-i", "desktop",
     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p",
     "-t", "150", OUT],
    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
time.sleep(2.5)

out_txt = os.path.join(ROOT, "logs", "_run_once_out.txt")
size0 = os.path.getsize(out_txt) if os.path.exists(out_txt) else 0
log("run order_board ...")
tool("run_once.py", "order_board", "360", timeout=360)
t0 = time.time()
done = False
while time.time() - t0 < 300:
    if os.path.exists(out_txt) and os.path.getsize(out_txt) != size0:
        txt = open(out_txt, "rb").read()[size0:].decode("utf-8", "ignore")
        if "run_once done" in txt:
            done = True
            log(txt.strip().splitlines()[-4:])
            break
    time.sleep(1.5)
log(f"task done={done} elapsed={int(time.time()-t0)}s")
time.sleep(2.0)

try:
    ff.stdin.write(b"q\n")
    ff.stdin.flush()
except Exception:
    pass
try:
    ff.wait(timeout=25)
except Exception:
    ff.kill()
log(f"saved {OUT} size={os.path.getsize(OUT)//1024 if os.path.exists(OUT) else 0}KB")
