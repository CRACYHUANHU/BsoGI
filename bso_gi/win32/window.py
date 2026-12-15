"""进程定位：找到蓝色星原的游戏窗口。

匹配策略由宽到窄：
1. 可执行文件名（AzurPromilia.exe）
2. 窗口标题关键字（蓝色星原 / Azur / Promilia）
3. 窗口类名（UnityWndClass）
4. 启动器窗口（launcher.exe）——用于提示"还没进游戏"

结果按"最可信"排序：exe 精确匹配 > 标题匹配 > 类名匹配。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from dataclasses import dataclass, field
from typing import Iterable, Optional

from . import api
from .defines import GA_ROOT, GW_OWNER, SW_SHOWNORMAL, WS_EX_TOOLWINDOW

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def _query_image_name(pid: int) -> str:
    """取进程完整路径（取不到返回空串）。"""
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(h)


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    title: str
    class_name: str
    exe_name: str
    exe_path: str = ""
    is_foreground: bool = False
    is_minimized: bool = False
    client_rect: tuple[int, int, int, int] = field(default=(0, 0, 0, 0))
    score: float = 0.0
    reason: str = ""

    @property
    def client_size(self) -> tuple[int, int]:
        return (self.client_rect[2], self.client_rect[3])

    def describe(self) -> str:
        w, h = self.client_size
        return (
            f"hwnd=0x{self.hwnd:X} pid={self.pid} exe={self.exe_name} "
            f"class={self.class_name} title={self.title!r} client={w}x{h}"
        )


@dataclass
class GameProfile:
    """一个游戏的识别特征。"""

    name: str
    exe_names: tuple[str, ...] = ()
    title_keywords: tuple[str, ...] = ()
    class_names: tuple[str, ...] = ("UnityWndClass",)
    # 可执行文件完整路径里包含这些片段之一才算（区分同名的多个安装）
    path_hints: tuple[str, ...] = ()
    min_width: int = 640
    min_height: int = 360


AZUR_PROMILIA = GameProfile(
    name="Azur Promilia",
    exe_names=("azurpromilia.exe", "azurpromilia_bs.exe"),
    title_keywords=("蓝色星原", "旅谣", "azur promilia", "azurpromilia", "アズールプロミリア"),
    class_names=("UnityWndClass",),
    min_width=640,
    min_height=360,
)


def _is_plausible_game_window(hwnd: int, profile: GameProfile) -> bool:
    if not api.user32.IsWindowVisible(hwnd):
        return False
    # 排除工具窗口
    ex_style = api.user32.GetWindowLongW(hwnd, -20)
    if ex_style & WS_EX_TOOLWINDOW:
        return False
    # 排除被拥有的窗口（弹窗、子面板）
    if api.user32.GetWindow(hwnd, GW_OWNER):
        return False
    try:
        r = api.get_client_rect(hwnd)
    except OSError:
        return False
    if r.width < profile.min_width or r.height < profile.min_height:
        return False
    return True


def score_window(info: WindowInfo, profile: GameProfile) -> tuple[float, str]:
    """给窗口打分。**单靠标题命中不足以认定是游戏窗口**。

    教训：IDE 的窗口标题里带了"蓝色星原"四个字，就靠标题拿 40 分越过了阈值，
    被误判成游戏窗口。所以规则改成"**必须至少两条证据**"：
    只有标题对上、exe 和类名都不对 → 打 0 分。
    """
    score = 0.0
    reasons: list[str] = []
    exe = info.exe_name.lower()
    title = info.title.lower()

    exe_hit = exe in profile.exe_names or any(k in exe for k in profile.exe_names)
    title_hit = any(k.lower() in title for k in profile.title_keywords)
    class_hit = info.class_name in profile.class_names

    if exe in profile.exe_names:
        score += 100
        reasons.append("exe 精确匹配")
    elif any(k in exe for k in profile.exe_names):
        score += 70
        reasons.append("exe 名称包含")
    if title_hit:
        score += 40
        reasons.append("标题关键字")
    if class_hit:
        score += 25
        reasons.append("Unity 窗口类")
    if info.is_foreground:
        score += 5
        reasons.append("前台")

    # 关键约束：至少两条独立证据才算数
    evidence = sum((exe_hit, title_hit, class_hit))
    if evidence < 2:
        return 0.0, f"证据不足（只有 {evidence} 条：{', '.join(reasons) or '无'}）"

    # 路径提示：装了两份同名游戏时用它区分（比如官网版 / B服版）
    if profile.path_hints and info.exe_path:
        low = info.exe_path.lower().replace("/", "\\")
        if any(h.lower() in low for h in profile.path_hints):
            score += 15
            reasons.append("路径匹配")

    return score, ",".join(reasons)


def list_candidate_windows(profile: GameProfile = AZUR_PROMILIA) -> list[WindowInfo]:
    """列出所有可能是游戏窗口的候选，按可信度排序。"""
    out: list[WindowInfo] = []
    for hwnd in api.enum_windows(visible_only=True):
        if not _is_plausible_game_window(hwnd, profile):
            continue
        pid = api.get_window_process_id(hwnd)
        if not pid:
            continue
        path = _query_image_name(pid)
        exe = path.rsplit("\\", 1)[-1] if path else ""
        try:
            rect = api.get_client_rect(hwnd)
            cr = rect.as_tuple()
        except OSError:
            cr = (0, 0, 0, 0)
        info = WindowInfo(
            hwnd=hwnd,
            pid=pid,
            title=api.get_window_text(hwnd),
            class_name=api.get_class_name(hwnd),
            exe_name=exe,
            exe_path=path,
            is_foreground=api.is_foreground(hwnd),
            is_minimized=bool(api.user32.IsIconic(hwnd)),
            client_rect=cr,
        )
        info.score, info.reason = score_window(info, profile)
        out.append(info)
    out.sort(key=lambda w: w.score, reverse=True)
    return out


def find_game_window(profile: GameProfile = AZUR_PROMILIA, min_score: float = 39.0) -> Optional[WindowInfo]:
    """返回最可信的游戏窗口；没有就返回 None。

    找不到时把候选细节（hwnd/pid/exe/类名/标题/分数/理由）写进日志，
    方便判断「候选 N 个」到底是哪几个窗口。
    """
    cands = list_candidate_windows(profile)
    for w in cands:
        if w.score >= min_score:
            return w
    try:
        import logging
        global _CAND_SIG_LAST
        _sig = tuple((w.hwnd, round(w.score)) for w in cands)
        if _sig != globals().get("_CAND_SIG_LAST"):
            globals()["_CAND_SIG_LAST"] = _sig
            logging.getLogger(__name__).info(
                "find_game_window: 没有达到阈值 %.0f 的候选，共 %d 个：%s",
                min_score, len(cands),
                "; ".join(
                    f"hwnd=0x{w.hwnd:X} pid={w.pid} exe={w.exe_name} class={w.class_name} "
                    f"title={w.title!r} score={w.score:.0f} ({w.reason})"
                    for w in cands) or "无")
    except Exception:  # noqa: BLE001
        pass
    return None

def find_any_game_exe_process(profile: GameProfile = AZUR_PROMILIA) -> list[int]:
    """游戏进程是否在跑但还没有窗口（登录中 / 加载中）。"""
    import psutil

    pids = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info["name"] or "").lower() in profile.exe_names:
                pids.append(p.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids
