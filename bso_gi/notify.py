"""通知中心（可观测性）：日志 + ``logs/notify.log``（JSON 行）+ 可选气泡 / GUI 回调。

配置在 ``configs/app.yaml``::

    notify:
      enabled: false                              # 总开关（默认关）
      events: [finish, error, pipeline_finish]    # 哪些事件推通知（缺省就是这三个）

事件名（协调器事件 → 通知事件键）：

- 任务开始 → ``start``
- 任务结束 → ``finish``；``result.reason == "timeout"`` 时同时带 ``timeout``，
  ``result.reason == "cancelled"`` 时同时带 ``cancelled``
  （配置里写 ``finish`` 或 ``timeout`` 任意一个都能收到超时通知）
- 任务出错 / 运行环境失败 → ``error``
- 一条龙结束 → ``pipeline_finish``
- 窗口变化（消失 / 重绑）→ ``window``
- 一条龙完成动作 → ``after_action``

``events`` 支持 ``"*"`` / ``"all"`` 表示全部；也接受逗号字符串。

通知的显示（按优先级；所有异常都吞掉，绝不外抛）：

1. 已注册的 GUI 回调（``add_gui_callback``；GUI 在 worker 线程里应自己 ``after(0, ...)``）；
2. 托盘气泡：构造时可注入 ``tray`` 回调（测试用）；否则默认尝试 Windows
   ``Shell_NotifyIcon`` 气泡（失败就只记录）；
3. 都没有 → 只写日志 + ``logs/notify.log``。

用法::

    from bso_gi.notify import notify, get_notifier
    notify("一条龙结束", "claim_rewards:done", level="info")

    # 测试 / 嵌入：自己造一个 Notifier
    n = Notifier(config_path=..., log_path=..., tray=fake)
    n.notify("标题", "内容", level="warning")
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence

from .config import CONFIG_DIR, LOG_DIR, ROOT, read_yaml

log = logging.getLogger(__name__)

#: 默认推通知的事件（``configs/app.yaml`` 没写 notify.events 时用这个）
DEFAULT_NOTIFY_EVENTS: tuple[str, ...] = ("finish", "error", "pipeline_finish")
#: 所有可能出现的通知事件名
NOTIFY_EVENT_KINDS: tuple[str, ...] = (
    "start", "finish", "timeout", "cancelled", "error",
    "pipeline_finish", "window", "after_action",
    "task_done", "task_fail", "task_timeout", "pipeline_done",
    "shiny_pause",
)
WEBHOOK_TYPES: tuple[str, ...] = ("wecom", "dingtalk", "feishu", "generic")
WEBHOOK_TIMEOUT_DEFAULT = 3.0
NOTIFY_LOG_PATH = os.path.join(LOG_DIR, "notify.log")
EVENT_KEYS_FIELD = "event"


@dataclass
class NotifySettings:
    """从 app.yaml 读出来的通知设置。"""

    enabled: bool = False
    events: list[str] = field(default_factory=lambda: list(DEFAULT_NOTIFY_EVENTS))
    source: str = ""
    #: webhook 推送：type = wecom / dingtalk / feishu / generic；url 为空 = 不推送
    type: str = ""
    url: str = ""
    timeout: float = WEBHOOK_TIMEOUT_DEFAULT


def _parse_events(raw: Any) -> list[str]:
    """events 配置 → 列表；None → 默认；字符串按逗号切；非法 → 默认。"""
    if raw is None:
        return list(DEFAULT_NOTIFY_EVENTS)
    if isinstance(raw, str):
        items = [p.strip() for p in raw.replace("，", ",").split(",")]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x).strip() for x in raw]
    else:
        return list(DEFAULT_NOTIFY_EVENTS)
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out or list(DEFAULT_NOTIFY_EVENTS)


def load_notify_settings(config_path: Optional[str] = None,
                         config_dir: Optional[str] = None) -> NotifySettings:
    """读 configs/app.yaml 的 notify.enabled / notify.events（坏文件 / 缺字段走默认）。"""
    path = config_path or os.path.join(config_dir or CONFIG_DIR, "app.yaml")
    try:
        data = read_yaml(path, {}) or {}
    except Exception:  # noqa: BLE001
        data = {}
    cfg = data.get("notify") if isinstance(data, dict) else None
    if not isinstance(cfg, dict):
        cfg = {}
    hook = cfg.get("webhook") if isinstance(cfg.get("webhook"), dict) else {}
    wtype = str(cfg.get("type", hook.get("type", "generic")) or "generic").strip().lower()
    if wtype not in WEBHOOK_TYPES:
        wtype = "generic"
    wurl = str(cfg.get("url", hook.get("url", "")) or "").strip()
    try:
        wtimeout = float(cfg.get("timeout", hook.get("timeout", WEBHOOK_TIMEOUT_DEFAULT)) or WEBHOOK_TIMEOUT_DEFAULT)
    except (TypeError, ValueError):
        wtimeout = WEBHOOK_TIMEOUT_DEFAULT
    wtimeout = max(0.5, min(10.0, wtimeout))
    return NotifySettings(
        enabled=bool(cfg.get("enabled", False)),
        events=_parse_events(cfg.get("events")),
        source=str(path),
        type=wtype, url=wurl, timeout=wtimeout,
    )


def _http_post_json(url: str, payload: dict, timeout: float) -> tuple[int, str]:
    """POST JSON（只在 webhook 发送里用；测试可注入 poster 替换）。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8",
                                          "User-Agent": "BsoGI-Notifier/1.0"})
    with urllib.request.urlopen(req, timeout=float(timeout)) as resp:  # noqa: S310
        return int(getattr(resp, "status", 200) or 200), resp.read().decode("utf-8", "replace")


