"""测试：窗口保真 / 手动选窗生效 / 换窗口重绑（bso_gi.win32.window + bso_gi.app）。

不碰游戏、不需要 GUI：mock 窗口枚举 / 进程路径 / 创建时间 / 抓图 / 输入 / 帧缓冲。

覆盖：
1. 多候选选择：exe 精确匹配 + UnityWndClass 优先；path_hints 路径命中；前台 / 最近启动 tie-break；
   选择日志一行且节流（不每次轮询刷）；
2. window_from_hwnd：指定 hwnd 有效且是游戏窗口（exe 或 UnityWndClass）→ 选中；失效 / 非游戏 → None；
3. App.locate：优先 configs/app.yaml 的 window.hwnd；失效回退自动查找；带日志；
4. App 窗口变化跟随：rebind_window / ensure_window_binding 重建 capture/帧缓冲/input，
   旧 TaskContext 被更新（可用、缓存清掉）；同一窗口不重绑；新绑定失败旧绑定保持；
5. coordinator：窗口换了 → App 就地重绑（发 window 事件、不重建 App）；窗口消失且没有新窗口 →
   走原有「释放旧 App、下次重建」逻辑；ctx 拿到新窗口的 capture。

用法::

    python tests/test_window_binding.py
"""
from __future__ import annotations

import logging
import os
import sys
import time
from contextlib import contextmanager
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tempdir as _td  # noqa: E402  统一清理

import bso_gi.app as app_mod  # noqa: E402
import bso_gi.win32.window as wmod  # noqa: E402
from bso_gi.session import SessionStore as RealSessionStore  # noqa: E402
from bso_gi.tasks.base import Task, TaskResult  # noqa: E402
from bso_gi.tasks.coordinator import TaskCoordinator  # noqa: E402
from bso_gi.win32.window import (  # noqa: E402
    GameProfile,
    WindowInfo,
    find_game_window,
    score_window,
    select_game_window,
    window_from_hwnd,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


TMP = _td.tempdir("bso_winbind_")

PROFILE = GameProfile(
    name="测试游戏",
    exe_names=("azurpromilia.exe",),
    title_keywords=("蓝色星原",),
    class_names=("UnityWndClass",),
    path_hints=("e:\\azurpromilia\\", "f:\\azurpromilia bilibili\\"),
)
OFFICIAL_PATH = r"E:\AzurPromilia\azurpromilia.exe"
B_PATH = r"F:\AzurPromilia bilibili\azurpromilia.exe"


def mkwin(hwnd, *, path=B_PATH, title="蓝色星原：旅谣", cls="UnityWndClass",
          fg=False, create=100.0, exe=None, score=None):
    exe_name = exe if exe is not None else (path.rsplit("\\", 1)[-1] if path else "")
    w = WindowInfo(hwnd=hwnd, pid=hwnd, title=title, class_name=cls, exe_name=exe_name,
                   exe_path=path, is_foreground=fg, is_minimized=False,
                   client_rect=(0, 0, 1920, 1080), create_time=create)
    if score is None:
        w.score, w.reason = score_window(w, PROFILE)
    else:
        w.score = score
        w.reason = "测试"
    return w


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.INFO)
        self.messages = []

    def emit(self, record):
        try:
            self.messages.append(record.getMessage())
        except Exception:  # noqa: BLE001
            pass


@contextmanager
def capture_logs(*logger_names):
    handler = LogCapture()
    loggers = []
    for name in logger_names:
        lg = logging.getLogger(name)
        old_level = lg.level
        lg.setLevel(logging.INFO)
        lg.addHandler(handler)
        loggers.append((lg, old_level))
    try:
        yield handler
    finally:
        for lg, old_level in loggers:
            lg.removeHandler(handler)
            lg.setLevel(old_level)


print("窗口保真 / 手动选窗 / 换窗口重绑")
print("-" * 58)

