"""实机验证录屏：ffmpeg gdigrab 录桌面，期间跑 claim_rewards 任务。

流程：
  1. 把游戏窗口切前台
  2. 开 ffmpeg 录屏（1920x1080，10fps）
  3. 点「开始旅程」（标题画面）
  4. 等进入游戏（hud_minimap 模板出现）
  5. 通过 GUI 通道跑 claim_rewards（run_once.py）
  6. 任务结束 → 再等 2 秒 → 停止录制

输出：logs/rec/b_claim_<时间>.mp4
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

ROOT = r"F:\GAMES\BsoGI"
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

FF = r"F:\comfyui\ffmpeg\bin\ffmpeg.exe"
OUT_DIR = os.path.join(ROOT, "logs", "rec")
os.makedirs(OUT_DIR, exist_ok=True)
OUT = os.path.join(OUT_DIR, time.strftime("b_claim_%H%M%S.mp4"))


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def chan(action, args=None, timeout=30):
    import json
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


def tool(script, *args, wait=True, timeout=30):
    return chan("run_tool", {"script": script, "args": [str(a) for a in args]},
                timeout=timeout)


import cv2  # noqa: E402

from bso_gi.capture import ScreenCapture  # noqa: E402
from bso_gi.capture.frame import Frame  # noqa: E402
from bso_gi.vision.match import TemplateSpec, find_one  # noqa: E402
from bso_gi.vision.ocr import Ocr  # noqa: E402

# 找游戏窗口
from bso_gi.win32.window import AZUR_PROMILIA, find_game_window  # noqa: E402

w = find_game_window(AZUR_PROMILIA)
if not w:
    log("没有游戏窗口")
    sys.exit(1)
HWND = w.hwnd
log(f"game hwnd=0x{HWND:X} pid={w.pid}")

# 1) 切前台
r = tool("admin_focus.py")
time.sleep(1.0)
log(f"focus: {r}")

# 2) 开始录屏
log(f"ffmpeg -> {OUT}")
ff = subprocess.Popen(
    [FF, "-y", "-f", "gdigrab", "-framerate", "10", "-i", "desktop",
     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p",
     "-t", "180", OUT],
    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
time.sleep(2.0)

# 3) 点「开始旅程」：OCR 定位
o = Ocr()
with ScreenCapture(HWND) as cap:
    img = cap.grab().image
hit = None
for rr in o.read(Frame(image=img[820:960, 700:1250])):
    t = getattr(rr, "text", "")
    if "旅程" in t:
        box = rr.box
        cx, cy = box[0] + box[2] // 2 + 700, box[1] + box[3] // 2 + 820
        hit = (cx, cy)
        break
if not hit:
    hit = (958, 883)
log(f"click 开始旅程 at {hit}")
tool("admin_click.py", hit[0], hit[1])

# 4) 等进入游戏：hud_minimap 模板出现
spec = TemplateSpec(name="hud_minimap", path=os.path.join(ROOT, "templates", "hud_minimap.png"),
                    scales=(0.9, 1.0, 1.1), threshold=0.85)
t0 = time.time()
ingame = False
while time.time() - t0 < 120:
    with ScreenCapture(HWND) as cap:
        img = cap.grab().image
    m = find_one(Frame(image=img), spec)
    if m is not None:
        ingame = True
        log(f"in-game after {int(time.time()-t0)}s (score={m.score:.2f})")
        break
    time.sleep(2.0)
if not ingame:
    log("!! 120s 内没进到游戏")

# 5) 跑 claim_rewards 任务
log("run claim_rewards ...")
out_txt = os.path.join(ROOT, "logs", "_run_once_out.txt")
size0 = os.path.getsize(out_txt) if os.path.exists(out_txt) else 0
tool("run_once.py", "claim_rewards", "180", wait=False)
t0 = time.time()
done = False
while time.time() - t0 < 180:
    if os.path.exists(out_txt) and os.path.getsize(out_txt) != size0:
        try:
            text = open(out_txt, "rb").read()[size0:].decode("utf-8", "ignore")
            if "run_once done" in text:
                done = True
                break
        except Exception:
            pass
    time.sleep(1.0)
log(f"task done={done} elapsed={int(time.time()-t0)}s")
time.sleep(2.0)

# 6) 停录屏（q 优雅退出）
try:
    ff.stdin.write(b"q\n")
    ff.stdin.flush()
except Exception:
    pass
try:
    ff.wait(timeout=20)
except Exception:
    ff.kill()
log(f"recording saved: {OUT} size={os.path.getsize(OUT)//1024 if os.path.exists(OUT) else 0}KB")
