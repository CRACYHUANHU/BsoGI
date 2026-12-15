"""测试：自动启动就绪流水线（bso_gi.launcher.launch_game）。

不碰游戏 / 不弹窗口 / 不需要 GUI：假启动器文件、假窗口枚举、假抓图、假 OCR、假输入、假时间。

覆盖：
1. 游戏窗口已存在 → 直接 ok；
2. 启动器解析不到 → "启动器不存在"；server 解析路径；
3. 完整流程：Popen → 隐藏主窗口显示 → OCR「启动游戏」→ 点击 → 游戏窗口 → OCR「开始旅程」→ 点击；
4. 「启动游戏」按钮定位兜底：蓝色块 / 经验坐标；OCR 找不到「开始旅程」时用 screen_state=title 的经验坐标；
5. postmessage 点击失败退 sendinput；auto_enter=False 跳过开始旅程；
6. 超时：等不到启动器窗口 / 等不到游戏窗口 / 点开始旅程超时；
7. Popen 的 OSError（如 740 需提权）原样抛出。

用法::

    python tests/test_launcher.py
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tempdir as _td  # noqa: E402  统一清理

from bso_gi.launcher import launch_game  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


TMP = _td.tempdir("bso_launcher_")
LAUNCHER = os.path.join(TMP, "launcher.exe")
with open(LAUNCHER, "w", encoding="utf-8") as _f:
    _f.write("fake launcher")
NO_OPEN_GAME_CFG = os.path.join(TMP, "no_open_game.yaml")   # 不存在 → 兜底读不到东西
LAUNCHER_HWND = 0x111
GAME_HWND = 0x222


class FakeClock:
    def __init__(self, t=0.0):
        self.t = float(t)

    def now(self):
        return self.t

    def sleep(self, dt):
        self.t += max(0.0, float(dt))


class FW:
    def __init__(self, hwnd, size=(1920, 1080)):
        self.hwnd = hwnd
        self.client_size = size


class R:
    def __init__(self, text, box):
        self.text = text
        self.box = box


class FakeFrame:
    def __init__(self, tag="frame", image=None):
        self.tag = tag
        self.image = image
        self.offset = (0, 0)


class FakeCapture:
    def __init__(self, frame):
        self.frame = frame

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def grab(self):
        return self.frame


class FakeInput:
    def __init__(self, hwnd, backend, env, fail=False):
        self.hwnd = hwnd
        self.backend = backend
        self.env = env
        self.fail = fail
        self.moves = []
        self.clicks = []

    def __enter__(self):
        if self.fail:
            raise RuntimeError(f"{self.backend} 点击失败（测试）")
        return self

    def __exit__(self, *exc):
        return False

    def move_to(self, x, y):
        self.moves.append((x, y))

    def click(self, x, y, button="left", hold=0.02):
        self.clicks.append((x, y))
        env = self.env
        env["clicked"].append({"hwnd": self.hwnd, "backend": self.backend, "x": x, "y": y})
        if self.hwnd == LAUNCHER_HWND and env["game_ready_on_click"]:
            env["game_ready"] = True


class FakeUser32:
    def __init__(self, env):
        self.env = env
        self.shown = []
        self.visible = bool(env["launcher_visible"])

    def IsWindowVisible(self, hwnd):
        return self.visible

    def ShowWindow(self, hwnd, cmd):
        self.shown.append((hwnd, cmd))
        self.visible = True


class FakeApi:
    def __init__(self, env):
        self.env = env
        self.user32 = FakeUser32(env)
        self.foregrounds = []

    def set_process_dpi_aware(self):
        pass

    def enum_windows(self, visible_only=True):
        return list(self.env["launcher_windows"])

    def get_window_text(self, hwnd):
        return self.env["window_texts"].get(hwnd, "")

    def get_client_rect(self, hwnd):
        return SimpleNamespace(width=self.env["window_widths"].get(hwnd, 0),
                               height=720)

    def try_set_foreground(self, hwnd):
        self.foregrounds.append(hwnd)
        return True


class FakeServers:
    """默认把所有 path/server 都解析成给定 launcher（或 None）。"""

    def __init__(self, launcher=None, server_launcher_file=None):
        self.launcher = launcher
        self.server_launcher_file = server_launcher_file

    def resolve_launcher(self, path):
        if not path:
            return None
        if self.launcher is not None:
            return self.launcher
        return str(path) if os.path.isfile(str(path)) else None

    def get_server(self, key):
        if key and self.server_launcher_file:
            return {"key": key, "name": key}
        return None

    def server_for_path(self, path):
        return None

    def server_launcher(self, server):
        return self.server_launcher_file if server else None

    def default_launcher(self):
        return None


def make_env(*, launcher_visible=True, popen_adds_window=True, game_ready_on_click=True,
             button_ocr_text="启动游戏", button_box=(600, 800, 200, 60),
             journey_ocr_text="开始旅程", journey_box=(860, 850, 200, 60),
             game_state="title", button_image=None, journey_image=None,
             postmessage_fail=False):
    env = {
        "launcher_windows": [],
        "window_texts": {LAUNCHER_HWND: "蓝色星原：旅谣 启动器"},
        "window_widths": {LAUNCHER_HWND: 1280},
        "game_ready": False,
        "game_ready_on_click": game_ready_on_click,
        "launcher_visible": launcher_visible,
        "popen_calls": [],
        "clicked": [],
        "captures": [],
        "ocr_frames": [],
        "state_calls": [],
        "popen_adds_window": popen_adds_window,
        "postmessage_fail": postmessage_fail,
        "button_ocr_text": button_ocr_text,
        "button_box": button_box,
        "journey_ocr_text": journey_ocr_text,
        "journey_box": journey_box,
        "game_state": game_state,
        "button_image": button_image,
        "journey_image": journey_image,
    }
    clock = FakeClock()
    env["clock"] = clock
    api = FakeApi(env)
    env["api"] = api

    def popen(args, cwd=None, creationflags=0, **kw):
        env["popen_calls"].append({"args": list(args), "cwd": cwd, "flags": creationflags})
        if env["popen_adds_window"]:
            env["launcher_windows"].append(LAUNCHER_HWND)
        return object()

    def find_window():
        return FW(GAME_HWND, (1920, 1080)) if env["game_ready"] else None

    def capture_factory(hwnd):
        env["captures"].append(int(hwnd))
        if int(hwnd) == LAUNCHER_HWND:
            return FakeCapture(FakeFrame("launcher", env["button_image"]))
        return FakeCapture(FakeFrame("game", env["journey_image"]))

    def ocr_reader(frame):
        env["ocr_frames"].append(frame.tag)
        if frame.tag == "launcher":
            if env["button_ocr_text"]:
                return [R(env["button_ocr_text"], env["button_box"])]
            return []
        if env["journey_ocr_text"]:
            return [R(env["journey_ocr_text"], env["journey_box"])]
        return []

    inputs = []
    def input_factory(hwnd, backend):
        fail = bool(env["postmessage_fail"] and backend == "postmessage")
        inst = FakeInput(int(hwnd), backend, env, fail=fail)
        inputs.append(inst)
        return inst

    def state_detector(frame):
        env["state_calls"].append(frame.tag)
        return env["game_state"] if frame.tag == "game" else "unknown"

    env.update({
        "popen": popen,
        "find_window": find_window,
        "capture_factory": capture_factory,
        "ocr_reader": ocr_reader,
        "input_factory": input_factory,
        "state_detector": state_detector,
        "inputs": inputs,
        "logs": [],
        "servers": FakeServers(),
    })

    def kwargs(**over):
        kw = dict(
            path=LAUNCHER, server=None, timeout=30.0, logger=env["logs"].append,
            api=api, find_window=find_window, capture_factory=capture_factory,
            ocr_reader=ocr_reader, input_factory=input_factory, popen=popen,
            sleep=clock.sleep, monotonic=clock.now,
            state_detector=state_detector, servers=env["servers"],
            open_game_cfg=NO_OPEN_GAME_CFG,
        )
        kw.update(over)
        return kw

    env["kwargs"] = kwargs
    return env


print("自动启动就绪流水线（bso_gi.launcher）")
print("-" * 58)

# ── 1. 游戏窗口已存在 ───────────────────────────────────────────────────
print("游戏窗口已存在 / 启动器解析")
env = make_env()
res = launch_game(**env["kwargs"](find_window=lambda: FW(0x999, (1600, 900))))
check("游戏窗口已存在 → ok + steps", res.get("ok") is True
      and res.get("steps") == ["游戏窗口已存在"], str(res))
check("已存在时不启动 launcher", env["popen_calls"] == [] and env["clicked"] == [])

# ── 2. 启动器解析不到 ───────────────────────────────────────────────────
env = make_env()
res = launch_game(**env["kwargs"](
    path=os.path.join(TMP, "no_such_launcher.exe"),
    servers=FakeServers(None)))
check("启动器不存在 → ok=False + 明确 error",
      res.get("ok") is False and str(res.get("error", "")).startswith("启动器不存在"),
      str(res))
check("启动器不存在时不 Popen", env["popen_calls"] == [])

# server 解析成功（path 为空，用 server 名找 launcher）
env = make_env()
srv = FakeServers(None, server_launcher_file=LAUNCHER)
res = launch_game(**env["kwargs"](path=None, server="official", servers=srv,
                                  auto_enter=False, timeout=20.0))
check("path 为空时可用 server 解析到启动器并启动",
      res.get("ok") is True and env["popen_calls"]
      and env["popen_calls"][0]["args"] == [LAUNCHER], str(res))

# ── 3. 完整流程（隐藏主窗口 → OCR「启动游戏」→ 游戏窗口 → OCR「开始旅程」）──
print("\n完整流程")
env = make_env(launcher_visible=False)
res = launch_game(**env["kwargs"](timeout=30.0))
steps = res.get("steps") or []
check("完整流程 ok=True", res.get("ok") is True, str(res))
check("Popen 启动 launcher（带 cwd）",
      env["popen_calls"] and env["popen_calls"][0]["args"] == [LAUNCHER]
      and env["popen_calls"][0]["cwd"] == TMP, str(env["popen_calls"]))
check("隐藏的启动器主窗口被 ShowWindow 显示",
      env["api"].user32.shown == [(LAUNCHER_HWND, 5)]
      and "启动器主窗口原本隐藏，已显示" in steps, str(env["api"].user32.shown))
check("steps 保留旧日志格式（启动/启动器窗口/OCR 按钮/点了/游戏窗口就绪/开始旅程）",
      f"启动 {LAUNCHER}" in steps
      and f"启动器窗口 0x{LAUNCHER_HWND:X}" in steps
      and "OCR 找到「启动游戏」按钮 (700,830)" in steps
      and "点了 (700,830)" in steps
      and f"游戏窗口就绪 0x{GAME_HWND:X} (1920, 1080)" in steps
      and "已点「开始旅程」" in steps, str(steps))
check("点击顺序：启动器 postmessage (700,830) → 游戏 sendinput (960,880)",
      env["clicked"] == [
          {"hwnd": LAUNCHER_HWND, "backend": "postmessage", "x": 700, "y": 830},
          {"hwnd": GAME_HWND, "backend": "sendinput", "x": 960, "y": 880},
      ], str(env["clicked"]))
check("点开始旅程前把游戏窗口置前", GAME_HWND in env["api"].foregrounds)
check("抓图用了启动器窗口 + 游戏窗口", env["captures"] == [LAUNCHER_HWND, GAME_HWND],
      str(env["captures"]))
check("步骤也写进 logger", len(env["logs"]) >= 6, str(env["logs"][:2]))

# ── 4. 按钮定位兜底：蓝色块 / 经验坐标 ──────────────────────────────────
print("\n按钮定位兜底")
try:
    import cv2
    import numpy as np
    hsv = np.uint8([[[105, 200, 220]]])
    bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)[0, 0]
    img = np.zeros((400, 600, 3), np.uint8)
    img[300:341, 200:401] = bgr
    env = make_env(button_ocr_text=None, button_image=img)
    res = launch_game(**env["kwargs"](auto_enter=False, timeout=20.0))
    steps = res.get("steps") or []
    clicks = [c for c in env["clicked"] if c["hwnd"] == LAUNCHER_HWND]
    check("OCR 没找到「启动游戏」→ 用蓝色块定位",
          res.get("ok") is True and any(s.startswith("按钮 (") for s in steps)
          and "经验坐标" not in " ".join(steps), str(steps))
    check("蓝色块中心点击（约 (300,320)）",
          clicks and 280 <= clicks[0]["x"] <= 320 and 300 <= clicks[0]["y"] <= 340,
          str(clicks))
    check("auto_enter=False 跳过点开始旅程",
          "已关闭「自动进入游戏」，跳过点「开始旅程」" in steps
          and [c["hwnd"] for c in env["clicked"]] == [LAUNCHER_HWND],
          str(env["clicked"]))
except Exception as e:  # noqa: BLE001
    check("蓝色块兜底测试（需要 cv2/numpy）", False, f"{type(e).__name__}: {e}")

env = make_env(button_ocr_text=None, button_image=None)
res = launch_game(**env["kwargs"](auto_enter=False, timeout=20.0))
steps = res.get("steps") or []
check("OCR/蓝色块都没有 → 经验坐标 (1285,864)",
      res.get("ok") is True and "按钮用经验坐标 (1285,864)" in steps
      and env["clicked"] and env["clicked"][0]["x"] == 1285
      and env["clicked"][0]["y"] == 864, str(steps))

# ── 5. postmessage 失败 → sendinput 兜底 ────────────────────────────────
print("\n输入兜底 / 开始旅程兜底")
env = make_env(postmessage_fail=True)
res = launch_game(**env["kwargs"](auto_enter=False, timeout=20.0))
steps = res.get("steps") or []
launcher_clicks = [c for c in env["clicked"] if c["hwnd"] == LAUNCHER_HWND]
check("postmessage 失败 → 退 sendinput 点击启动按钮",
      res.get("ok") is True and len(launcher_clicks) == 1
      and launcher_clicks[0]["backend"] == "sendinput"
      and (launcher_clicks[0]["x"], launcher_clicks[0]["y"]) == (700, 830),
      str(env["clicked"]))
check("兜底前把启动器置前", LAUNCHER_HWND in env["api"].foregrounds)

# OCR 没认出「开始旅程」，但 screen_state 判成 title → 经验坐标 (0.5W, 0.817H)
env = make_env(journey_ocr_text=None, game_state="title", journey_image=None)
res = launch_game(**env["kwargs"](timeout=10.0))
steps = res.get("steps") or []
game_clicks = [c for c in env["clicked"] if c["hwnd"] == GAME_HWND]
check("OCR 找不到「开始旅程」+ 画面状态 title → 经验坐标点击 (960,882)",
      res.get("ok") is True and "已点「开始旅程」" in steps
      and game_clicks and game_clicks[0]["backend"] == "sendinput"
      and (game_clicks[0]["x"], game_clicks[0]["y"]) == (960, 882),
      f"{game_clicks} / {steps[-2:]}")
check("点开始旅程走的是 sendinput，并且用到了 screen_state 判定",
      env["state_calls"] and len(env["state_calls"]) >= 1)

# ── 6. 超时分支 ────────────────────────────────────────────────────────
print("\n超时分支")
env = make_env(popen_adds_window=False)
res = launch_game(**env["kwargs"](timeout=2.0))
check("等不到启动器窗口 → ok=False + error",
      res.get("ok") is False and res.get("error") == "等不到启动器窗口"
      and (res.get("steps") or []) == [f"启动 {LAUNCHER}"], str(res))

env = make_env(game_ready_on_click=False)
res = launch_game(**env["kwargs"](timeout=3.0))
check("等不到游戏窗口 → ok=False + error，且已点过启动按钮",
      res.get("ok") is False and res.get("error") == "等不到游戏窗口"
      and any(s.startswith("点了 (") for s in (res.get("steps") or [])), str(res))

env = make_env(journey_ocr_text=None, game_state="unknown")
res = launch_game(**env["kwargs"](timeout=6.0))
steps = res.get("steps") or []
check("点「开始旅程」超时：游戏已启动所以 ok=True，steps 记超时",
      res.get("ok") is True and "点「开始旅程」超时" in steps
      and not any(s == "已点「开始旅程」" for s in steps), str(steps[-2:]))

# ── 7. Popen OSError（740 提权）原样抛出 ────────────────────────────────
print("\n异常透传")
env = make_env()
def bad_popen(*a, **k):
    raise OSError(740, "需要提升权限")

raised = False
try:
    launch_game(**env["kwargs"](popen=bad_popen))
except OSError as e:
    raised = (getattr(e, "winerror", None) == 740 or e.errno == 740)
check("Popen 的 OSError（winerror=740）原样抛给调用方", raised)

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