# ════════════════════════════════════════════════════════════════════════
print("A. 多候选选择（window.py）")

# exe 精确匹配 + UnityWndClass 优先于「exe 精确 + 只有标题」
unity = mkwin(0x101, cls="UnityWndClass", fg=False)
title_only = mkwin(0x102, cls="OtherWnd", fg=True, create=300)
check("exe精确+UnityWndClass 分数高于 exe精确+仅标题",
      unity.score > title_only.score, f"{unity.score} vs {title_only.score}")
check("reason 标出 exe精确+UnityWndClass 优先",
      "exe精确+UnityWndClass" in unity.reason, unity.reason)
chosen = select_game_window([title_only, unity], PROFILE)
check("多候选时选 exe精确+UnityWndClass 的窗口",
      chosen is not None and chosen.hwnd == 0x101, str(chosen))
check("只有 1 条证据（exe 命中但标题/类名都不对）→ 0 分不入选",
      mkwin(0x103, cls="OtherWnd", title="无关标题").score == 0.0
      and select_game_window([mkwin(0x104, cls="OtherWnd", title="无关标题")], PROFILE) is None)

# 官服 / B服 同时开着：两个都命中 path_hints（app.yaml 里两条都配了）→ 最近启动挑 B服
official = mkwin(0x201, path=OFFICIAL_PATH, create=100.0)
b_server = mkwin(0x202, path=B_PATH, create=200.0)
chosen = select_game_window([official, b_server], PROFILE)
check("官服+B服都开着（都命中 path_hints）→ 最近启动的 B服 胜出",
      chosen is not None and chosen.hwnd == 0x202, str(chosen and (chosen.hwnd, chosen.reason)))
check("选择理由里说明 多候选 / 路径 / 最近启动",
      chosen is not None and "多候选 2 个" in chosen.reason
      and "path_hints" in chosen.reason and "bilibili" in chosen.reason
      and "最近启动" in chosen.reason, chosen.reason if chosen else "")

# 前台优先于「最近启动」
official2 = mkwin(0x203, path=OFFICIAL_PATH, create=300.0, fg=True)
b2 = mkwin(0x204, path=B_PATH, create=200.0, fg=False)
chosen = select_game_window([official2, b2], PROFILE)
check("同分时前台优先", chosen is not None and chosen.hwnd == 0x203,
      str(chosen and (chosen.hwnd, chosen.reason)))
check("前台选择的理由里标出 前台", chosen is not None and "前台" in chosen.reason,
      chosen.reason if chosen else "")

# path_hints 只配了 B服：即使官服在前台，B服路径命中加分最多
profile_b_only = GameProfile(
    name="测试游戏", exe_names=("azurpromilia.exe",), title_keywords=("蓝色星原",),
    class_names=("UnityWndClass",), path_hints=("f:\\azurpromilia bilibili\\",))
official_fg = mkwin(0x205, path=OFFICIAL_PATH, create=400.0, fg=True)
b_bg = mkwin(0x206, path=B_PATH, create=200.0, fg=False)
for w in (official_fg, b_bg):
    w.score, w.reason = score_window(w, profile_b_only)
chosen = select_game_window([official_fg, b_bg], profile_b_only)
check("path_hints 命中 B服路径 → 后台的 B服也赢前台官服",
      chosen is not None and chosen.hwnd == 0x206, str(chosen and (chosen.hwnd, chosen.score)))
check("理由写明命中 path_hints 的具体片段",
      chosen is not None and "path_hints" in chosen.reason and "bilibili" in chosen.reason,
      chosen.reason if chosen else "")

# ════════════════════════════════════════════════════════════════════════
print("\nB. find_game_window / window_from_hwnd（mock 枚举与进程）")


class RectRect:
    def __init__(self, w, h):
        self.width = w
        self.height = h

    def as_tuple(self):
        return (0, 0, self.width, self.height)


