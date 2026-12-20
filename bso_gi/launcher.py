"""自动启动就绪流水线（核心）：启动启动器 → 点「启动游戏」→ 等游戏窗口 → 点「开始旅程」。

原来这段逻辑长在 ``tools/gui_tk.py::_cmd_launch_game`` 里（外加 ``tools/click_start_journey.py``
子进程）。现在收进核心，GUI / CLI / 自动化都能直接调：

    from bso_gi.launcher import launch_game
    res = launch_game(path, server, auto_enter=True, timeout=240.0)
    # res = {"ok": bool, "steps": [...], "error"?: str}

流程（steps 文本保持原 GUI 的日志格式）：
1. 解析启动器路径（path → server → 默认 → ``configs/tasks/open_game.yaml`` 兜底）；
2. 游戏窗口已存在 → 直接 ok（steps: "游戏窗口已存在"）；
3. ``Popen`` 启动 launcher.exe（CREATE_NO_WINDOW，不弹控制台；OSError 原样抛给调用方，
   方便 GUI 捕获 740 去提权）；
4. 找启动器主窗口：枚举**所有**窗口（含隐藏），标题含「蓝色星原 / AzurPromilia」且
   客户区宽 > 500；隐藏的话 ShowWindow 显示出来；
5. 抓启动器一帧 → OCR 找「启动游戏」；找不到用蓝色块定位；再不行用经验坐标 (1285, 864)；
   点击：先 postmessage，不行退 sendinput（前置窗口 + move_to + click）；
6. 轮询等游戏窗口（``find_game_window``）；
7. ``auto_enter`` 时轮询标题画面点「开始旅程」：抓帧 → OCR 找「开始旅程 / 始旅程 / 開始旅程」，
   OCR 没读到但 ``screen_state`` 判成 ``title`` → 用经验坐标 (0.5W, 0.817H)；sendinput 点击。
   超时则 steps 记「点『开始旅程』超时」，ok 仍为 True（游戏窗口已就绪）。

超时 ``timeout`` 是整条流水线的总预算（默认 240s；启动器窗口等待另封顶 20s）。
所有外部依赖（windows / 抓图 / OCR / 输入 / 子进程 / 时间 / 画面状态）都可注入，便于测试。
"""
from __future__ import annotations

import logging
import os
import subprocess
import time
from typing import Any, Callable, Optional

from .config import CONFIG_DIR, read_yaml

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 240.0
#: 等启动器主窗口的上限（秒）
LAUNCHER_WINDOW_WAIT = 20.0
#: 启动器主窗口标题关键字
LAUNCHER_TITLE_KEYWORDS: tuple[str, ...] = ("蓝色星原", "AzurPromilia")


def _looks_like_launcher_window(api_obj: Any, h: int) -> bool:
    """判断 h 是不是「启动器主窗口」：标题含关键词 + 客户区够宽 + 进程是 launcher.exe。

    排除助手自己（BsoGI）、对话窗口（DeepSeek Harness，标题里也有「蓝色星原」）等误匹配。
    """
    try:
        t = str(api_obj.get_window_text(h) or "")
    except Exception:  # noqa: BLE001
        return False
    if not any(k in t for k in LAUNCHER_TITLE_KEYWORDS):
        return False
    for bad in ("BsoGI", "助手", "DeepSeek", "Harness", "Harness.exe"):
        if bad in t:
            return False
    try:
        r = api_obj.get_client_rect(h)
        if getattr(r, "width", 0) <= 500:
            return False
    except Exception:  # noqa: BLE001
        return False
    try:
        pid = api_obj.get_window_process_id(h)
        from bso_gi.win32.window import _query_image_name
        exe = str(_query_image_name(pid) or "").rsplit("\\", 1)[-1].lower()
        if exe and "launcher" not in exe:
            return False
    except Exception:  # noqa: BLE001
        pass
    return True
