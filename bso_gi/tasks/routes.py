"""大世界路线执行器：读 ``configs/routes/<name>.yaml`` 逐段跑图。

一段 = 一个航点（世界坐标 / 网格路点 id）。每段：抓新帧 → 小地图定位 →
转向/前进（每拍按当前位姿重新算偏差）→ 到达 → 朝向 → 动作（collect /
interact / teleport）→ 截图确认。每段进出都写日志，进度存检查点。

中断与恢复
----------
- 闪光奇波：路线中途检测到闪光 → 松开按键 → 存检查点（暂停位置）→
  通知玩家手动星结 → 等 GUI/热键「继续路线」→ 走回原位 → 续跑。
  同一段闪光只提醒一次，恢复后检测历史清零。
- 手动暂停 / 任务取消：存检查点（status=paused / interrupted）。
  下次 ``resume=True`` 从检查点所在航点继续；路线或底图版本变了不恢复。

用法::

    plan = RoutePlan.load("configs/routes/example.yaml")
    wmap = WorldMap.load("maps/main_area")
    runner = RouteRunner(ctx, plan, wmap, checkpoint_path="logs/routes/example.json")
    outcome = runner.run()
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

import numpy as np
import yaml

from ..navigation.heading import shortest_turn, vector_to_heading
from ..navigation.worldmap import WorldMap
from .base import ParamSpec, Task, TaskResult

ROUTE_SCHEMA_VERSION = 1
CHECKPOINT_FORMAT = "bso-route-checkpoint"
ACTIONS: tuple[str, ...] = ("none", "collect", "interact", "teleport")
POINT_STATUSES: tuple[str, ...] = ("running", "paused", "paused_flash", "interrupted",
                                   "done", "failed")
MOVE_DEFAULTS: dict[str, Any] = {
    "forward_vk": 0x57,            # W
    "px_per_deg": 3.0,             # 转 1° 需要的鼠标像素（真机标定）
    "turn_tolerance_deg": 10.0,
    "arrive_tolerance_m": 0.8,
    "key_hold": 0.35,              # 每拍前进按住秒数
    "tick": 0.15,
    "max_seconds": 60.0,           # 单段移动超时
    "turn_max_seconds": 8.0,       # 到点后对齐朝向超时
    "return_timeout": 60.0,        # 闪光暂停后回原位超时
}
FLASH_DEFAULTS: dict[str, Any] = {"enabled": True, "poll": 0.2}


class RouteError(Exception):
    """路线配置 / 检查点不合法。"""


def _vk(value: Any, default: int) -> int:
    if value is None:
        return int(default)
    if isinstance(value, int) and not isinstance(value, bool):
        return int(value)
    s = str(value).strip()
    if not s:
        return int(default)
    try:
        return int(s, 0)
    except ValueError:
        pass
    if len(s) == 1:
        return ord(s.upper())
    raise RouteError(f"无法识别的按键: {value!r}")


# ══════════════════════════════════════════════════════════════════════════
# 配置模型
# ══════════════════════════════════════════════════════════════════════════
@dataclass
class TeleportPoint:
    """传送点：地图界面上的点击位置 + 确认按钮 + 到达后的世界坐标。"""

    name: str
    world: Optional[tuple[float, float]] = None
    click: Optional[tuple[int, int]] = None
    confirm: Optional[tuple[int, int]] = None
    map_key: int = 0x4D            # M
    map_wait: float = 1.0
    click_wait: float = 0.8
    wait: float = 4.0              # 点完传送后等落地的秒数
    confirm_timeout: float = 8.0   # 落地后反复定位确认到达的时限
    tolerance_m: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name,
                "world": list(self.world) if self.world is not None else None,
                "click": list(self.click) if self.click is not None else None,
                "confirm": list(self.confirm) if self.confirm is not None else None,
                "map_key": self.map_key, "map_wait": self.map_wait,
                "click_wait": self.click_wait, "wait": self.wait,
                "confirm_timeout": self.confirm_timeout,
                "tolerance_m": self.tolerance_m}

    @classmethod
    def from_dict(cls, name: str, data: Mapping[str, Any]) -> "TeleportPoint":
        if not isinstance(data, Mapping):
            raise RouteError(f"传送点 {name!r} 必须是对象")

        def point(key: str) -> Optional[tuple[int, int]]:
            v = data.get(key)
            if v is None:
                return None
            if not isinstance(v, (list, tuple)) or len(v) != 2:
                raise RouteError(f"传送点 {name!r} 的 {key} 应为 [x, y]: {v!r}")
            return (int(v[0]), int(v[1]))

        wv = data.get("world")
        world = None
        if wv is not None:
            if not isinstance(wv, (list, tuple)) or len(wv) != 2:
                raise RouteError(f"传送点 {name!r} 的 world 应为 [x, y]: {wv!r}")
            world = (float(wv[0]), float(wv[1]))
        tol = data.get("tolerance_m")
        return cls(name=name, world=world, click=point("click"), confirm=point("confirm"),
                   map_key=_vk(data.get("map_key"), 0x4D),
                   map_wait=float(data.get("map_wait", 1.0)),
                   click_wait=float(data.get("click_wait", 0.8)),
                   wait=float(data.get("wait", 4.0)),
                   confirm_timeout=float(data.get("confirm_timeout", 8.0)),
                   tolerance_m=None if tol is None else float(tol))


@dataclass
class RoutePoint:
    """航点：世界坐标（或网格路点）、可选到达朝向、到点动作。"""

    id: str
    world: Optional[tuple[float, float]] = None
    waypoint: str = ""
    heading: Optional[float] = None
    action: str = "none"
    params: dict[str, Any] = field(default_factory=dict)
    label: str = ""

    def resolve(self, world: WorldMap) -> tuple[float, float]:
        if self.world is not None:
            return (float(self.world[0]), float(self.world[1]))
        if self.waypoint:
            if world.grid is None:
                raise RouteError(f"航点 {self.id!r} 引用了网格路点 {self.waypoint!r}，但底图没有网格")
            cell = world.grid.resolve(self.waypoint)
            return world.grid.cell_to_world(cell[0], cell[1])
        raise RouteError(f"航点 {self.id!r} 没有 world 也没有 waypoint")

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "action": self.action}
        if self.world is not None:
            d["world"] = [self.world[0], self.world[1]]
        if self.waypoint:
            d["waypoint"] = self.waypoint
        if self.heading is not None:
            d["heading"] = self.heading
        if self.params:
            d["params"] = dict(self.params)
        if self.label:
            d["label"] = self.label
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], index: int) -> "RoutePoint":
        if not isinstance(data, Mapping):
            raise RouteError(f"points[{index}] 必须是对象")
        pid = str(data.get("id") or f"p{index + 1}")
        world = None
        if data.get("world") is not None:
            wv = data["world"]
            if not isinstance(wv, (list, tuple)) or len(wv) != 2:
                raise RouteError(f"航点 {pid!r} 的 world 应为 [x, y]: {wv!r}")
            world = (float(wv[0]), float(wv[1]))
        waypoint = str(data.get("waypoint") or "")
        if world is None and not waypoint:
            raise RouteError(f"航点 {pid!r} 需要 world 或 waypoint 之一")
        if world is not None and waypoint:
            raise RouteError(f"航点 {pid!r} 不能同时写 world 和 waypoint")
        heading = data.get("heading")
        action = str(data.get("action") or "none")
        if action not in ACTIONS:
            raise RouteError(f"航点 {pid!r} 动作未知: {action!r}（可用 {ACTIONS}）")
        params = data.get("params") or {}
        if not isinstance(params, Mapping):
            raise RouteError(f"航点 {pid!r} 的 params 必须是对象")
        return cls(id=pid, world=world, waypoint=waypoint,
                   heading=None if heading is None else float(heading),
                   action=action, params=dict(params),
                   label=str(data.get("label") or ""))


@dataclass
class RoutePlan:
    """一条路线（``configs/routes/<name>.yaml``）。"""

    name: str
    map: str = ""
    points: list[RoutePoint] = field(default_factory=list)
    move: dict[str, Any] = field(default_factory=lambda: dict(MOVE_DEFAULTS))
    flash: dict[str, Any] = field(default_factory=lambda: dict(FLASH_DEFAULTS))
    teleports: dict[str, TeleportPoint] = field(default_factory=dict)
    description: str = ""
    source: str = ""

    def __post_init__(self) -> None:
        mv = dict(MOVE_DEFAULTS)
        mv.update({k: v for k, v in (self.move or {}).items() if k in MOVE_DEFAULTS})
        self.move = mv
        fl = dict(FLASH_DEFAULTS)
        fl.update({k: v for k, v in (self.flash or {}).items() if k in FLASH_DEFAULTS})
        self.flash = fl

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "schema_version": ROUTE_SCHEMA_VERSION,
            "name": self.name,
            "map": self.map,
            "points": [p.to_dict() for p in self.points],
            "move": dict(self.move),
            "flash": dict(self.flash),
        }
        if self.description:
            d["description"] = self.description
        if self.teleports:
            d["teleports"] = {k: v.to_dict() for k, v in self.teleports.items()}
        return d

    def version(self) -> str:
        """路线内容指纹（检查点校验用）。"""
        body = json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], source: str = "") -> "RoutePlan":
        if not isinstance(data, Mapping):
            raise RouteError("路线配置顶层必须是对象")
        name = str(data.get("name") or "").strip()
        if not name:
            raise RouteError("路线缺少 name")
        raw_points = data.get("points") or []
        if not isinstance(raw_points, list) or not raw_points:
            raise RouteError(f"路线 {name!r} 没有 points")
        points = [RoutePoint.from_dict(p, i) for i, p in enumerate(raw_points)]
        seen: set[str] = set()
        for p in points:
            if p.id in seen:
                raise RouteError(f"航点 id 重复: {p.id!r}")
            seen.add(p.id)
        raw_tp = data.get("teleports") or {}
        if not isinstance(raw_tp, Mapping):
            raise RouteError("teleports 必须是对象")
        teleports = {str(k): TeleportPoint.from_dict(str(k), v) for k, v in raw_tp.items()}
        for p in points:
            if p.action == "teleport":
                to = p.params.get("to")
                if to is not None and str(to) not in teleports and "click" not in p.params:
                    raise RouteError(f"航点 {p.id!r} 的传送点 {to!r} 未在 teleports 里定义")
        return cls(name=name, map=str(data.get("map") or ""), points=points,
                   move=dict(data.get("move") or {}), flash=dict(data.get("flash") or {}),
                   teleports=teleports, description=str(data.get("description") or ""),
                   source=source)

    @classmethod
    def load(cls, path: str) -> "RoutePlan":
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        return cls.from_dict(data, source=str(path))


# ══════════════════════════════════════════════════════════════════════════
# 检查点 / 控制
# ══════════════════════════════════════════════════════════════════════════
@dataclass
class RouteCheckpoint:
    """路线进度：跑到哪个航点、哪个阶段、暂停时的位姿。"""

    route: str
    route_version: str
    map_name: str
    map_version: str
    point_index: int = 0
    phase: str = "moving"          # moving | action | done
    status: str = "running"        # running | paused | paused_flash | interrupted | done | failed
    pause_pose: Optional[dict] = None
    resume_from: Optional[dict] = None   # {"x","y"} 回原位目标
    pending_action: bool = False
    message: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"format": CHECKPOINT_FORMAT, "version": 1,
                "route": self.route, "route_version": self.route_version,
                "map_name": self.map_name, "map_version": self.map_version,
                "point_index": self.point_index, "phase": self.phase,
                "status": self.status, "pause_pose": self.pause_pose,
                "resume_from": self.resume_from, "pending_action": self.pending_action,
                "message": self.message, "updated_at": self.updated_at}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RouteCheckpoint":
        if not isinstance(data, Mapping):
            raise RouteError("检查点必须是对象")
        if data.get("format") not in (None, CHECKPOINT_FORMAT):
            raise RouteError(f"不是路线检查点: {data.get('format')!r}")
        return cls(route=str(data.get("route") or ""),
                   route_version=str(data.get("route_version") or ""),
                   map_name=str(data.get("map_name") or ""),
                   map_version=str(data.get("map_version") or ""),
                   point_index=int(data.get("point_index", 0)),
                   phase=str(data.get("phase") or "moving"),
                   status=str(data.get("status") or "running"),
                   pause_pose=data.get("pause_pose"),
                   resume_from=data.get("resume_from"),
                   pending_action=bool(data.get("pending_action", False)),
                   message=str(data.get("message") or ""),
                   updated_at=float(data.get("updated_at", 0.0)))

    def save(self, path: str) -> None:
        folder = os.path.dirname(os.path.abspath(path))
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str) -> "RouteCheckpoint":
        with open(path, "r", encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))


class RouteControl:
    """跨线程控制：GUI 按钮 / 全局热键调 request_*，执行器轮询 consume_*。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._continue = False
        self._pause = False
        self._stop = False

    def request_continue(self) -> None:
        with self._lock:
            self._continue = True

    def consume_continue(self) -> bool:
        with self._lock:
            v, self._continue = self._continue, False
            return v

    def request_pause(self) -> None:
        with self._lock:
            self._pause = True

    def consume_pause(self) -> bool:
        with self._lock:
            v, self._pause = self._pause, False
            return v

    def request_stop(self) -> None:
        with self._lock:
            self._stop = True

    def consume_stop(self) -> bool:
        with self._lock:
            v, self._stop = self._stop, False
            return v

    def reset(self) -> None:
        with self._lock:
            self._continue = self._pause = self._stop = False


