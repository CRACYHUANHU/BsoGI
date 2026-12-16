"""实时触发器内核：数据模型 + 读 configs/triggers*.yaml + 后台轮询执行器。

原来「实时触发」的轮询线程长在 ``tools/gui_tk.py`` 里；现在收进核心：

- 数据模型 :class:`Trigger`（name / type[state|always|window] / interval / state / task / enabled），
  从 ``configs/triggers*.yaml`` 读，**兼容旧写法**：``label`` / ``when: {state: ...}`` /
  ``action: {task: ...}`` / ``cooldown`` / ``enable`` / ``switch``，以及顶层列表、
  ``triggers`` 列表、``triggers`` 映射、顶层映射几种文件结构；
- :class:`TriggerEngine`：后台线程按 ``configs/app.yaml`` 的
  ``capture.trigger_interval_ms`` 轮询：
    - ``always``：到间隔就命中；
    - ``window``：有目标窗口（app.yaml 的 ``window.hwnd`` 有效，或自动找到游戏窗口）；
    - ``state`` ：抓一帧 → ``bso_gi.vision.screen_state.detect_state(use_ocr=False)``
      等到配置的画面状态；
  命中后走 ``coordinator.run(task, source="trigger")``，**协调器忙（返回 None）就跳过**；
  每个触发器的 ``interval``（秒）同时是冷却时间（只有成功提交才刷新冷却）。
- 提供 ``start() / stop() / is_running / status() / snapshot()``；GUI 只做配置编辑、开关、显示状态。

命令行快速查看（不启动轮询）::

    python -m bso_gi.tasks.triggers
    python -m bso_gi.tasks.triggers --status
"""
from __future__ import annotations

import glob
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ..config import CONFIG_DIR, atomic_write_text, atomic_write_yaml, read_yaml

log = logging.getLogger(__name__)


# ── 常量 / 默认值 ───────────────────────────────────────────────────────────
TRIGGERS_DEFAULT_TEXT = (
    "# 实时触发配置（GUI「实时触发」页维护，也可以手改）\n"
    "#\n"
    "# 规范写法（GUI 的「触发器编辑」保存出来的就是这种）：\n"
    "#   triggers:\n"
    "#     - name: 检测到主界面就领奖励\n"
    "#       type: state          # state=画面状态 / always=定时或总是 / window=游戏窗口存在\n"
    "#       interval: 30         # 间隔（秒）：也当冷却时间，两次触发至少隔这么久\n"
    "#       state: main_hud      # type=state 时要等的画面状态\n"
    "#       task: claim_rewards  # 触发后运行的任务名（bso_gi.tasks.registry 里的名字）\n"
    "#       enabled: false       # 也可以写成 enable / switch\n"
    "#\n"
    "# 也兼容旧写法：label / when: {state: ...} / action: {task: ...} / cooldown: 300，\n"
    "# 以及在 triggers_*.yaml 里用列表 / 映射写的其它触发器（GUI 里同样能勾选开关）。\n"
    "#\n"
    "# 执行器（bso_gi.tasks.triggers.TriggerEngine）按 configs/app.yaml 的\n"
    "# capture.trigger_interval_ms 轮询；命中后调用 coordinator.run(task, source=\"trigger\")。\n"
    "triggers: []\n"
)

#: 触发器类型：key → 中文显示名
TRIGGER_TYPE_LABELS: dict[str, str] = {
    "state": "画面状态",
    "always": "定时 / 总是",
    "window": "游戏窗口存在",
}
#: 画面状态的候选（对应 bso_gi.vision.screen_state.STATE_LABELS）
TRIGGER_STATES: tuple[str, ...] = (
    "main_hud", "menu", "mail", "activity", "title", "loading",
    "home_inside", "home_hub", "home_farm", "home_feed", "harvest_popup", "unknown",
)


def _base_dir(config_dir: Optional[str] = None) -> str:
    return os.path.abspath(config_dir or CONFIG_DIR)


def trigger_type_label(ttype: Any) -> str:
    return TRIGGER_TYPE_LABELS.get(str(ttype or ""), TRIGGER_TYPE_LABELS["always"])