class FakeWinApi:
    def __init__(self, windows):
        self.windows = windows
        self.user32 = SimpleNamespace(
            IsWindow=lambda h: self._get(h) is not None,
            IsWindowVisible=lambda h: bool((self._get(h) or {}).get("visible", True)),
            GetWindowLongW=lambda h, idx: 0,
            GetWindow=lambda h, cmd: 0,
            IsIconic=lambda h: bool((self._get(h) or {}).get("minimized", False)),
            ShowWindow=lambda h, cmd: None,
        )

    def _get(self, h):
        return next((w for w in self.windows if w["hwnd"] == h), None)

    def enum_windows(self, visible_only=True):
        return [w["hwnd"] for w in self.windows
                if not visible_only or w.get("visible", True)]

    def get_window_process_id(self, h):
        return (self._get(h) or {}).get("pid", 0)

    def get_client_rect(self, h):
        w = self._get(h) or {}
        return RectRect(w.get("w", 1920), w.get("h", 1080))

    def get_window_text(self, h):
        return (self._get(h) or {}).get("title", "")

    def get_class_name(self, h):
        return (self._get(h) or {}).get("cls", "")

    def is_foreground(self, h):
        return bool((self._get(h) or {}).get("fg", False))


WIN_ROWS = [
    {"hwnd": 0x301, "pid": 301, "path": OFFICIAL_PATH, "title": "蓝色星原：旅谣",
     "cls": "UnityWndClass", "fg": False, "create": 120.0, "w": 1920, "h": 1080},
    {"hwnd": 0x302, "pid": 302, "path": B_PATH, "title": "蓝色星原：旅谣",
     "cls": "UnityWndClass", "fg": False, "create": 220.0, "w": 1920, "h": 1080},
]


@contextmanager
def window_fakes(rows):
    api = FakeWinApi(rows)
    pmap = {w["pid"]: w.get("path", "") for w in rows}
    tmap = {w["pid"]: w.get("create", 0.0) for w in rows}
    orig = (wmod.api, wmod._query_image_name, wmod._query_process_create_time)
    wmod.api = api
    wmod._query_image_name = lambda pid: pmap.get(pid, "")
    wmod._query_process_create_time = lambda pid: tmap.get(pid, 0.0)
    wmod._SELECT_SIG_LAST = None
    wmod._CAND_SIG_LAST = None
    try:
        yield api
    finally:
        wmod.api, wmod._query_image_name, wmod._query_process_create_time = orig


with window_fakes(WIN_ROWS), capture_logs("bso_gi.win32.window") as logs:
    w = find_game_window(PROFILE)
    check("find_game_window：多候选里挑中 B服路径（0x302）",
          w is not None and w.hwnd == 0x302, str(w and (w.hwnd, w.reason)))
    n1 = len(logs.messages)
    check("选择结果写一行 INFO 日志（含 hwnd / 原因 / 候选数）",
          n1 >= 1 and any("选择游戏窗口" in m and "0x302" in m and "候选 2 个" in m
                          for m in logs.messages), str(logs.messages))
    find_game_window(PROFILE)
    find_game_window(PROFILE)
    check("同一结果反复轮询不重复刷日志", len(logs.messages) == n1,
          f"{n1} -> {len(logs.messages)}")
    # 前台换成官服 → 选择变化 → 再打一行
    WIN_ROWS[0]["fg"] = True
    w2 = find_game_window(PROFILE)
    check("前台变化导致选中变化（0x301）并重新打日志",
          w2 is not None and w2.hwnd == 0x301 and len(logs.messages) > n1,
          str(w2 and (w2.hwnd, w2.reason)))
    WIN_ROWS[0]["fg"] = False

