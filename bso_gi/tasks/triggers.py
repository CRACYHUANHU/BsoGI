"""实时触发器内核：数据模型 + 读 configs/triggers*.yaml + 后台轮询执行器。

- 数据模型 :class:`Trigger`：``name / type / interval / condition / action / enabled``；
  条件类型 ``state``（画面状态）/ ``ocr``（OCR 关键词）/ ``template``（模板）/
  ``yolo``（YOLO 类别）/ ``ai``（ai_assist 兜底）/ ``always``（定时总是）/ ``window``；
  动作类型 ``run_task``（运行任务）/ ``key``（按键）/ ``click``（点击 OCR 文字或坐标）/
  ``notify``（写日志 + 通知事件）。
- 兼容旧写法：``label`` / ``when: {state: ...}`` / ``action: {task: ...}`` / ``cooldown`` /
  ``enable`` / ``switch``，以及顶层列表、``triggers`` 列表、``triggers`` 映射、顶层映射文件结构。
- :class:`TriggerEngine`：后台线程按 ``configs/app.yaml`` 的 ``capture.trigger_interval_ms``
  轮询：评估条件 → 命中后按 ``interval``（秒）限频（同时是冷却时间）执行动作；
  ``run_task`` 走 ``coordinator.run(task, source="trigger")``（协调器忙就跳过、不记冷却）；
  ``key/click/notify`` 由引擎自己发送/记录并写日志、发事件；全程在后台线程，不阻塞主流程。
- 提供 ``start() / stop() / is_running / status() / snapshot()``；GUI 只做配置编辑、开关、显示状态。

命令行快速查看（不启动轮询）::

    python -m bso_gi.tasks.triggers
    python -m bso_gi.tasks.triggers --status
"""
from __future__ import annotations

import glob
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Optional

from ..config import CONFIG_DIR, atomic_write_text, atomic_write_yaml, read_yaml

log = logging.getLogger(__name__)


# ── 常量 / 默认值 ───────────────────────────────────────────────────────────
TRIGGERS_DEFAULT_TEXT = (
    "# 实时触发配置（GUI「实时触发」页维护，也可以手改）\n"
    "#\n"
    "# 每条触发器：name / type / interval / condition / action / enabled\n"
    "#   type 条件类型：state 画面状态 | ocr OCR关键词 | template 模板 | yolo YOLO类别 |\n"
    "#                  ai AI兜底(ai_assist) | always 定时总是 | window 游戏窗口存在\n"
    "#   action.type 动作：run_task 运行任务 | key 按键 | click 点击(OCR文字或坐标) | notify 通知\n"
    "# 示例：\n"
    "#   triggers:\n"
    "#     - name: 检测到主界面就领奖励\n"
    "#       type: state\n"
    "#       interval: 30\n"
    "#       condition: {type: state, state: main_hud}\n"
    "#       action: {type: run_task, task: claim_rewards}\n"
    "#       enabled: false\n"
    "#     - name: 看到获得弹窗就通知\n"
    "#       type: ocr\n"
    "#       interval: 60\n"
    "#       condition: {type: ocr, keywords: [恭喜获得, 点击下方空白处关闭], min_conf: 0.4, match: any}\n"
    "#       action: {type: notify, message: 出现奖励弹窗}\n"
    "#       enabled: false\n"
    "# 也兼容旧写法：label / when: {state: ...} / action: {task: ...} / cooldown: 300。\n"
    "triggers: []\n"
)