#: 「启动游戏」OCR 关键字
START_GAME_TEXTS: tuple[str, ...] = ("启动游戏", "啟動遊戲")
#: 「开始旅程」OCR 关键字（OCR 可能把「开」认成「王」，做模糊匹配）
START_JOURNEY_TEXTS: tuple[str, ...] = ("开始旅程", "始旅程", "開始旅程")

#: 标题画面前的「需要更新xxx的游戏资源」提示框（确定/退出）
UPDATE_TEXTS: tuple[str, ...] = ("需要更新", "游戏资源", "游戏资源更新", "资源更新", "更新资源", "下载资源")
#: 点了更新「确定」后最多再等多久（下载 + 安装）
UPDATE_WAIT = 1800.0
#: 「启动游戏」蓝色块 HSV 范围（旧启动器圆角大按钮 OCR 认不出时的兜底）
BLUE_LOW = (95, 120, 150)
BLUE_HIGH = (115, 255, 255)
#: 「启动游戏」经验坐标（1920x1080 旧启动器）
FALLBACK_START_BTN = (1285, 864)
#: 「开始旅程」经验坐标比例（1920x1080 → 960, 883）
JOURNEY_X_RATIO = 0.5
JOURNEY_Y_RATIO = 0.817

_OCR_SINGLETON = None


# ── 默认依赖 ────────────────────────────────────────────────────────────────
def _log_msg(logger: Any, msg: str) -> None:
    """logger 可以是 None / callable / logging.Logger。"""
    if logger is None:
        log.info("%s", msg)
        return
    if callable(logger):
        try:
            logger(msg)
            return
        except Exception:  # noqa: BLE001
            pass
    fn = getattr(logger, "info", None)
    if callable(fn):
        try:
            fn(msg)
            return
        except Exception:  # noqa: BLE001
            pass


def _default_find_window() -> Any:
    from .win32.window import AZUR_PROMILIA, find_game_window

    return find_game_window(AZUR_PROMILIA)


def _default_capture_factory(hwnd: int) -> Any:
    from .capture import ScreenCapture

    return ScreenCapture(int(hwnd))


def _default_input_factory(hwnd: int, backend: str) -> Any:
    from .input import InputController

    return InputController(int(hwnd), backend=backend)


def _default_ocr_reader(frame: Any) -> list:
    global _OCR_SINGLETON
    if _OCR_SINGLETON is None:
        from .vision.ocr import Ocr

        _OCR_SINGLETON = Ocr()
    return _OCR_SINGLETON.read(frame)


def _default_state_detector(frame: Any) -> str:
    from .vision.screen_state import detect_state

    state, _conf, _ev = detect_state(frame, use_ocr=False)
    return str(state)


def _capture_frame(capture_factory: Callable[[int], Any], hwnd: int) -> Any:
    """用 capture_factory 抓一帧；兼容上下文管理器与只有 grab()/stop() 的对象。"""
    cap = capture_factory(int(hwnd))
    enter = getattr(cap, "__enter__", None)
    if callable(enter):
        with cap as c:
            return c.grab()
    try:
        start = getattr(cap, "start", None)
        if callable(start):
            start()
        return cap.grab()
    finally:
        stop = getattr(cap, "stop", None) or getattr(cap, "close", None)
        if callable(stop):
            try:
                stop()
            except Exception:  # noqa: BLE001
                pass


def _result_center(r: Any) -> Optional[tuple[int, int]]:
    """OCR 结果 → 中心点（支持 box 或 x/y/w/h 字段两种形状）。"""
    box = getattr(r, "box", None)
    if box is not None:
        try:
            if len(box) >= 4:
                return int(box[0]) + int(box[2]) // 2, int(box[1]) + int(box[3]) // 2
        except Exception:  # noqa: BLE001
            pass
    x = getattr(r, "x", None)
    y = getattr(r, "y", None)
    w = getattr(r, "w", None)
    h = getattr(r, "h", None)
    if None not in (x, y, w, h):
        try:
            return int(x) + int(w) // 2, int(y) + int(h) // 2
        except Exception:  # noqa: BLE001
            pass
    return None