# window_from_hwnd：有效 / 失效 / 非游戏
with window_fakes(WIN_ROWS):
    got = window_from_hwnd(0x302, PROFILE)
    check("window_from_hwnd：有效游戏窗口 → 返回 WindowInfo（reason 注明指定）",
          got is not None and got.hwnd == 0x302
          and got.reason.startswith("app.yaml window.hwnd 指定"), str(got and got.reason))
    check("window_from_hwnd：hwnd 已不存在 → None", window_from_hwnd(0x399, PROFILE) is None)
    check("window_from_hwnd：hwnd=0 / 负数 → None",
          window_from_hwnd(0, PROFILE) is None and window_from_hwnd(-5, PROFILE) is None)
    ROWS_EXTRA = [
        {"hwnd": 0x401, "pid": 401, "path": r"C:\Windows\notepad.exe", "title": "记事本",
         "cls": "Notepad", "fg": False, "create": 1.0},
        {"hwnd": 0x402, "pid": 402, "path": "", "title": "蓝色星原", "cls": "UnityWndClass",
         "fg": False, "create": 2.0},
        {"hwnd": 0x403, "pid": 403, "path": r"C:\Tools\azurpromilia.exe", "title": "蓝色星原",
         "cls": "OtherWnd", "fg": False, "create": 3.0},
    ]
    with window_fakes(ROWS_EXTRA):
        check("window_from_hwnd：非游戏窗口（记事本）→ None",
              window_from_hwnd(0x401, PROFILE) is None)
        check("window_from_hwnd：类名 UnityWndClass（路径读不到）也选它",
              window_from_hwnd(0x402, PROFILE) is not None
              and window_from_hwnd(0x402, PROFILE).hwnd == 0x402)
        check("window_from_hwnd：exe 是 azurpromilia.exe（类名不对）也选它",
              window_from_hwnd(0x403, PROFILE) is not None
              and window_from_hwnd(0x403, PROFILE).hwnd == 0x403)

# ════════════════════════════════════════════════════════════════════════
print("\nC. App.locate：app.yaml window.hwnd 优先 / 失效回退")


class FakeBindingCapture:
    instances = []
    fail_hwnds = set()

    def __init__(self, hwnd, backend="auto"):
        self.hwnd = int(hwnd)
        if self.hwnd in FakeBindingCapture.fail_hwnds:
            raise RuntimeError(f"capture failed for 0x{self.hwnd:X}")
        self.backend = SimpleNamespace(name=backend or "auto")
        self.started = False
        self.stopped = False
        FakeBindingCapture.instances.append(self)

    def start(self):
        self.started = True
        return self

    def stop(self):
        self.stopped = True

    def grab(self):
        return SimpleNamespace(image=None, tag=f"cap-0x{self.hwnd:X}")


class FakeBindingBuffer:
    instances = []

    def __init__(self, capture, **kw):
        self.capture = capture
        self.started = False
        self.stopped = False
        self.frame = SimpleNamespace(tag=f"buf-0x{capture.hwnd:X}")
        FakeBindingBuffer.instances.append(self)

    def start(self):
        self.started = True
        return self

    def stop(self):
        self.stopped = True

    def get(self, force=False):
        return self.frame


class FakeBindingInput:
    instances = []

    def __init__(self, hwnd, backend="auto", **kw):
        self.hwnd = int(hwnd)
        self.backend = backend
        self.kw = kw
        self.started = False
        self.closed = False
        FakeBindingInput.instances.append(self)

    def start(self):
        self.started = True

    def close(self):
        self.closed = True


class FakeAppConfig:
    def __init__(self, hwnd=0, path_hints=None):
        self.window = SimpleNamespace(
            hwnd=int(hwnd), exe_names=["azurpromilia.exe"],
            title_keywords=["蓝色星原"],
            class_names=["UnityWndClass"],
            path_hints=list(path_hints if path_hints is not None
                            else ["e:\\azurpromilia\\", "f:\\azurpromilia bilibili\\"]),
        )
        self.input = SimpleNamespace(focus_on_demand=False, key_mode="vk", backend="auto")
        self.capture = SimpleNamespace(backend="auto")
        self.hotkey = SimpleNamespace(enabled=False)


