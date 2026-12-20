"""宏录制与回放。

- 录制：记录点击 / 按键 / 滚轮 / 等待，以及截图确认点（confirm）；
  每一步带 ``delay``（距上一步的时间间隔，秒）。
- 存盘：``configs/macros/<name>.json``。
- 回放：按顺序执行，``confirm=True`` 的步骤执行后抓一帧确认（存图并计算摘要），
  ``confirm`` 步骤可带 ``verify`` 回调做进一步判定。
- CLI：``python -m bso_gi.macro record --name demo --seconds 10``
       ``python -m bso_gi.macro play --name demo [--speed 1.0] [--dry-run]``

不启动游戏；CLI 回放走 App.start_resources()（需要窗口）。GUI 开发者页有按钮。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .paths import CONFIG_DIR, LOG_DIR

MACRO_FORMAT = "bso_gi.macro"
MACRO_VERSION = 1
_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff][A-Za-z0-9_.\-\u4e00-\u9fff]{0,39}$")
STEP_KINDS = ("click", "key", "wait", "scroll", "confirm")


class MacroError(ValueError):
    """宏文件格式非法或执行失败。"""


def macro_dir(config_dir: Optional[str] = None) -> str:
    return os.path.join(os.path.abspath(config_dir or CONFIG_DIR), "macros")


def _safe_name(name: str) -> str:
    s = str(name or "").strip()
    if not s or not _NAME_RE.match(s) or s.startswith("."):
        raise MacroError("宏名称只能用中文、字母、数字、_、-，长度 1–40")
    return s


@dataclass
class MacroStep:
    kind: str
    x: int = 0
    y: int = 0
    button: str = "left"
    key: str = ""
    dy: int = 0
    seconds: float = 0.0
    delay: float = 0.0
    confirm: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.kind == "click":
            out.update(x=int(self.x), y=int(self.y), button=self.button or "left")
        elif self.kind == "key":
            out["key"] = self.key
        elif self.kind == "scroll":
            out.update(x=int(self.x), y=int(self.y), dy=int(self.dy))
        elif self.kind == "wait":
            out["seconds"] = float(self.seconds)
        elif self.kind == "confirm":
            out["note"] = self.note
        if self.delay:
            out["delay"] = round(float(self.delay), 3)
        if self.confirm and self.kind not in ("confirm", "wait"):
            out["confirm"] = True
        if self.note and self.kind != "confirm":
            out["note"] = self.note
        return out

    @classmethod
    def from_dict(cls, raw: Any) -> "MacroStep":
        if not isinstance(raw, dict):
            raise MacroError("步骤不是对象")
        kind = str(raw.get("kind", "")).strip().lower()
        if kind not in STEP_KINDS:
            raise MacroError(f"未知步骤类型：{kind!r}")
        try:
            delay = max(0.0, float(raw.get("delay", 0.0) or 0.0))
            if kind == "click":
                return cls("click", x=int(raw["x"]), y=int(raw["y"]),
                           button=str(raw.get("button", "left") or "left"),
                           delay=delay, confirm=bool(raw.get("confirm", False)),
                           note=str(raw.get("note", "") or ""))
            if kind == "key":
                key = str(raw.get("key", "")).strip()
                if not key:
                    raise MacroError("按键步骤缺少 key")
                return cls("key", key=key, delay=delay,
                           confirm=bool(raw.get("confirm", False)),
                           note=str(raw.get("note", "") or ""))
            if kind == "scroll":
                return cls("scroll", x=int(raw.get("x", 0) or 0), y=int(raw.get("y", 0) or 0),
                           dy=int(raw.get("dy", 0) or 0), delay=delay,
                           confirm=bool(raw.get("confirm", False)),
                           note=str(raw.get("note", "") or ""))
            if kind == "wait":
                return cls("wait", seconds=max(0.0, float(raw.get("seconds", 0.0) or 0.0)),
                           delay=delay)
            return cls("confirm", note=str(raw.get("note", "") or ""), delay=delay,
                       confirm=True)
        except MacroError:
            raise
        except Exception as e:  # noqa: BLE001
            raise MacroError(f"步骤字段非法：{e}") from e


@dataclass
class Macro:
    name: str
    steps: list[MacroStep] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    screen: tuple[int, int] = (1920, 1080)

    def to_dict(self) -> dict[str, Any]:
        return {"format": MACRO_FORMAT, "version": MACRO_VERSION, "name": self.name,
                "created_at": self.created_at, "screen": list(self.screen),
                "steps": [s.to_dict() for s in self.steps]}

    @classmethod
    def from_dict(cls, raw: Any) -> "Macro":
        if not isinstance(raw, dict):
            raise MacroError("宏文件不是对象")
        if raw.get("format") not in (None, MACRO_FORMAT):
            raise MacroError("不是 BsoGI 宏文件")
        name = _safe_name(raw.get("name", ""))
        steps_raw = raw.get("steps")
        if not isinstance(steps_raw, list):
            raise MacroError("宏缺少 steps 列表")
        steps = [MacroStep.from_dict(s) for s in steps_raw]
        screen = raw.get("screen") or [1920, 1080]
        try:
            screen_t = (int(screen[0]), int(screen[1]))
        except Exception:  # noqa: BLE001
            screen_t = (1920, 1080)
        return cls(name=name, steps=steps, created_at=float(raw.get("created_at", 0.0) or 0.0),
                   screen=screen_t)

    def summary(self) -> str:
        counts: dict[str, int] = {}
        for s in self.steps:
            counts[s.kind] = counts.get(s.kind, 0) + 1
        parts = " ".join(f"{k}×{v}" for k, v in sorted(counts.items()))
        return f"{self.name} · {len(self.steps)} 步" + (f"（{parts}）" if parts else "")


# ── 存取 ────────────────────────────────────────────────────────────────
def save_macro(macro: Macro, directory: Optional[str] = None) -> str:
    name = _safe_name(macro.name)
    d = directory or macro_dir()
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name + ".json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(macro.to_dict(), f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def load_macro(path_or_name: str, directory: Optional[str] = None) -> Macro:
    d = directory or macro_dir()
    p = str(path_or_name)
    if not os.path.isfile(p):
        p = os.path.join(d, _safe_name(path_or_name) + ".json")
    if not os.path.isfile(p):
        raise MacroError(f"找不到宏：{path_or_name}")
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:  # noqa: BLE001
        raise MacroError(f"宏文件读取失败：{e}") from e
    m = Macro.from_dict(raw)
    if not m.name:
        m.name = _safe_name(os.path.splitext(os.path.basename(p))[0])
    return m


def list_macros(directory: Optional[str] = None) -> list[str]:
    d = directory or macro_dir()
    if not os.path.isdir(d):
        return []
    return sorted(os.path.splitext(fn)[0] for fn in os.listdir(d)
                  if not fn.startswith(".") and fn.lower().endswith(".json"))


def delete_macro(name: str, directory: Optional[str] = None) -> bool:
    p = os.path.join(directory or macro_dir(), _safe_name(name) + ".json")
    if os.path.isfile(p):
        os.remove(p)
        return True
    return False


# ── 录制器 ──────────────────────────────────────────────────────────────
class MacroRecorder:
    """纯逻辑录制器：外部把观察到的事件喂给 record_*，用 clock 计算时间间隔。"""

    def __init__(self, name: str, *, clock: Callable[[], float] = time.monotonic,
                 screen: tuple[int, int] = (1920, 1080)):
        self.name = _safe_name(name)
        self.clock = clock
        self.screen = screen
        self.steps: list[MacroStep] = []
        self._last = clock()

    def _delay(self) -> float:
        now = float(self.clock())
        d = max(0.0, now - self._last)
        self._last = now
        return d

    def record_click(self, x: int, y: int, button: str = "left") -> MacroStep:
        st = MacroStep("click", x=int(x), y=int(y), button=button or "left", delay=self._delay())
        self.steps.append(st)
        return st

    def record_key(self, key: str) -> MacroStep:
        st = MacroStep("key", key=str(key), delay=self._delay())
        self.steps.append(st)
        return st

    def record_scroll(self, x: int, y: int, dy: int) -> MacroStep:
        st = MacroStep("scroll", x=int(x), y=int(y), dy=int(dy), delay=self._delay())
        self.steps.append(st)
        return st

    def record_wait(self, seconds: float) -> MacroStep:
        st = MacroStep("wait", seconds=max(0.0, float(seconds)), delay=0.0)
        self.steps.append(st)
        self._last = float(self.clock())
        return st

    def record_confirm(self, note: str = "截图确认") -> MacroStep:
        st = MacroStep("confirm", note=note, delay=self._delay(), confirm=True)
        self.steps.append(st)
        return st

    def mark_confirm_on_last(self) -> bool:
        for st in reversed(self.steps):
            if st.kind in ("click", "key", "scroll"):
                st.confirm = True
                return True
        return False

    def to_macro(self) -> Macro:
        return Macro(name=self.name, steps=list(self.steps), screen=self.screen)


class _WinPoller:
    """Windows 全局输入轮询（GetAsyncKeyState + GetCursorPos），返回点击/按键名/滚轮。"""

    _KEYS = {0x1B: "escape", 0x0D: "enter", 0x20: "space", 0x09: "tab", 0x08: "backspace",
             0x26: "up", 0x28: "down", 0x25: "left", 0x27: "right",
             0x10: "shift", 0x11: "ctrl", 0x12: "alt"}
    _KEYS.update({0x70 + i: f"f{i + 1}" for i in range(12)})
    _KEYS.update({0x41 + i: chr(ord("a") + i) for i in range(26)})
    _KEYS.update({0x30 + i: str(i) for i in range(10)})

    def __init__(self) -> None:
        import ctypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._prev: dict[int, bool] = {}
        self._wheel_acc = 0

    @staticmethod
    def cursor_pos() -> tuple[int, int]:
        import ctypes
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
        pt = POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        return int(pt.x), int(pt.y)

    def poll(self) -> list[tuple[str, dict[str, Any]]]:
        out: list[tuple[str, dict[str, Any]]] = []
        x, y = self.cursor_pos()

        def down(vk: int) -> bool:
            return bool(self.user32.GetAsyncKeyState(vk) & 0x8000)

        for vk, name in ((0x01, "left"), (0x02, "right"), (0x04, "middle")):
            cur = down(vk)
            if cur and not self._prev.get(vk):
                out.append(("click", {"x": x, "y": y, "button": name}))
            self._prev[vk] = cur
        for vk, name in self._KEYS.items():
            cur = down(vk)
            if cur and not self._prev.get(vk):
                out.append(("key", {"key": name}))
            self._prev[vk] = cur
        return out


def record_live(name: str, seconds: float = 10.0, *, directory: Optional[str] = None,
                poller: Any = None, sleep: Callable[[float], None] = time.sleep,
                logger: Optional[Callable[[str], None]] = None,
                stop_event: Any = None) -> Macro:
    """在 Windows 上实时录制全局输入 seconds 秒并保存；返回 Macro。"""
    rec = MacroRecorder(name)
    poller = poller or _WinPoller()
    end = time.monotonic() + max(0.1, float(seconds))
    if logger:
        logger(f"开始录制宏 {name}（{seconds:.0f} 秒）：现在去游戏里操作")
    while time.monotonic() < end and not (stop_event is not None and stop_event.is_set()):
        for kind, kw in poller.poll():
            if kind == "click":
                rec.record_click(int(kw.get("x", 0)), int(kw.get("y", 0)), kw.get("button", "left"))
            elif kind == "key":
                rec.record_key(kw.get("key", ""))
        sleep(0.02)
    macro = rec.to_macro()
    save_macro(macro, directory)
    if logger:
        logger(f"录制完成：{macro.summary()} → {os.path.join(directory or macro_dir(), macro.name + '.json')}")
    return macro


# ── 回放器 ──────────────────────────────────────────────────────────────
@dataclass
class PlayResult:
    ok: bool = True
    executed: int = 0
    total: int = 0
    error: str = ""
    frames: list[str] = field(default_factory=list)
    failed_step: int = -1


def _press_key(inp: Any, key: str) -> None:
    from .hotkey import parse_hotkey
    mods, vk = parse_hotkey(str(key))
    mod_vks = []
    if mods & 1:
        mod_vks.append(0x12)
    if mods & 2:
        mod_vks.append(0x11)
    if mods & 4:
        mod_vks.append(0x10)
    if mods & 8:
        mod_vks.append(0x5B)
    if mod_vks and hasattr(inp, "hotkey"):
        inp.hotkey(*mod_vks, vk)
    else:
        inp.key_press(vk)


def _frame_digest(frame: Any) -> str:
    try:
        if isinstance(frame, (bytes, bytearray)):
            data = bytes(frame)
        else:
            import numpy as np
            arr = np.asarray(frame)
            data = arr.tobytes()
        return hashlib.sha256(data).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        return ""


def save_frame_png(frame: Any, path: str) -> bool:
    try:
        from PIL import Image
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        arr = frame
        if not isinstance(frame, (bytes, bytearray)):
            import numpy as np
            arr = np.asarray(frame)
            if arr.ndim == 3 and arr.shape[2] >= 3:
                Image.fromarray(arr[:, :, :3][:, :, ::-1]).save(path)  # BGR → RGB
                return True
        return False
    except Exception:  # noqa: BLE001
        return False


def replay_macro(macro: Macro, inp: Any, *, grab: Optional[Callable[[], Any]] = None,
                 verify: Optional[Callable[[Any, MacroStep], Any]] = None,
                 sleep: Callable[[float], None] = time.sleep, speed: float = 1.0,
                 dry_run: bool = False, frame_dir: Optional[str] = None,
                 cancel: Optional[Callable[[], bool]] = None,
                 logger: Optional[Callable[[str], None]] = None) -> PlayResult:
    """按顺序回放宏；每步前等 delay/speed；confirm 步骤抓帧确认（存图 + 摘要）。"""
    res = PlayResult(total=len(macro.steps))
    spd = max(0.05, float(speed or 1.0))
    savedir = frame_dir or os.path.join(LOG_DIR, "macro-frames")

    def _sleep(sec: float) -> None:
        if sec > 0:
            sleep(sec / spd)

    for idx, st in enumerate(macro.steps):
        if cancel is not None and cancel():
            res.ok = False
            res.error = "已取消"
            res.failed_step = idx
            return res
        try:
            if st.delay > 0:
                _sleep(st.delay)
            if st.kind == "wait":
                _sleep(st.seconds)
            elif st.kind == "click":
                if not dry_run:
                    inp.click(st.x, st.y, st.button)
            elif st.kind == "key":
                if not dry_run:
                    _press_key(inp, st.key)
            elif st.kind == "scroll":
                if not dry_run and hasattr(inp, "scroll"):
                    inp.scroll(st.x, st.y, st.dy)
            elif st.kind == "confirm":
                pass
            need_confirm = st.kind == "confirm" or st.confirm
            if need_confirm:
                if grab is not None:
                    try:
                        frame = grab()
                    except Exception as e:  # noqa: BLE001
                        frame = None
                        if logger:
                            logger(f"宏回放：第 {idx + 1} 步截图失败：{e}")
                    if frame is not None:
                        digest = _frame_digest(frame)
                        path = os.path.join(savedir, f"{macro.name}-{idx + 1:03d}.png")
                        save_frame_png(frame, path)
                        res.frames.append(path)
                        if logger:
                            logger(f"宏回放：第 {idx + 1} 步截图确认 {os.path.basename(path)} ({digest})")
                        if verify is not None:
                            ok = verify(frame, st)
                            if ok is False:
                                res.ok = False
                                res.error = f"第 {idx + 1} 步截图确认未通过" + (f"：{st.note}" if st.note else "")
                                res.failed_step = idx
                                return res
            res.executed += 1
        except Exception as e:  # noqa: BLE001
            res.ok = False
            res.error = f"第 {idx + 1} 步执行失败：{e}"
            res.failed_step = idx
            return res
    return res


# ── CLI ─────────────────────────────────────────────────────────────────
def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="BsoGI 宏录制/回放")
    ap.add_argument("--config-dir", default=None)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("record")
    p.add_argument("--name", required=True)
    p.add_argument("--seconds", type=float, default=10.0)
    p = sub.add_parser("play")
    p.add_argument("--name", required=True)
    p.add_argument("--speed", type=float, default=1.0)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--hwnd", type=lambda s: int(s, 0), default=0)
    p = sub.add_parser("list")
    args = ap.parse_args(argv)
    directory = macro_dir(args.config_dir) if args.config_dir else None
    try:
        if args.cmd == "record":
            record_live(args.name, args.seconds, directory=directory, logger=print)
            return 0
        if args.cmd == "list":
            for nm in list_macros(directory):
                print(nm)
            return 0
        if args.cmd == "play":
            macro = load_macro(args.name, directory=directory)
            from .app import App
            app = App(dry_run=args.dry_run)
            app.start_resources()
            try:
                ctx = app.new_context(run_id="macro")
                res = replay_macro(macro, ctx.input, grab=ctx.grab, speed=args.speed,
                                   dry_run=args.dry_run, logger=print)
            finally:
                app.stop_resources()
            print(f"回放{'完成' if res.ok else '失败'}：{res.executed}/{res.total} 步" +
                  (f" — {res.error}" if res.error else ""))
            return 0 if res.ok else 1
        ap.print_help()
        return 0
    except (MacroError, ValueError) as e:
        print("错误：" + str(e))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