def _resolve_launcher(path: Optional[str], server: Optional[str], servers_mod: Any,
                      fallback_cfg: Optional[str] = None) -> Optional[str]:
    """path → server → 默认 → open_game.yaml 兜底（与原 GUI 逻辑一致）。"""
    raw = path if path else None
    launcher = servers_mod.resolve_launcher(raw) if raw else None
    if not launcher:
        srv = servers_mod.get_server(server) if server else None
        if srv is None and raw:
            srv = servers_mod.server_for_path(raw)
        launcher = servers_mod.server_launcher(srv) if srv else None
    if not launcher:
        launcher = servers_mod.default_launcher()
    if not launcher:
        try:
            cfg_path = fallback_cfg or os.path.join(CONFIG_DIR, "tasks", "open_game.yaml")
            c = read_yaml(cfg_path, {})
            if isinstance(c, dict):
                launcher = (servers_mod.resolve_launcher(c.get("root"))
                            or c.get("launcher"))
        except Exception:  # noqa: BLE001
            pass
    return launcher


def _find_start_game_button(img: Any, ocr_results: Any) -> tuple[int, int, str]:
    """定位「启动游戏」按钮：(cx, cy, step 文本)。OCR → 蓝色块 → 经验坐标。"""
    for r in ocr_results or []:
        text = str(getattr(r, "text", "") or "")
        if any(k in text for k in START_GAME_TEXTS):
            c = _result_center(r)
            if c is not None:
                return c[0], c[1], f"OCR 找到「启动游戏」按钮 ({c[0]},{c[1]})"
    best = None
    best_area = 0
    try:
        import cv2

        if img is not None and getattr(img, "size", 0):
            hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
            mask = cv2.inRange(hsv, BLUE_LOW, BLUE_HIGH)
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL,
                                           cv2.CHAIN_APPROX_SIMPLE)
            H, W = img.shape[:2]
            for c in contours:
                x, y, w_, h_ = cv2.boundingRect(c)
                if w_ > W * 0.08 and w_ > h_ * 1.5 and y > H * 0.6 and w_ * h_ > best_area:
                    best, best_area = (x, y, w_, h_), w_ * h_
    except Exception:  # noqa: BLE001
        best = None
    if best:
        x, y, w_, h_ = best
        cx, cy = x + w_ // 2, y + h_ // 2
        return cx, cy, f"按钮 ({cx},{cy})"
    cx, cy = FALLBACK_START_BTN
    return cx, cy, f"按钮用经验坐标 ({cx},{cy})"


def _click_launcher_button(input_factory: Callable[[int, str], Any], api: Any,
                           hwnd: int, cx: int, cy: int, sleeper: Callable[[float], None],
                           force_sendinput: bool = False) -> str:
    """点启动器的「启动游戏」：默认先 postmessage（不抢鼠标）；force_sendinput=True 直接真实鼠标。
    返回实际用的方式：'postmessage' / 'sendinput'。"""
    if not force_sendinput:
        try:
            with input_factory(hwnd, "postmessage") as ctrl:
                ctrl.click(cx, cy)
            return "postmessage"
        except Exception:  # noqa: BLE001
            pass
    try:
        api.try_set_foreground(hwnd)
    except Exception:  # noqa: BLE001
        pass
    sleeper(0.5)
    with input_factory(hwnd, "sendinput") as ctrl:
        ctrl.move_to(cx, cy)
        sleeper(0.3)
        ctrl.click(cx, cy)
    return "sendinput"