def wininfo(hwnd, path=B_PATH, title="蓝色星原：旅谣", cls="UnityWndClass",
            minimized=False, reason="app.yaml window.hwnd 指定；exe 精确匹配"):
    return WindowInfo(hwnd=hwnd, pid=hwnd, title=title, class_name=cls,
                      exe_name=path.rsplit("\\", 1)[-1] if path else "",
                      exe_path=path, is_foreground=False, is_minimized=minimized,
                      client_rect=(0, 0, 1920, 1080), score=120.0, reason=reason,
                      create_time=100.0)


class AppHarness:
    def __init__(self, cfg):
        self.cfg = cfg
        self.window_by_hwnd = {}
        self.find_window = None
        self.alive = set()
        self.wfh_calls = []
        self.find_calls = []
        self.profiles = []
        self.api = SimpleNamespace(
            set_process_dpi_aware=lambda: None,
            user32=SimpleNamespace(
                IsWindow=lambda h: int(h) in self.alive,
                ShowWindow=lambda h, cmd: None,
            ),
        )

    def fake_window_from_hwnd(self, hwnd, profile=None):
        self.wfh_calls.append(int(hwnd))
        self.profiles.append(profile)
        return self.window_by_hwnd.get(int(hwnd))

    def fake_find_game_window(self, profile=None, min_score=39.0):
        self.find_calls.append(profile)
        self.profiles.append(profile)
        return self.find_window


@contextmanager
def patched_app(harness):
    import bso_gi.capture.buffer as buffer_mod
    FakeBindingCapture.instances = []
    FakeBindingCapture.fail_hwnds = set()
    FakeBindingBuffer.instances = []
    FakeBindingInput.instances = []
    orig = (
        app_mod.AppConfig, app_mod.SessionStore, app_mod.ensure_dirs, app_mod.api,
        app_mod.ScreenCapture, app_mod.InputController, app_mod.find_game_window,
        app_mod.window_from_hwnd, buffer_mod.FrameBuffer,
    )
    sid = abs(hash(id(harness)))
    app_mod.AppConfig = SimpleNamespace(load=lambda path=None: harness.cfg)
    app_mod.SessionStore = lambda: RealSessionStore(
        path=os.path.join(TMP, f"session_{sid}.jsonl"), keep=50)
    app_mod.ensure_dirs = lambda: None
    app_mod.api = harness.api
    app_mod.ScreenCapture = FakeBindingCapture
    app_mod.InputController = FakeBindingInput
    app_mod.find_game_window = harness.fake_find_game_window
    app_mod.window_from_hwnd = harness.fake_window_from_hwnd
    buffer_mod.FrameBuffer = FakeBindingBuffer
    try:
        yield harness
    finally:
        (app_mod.AppConfig, app_mod.SessionStore, app_mod.ensure_dirs, app_mod.api,
         app_mod.ScreenCapture, app_mod.InputController, app_mod.find_game_window,
         app_mod.window_from_hwnd, buffer_mod.FrameBuffer) = orig


# 1) hwnd 指定生效（不调用自动查找）
harness = AppHarness(FakeAppConfig(hwnd=0x11))
harness.window_by_hwnd[0x11] = wininfo(0x11)
harness.find_window = wininfo(0x22, path=OFFICIAL_PATH)
harness.alive = {0x11, 0x22}
with patched_app(harness), capture_logs("bso_gi.app") as alogs:
    app = app_mod.App()
    w = app.locate()
check("App.locate：config window.hwnd 有效 → 直接用（不自动查找）",
      w.hwnd == 0x11 and harness.wfh_calls == [0x11] and harness.find_calls == [],
      f"hwnd={w.hwnd} wfh={harness.wfh_calls} find={len(harness.find_calls)}")