#: 触发器类型：key → 中文显示名
TRIGGER_TYPE_LABELS: dict[str, str] = {
    "state": "画面状态",
    "ocr": "OCR 关键词",
    "template": "模板",
    "yolo": "YOLO 类别",
    "ai": "AI 兜底",
    "always": "定时 / 总是",
    "window": "游戏窗口存在",
}
#: 动作类型：key → 中文显示名
ACTION_TYPE_LABELS: dict[str, str] = {
    "run_task": "运行任务",
    "key": "按键",
    "click": "点击",
    "notify": "通知",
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


def action_type_label(atype: Any) -> str:
    return ACTION_TYPE_LABELS.get(str(atype or ""), ACTION_TYPE_LABELS["run_task"])


def action_type_key(label: Any) -> str:
    label = str(label or "").strip()
    if label in ACTION_TYPE_LABELS:
        return label
    for key, lbl in ACTION_TYPE_LABELS.items():
        if lbl == label:
            return key
    return "run_task"


def _split_csv(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip()]
    if value is None:
        return []
    return [x for x in re.split(r"[,，\s]+", str(value)) if x]


def _norm_region(value: Any) -> Optional[list[int]]:
    if isinstance(value, (list, tuple)) and len(value) >= 4:
        try:
            return [int(round(float(x))) for x in value[:4]]
        except (TypeError, ValueError):
            return None
    if isinstance(value, str):
        parts = [p for p in re.split(r"[,，\s]+", value) if p]
        if len(parts) >= 4:
            try:
                return [int(round(float(x))) for x in parts[:4]]
            except (TypeError, ValueError):
                return None
    return None


def _float_or(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def trigger_record_from_item(item: Any) -> dict:
    """把一条触发器（兼容旧 when/action/cooldown 写法与新的 condition/action 写法）规整成字段。

    返回包含旧字段（name/type/interval/state/task/enabled）与规范化后的
    ``condition`` / ``action`` 字典。
    """
    item = item if isinstance(item, dict) else {}
    when = item.get("when") if isinstance(item.get("when"), dict) else {}
    cond_in = item.get("condition") if isinstance(item.get("condition"), dict) else {}
    action_in = item.get("action") if isinstance(item.get("action"), dict) else {}
    ttype = str(cond_in.get("type") or item.get("type") or "").strip().lower()
    state = str(item.get("state", when.get("state", cond_in.get("state", ""))) or "")
    task = str(item.get("task", action_in.get("task", "")) or "")
    if not ttype:
        ttype = "state" if state else "always"
    if ttype not in TRIGGER_TYPE_LABELS:
        ttype = "always"
    interval_raw = item.get("interval", item.get("cooldown", 30))
    try:
        interval = int(round(float(interval_raw)))
    except (TypeError, ValueError):
        interval = 30
    cond: dict[str, Any] = {"type": ttype}
    if ttype == "state":
        cond["state"] = state
    elif ttype == "ocr":
        kws = cond_in.get("keywords", item.get("keywords", when.get("keywords", item.get("text", ""))))
        cond["keywords"] = _split_csv(kws)
        reg = _norm_region(cond_in.get("region", item.get("region", when.get("region"))))
        if reg:
            cond["region"] = reg
        cond["min_conf"] = _float_or(cond_in.get("min_conf", item.get("min_conf", 0.4)), 0.4)
        cond["match"] = "all" if str(cond_in.get("match", item.get("match", "any"))).lower() == "all" else "any"
    elif ttype == "template":
        cond["template"] = str(
            cond_in.get("template") or cond_in.get("name") or item.get("template")
            or item.get("template_name") or "").strip()
        cond["threshold"] = _float_or(cond_in.get("threshold", item.get("threshold", 0.85)), 0.85)
        reg = _norm_region(cond_in.get("region", item.get("region", when.get("region"))))
        if reg:
            cond["region"] = reg
    elif ttype == "yolo":
        classes_raw = cond_in.get("classes", cond_in.get("class", item.get(
            "classes", item.get("class", item.get("cls", [])))))
        cond["classes"] = _split_csv(classes_raw)
        cond["model"] = str(cond_in.get("model", item.get("model", "")) or "")
        cond["conf"] = _float_or(cond_in.get("conf", item.get("conf", 0.5)), 0.5)
    elif ttype == "ai":
        cond["prompt"] = str(
            cond_in.get("prompt") or cond_in.get("goal") or item.get("prompt")
            or item.get("goal") or "")
        cond["min_conf"] = _float_or(cond_in.get("min_conf", item.get("min_conf", 0.0)), 0.0)

    atype = str(action_in.get("type") or item.get("action_type") or "").strip().lower()
    if not atype:
        if action_in.get("key") or item.get("key"):
            atype = "key"
        elif (action_in.get("text") is not None or item.get("click_text") is not None
              or ("x" in action_in and "y" in action_in) or ("x" in item and "y" in item)):
            atype = "click"
        elif action_in.get("message") is not None or item.get("message") is not None:
            atype = "notify"
        else:
            atype = "run_task"
    if atype not in ACTION_TYPE_LABELS:
        atype = "run_task"
    act: dict[str, Any] = {"type": atype}
    if atype == "run_task":
        act["task"] = task or str(action_in.get("task", "") or "")
    elif atype == "key":
        act["key"] = str(action_in.get("key", item.get("key", "")) or "").strip()
    elif atype == "click":
        act["text"] = str(action_in.get("text", item.get("click_text", "")) or "").strip()
        ax = action_in.get("x", item.get("x"))
        ay = action_in.get("y", item.get("y"))
        if ax is not None:
            act["x"] = ax
        if ay is not None:
            act["y"] = ay
        reg = _norm_region(action_in.get("region", item.get("region")))
        if reg:
            act["region"] = reg
        act["button"] = str(action_in.get("button", item.get("button", "left")) or "left")
    elif atype == "notify":
        act["message"] = str(action_in.get("message", item.get("message", "")) or "")

    has_interval = "interval" in item
    cd_raw = item.get("cooldown", interval if has_interval else None)
    cooldown: Optional[float] = None
    if cd_raw is not None:
        try:
            cooldown = max(0.0, float(cd_raw))
        except (TypeError, ValueError):
            cooldown = None
    if cooldown is not None and has_interval and abs(cooldown - float(max(1, interval))) < 1e-9:
        # interval 与 cooldown 同值（旧写法 cooldown=interval）不额外写 cooldown
        cooldown = None
    out = {
        "name": _trigger_name_of(item) or "触发器",
        "type": ttype,
        "interval": max(1, interval),
        "state": state,
        "task": task,
        "enabled": bool(item.get("enabled", item.get("enable", item.get("switch", False)))),
        "condition": cond,
        "action": act,
    }
    if cooldown is not None:
        out["cooldown"] = cooldown
    queue = bool(item.get("queue", action_in.get("queue", False)))
    if queue:
        out["queue"] = True
    return out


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
        "# 每条：name / type(state|ocr|template|yolo|ai|always|window) / interval 秒 / "
        "condition 条件 / action 动作 / enabled\n"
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
    type: str = "always"       # state/ocr/template/yolo/ai/always/window
    interval: float = 30.0     # 间隔（秒）；未配置 cooldown 时同时是冷却时间
    cooldown: Optional[float] = None  # 命中后冷却（秒）；None = 用 interval
    queue: bool = False        # run_task 遇到协调器忙时是否排队等空闲
    state: str = ""            # type=state 时要等的画面状态（兼容旧字段）
    task: str = ""             # run_task 动作的任务名（兼容旧字段）
    enabled: bool = False
    label: str = ""
    description: str = ""
    condition: dict = field(default_factory=dict)
    action: dict = field(default_factory=dict)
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
            cooldown=(float(rec["cooldown"]) if rec.get("cooldown") is not None else None),
            queue=bool(rec.get("queue", False)),
            state=rec["state"], task=rec["task"], enabled=bool(rec["enabled"]),
            label=label, description=description,
            condition=dict(rec.get("condition") or {}), action=dict(rec.get("action") or {}),
            source=str(source or ""), format=str(fmt or ""), key=key,
            enabled_key=str(enabled_key or "enabled"),
        )

    def to_item(self) -> dict:
        """规范字段（写回 triggers.yaml 用）；简单的旧式 state/window/always + run_task 不额外带 condition/action。"""
        interval: Any = int(self.interval) if float(self.interval).is_integer() else float(self.interval)
        out: dict[str, Any] = {
            "name": self.name, "type": self.type, "interval": interval,
            "state": self.state, "task": self.task, "enabled": bool(self.enabled),
        }
        if self.cooldown is not None:
            out["cooldown"] = self.cooldown
        if self.queue:
            out["queue"] = True
        cond = dict(self.condition or {})
        ctype = str(cond.get("type") or self.type or "always")
        rich_cond = ctype in ("ocr", "template", "yolo", "ai") or len(cond) > (2 if ctype == "state" else 1)
        act = dict(self.action or {})
        atype = str(act.get("type") or "run_task")
        rich_act = atype != "run_task" or (act.get("task") not in (None, "", self.task))
        if rich_cond:
            out["condition"] = cond
        if rich_act:
            out["action"] = act
        return out

    def summary(self) -> str:
        parts = [f"类型 {trigger_type_label(self.type)}",
                 f"间隔 {int(self.interval)}s"]
        if self.cooldown is not None:
            parts.append(f"冷却 {int(self.cooldown)}s")
        if self.queue:
            parts.append("忙时排队")
        cond = self.condition or {}
        if self.type == "state":
            parts.append(f"状态 {self.state or '-'}")
        elif self.type == "ocr":
            parts.append("OCR " + ("/".join(cond.get("keywords") or []) or "-"))
        elif self.type == "template":
            parts.append(f"模板 {cond.get('template') or '-'}")
        elif self.type == "yolo":
            parts.append("YOLO " + ("/".join(cond.get("classes") or []) or "-"))
        elif self.type == "ai":
            parts.append(f"AI {cond.get('prompt') or '-'}")
        act = self.action or {}
        atype = str(act.get("type") or "run_task")
        if atype == "run_task":
            task = str(act.get("task") or self.task or "")
            if task:
                parts.append(f"任务 {task}")
        elif atype == "key":
            parts.append(f"按键 {act.get('key') or '-'}")
        elif atype == "click":
            parts.append("点击 " + str(act.get("text") or f"({act.get('x')},{act.get('y')})"))
        elif atype == "notify":
            parts.append(f"通知 {act.get('message') or ''}".strip())
        return " · ".join(parts)


def trigger_from_entry(entry: dict) -> Trigger:
    """load_trigger_entries() 的一条 → Trigger 模型（enabled 以文件里实际值为准）。"""
    rec = entry.get("record") or trigger_record_from_item({})
    return Trigger(
        name=str(entry.get("name") or rec.get("name") or "触发器"),
        type=str(rec.get("type") or "always"),
        interval=float(rec.get("interval") or 30),
        cooldown=(float(rec["cooldown"]) if rec.get("cooldown") is not None else None),
        queue=bool(rec.get("queue", False)),
        state=str(rec.get("state") or ""),
        task=str(rec.get("task") or ""),
        enabled=bool(entry.get("enabled")),
        label=str(entry.get("label") or entry.get("name") or ""),
        description=str(entry.get("description") or ""),
        condition=dict(rec.get("condition") or {}),
        action=dict(rec.get("action") or {}),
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

    条件：state / ocr / template / yolo / ai / always / window（any / all 可组合）；
    动作：run_task（coordinator.run）/ key（按键）/ click（OCR 文字或坐标）/ notify（日志+事件）。
    命中后按 interval 秒限频（同时是冷却时间）；run_task 协调器忙就跳过、不记冷却。

    Args:
        coordinator: 协调器（要 ``run(task, source="trigger")``）；不传就懒加载
            :func:`bso_gi.tasks.coordinator.get_coordinator`。
        config_dir: 配置目录（默认项目 ``configs/``）。
        capture_factory: ``(hwnd, backend) -> 抓图对象（要有 grab()）``，默认 ScreenCapture。
        hwnd_resolver: ``() -> Optional[int]``，默认 app.yaml 的 ``window.hwnd``（有效时）
            否则自动找游戏窗口。
        state_detector: ``frame -> 状态名``，默认 ``screen_state.detect_state(use_ocr=False)``。
        ocr_reader: ``(frame, region, min_conf) -> 结果列表``，默认 bso_gi.vision.ocr.Ocr。
        template_matcher: ``(frame, name, threshold, region) -> bool``，默认模板匹配。
        yolo_detector: ``(frame, model, conf) -> Detection 列表``，默认 vision.yolo.detect。
        ai_assist: ``(frame, step, goal) -> Optional[dict]``，默认 bso_gi.vision.ai_assist 兜底。
        input_factory: ``(hwnd) -> 输入后端``（要有 key_press/click），默认按 app.yaml input 配置创建。
        notifier: ``(message, trigger) -> None``，notify 动作的额外回调（可选）。
        app_cfg_loader: ``(config_dir) -> dict``，默认读 app.yaml。
        triggers_loader: ``(config_dir) -> list[Trigger]``，默认 :func:`load_triggers`。
        clock: ``() -> float``，默认 ``time.monotonic``（冷却用；测试可注入假时钟）。
        on_event: ``callable(dict)``，事件：start / stop / fire / busy / error / miss / notify。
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
        ocr_reader: Optional[Callable[[Any, Any, float], Any]] = None,
        template_matcher: Optional[Callable[[Any, str, Any, Any], bool]] = None,
        yolo_detector: Optional[Callable[[Any, str, float], Any]] = None,
        ai_assist: Optional[Callable[..., Optional[dict]]] = None,
        input_factory: Optional[Callable[[int], Any]] = None,
        notifier: Optional[Callable[[str, Any], None]] = None,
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
        self._ocr_reader = ocr_reader
        self._template_matcher = template_matcher
        self._yolo_detector = yolo_detector
        self._ai_assist_fn = ai_assist
        self._input_factory = input_factory
        self._notifier = notifier
        self._app_cfg_loader = app_cfg_loader or _read_app_cfg_for_engine
        self._triggers_loader = triggers_loader or load_triggers
        self._clock = clock or time.monotonic
        self._on_event = on_event
        self._min_tick = max(0.001, float(min_tick))

        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event: Optional[threading.Event] = None
        self._last_fire: dict[Any, float] = {}
        self._last_attempt: dict[Any, float] = {}
        self._cooldown_until: dict[Any, float] = {}
        self._next_attempt: dict[Any, float] = {}
        self._fail_counts: dict[Any, int] = {}
        self._last_outcomes: dict[Any, str] = {}
        self._per_trigger: dict[Any, dict] = {}
        self._key_names: dict[Any, str] = {}
        self._queue: list[dict] = []
        self._queued_keys: set = set()
        self._fired = 0
        self._skipped_busy = 0
        self._last_error = ""
        self._last_fired: Optional[dict] = None
        self._last_trigger_count = 0
        self._last_interval_ms = 0
        self._ocr_engine: Any = None
        self._ai_obj: Any = None
        self._inputs: dict[int, Any] = {}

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

    def _grab_frame(self, hwnd: int, app_cfg: dict, holder: dict):
        backend = _capture_backend_from_app_cfg(app_cfg)
        cap = holder.get("cap")
        if cap is None or holder.get("key") != (int(hwnd), backend):
            _close_capture(cap)
            cap = self._capture_factory(int(hwnd), backend)
            holder["cap"] = cap
            holder["key"] = (int(hwnd), backend)
        return cap.grab()

    def _reset_capture(self, holder: dict) -> None:
        _close_capture(holder.get("cap"))
        holder["cap"] = None
        holder["key"] = None

    def _read_ocr(self, frame: Any, region: Any, min_conf: float):
        if self._ocr_reader is not None:
            return list(self._ocr_reader(frame, region, min_conf) or [])
        if self._ocr_engine is None:
            from ..vision.ocr import Ocr

            self._ocr_engine = Ocr(prefer="auto")
        reg = tuple(int(v) for v in region) if region else None
        return list(self._ocr_engine.read(frame, reg, min_conf=float(min_conf)) or [])

    def _match_template(self, frame: Any, name: str, threshold: Any, region: Any) -> bool:
        if self._template_matcher is not None:
            return bool(self._template_matcher(frame, name, threshold, region))
        from ..config import TEMPLATE_DIR
        from ..vision.match import TemplateSpec, find_one
        from ..vision.screen_state import load_anchors

        path = os.path.join(TEMPLATE_DIR, f"{name}.png")
        if not os.path.exists(path):
            return False
        meta = (load_anchors() or {}).get(name) or {}
        try:
            scales = tuple(float(x) for x in (meta.get("scales") or (0.9, 1.0, 1.1)))
        except (TypeError, ValueError):
            scales = (0.9, 1.0, 1.1)
        thr = float(threshold) if threshold is not None else float(meta.get("threshold", 0.85))
        reg = tuple(int(v) for v in region) if region else None
        spec = TemplateSpec(name=name, path=path, scales=scales or (1.0,), threshold=thr, region=reg)
        return find_one(frame, spec) is not None

    def _run_yolo(self, frame: Any, model: str, conf: float):
        if self._yolo_detector is not None:
            return list(self._yolo_detector(frame, model, conf) or [])
        from ..vision import yolo

        return list(yolo.detect(frame, model=model or None, conf=conf) or [])

    def _ask_ai(self, frame: Any, step: str, goal: str, app_cfg: dict):
        if self._ai_assist_fn is not None:
            return self._ai_assist_fn(frame, step=step, goal=goal)
        if self._ai_obj is None:
            from ..vision.ai_assist import AiVisionAssist, load_ai_config

            self._ai_obj = AiVisionAssist(load_ai_config({"ai": (app_cfg or {}).get("ai") or {}}))
        if not getattr(self._ai_obj, "available", False):
            return None
        return self._ai_obj.assist(frame, step=step, goal=goal)

    def _get_input(self, hwnd: int, app_cfg: dict):
        if self._input_factory is not None:
            return self._input_factory(hwnd)
        key = int(hwnd)
        if key not in self._inputs:
            from ..input import create_backend

            inp_cfg = (app_cfg or {}).get("input") if isinstance(app_cfg, dict) else {}
            inp_cfg = inp_cfg if isinstance(inp_cfg, dict) else {}
            backend = str(inp_cfg.get("backend") or "sendinput")
            key_mode = str(inp_cfg.get("key_mode") or "vk")
            self._inputs[key] = create_backend(backend, key, key_mode=key_mode)
        return self._inputs[key]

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
        now = float(self._clock())
        with self._lock:
            th = self._thread
            cooldowns: dict[str, float] = {}
            for key, when in self._last_fire.items():
                name = key[1] if isinstance(key, tuple) and len(key) > 1 else str(key)
                cooldowns[str(name)] = round(float(when), 3)
            stats = self._stats_locked(now)
            return {
                "running": bool(th is not None and th.is_alive()),
                "fired": self._fired,
                "skipped_busy": self._skipped_busy,
                "last_error": self._last_error,
                "last_fired": dict(self._last_fired) if self._last_fired else None,
                "last_fire_at": cooldowns,
                "trigger_stats": stats,
                "queued": len(self._queue),
                "queued_tasks": [str(item.get("task") or "") for item in self._queue],
                "trigger_count": self._last_trigger_count,
                "interval_ms": self._last_interval_ms,
            }

    def _stats_locked(self, now: float) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for key, st in self._per_trigger.items():
            name = str(st.get("name") or self._key_names.get(key) or (key[1] if isinstance(key, tuple) else key))
            cd_until = self._cooldown_until.get(key)
            cd_left = 0.0 if cd_until is None else round(max(0.0, float(cd_until) - now), 2)
            out[name] = {
                "hits": int(st.get("hits", 0)),
                "misses": int(st.get("misses", 0)),
                "fail_count": int(self._fail_counts.get(key, 0)),
                "last_fire_at": float(st.get("last_fire_at", 0.0) or 0.0),
                "last_miss_at": float(st.get("last_miss_at", 0.0) or 0.0),
                "cooldown_remaining": cd_left,
                "queued": key in self._queued_keys,
                "last_result": str(st.get("last_result") or ""),
            }
        return out

    def trigger_stats(self, name: Optional[str] = None) -> dict[str, Any]:
        """某个触发器（或全部）的运行统计：命中次数 / 冷却剩余 / 上次触发时间。"""
        snap = self.snapshot()
        stats = snap.get("trigger_stats") or {}
        if name is None:
            return stats
        return dict(stats.get(str(name)) or {})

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
        holder: dict[str, Any] = {"cap": None, "key": None}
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
                self._drain_queue(now)
                for trig in triggers:
                    if stop_event.is_set():
                        break
                    name = str(getattr(trig, "name", "") or "触发器")
                    act = dict(getattr(trig, "action", {}) or {})
                    atype = str(act.get("type") or "").strip().lower()
                    if not atype:
                        act = {"type": "run_task", "task": str(getattr(trig, "task", "") or "")}
                        atype = "run_task"
                    if atype == "run_task":
                        if not str(act.get("task") or getattr(trig, "task", "") or "").strip():
                            continue
                    elif atype == "key":
                        if not str(act.get("key") or "").strip():
                            continue
                    elif atype == "click":
                        if not str(act.get("text") or "").strip() and (act.get("x") is None or act.get("y") is None):
                            continue
                    interval = max(0.0, float(getattr(trig, "interval", 30.0) or 0.0))
                    key = self._trigger_key(trig)
                    with self._lock:
                        last = self._last_fire.get(key)
                        last_try = self._last_attempt.get(key)
                        cd_until = self._cooldown_until.get(key)
                        next_try = self._next_attempt.get(key)
                        queued = key in self._queued_keys
                        self._key_names[key] = name
                    if queued:
                        continue
                    cd = self._effective_cooldown(trig)
                    if cd_until is not None and now < cd_until:
                        continue
                    if cd_until is None and last is not None and (now - last) < cd:
                        continue
                    if next_try is not None and now < next_try:
                        continue
                    if next_try is None and last_try is not None and (now - last_try) < interval:
                        continue
                    cond = dict(getattr(trig, "condition", {}) or {})
                    if not cond.get("type"):
                        cond = {"type": str(getattr(trig, "type", "always") or "always"),
                                "state": str(getattr(trig, "state", "") or "")}
                    try:
                        ok = self._eval_condition(trig, cond, app_cfg, holder)
                    except Exception as e:  # noqa: BLE001
                        self._set_error(f"触发器[{name}] 条件判断失败: {e}")
                        ok = False
                    if ok:
                        fired_ok = bool(self._fire_action(trig, act, now, app_cfg, holder))
                        outcome = self._last_outcomes.get(key, "ok" if fired_ok else "miss")
                        if not fired_ok and outcome != "busy":
                            outcome = "miss"
                        if outcome == "miss":
                            with self._lock:
                                n = int(self._fail_counts.get(key, 0)) + 1
                                self._fail_counts[key] = n
                                delay = interval * (2 ** min(n, 6))
                                self._next_attempt[key] = now + delay
                                self._last_attempt[key] = now
                                st = self._per_trigger.setdefault(key, {})
                                st.update({
                                    "name": name,
                                    "misses": int(st.get("misses", 0)) + 1,
                                    "last_result": "miss",
                                    "last_miss_at": time.time(),
                                })
                            log.info("触发器[%s] 连续失败 %d 次 → 退避 %.1fs 后再试（interval %ss × %d）",
                                     name, n, delay, interval, 2 ** min(n, 6))
                stop_event.wait(tick)
        finally:
            self._reset_capture(holder)

    def _eval_condition(self, trig: Any, cond: dict, app_cfg: dict, holder: dict,
                        depth: int = 0) -> bool:
        ctype = str(cond.get("type") or "always").strip().lower()
        if ctype == "always":
            return True
        if ctype == "window":
            try:
                return self._hwnd_resolver() is not None
            except Exception:  # noqa: BLE001
                return False
        if ctype in ("any", "all"):
            subs = [c for c in (cond.get("of") or []) if isinstance(c, dict)]
            if not subs or depth > 4:
                return False
            results = [self._eval_condition(trig, c, app_cfg, holder, depth + 1) for c in subs]
            return all(results) if ctype == "all" else any(results)
        try:
            hwnd = self._hwnd_resolver()
        except Exception:  # noqa: BLE001
            hwnd = None
        if hwnd is None:
            return False
        try:
            frame = self._grab_frame(hwnd, app_cfg, holder)
        except Exception as e:  # noqa: BLE001
            self._set_error(f"触发器[{getattr(trig, 'name', '')}] 抓图失败: {e}")
            self._reset_capture(holder)
            return False
        if ctype == "state":
            want = str(cond.get("state") or getattr(trig, "state", "") or "").strip()
            if not want:
                return False
            try:
                return self._state_detector(frame) == want
            except Exception as e:  # noqa: BLE001
                self._set_error(f"触发器[{getattr(trig, 'name', '')}] 状态识别失败: {e}")
                return False
        if ctype == "ocr":
            kws = [str(k).strip() for k in (cond.get("keywords") or []) if str(k).strip()]
            if not kws:
                return False
            try:
                items = list(self._read_ocr(frame, cond.get("region"),
                                            float(cond.get("min_conf", 0.4) or 0.4)) or [])
            except Exception as e:  # noqa: BLE001
                self._set_error(f"触发器[{getattr(trig, 'name', '')}] OCR 失败: {e}")
                return False
            texts = [str(getattr(it, "text", "") or "") for it in items]
            hits = [any(kw in t for t in texts) for kw in kws]
            return all(hits) if str(cond.get("match", "any")).lower() == "all" else any(hits)
        if ctype == "template":
            name = str(cond.get("template") or "").strip()
            if not name:
                return False
            try:
                return bool(self._match_template(frame, name, cond.get("threshold"), cond.get("region")))
            except Exception as e:  # noqa: BLE001
                self._set_error(f"触发器[{getattr(trig, 'name', '')}] 模板匹配失败: {e}")
                return False
        if ctype == "yolo":
            classes = [str(c).strip() for c in (cond.get("classes") or []) if str(c).strip()]
            try:
                dets = list(self._run_yolo(frame, str(cond.get("model") or ""),
                                           float(cond.get("conf", 0.5) or 0.5)) or [])
            except Exception as e:  # noqa: BLE001
                self._set_error(f"触发器[{getattr(trig, 'name', '')}] YOLO 识别失败: {e}")
                return False
            if not classes:
                return bool(dets)
            names: set[str] = set()
            for d in dets:
                if isinstance(d, dict):
                    for k in ("cls", "label", "class", "name"):
                        if d.get(k) not in (None, ""):
                            names.add(str(d[k]))
                else:
                    for k in ("cls", "label"):
                        val = getattr(d, k, "")
                        if val not in (None, ""):
                            names.add(str(val))
            return any(n in names for n in classes)
        if ctype == "ai":
            goal = str(cond.get("prompt") or getattr(trig, "description", "")
                       or getattr(trig, "name", "") or "")
            try:
                res = self._ask_ai(frame, str(getattr(trig, "name", "") or ""), goal, app_cfg)
            except Exception as e:  # noqa: BLE001
                self._set_error(f"触发器[{getattr(trig, 'name', '')}] AI 兜底失败: {e}")
                return False
            if not isinstance(res, dict):
                return False
            action = str(res.get("action") or "").strip().lower()
            if action not in ("click", "key"):
                return False
            try:
                conf = float(res.get("confidence", 1.0))
            except (TypeError, ValueError):
                conf = 1.0
            return conf >= float(cond.get("min_conf", 0.0) or 0.0)
        return False

    def _effective_cooldown(self, trig: Any) -> float:
        cd = getattr(trig, "cooldown", None)
        if cd is not None:
            try:
                return max(0.0, float(cd))
            except (TypeError, ValueError):
                pass
        return max(0.0, float(getattr(trig, "interval", 30.0) or 0.0))

    def _mark_fired(self, trig: Any, now: float, payload: dict) -> None:
        key = self._trigger_key(trig)
        name = str(getattr(trig, "name", "") or "触发器")
        cd_until = float(now) + self._effective_cooldown(trig)
        wall = time.time()
        with self._lock:
            self._last_fire[key] = now
            self._cooldown_until[key] = cd_until
            self._next_attempt.pop(key, None)
            self._last_attempt.pop(key, None)
            self._fail_counts[key] = 0
            self._last_outcomes[key] = "ok"
            self._key_names[key] = name
            st = self._per_trigger.setdefault(key, {})
            st.update({
                "name": name,
                "hits": int(st.get("hits", 0)) + 1,
                "last_fire_at": wall,
                "last_result": "ok",
                "cooldown_until": cd_until,
            })
            self._fired += 1
            self._last_fired = dict(payload, at=wall)
            self._last_error = ""
        self._emit(dict(payload, kind="fire"))

    # ── 协调器忙：跳过 / 排队 ──────────────────────────────────────────
    @staticmethod
    def _coordinator_busy(coord: Any) -> bool:
        """协调器是否有活动任务（一条龙 / 独立任务在跑）。"""
        if coord is None:
            return False
        st = getattr(coord, "state", None)
        if callable(st):
            try:
                st = st()
            except Exception:  # noqa: BLE001
                st = None
        if isinstance(st, str) and st.strip():
            return st.strip().lower() in ("running", "paused", "stopping", "busy", "starting", "queued")
        snap = getattr(coord, "snapshot", None)
        if callable(snap):
            try:
                s = snap()
                if isinstance(s, dict):
                    cur = str(s.get("current_task") or "")
                    st2 = str(s.get("state") or "").strip().lower()
                    return bool(cur) or st2 in ("running", "paused", "stopping", "busy")
            except Exception:  # noqa: BLE001
                pass
        return False

    def _active_label(self, coord: Any) -> str:
        cur = getattr(coord, "current_task", None)
        if callable(cur):
            try:
                cur = cur()
            except Exception:  # noqa: BLE001
                cur = ""
        if not cur:
            snap = getattr(coord, "snapshot", None)
            if callable(snap):
                try:
                    cur = (snap() or {}).get("current_task", "")
                except Exception:  # noqa: BLE001
                    cur = ""
        return str(cur or "一条龙/任务")

    def _enqueue_task(self, trig: Any, key: Any, name: str, task: str, reason: str) -> None:
        wall = time.time()
        with self._lock:
            if key in self._queued_keys:
                return
            self._queued_keys.add(key)
            self._queue.append({"key": key, "name": name, "task": task, "trig": trig,
                                "queued_at": wall, "reason": reason})
            st = self._per_trigger.setdefault(key, {})
            st.update({"name": name, "last_result": "queued"})
        log.info("触发器[%s] 协调器有活动任务（%s）→ 任务 %s 已排队（queue=true，空闲后再跑）",
                 name, reason, task)
        self._emit({"kind": "busy", "name": name, "task": task, "message": reason, "queued": True})

    def _drain_queue(self, now: float) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    return
                item = dict(self._queue[0])
            key = item["key"]
            name = str(item.get("name") or "触发器")
            task = str(item.get("task") or "")
            trig = item.get("trig")
            coord = self._get_coordinator()
            if coord is None:
                return
            if self._coordinator_busy(coord):
                return
            try:
                rid = coord.run(task, source="trigger")
            except Exception as e:  # noqa: BLE001
                with self._lock:
                    self._queue = [q for q in self._queue if q.get("key") != key]
                    self._queued_keys.discard(key)
                self._set_error(f"执行排队任务失败: {e}")
                self._emit({"kind": "error", "name": name, "task": task,
                            "message": f"执行排队任务失败: {e}"})
                continue
            if rid is None:
                return
            with self._lock:
                self._queue = [q for q in self._queue if q.get("key") != key]
                self._queued_keys.discard(key)
            log.info("触发器[%s] 协调器空闲 → 执行排队任务 %s (run_id=%s)", name, task, rid)
            self._mark_fired(trig if trig is not None else SimpleNamespace(
                name=name, source=key[0] if isinstance(key, tuple) else "", interval=30.0,
                cooldown=None), now,
                {"name": name, "action": "run_task", "task": task,
                 "run_id": str(rid), "queued": True})
            return

    def _fire_action(self, trig: Any, act: dict, now: float, app_cfg: dict, holder: dict) -> bool:
        name = str(getattr(trig, "name", "") or "触发器")
        with self._lock:
            self._last_outcomes[self._trigger_key(trig)] = "miss"
        atype = str(act.get("type") or "run_task").strip().lower()
        if atype == "run_task":
            task = str(act.get("task") or getattr(trig, "task", "") or "").strip()
            return self._fire_run_task(trig, task, now)
        if atype == "notify":
            msg = str(act.get("message") or "")
            log.info("触发器[%s] 通知: %s", name, msg)
            if self._notifier is not None:
                try:
                    self._notifier(msg, trig)
                except Exception:  # noqa: BLE001
                    log.debug("触发器通知回调异常", exc_info=True)
            self._mark_fired(trig, now, {"name": name, "action": "notify", "message": msg})
            return True
        if atype == "key":
            return self._fire_key(trig, act, now, app_cfg)
        if atype == "click":
            return self._fire_click(trig, act, now, app_cfg, holder)
        msg = f"未知动作类型: {atype}"
        self._set_error(f"触发器[{name}] {msg}")
        self._emit({"kind": "error", "name": name, "message": msg})
        return False

    def _fire_run_task(self, trig: Any, task: str, now: float) -> bool:
        """命中：走 coordinator.run(task, source="trigger")；忙（None）就跳过、不记冷却。"""
        name = str(getattr(trig, "name", "") or "触发器")
        key = self._trigger_key(trig)
        queue = bool(getattr(trig, "queue", False)) or bool(
            (getattr(trig, "action", {}) or {}).get("queue", False))
        if not task:
            self._emit({"kind": "error", "name": name, "message": "缺少要运行的任务名"})
            return False
        coord = self._get_coordinator()
        if coord is None:
            self._set_error("协调器不可用")
            self._emit({"kind": "error", "name": name, "task": task,
                        "message": "协调器不可用"})
            return False
        if self._coordinator_busy(coord):
            reason = f"有活动任务：{self._active_label(coord)}"
            with self._lock:
                self._skipped_busy += 1
                self._last_error = f"协调器忙（{reason}），跳过触发器 {name} 的任务 {task}（不并发）"
                self._last_outcomes[key] = "busy"
            if queue:
                self._enqueue_task(trig, key, name, task, reason)
                log.info("触发器[%s] 协调器忙（%s）→ 已排队任务 %s（queue=true）", name, reason, task)
            else:
                log.info("触发器[%s] 协调器忙（%s）→ 跳过任务 %s（不并发；queue=true 可排队）",
                         name, reason, task)
                self._emit({"kind": "busy", "name": name, "task": task,
                            "message": reason, "queued": False})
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
                self._last_outcomes[key] = "busy"
            if queue:
                self._enqueue_task(trig, key, name, task, reason)
            else:
                self._emit({"kind": "busy", "name": name, "task": task,
                            "message": reason, "queued": False})
            return False
        log.info("触发器[%s] 命中 → 运行任务 %s (run_id=%s)", name, task, rid)
        self._mark_fired(trig, now, {"name": name, "action": "run_task",
                                     "task": task, "run_id": str(rid)})
        return True

    def _fire_key(self, trig: Any, act: dict, now: float, app_cfg: dict) -> bool:
        name = str(getattr(trig, "name", "") or "触发器")
        key_name = str(act.get("key") or "").strip()
        if not key_name:
            self._emit({"kind": "error", "name": name, "message": "按键动作缺少 key"})
            return False
        try:
            hwnd = self._hwnd_resolver()
        except Exception:  # noqa: BLE001
            hwnd = None
        if hwnd is None:
            msg = "没有目标窗口，无法按键"
            self._set_error(f"触发器[{name}] {msg}")
            self._emit({"kind": "error", "name": name, "message": msg})
            return False
        try:
            inp = self._get_input(hwnd, app_cfg)
            from ..actions import Actions

            acts = Actions()
            vk = None
            try:
                vk = int(key_name, 0)
            except ValueError:
                vk = None
            if vk is not None and key_name not in getattr(acts, "specs", {}):
                hold = float((getattr(acts, "defaults", {}) or {}).get("hold", 0.03) or 0.03)
                inp.key_press(int(vk), hold=hold)
            else:
                acts.press(inp, key_name)
        except Exception as e:  # noqa: BLE001
            self._set_error(f"触发器[{name}] 按键失败: {e}")
            self._emit({"kind": "error", "name": name, "message": f"按键失败: {e}"})
            return False
        log.info("触发器[%s] 按键 %s", name, key_name)
        self._mark_fired(trig, now, {"name": name, "action": "key", "key": key_name})
        return True

    @staticmethod
    def _item_center(item: Any) -> tuple[Optional[int], Optional[int]]:
        center = getattr(item, "center", None)
        try:
            if callable(center):
                c = center()
            elif center is not None:
                c = center
            else:
                box = getattr(item, "box", None)
                if box is None and hasattr(item, "x"):
                    box = (item.x, item.y, getattr(item, "w", 0), getattr(item, "h", 0))
                if box is None or len(box) < 4:
                    return None, None
                c = (int(box[0]) + int(box[2]) // 2, int(box[1]) + int(box[3]) // 2)
            return int(c[0]), int(c[1])
        except Exception:  # noqa: BLE001
            return None, None

    def _fire_click(self, trig: Any, act: dict, now: float, app_cfg: dict, holder: dict) -> bool:
        name = str(getattr(trig, "name", "") or "触发器")
        text = str(act.get("text") or "").strip()
        btn = str(act.get("button") or "left") or "left"
        try:
            hwnd = self._hwnd_resolver()
        except Exception:  # noqa: BLE001
            hwnd = None
        if hwnd is None:
            msg = "没有目标窗口，无法点击"
            self._set_error(f"触发器[{name}] {msg}")
            self._emit({"kind": "error", "name": name, "message": msg})
            return False
        cx = cy = None
        how = ""
        if text:
            try:
                frame = self._grab_frame(hwnd, app_cfg, holder)
            except Exception as e:  # noqa: BLE001
                self._set_error(f"触发器[{name}] 抓图失败: {e}")
                self._reset_capture(holder)
                self._emit({"kind": "error", "name": name, "message": f"抓图失败: {e}"})
                return False
            try:
                items = list(self._read_ocr(frame, act.get("region"), 0.35) or [])
            except Exception as e:  # noqa: BLE001
                self._set_error(f"触发器[{name}] OCR 失败: {e}")
                self._emit({"kind": "error", "name": name, "message": f"OCR 失败: {e}"})
                return False
            hit = next((it for it in items if text in str(getattr(it, "text", "") or "")), None)
            if hit is None:
                key = self._trigger_key(trig)
                with self._lock:
                    self._last_attempt[key] = now
                msg = f"点击目标文字「{text}」未在画面中找到"
                log.info("触发器[%s] %s", name, msg)
                self._emit({"kind": "miss", "name": name, "action": "click",
                            "text": text, "message": msg})
                return False
            cx, cy = self._item_center(hit)
            how = f"文字「{text}」"
        else:
            x, y = act.get("x"), act.get("y")
            if x is None or y is None:
                msg = "点击动作缺少文字或坐标"
                self._set_error(f"触发器[{name}] {msg}")
                self._emit({"kind": "error", "name": name, "message": msg})
                return False
            try:
                cx, cy = int(round(float(x))), int(round(float(y)))
            except (TypeError, ValueError):
                cx = cy = None
            how = "坐标"
        if cx is None or cy is None:
            msg = "点击坐标无效"
            self._set_error(f"触发器[{name}] {msg}")
            self._emit({"kind": "error", "name": name, "message": msg})
            return False
        try:
            inp = self._get_input(hwnd, app_cfg)
            inp.click(int(cx), int(cy), btn)
        except Exception as e:  # noqa: BLE001
            self._set_error(f"触发器[{name}] 点击失败: {e}")
            self._emit({"kind": "error", "name": name, "message": f"点击失败: {e}"})
            return False
        log.info("触发器[%s] 点击%s (%d,%d)", name, how, int(cx), int(cy))
        self._mark_fired(trig, now, {"name": name, "action": "click",
                                     "x": int(cx), "y": int(cy), "text": text})
        return True

    def _fire(self, trig: Any, now: float) -> bool:
        """兼容旧调用：run_task 动作走 coordinator。"""
        act = dict(getattr(trig, "action", {}) or {})
        task = str(act.get("task") or getattr(trig, "task", "") or "").strip()
        return self._fire_run_task(trig, task, now)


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
        _act = rec.get("action") or {}
        _act_s = (f"{action_type_label(_act.get('type'))}:{_act.get('task') or _act.get('key') or _act.get('text') or _act.get('message') or ''}"
                  if isinstance(_act, dict) else str(_act))
        print(f"  [{flag}] {e.get('name')}  类型={trigger_type_label(rec.get('type'))}  "
              f"间隔={rec.get('interval')}s  条件={rec.get('state') or rec.get('type') or '-'}  "
              f"动作={_act_s}  ({os.path.basename(str(e.get('file') or ''))})")
    if args.status:
        eng = TriggerEngine(config_dir=args.config_dir)
        print("engine:", eng.snapshot())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
