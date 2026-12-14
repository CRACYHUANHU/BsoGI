"""测试：窗口匹配的"至少两条证据"规则（不依赖 pytest / 真游戏）。

这条规则是真踩出来的：IDE 窗口标题带"蓝色星原"就被误判成游戏窗口，
拿去做抓图和点击测试，结果白白折腾很久。

用法::

    python tests/test_window_rule.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.win32.window import AZUR_PROMILIA, WindowInfo, score_window

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def make(title="", cls="", exe="", hwnd=1):
    return WindowInfo(hwnd=hwnd, pid=hwnd, title=title, class_name=cls, exe_name=exe)


print("窗口匹配规则")
print("-" * 56)

# 真游戏：三条证据全中
s, why = score_window(make("蓝色星原：旅谣", "UnityWndClass", "AzurPromilia.exe"), AZUR_PROMILIA)
check("真游戏得分 ≥100", s >= 100, f"{s}")
check("真游戏理由含 exe", "exe" in why, why)

# 只有标题 —— 必须 0 分
s, why = score_window(make("蓝色星原攻略 - 浏览器", "Chrome_WidgetWin_1", "chrome.exe"), AZUR_PROMILIA)
check("只有标题得 0 分", s == 0.0, f"{s} / {why}")
check("给出证据不足说明", "证据不足" in why, why)

# 只有类名 —— 必须 0 分
s, why = score_window(make("某 Unity 程序", "UnityWndClass", "other.exe"), AZUR_PROMILIA)
check("只有类名得 0 分", s == 0.0, f"{s} / {why}")

# exe + 类名 —— 应当通过
s, why = score_window(make("Untitled", "UnityWndClass", "AzurPromilia.exe"), AZUR_PROMILIA)
check("exe+类名通过", s >= 100, f"{s} / {why}")

# exe + 标题 —— 应当通过
s, why = score_window(make("蓝色星原", "SomeOtherClass", "AzurPromilia.exe"), AZUR_PROMILIA)
check("exe+标题通过", s >= 100, f"{s} / {why}")

# 完全无关
s, why = score_window(make("记事本", "Notepad", "notepad.exe"), AZUR_PROMILIA)
check("无关窗口 0 分", s == 0.0, f"{s}")

# 大小写不敏感
s, why = score_window(make("蓝色星原", "UnityWndClass", "AZURPROMILIA.EXE"), AZUR_PROMILIA)
check("exe 名大小写不敏感", s >= 100, f"{s} / {why}")

# 前台加分不影响达标判定
s, _ = score_window(make("蓝色星原", "Chrome_WidgetWin_1", "chrome.exe"), AZUR_PROMILIA)
check("前台也救不了单一证据", s == 0.0, f"{s}")

# ── 路径提示：区分两份同名安装 ──────────────────────────────────────────
print("\n路径区分（官网版 / B服版）")
from bso_gi.win32.window import GameProfile  # noqa: E402

OFFICIAL = r"E:\AzurPromilia\AzurPromilia_Game\AzurPromilia.exe"
BILI = r"F:\AzurPromilia bilibili\AzurPromilia_Game\AzurPromilia.exe"

official_prof = GameProfile(
    name="x", exe_names=("azurpromilia.exe",), title_keywords=("蓝色星原",),
    class_names=("UnityWndClass",), path_hints=("e:\\azurpromilia\\",),
)


def make_path(path, hwnd=1):
    w = make("蓝色星原：旅谣", "UnityWndClass", "AzurPromilia.exe", hwnd)
    w.exe_path = path
    return w


s_off, why_off = score_window(make_path(OFFICIAL), official_prof)
s_bili, why_bili = score_window(make_path(BILI), official_prof)
check("官网版命中路径提示", "路径匹配" in why_off, why_off)
check("B服版不命中路径提示", "路径匹配" not in why_bili, why_bili)
check("官网版得分更高", s_off > s_bili, f"{s_off} vs {s_bili}")

# 不设 path_hints 时两版同分（先启动哪个用哪个）
s1, _ = score_window(make_path(OFFICIAL), AZUR_PROMILIA)
s2, _ = score_window(make_path(BILI), AZUR_PROMILIA)
check("不设 path_hints 时同分", s1 == s2, f"{s1} vs {s2}")

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