check("App.locate：profile 带上 config 的 exe_names / class_names / path_hints",
      harness.profiles and harness.profiles[0].exe_names == ("azurpromilia.exe",)
      and harness.profiles[0].class_names == ("UnityWndClass",)
      and "f:\\azurpromilia bilibili\\" in harness.profiles[0].path_hints,
      str(harness.profiles[0] if harness.profiles else None))
check("App.locate：日志说明用了 app.yaml window.hwnd（含 hwnd 与理由）",
      any("window.hwnd=0x11" in m and "app.yaml" in m and "0x11" in m
          for m in alogs.messages), str(alogs.messages))

# 2) hwnd 失效 → 回退自动查找 + 日志
harness = AppHarness(FakeAppConfig(hwnd=0x11))
harness.window_by_hwnd = {}          # 0x11 已失效
harness.find_window = wininfo(0x22, path=OFFICIAL_PATH, reason="exe 精确匹配,标题关键字,Unity 窗口类")
harness.alive = {0x22}
with patched_app(harness), capture_logs("bso_gi.app") as alogs:
    app = app_mod.App()
    w = app.locate()
check("App.locate：config hwnd 失效 → 回退 find_game_window",
      w.hwnd == 0x22 and harness.wfh_calls == [0x11] and len(harness.find_calls) == 1)
check("App.locate：失效回退写日志（失效原因 + 自动查找结果）",
      any("已失效" in m and "回退自动查找" in m for m in alogs.messages)
      and any("自动查找" in m and "0x22" in m for m in alogs.messages),
      str(alogs.messages))

# 3) 都没有 → AppError
harness = AppHarness(FakeAppConfig(hwnd=0))
harness.alive = set()
raised = False
with patched_app(harness), capture_logs("bso_gi.app"):
    app = app_mod.App()
    try:
        app.locate()
    except app_mod.AppError:
        raised = True
check("App.locate：都没有 → AppError", raised)

# ════════════════════════════════════════════════════════════════════════
print("\nD. App 窗口变化跟随（rebind / ensure_window_binding）")

