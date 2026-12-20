"""进程定位：找到蓝色星原的游戏窗口。

匹配策略由宽到窄：
1. 可执行文件名（AzurPromilia.exe）
2. 窗口标题关键字（蓝色星原 / Azur / Promilia）
3. 窗口类名（UnityWndClass）
4. 启动器窗口（launcher.exe）——用于提示"还没进游戏"

结果按"最可信"排序：exe 精确匹配 + UnityWndClass > exe 精确匹配 > exe 名称包含 > 标题匹配。
多个 AzurPromilia.exe 同时存在（官服 / B服都开着）时：
- 命中 ``window.path_hints`` 的安装路径加分最多；
- 再看是否前台、谁最近启动（进程创建时间）——两者用于同分时的排序；
- 选择结果用 INFO 日志打一行（只在选中窗口 / 候选变化时打，不每次轮询刷屏）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
from dataclasses import dataclass, field
from typing import Iterable, Optional

from . import api
from .defines import GA_ROOT, GW_OWNER, SW_SHOWNORMAL, WS_EX_TOOLWINDOW

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
log = logging.getLogger(__name__)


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


def _query_process_create_time(pid: int) -> float:
    """进程创建时间（秒，自 1601 起；取不到返回 0.0）。用于「最近启动」排序。"""
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return 0.0
    try:
        created = wt.FILETIME()
        exited = wt.FILETIME()
        kernel = wt.FILETIME()
        user = wt.FILETIME()
        if kernel32.GetProcessTimes(h, ctypes.byref(created), ctypes.byref(exited),
                                    ctypes.byref(kernel), ctypes.byref(user)):
            ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
            return float(ticks) / 1e7
        return 0.0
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
    #: 进程创建时间（秒；0 = 没取到）。多个同名游戏都开着时按「最近启动」排序。
    create_time: float = 0.0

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


def _exe_exact(info: WindowInfo, profile: GameProfile) -> bool:
    exe = info.exe_name.lower()
    return bool(exe) and exe in {str(e).lower() for e in profile.exe_names}


def _exe_matches(info: WindowInfo, profile: GameProfile) -> bool:
    exe = info.exe_name.lower()
    if not exe:
        return False
    if _exe_exact(info, profile):
        return True
    return any(str(k).lower() in exe for k in profile.exe_names)


def _class_matches(info: WindowInfo, profile: GameProfile) -> bool:
    return info.class_name in profile.class_names


def _has_title(info: WindowInfo, profile: GameProfile) -> bool:
    title = info.title.lower()
    return any(str(k).lower() in title for k in profile.title_keywords)


def _path_hint_match(info: WindowInfo, profile: GameProfile) -> str:
    """exe 路径命中 window.path_hints 里的哪一段（命中返回原始片段，否则空串）。"""
    if not profile.path_hints or not info.exe_path:
        return ""
    low = info.exe_path.lower().replace("/", "\\")
    for hint in profile.path_hints:
        hs = str(hint or "").lower().replace("/", "\\")
        if hs and hs in low:
            return str(hint)
    return ""


def score_window(info: WindowInfo, profile: GameProfile) -> tuple[float, str]:
    """给窗口打分。**单靠标题命中不足以认定是游戏窗口**。

    规则：必须至少两条独立证据（exe 命中 / 标题命中 / UnityWndClass）。
    权重：exe 精确匹配 + UnityWndClass 最高；path_hints 命中加分（区分官服 / B服）；
    前台、最近启动用于同分排序（见 :func:`_rank_key`）。
    """
    score = 0.0
    reasons: list[str] = []
    exe_exact = _exe_exact(info, profile)
    exe_contains = (not exe_exact) and _exe_matches(info, profile)
    title_hit = _has_title(info, profile)
    class_hit = _class_matches(info, profile)

    if exe_exact:
        score += 120
        reasons.append("exe 精确匹配")
    elif exe_contains:
        score += 70
        reasons.append("exe 名称包含")
    if title_hit:
        score += 40
        reasons.append("标题关键字")
    if class_hit:
        score += 40
        reasons.append("Unity 窗口类")
    if exe_exact and class_hit:
        score += 20
        reasons.append("exe精确+UnityWndClass 优先")
    if info.is_foreground:
        score += 8
        reasons.append("前台")

    evidence = sum((exe_exact or exe_contains, title_hit, class_hit))
    if evidence < 2:
        return 0.0, f"证据不足（只有 {evidence} 条：{', '.join(reasons) or '无'}）"

    hint = _path_hint_match(info, profile)
    if hint:
        score += 30
        reasons.append(f"路径匹配 path_hints={hint!r}")
    return score, ",".join(reasons)


def _rank_key(info: WindowInfo, profile: GameProfile) -> tuple:
    """排序键：分数 → exe精确+UnityWndClass → 路径提示 → 前台 → 最近启动。"""
    return (
        float(info.score),
        1 if (_exe_exact(info, profile) and _class_matches(info, profile)) else 0,
        1 if _path_hint_match(info, profile) else 0,
        1 if info.is_foreground else 0,
        float(info.create_time or 0.0),
    )


def select_game_window(cands: Iterable[WindowInfo], profile: GameProfile = AZUR_PROMILIA,
                       min_score: float = 39.0) -> Optional[WindowInfo]:
    """从候选里选一个（多候选用 path_hints / 前台 / 最近启动挑，并在 reason 里说明）。"""
    ranked = [w for w in cands if w.score >= min_score]
    if not ranked:
        return None
    ranked.sort(key=lambda w: _rank_key(w, profile), reverse=True)
    chosen = ranked[0]
    if len(ranked) > 1:
        bits: list[str] = []
        hint = _path_hint_match(chosen, profile)
        if hint:
            bits.append(f"路径匹配 path_hints={hint!r}")
        if chosen.is_foreground:
            bits.append("前台")
        times = [float(w.create_time or 0.0) for w in ranked if w.create_time]
        if chosen.create_time and times and chosen.create_time >= max(times):
            bits.append("最近启动")
        note = ("多候选 %d 个，按 分数→exe精确+UnityWndClass→路径匹配"
                "→前台→最近启动 选出" % len(ranked))
        if bits:
            note += "（" + "、".join(bits) + "）"
        chosen.reason = (chosen.reason + "；" if chosen.reason else "") + note
    return chosen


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
            create_time=_query_process_create_time(pid),
        )
        info.score, info.reason = score_window(info, profile)
        out.append(info)
    out.sort(key=lambda w: _rank_key(w, profile), reverse=True)
    return out


def pick_window_by_title(cands: Iterable[WindowInfo], title_match: str) -> Optional[WindowInfo]:
    """在候选里按标题子串挑一个（忽略大小写，空串返回 None）。"""
    needle = str(title_match or "").strip().lower()
    if not needle:
        return None
    for w in cands:
        if needle in str(getattr(w, "title", "") or "").lower():
            return w
    return None


def _selection_signature(chosen: WindowInfo, cands: list[WindowInfo]) -> tuple:
    return (
        int(chosen.hwnd), int(chosen.pid), chosen.reason,
        tuple((int(w.hwnd), round(float(w.score), 1)) for w in cands),
    )


def _log_selection(chosen: WindowInfo, cands: list[WindowInfo], min_score: float) -> None:
    """选择结果写一行 INFO；同一结果不重复刷（只在选中窗口 / 候选/理由变化时打）。"""
    global _SELECT_SIG_LAST
    try:
        sig = _selection_signature(chosen, cands)
        if sig == globals().get("_SELECT_SIG_LAST"):
            return
        globals()["_SELECT_SIG_LAST"] = sig
        others = [w for w in cands if w is not chosen]
        log.info(
            "选择游戏窗口: hwnd=0x%X pid=%d exe=%s class=%s title=%r score=%.0f 原因=[%s]"
            "（候选 %d 个%s）",
            chosen.hwnd, chosen.pid, chosen.exe_name, chosen.class_name, chosen.title,
            chosen.score, chosen.reason, len(cands),
            ("；其它: " + "; ".join(
                "hwnd=0x%X exe=%s path=%r score=%.0f 前台=%s"
                % (w.hwnd, w.exe_name, w.exe_path, w.score, w.is_foreground)
                for w in others)) if others else "",
        )
    except Exception:  # noqa: BLE001
        pass


def find_game_window(profile: GameProfile = AZUR_PROMILIA,
                     min_score: float = 39.0) -> Optional[WindowInfo]:
    """返回最可信的游戏窗口；没有就返回 None。

    多候选时按 path_hints / 前台 / 最近启动挑（理由写进 ``reason``）；
    选择结果写 INFO 日志（节流：只在选中变化的轮询才打）。
    找不到时把候选细节写进日志（同样节流）。
    """
    cands = list_candidate_windows(profile)
    chosen = select_game_window(cands, profile, min_score)
    if chosen is not None:
        _log_selection(chosen, cands, min_score)
        return chosen
    try:
        _sig = tuple((w.hwnd, round(w.score)) for w in cands)
        if _sig != globals().get("_CAND_SIG_LAST"):
            globals()["_CAND_SIG_LAST"] = _sig
            log.info(
                "find_game_window: 没有达到阈值 %.0f 的候选，共 %d 个：%s",
                min_score, len(cands),
                "; ".join(
                    "hwnd=0x%X pid=%d exe=%s class=%s title=%r score=%.0f (%s)"
                    % (w.hwnd, w.pid, w.exe_name, w.class_name, w.title, w.score, w.reason)
                    for w in cands) or "无")
    except Exception:  # noqa: BLE001
        pass
    return None


def window_from_hwnd(hwnd: int, profile: GameProfile = AZUR_PROMILIA) -> Optional[WindowInfo]:
    """校验一个已记录的 hwnd（configs/app.yaml 的 window.hwnd）。

    仍然有效（IsWindow）且 进程属于游戏 exe（azurpromilia.exe…）**或** 窗口类是
    UnityWndClass → 返回 WindowInfo（reason 注明「app.yaml window.hwnd 指定」）；
    失效 / 不是游戏窗口 → 返回 None（由调用方回退自动查找）。
    """
    try:
        h = int(hwnd)
    except (TypeError, ValueError):
        return None
    if h <= 0:
        return None
    try:
        if not api.user32.IsWindow(h):
            return None
    except Exception:  # noqa: BLE001
        return None
    try:
        pid = int(api.get_window_process_id(h) or 0)
    except Exception:  # noqa: BLE001
        pid = 0
    path = ""
    if pid:
        try:
            path = _query_image_name(pid)
        except Exception:  # noqa: BLE001
            path = ""
    exe = path.rsplit("\\", 1)[-1] if path else ""
    try:
        title = api.get_window_text(h)
        cls = api.get_class_name(h)
    except Exception:  # noqa: BLE001
        return None
    try:
        cr = api.get_client_rect(h).as_tuple()
    except Exception:  # noqa: BLE001
        cr = (0, 0, 0, 0)
    info = WindowInfo(
        hwnd=h, pid=pid, title=title, class_name=cls, exe_name=exe,
        exe_path=path,
        is_foreground=bool(api.is_foreground(h)) if pid else False,
        is_minimized=bool(api.user32.IsIconic(h)),
        client_rect=cr,
        create_time=_query_process_create_time(pid) if pid else 0.0,
    )
    if not (_exe_matches(info, profile) or _class_matches(info, profile)):
        return None
    info.score, info.reason = score_window(info, profile)
    info.reason = "app.yaml window.hwnd 指定；" + (info.reason or "")
    return info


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