def build_webhook_payload(webhook_type: str, title: str, message: str, *,
                          event: str = "", level: str = "info",
                          task: str = "", run_id: str = "") -> dict:
    """按 webhook 类型拼请求体：企业微信/钉钉 markdown，飞书 text，generic {text}。"""
    wt = str(webhook_type or "generic").strip().lower()
    title = str(title or "")
    message = str(message or "")
    if wt == "wecom":
        content = (f"### {title}\n{message}" if title else message)
        return {"msgtype": "markdown", "markdown": {"content": content}}
    if wt == "dingtalk":
        return {"msgtype": "markdown",
                "markdown": {"title": title or "BsoGI", "text": f"### {title}\n\n{message}"}}
    if wt == "feishu":
        return {"msg_type": "text", "content": {"text": f"{title}\n{message}".strip()}}
    return {"text": f"{title}\n{message}".strip()}


def send_webhook(url: str, webhook_type: str, title: str, message: str, *,
                 timeout: float = WEBHOOK_TIMEOUT_DEFAULT, event: str = "",
                 level: str = "info", task: str = "", run_id: str = "",
                 poster: Optional[Callable[[str, dict, float], Any]] = None,
                 logger: Any = None) -> dict:
    """发 webhook；任何异常都吞掉只记日志，返回 {sent, type, status, error}。"""
    res: dict[str, Any] = {"sent": False, "type": str(webhook_type or ""), "status": None, "error": ""}
    url = str(url or "").strip()
    if not url:
        res["error"] = "url empty"
        return res
    if not url.lower().startswith(("http://", "https://")):
        res["error"] = "invalid url"
        (logger or log).warning("webhook 未发送：url 不是 http(s) 地址")
        return res
    payload = build_webhook_payload(webhook_type, title, message, event=event,
                                    level=level, task=task, run_id=run_id)
    try:
        fn = poster or _http_post_json
        out = fn(url, payload, float(timeout))
        if isinstance(out, tuple) and len(out) >= 2:
            res["status"], body = out[0], out[1]
        else:
            res["status"], body = (out or 200), ""
        body_s = str(body or "")
        # 企业微信/钉钉/飞书 HTTP 200 也带 errcode（非 0 = 业务失败）
        try:
            parsed = json.loads(body_s) if body_s.strip().startswith("{") else None
        except Exception:  # noqa: BLE001
            parsed = None
        if isinstance(parsed, dict):
            errcode = parsed.get("errcode", parsed.get("code", parsed.get("StatusCode")))
            if errcode not in (None, 0, "0"):
                res["error"] = f"errcode={errcode}"
                (logger or log).warning("webhook 发送失败（%s）：%s", webhook_type, parsed)
                return res
        res["sent"] = True
        return res
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {e}"
        try:
            (logger or log).warning("webhook 发送失败（%s）：%s", webhook_type, res["error"])
        except Exception:  # noqa: BLE001
            pass
        return res