def _click_start_journey(
    hwnd: int,
    *,
    capture_factory: Callable[[int], Any],
    ocr_reader: Callable[[Any], Any],
    input_factory: Callable[[int, str], Any],
    state_detector: Callable[[Any], str],
    api: Any,
    sleeper: Callable[[float], None],
    mono: Callable[[], float],
    deadline: float,
    logger: Any = None,
) -> bool:
    """轮询标题画面并点「开始旅程」：OCR → 画面状态 title 的经验坐标兜底。到 deadline 返回 False。"""
    update_clicked = False
    while mono() < deadline:
        try:
            frame = _capture_frame(capture_factory, hwnd)
        except Exception as e:  # noqa: BLE001
            _log_msg(logger, f"抓标题画面失败: {e}")
            sleeper(1.5)
            continue
        img = getattr(frame, "image", None)
        H, W = 1080, 1920
        try:
            if img is not None and len(getattr(img, "shape", ())) >= 2:
                H, W = int(img.shape[0]), int(img.shape[1])
        except Exception:  # noqa: BLE001
            H, W = 1080, 1920
        cx = cy = None
        source = ""
        try:
            results = ocr_reader(frame) or []
        except Exception as e:  # noqa: BLE001
            results = []
            _log_msg(logger, f"标题画面 OCR 失败: {e}")
        upd_center: tuple[int, int] | None = None
        has_update = False
        for r in results:
            text = str(getattr(r, "text", "") or "")
            if any(k in text for k in UPDATE_TEXTS):
                has_update = True
            if any(k in text for k in START_JOURNEY_TEXTS):
                c = _result_center(r)
                if c is not None:
                    cx, cy = c
                    source = f"OCR 找到「开始旅程」({cx},{cy})"
                    break
            if upd_center is None and any(k in text for k in ("确定", "確認", "确认")):
                c = _result_center(r)
                if c is not None:
                    upd_center = c
        if has_update and upd_center is None and img is not None:
            # 全屏 OCR 读不出「确定」（✓ 图标挡着）→ 把弹窗区域放大再读一次
            try:
                import cv2
                from .capture.frame import Frame
                box0 = None
                for r in results:
                    if any(k in str(getattr(r, "text", "") or "") for k in UPDATE_TEXTS):
                        box0 = getattr(r, "box", None)
                        break
                if box0 is not None:
                    x0 = max(0, int(box0[0]) - 350)
                    x1 = min(W, int(box0[0]) + int(box0[2]) + 350)
                    y0 = max(0, int(box0[1]) - 130)
                    y1 = min(H, int(box0[1]) + 200)
                    big = cv2.resize(img[y0:y1, x0:x1], None, fx=2.0, fy=2.0,
                                     interpolation=cv2.INTER_CUBIC)
                    for rr in ocr_reader(Frame(image=big)) or []:
                        t = str(getattr(rr, "text", "") or "")
                        b = getattr(rr, "box", None)
                        if "定" not in t or b is None or len(b) < 4:
                            continue
                        upd_center = (int(x0 + (b[0] + b[2] / 2) / 2.0),
                                      int(y0 + (b[1] + b[3] / 2) / 2.0))
                        break
            except Exception as e:  # noqa: BLE001
                _log_msg(logger, f"更新弹窗放大 OCR 失败: {e}")
        if has_update and not update_clicked and upd_center is not None:
            try:
                api.try_set_foreground(hwnd)
            except Exception:  # noqa: BLE001
                pass
            sleeper(0.3)
            try:
                with input_factory(hwnd, "sendinput") as ctrl:
                    ctrl.move_to(upd_center[0], upd_center[1])
                    sleeper(0.2)
                    ctrl.click(upd_center[0], upd_center[1])
                update_clicked = True
                deadline = max(deadline, mono() + UPDATE_WAIT)
                _log_msg(logger, f"[更新] 标题画面提示需要更新游戏资源 → 点「确定」({upd_center[0]},{upd_center[1]})，等更新完成")
            except Exception as e:  # noqa: BLE001
                _log_msg(logger, f"点更新「确定」异常: {e}")
            sleeper(1.5)
            continue
        if cx is None:
            state = ""
            try:
                state = str(state_detector(frame) or "")
            except Exception:  # noqa: BLE001
                state = ""
            if state == "title":
                cx, cy = int(W * JOURNEY_X_RATIO), int(H * JOURNEY_Y_RATIO)
                source = f"画面状态=title，用经验坐标 ({cx},{cy})"
        if cx is None:
            sleeper(1.5)
            continue
        try:
            api.try_set_foreground(hwnd)
        except Exception:  # noqa: BLE001
            pass
        sleeper(0.5)
        try:
            with input_factory(hwnd, "sendinput") as ctrl:
                ctrl.move_to(cx, cy)
                sleeper(0.3)
                ctrl.click(cx, cy)
        except Exception as e:  # noqa: BLE001
            _log_msg(logger, f"点「开始旅程」异常: {e}")
            sleeper(1.5)
            continue
        try:
            api.try_set_foreground(hwnd)
        except Exception:  # noqa: BLE001
            pass
        _log_msg(logger, source)
        return True
    return False