_CONTROL = RouteControl()


def route_control() -> RouteControl:
    """进程级路线控制（热键 / GUI / 任务共用）。"""
    return _CONTROL


def request_route_continue() -> None:
    _CONTROL.request_continue()


def request_route_pause() -> None:
    _CONTROL.request_pause()


def request_route_stop() -> None:
    _CONTROL.request_stop()


# ══════════════════════════════════════════════════════════════════════════
# 执行器
# ══════════════════════════════════════════════════════════════════════════
@dataclass
class RouteOutcome:
    status: str                     # done | interrupted | failed
    message: str = ""
    point_index: int = 0
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass
class _MoveResult:
    status: str                     # arrived | interrupted | timeout
    pose: Any = None
    distance: float = 0.0
    message: str = ""


def _frame_image(frame: Any) -> Optional[np.ndarray]:
    img = getattr(frame, "image", frame)
    if img is None or getattr(img, "ndim", 0) != 3:
        return None
    return img


def frame_diff(a: Any, b: Any) -> float:
    """两张帧的平均绝对像素差（无法比较返回 0）。"""
    ia, ib = _frame_image(a), _frame_image(b)
    if ia is None or ib is None or ia.shape != ib.shape:
        return 0.0
    return float(np.abs(ia.astype(np.int16) - ib.astype(np.int16)).mean())


