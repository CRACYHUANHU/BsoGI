"""定时任务（计划任务）：configs/schedules.yaml + 后台每分钟检查。

配置示例（``configs/schedules.yaml``）::

    schedules:
      - name: 每天凌晨一条龙
        enabled: true
        time: "04:05"          # 每天 HH:MM（24 小时制）
        days: [1, 2, 3, 4, 5]  # 周几（ISO：1=周一 … 7=周日；省略 = 每天）
        action: run_pipeline   # run_pipeline 或 run_task:<任务名>
      - name: 晚上补一次邮件
        enabled: false
        time: "22:30"
        action: run_task:claim_rewards

后台线程 :class:`ScheduleRunner` 每隔 ``poll`` 秒调用 :meth:`check`；到点且
今天还没触发过 → 记日志、调 ``executor(entry)``（默认交给 TaskCoordinator），并记下
``(name, 日期)`` 防止同一天重复触发。执行器抛异常只记日志不崩线程。
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional

from .config import CONFIG_DIR, atomic_write_yaml, read_yaml

log = logging.getLogger(__name__)

SCHEDULES_FILENAME = "schedules.yaml"
SCHEDULES_DEFAULT_TEXT = (
    "# 定时任务 / 计划任务（GUI「设置」页可查看/开关，也可以手改）\n"
    "# 每条：name / enabled / time \"HH:MM\" / days（ISO 周几 1=周一..7=周日，省略=每天）/\n"
    "#       action: run_pipeline（跑一条龙） 或 run_task:<任务名>（跑单个任务）\n"
    "# 示例：\n"
    "#   schedules:\n"
    "#     - name: 每天凌晨一条龙\n"
    "#       enabled: false\n"
    "#       time: \"04:05\"\n"
    "#       days: [1, 2, 3, 4, 5]\n"
    "#       action: run_pipeline\n"
    "#     - name: 晚上补领邮件\n"
    "#       enabled: false\n"
    "#       time: \"22:30\"\n"
    "#       action: run_task:claim_rewards\n"
    "schedules: []\n"
)

_WEEKDAY_NAMES = {
    "mon": 1, "monday": 1, "周一": 1, "星期一": 1,
    "tue": 2, "tuesday": 2, "周二": 2, "星期二": 2,
    "wed": 3, "wednesday": 3, "周三": 3, "星期三": 3,
    "thu": 4, "thursday": 4, "周四": 4, "星期四": 4,
    "fri": 5, "friday": 5, "周五": 5, "星期五": 5,
    "sat": 6, "saturday": 6, "周六": 6, "星期六": 6,
    "sun": 7, "sunday": 7, "周日": 7, "周天": 7, "星期日": 7, "星期天": 7,
}


def schedules_path(config_dir: Optional[str] = None) -> str:
    base = os.path.abspath(config_dir) if config_dir else CONFIG_DIR
    return os.path.join(base, SCHEDULES_FILENAME)


def ensure_schedules_file(config_dir: Optional[str] = None) -> str:
    path = schedules_path(config_dir)
    if not os.path.exists(path):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            atomic_write_yaml(path, {"schedules": []}, header=SCHEDULES_DEFAULT_TEXT)
        except OSError:
            pass
    return path


def parse_hhmm(value: Any) -> str:
    """把 "4:05" / "04:05" / "04：05" 规范成 "04:05"；非法抛 ValueError。"""
    text = str(value or "").strip().replace("：", ":")
    if ":" not in text:
        raise ValueError(f"时间需要 HH:MM：{value!r}")
    hh, mm = text.split(":", 1)
    try:
        h, m = int(hh), int(mm)
    except (TypeError, ValueError):
        raise ValueError(f"时间需要 HH:MM：{value!r}")
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"时间超出范围：{value!r}")
    return f"{h:02d}:{m:02d}"


def parse_days(value: Any) -> tuple[int, ...]:
    """days → ISO 周几元组（1=周一..7=周日）；空 = 每天 (1..7)。"""
    if value is None or value == "" or value == [] or value == ():
        return (1, 2, 3, 4, 5, 6, 7)
    raw_items: list[Any]
    if isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    elif isinstance(value, int):
        raw_items = [value]
    else:
        raw_items = [p for p in str(value).replace("，", ",").split(",") if p.strip()]
    out: list[int] = []
    for item in raw_items:
        if isinstance(item, bool):
            raise ValueError(f"days 不合法：{item!r}")
        if isinstance(item, int):
            n = int(item)
        else:
            s = str(item).strip().lower()
            if s in _WEEKDAY_NAMES:
                n = _WEEKDAY_NAMES[s]
            else:
                if s.startswith("周") or s.startswith("星期"):
                    s = s[2:] if s.startswith("星期") else s[1:]
                    cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
                    if s in cn:
                        n = cn[s]
                    else:
                        raise ValueError(f"days 不认识：{item!r}")
                else:
                    try:
                        n = int(s)
                    except ValueError:
                        raise ValueError(f"days 不认识：{item!r}")
        if not (1 <= n <= 7):
            raise ValueError(f"days 需要 1..7（1=周一..7=周日）：{item!r}")
        if n not in out:
            out.append(n)
    if not out:
        return (1, 2, 3, 4, 5, 6, 7)
    return tuple(sorted(out))


def validate_action(action: Any) -> str:
    text = str(action or "").strip()
    if text == "run_pipeline":
        return text
    if text.startswith("run_task:"):
        name = text.split(":", 1)[1].strip()
        if not name:
            raise ValueError("run_task: 后面需要任务名")
        return f"run_task:{name}"
    raise ValueError(f"action 只支持 run_pipeline 或 run_task:<任务名>，实际 {action!r}")


@dataclass
class ScheduleEntry:
    name: str
    time: str
    action: str
    enabled: bool = False
    days: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7)
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        out = dict(self.raw or {})
        out.update({
            "name": self.name,
            "enabled": bool(self.enabled),
            "time": self.time,
            "action": self.action,
        })
        if self.days and len(self.days) < 7:
            out["days"] = list(self.days)
        else:
            out.pop("days", None)
        return out

    def summary(self) -> str:
        days = "每天" if self.days == (1, 2, 3, 4, 5, 6, 7) else "周" + ",".join(str(d) for d in self.days)
        act = "一条龙" if self.action == "run_pipeline" else f"任务 {self.action.split(':', 1)[1]}"
        return f"{self.name}  {self.time}  {days}  {act}  {'开启' if self.enabled else '关闭'}"


def schedule_from_dict(item: Any) -> ScheduleEntry:
    if not isinstance(item, dict):
        raise ValueError(f"计划任务条目需要映射，实际 {type(item).__name__}")
    name = str(item.get("name") or "").strip()
    if not name:
        raise ValueError("计划任务 name 不能为空")
    return ScheduleEntry(
        name=name,
        time=parse_hhmm(item.get("time", "")),
        action=validate_action(item.get("action", "")),
        enabled=bool(item.get("enabled", True)),
        days=parse_days(item.get("days")),
        raw=dict(item),
    )


def load_schedules(config_dir: Optional[str] = None, *, strict: bool = False) -> list[ScheduleEntry]:
    """读 configs/schedules.yaml；坏条目记日志跳过（strict=True 时抛 ValueError）。"""
    path = schedules_path(config_dir)
    if not os.path.exists(path):
        ensure_schedules_file(config_dir)
    raw = read_yaml(path, None)
    if raw is None:
        return []
    if isinstance(raw, dict):
        items = raw.get("schedules", [])
    elif isinstance(raw, list):
        items = raw
    else:
        items = []
    out: list[ScheduleEntry] = []
    for it in items if isinstance(items, list) else []:
        try:
            out.append(schedule_from_dict(it))
        except ValueError as e:
            if strict:
                raise
            log.warning("计划任务条目不合法，已跳过：%s", e)
    return out


def save_schedules(entries: list[Any], config_dir: Optional[str] = None) -> None:
    items = [e.to_dict() if isinstance(e, ScheduleEntry) else dict(e) for e in entries]
    for it in items:
        # 写入前再校验一遍，别把坏时间写进文件
        schedule_from_dict(it)
    header = (
        "# 定时任务 / 计划任务（GUI「设置」页可查看/开关，也可以手改）\n"
        "# 每条：name / enabled / time \"HH:MM\" / days（ISO 周几 1=周一..7=周日，省略=每天）/\n"
        "#       action: run_pipeline 或 run_task:<任务名>\n"
    )
    atomic_write_yaml(schedules_path(config_dir), {"schedules": items}, header=header)


def schedule_upsert_item(entry: Any, config_dir: Optional[str] = None) -> None:
    obj = entry if isinstance(entry, ScheduleEntry) else schedule_from_dict(entry)
    items = load_schedules(config_dir)
    for i, old in enumerate(items):
        if old.name == obj.name:
            items[i] = obj
            break
    else:
        items.append(obj)
    save_schedules(items, config_dir)


def schedule_set_enabled(name: str, enabled: bool, config_dir: Optional[str] = None) -> bool:
    items = load_schedules(config_dir)
    for it in items:
        if it.name == str(name):
            it.enabled = bool(enabled)
            save_schedules(items, config_dir)
            return True
    return False


def schedule_delete_item(name: str, config_dir: Optional[str] = None) -> bool:
    items = load_schedules(config_dir)
    keep = [it for it in items if it.name != str(name)]
    if len(keep) == len(items):
        return False
    save_schedules(keep, config_dir)
    return True


def default_executor(entry: ScheduleEntry, *, coordinator: Any = None,
                     config_dir: Optional[str] = None,
                     task_registry: Optional[dict] = None) -> bool:
    """默认执行：action → TaskCoordinator。忙/被拒只记日志返回 False。"""
    coord = coordinator
    if coord is None:
        try:
            from .tasks.coordinator import get_coordinator
            coord = get_coordinator()
        except Exception as e:  # noqa: BLE001
            log.warning("计划任务[%s] 拿不到任务协调器：%s", entry.name, e)
            return False
    try:
        if entry.action.startswith("run_task:"):
            task = entry.action.split(":", 1)[1].strip()
            rid = coord.run(task, source="schedule")
            if rid is None:
                log.warning("计划任务[%s] 无法启动任务 %s：%s", entry.name, task,
                            getattr(coord, "last_error", "") or "被拒绝")
                return False
            log.info("计划任务[%s] 已提交任务 %s（RunId=%s）", entry.name, task, rid)
            return True
        # run_pipeline：按 configs/onedragon.yaml 当前配置的 order/enabled 过滤
        base = os.path.abspath(config_dir) if config_dir else CONFIG_DIR
        data = read_yaml(os.path.join(base, "onedragon.yaml"), None) or {}
        cur = str(data.get("current") or "") if isinstance(data, dict) else ""
        cfgs = data.get("configs") if isinstance(data, dict) else None
        conf = (cfgs or {}).get(cur) if isinstance(cfgs, dict) else None
        order = list(conf.get("order") or []) if isinstance(conf, dict) else []
        enabled = conf.get("enabled") if isinstance(conf, dict) else {}
        if task_registry is None:
            try:
                from .tasks.registry import task_registry as _reg
                task_registry = _reg()
            except Exception:  # noqa: BLE001
                task_registry = {}
        names = []
        for n in order:
            if isinstance(enabled, dict) and n in enabled:
                if not enabled.get(n):
                    continue
            elif isinstance(enabled, (list, tuple)) and enabled and n not in enabled:
                continue
            if task_registry and n not in task_registry:
                continue
            names.append(n)
        if not names:
            log.warning("计划任务[%s] 一条龙没有启用的任务", entry.name)
            return False
        rid = coord.run_pipeline(names, source="schedule")
        if rid is None:
            log.warning("计划任务[%s] 一条龙无法启动：%s", entry.name,
                        getattr(coord, "last_error", "") or "被拒绝")
            return False
        log.info("计划任务[%s] 已提交一条龙：%s（RunId=%s）", entry.name, " → ".join(names), rid)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("计划任务[%s] 执行失败：%s", entry.name, e)
        return False


class ScheduleRunner:
    """后台线程：每隔 ``poll`` 秒检查一次，到点触发；同一计划同一天只触发一次。"""

    def __init__(self, config_dir: Optional[str] = None, *,
                 executor: Optional[Callable[[ScheduleEntry], Any]] = None,
                 coordinator: Any = None,
                 clock: Callable[[], datetime] = datetime.now,
                 poll: float = 15.0,
                 on_event: Optional[Callable[[dict], None]] = None,
                 logger: Any = None):
        self.config_dir = config_dir
        self._executor = executor
        self.coordinator = coordinator
        self._clock = clock
        self.poll = max(1.0, float(poll))
        self.on_event = on_event
        self.log = logger or log
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self._fired: dict[str, str] = {}          # name -> YYYY-MM-DD（防同日重复）
        self._events: list[dict] = []
        self.last_error = ""

    # ── 检查 ────────────────────────────────────────────────────────────
    def check(self, now: Optional[datetime] = None) -> list[ScheduleEntry]:
        """检查当前分钟；到点且今天没触发过 → 触发并返回触发的条目列表。"""
        now = now or self._clock()
        today = now.date().isoformat()
        hhmm = f"{now.hour:02d}:{now.minute:02d}"
        iso_day = now.isoweekday()
        fired: list[ScheduleEntry] = []
        try:
            entries = load_schedules(self.config_dir)
        except Exception as e:  # noqa: BLE001
            self.last_error = f"读取计划任务失败: {e}"
            self.log.warning("计划任务：%s", self.last_error)
            return fired
        for entry in entries:
            if not entry.enabled or entry.time != hhmm or iso_day not in entry.days:
                continue
            with self._lock:
                if self._fired.get(entry.name) == today:
                    continue
                self._fired[entry.name] = today
            payload = {"kind": "fire", "name": entry.name, "action": entry.action,
                       "time": entry.time, "at": now.timestamp() if hasattr(now, "timestamp") else time.time()}
            fired.append(entry)
            self.log.info("计划任务[%s] 到点 %s → %s", entry.name, entry.time, entry.action)
            ok = False
            try:
                if self._executor is not None:
                    ok = bool(self._executor(entry))
                else:
                    ok = bool(default_executor(entry, coordinator=self.coordinator,
                                               config_dir=self.config_dir))
                if not ok:
                    payload["kind"] = "skipped"
                    self.log.warning("计划任务[%s] 本次未提交（执行器返回 False/忙）", entry.name)
            except Exception as e:  # noqa: BLE001
                payload["kind"] = "error"
                self.last_error = f"{entry.name}: {e}"
                self.log.warning("计划任务[%s] 执行异常：%s", entry.name, e)
            payload["ok"] = bool(ok)
            with self._lock:
                self._events.append(payload)
            if self.on_event is not None:
                try:
                    self.on_event(dict(payload))
                except Exception:  # noqa: BLE001
                    pass
        return fired

    # ── 线程 ────────────────────────────────────────────────────────────
    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="schedule-runner")
        self._thread.start()
        return True

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None:
            t.join(timeout=timeout)
        self._thread = None

    @property
    def is_running(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    def _loop(self) -> None:
        # 先等一小会儿，避免与启动流程抢资源
        while not self._stop.wait(self.poll):
            try:
                self.check()
            except Exception as e:  # noqa: BLE001
                self.last_error = f"{type(e).__name__}: {e}"
                self.log.warning("计划任务轮询异常：%s", e)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.is_running,
                "poll": self.poll,
                "fired_today": dict(self._fired),
                "last_error": self.last_error,
                "events": list(self._events[-20:]),
            }


__all__ = [
    "ScheduleEntry", "ScheduleRunner", "SCHEDULES_FILENAME",
    "schedules_path", "ensure_schedules_file", "parse_hhmm", "parse_days",
    "validate_action", "schedule_from_dict", "load_schedules", "save_schedules",
    "schedule_upsert_item", "schedule_set_enabled", "schedule_delete_item",
    "default_executor",
]