harness = AppHarness(FakeAppConfig(hwnd=0))
harness.find_window = wininfo(0x11, reason="exe 精确匹配,标题关键字,Unity 窗口类")
harness.alive = {0x11}
with patched_app(harness), capture_logs("bso_gi.app"):
    app = app_mod.App()
    app.start_resources()
    check("start_resources：绑定第一个窗口 0x11",
          app.window.hwnd == 0x11 and app.resources_started
          and app.capture.hwnd == 0x11 and app.input.hwnd == 0x11
          and app.frames.capture is app.capture
          and app.window_alive() is True)
    cap11 = app.capture
    buf11 = app.frames
    in11 = app.input

    ctx1 = app.new_context(run_id="run-1")
    ctx1._step = {"frame": "旧帧"}      # 模拟缓存了旧窗口的一帧
    check("new_context：ctx 拿到当前窗口的 capture / input / 帧缓冲",
          ctx1.capture is cap11 and ctx1.input is in11 and ctx1.frame_source is buf11)
    check("ctx.grab() 走帧缓冲（0x11）",
          ctx1.grab().tag == "buf-0x11", ctx1.grab().tag)
    check("同一个窗口时 ensure_window_binding 不重绑",
          app.ensure_window_binding() is False and app.capture is cap11)

    # 窗口切换：0x11 → 0x22
    harness.find_window = wininfo(0x22)
    harness.alive = {0x11, 0x22}
    changed = app.ensure_window_binding()
    cap22 = app.capture
    check("窗口换成 0x22 → ensure_window_binding 触发重绑",
          changed is True and app.window.hwnd == 0x22 and cap22 is not cap11
          and cap22.hwnd == 0x22 and app.input.hwnd == 0x22
          and app.frames.capture is cap22)
    check("旧 capture / 帧缓冲 / input 被停掉",
          cap11.stopped and buf11.stopped and in11.closed and not cap22.stopped)
    check("旧 TaskContext 跟着改指向新对象（保持 ctx 可用）",
          ctx1.capture is cap22 and ctx1.input is app.input
          and ctx1.frame_source is app.frames)
    check("旧 ctx 的帧缓存已清（invalidate）", ctx1._step == {})
    check("旧 ctx 现在抓到的是新窗口的帧",
          ctx1.grab().tag == "buf-0x22", ctx1.grab().tag)

    ctx2 = app.new_context(run_id="run-2")
    check("新 ctx 直接拿新窗口绑定",
          ctx2.capture is cap22 and ctx2.input.hwnd == 0x22)
    check("两代 ctx 都被跟踪（weakref）",
          all(r() is not None for r in app._contexts) and len(app._contexts) == 2)

    # rebind_window() 不给 window → 自动找目标；同 hwnd 不重绑
    harness.find_window = wininfo(0x22)
    n_caps = len(FakeBindingCapture.instances)
    check("rebind_window()：目标还是 0x22 → 不重绑",
          app.rebind_window() is False and len(FakeBindingCapture.instances) == n_caps
          and app.capture is cap22)

    harness.find_window = wininfo(0x33)
    harness.alive = {0x22, 0x33}
    check("rebind_window()：自动找到 0x33 → 重绑",
          app.rebind_window(reason="test") is True and app.window.hwnd == 0x33
          and app.capture.hwnd == 0x33 and cap22.stopped
          and ctx1.capture is app.capture and ctx2.capture is app.capture)

    # 旧窗口失效 + 新窗口出现 → 重绑（不是释放 App）
    harness.alive = {0x44}
    harness.find_window = wininfo(0x44)
    cap33 = app.capture
    check("旧窗口失效但新窗口已出现 → 就地重绑到 0x44",
          app.window_alive() is False and app.ensure_window_binding() is True
          and app.window.hwnd == 0x44 and app.capture.hwnd == 0x44 and cap33.stopped)

    # 没有目标窗口 → 不动（窗口消失交给 coordinator 走「释放 App」逻辑）
    harness.find_window = None
    keep_cap = app.capture
    check("没有目标窗口 → ensure_window_binding 返回 False、保持现有绑定",
          app.ensure_window_binding() is False and app.capture is keep_cap
          and app.window.hwnd == 0x44)

    # 新绑定创建失败 → 旧绑定保持不动
    FakeBindingCapture.fail_hwnds = {0x55}
    harness.find_window = wininfo(0x55)
    harness.alive = {0x44, 0x55}
    try:
        app.rebind_window(wininfo(0x55))
        failed_raised = False
    except Exception:
        failed_raised = True
    check("新窗口绑定失败 → 抛异常，旧绑定不被停、window 不变",
          failed_raised and app.window.hwnd == 0x44 and app.capture is keep_cap
          and not keep_cap.stopped)
    check("rebind 失败时 ensure_window_binding 吞异常返回 False（不让任务崩）",
          app.ensure_window_binding() is False and app.window.hwnd == 0x44)
    FakeBindingCapture.fail_hwnds = set()

    app.stop_resources()
    check("stop_resources：释放绑定、window 置空",
          app.capture is None and app.window is None and not app.resources_started
          and app.window_alive() is False and app.ensure_window_binding() is False)

app_empty = None
harness_empty = AppHarness(FakeAppConfig(hwnd=0))
with patched_app(harness_empty):
    app_empty = app_mod.App()
check("未启动时 window_alive()=False", app_empty.window_alive() is False)

# ════════════════════════════════════════════════════════════════════════
print("\nE. coordinator 集成：换窗口就地重绑 / 窗口消失走原释放逻辑")


class ProbeTask(Task):
    default_enabled = True

    def __init__(self, name, log):
        super().__init__({"enabled": True})
        self.name = name
        self.label = name
        self.log = log

    def run(self, ctx):
        self.log.append((self.name, getattr(ctx.capture, "hwnd", None)))
        return TaskResult.done("ok")