class RouteRunner:
    """路线执行器。``ctx`` 用鸭子类型（TaskContext 或测试假对象）。"""

    def __init__(self, ctx: Any, plan: RoutePlan, world: WorldMap, *,
                 checkpoint_path: Optional[str] = None,
                 notifier: Optional[Callable[..., Any]] = None,
                 shiny: Any = None,
                 control: Optional[RouteControl] = None,
                 clock: Callable[[], float] = time.monotonic):
        self.ctx = ctx
        self.plan = plan
        self.world = world
        self.checkpoint_path = checkpoint_path
        self.notifier = notifier
        self.shiny = shiny
        self.control = control or _CONTROL
        self._clock = clock
        self._release_fn = None
        self._fwd_held = False
        self._pause_xy: Optional[tuple[float, float]] = None
        self._release_fn = self._make_releaser()

    # ── 基础 ────────────────────────────────────────────────────────────
    @property
    def move(self) -> dict[str, Any]:
        return self.plan.move

    @property
    def flash_enabled(self) -> bool:
        return bool(self.plan.flash.get("enabled", True))

    def _log(self, msg: str, level: str = "info") -> None:
        logger = getattr(self.ctx, "log", None)
        try:
            fn = getattr(logger, level, None)
            if callable(fn):
                fn(msg)
            elif callable(logger):
                logger(msg)
        except Exception:  # noqa: BLE001
            pass

    def _make_releaser(self) -> Callable[[], None]:
        def release() -> None:
            inp = getattr(self.ctx, "input", None)
            if inp is not None:
                try:
                    inp.release_all()
                except Exception:  # noqa: BLE001
                    pass
            self._fwd_held = False
        return release

    def _release(self) -> None:
        if self._release_fn is not None:
            self._release_fn()

    def _key_down(self, vk: int) -> None:
        inp = getattr(self.ctx, "input", None)
        if inp is None:
            return
        try:
            inp.key_down(vk)
            self._fwd_held = True
        except Exception:  # noqa: BLE001
            pass

    def _key_up(self, vk: int) -> None:
        inp = getattr(self.ctx, "input", None)
        if inp is not None:
            try:
                inp.key_up(vk)
            except Exception:  # noqa: BLE001
                pass
        self._fwd_held = False

    def _move_by(self, dx: int, dy: int = 0) -> None:
        inp = getattr(self.ctx, "input", None)
        if inp is None or (dx == 0 and dy == 0):
            return
        try:
            inp.move_by(int(dx), int(dy))
        except Exception:  # noqa: BLE001
            pass

    def _click(self, x: int, y: int) -> None:
        try:
            self.ctx.click(int(x), int(y), jitter=False)
        except TypeError:
            self.ctx.click(int(x), int(y))

    def _abort(self) -> bool:
        try:
            if callable(getattr(self.ctx, "should_stop", None)) and self.ctx.should_stop():
                return True
        except Exception:  # noqa: BLE001
            pass
        return self.control.consume_stop()

    # ── 检查点 ──────────────────────────────────────────────────────────
    def _save_checkpoint(self, point_index: int, phase: str, status: str, *,
                         pause_pose: Optional[dict] = None,
                         resume_from: Optional[dict] = None,
                         pending_action: bool = False,
                         message: str = "") -> RouteCheckpoint:
        ck = RouteCheckpoint(route=self.plan.name, route_version=self.plan.version(),
                             map_name=self.world.name, map_version=self.world.version,
                             point_index=int(point_index), phase=phase, status=status,
                             pause_pose=pause_pose, resume_from=resume_from,
                             pending_action=bool(pending_action), message=message,
                             updated_at=time.time())
        if self.checkpoint_path:
            try:
                ck.save(self.checkpoint_path)
            except Exception as e:  # noqa: BLE001
                self._log(f"检查点保存失败: {e}", "warning")
        return ck

    def load_resume(self) -> Optional[int]:
        """读检查点；版本不匹配 / 已完成 → None（从头跑）。"""
        if not self.checkpoint_path or not os.path.exists(self.checkpoint_path):
            return None
        try:
            ck = RouteCheckpoint.load(self.checkpoint_path)
        except Exception as e:  # noqa: BLE001
            self._log(f"检查点读取失败，忽略: {e}", "warning")
            return None
        if ck.status in ("done",):
            return None
        if ck.route != self.plan.name or ck.route_version != self.plan.version():
            self._log("检查点路线版本不匹配，不恢复", "warning")
            return None
        if ck.map_name != self.world.name or ck.map_version != self.world.version:
            self._log("检查点底图版本不匹配，不恢复", "warning")
            return None
        if not (0 <= ck.point_index <= len(self.plan.points)):
            return None
        return ck.point_index

    # ── 通知 ────────────────────────────────────────────────────────────
    def _notify_flash(self, hit: Any, point_index: int) -> None:
        title = "发现闪光奇波，路线已暂停"
        msg = (f"路线「{self.plan.name}」第 {point_index + 1}/{len(self.plan.points)} 段"
               f"检测到闪光（{hit.describe()}）。已暂停并保存检查点，请手动完成星结；"
               f"完成后按「继续路线」热键 / GUI 按钮恢复。")
        try:
            if self.notifier is not None:
                self.notifier(title, msg, level="warning", event="shiny_pause",
                              source="world_route", task="world_route")
            else:
                from .. import notify as _notify_mod
                _notify_mod.notify(title, msg, level="warning", event="shiny_pause",
                                   source="world_route", task="world_route")
        except Exception as e:  # noqa: BLE001
            self._log(f"闪光通知发送失败: {e}", "warning")

    def _wait_continue(self) -> bool:
        poll = float(self.plan.flash.get("poll", 0.2))
        while True:
            if self._abort():
                return False
            if self.control.consume_continue():
                return True
            self.ctx.sleep(poll)

    # ── 转向 / 前进 ──────────────────────────────────────────────────────
    def _steer(self, pose: Any, target: tuple[float, float]) -> None:
        tx, ty = target
        dx, dy = tx - float(pose.x), ty - float(pose.y)
        desired = vector_to_heading(dx, dy)
        turn = shortest_turn(float(pose.heading_deg), desired)
        tol = float(self.move["turn_tolerance_deg"])
        if abs(turn) > tol:
            if self._fwd_held:
                self._key_up(int(self.move["forward_vk"]))
            px = int(round(turn * float(self.move["px_per_deg"])))
            if px == 0:
                px = 1 if turn > 0 else -1
            self._move_by(px, 0)
            return
        hold = float(self.move["key_hold"])
        vk = int(self.move["forward_vk"])
        self._key_down(vk)
        self.ctx.sleep(hold)
        self._key_up(vk)

    def _align_heading(self, point: RoutePoint, point_index: int) -> bool:
        """到点后把朝向转到航点要求的角度（只用转向，不前进）。"""
        if point.heading is None:
            return True
        deadline = self._clock() + float(self.move["turn_max_seconds"])
        tol = float(self.move["turn_tolerance_deg"])
        while self._clock() < deadline:
            if self._abort():
                return False
            frame = self.ctx.grab()
            pose = self.world.locate(frame)
            if pose is not None:
                turn = shortest_turn(float(pose.heading_deg), float(point.heading))
                if abs(turn) <= tol:
                    return True
                px = int(round(turn * float(self.move["px_per_deg"])))
                if px == 0:
                    px = 1 if turn > 0 else -1
                self._move_by(px, 0)
            self.ctx.sleep(float(self.move["tick"]))
        self._log(f"[{point_index + 1}/{len(self.plan.points)}] {point.id} 朝向对齐超时", "warning")
        return False

    # ── 移动 ────────────────────────────────────────────────────────────
    def _move_to(self, target: tuple[float, float], *, phase: str, point_index: int,
                 timeout: float, use_shiny: bool, label: str = "") -> _MoveResult:
        tol = float(self.move["arrive_tolerance_m"])
        tick = float(self.move["tick"])
        deadline = self._clock() + float(timeout)
        warned_nolocate = False
        last_log = self._clock()
        while True:
            if self._abort():
                self._release()
                return _MoveResult("interrupted", message="已中断")
            frame = self.ctx.grab()
            now = self._clock()
            pose = self.world.locate(frame)
            if use_shiny and self.flash_enabled and self.shiny is not None:
                hit = self.shiny.feed(frame, now)
                if hit is not None:
                    res = self._flash_pause(hit, pose, point_index, phase)
                    if res == "interrupted":
                        return _MoveResult("interrupted", pose=pose, message="闪光暂停期间被中断")
                    if self._pause_xy is not None:
                        back = self._move_to(self._pause_xy, phase=phase,
                                             point_index=point_index,
                                             timeout=float(self.move["return_timeout"]),
                                             use_shiny=False, label="回到暂停位置")
                        if back.status != "arrived":
                            return back
                        self._log(f"已回到暂停位置 ({self._pause_xy[0]:.1f}, {self._pause_xy[1]:.1f})，继续路线")
                    self.shiny.reset()
                    self._pause_xy = None
                    self._save_checkpoint(point_index, phase, "running")
                    deadline = self._clock() + float(timeout)
                    warned_nolocate = False
                    continue
            if self.control.consume_pause():
                self._release()
                self._log(f"[{point_index + 1}/{len(self.plan.points)}] 手动暂停，已存检查点")
                self._save_checkpoint(point_index, phase, "paused")
                if not self._wait_continue():
                    self._save_checkpoint(point_index, phase, "interrupted")
                    return _MoveResult("interrupted", pose=pose, message="暂停期间被中断")
                self._save_checkpoint(point_index, phase, "running")
                deadline = self._clock() + float(timeout)
                continue
            if pose is None:
                self._release()
                if not warned_nolocate or self._clock() - last_log > 3.0:
                    self._log(f"[{point_index + 1}/{len(self.plan.points)}] {label}：小地图未定位到，等待")
                    warned_nolocate = True
                    last_log = self._clock()
                self.ctx.sleep(tick)
                continue
            dist = math.hypot(target[0] - pose.x, target[1] - pose.y)
            if dist <= tol:
                self._release()
                return _MoveResult("arrived", pose=pose, distance=dist)
            if now >= deadline:
                self._release()
                return _MoveResult("timeout", pose=pose, distance=dist,
                                   message=f"{timeout:.0f}s 内未到达（距目标 {dist:.1f}m）")
            self._steer(pose, target)
            self.ctx.sleep(tick)

    # ── 闪光暂停 ────────────────────────────────────────────────────────
    def _flash_pause(self, hit: Any, pose: Any, point_index: int, phase: str) -> str:
        self._release()
        if pose is None:
            for _ in range(3):
                frame = self.ctx.grab()
                pose = self.world.locate(frame)
                if pose is not None:
                    break
                self.ctx.sleep(float(self.move["tick"]))
        self._pause_xy = (float(pose.x), float(pose.y)) if pose is not None else None
        self._save_checkpoint(
            point_index, phase, "paused_flash",
            pause_pose=pose.to_dict() if pose is not None else None,
            resume_from=({"x": self._pause_xy[0], "y": self._pause_xy[1]}
                         if self._pause_xy is not None else None),
            pending_action=(phase == "action"),
            message=hit.describe())
        self._log(f"[{point_index + 1}/{len(self.plan.points)}] 发现闪光奇波 {hit.describe()}，"
                  f"暂停并保存检查点（{self.checkpoint_path or '未配置路径'}）")
        self._notify_flash(hit, point_index)
        if not self._wait_continue():
            self._save_checkpoint(
                point_index, phase, "interrupted",
                pause_pose=pose.to_dict() if pose is not None else None,
                resume_from=({"x": self._pause_xy[0], "y": self._pause_xy[1]}
                             if self._pause_xy is not None else None),
                pending_action=(phase == "action"),
                message=hit.describe())
            return "interrupted"
        self._log("收到继续指令，准备回到暂停位置")
        return "resumed"

    # ── 动作 ────────────────────────────────────────────────────────────
    def _do_action(self, point: RoutePoint, target: tuple[float, float], pose: Any,
                   point_index: int) -> tuple[bool, str]:
        if point.action == "none":
            return True, "无动作"
        if point.action in ("collect", "interact"):
            return self._do_key_action(point, target, point_index)
        if point.action == "teleport":
            return self._do_teleport(point, point_index)
        return False, f"未知动作 {point.action!r}"

    def _do_key_action(self, point: RoutePoint, target: tuple[float, float],
                       point_index: int) -> tuple[bool, str]:
        p = point.params
        vk = _vk(p.get("vk"), 0x46)        # F
        wait = float(p.get("wait", 1.0))
        retries = max(0, int(p.get("retries", 2)))
        confirm = str(p.get("confirm", "change"))
        threshold = float(p.get("change_threshold", 0.5))
        tol = float(p.get("tolerance_m", self.move["arrive_tolerance_m"]))
        before = self.ctx.grab()
        for attempt in range(retries + 1):
            self.ctx.key(vk)
            self.ctx.sleep(wait)
            after = self.ctx.grab()
            if confirm == "none":
                return True, "已按键（未配置确认）"
            if confirm == "locate":
                cur = self.world.locate(after)
                if cur is not None and math.hypot(target[0] - cur.x, target[1] - cur.y) <= tol:
                    return True, "画面定位确认仍在目标点"
            elif confirm == "change":
                diff = frame_diff(before, after)
                if diff > threshold:
                    return True, f"截图确认画面变化（差值 {diff:.2f}）"
                self._log(f"[{point_index + 1}/{len(self.plan.points)}] {point.id} 动作后画面无变化"
                          f"（差值 {diff:.2f}），重试 {attempt + 1}/{retries}")
            else:
                return False, f"未知确认方式 {confirm!r}"
            if attempt < retries:
                before = after
        return False, f"{point.id} 动作后截图确认失败（重试 {retries} 次）"

    def _resolve_teleport(self, point: RoutePoint) -> TeleportPoint:
        p = point.params
        name = p.get("to")
        if name is not None and str(name) in self.plan.teleports:
            base = self.plan.teleports[str(name)]
            tp = TeleportPoint.from_dict(base.name, {**base.to_dict(), **{
                k: v for k, v in p.items() if k != "to"}})
            return tp
        return TeleportPoint.from_dict(str(p.get("name") or point.id), p)

    def _do_teleport(self, point: RoutePoint, point_index: int) -> tuple[bool, str]:
        tp = self._resolve_teleport(point)
        if tp.click is None:
            return False, f"{point.id} 传送点 {tp.name!r} 没有配置 click（地图界面的点击位置）"
        self._log(f"[{point_index + 1}/{len(self.plan.points)}] {point.id} 传送 → {tp.name}")
        before = self.ctx.grab()
        self.ctx.key(int(tp.map_key))
        self.ctx.sleep(tp.map_wait)
        self._click(*tp.click)
        self.ctx.sleep(tp.click_wait)
        if tp.confirm is not None:
            self._click(*tp.confirm)
            self.ctx.sleep(tp.click_wait)
        self.ctx.sleep(tp.wait)
        if tp.world is None:
            after = self.ctx.grab()
            diff = frame_diff(before, after)
            if diff > 0.5:
                return True, f"传送后截图确认画面变化（差值 {diff:.2f}）"
            return False, f"{point.id} 传送后画面无变化，未确认到达"
        tol = tp.tolerance_m if tp.tolerance_m is not None else float(self.move["arrive_tolerance_m"])
        deadline = self._clock() + tp.confirm_timeout
        while self._clock() < deadline:
            if self._abort():
                return False, "传送确认期间被中断"
            cur = self.world.locate(self.ctx.grab())
            if cur is not None and math.hypot(tp.world[0] - cur.x, tp.world[1] - cur.y) <= tol:
                return True, f"传送到达确认 ({cur.x:.1f}, {cur.y:.1f})"
            self.ctx.sleep(float(self.move["tick"]))
        return False, f"{point.id} 传送后 {tp.confirm_timeout:.0f}s 内未定位到 {tp.name!r}"

    # ── 主循环 ──────────────────────────────────────────────────────────
    def run(self, resume: bool = True) -> RouteOutcome:
        points = self.plan.points
        total = len(points)
        start = 0
        if resume:
            got = self.load_resume()
            if got is not None:
                start = got
        self.control.reset()
        self._release()
        if start >= total:
            return RouteOutcome("done", f"路线 {self.plan.name} 已完成（检查点无剩余航点）",
                                point_index=total)
        if start > 0:
            self._log(f"从检查点恢复：第 {start + 1}/{total} 段")
        for idx in range(start, total):
            point = points[idx]
            target = point.resolve(self.world)
            self._log(f"[{idx + 1}/{total}] 前往 {point.id}（{target[0]:.1f}, {target[1]:.1f}）"
                      + (f" {point.label}" if point.label else ""))
            self._save_checkpoint(idx, "moving", "running")
            mv = self._move_to(target, phase="moving", point_index=idx,
                               timeout=float(self.move["max_seconds"]), use_shiny=True,
                               label=f"前往 {point.id}")
            if mv.status == "interrupted":
                self._save_checkpoint(idx, "moving", "interrupted")
                self._log(f"路线在 [{idx + 1}/{total}] {point.id} 中断，检查点已保存")
                return RouteOutcome("interrupted", f"在 {point.id} 中断", idx)
            if mv.status != "arrived":
                self._save_checkpoint(idx, "moving", "failed", message=mv.message)
                self._log(f"[{idx + 1}/{total}] {point.id} 未到达：{mv.message}", "warning")
                return RouteOutcome("failed", f"{point.id} 未到达：{mv.message}", idx)
            self._log(f"[{idx + 1}/{total}] 到达 {point.id}（距目标 {mv.distance:.2f}m）")
            pose = mv.pose
            if point.heading is not None:
                if not self._align_heading(point, idx):
                    if self._abort():
                        self._save_checkpoint(idx, "moving", "interrupted")
                        return RouteOutcome("interrupted", f"在 {point.id} 对齐朝向时中断", idx)
            self._save_checkpoint(idx, "action", "running", pending_action=(point.action != "none"))
            ok, msg = self._do_action(point, target, pose, idx)
            if not ok:
                if self._abort():
                    self._save_checkpoint(idx, "action", "interrupted", pending_action=True)
                    return RouteOutcome("interrupted", f"在 {point.id} 动作时中断", idx)
                self._save_checkpoint(idx, "action", "failed", pending_action=True, message=msg)
                self._log(f"[{idx + 1}/{total}] {point.id} 动作失败：{msg}", "warning")
                return RouteOutcome("failed", msg, idx)
            self._log(f"[{idx + 1}/{total}] {point.id} {point.action}：{msg}")
            self._save_checkpoint(idx + 1, "moving", "running")
        self._save_checkpoint(total, "done", "done")
        self._log(f"路线 {self.plan.name} 完成（{total} 段）")
        return RouteOutcome("done", f"路线 {self.plan.name} 完成（{total} 段）", total)