# ── 可选：Windows 托盘气泡（ctypes Shell_NotifyIcon，best-effort）─────────────
_TRAY_LOCK = threading.Lock()
_TRAY_HWND = 0
_TRAY_UID = 0
_TRAY_READY = False
_TRAY_WNDPROC_REF = None   # 防止回调被 GC
_NIIF_INFO = 0x1
_NIIF_WARNING = 0x2
_NIIF_ERROR = 0x3


def _windows_tray_bubble(title: str, message: str, level: str = "info") -> bool:
    """尝试弹一个 Windows 托盘气泡（Shell_NotifyIcon + NIF_INFO）。

    失败 / 非 Windows 返回 False（不抛异常）；不阻塞调用方过久。
    """
    if os.name != "nt":
        return False
    global _TRAY_HWND, _TRAY_UID, _TRAY_READY, _TRAY_WNDPROC_REF
    try:
        import ctypes
        import ctypes.wintypes as wt

        with _TRAY_LOCK:
            if not _TRAY_READY:
                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32

                class _WNDCLASSW(ctypes.Structure):
                    _fields_ = [
                        ("style", wt.UINT),
                        ("lpfnWndProc", ctypes.c_void_p),
                        ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wt.HINSTANCE),
                        ("hIcon", wt.HICON),
                        ("hCursor", wt.HICON),
                        ("hbrBackground", wt.HBRUSH),
                        ("lpszMenuName", wt.LPCWSTR),
                        ("lpszClassName", wt.LPCWSTR),
                    ]

                wndproc = ctypes.WINFUNCTYPE(
                    ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)(
                    lambda hwnd, msg, wp, lp: user32.DefWindowProcW(hwnd, msg, wp, lp))
                _TRAY_WNDPROC_REF = wndproc
                hinst = kernel32.GetModuleHandleW(None)
                cls_name = "BsoGINotifyWindow"
                wc = _WNDCLASSW()
                wc.style = 0
                wc.lpfnWndProc = ctypes.cast(wndproc, ctypes.c_void_p).value
                wc.hInstance = hinst
                wc.lpszClassName = cls_name
                user32.RegisterClassW(ctypes.byref(wc))  # 已注册会失败，忽略
                hwnd = user32.CreateWindowExW(
                    0, cls_name, "BsoGI notify", 0, 0, 0, 0, 0,
                    None, None, hinst, None)
                if not hwnd:
                    return False
                _TRAY_HWND = int(hwnd)
                _TRAY_READY = True

            class _GUID(ctypes.Structure):
                _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD),
                            ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]

            class _NOTIFYICONDATAW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wt.DWORD),
                    ("hWnd", wt.HWND),
                    ("uID", wt.UINT),
                    ("uFlags", wt.UINT),
                    ("uCallbackMessage", wt.UINT),
                    ("hIcon", wt.HICON),
                    ("szTip", wt.WCHAR * 128),
                    ("dwState", wt.DWORD),
                    ("dwStateMask", wt.DWORD),
                    ("szInfo", wt.WCHAR * 256),
                    ("uVersion", wt.UINT),
                    ("szInfoTitle", wt.WCHAR * 64),
                    ("dwInfoFlags", wt.DWORD),
                    ("guidItem", _GUID),
                    ("hBalloonIcon", wt.HICON),
                ]

            _TRAY_UID += 1
            uid = _TRAY_UID
            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = _TRAY_HWND
            nid.uID = uid
            nid.uFlags = 0x10 | 0x4          # NIF_INFO | NIF_TIP
            nid.szTip = "BsoGI"
            nid.szInfoTitle = str(title)[:63]
            nid.szInfo = str(message)[:255]
            lvl = str(level or "info").lower()
            nid.dwInfoFlags = (_NIIF_ERROR if lvl == "error"
                               else _NIIF_WARNING if lvl in ("warning", "warn")
                               else _NIIF_INFO)
            user32 = ctypes.windll.user32
            ok = bool(user32.Shell_NotifyIconW(0, ctypes.byref(nid)))  # NIM_ADD
            if not ok:
                return False

            def _cleanup():
                try:
                    import ctypes as _c
                    _c.windll.user32.Shell_NotifyIconW(2, _c.byref(nid))  # NIM_DELETE
                except Exception:  # noqa: BLE001
                    pass

            timer = threading.Timer(8.0, _cleanup)
            timer.daemon = True
            timer.start()
            return True
    except Exception:  # noqa: BLE001
        return False