def trigger_type_key(label: Any) -> str:
    label = str(label or "").strip()
    if label in TRIGGER_TYPE_LABELS:
        return label
    for key, lbl in TRIGGER_TYPE_LABELS.items():
        if lbl == label:
            return key
    return "always"


# ── 文件位置 / 读 ───────────────────────────────────────────────────────────
def trigger_config_path(config_dir: Optional[str] = None) -> str:
    """GUI 编辑的那份触发器清单：configs/triggers.yaml（其它 triggers_*.yaml 只读 + 开关）。"""
    return os.path.join(_base_dir(config_dir), "triggers.yaml")


def trigger_files(config_dir: Optional[str] = None) -> list[str]:
    base = _base_dir(config_dir)
    return sorted(glob.glob(os.path.join(base, "triggers*.yaml")))


def ensure_triggers_file(config_dir: Optional[str] = None) -> str:
    """没有任何 triggers*.yaml 时，建一个空结构（triggers: []）。"""
    files = trigger_files(config_dir)
    if files:
        return files[0]
    path = trigger_config_path(config_dir)
    atomic_write_text(path, TRIGGERS_DEFAULT_TEXT)
    return path


def _trigger_name_of(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    return str(item.get("name") or item.get("label") or "")


def trigger_record_from_item(item: Any) -> dict:
    """把一条触发器（兼容旧 when/action/cooldown 写法）规整成编辑器/执行器用的字段。"""
    item = item if isinstance(item, dict) else {}
    when = item.get("when") if isinstance(item.get("when"), dict) else {}
    action = item.get("action") if isinstance(item.get("action"), dict) else {}
    ttype = str(item.get("type") or "")
    state = str(item.get("state", when.get("state", "")) or "")
    task = str(item.get("task", action.get("task", "")) or "")
    if not ttype:
        ttype = "state" if state else "always"
    if ttype not in TRIGGER_TYPE_LABELS:
        ttype = "always"
    interval_raw = item.get("interval", item.get("cooldown", 30))
    try:
        interval = int(round(float(interval_raw)))
    except (TypeError, ValueError):
        interval = 30
    return {
        "name": _trigger_name_of(item) or "触发器",
        "type": ttype,
        "interval": max(1, interval),
        "state": state,
        "task": task,
        "enabled": bool(item.get("enabled", item.get("enable", item.get("switch", False)))),
    }


def _trigger_entry(path: str, item: Any, fmt: str, key: Any, default_name: str) -> Optional[dict]:
    if not isinstance(item, dict):
        return None
    for candidate in ("enabled", "enable", "switch"):
        if candidate in item:
            enabled_key = candidate
            break
    else:
        enabled_key = "enabled"
    name = str(item.get("name") or default_name)
    label = str(item.get("label") or item.get("title") or item.get("description")
                or item.get("desc") or name)
    description = str(item.get("description") or item.get("desc") or "")
    if description == label:
        description = ""
    enabled_raw = item.get(enabled_key, False)
    return {
        "file": path,
        "format": fmt,
        "key": key,
        "name": name,
        "label": label,
        "description": description,
        "enabled": bool(enabled_raw),
        "enabled_key": enabled_key,
        "record": trigger_record_from_item(item),
    }


def _entries_from_trigger_raw(path: str, raw: Any) -> list[dict]:
    out: list[dict] = []
    stem = os.path.splitext(os.path.basename(path))[0]
    if isinstance(raw, list):
        for i, item in enumerate(raw):
            entry = _trigger_entry(path, item, "list", i, f"{stem}#{i + 1}")
            if entry:
                out.append(entry)
        return out
    if not isinstance(raw, dict):
        return out
    trg = raw.get("triggers")
    if isinstance(trg, list):
        for i, item in enumerate(trg):
            entry = _trigger_entry(path, item, "triggers_list", i, f"{stem}#{i + 1}")
            if entry:
                out.append(entry)
    elif isinstance(trg, dict):
        for name, item in trg.items():
            entry = _trigger_entry(path, item, "triggers_map", str(name), str(name))
            if entry:
                out.append(entry)
    else:
        meta = {"version", "enabled", "current", "config", "name"}
        for name, item in raw.items():
            if name in meta or not isinstance(item, dict):
                continue
            entry = _trigger_entry(path, item, "map", str(name), str(name))
            if entry:
                out.append(entry)
    return out


def load_trigger_entries(config_dir: Optional[str] = None) -> list[dict]:
    """列出所有 triggers*.yaml 里的触发器（带文件 / 位置 / 启用键等元信息，GUI 用）。"""
    entries: list[dict] = []
    for path in trigger_files(config_dir):
        raw = read_yaml(path, None)
        entries.extend(_entries_from_trigger_raw(path, raw))
    return entries


def set_trigger_enabled(entry: dict, enabled: bool) -> None:
    """把某个触发器的 enabled 写回它所在的 triggers*.yaml（保留它原本用的键名）。"""
    path = entry["file"]
    fmt = entry["format"]
    key = entry["key"]
    raw = read_yaml(path, None)
    target: Any = None
    if fmt == "list":
        if isinstance(raw, list) and isinstance(key, int) and 0 <= key < len(raw):
            target = raw[key]
    elif fmt == "triggers_list":
        seq = raw.get("triggers") if isinstance(raw, dict) else None
        if isinstance(seq, list) and isinstance(key, int) and 0 <= key < len(seq):
            target = seq[key]
    elif fmt == "triggers_map":
        seq = raw.get("triggers") if isinstance(raw, dict) else None
        if isinstance(seq, dict):
            target = seq.get(key)
    else:  # map：顶层 name → dict
        if isinstance(raw, dict):
            target = raw.get(key)
    if not isinstance(target, dict):
        raise ValueError(f"触发器已不存在（文件被改过）：{entry.get('name')}")
    target[entry.get("enabled_key") or "enabled"] = bool(enabled)
    atomic_write_yaml(path, raw)


# ── GUI 编辑用：configs/triggers.yaml 的增删改 ──────────────────────────────
def load_trigger_items(config_dir: Optional[str] = None) -> list[dict]:
    """读 configs/triggers.yaml 的触发器列表（原样 dict 列表，供编辑 / 增删）。"""
    raw = read_yaml(trigger_config_path(config_dir), None)
    if isinstance(raw, list):
        return [dict(x) for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict):
        trg = raw.get("triggers")
        if isinstance(trg, list):
            return [dict(x) for x in trg if isinstance(x, dict)]
        if isinstance(trg, dict):
            out = []
            for name, item in trg.items():
                if isinstance(item, dict):
                    d = dict(item)
                    d.setdefault("name", str(name))
                    out.append(d)
            return out
    return []


def save_trigger_items(items: list[dict], config_dir: Optional[str] = None) -> None:
    header = (
        "# 实时触发配置（GUI「实时触发」页维护，也可以手改）\n"
        "# 每条：name 名称 / type 类型(state|always|window) / interval 间隔秒 / "
        "state 画面状态 / task 触发任务 / enabled 启用\n"
    )
    atomic_write_yaml(trigger_config_path(config_dir), {"triggers": list(items)}, header=header)


def trigger_upsert_item(record: dict, config_dir: Optional[str] = None,
                        original_name: Optional[str] = None) -> None:
    """新增或更新一条触发器（original_name 给定时按旧名找条目并保留它其它字段）。"""
    items = load_trigger_items(config_dir)
    rec = dict(record)
    name = str(rec.get("name") or "").strip()
    if not name:
        raise ValueError("触发器名称不能为空")
    rec["name"] = name
    if original_name is not None:
        for i, it in enumerate(items):
            if _trigger_name_of(it) == str(original_name):
                for j, other in enumerate(items):
                    if j != i and _trigger_name_of(other) == name:
                        raise ValueError(f"触发器名称已存在：{name}")
                merged = dict(it)
                merged.update(rec)
                merged["name"] = name
                items[i] = merged
                save_trigger_items(items, config_dir)
                return
        raise ValueError(f"触发器不存在：{original_name}")
    if any(_trigger_name_of(it) == name for it in items):
        raise ValueError(f"触发器名称已存在：{name}")
    rec.setdefault("enabled", False)
    items.append(rec)
    save_trigger_items(items, config_dir)


def trigger_delete_item(name: str, config_dir: Optional[str] = None) -> bool:
    items = load_trigger_items(config_dir)
    keep = [it for it in items if _trigger_name_of(it) != str(name)]
    if len(keep) == len(items):
        return False
    save_trigger_items(keep, config_dir)
    return True


# ── 数据模型 ────────────────────────────────────────────────────────────────
@dataclass
class Trigger:
    """一条触发器（执行器用的规范化模型）。"""

    name: str
    type: str = "always"       # state / always / window
    interval: float = 30.0     # 间隔（秒），同时是冷却时间
    state: str = ""            # type=state 时要等的画面状态
    task: str = ""             # 命中后要运行的任务名
    enabled: bool = False
    label: str = ""
    description: str = ""
    source: str = ""           # 来自哪个文件
    format: str = ""
    key: Any = None
    enabled_key: str = "enabled"

    @classmethod
    def from_item(cls, item: Any, *, default_name: str = "", source: str = "",
                  fmt: str = "", key: Any = None, enabled_key: str = "enabled") -> "Trigger":
        rec = trigger_record_from_item(item)
        item = item if isinstance(item, dict) else {}
        name = str(item.get("name") or default_name or rec["name"])
        label = str(item.get("label") or item.get("title") or item.get("description")
                    or item.get("desc") or name)
        description = str(item.get("description") or item.get("desc") or "")
        if description == label:
            description = ""
        return cls(
            name=name, type=rec["type"], interval=float(rec["interval"]),
            state=rec["state"], task=rec["task"], enabled=bool(rec["enabled"]),
            label=label, description=description, source=str(source or ""),
            format=str(fmt or ""), key=key,
            enabled_key=str(enabled_key or "enabled"),
        )

    def to_item(self) -> dict:
        """规范字段（写回 triggers.yaml 用）。"""
        interval: Any = int(self.interval) if float(self.interval).is_integer() else float(self.interval)
        return {
            "name": self.name, "type": self.type, "interval": interval,
            "state": self.state, "task": self.task, "enabled": bool(self.enabled),
        }

    def summary(self) -> str:
        parts = [f"类型 {trigger_type_label(self.type)}",
                 f"间隔 {int(self.interval)}s"]
        if self.type == "state":
            parts.append(f"状态 {self.state or '-'}")
        if self.task:
            parts.append(f"任务 {self.task}")
        return " · ".join(parts)


def trigger_from_entry(entry: dict) -> Trigger:
    """load_trigger_entries() 的一条 → Trigger 模型（enabled 以文件里实际值为准）。"""
    rec = entry.get("record") or trigger_record_from_item({})
    return Trigger(
        name=str(entry.get("name") or rec.get("name") or "触发器"),
        type=str(rec.get("type") or "always"),
        interval=float(rec.get("interval") or 30),
        state=str(rec.get("state") or ""),
        task=str(rec.get("task") or ""),
        enabled=bool(entry.get("enabled")),
        label=str(entry.get("label") or entry.get("name") or ""),
        description=str(entry.get("description") or ""),
        source=str(entry.get("file") or ""),
        format=str(entry.get("format") or ""),
        key=entry.get("key"),
        enabled_key=str(entry.get("enabled_key") or "enabled"),
    )


def load_triggers(config_dir: Optional[str] = None) -> list[Trigger]:
    """从 configs/triggers*.yaml 读出全部触发器（规范化 Trigger 列表）。"""
    return [trigger_from_entry(e) for e in load_trigger_entries(config_dir)]


# ── 执行器 ──────────────────────────────────────────────────────────────────
def _read_app_cfg_for_engine(config_dir: Optional[str] = None) -> dict:
    data = read_yaml(os.path.join(_base_dir(config_dir), "app.yaml"), {})
    return dict(data) if isinstance(data, dict) else {}


def _capture_backend_from_app_cfg(app_cfg: dict) -> str:
    cap = app_cfg.get("capture") if isinstance(app_cfg, dict) else {}
    backend = str((cap or {}).get("backend") or "auto").strip().lower()
    return backend if backend in ("auto", "wgc", "bitblt", "dxgi", "printwindow", "mss") else "auto"


def _default_capture_factory(hwnd: int, backend: str):
    from ..capture import ScreenCapture

    cap = ScreenCapture(int(hwnd), backend=backend or "auto")
    cap.start()
    return cap


def _default_state_detector(frame: Any) -> str:
    from ..vision.screen_state import detect_state

    state, _conf, _ev = detect_state(frame, use_ocr=False)
    return str(state)


def _close_capture(cap: Any) -> None:
    if cap is None:
        return
    for method in ("stop", "close"):
        fn = getattr(cap, method, None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
            break


class TriggerEngine:
    """实时触发执行器（后台轮询线程）。

    Args:
        coordinator: 协调器（要 ``run(task, source="trigger")``）；不传就懒加载
            :func:`bso_gi.tasks.coordinator.get_coordinator`。
        config_dir: 配置目录（默认项目 ``configs/``）。
        capture_factory: ``(hwnd, backend) -> 抓图对象（要有 grab()）``，默认 ScreenCapture。
        hwnd_resolver: ``() -> Optional[int]``，默认 app.yaml 的 ``window.hwnd``（有效时）
            否则自动找游戏窗口。
        state_detector: ``frame -> 状态名``，默认 ``screen_state.detect_state(use_ocr=False)``。
        app_cfg_loader: ``(config_dir) -> dict``，默认读 app.yaml（取 trigger_interval_ms / backend）。
        triggers_loader: ``(config_dir) -> list[Trigger]``，默认 :func:`load_triggers`。
        clock: ``() -> float``，默认 ``time.monotonic``（冷却用；测试可注入假时钟）。
        on_event: ``callable(dict)``，事件：``start`` / ``stop`` / ``fire`` / ``busy`` / ``error``。
        min_tick: 轮询间隔下限（秒），默认 0.02。
    """

    def __init__(
        self,
        coordinator: Any = None,
        config_dir: Optional[str] = None,
        *,
        capture_factory: Optional[Callable[[int, str], Any]] = None,
        hwnd_resolver: Optional[Callable[[], Optional[int]]] = None,
        state_detector: Optional[Callable[[Any], str]] = None,
        app_cfg_loader: Optional[Callable[[Optional[str]], dict]] = None,
        triggers_loader: Optional[Callable[[Optional[str]], list]] = None,
        clock: Optional[Callable[[], float]] = None,
        on_event: Optional[Callable[[dict], None]] = None,
        min_tick: float = 0.02,
    ):
        self._coordinator = coordinator
        self.config_dir = os.path.abspath(config_dir) if config_dir else None
        self._capture_factory = capture_factory or _default_capture_factory
        self._hwnd_resolver = hwnd_resolver or self._default_hwnd_resolver
        self._state_detector = state_detector or _default_state_detector
        self._app_cfg_loader = app_cfg_loader or _read_app_cfg_for_engine
        self._triggers_loader = triggers_loader or load_triggers
        self._clock = clock or time.monotonic
        self._on_event = on_event
        self._min_tick = max(0.001, float(min_tick))

        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event: Optional[threading.Event] = None
        self._last_fire: dict[Any, float] = {}
        self._fired = 0
        self._skipped_busy = 0
        self._last_error = ""
        self._last_fired: Optional[dict] = None
        self._last_trigger_count = 0
        self._last_interval_ms = 0

    # ── 默认依赖 ────────────────────────────────────────────────────────
    def _default_hwnd_resolver(self) -> Optional[int]:
        try:
            cfg = self._app_cfg_loader(self.config_dir)
        except Exception:  # noqa: BLE001
            cfg = {}
        try:
            hwnd = int(((cfg.get("window") or {}) if isinstance(cfg, dict) else {}).get("hwnd", 0) or 0)
        except (TypeError, ValueError):
            hwnd = 0
        if hwnd:
            try:
                from ..win32 import api

                if api.user32.IsWindow(hwnd):
                    return hwnd
            except Exception:  # noqa: BLE001
                pass
        try:
            from ..win32.window import AZUR_PROMILIA, find_game_window

            w = find_game_window(AZUR_PROMILIA)
            return int(w.hwnd) if w is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _get_coordinator(self) -> Any:
        coord = self._coordinator
        if coord is None:
            try:
                from .coordinator import get_coordinator

                coord = get_coordinator()
                self._coordinator = coord
            except Exception:  # noqa: BLE001
                return None
        return coord

    # ── 生命周期 ────────────────────────────────────────────────────────
    @property
    def thread(self) -> Optional[threading.Thread]:
        with self._lock:
            return self._thread

    @property
    def is_running(self) -> bool:
        with self._lock:
            th = self._thread
        return bool(th is not None and th.is_alive())

    def start(self) -> bool:
        """启动后台轮询线程（已在跑就直接返回 True）。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event = threading.Event()
            self._thread = threading.Thread(
                target=self._loop, args=(self._stop_event,), daemon=True,
                name="BsoGI-trigger-engine")
            self._thread.start()
        self._emit({"kind": "start"})
        return True

    def stop(self, timeout: float = 2.0) -> bool:
        """停止后台线程（幂等）。返回线程是否已退出。"""
        with self._lock:
            ev = self._stop_event
            th = self._thread
        if ev is not None:
            ev.set()
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=max(0.1, float(timeout)))
            except Exception:  # noqa: BLE001
                pass
        alive = bool(th is not None and th.is_alive())
        self._emit({"kind": "stop"})
        return not alive

    def snapshot(self) -> dict[str, Any]:
        """当前状态：是否在跑 / 命中次数 / 忙跳过次数 / 上次错误 / 上次命中 / 冷却表。"""
        with self._lock:
            th = self._thread
            cooldowns: dict[str, float] = {}
            for key, when in self._last_fire.items():
                name = key[1] if isinstance(key, tuple) and len(key) > 1 else str(key)
                cooldowns[str(name)] = round(float(when), 3)
            return {
                "running": bool(th is not None and th.is_alive()),
                "fired": self._fired,
                "skipped_busy": self._skipped_busy,
                "last_error": self._last_error,
                "last_fired": dict(self._last_fired) if self._last_fired else None,
                "last_fire_at": cooldowns,
                "trigger_count": self._last_trigger_count,
                "interval_ms": self._last_interval_ms,
            }

    def status(self) -> dict[str, Any]:
        """同 :meth:`snapshot`（名字对齐 start/stop/status/snapshot 的调用习惯）。"""
        return self.snapshot()

    # ── 内部 ────────────────────────────────────────────────────────────
    def _emit(self, payload: dict) -> None:
        cb = self._on_event
        if cb is None:
            return
        try:
            cb(dict(payload))
        except Exception:  # noqa: BLE001
            log.debug("触发事件回调异常", exc_info=True)

    def _set_error(self, message: str) -> None:
        with self._lock:
            self._last_error = str(message)

    @staticmethod
    def _trigger_key(trig: Any) -> tuple[str, str]:
        """冷却用的稳定身份：来源文件 + 名字（同名不同文件互不影响）。"""
        return (str(getattr(trig, "source", "") or ""), str(getattr(trig, "name", "") or ""))

    def _loop(self, stop_event: threading.Event) -> None:
        cap: Any = None
        cap_key: Optional[tuple[int, str]] = None
        try:
            while not stop_event.is_set():
                try:
                    app_cfg = self._app_cfg_loader(self.config_dir)
                    if not isinstance(app_cfg, dict):
                        app_cfg = {}
                except Exception as e:  # noqa: BLE001
                    app_cfg = {}
                    self._set_error(f"读取 app.yaml 失败: {e}")
                try:
                    cap_cfg = app_cfg.get("capture") if isinstance(app_cfg.get("capture"), dict) else {}
                    ms = int(round(float((cap_cfg or {}).get("trigger_interval_ms", 50) or 50)))
                except (TypeError, ValueError):
                    ms = 50
                tick = max(self._min_tick, min(5.0, ms / 1000.0))
                try:
                    triggers = [t for t in self._triggers_loader(self.config_dir)
                                if bool(getattr(t, "enabled", False))]
                except Exception as e:  # noqa: BLE001
                    self._set_error(f"读取触发器失败: {e}")
                    triggers = []
                with self._lock:
                    self._last_trigger_count = len(triggers)
                    self._last_interval_ms = int(ms)
                now = float(self._clock())
                for trig in triggers:
                    if stop_event.is_set():
                        break
                    name = str(getattr(trig, "name", "") or "触发器")
                    task = str(getattr(trig, "task", "") or "").strip()
                    if not task:
                        continue
                    interval = max(0.0, float(getattr(trig, "interval", 30.0) or 0.0))
                    key = self._trigger_key(trig)
                    with self._lock:
                        last = self._last_fire.get(key)
                    if last is not None and (now - last) < interval:
                        continue
                    ttype = str(getattr(trig, "type", "always") or "always")
                    ok = False
                    if ttype == "window":
                        try:
                            hwnd = self._hwnd_resolver()
                        except Exception as e:  # noqa: BLE001
                            hwnd = None
                            self._set_error(f"窗口检测失败: {e}")
                        ok = hwnd is not None
                    elif ttype == "state":
                        want = str(getattr(trig, "state", "") or "").strip()
                        try:
                            hwnd = self._hwnd_resolver()
                        except Exception:  # noqa: BLE001
                            hwnd = None
                        if want and hwnd is not None:
                            backend = _capture_backend_from_app_cfg(app_cfg)
                            try:
                                if cap is None or cap_key != (int(hwnd), backend):
                                    _close_capture(cap)
                                    cap = self._capture_factory(int(hwnd), backend)
                                    cap_key = (int(hwnd), backend)
                                frame = cap.grab()
                                state = self._state_detector(frame)
                                ok = (state == want)
                            except Exception as e:  # noqa: BLE001
                                self._set_error(f"触发器[{name}] 抓图/识别失败: {e}")
                                _close_capture(cap)
                                cap = None
                                cap_key = None
                                ok = False
                    else:  # always
                        ok = True
                    if ok:
                        self._fire(trig, now)
                stop_event.wait(tick)
        finally:
            _close_capture(cap)

    def _fire(self, trig: Any, now: float) -> bool:
        """命中：走 coordinator.run(task, source="trigger")；忙（None）就跳过、不记冷却。"""
        name = str(getattr(trig, "name", "") or "触发器")
        task = str(getattr(trig, "task", "") or "").strip()
        coord = self._get_coordinator()
        if coord is None:
            self._set_error("协调器不可用")
            self._emit({"kind": "error", "name": name, "task": task,
                        "message": "协调器不可用"})
            return False
        try:
            rid = coord.run(task, source="trigger")
        except Exception as e:  # noqa: BLE001
            self._set_error(f"调用协调器失败: {e}")
            self._emit({"kind": "error", "name": name, "task": task,
                        "message": f"调用协调器失败: {e}"})
            return False
        if rid is None:
            reason = str(getattr(coord, "last_error", "") or "忙")
            with self._lock:
                self._skipped_busy += 1
                self._last_error = f"协调器忙，跳过触发器 {name}: {reason}"
            self._emit({"kind": "busy", "name": name, "task": task, "message": reason})
            return False
        key = self._trigger_key(trig)
        with self._lock:
            self._last_fire[key] = now
            self._fired += 1
            self._last_fired = {"name": name, "task": task, "run_id": str(rid),
                                "at": time.time()}
            self._last_error = ""
        self._emit({"kind": "fire", "name": name, "task": task, "run_id": str(rid)})
        return True


# ── 命令行：只读查看，不启动轮询 ────────────────────────────────────────────
def _main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser("triggers", description="查看 configs/triggers*.yaml 里的触发器")
    ap.add_argument("--config-dir", help="配置目录（默认 configs/）")
    ap.add_argument("--status", action="store_true", help="同时打印引擎快照（未启动时 running=false）")
    args = ap.parse_args(argv)
    entries = load_trigger_entries(args.config_dir)
    print(f"共 {len(entries)} 个触发器（configs/triggers*.yaml）：")
    for e in entries:
        rec = e.get("record") or {}
        flag = "启用" if e.get("enabled") else "停用"
        print(f"  [{flag}] {e.get('name')}  类型={trigger_type_label(rec.get('type'))}  "
              f"间隔={rec.get('interval')}s  状态={rec.get('state') or '-'}  "
              f"任务={rec.get('task') or '-'}  ({os.path.basename(str(e.get('file') or ''))})")
    if args.status:
        eng = TriggerEngine(config_dir=args.config_dir)
        print("engine:", eng.snapshot())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
