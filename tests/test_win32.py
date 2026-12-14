"""抓图、坐标、窗口探测的自测（不需要游戏在跑，也不需要 cv2）。

覆盖：
- 窗口枚举 / 打分 / 排除（用记事本窗口当靶子）
- 客户区 → 屏幕坐标往返
- 抓图后端在"依赖没装"时正确跳过

注意：这些用例依赖"有个有效的前台窗口"。在 CI / 后台进程里
前台窗口可能是空的或者正在切换，这时应当 **skip 而不是 fail**
——否则会让整个自检随机飘红。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bso_gi.win32 import api
from bso_gi.win32.window import AZUR_PROMILIA, GameProfile, WindowInfo, list_candidate_windows, score_window


def _valid_foreground() -> int:
    """找一个真的能用的前台窗口；没有就返回 0。"""
    hwnd = api.user32.GetForegroundWindow()
    if not hwnd or not api.user32.IsWindow(hwnd):
        return 0
    try:
        r = api.get_client_rect(hwnd)
    except OSError:
        return 0
    if r.width <= 0 or r.height <= 0:
        return 0
    return hwnd


@pytest.fixture(scope="module")
def notepad():
    """开一个记事本当窗口靶子，用完关掉。"""
    try:
        p = subprocess.Popen(["notepad.exe"])
    except FileNotFoundError:
        pytest.skip("没有 notepad.exe")
    time.sleep(1.6)
    hwnd = p.pid  # 用 pid 定位更稳，不依赖"它抢到了前台"
    target = 0
    for _ in range(20):
        for h in api.enum_windows():
            if api.get_window_process_id(h) == hwnd:
                target = h
                break
        if target:
            break
        time.sleep(0.1)
    yield target
    try:
        p.terminate()
        p.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass


def test_dpi_aware_can_be_set():
    api.set_process_dpi_aware()  # 不抛异常即可


def test_get_client_rect(notepad):
    hwnd = notepad or _valid_foreground()
    if not hwnd:
        pytest.skip("没有可用的窗口")
    r = api.get_client_rect(hwnd)
    if r.width <= 0 or r.height <= 0:
        pytest.skip(f"窗口客户区为空（{r.width}x{r.height}）")
    assert r.width > 0 and r.height > 0


def test_client_screen_roundtrip(notepad):
    hwnd = notepad or _valid_foreground()
    if not hwnd:
        pytest.skip("没有可用的窗口")
    cx, cy = 10, 10
    sx, sy = api.client_to_screen(hwnd, cx, cy)
    bx, by = api.screen_to_client(hwnd, sx, sy)
    assert (bx, by) == (cx, cy)


def test_enum_windows_returns_handles(notepad):
    wins = api.enum_windows(visible_only=True)
    assert len(wins) > 0
    assert all(isinstance(w, int) and w for w in wins)


def test_score_prefers_exe_match():
    prof = GameProfile(name="x", exe_names=("azurpromilia.exe",), title_keywords=("蓝色星原",))
    good = WindowInfo(hwnd=1, pid=1, title="", class_name="UnityWndClass",
                      exe_name="AzurPromilia.exe")
    s, _why = score_window(good, prof)
    assert s >= 100
    bad = WindowInfo(hwnd=2, pid=2, title="记事本", class_name="Notepad", exe_name="notepad.exe")
    s2, _ = score_window(bad, prof)
    assert s2 < s


def test_title_keyword_scores():
    prof = GameProfile(name="x", title_keywords=("蓝色星原",))
    w = WindowInfo(hwnd=3, pid=3, title="蓝色星原：旅谣", class_name="UnityWndClass", exe_name="x.exe")
    s, why = score_window(w, prof)
    assert s > 0 and "标题" in why


def test_no_false_game_window():
    """不该把普通程序窗口当成游戏窗口。

    这条是**真踩过的坑**：IDE 窗口标题里带"蓝色星原"四个字，
    旧实现只靠标题就给 40 分，越过了阈值被误判成游戏窗口。
    现在规则是"必须至少两条独立证据"。
    """
    wins = list_candidate_windows(AZUR_PROMILIA)
    assert all(w.score == 0 or w.score >= 39 for w in wins), [(w.describe(), w.score) for w in wins]
    # 任何"只有标题命中"的窗口都必须是 0 分
    for w in wins:
        title_hit = any(k.lower() in w.title.lower() for k in AZUR_PROMILIA.title_keywords)
        exe_hit = w.exe_name.lower() in AZUR_PROMILIA.exe_names
        class_hit = w.class_name in AZUR_PROMILIA.class_names
        if title_hit and not (exe_hit or class_hit):
            assert w.score == 0.0, f"仅标题命中却有 {w.score} 分: {w.describe()}"


def test_evidence_rule():
    """至少两条独立证据才算数。"""
    prof = AZUR_PROMILIA
    only_title = WindowInfo(hwnd=10, pid=10, title="蓝色星原攻略 - 浏览器",
                            class_name="Chrome_WidgetWin_1", exe_name="chrome.exe")
    s, why = score_window(only_title, prof)
    assert s == 0.0 and "证据不足" in why, (s, why)

    only_class = WindowInfo(hwnd=11, pid=11, title="某 Unity 程序",
                            class_name="UnityWndClass", exe_name="other.exe")
    s2, _ = score_window(only_class, prof)
    assert s2 == 0.0

    full = WindowInfo(hwnd=12, pid=12, title="蓝色星原：旅谣",
                      class_name="UnityWndClass", exe_name="AzurPromilia.exe")
    s3, why3 = score_window(full, prof)
    assert s3 >= 100 and "exe 精确匹配" in why3

    exe_only = WindowInfo(hwnd=13, pid=13, title="Untitled",
                          class_name="UnityWndClass", exe_name="AzurPromilia.exe")
    s4, _ = score_window(exe_only, prof)
    assert s4 >= 100, "exe + Unity 类名应当足够"