harness = AppHarness(FakeAppConfig(hwnd=0))
harness.find_window = wininfo(0x11, reason="exe 精确匹配,标题关键字,Unity 窗口类")
harness.alive = {0x11}
run_log = []
events = []
with patched_app(harness), capture_logs("bso_gi.app"):
    coord = TaskCoordinator(
        app_factory=lambda: app_mod.App(),
        task_factory=lambda n: None,
        tasks_provider=lambda cfg: [],
        session=RealSessionStore(path=os.path.join(TMP, "coord_session.jsonl"), keep=50),
        on_event=events.append,
        prepare=lambda ctx: None,
        game_ready_detector=lambda frame: "main_hud",   # 窗口绑定测试不跑画面状态 OCR
    )
    t1 = ProbeTask("t1", run_log)
    t2 = ProbeTask("t2", run_log)
    coord.run_pipeline([t1, t2], source="pipeline")
    coord.wait_idle(5.0)
    check("pipeline 第一个任务用初始窗口 0x11",
          run_log and run_log[0] == ("t1", 0x11), str(run_log))
    check("两个任务同一初始窗口", len(run_log) == 2 and run_log[1][1] == 0x11,
          str(run_log))

    # 运行中窗口切换（0x11 → 0x22）→ 下一个任务拿到新窗口（new_context 触发重绑）
    harness.find_window = wininfo(0x22)
    harness.alive = {0x11, 0x22}
    t3 = ProbeTask("t3", run_log)
    t4 = ProbeTask("t4", run_log)
    coord.run_pipeline([t3, t4], source="pipeline")
    coord.wait_idle(5.0)
    check("窗口切换后新任务用新窗口 0x22（ctx 拿到新 capture）",
          run_log[-2:] == [("t3", 0x22), ("t4", 0x22)], str(run_log))
    app_inst = coord.app
    check("App 没有重建（同一个 App 实例就地重绑）",
          app_inst is not None and app_inst.window.hwnd == 0x22
          and app_inst.capture.hwnd == 0x22 and len(FakeBindingCapture.instances) == 2,
          str([c.hwnd for c in FakeBindingCapture.instances]))

    # coordinator 的 _ensure_app 也会调 ensure_window_binding：再切 0x33 → 发 window 事件
    harness.find_window = wininfo(0x33)
    harness.alive = {0x22, 0x33}
    t5 = ProbeTask("t5", run_log)
    coord.run_pipeline([t5], source="pipeline")
    coord.wait_idle(5.0)
    check("窗口再切 0x33 → 新任务用 0x33 且发 window 事件（已重绑）",
          run_log[-1] == ("t5", 0x33)
          and any(e.kind == "window" and "重绑" in e.message for e in events),
          str([ (e.kind, e.message) for e in events ]))

    # 窗口消失且没有新窗口 → 走原有「释放旧 App → 新建 App 启动失败报错」逻辑
    harness.find_window = None
    harness.alive = set()
    n_before = len(FakeBindingCapture.instances)
    t6 = ProbeTask("t6", run_log)
    events.clear()
    coord.run_pipeline([t6], source="pipeline")
    coord.wait_idle(5.0)
    check("窗口消失且没有新窗口 → 不跑任务、发 window 消失事件 + error",
          not any(name == "t6" for name, _h in run_log)
          and any(e.kind == "window" and "已消失" in e.message for e in events)
          and any(e.kind == "error" for e in events),
          str([(e.kind, e.message) for e in events]))
    check("旧窗口的 capture 被释放（原有 release 逻辑，不重复造）",
          FakeBindingCapture.instances[n_before - 1].hwnd == 0x33
          and FakeBindingCapture.instances[n_before - 1].stopped)
coord.shutdown()

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