class Notifier:
    """通知中心。``notify()`` 永不抛异常，返回一条结果 dict（sent / written / displayed / skipped）。

    Args:
        config_path / config_dir: app.yaml 位置（读 notify.enabled / notify.events）。
        log_path: JSONL 通知日志路径（默认 logs/notify.log）。
        enabled / events: 覆盖配置（测试 / 嵌入用）；None = 用 app.yaml。
        tray: 可注入气泡回调 ``(title, message, level) -> bool|None``；
              None = 用默认 Windows 托盘气泡（无 GUI 回调时）。
        gui: 可注入 GUI 回调（也可后加 ``add_gui_callback``）。
        logger: 可注入日志器（默认模块 logger；callable 或 logging.Logger）。
    """

    def __init__(
        self,
        *,
        config_path: Optional[str] = None,
        config_dir: Optional[str] = None,
        log_path: Optional[str] = None,
        enabled: Optional[bool] = None,
        events: Optional[Sequence[str]] = None,
        tray: Optional[Callable[[str, str, str], Any]] = None,
        gui: Optional[Callable[[str, str, str], Any]] = None,
        logger: Any = None,
        clock: Optional[Callable[[], float]] = None,
        webhook_poster: Optional[Callable[[str, dict, float], Any]] = None,
    ):
        self.config_path = config_path
        self.config_dir = config_dir
        self.log_path = log_path or NOTIFY_LOG_PATH
        self._enabled_override = enabled
        self._events_override = events
        self._tray = tray
        self._gui_callbacks: list[Callable[[str, str, str], Any]] = []
        if gui is not None:
            self._gui_callbacks.append(gui)
        self._logger = logger
        self._clock = clock or time.time
        self._webhook_poster = webhook_poster
        self._lock = threading.RLock()

    # ── 配置 / 回调 ────────────────────────────────────────────────────
    def settings(self) -> NotifySettings:
        base = load_notify_settings(self.config_path, self.config_dir)
        if self._enabled_override is not None:
            base.enabled = bool(self._enabled_override)
        if self._events_override is not None:
            base.events = _parse_events(self._events_override)
        return base

    def is_enabled(self) -> bool:
        try:
            return bool(self.settings().enabled)
        except Exception:  # noqa: BLE001
            return False

    def allowed_events(self) -> list[str]:
        try:
            return list(self.settings().events)
        except Exception:  # noqa: BLE001
            return list(DEFAULT_NOTIFY_EVENTS)

    def add_gui_callback(self, cb: Callable[[str, str, str], Any]) -> None:
        with self._lock:
            if cb not in self._gui_callbacks:
                self._gui_callbacks.append(cb)

    def remove_gui_callback(self, cb: Callable[[str, str, str], Any]) -> None:
        with self._lock:
            if cb in self._gui_callbacks:
                self._gui_callbacks.remove(cb)

    def wants_event(self, event: Any, settings: Optional[NotifySettings] = None) -> bool:
        """event 可以是字符串或一组候选键：命中 events 里任意一个就算要通知。"""
        try:
            st = settings if settings is not None else self.settings()
            allowed = [str(e).strip() for e in st.events]
            if any(a.lower() in ("*", "all") for a in allowed):
                return True
            keys = [event] if isinstance(event, str) else [str(k) for k in (event or [])]
            return any(k in allowed for k in keys)
        except Exception:  # noqa: BLE001
            return False

    def _event_text(self, event: Any) -> str:
        if not event:
            return ""
        if isinstance(event, str):
            return event
        return ",".join(str(k) for k in event)

    # ── 写 ─────────────────────────────────────────────────────────────
    def _write_file(self, record: dict) -> None:
        path = self.log_path
        directory = os.path.dirname(os.path.abspath(path)) or "."
        with self._lock:
            os.makedirs(directory, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def _log_record(self, record: dict) -> None:
        msg = f"通知：{record.get('title', '')} — {record.get('message', '')}"
        lg = self._logger if self._logger is not None else log
        if callable(lg) and not hasattr(lg, "info"):
            lg(msg)
            return
        level = str(record.get("level", "info") or "info").lower()
        fn = getattr(lg, "error" if level == "error" else
                     "warning" if level in ("warning", "warn") else "info", None)
        if callable(fn):
            fn("%s", msg)

    def display(self, title: str, message: str, level: str = "info") -> list[str]:
        """显示通知（GUI 回调优先，其次托盘气泡，都没有就什么都不做）。返回实际显示渠道。"""
        displayed: list[str] = []
        try:
            with self._lock:
                callbacks = list(self._gui_callbacks)
        except Exception:  # noqa: BLE001
            callbacks = []
        if callbacks:
            for cb in callbacks:
                try:
                    cb(title, message, level)
                    displayed.append("gui")
                except Exception:  # noqa: BLE001
                    pass
            return displayed
        if self._tray is not None:
            try:
                if self._tray(title, message, level) is not False:
                    displayed.append("tray")
            except Exception:  # noqa: BLE001
                pass
            return displayed
        try:
            if _windows_tray_bubble(title, message, level):
                displayed.append("tray")
        except Exception:  # noqa: BLE001
            pass
        return displayed

    def notify(self, title: str, message: str, level: str = "info", *,
               event: Any = "", source: str = "", task: str = "", run_id: str = "",
               extra: Optional[dict] = None, aliases: Optional[Sequence[str]] = None) -> dict:
        """发一条通知。开关关 / 事件被过滤 → 跳过；其余步骤异常一律吞掉。返回结果 dict。"""
        result: dict[str, Any] = {
            "sent": False, "written": False, "displayed": [], "skipped": "",
            "event": self._event_text(event),
        }
        try:
            st = self.settings()
            if not st.enabled:
                result["skipped"] = "disabled"
                return result
            cand: list[str] = []
            if event:
                cand.extend([event] if isinstance(event, str) else [str(k) for k in event])
            cand.extend([str(a) for a in (aliases or [])])
            if cand and not self.wants_event(cand, st):
                result["skipped"] = "event_filtered"
                return result
            now = float(self._clock())
            rec: dict[str, Any] = {
                "time": now,
                "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                "level": str(level or "info"),
                "title": str(title),
                "message": str(message),
                "event": self._event_text(event),
                "source": str(source or ""),
                "task": str(task or ""),
                "run_id": str(run_id or ""),
            }
            if extra:
                rec["extra"] = extra
            result["record"] = rec
            try:
                self._write_file(rec)
                result["written"] = True
            except Exception as e:  # noqa: BLE001
                result["error"] = f"write: {type(e).__name__}: {e}"
            try:
                self._log_record(rec)
            except Exception:  # noqa: BLE001
                pass
            try:
                result["displayed"] = self.display(title, message, level)
            except Exception:  # noqa: BLE001
                result["displayed"] = []
            if st.url:
                try:
                    wh = send_webhook(
                        st.url, st.type, title, message, timeout=st.timeout,
                        event=self._event_text(event), level=level, task=task,
                        run_id=run_id, poster=self._webhook_poster,
                        logger=(self._logger if self._logger is not None else log))
                    result["webhook"] = wh
                    if wh.get("sent"):
                        displayed = list(result.get("displayed") or [])
                        displayed.append("webhook")
                        result["displayed"] = displayed
                except Exception as e:  # noqa: BLE001
                    result["webhook"] = {"sent": False, "error": f"{type(e).__name__}: {e}"}
            result["sent"] = True
            return result
        except Exception as e:  # noqa: BLE001 - 最外层兜底：通知绝不外抛
            result["error"] = f"{type(e).__name__}: {e}"
            return result


# ── 默认通知器（进程级单例）─────────────────────────────────────────────────
_DEFAULT_NOTIFIER: Optional[Notifier] = None
_DEFAULT_LOCK = threading.Lock()


def get_notifier(**kwargs: Any) -> Notifier:
    """取进程级默认通知器（第一次调用时用 kwargs 创建）。"""
    global _DEFAULT_NOTIFIER
    with _DEFAULT_LOCK:
        if _DEFAULT_NOTIFIER is None:
            _DEFAULT_NOTIFIER = Notifier(**kwargs)
        return _DEFAULT_NOTIFIER


def set_notifier(notifier: Optional[Notifier]) -> Optional[Notifier]:
    """替换默认通知器（测试 / 嵌入用）；返回旧实例。"""
    global _DEFAULT_NOTIFIER
    with _DEFAULT_LOCK:
        old = _DEFAULT_NOTIFIER
        _DEFAULT_NOTIFIER = notifier
        return old


def reset_notifier() -> None:
    """丢掉默认通知器（测试用）。"""
    set_notifier(None)


def notify(title: str, message: str, level: str = "info", *,
           event: Any = "", source: str = "", task: str = "", run_id: str = "",
           notifier: Optional[Notifier] = None) -> dict:
    """模块级入口：发一条通知（默认用进程级通知器）。绝不抛异常。"""
    try:
        target = notifier if notifier is not None else get_notifier()
        return target.notify(title, message, level=level, event=event, source=source,
                             task=task, run_id=run_id)
    except Exception as e:  # noqa: BLE001
        return {"sent": False, "written": False, "displayed": [], "skipped": "",
                "event": "" if not event else str(event),
                "error": f"{type(e).__name__}: {e}"}


# ── coordinator 事件 → 通知摘要 ──────────────────────────────────────────────
def notify_keys_for_event(ev: Any) -> list[str]:
    """协调器事件 → 通知事件键（finish 还会按 result.reason 附 timeout / cancelled）。"""
    kind = str(getattr(ev, "kind", "") or "")
    keys: list[str] = []
    if kind == "start":
        keys = ["start"]
    elif kind == "finish":
        keys = ["finish"]
        result = getattr(ev, "result", None)
        reason = str(getattr(result, "reason", "") or "")
        if reason in ("timeout", "cancelled") and reason not in keys:
            keys.append(reason)
    elif kind == "error":
        keys = ["error"]
    elif kind == "pipeline_finish":
        keys = ["pipeline_finish"]
    elif kind == "window":
        keys = ["window"]
    elif kind == "after_action":
        keys = ["after_action"]
    elif kind:
        keys = [kind]
    return keys


def format_coordinator_notification(ev: Any) -> dict:
    """协调器事件 → 通知内容（title / message / level / event / task / run_id / source）。"""
    kind = str(getattr(ev, "kind", "") or "")
    task = str(getattr(ev, "task", "") or "")
    msg = str(getattr(ev, "message", "") or "")
    source = str(getattr(ev, "source", "") or "")
    run_id = str(getattr(ev, "run_id", "") or "")
    result = getattr(ev, "result", None)
    stats = getattr(ev, "stats", None)
    if not isinstance(stats, dict):
        stats = {}
    try:
        secs = float(stats.get("_seconds", 0.0) or 0.0)
    except (TypeError, ValueError):
        secs = 0.0
    keys = notify_keys_for_event(ev)
    info: dict[str, Any] = {"event": keys, "task": task, "run_id": run_id,
                            "source": source, "level": "info"}
    if kind == "start":
        info["title"] = f"任务开始：{task or '系统'}"
        info["message"] = msg or f"{task} 开始运行"
        return info
    if kind == "finish":
        verb = str(getattr(getattr(result, "verb", None), "value", "") or "")
        reason = str(getattr(result, "reason", "") or "")
        rmsg = str(getattr(result, "message", "") or msg)
        if reason == "timeout":
            info["title"] = f"任务超时：{task}"
            info["level"] = "error"
        elif reason == "cancelled":
            info["title"] = f"任务已取消：{task}"
            info["level"] = "warning"
        elif verb == "done":
            info["title"] = f"任务完成：{task}"
            info["level"] = "success"
        else:
            info["title"] = f"任务未完成：{task}（{verb or '?'}）"
            info["level"] = "warning"
        text = f"{task}：{rmsg}" if task else rmsg
        if secs > 0:
            text += f"（{secs:.1f}s）"
        info["message"] = text
        return info
    if kind == "error":
        info["title"] = f"任务出错：{task or '系统'}"
        info["level"] = "error"
        info["message"] = msg
        return info
    if kind == "pipeline_finish":
        info["title"] = "一条龙结束"
        info["level"] = "info"
        info["message"] = msg
        return info
    if kind == "window":
        info["title"] = "窗口变化"
        info["level"] = "warning" if "消失" in msg else "info"
        info["message"] = msg
        return info
    if kind == "after_action":
        info["title"] = "一条龙完成动作"
        info["level"] = "info"
        info["message"] = msg
        return info
    info["title"] = f"事件：{kind or 'unknown'}"
    info["message"] = msg
    return info


def notice_alias_keys(ev: Any) -> list[str]:
    """webhook 友好事件别名（task_done/task_fail/task_timeout/pipeline_done），不改旧事件键。"""
    kind = str(getattr(ev, "kind", "") or "")
    result = getattr(ev, "result", None)
    verb = str(getattr(getattr(result, "verb", None), "value", "") or "")
    reason = str(getattr(result, "reason", "") or "")
    out: list[str] = []
    if kind == "finish":
        out.append("task_done" if verb == "done" else "task_fail")
        if reason == "timeout":
            out.append("task_timeout")
    elif kind == "error":
        out.append("task_fail")
    elif kind == "pipeline_finish":
        out.append("pipeline_done")
    return out


def notify_coordinator_event(ev: Any, notifier: Optional[Notifier] = None) -> Optional[dict]:
    """把协调器事件按 notify.enabled / notify.events 过滤后推成通知（异常全吞）。"""
    try:
        info = format_coordinator_notification(ev)
        if not info.get("event"):
            return None
        target = notifier if notifier is not None else get_notifier()
        return target.notify(
            info.get("title", ""), info.get("message", ""),
            level=info.get("level", "info"), event=info["event"],
            source=info.get("source", ""), task=info.get("task", ""),
            run_id=info.get("run_id", ""),
            aliases=notice_alias_keys(ev),
        )
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "DEFAULT_NOTIFY_EVENTS", "NOTIFY_EVENT_KINDS", "NOTIFY_LOG_PATH",
    "NotifySettings", "Notifier", "load_notify_settings",
    "get_notifier", "set_notifier", "reset_notifier", "notify",
    "notify_keys_for_event", "format_coordinator_notification",
    "notify_coordinator_event",
    "notice_alias_keys",
    "WEBHOOK_TYPES", "build_webhook_payload", "send_webhook",
]