# ── 主入口 ──────────────────────────────────────────────────────────────────
def launch_game(
    path: Optional[str] = None,
    server: Optional[str] = None,
    auto_enter: bool = True,
    timeout: float = DEFAULT_TIMEOUT,
    logger: Any = None,
    *,
    api: Any = None,
    find_window: Optional[Callable[[], Any]] = None,
    capture_factory: Optional[Callable[[int], Any]] = None,
    ocr_reader: Optional[Callable[[Any], Any]] = None,
    input_factory: Optional[Callable[[int, str], Any]] = None,
    popen: Optional[Callable[..., Any]] = None,
    sleep: Optional[Callable[[float], None]] = None,
    monotonic: Optional[Callable[[], float]] = None,
    state_detector: Optional[Callable[[Any], str]] = None,
    servers: Any = None,
    open_game_cfg: Optional[str] = None,
    direct: bool = False,
) -> dict:
    """自动启动就绪流水线：启动器 → 点「启动游戏」→ 等游戏窗口 → 点「开始旅程」。

    Args:
        path: 启动器路径 / 根目录 / 版本目录（会经 servers.resolve_launcher 解析）。
        server: 服务器 key / 名称（path 解析不到时用）。
        auto_enter: 游戏窗口出来后是否轮询点「开始旅程」。
        timeout: 整条流水线总预算（秒）；启动器等待另封顶 20s。
        logger: None / callable(msg) / logging.Logger。
        其余 keyword 为测试注入点（假窗口 / 假 OCR / 假输入 / 假时间等）。
    Returns:
        ``{"ok": bool, "steps": [...], "error"?: str}`` —— steps 文本沿用原 GUI 日志格式。
    """
    from .win32 import api as default_api

    api_obj = api if api is not None else default_api
    find_win = find_window or _default_find_window
    cap_factory = capture_factory or _default_capture_factory
    read_ocr = ocr_reader or _default_ocr_reader
    input_factory_fn = input_factory or _default_input_factory
    popen_fn = popen or subprocess.Popen
    sleeper = sleep or time.sleep
    mono = monotonic or time.monotonic
    detect = state_detector or _default_state_detector
    servers_mod = servers
    if servers_mod is None:
        from . import servers as servers_mod

    steps: list[str] = []

    def add(msg: str) -> None:
        steps.append(str(msg))
        _log_msg(logger, str(msg))

    try:
        api_obj.set_process_dpi_aware()
    except Exception:  # noqa: BLE001
        pass

    launcher = _resolve_launcher(path, server, servers_mod, fallback_cfg=open_game_cfg)

    w = find_win()
    if w is not None:
        add("游戏窗口已存在")
        return {"ok": True, "steps": steps}

    if not launcher or not os.path.exists(str(launcher)):
        return {"ok": False, "error": f"启动器不存在: {launcher}", "steps": steps}

    # 直接启动游戏本体（跳过启动器）：launcher 在 <root>/<ver>/launcher.exe，
    # 本体在 <root>/AzurPromilia_Game/AzurPromilia.exe
    if direct:
        try:
            _root = os.path.dirname(os.path.dirname(str(launcher)))
            _game_exe = os.path.join(_root, "AzurPromilia_Game", "AzurPromilia.exe")
        except Exception:  # noqa: BLE001
            _game_exe = ""
        if _game_exe and os.path.isfile(_game_exe):
            deadline = mono() + max(0.0, float(timeout))
            errors = locals().get("errors_map")
            add(f"直接启动游戏本体 {_game_exe}（跳过启动器）")
            popen_fn([_game_exe], cwd=os.path.dirname(_game_exe),
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            game_w = None
            while mono() < deadline:
                sleeper(0.5)
                game_w = find_win()
                if game_w is not None:
                    break
            if game_w is None:
                return {"ok": False, "error": "等不到游戏窗口", "steps": steps}
            try:
                api_obj.try_set_foreground(int(game_w.hwnd))
            except Exception:  # noqa: BLE001
                pass
            add(f"游戏窗口就绪 0x{int(game_w.hwnd):X} {game_w.client_size}")
            if not auto_enter:
                add("已关闭「自动进入游戏」，跳过点「开始旅程」")
                return {"ok": True, "steps": steps}
            ok_click = _click_start_journey(
                int(game_w.hwnd), capture_factory=cap_factory, ocr_reader=read_ocr,
                input_factory=input_factory_fn, state_detector=detect, api=api_obj,
                sleeper=sleeper, mono=mono, deadline=deadline, logger=logger,
            )
            add("已点「开始旅程」" if ok_click else "点「开始旅程」超时")
            return {"ok": True, "steps": steps}

    deadline = mono() + max(0.0, float(timeout))
    add(f"启动 {launcher}")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # 注意：Popen 的 OSError（含 winerror=740 需要提权）原样抛给调用方处理
    _existing = 0
    for _h in api_obj.enum_windows(visible_only=False):
        if _looks_like_launcher_window(api_obj, _h):
            _existing = int(_h)
            break
    if _existing:
        add(f"已有启动器窗口 0x{_existing:X}（不重复启动启动器）")
        hwnd = _existing
    else:
        popen_fn([launcher], cwd=os.path.dirname(str(launcher)), creationflags=flags)
        sleeper(0.5)
        hwnd = 0

    # 找启动器主窗口：先等它自己把窗口显示出来（旧版是 Popen 后等 12 秒再找，能正常起）；
    # 只有等不到「可见」主窗口（超时）才把隐藏的主窗口 ShowWindow 出来。
    scan_deadline = min(deadline, mono() + LAUNCHER_WINDOW_WAIT)
    hidden_candidate = 0
    while True:
        for h in api_obj.enum_windows(visible_only=False):
            if _looks_like_launcher_window(api_obj, h):
                try:
                    vis = bool(api_obj.user32.IsWindowVisible(h))
                except Exception:  # noqa: BLE001
                    vis = False
                if vis:
                    hwnd = int(h)
                    break
                if not hidden_candidate:
                    hidden_candidate = int(h)
        if hwnd:
            break
        if mono() >= scan_deadline:
            break
        sleeper(0.5)
    if not hwnd and hidden_candidate:
        hwnd = hidden_candidate
    if not hwnd:
        return {"ok": False, "error": "等不到启动器窗口", "steps": steps}
    try:
        if not api_obj.user32.IsWindowVisible(hwnd):
            api_obj.user32.ShowWindow(hwnd, 5)   # SW_SHOW
            sleeper(0.6)
            add("启动器主窗口原本隐藏，已显示")
    except Exception:  # noqa: BLE001
        pass
    add(f"启动器窗口 0x{hwnd:X}")
    sleeper(0.8)
    # 抓图前把启动器窗口顶到最前：DXGI 抓的是屏幕像素，被别的窗口盖住会抓到别人的画面
    # （之前 OCR 读不到「启动游戏」就是因为抓到的是盖在上面的聊天窗口）
    try:
        api_obj.try_set_foreground(hwnd)
        try:
            api_obj.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0040)
        except Exception:  # noqa: BLE001
            pass
        sleeper(0.6)
    except Exception:  # noqa: BLE001
        pass

    # 抓一帧启动器 → 找「启动游戏」按钮
    try:
        frame = _capture_frame(cap_factory, hwnd)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"启动器抓图失败: {e}", "steps": steps}
    img = getattr(frame, "image", None)
    ocr_results: Any = []
    try:
        ocr_results = read_ocr(frame) or []
    except Exception:  # noqa: BLE001
        ocr_results = []
    cx, cy, step_text = _find_start_game_button(img, ocr_results)
    # 启动器主界面是慢慢渲染出来的（刚 ShowWindow 时可能还是空白/加载中）：
    # OCR 没找到「启动游戏」就隔 1 秒重新抓图重试，最多 20 次；不要急着用经验坐标乱点。
    for _try in range(5):
        if "OCR" in step_text or "按钮 (" in step_text:
            break
        if mono() > deadline - 3.0:
            break
        sleeper(1.0)
        try:
            frame = _capture_frame(cap_factory, hwnd)
            img = getattr(frame, "image", None)
            try:
                ocr_results = read_ocr(frame) or []
            except Exception:  # noqa: BLE001
                ocr_results = []
            cx, cy, step_text = _find_start_game_button(img, ocr_results)
        except Exception:  # noqa: BLE001
            continue
    add(step_text)
    try:
        clicked_mode = _click_launcher_button(input_factory_fn, api_obj, hwnd, cx, cy, sleeper)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"点「启动游戏」失败: {e}", "steps": steps}
    add(f"点了 ({cx},{cy})")

    # 等游戏窗口；postmessage 点了 6 秒没反应 → 换真实鼠标(sendinput)再点一次
    # （B服 1.0.2.3 的 Electron 启动器不认窗口消息）
    game_w = None
    tried_sendinput = (clicked_mode == "sendinput")
    retry_at = mono() + 6.0
    while mono() < deadline:
        sleeper(0.5)
        game_w = find_win()
        if game_w is not None:
            break
        if not tried_sendinput and mono() >= retry_at:
            tried_sendinput = True
            try:
                _click_launcher_button(input_factory_fn, api_obj, hwnd, cx, cy, sleeper,
                                       force_sendinput=True)
                add("窗口消息点击没反应 → 已用真实鼠标重点一次")
            except Exception as e:  # noqa: BLE001
                add(f"真实鼠标重点失败: {e}")
    if game_w is None:
        return {"ok": False, "error": "等不到游戏窗口", "steps": steps}
    try:
        api_obj.try_set_foreground(int(game_w.hwnd))
    except Exception:  # noqa: BLE001
        pass
    add(f"游戏窗口就绪 0x{int(game_w.hwnd):X} {game_w.client_size}")

    if not auto_enter:
        add("已关闭「自动进入游戏」，跳过点「开始旅程」")
        return {"ok": True, "steps": steps}

    ok_click = _click_start_journey(
        int(game_w.hwnd), capture_factory=cap_factory, ocr_reader=read_ocr,
        input_factory=input_factory_fn, state_detector=detect, api=api_obj,
        sleeper=sleeper, mono=mono, deadline=deadline, logger=logger,
    )
    add("已点「开始旅程」" if ok_click else "点「开始旅程」超时")
    return {"ok": True, "steps": steps}


__all__ = ["launch_game", "DEFAULT_TIMEOUT"]