# ══════════════════════════════════════════════════════════════════════════
# 任务
# ══════════════════════════════════════════════════════════════════════════
def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class WorldRouteTask(Task):
    """大世界路线跑图任务（registry 内置注册）。"""

    name = "world_route"
    label = "大世界路线跑图"
    description = "按路线配置自动跑图：小地图定位、偏差纠正、到点动作、传送；遇闪光奇波暂停等继续。"
    default_interval = 6 * 3600
    default_enabled = False
    hide_in_task_list = False
    requires: tuple[str, ...] = ()
    run_timeout = None
    param_schema = (
        ParamSpec("route", "路线配置", "text",
                  hint="configs/routes/<name>.yaml 的文件名或路径", default="example"),
        ParamSpec("map", "底图目录", "text", hint="maps/<name>；留空读路线里的 map", default=""),
        ParamSpec("checkpoint", "检查点文件", "text",
                  hint="留空 = logs/routes/<route>.json", default=""),
        ParamSpec("resume", "从检查点继续", "bool", hint="true = 读取检查点续跑", default=True),
        ParamSpec("flash", "闪光奇波监听", "bool", hint="路线中途检测到闪光就暂停提醒", default=True),
    )

    def _resolve_route_path(self, text: str) -> str:
        text = str(text or "").strip()
        if os.path.isabs(text):
            return text
        if text.endswith((".yaml", ".yml")) or os.sep in text or "/" in text:
            return text if os.path.exists(text) else os.path.join(_repo_root(), text)
        return os.path.join(_repo_root(), "configs", "routes", text + ".yaml")

    def run(self, ctx: Any) -> Any:
        from ..vision.shiny import ShinyConfig, ShinyWatcher

        cfg = self.config
        route_text = str(cfg.get("route") or "example")
        try:
            plan = RoutePlan.load(self._resolve_route_path(route_text))
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(300, f"路线配置读取失败: {e}", reason="route_config")
        map_text = str(cfg.get("map") or plan.map or "").strip()
        if not map_text:
            return TaskResult.defer(300, "没有配置底图（route.map / map 参数）", reason="route_map")
        map_path = map_text if os.path.isabs(map_text) else (
            map_text if os.path.isdir(map_text) else os.path.join(_repo_root(), map_text))
        if not os.path.isdir(map_path):
            return TaskResult.defer(300, f"缺少底图 {map_text}（先运行 tools/map_learn.py 采集）",
                                    reason="route_map_missing")
        try:
            wmap = WorldMap.load(map_path)
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(300, f"底图加载失败: {e}", reason="route_map")
        ck_text = str(cfg.get("checkpoint") or "").strip()
        if ck_text:
            ck_path = ck_text if os.path.isabs(ck_text) else os.path.join(_repo_root(), ck_text)
        else:
            ck_path = os.path.join(_repo_root(), "logs", "routes", plan.name + ".json")
        resume = bool(cfg.get("resume", True))
        shiny = None
        if bool(cfg.get("flash", True)) and plan.flash.get("enabled", True):
            mcfg = wmap.cfg
            shiny = ShinyWatcher(ShinyConfig(minimap_region=tuple(mcfg.region)))
        runner = RouteRunner(ctx, plan, wmap, checkpoint_path=ck_path,
                             shiny=shiny, control=_CONTROL)
        try:
            outcome = runner.run(resume=resume)
        except Exception as e:  # noqa: BLE001
            return TaskResult.retry(600, f"路线执行异常: {e}", reason=f"exception:{type(e).__name__}")
        finally:
            try:
                ctx.input.release_all()
            except Exception:  # noqa: BLE001
                pass
        stats = {"route": plan.name, "points": len(plan.points), "point_index": outcome.point_index}
        if outcome.status == "done":
            return TaskResult.done(outcome.message, **stats)
        if outcome.status == "interrupted":
            return TaskResult.defer(60, outcome.message + "（检查点已保存）",
                                    reason="route_interrupted", **stats)
        return TaskResult.retry(600, outcome.message, reason="route_failed", **stats)
