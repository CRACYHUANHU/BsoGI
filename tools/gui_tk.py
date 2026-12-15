"""启动首页：全白色界面（浅色导航、白色内容区、白色卡片）。

页面：启动 / 实时触发 / 独立任务 / 一条龙 / 辅助操控 / 运行日志 / 环境检测 / 设置。
其中「一条龙」和「实时触发」的配置读写都在本文件里（纯函数 + Tk 界面）：

- ``configs/onedragon.yaml``：多套「一条龙」配置，每套保存 ``order``（任务顺序）
  与 ``enabled``（每个任务是否启用），当前使用哪套记在 ``current``；
- ``configs/tasks/<name>.yaml``：任务参数（一条龙配置卡片和独立任务「配置」按钮
  都会写回这里）；
- ``configs/triggers*.yaml``：实时触发器清单（GUI 里可勾选启用，写回 ``enabled``）。
"""
from __future__ import annotations
import os, queue, re, subprocess, sys, threading, time, tkinter as tk
from dataclasses import dataclass
from tkinter import messagebox, simpledialog, ttk
from typing import Any, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TOOLS = os.path.join(ROOT, "tools")
try:
    from gui_widgets import RoundButton
except Exception:
    RoundButton = None

BG = '#ffffff'; NAV = '#f6f7fa'; CARD = '#ffffff'; CARD2 = '#f2f4f8'
TEXT = '#181a20'; DIM = '#7a8190'; BLUE = '#4f8cff'; GREEN = '#43c58a'; BORDER = '#e3e7ef'
FONT = 'Microsoft YaHei UI'

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


# ══════════════════════════════════════════════════════════════════════════
# 配置读写（纯函数，测试可以直接调，不依赖 Tk）
# ══════════════════════════════════════════════════════════════════════════
CONFIG_DIR = os.path.join(ROOT, "configs")
DEFAULT_DRAGON_CONFIG = "默认配置"
#: 新建 onedragon.yaml 时的默认任务顺序（registry 里有就按这个排，其余追加在后面）
DEFAULT_PIPELINE_ORDER = ("open_game", "self_check", "claim_rewards", "daily_commission",
                          "home_base", "order_board", "combat", "menu_roundtrip")
#: 内部 / 示例任务，不进默认一条龙（用户仍可在「+ 添加任务」里手动加）
INTERNAL_TASKS = ("bridge", "example")

_REGISTRY_CACHE: Optional[dict[str, Any]] = None


def task_registry() -> dict[str, Any]:
    """``{任务名: Task 类}``（缓存，避免每次建控件都扫 plugins 目录）。"""
    global _REGISTRY_CACHE
    if _REGISTRY_CACHE is None:
        from bso_gi.tasks.registry import all_tasks

        _REGISTRY_CACHE = all_tasks()
    return _REGISTRY_CACHE


def _reset_registry_cache() -> None:
    """测试 / 热重载用：丢掉任务注册表缓存。"""
    global _REGISTRY_CACHE
    _REGISTRY_CACHE = None


def config_dir_of(config_dir: Optional[str] = None) -> str:
    return os.path.abspath(config_dir or CONFIG_DIR)


def _write_text_atomic(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def _read_yaml(path: str, default: Any = None) -> Any:
    if yaml is None or not path or not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception:  # noqa: BLE001
        return default
    return default if data is None else data


def _dump_yaml(data: Any, header: str = "") -> str:
    if yaml is None:
        raise RuntimeError("需要 pyyaml：pip install pyyaml")
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    return (header + text) if header else text


# ── 任务参数控件定义 ──────────────────────────────────────────────────────
@dataclass(frozen=True)
class ParamSpec:
    """一个任务参数的控件描述。

    ``kind``：bool（开关）/ int / float（数字）/ choice（下拉）/ text（文本框）/
    csv（逗号分隔列表）/ point（两个小数 x,y）。
    """

    key: str
    label: str = ""
    kind: str = "text"
    choices: tuple = ()
    hint: str = ""
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    default: Any = None


#: 各任务的参数说明（``enabled`` / ``interval`` 由 param_specs_for 统一加在最前面）。
#: 这里没列到的标量参数会自动按值类型补一个控件；dict / list 这类复杂参数在卡片里
#: 以「高级参数（直接编辑 YAML）」列出，不强行做控件。
TASK_PARAM_SPECS: dict[str, tuple[ParamSpec, ...]] = {
    "open_game": (
        ParamSpec("server", "服务器", "choice", ("bilibili", "official"), "B服 / 官服"),
        ParamSpec("launcher", "启动器路径", "text", hint="launcher.exe"),
        ParamSpec("game_exe", "游戏 EXE 路径", "text", hint="AzurPromilia.exe"),
        ParamSpec("launch_timeout", "启动超时（秒）", "int", minimum=10),
    ),
    "self_check": (
        ParamSpec("probe_point", "探测点（x,y，0~1）", "point", hint="画面相对坐标"),
        ParamSpec("change_threshold", "画面变化阈值", "float", minimum=0.0),
        ParamSpec("try_all_backends", "自动尝试所有抓图后端", "bool"),
        ParamSpec("anchors", "锚点检查（逗号分隔）", "csv", hint="留空 = 跳过"),
    ),
    "menu_roundtrip": (
        ParamSpec("hud", "主界面锚点", "text", hint="模板名"),
        ParamSpec("menu", "菜单锚点", "text", hint="模板名"),
        ParamSpec("threshold", "匹配阈值", "float", minimum=0.0, maximum=1.0),
    ),
    "claim_rewards": (
        ParamSpec("max_rounds", "活跃领取最多轮数", "int", minimum=1),
    ),
    "daily_commission": (
        ParamSpec("max_runs", "最多连刷次数", "int", minimum=1),
        ParamSpec("battle_timeout", "战斗超时（秒）", "int", minimum=10),
        ParamSpec("loop_delay", "每轮间隔（秒）", "float", minimum=0.0),
        ParamSpec("entry", "委托入口模板", "text"),
        ParamSpec("start_button", "开始按钮模板", "text"),
        ParamSpec("repeat_button", "再次挑战模板", "text"),
        ParamSpec("settle_button", "结算按钮模板", "text"),
        ParamSpec("ocr.enabled", "OCR 判断体力", "bool"),
        ParamSpec("ocr.min_stamina", "最低体力", "int", minimum=0),
    ),
    "home_base": (
        ParamSpec("load_timeout", "加载超时（秒）", "int", minimum=1),
        ParamSpec("feed_enabled", "喂食奇波（feed_enabled）", "bool"),
        ParamSpec("feed_golden", "金色食物优先（feed_golden）", "bool"),
    ),
    "order_board": (
        ParamSpec("max_orders", "最多处理订单数", "int", minimum=1, maximum=3),
        ParamSpec("icon_dy", "材料图标纵向偏移（icon_dy）", "int", hint="相对「材料不足」文字的 y 偏移"),
        ParamSpec("do_jump", "点链接跳转（do_jump）", "bool"),
        ParamSpec("produce", "自动生产（produce）", "bool"),
        ParamSpec("refresh_enabled", "产不了就刷新（refresh_enabled）", "bool"),
        ParamSpec("refresh_max_per_run", "每次最多刷新", "int", minimum=0),
    ),
    "combat": (
        ParamSpec("timeout", "战斗超时（秒）", "int", minimum=10),
        ParamSpec("low_hp_ratio", "低血量比例", "float", minimum=0.0, maximum=1.0),
    ),
    "example": (
        ParamSpec("entry", "入口模板", "text"),
        ParamSpec("buttons", "按钮序列（逗号分隔）", "csv"),
        ParamSpec("max_rounds", "最多轮数", "int", minimum=1),
    ),
    "bridge": (),
}

#: 任务卡片上的小图标（纯字符，避免依赖 emoji 字体）
TASK_GLYPHS: dict[str, str] = {
    "open_game": "▶", "self_check": "◎", "menu_roundtrip": "⇄",
    "claim_rewards": "★", "daily_commission": "⚔", "home_base": "⌂",
    "order_board": "☰", "combat": "✦", "bridge": "⇄", "example": "✎",
}

#: 独立任务卡片「首字圆形徽章」的配色（按任务顺序循环取）
TASK_BADGE_COLORS: tuple[str, ...] = (
    "#4f8cff", "#43c58a", "#f5a623", "#9b6dff", "#ff6b81",
    "#2ec4b6", "#5c7cfa", "#e67e22", "#16a085", "#8e44ad",
)


def param_specs_for(name: str, cfg: Optional[dict] = None,
                    registry: Optional[dict] = None) -> list[ParamSpec]:
    """某个任务在配置卡片 / 配置弹窗里要显示哪些参数控件。"""
    registry = registry if registry is not None else task_registry()
    cls = registry.get(name)
    default_enabled = bool(getattr(cls, "default_enabled", True)) if cls else True
    try:
        default_interval = max(1, int(round(float(getattr(cls, "default_interval", 3600))))) if cls else 3600
    except (TypeError, ValueError):
        default_interval = 3600
    specs: list[ParamSpec] = [
        ParamSpec("enabled", "调度器启用", "bool", hint="独立任务 / 调度器是否加载它",
                  default=default_enabled),
        ParamSpec("interval", "运行间隔（秒）", "int", minimum=1, default=default_interval),
    ]
    seen = {s.key for s in specs}
    for spec in TASK_PARAM_SPECS.get(name, ()):
        if spec.key in seen:
            continue
        specs.append(spec)
        seen.add(spec.key)
    # 配置里出现、但没在 schema 里登记的标量参数：按值的类型自动补控件
    for key, value in (cfg or {}).items():
        if key in seen or any(k.startswith(str(key) + ".") for k in seen):
            continue
        if isinstance(value, bool):
            spec = ParamSpec(key, key, "bool", default=value)
        elif isinstance(value, int):
            spec = ParamSpec(key, key, "int", default=value)
        elif isinstance(value, float):
            spec = ParamSpec(key, key, "float", default=value)
        elif isinstance(value, str):
            spec = ParamSpec(key, key, "text", default=value)
        else:
            continue
        specs.append(spec)
        seen.add(key)
    return specs


def advanced_param_keys(cfg: Optional[dict], specs: list[ParamSpec]) -> list[str]:
    """cfg 里没有对应控件的复杂参数（dict / list 等），列出来提醒用户去编辑 YAML。"""
    known = {s.key for s in specs}
    out: list[str] = []

    def walk(data: dict, prefix: str = "") -> None:
        for key, value in data.items():
            dotted = f"{prefix}{key}"
            if isinstance(value, dict):
                if any(k.startswith(dotted + ".") for k in known):
                    walk(value, dotted + ".")
                elif dotted not in known:
                    out.append(dotted)
            elif dotted not in known:
                out.append(dotted)

    walk(cfg or {})
    return out


def cfg_get(cfg: dict, dotted: str, default: Any = None) -> Any:
    cur: Any = cfg
    for part in str(dotted).split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def cfg_set(cfg: dict, dotted: str, value: Any) -> dict:
    parts = str(dotted).split(".")
    cur = cfg
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value
    return cfg


def coerce_param(raw: Any, spec: Optional[ParamSpec] = None) -> Any:
    """把控件里的值转成写回 YAML 的类型；格式不对抛 ValueError（带中文提示）。"""
    kind = spec.kind if spec is not None else "text"
    label = (spec.label or spec.key) if spec is not None else "参数"
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        text = str(raw).strip().lower()
        if text in ("1", "true", "yes", "on", "是", "开", "开启"):
            return True
        if text in ("0", "false", "no", "off", "否", "关", "关闭", ""):
            return False
        raise ValueError(f"{label} 需要 开启/关闭（true/false），收到 {raw!r}")
    if kind in ("int", "float"):
        text = str(raw).strip()
        try:
            value: Any = float(text) if kind == "float" else int(round(float(text)))
        except (TypeError, ValueError):
            raise ValueError(f"{label} 需要{'整数' if kind == 'int' else '数字'}，收到 {raw!r}") from None
        if spec is not None:
            if spec.minimum is not None and value < spec.minimum:
                raise ValueError(f"{label} 不能小于 {spec.minimum}（收到 {value}）")
            if spec.maximum is not None and value > spec.maximum:
                raise ValueError(f"{label} 不能大于 {spec.maximum}（收到 {value}）")
        return value
    if kind == "choice":
        value = str(raw).strip()
        if spec is not None and spec.choices and value not in spec.choices:
            raise ValueError(f"{label} 只能是 {list(spec.choices)} 之一，收到 {value!r}")
        return value
    if kind == "csv":
        if isinstance(raw, (list, tuple)):
            items = [str(x).strip() for x in raw]
        else:
            items = [p.strip() for p in re.split(r"[,，]", str(raw))]
        return [p for p in items if p != ""]
    if kind == "point":
        if isinstance(raw, (list, tuple)) and len(raw) == 2:
            values = list(raw)
        else:
            values = [p for p in re.split(r"[,，\s]+", str(raw).strip()) if p]
        if len(values) != 2:
            raise ValueError(f"{label} 需要两个数字（x,y），收到 {raw!r}")
        try:
            return [float(values[0]), float(values[1])]
        except (TypeError, ValueError):
            raise ValueError(f"{label} 需要两个数字（x,y），收到 {raw!r}") from None
    return str(raw)


def param_to_text(value: Any, spec: ParamSpec) -> str:
    """YAML 里的值 → 控件里显示的文本（bool 用 Checkbutton，不需要文本）。"""
    if spec.kind == "bool":
        return ""
    if spec.kind == "csv":
        if isinstance(value, (list, tuple)):
            return ", ".join(str(x) for x in value)
        return "" if value is None else str(value)
    if spec.kind == "point":
        if isinstance(value, (list, tuple)) and len(value) == 2:
            return f"{value[0]}, {value[1]}"
        return "" if value is None else str(value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


# ── 任务 YAML（configs/tasks/<name>.yaml）──────────────────────────────────
def task_cfg_path(name: str, config_dir: Optional[str] = None) -> str:
    return os.path.join(config_dir_of(config_dir), "tasks", f"{name}.yaml")


def load_task_cfg_for(name: str, config_dir: Optional[str] = None) -> dict:
    data = _read_yaml(task_cfg_path(name, config_dir), {})
    return dict(data) if isinstance(data, dict) else {}


def save_task_cfg_for(name: str, data: dict, config_dir: Optional[str] = None) -> None:
    _write_text_atomic(task_cfg_path(name, config_dir), _dump_yaml(data))


# ── 一条龙（configs/onedragon.yaml）─────────────────────────────────────────
def onedragon_path(config_dir: Optional[str] = None) -> str:
    return os.path.join(config_dir_of(config_dir), "onedragon.yaml")


def _task_default_enabled(name: str, config_dir: Optional[str] = None) -> bool:
    cfg = load_task_cfg_for(name, config_dir)
    if "enabled" in cfg:
        try:
            return bool(cfg["enabled"])
        except Exception:  # noqa: BLE001
            pass
    cls = task_registry().get(name)
    return bool(getattr(cls, "default_enabled", False)) if cls else False


def default_pipeline_order(registry: Optional[dict] = None) -> list[str]:
    registry = registry if registry is not None else task_registry()
    order = [n for n in DEFAULT_PIPELINE_ORDER if n in registry]
    for n in registry:
        if n not in order and n not in INTERNAL_TASKS:
            order.append(n)
    return order


def build_default_onedragon(config_dir: Optional[str] = None) -> dict:
    order = default_pipeline_order()
    enabled = {n: _task_default_enabled(n, config_dir) for n in order}
    return {
        "current": DEFAULT_DRAGON_CONFIG,
        "configs": {DEFAULT_DRAGON_CONFIG: {"order": order, "enabled": enabled}},
    }


def normalize_onedragon(raw: Any, config_dir: Optional[str] = None) -> dict:
    """把 onedragon.yaml 的各种旧写法统一成 ``{current, configs:{name:{order,enabled}}}``。"""
    if not isinstance(raw, dict):
        return build_default_onedragon(config_dir)
    configs_raw = raw.get("configs")
    if not isinstance(configs_raw, dict) or not configs_raw:
        # 兼容简式：顶层直接写 order / enabled
        if "order" in raw or "enabled" in raw:
            configs_raw = {DEFAULT_DRAGON_CONFIG: {"order": raw.get("order"),
                                                    "enabled": raw.get("enabled")}}
        else:
            return build_default_onedragon(config_dir)
    configs: dict[str, dict] = {}
    fallback_order: Optional[list[str]] = None
    for name, spec in configs_raw.items():
        if not isinstance(spec, dict):
            continue
        order_raw = spec.get("order")
        if isinstance(order_raw, list):
            order = [str(n) for n in order_raw if isinstance(n, str)]
        else:
            if fallback_order is None:
                fallback_order = default_pipeline_order()
            order = list(fallback_order)
        enabled_raw = spec.get("enabled")
        enabled: dict[str, bool] = {}
        if isinstance(enabled_raw, dict):
            enabled = {str(k): bool(v) for k, v in enabled_raw.items()}
        elif isinstance(enabled_raw, list):
            enabled = {str(n): True for n in enabled_raw}
        for n in order:
            if n not in enabled:
                enabled[n] = _task_default_enabled(n, config_dir)
        configs[str(name)] = {"order": order, "enabled": enabled}
    if not configs:
        return build_default_onedragon(config_dir)
    current = str(raw.get("current") or "")
    if current not in configs:
        current = (DEFAULT_DRAGON_CONFIG if DEFAULT_DRAGON_CONFIG in configs
                   else next(iter(configs)))
    return {"current": current, "configs": configs}


def load_onedragon(config_dir: Optional[str] = None) -> dict:
    path = onedragon_path(config_dir)
    if not os.path.exists(path):
        return build_default_onedragon(config_dir)
    return normalize_onedragon(_read_yaml(path, None), config_dir)


def save_onedragon(data: dict, config_dir: Optional[str] = None) -> None:
    header = (
        "# 一条龙配置（GUI「一条龙」页维护，也可以手改）\n"
        "# current: 当前使用的配置名\n"
        "# configs.<配置名>.order: 任务执行顺序（任务名，来自 bso_gi.tasks.registry）\n"
        "# configs.<配置名>.enabled: 这套配置里每个任务是否启用\n"
    )
    _write_text_atomic(onedragon_path(config_dir), _dump_yaml(data, header))


def ensure_onedragon_file(config_dir: Optional[str] = None) -> None:
    if not os.path.exists(onedragon_path(config_dir)):
        save_onedragon(build_default_onedragon(config_dir), config_dir)


def dragon_new_config(data: dict, name: str, copy_from: Optional[str] = None) -> dict:
    """新建一套配置（默认复制当前配置的顺序与启用状态）。"""
    name = str(name or "").strip()
    if not name:
        raise ValueError("配置名不能为空")
    configs = data.setdefault("configs", {})
    if name in configs:
        raise ValueError(f"配置已存在：{name}")
    src = configs.get(copy_from or data.get("current")) or {}
    configs[name] = {"order": list(src.get("order", [])),
                     "enabled": dict(src.get("enabled", {}))}
    return data


def dragon_rename_config(data: dict, old: str, new: str) -> dict:
    new = str(new or "").strip()
    if not new:
        raise ValueError("配置名不能为空")
    configs = data.get("configs", {})
    if old not in configs:
        raise ValueError(f"配置不存在：{old}")
    if new == old:
        return data
    if new in configs:
        raise ValueError(f"配置已存在：{new}")
    data["configs"] = {(new if k == old else k): v for k, v in configs.items()}
    if data.get("current") == old:
        data["current"] = new
    return data


def dragon_delete_config(data: dict, name: str) -> dict:
    configs = data.get("configs", {})
    if name not in configs:
        raise ValueError(f"配置不存在：{name}")
    if len(configs) <= 1:
        raise ValueError("至少要保留一个配置")
    del configs[name]
    if data.get("current") == name:
        data["current"] = next(iter(configs))
    return data


# ── 实时触发（configs/triggers*.yaml）───────────────────────────────────────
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
    "# 页面上的「启用实时触发（轮询执行器）」打开后，会按 configs/app.yaml 的\n"
    "# capture.trigger_interval_ms 轮询画面，满足条件时调用对应任务的 run。\n"
    "triggers: []\n"
)


def trigger_files(config_dir: Optional[str] = None) -> list[str]:
    import glob

    base = config_dir_of(config_dir)
    return sorted(glob.glob(os.path.join(base, "triggers*.yaml")))


def ensure_triggers_file(config_dir: Optional[str] = None) -> str:
    """没有任何 triggers*.yaml 时，建一个空结构（triggers: []）。"""
    files = trigger_files(config_dir)
    if files:
        return files[0]
    path = os.path.join(config_dir_of(config_dir), "triggers.yaml")
    _write_text_atomic(path, TRIGGERS_DEFAULT_TEXT)
    return path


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
    entries: list[dict] = []
    for path in trigger_files(config_dir):
        raw = _read_yaml(path, None)
        entries.extend(_entries_from_trigger_raw(path, raw))
    return entries


def set_trigger_enabled(entry: dict, enabled: bool) -> None:
    """把某个触发器的 enabled 写回它所在的 triggers*.yaml。"""
    path = entry["file"]
    fmt = entry["format"]
    key = entry["key"]
    raw = _read_yaml(path, None)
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
    _write_text_atomic(path, _dump_yaml(raw))


# ── 触发器结构（GUI 编辑用）─────────────────────────────────────────────────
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


def trigger_config_path(config_dir: Optional[str] = None) -> str:
    """GUI 编辑的那份触发器清单：configs/triggers.yaml（其它 triggers_*.yaml 只读 + 开关）。"""
    return os.path.join(config_dir_of(config_dir), "triggers.yaml")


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


def load_trigger_items(config_dir: Optional[str] = None) -> list[dict]:
    """读 configs/triggers.yaml 的触发器列表（原样 dict 列表，供编辑 / 增删）。"""
    raw = _read_yaml(trigger_config_path(config_dir), None)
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
    _write_text_atomic(trigger_config_path(config_dir), _dump_yaml({"triggers": list(items)}, header))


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


# ── 全局设置（configs/app.yaml）─────────────────────────────────────────────
#: 启动页「截屏模式」下拉：显示名 → capture.backend
CAPTURE_MODE_CHOICES: tuple[tuple[str, str], ...] = (
    ("自动", "auto"),
    ("BitBlt", "bitblt"),
    ("DXGI", "dxgi"),
    ("PrintWindow", "printwindow"),
)
LAUNCH_ARGS_DEFAULT = "-popupwindow -screen-width 1920 -screen-height 1080"
#: 设置页「快捷键」：key → 中文说明（写入 app.yaml 的 hotkey.<key>）
HOTKEY_FIELDS: tuple[tuple[str, str], ...] = (
    ("start", "开始"), ("stop", "停止"), ("pause", "暂停"), ("screenshot", "截图"),
)
HOTKEY_DEFAULTS: dict[str, str] = {
    "start": "ctrl+alt+f9", "stop": "ctrl+alt+f10",
    "pause": "ctrl+alt+f11", "screenshot": "ctrl+alt+f12",
}


def app_cfg_path(config_dir: Optional[str] = None) -> str:
    return os.path.join(config_dir_of(config_dir), "app.yaml")


def load_app_cfg(config_dir: Optional[str] = None) -> dict:
    data = _read_yaml(app_cfg_path(config_dir), {})
    return dict(data) if isinstance(data, dict) else {}


def save_app_cfg(data: dict, config_dir: Optional[str] = None) -> None:
    _write_text_atomic(app_cfg_path(config_dir), _dump_yaml(data))


def capture_mode_label(backend: Any) -> str:
    """capture.backend 的值 → 下拉显示名（未知值退回「自动」）。"""
    backend = str(backend or "auto").strip().lower()
    for label, key in CAPTURE_MODE_CHOICES:
        if key == backend:
            return label
    return CAPTURE_MODE_CHOICES[0][0]


def capture_mode_backend(label: Any) -> str:
    label = str(label or "").strip()
    for lbl, key in CAPTURE_MODE_CHOICES:
        if lbl == label or key == label.lower():
            return key
    return "auto"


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


class AppFrame(ttk.Frame):
    def __init__(self, master: tk.Tk, config_dir: Optional[str] = None):
        super().__init__(master, padding=0)
        self.pack(fill='both', expand=True)
        self.master.title('BsoGI · 蓝色星原：旅谣 助手')
        self.master.geometry('1120x760'); self.master.minsize(1000, 680)
        self.master.configure(bg=BG)
        try:
            self.master.iconbitmap(os.path.join(ROOT, 'assets', 'bso.ico'))
        except Exception:
            pass
        self.log_q: queue.Queue[str] = queue.Queue()
        self.worker = None; self.core = None; self.stop_flag = threading.Event()
        # 配置目录（测试时指到临时目录，不碰真实的 configs/）
        self.config_dir = config_dir_of(config_dir)
        self._stats = {'runs': 0, 'ok': 0, 'last': '尚未运行'}
        # 一条龙 / 实时触发的状态先占位，页面构建时再填
        self._dragon: dict = {"current": DEFAULT_DRAGON_CONFIG, "configs": {}}
        self._pipeline_cfg = DEFAULT_DRAGON_CONFIG
        self._pipeline_rows: list[dict] = []
        self._pipeline_cards: dict[str, dict] = {}
        self._expanded_cards: set[str] = set()
        self._drag_name: Optional[str] = None
        self._trigger_entries: list[dict] = []
        self._trigger_rows: list[dict] = []
        self._trigger_thread = None
        self._trigger_stop = None
        self._trigger_editing: Optional[str] = None
        self._trg_task_choices: dict[str, str] = {}
        # 启动页：窗口 / 抓图测试
        self._target_hwnd: Optional[int] = None
        self._capture_testing = False
        self._last_capture_info: Optional[dict] = None
        # 独立任务页：卡片列表（隐藏 Treeview 仅作兼容 / 选中态后备）
        self._task_cards: dict[str, dict] = {}
        self._task_cards_expanded: set[str] = set()
        self._task_selected: Optional[str] = None
        self._task_buttons: dict[str, Any] = {}
        self._task_dialog = None
        self._task_dialog_state: Optional[dict] = None
        self.pipeline_app = None
        self._pipeline_thread = None
        self._pipeline_stop = threading.Event()
        # 没配置文件就建空的（onedragon.yaml / triggers.yaml）
        ensure_onedragon_file(self.config_dir)
        ensure_triggers_file(self.config_dir)
        # 全进程唯一的任务运行入口：GUI 的 开始托管 / 立即运行 / 一条龙 / 触发器 都提交给它
        try:
            from bso_gi.tasks.coordinator import get_coordinator
            self.coordinator = get_coordinator()
            self.coordinator.add_listener(self._on_coord_event)
        except Exception as e:  # noqa: BLE001
            self.coordinator = None
            self._coord_import_error = str(e)
        self._wheel_canvases: set = set()
        self.bind_all('<MouseWheel>', self._dispatch_wheel, add='+')
        try:
            self.master.protocol('WM_DELETE_WINDOW', self._on_close)
        except Exception:  # noqa: BLE001
            pass
        self._build_nav(); self._build_content(); self._build_pages()
        self._show_page('home')
        self.after(250, self._scan_servers)   # 自动扫描磁盘上的官服 / B服
        self.after(150, self._drain_log)
        self.after(300, self._refresh_status)
        self.after(800, self._refresh_history)
        self.after(500, self._poll_cmd)

    # 固定视觉样式，不依赖之前的 theme 文件
    def _poll_cmd(self) -> None:
        try:
            import json

            cmd_path = os.path.join(ROOT, "logs", "gui_cmd.json")
            res_path = os.path.join(ROOT, "logs", "gui_result.json")
            if os.path.exists(cmd_path):
                with open(cmd_path, "r", encoding="utf-8") as f:
                    cmd = json.load(f)
                cid = str(cmd.get("id", ""))
                if cid and cid != getattr(self, "_last_cmd_id", ""):
                    self._last_cmd_id = cid
                    action = cmd.get("action", "")
                    args = cmd.get("args", {}) or {}
                    self._handle_cmd(cid, action, args, res_path)
        except Exception as e:  # noqa: BLE001
            self._log(f"cmd 轮询异常: {e}")
        self.after(500, self._poll_cmd)

    def _handle_cmd(self, cid: str, action: str, args: dict, res_path: str) -> None:
        import json

        result = {"id": cid, "ok": False}
        try:
            if action == "run_task":
                name = args.get("name", "")
                coord = getattr(self, "coordinator", None)
                rid = coord.run(name, source="cmd") if coord is not None else None
                if rid:
                    self._log(f"cmd: 立即运行 {name}（RunId={rid}）")
                    result = {"id": cid, "ok": True, "action": "run_task", "name": name,
                              "run_id": rid}
                else:
                    err = coord.last_error if coord is not None else "任务协调器不可用"
                    self._log(f"cmd: 无法运行 {name}: {err}")
                    result = {"id": cid, "ok": False, "action": "run_task", "name": name,
                              "error": err}
            elif action == "start":
                ok = self._start_manage()
                result = {"id": cid, "ok": bool(ok) if ok is not None else True, "action": "start"}
            elif action == "stop":
                self._stop_manage()
                result = {"id": cid, "ok": True, "action": "stop"}
            elif action == "run_tool":
                self._run_tool(args.get("script", ""), *args.get("args", []))
                result = {"id": cid, "ok": True, "action": "run_tool"}
            elif action == "screenshot":
                self._screenshot()
                result = {"id": cid, "ok": True, "action": "screenshot"}
            elif action == "status":
                result = {"id": cid, "ok": True, "status": self.txt_status.get("1.0", "end")[-2000:]}
            elif action == "launch_game":
                # 直接拉起启动器并点击「启动游戏」——不走 App.start()，
                # 因为 App.start() 第一件事是 locate()，没窗口会抛 AppError。
                # 管理员权限 + 这边的进程就是管理员，所以能点。
                result = self._cmd_launch_game(args)
            elif action == "shot":
                # 抓一张图写到指定路径（管理员进程能抓）
                out = args.get("out", os.path.join(ROOT, "logs", "cmd_shot.png"))
                r = self._cmd_shot(args.get("hwnd"), out)
                result = {"id": cid, "ok": bool(r), "path": out}
            else:
                result = {"id": cid, "ok": False, "error": f"未知动作 {action}"}
        except Exception as e:  # noqa: BLE001
            result = {"id": cid, "ok": False, "error": str(e)[:200]}
        try:
            with open(res_path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # ── 命令通道动作实现 ────────────────────────────────────────────
    def _cmd_launch_game(self, args: dict) -> dict:
        """拉起启动器 → 点「启动游戏」→ 等游戏窗口。"""
        import subprocess
        import time as _t

        from bso_gi.win32 import api
        from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

        api.set_process_dpi_aware()
        # 启动器路径解析：GUI 传入的 path（根目录或 launcher.exe）/ server（官服 / B服）
        from bso_gi.servers import (default_launcher, get_server,
                                    resolve_launcher, server_for_path,
                                    server_launcher)
        raw = args.get("path") or args.get("launcher")
        launcher = None
        if raw:
            launcher = resolve_launcher(raw)
        if not launcher:
            srv = get_server(args.get("server")) or server_for_path(raw) or None
            launcher = server_launcher(srv) if srv else None
        if not launcher:
            launcher = default_launcher()
        if not launcher:
            # 最后兜底：老配置 configs/tasks/open_game.yaml
            try:
                import yaml

                p = os.path.join(ROOT, "configs", "tasks", "open_game.yaml")
                if os.path.exists(p):
                    with open(p, encoding="utf-8") as f:
                        c = yaml.safe_load(f) or {}
                    launcher = resolve_launcher(c.get("root")) or c.get("launcher")
            except Exception:  # noqa: BLE001
                pass

        out: dict = {"steps": []}

        w = find_game_window(AZUR_PROMILIA)
        if w:
            out["steps"].append("游戏窗口已存在")
            return {"ok": True, **out}

        if not os.path.exists(launcher):
            return {"ok": False, "error": f"启动器不存在: {launcher}"}

        out["steps"].append(f"启动 {launcher}")
        # CREATE_NO_WINDOW：别弹黑色控制台框（启动器是 GUI 程序，本身不依赖控制台）
        _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([launcher], cwd=os.path.dirname(launcher),
                         creationflags=_flags)
        _t.sleep(0.5)

        # 找启动器窗口
        # 启动器 Electron 的主窗口可能处于隐藏状态（只露一个 160x28 的小窗），
        # 所以这里要枚举**所有**窗口（含隐藏），把宽度 > 500 的主窗口找出来并显示出来
        hwnd = 0
        for _ in range(20):
            for h in api.enum_windows(visible_only=False):
                t = api.get_window_text(h)
                if "蓝色星原" in t or "AzurPromilia" in t:
                    r = api.get_client_rect(h)
                    if r.width > 500:
                        hwnd = int(h)
                        break
            if hwnd:
                break
            _t.sleep(1.0)
        if not hwnd:
            return {"ok": False, "error": "等不到启动器窗口", **out}
        # 如果主窗口隐藏着，先把它显示出来（否则截图/点击都落空）
        try:
            if not api.user32.IsWindowVisible(hwnd):
                api.user32.ShowWindow(hwnd, 5)   # SW_SHOW
                _t.sleep(0.6)
                out["steps"].append("启动器主窗口原本隐藏，已显示")
        except Exception:  # noqa: BLE001
            pass
        out["steps"].append(f"启动器窗口 0x{hwnd:X}")
        _t.sleep(0.8)

        # 用蓝色块找「启动游戏」按钮
        import cv2

        from bso_gi.capture import ScreenCapture

        with ScreenCapture(hwnd) as cap:
            f = cap.grab()
            img = f.image
        # 先 OCR 找「启动游戏」文字（新版 1.0.0 启动器是圆角大按钮，蓝色块匹配不到）
        cx = cy = None
        try:
            from bso_gi.vision.ocr import Ocr
            from bso_gi.capture.frame import Frame as _Frame
            for _r in Ocr().read(_Frame(image=img)):
                if "启动游戏" in getattr(_r, "text", ""):
                    _b = _r.box
                    cx, cy = _b[0] + _b[2] // 2, _b[1] + _b[3] // 2
                    out["steps"].append(f"OCR 找到「启动游戏」按钮 ({cx},{cy})")
                    break
        except Exception:  # noqa: BLE001
            pass
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (95, 120, 150), (115, 255, 255))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
        H, W = img.shape[:2]
        best, best_area = None, 0
        for c in contours:
            x, y, w_, h_ = cv2.boundingRect(c)
            if w_ > W * 0.08 and w_ > h_ * 1.5 and y > H * 0.6 and w_ * h_ > best_area:
                best, best_area = (x, y, w_, h_), w_ * h_
        if cx is not None:
            pass  # 已由 OCR 定位
        elif best:
            x, y, w_, h_ = best
            cx, cy = x + w_ // 2, y + h_ // 2
            out["steps"].append(f"按钮 ({cx},{cy})")
        else:
            cx, cy = 1285, 864
            out["steps"].append("按钮用经验坐标 (1285,864)")

        from bso_gi.input import InputController

        # 用窗口消息点击（postmessage）——不移动/不抢真实鼠标；不行才退回 sendinput
        clicked = False
        try:
            with InputController(hwnd, backend="postmessage") as ctrl:
                ctrl.click(cx, cy)
            clicked = True
        except Exception:  # noqa: BLE001
            clicked = False
        if not clicked:
            api.try_set_foreground(hwnd)
            _t.sleep(0.5)
            with InputController(hwnd, backend="sendinput") as ctrl:
                ctrl.move_to(cx, cy)
                _t.sleep(0.3)
                ctrl.click(cx, cy)
        out["steps"].append(f"点了 ({cx},{cy})")

        # 等游戏窗口（0.5s 轮询）
        for _ in range(240):
            _t.sleep(0.5)
            w = find_game_window(AZUR_PROMILIA)
            if w:
                out["steps"].append(f"游戏窗口就绪 0x{w.hwnd:X} {w.client_size}")
                # 游戏会停在标题画面「开始旅程」——点它，直接进游戏（可在启动页关掉「自动进入游戏」）
                if not args.get("auto_enter", True):
                    out["steps"].append("已关闭「自动进入游戏」，跳过点「开始旅程」")
                    return {"ok": True, **out}
                try:
                    # 标题画面出来需要时间：OCR 没找到就重试，直到点到或超时
                    ok_click = False
                    for _i in range(60):
                        r2 = subprocess.run(
                            [sys.executable, os.path.join(ROOT, "tools", "click_start_journey.py")],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=60,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                        if r2.returncode == 0:
                            ok_click = True
                            break
                        _t.sleep(1.5)
                    out["steps"].append("已点「开始旅程」" if ok_click else "点「开始旅程」超时")
                except Exception as e:  # noqa: BLE001
                    out["steps"].append(f"点「开始旅程」异常: {e}")
                return {"ok": True, **out}
        return {"ok": False, "error": "等不到游戏窗口", **out}

    def _cmd_shot(self, hwnd, out_path: str) -> bool:
        from bso_gi.capture import ScreenCapture

        with ScreenCapture(int(hwnd)) as cap:
            f = cap.grab()
            import cv2

            cv2.imwrite(out_path, f.image)
        return os.path.exists(out_path)

    def _on_coord_event(self, ev):
        """协调器事件 → GUI 日志（可能在协调器线程里调用；_log 是队列，线程安全）。"""
        try:
            kind = getattr(ev, 'kind', '')
            source = getattr(ev, 'source', '')
            task = getattr(ev, 'task', '')
            message = getattr(ev, 'message', '')
            if kind in ('start', 'finish', 'error') and source == 'pipeline':
                self._log(f'一条龙[{task or "系统"}] {message}')
            elif kind == 'error':
                self._log(f'任务错误[{task or "系统"}]: {message}')
            elif kind == 'window':
                self._log(f'窗口：{message}')
            elif kind == 'pipeline_finish':
                self._log(f'一条龙结束：{message}')
                try:
                    self.master.after(0, self._pipeline_done)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    def _on_close(self):
        """关窗口：取消正在跑的任务（协调器会等它收尾），再销毁窗口。"""
        try:
            coord = getattr(self, 'coordinator', None)
            if coord is not None:
                coord.stop(timeout=3.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.master.destroy()
        except Exception:  # noqa: BLE001
            pass

    def destroy(self):
        try:
            coord = getattr(self, 'coordinator', None)
            if coord is not None:
                coord.remove_listener(self._on_coord_event)
        except Exception:  # noqa: BLE001
            pass
        super().destroy()

    def _start_manage(self, run_task: str = ""):
        """开始托管：走全进程唯一的 TaskCoordinator（常驻模式）。

        ``run_task`` 给定时顺带立即跑一次（提交给协调器）。返回是否成功。
        """
        coord = getattr(self, 'coordinator', None)
        if coord is None:
            self._log('任务协调器不可用')
            return False
        if run_task:
            return self._run_task_now(run_task)
        ok = coord.start_resident()
        if ok:
            self._log('托管已启动')
        else:
            self._log(f"托管失败: {coord.last_error or '启动被拒绝'}")
        return ok

    def _stop_manage(self):
        coord = getattr(self, 'coordinator', None)
        if coord is not None:
            try:
                coord.stop()
            except Exception as e:  # noqa: BLE001
                self._log(f'停止托管失败: {e}')
        self.core = None
        self._log("托管已停止")


    # ── 圆角按钮工厂 ────────────────────────────────────────────────────

    def _label(self, parent, text, size=10, color=TEXT, bold=False, **kw):
        return tk.Label(parent, text=text, bg=parent.cget('bg'), fg=color,
                        font=(FONT, size, 'bold' if bold else 'normal'), **kw)

    def _btn(self, parent, text='', command=None, **kw):
        if RoundButton is None:
            return ttk.Button(parent, text=text, command=command)
        return RoundButton(parent, text=text, command=command,
                           bg=kw.pop('bg', CARD2), fg=kw.pop('fg', TEXT),
                           hover=kw.pop('hover', '#e6e9f0'), active=kw.pop('active', BLUE),
                           radius=kw.pop('radius', 12), padx=kw.pop('padx', 14), pady=kw.pop('pady', 9),
                           font=kw.pop('font', (FONT, 10)), **kw)

    def _build_nav(self):
        nav = tk.Frame(self, bg=NAV, width=178); nav.pack(side='left', fill='y'); nav.pack_propagate(False)
        brand = tk.Frame(nav, bg=NAV); brand.pack(fill='x', padx=18, pady=(22, 25))
        try:
            icon = tk.PhotoImage(file=os.path.join(ROOT, 'assets', 'bso_icon_32.png'))
            self._brand_icon = icon
            tk.Label(brand, image=icon, bg=NAV).pack(side='left', padx=(0, 10))
        except Exception:
            pass
        self._label(brand, 'BsoGI', 15, bold=True).pack(side='left')
        self._nav_buttons = {}
        for key, text, glyph in [
            ('home', '启动', '▷'), ('trigger', '实时触发', '◷'),
            ('tasks', '独立任务', '▤'), ('pipeline', '一条龙', '⛓'),
            ('tools', '辅助操控', '✦'), ('log', '运行日志', '≡'),
            ('status', '环境检测', '◉'), ('settings', '设置', '⚙')]:
            row = tk.Frame(nav, bg=NAV); row.pack(fill='x', padx=10, pady=2)
            b = self._btn(row, text=f'{glyph}   {text}', command=lambda k=key: self._show_page(k),
                          bg=NAV, fg=DIM, hover='#e6e9f0', active='#e6e9f0', radius=10,
                          padx=12, pady=9, font=(FONT, 10), width=158, height=40)
            b.pack(fill='x'); self._nav_buttons[key] = b
        # 左下角信息区（参考同类工具的样式：名称 / 版本 / 链接，小字贴底）
        foot = tk.Frame(nav, bg=NAV); foot.pack(side='bottom', fill='x', padx=18, pady=(0, 14))
        self._label(foot, 'BsoGI 助手', 9, TEXT, bold=True, anchor='w').pack(fill='x')
        self._label(foot, 'v1.0 · Beta', 8, '#9aa3b2', anchor='w').pack(fill='x')
        self._label(foot, 'github.com/CRACYHUANHU/BsoGI', 8, '#7f8aa0', anchor='w').pack(fill='x')

    def _show_page(self, key):
        for k, b in self._nav_buttons.items():
            b.configure(bg='#dce6fa' if k == key else NAV, fg=TEXT if k == key else DIM)
        # 首页用白色底，其它页面保持深色（左侧导航始终黑色）
        # 注意：_pages 里还有 task/tool 两个别名指向同一 Frame；这里只遍历正经 8 个 key，
        # 否则别名会把刚 pack 出来的页面又 pack_forget 掉（表现为整页空白）。
        for k in ('home', 'trigger', 'tasks', 'pipeline', 'tools', 'log', 'status', 'settings'):
            f = self._pages[k]
            f.configure(bg='#ffffff' if k == 'home' else BG)
            f.pack(fill='both', expand=True) if k == key else f.pack_forget()

    def _build_content(self):
        self._content = tk.Frame(self, bg=BG); self._content.pack(side='left', fill='both', expand=True)
        self._header = tk.Frame(self._content, bg=BG); self._header.pack(fill='x', padx=22, pady=(18, 10))
        self.lbl_window = self._label(self._header, '窗口：检测中……', 10, DIM, anchor='w')
        self.lbl_window.pack(side='left', fill='x', expand=True)
        self.btn_stop = self._btn(self._header, text='■ 停止', command=self._stop,
                                  bg='#ffecec', fg='#c62828', hover='#ffdada',
                                  radius=12, padx=14, pady=7)
        self.btn_stop.pack(side='right', padx=(8, 0)); self.btn_stop.set_enabled(False)
        self.btn_start = self._btn(self._header, text='▶ 开始托管', command=self._start,
                                   bg=BLUE, fg='white', hover='#669dff',
                                   radius=12, padx=16, pady=7)
        self.btn_start.pack(side='right')

    def _build_pages(self):
        self._pages = {}
        for key in ('home', 'trigger', 'tasks', 'pipeline', 'tools', 'log', 'status', 'settings'):
            self._pages[key] = tk.Frame(self._content, bg=BG)
        self._build_home(self._pages['home'])
        self._build_trigger(self._pages['trigger'])
        self._build_tasks(self._pages['tasks'])
        self._build_pipeline(self._pages['pipeline'])
        self._build_tools(self._pages['tools'])
        self._build_log(self._pages['log'])
        self._build_status(self._pages['status'])
        self._build_settings(self._pages['settings'])
        # 兼容旧测试/旧代码的页签别名（4 个旧页面映射到新页面）
        self.tab_status = self._pages['status']; self.tab_task = self._pages['tasks']
        self.tab_log = self._pages['log']; self.tab_tool = self._pages['tools']
        self._pages['task'] = self._pages['tasks']
        self._pages['tool'] = self._pages['tools']

    def _build_home(self, p):
        # 浅色（白底）首页：整页可滚动（启动参数 + 截图器设置 + 快捷卡片，一屏放不下）
        self._home_canvas, inner = self._scroll_area(p, bg=BG)
        p = inner
        light = '#ffffff'
        dark = '#111318'
        hero = tk.Frame(p, bg='#e7eaf0', highlightbackground='#e7eaf0', highlightthickness=1)
        hero.pack(fill='x', padx=22, pady=(4, 14))
        banner = tk.Canvas(hero, bg=light, highlightthickness=0, height=212)
        banner.pack(fill='x')
        # 横幅使用源图（照片上移：负 y 偏移，让脸和耳朵落在横幅上半部）
        try:
            pic = tk.PhotoImage(file=os.path.join(ROOT, 'assets', 'home_banner.png'))
            self._banner_pic = pic
            banner.create_image(-220, -55, image=pic, anchor='nw')
        except Exception:
            self._label(banner, 'BsoGI  ·  更好的蓝色星原体验', 24, dark, bold=True).place(x=36, y=40)
        banner.create_text(42, 52, text='BsoGI', fill=dark, font=(FONT, 27, 'bold'), anchor='w')
        banner.create_text(42, 96, text='蓝色星原：旅谣  ·  自动化助手', fill='#5a6070', font=(FONT, 13), anchor='w')
        banner.create_text(42, 126, text='免费、开源、专注游戏自动化', fill='#7a8190', font=(FONT, 10), anchor='w')
        self._label(p, '启动', 14, dark, bold=True).pack(anchor='w', padx=24, pady=(0, 8))
        self._start_card(p)
        self._capture_card(p)
        self._quick_cards(p)
        self._hotkey_strip(p)

    # ── 浅色卡片（首页用）────────────────────────────────────────────
    def _light_card(self, parent):
        return tk.Frame(parent, bg='#ffffff', highlightbackground='#e3e7ef', highlightthickness=1)

    def _light_label(self, parent, text, size=10, color='#111318', bold=False, **kw):
        return tk.Label(parent, text=text, bg=parent.cget('bg'), fg=color,
                        font=(FONT, size, 'bold' if bold else 'normal'), **kw)

    def _start_card(self, p):
        app_cfg = load_app_cfg(self.config_dir)
        c = self._light_card(p)
        c.pack(fill='x', padx=22, pady=(0, 10))
        left = tk.Frame(c, bg='#ffffff')
        left.pack(side='left', fill='both', expand=True, padx=18, pady=14)
        self._light_label(left, '▷  启动游戏', 13, '#111318', bold=True).pack(anchor='w')
        self._light_label(left, '粘贴你的游戏路径，启动器会打开游戏', 9, '#7a8190').pack(anchor='w', pady=(1, 8))

        # 服务器选择（官服 / B服），启动时自动扫描磁盘填充
        srow = tk.Frame(left, bg='#ffffff')
        srow.pack(fill='x', pady=(0, 6))
        self._light_label(srow, '服务器', 9, '#7a8190').pack(side='left')
        self.var_server = tk.StringVar(value='')
        self.cb_server = ttk.Combobox(srow, textvariable=self.var_server, width=10,
                                      state='readonly', values=[])
        self.cb_server.pack(side='left', padx=6)
        self.cb_server.bind('<<ComboboxSelected>>', self._on_server_change)
        self._light_label(srow, '（自动读取磁盘上的安装路径）', 8, '#a0a6b2').pack(side='left')

        row = tk.Frame(left, bg='#ffffff')
        row.pack(fill='x')
        self._light_label(row, '游戏安装位置', 9, '#7a8190').pack(side='left', padx=(0, 6))
        e = ttk.Entry(row, width=44)
        e.pack(side='left')
        self.ent_game = e
        saved_path = str(cfg_get(app_cfg, 'launch.path', '') or '')
        if saved_path:
            e.insert(0, saved_path)
        e.bind('<FocusOut>', lambda ev: self._save_launch_path())
        e.bind('<Return>', lambda ev: self._save_launch_path())
        self._btn(row, text='选择', command=self._choose_game, bg='#f2f4f8', fg='#3b4252',
                  hover='#e6e9f0', active='#e6e9f0', radius=12, padx=14, pady=8).pack(side='left', padx=7)
        self._btn(row, text='启动', command=self._launch_game, bg=BLUE, fg='white',
                  hover='#669dff', active=BLUE, radius=12, padx=22, pady=8).pack(side='right')

        # 启动参数（写进 app.yaml 的 launch.args）
        arow = tk.Frame(left, bg='#ffffff')
        arow.pack(fill='x', pady=(8, 4))
        self._light_label(arow, '启动参数', 9, '#7a8190').pack(side='left')
        self.var_launch_args = tk.StringVar(
            value=str(cfg_get(app_cfg, 'launch.args', LAUNCH_ARGS_DEFAULT) or LAUNCH_ARGS_DEFAULT))
        self.ent_launch_args = ttk.Entry(arow, textvariable=self.var_launch_args, width=62)
        self.ent_launch_args.pack(side='left', padx=6, fill='x', expand=True)
        self.ent_launch_args.bind('<FocusOut>', lambda ev: self._save_launch_args())
        self.ent_launch_args.bind('<Return>', lambda ev: self._save_launch_args())

        # 开关：自动进入游戏 / 同时启动游戏（后者暂未接入 → 置灰）
        frow = tk.Frame(left, bg='#ffffff')
        frow.pack(fill='x', pady=(2, 0))
        self.var_auto_enter = tk.BooleanVar(
            value=bool(cfg_get(app_cfg, 'launch.auto_enter', True)))
        tk.Checkbutton(frow, text='自动进入游戏', variable=self.var_auto_enter,
                       command=self._save_launch_flags, bg='#ffffff', fg='#3b4252',
                       activebackground='#ffffff', selectcolor='#ffffff',
                       font=(FONT, 9)).pack(side='left')
        self.var_start_with_bot = tk.BooleanVar(
            value=bool(cfg_get(app_cfg, 'launch.start_with_bot', False)))
        self.chk_start_with_bot = tk.Checkbutton(
            frow, text='同时启动游戏（暂未接入，置灰）', variable=self.var_start_with_bot,
            state='disabled', disabledforeground='#b0b6c2', bg='#ffffff', fg='#3b4252',
            activebackground='#ffffff', selectcolor='#ffffff', font=(FONT, 9))
        self.chk_start_with_bot.pack(side='left', padx=(16, 0))
        self._light_label(frow, '（设置已写进 configs/app.yaml；「同时启动游戏」当前版本无效，先置灰）',
                          8, '#a0a6b2').pack(side='left', padx=(8, 0))

    # ── 截图器设置卡片（启动页）─────────────────────────────────────────
    def _capture_card(self, p):
        app_cfg = load_app_cfg(self.config_dir)
        c = self._light_card(p)
        c.pack(fill='x', padx=22, pady=(0, 10))
        box = tk.Frame(c, bg='#ffffff')
        box.pack(fill='x', padx=18, pady=14)
        self._light_label(box, '截图器设置', 11, '#111318', bold=True).pack(anchor='w', pady=(0, 6))
        row = tk.Frame(box, bg='#ffffff')
        row.pack(fill='x')
        self._light_label(row, '截屏模式', 9, '#7a8190').pack(side='left')
        self.var_capture_mode = tk.StringVar(
            value=capture_mode_label(cfg_get(app_cfg, 'capture.backend', 'auto')))
        self.cb_capture_mode = ttk.Combobox(
            row, textvariable=self.var_capture_mode, state='readonly', width=12,
            values=[label for label, _key in CAPTURE_MODE_CHOICES])
        self.cb_capture_mode.pack(side='left', padx=(6, 14))
        self.cb_capture_mode.bind('<<ComboboxSelected>>', self._on_capture_mode_change)
        self._light_label(row, '触发器间隔(ms)', 9, '#7a8190').pack(side='left')
        self.var_trigger_ms = tk.StringVar(
            value=str(cfg_get(app_cfg, 'capture.trigger_interval_ms', 50)))
        self.ent_trigger_ms = ttk.Entry(row, textvariable=self.var_trigger_ms, width=8)
        self.ent_trigger_ms.pack(side='left', padx=6)
        self.ent_trigger_ms.bind('<FocusOut>', lambda e: self._on_trigger_ms_change())
        self.ent_trigger_ms.bind('<Return>', lambda e: self._on_trigger_ms_change())
        self.btn_test_capture = self._btn(row, text='测试图像捕获', command=self._test_capture,
                                          bg='#f2f4f8', fg='#3b4252', hover='#e6e9f0',
                                          active='#e6e9f0', radius=12, padx=14, pady=7)
        self.btn_test_capture.pack(side='left', padx=(14, 6))
        self.btn_select_window = self._btn(row, text='选择窗口', command=self._open_window_picker,
                                           bg='#f2f4f8', fg='#3b4252', hover='#e6e9f0',
                                           active='#e6e9f0', radius=12, padx=14, pady=7)
        self.btn_select_window.pack(side='left')
        info = tk.Frame(box, bg='#ffffff')
        info.pack(fill='x', pady=(8, 0))
        self.lbl_selected_window = self._light_label(info, '', 8, '#7a8190')
        self.lbl_selected_window.pack(side='left')
        self.lbl_capture_result = self._light_label(info, '抓图测试：尚未测试', 8, '#a0a6b2')
        self.lbl_capture_result.pack(side='right')
        self._refresh_window_labels()

    def _refresh_window_labels(self):
        try:
            hwnd = int(cfg_get(load_app_cfg(self.config_dir), 'window.hwnd', 0) or 0)
        except Exception:  # noqa: BLE001
            hwnd = 0
        if hwnd:
            self._target_hwnd = hwnd
        text = (f'目标窗口：手动 hwnd=0x{hwnd:X}（在 configs/app.yaml 的 window.hwnd）'
                if hwnd else '目标窗口：自动（找游戏窗口；也可以点「选择窗口」手动指定）')
        try:
            if hasattr(self, 'lbl_selected_window'):
                self.lbl_selected_window.configure(text=text)
        except Exception:  # noqa: BLE001
            pass

    def _on_capture_mode_change(self, _event=None):
        backend = capture_mode_backend(self.var_capture_mode.get())
        try:
            data = load_app_cfg(self.config_dir)
            cfg_set(data, 'capture.backend', backend)
            save_app_cfg(data, self.config_dir)
            self._log(f'截屏模式：{self.var_capture_mode.get()}（capture.backend={backend}）')
        except Exception as e:  # noqa: BLE001
            self._log(f'保存截屏模式失败: {e}')

    def _on_trigger_ms_change(self):
        raw = self.var_trigger_ms.get().strip()
        try:
            ms = int(round(float(raw)))
            if ms < 1 or ms > 60000:
                raise ValueError
        except (TypeError, ValueError):
            try:
                cur = cfg_get(load_app_cfg(self.config_dir), 'capture.trigger_interval_ms', 50)
            except Exception:  # noqa: BLE001
                cur = 50
            self.var_trigger_ms.set(str(cur))
            self._log(f'触发器间隔需要 1~60000 的整数（毫秒），已恢复为 {cur}')
            return False
        try:
            data = load_app_cfg(self.config_dir)
            cfg_set(data, 'capture.trigger_interval_ms', ms)
            save_app_cfg(data, self.config_dir)
            self._log(f'触发器间隔：{ms} ms')
        except Exception as e:  # noqa: BLE001
            self._log(f'保存触发器间隔失败: {e}')
            return False
        return True

    def _save_launch_path(self):
        try:
            path = self.ent_game.get().strip()
        except Exception:  # noqa: BLE001
            return
        try:
            data = load_app_cfg(self.config_dir)
            cfg_set(data, 'launch.path', path)
            save_app_cfg(data, self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'保存启动路径失败: {e}')

    def _save_launch_args(self):
        try:
            args = self.var_launch_args.get().strip()
        except Exception:  # noqa: BLE001
            return
        try:
            data = load_app_cfg(self.config_dir)
            cfg_set(data, 'launch.args', args)
            save_app_cfg(data, self.config_dir)
            self._log(f'启动参数已保存：{args}')
        except Exception as e:  # noqa: BLE001
            self._log(f'保存启动参数失败: {e}')

    def _save_launch_flags(self):
        try:
            data = load_app_cfg(self.config_dir)
            cfg_set(data, 'launch.auto_enter', bool(self.var_auto_enter.get()))
            cfg_set(data, 'launch.start_with_bot', bool(self.var_start_with_bot.get()))
            save_app_cfg(data, self.config_dir)
            self._log(f'自动进入游戏：{"开启" if self.var_auto_enter.get() else "关闭"}')
        except Exception as e:  # noqa: BLE001
            self._log(f'保存启动开关失败: {e}')

    def _open_window_picker(self):
        """手动选择窗口：列出候选窗口，点「选择」写入 window.hwnd / title_keywords。"""
        try:
            from bso_gi.win32.window import AZUR_PROMILIA, list_candidate_windows
            wins = list_candidate_windows(AZUR_PROMILIA)
        except Exception as e:  # noqa: BLE001
            self._log(f'枚举候选窗口失败: {e}')
            wins = []
        dlg = tk.Toplevel(self.master)
        dlg.title('选择目标窗口')
        dlg.configure(bg=BG)
        dlg.geometry('760x420')
        try:
            dlg.transient(self.master)
        except Exception:  # noqa: BLE001
            pass
        tk.Label(dlg, text='候选窗口（点「选择」写入 configs/app.yaml 的 window.hwnd 与 title_keywords）',
                 bg=BG, fg=DIM, font=(FONT, 9)).pack(anchor='w', padx=14, pady=(12, 6))
        body = tk.Frame(dlg, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        body.pack(fill='both', expand=True, padx=14, pady=(0, 12))
        if not wins:
            tk.Label(body, text='没有找到候选窗口。\n请先启动游戏（并确认游戏窗口没有最小化）。',
                     bg=CARD, fg=DIM, font=(FONT, 9), justify='left').pack(anchor='w', padx=12, pady=12)
            return dlg
        for w in wins:
            row = tk.Frame(body, bg=CARD)
            row.pack(fill='x', padx=8, pady=3)
            try:
                size = w.client_size
                desc = (f'{str(w.title)[:52]}  ·  {w.exe_name}  ·  '
                        f'{size[0]}x{size[1]}  ·  0x{w.hwnd:X}  ·  得分 {w.score:.0f}')
            except Exception:  # noqa: BLE001
                desc = str(w)
            tk.Label(row, text=desc, bg=CARD, fg=TEXT, font=(FONT, 9),
                     anchor='w').pack(side='left', fill='x', expand=True)
            self._btn(row, text='选择',
                      command=lambda info=w, d=dlg: (self._select_window(info), d.destroy()),
                      bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE,
                      radius=10, padx=12, pady=5).pack(side='right', padx=6)
        return dlg

    def _select_window(self, info):
        """把选中的窗口写进 app.yaml：window.hwnd + window.title_keywords。"""
        try:
            hwnd = int(getattr(info, 'hwnd', 0) or 0)
        except (TypeError, ValueError):
            hwnd = 0
        if not hwnd:
            self._log('选择的窗口没有有效句柄')
            return False
        title = str(getattr(info, 'title', '') or '')
        try:
            data = load_app_cfg(self.config_dir)
            win = data.get('window')
            if not isinstance(win, dict):
                win = {}
                data['window'] = win
            win['hwnd'] = hwnd
            if title:
                win['title_keywords'] = [title]
            save_app_cfg(data, self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'保存窗口选择失败: {e}')
            return False
        self._target_hwnd = hwnd
        self._refresh_window_labels()
        self._log(f'已选择窗口：{title or "（无标题）"}  hwnd=0x{hwnd:X}')
        return True

    def _resolve_target_hwnd(self):
        """抓图测试 / 触发器执行器用：app.yaml 的 window.hwnd 有效就用它，否则自动找游戏窗口。"""
        hwnd = 0
        if self._target_hwnd:
            hwnd = int(self._target_hwnd)
        else:
            try:
                hwnd = int(cfg_get(load_app_cfg(self.config_dir), 'window.hwnd', 0) or 0)
            except Exception:  # noqa: BLE001
                hwnd = 0
        if hwnd:
            try:
                from bso_gi.win32 import api
                if api.user32.IsWindow(int(hwnd)):
                    return int(hwnd)
            except Exception:  # noqa: BLE001
                return int(hwnd)
        try:
            from bso_gi.win32.window import AZUR_PROMILIA, find_game_window
            w = find_game_window(AZUR_PROMILIA)
            if w is not None:
                return int(w.hwnd)
        except Exception:  # noqa: BLE001
            pass
        return None

    def _capture_test_sync(self, hwnd=None, backend=None):
        """抓一帧测尺寸/耗时（不碰 Tk，任意线程可调）。返回 dict。"""
        import time as _t
        res = {'ok': False, 'w': 0, 'h': 0, 'ms': 0.0, 'backend': '', 'error': ''}
        if not hwnd:
            res['error'] = '没有可用窗口（先点「选择窗口」或启动游戏）'
            return res
        try:
            from bso_gi.capture import ScreenCapture
            t0 = _t.perf_counter()
            with ScreenCapture(int(hwnd), backend=backend or 'auto') as cap:
                frame = cap.grab()
                ms = (_t.perf_counter() - t0) * 1000.0
                be = getattr(getattr(cap, 'backend', None), 'name', '') or '?'
            res.update(ok=True, w=int(frame.width), h=int(frame.height),
                       ms=round(ms, 1), backend=str(be))
        except Exception as e:  # noqa: BLE001
            res['error'] = str(e)[:200]
        return res

    def _test_capture(self):
        """测试图像捕获：后台抓一帧，把尺寸 / 耗时写进标签与日志。"""
        if getattr(self, '_capture_testing', False):
            self._log('正在抓图测试中……')
            return
        hwnd = self._resolve_target_hwnd()
        if hwnd is None:
            self._apply_capture_result({'ok': False, 'error': '没有可用窗口（先点「选择窗口」或启动游戏）'})
            return
        backend = capture_mode_backend(self.var_capture_mode.get()) \
            if hasattr(self, 'var_capture_mode') else 'auto'
        self._capture_testing = True
        try:
            if hasattr(self, 'lbl_capture_result'):
                self.lbl_capture_result.configure(text='抓图中…')
        except Exception:  # noqa: BLE001
            pass
        self._log(f'测试图像捕获：hwnd=0x{hwnd:X} backend={backend}')

        def work():
            res = self._capture_test_sync(hwnd, backend)
            try:
                self.master.after(0, lambda: self._apply_capture_result(res))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True, name='BsoGI-capture-test').start()

    def _apply_capture_result(self, res):
        """把抓图测试结果写到页面标签 + 日志，返回显示文字。"""
        self._capture_testing = False
        self._last_capture_info = dict(res or {})
        res = res or {}
        if res.get('ok'):
            text = (f"抓图成功：{res.get('w')}x{res.get('h')} · "
                    f"{res.get('ms')} ms · {res.get('backend') or '?'}")
        else:
            text = f"抓图失败：{res.get('error') or '未知错误'}"
        try:
            if hasattr(self, 'lbl_capture_result'):
                self.lbl_capture_result.configure(text=text)
        except Exception:  # noqa: BLE001
            pass
        self._log(text)
        return text

    def _scan_servers(self):
        """后台扫描磁盘上的官服 / B服 安装，填充服务器下拉框与路径。"""
        def work():
            try:
                from bso_gi.servers import discover_servers
                servers = discover_servers()
            except Exception:  # noqa: BLE001
                servers = []
            try:
                self.master.after(0, lambda: self._apply_servers(servers))
            except Exception:  # noqa: BLE001  窗口已销毁
                pass

        threading.Thread(target=work, daemon=True).start()

    def _apply_servers(self, servers):
        self._servers = {s["name"]: s for s in servers}
        names = [s["name"] for s in servers]
        try:
            self.cb_server.configure(values=names)
        except Exception:  # noqa: BLE001
            pass
        if names and not self.var_server.get():
            # 默认选 servers.yaml 的 default（B服），否则第一个
            try:
                from bso_gi.servers import default_server
                d = default_server()
                name = d["name"] if d and d["name"] in names else names[0]
            except Exception:  # noqa: BLE001
                name = names[0]
            self.var_server.set(name)
            # 启动页的「游戏安装位置」如果已经手填 / 从 app.yaml 读出来了，就别覆盖它
            try:
                if not self.ent_game.get().strip():
                    self._fill_server_path(name)
            except Exception:  # noqa: BLE001
                self._fill_server_path(name)

    def _fill_server_path(self, name):
        srv = getattr(self, '_servers', {}).get(name)
        if not srv:
            return
        try:
            self.ent_game.delete(0, 'end')
            self.ent_game.insert(0, srv.get('root') or srv.get('launcher') or '')
        except Exception:  # noqa: BLE001
            pass

    def _on_server_change(self, _event=None):
        self._fill_server_path(self.var_server.get())

    def _quick_cards(self, p):
        row = tk.Frame(p, bg='#ffffff')
        row.pack(fill='x', padx=22, pady=(0, 10))
        row.columnconfigure(1, weight=1)
        cards = [('窗口状态', '检测游戏窗口与抓图输入后端', '查看状态', self._open_status),
                 ('资源采集', '采集底图、模板、窗口标定', '打开工具', self._open_tools),
                 ('独立任务', '任务列表与即时运行', '查看任务', self._open_tasks)]
        for i, (title, desc, action, fn) in enumerate(cards):
            c = self._light_card(row)
            c.grid(row=0, column=i, sticky='nsew', padx=(0 if i == 0 else 10, 0))
            b = tk.Frame(c, bg='#ffffff')
            b.pack(fill='x', padx=18, pady=15)
            self._light_label(b, title, 12, '#111318', bold=True).pack(anchor='w')
            self._light_label(b, desc, 9, '#7a8190').pack(anchor='w', pady=(2, 10))
            self._btn(b, text=action, command=fn, bg='#f2f4f8', fg='#3b4252',
                      hover='#e6e9f0', active='#e6e9f0', radius=12, padx=12, pady=6).pack(anchor='e')

    def _hotkey_strip_text(self):
        cfg = load_app_cfg(self.config_dir)
        hk = cfg.get('hotkey') if isinstance(cfg.get('hotkey'), dict) else {}

        def get(key):
            value = hk.get(key, HOTKEY_DEFAULTS.get(key, ''))
            return str(value) if value else HOTKEY_DEFAULTS.get(key, '')

        return (f'全局热键  开始 {get("start")}   ·   停止 {get("stop")}   ·   '
                f'暂停 {get("pause")}   ·   截图 {get("screenshot")}')

    def _hotkey_strip(self, p):
        c = self._light_card(p)
        c.pack(fill='x', padx=22, pady=(0, 16))
        self.lbl_hotkey_strip = self._light_label(c, self._hotkey_strip_text(), 9, '#7a8190')
        self.lbl_hotkey_strip.pack(side='left', padx=18, pady=12)

    # ══ 通用：可滚动区域 / 参数控件 ══════════════════════════════════════
    def _scroll_area(self, parent, bg=CARD):
        """在 parent 里做一块可滚动的区域，返回 (canvas, inner_frame)。"""
        wrap = tk.Frame(parent, bg=bg)
        wrap.pack(fill='both', expand=True)
        canvas = tk.Canvas(wrap, bg=bg, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(wrap, orient='vertical', command=canvas.yview)
        inner = tk.Frame(canvas, bg=bg)
        win = canvas.create_window((0, 0), window=inner, anchor='nw')
        inner.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        self._wheel_canvases.add(canvas)
        return canvas, inner

    def _dispatch_wheel(self, event):
        """全局滚轮分发：按鼠标位置找最近的滚动区（子控件上也能滚）。"""
        try:
            w = self.master.winfo_containing(event.x_root, event.y_root)
        except Exception:  # noqa: BLE001
            return
        canvas = None
        while w is not None and w is not self.master:
            if w in self._wheel_canvases:
                canvas = w
                break
            try:
                w = w.master
            except Exception:  # noqa: BLE001
                break
        if canvas is not None:
            try:
                canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units')
            except Exception:  # noqa: BLE001
                pass

    def _build_param_rows(self, parent, name, specs, cfg, on_change=None):
        """把一组参数排成 label + 控件 的表单行，返回 [{'spec','var','widget'}]。"""
        try:
            bg = parent.cget('bg')
        except Exception:  # noqa: BLE001
            bg = CARD
        rows = []
        for i, spec in enumerate(specs):
            value = cfg_get(cfg or {}, spec.key, spec.default)
            tk.Label(parent, text=spec.label or spec.key, bg=bg, fg=TEXT,
                     font=(FONT, 10), anchor='w').grid(
                row=i, column=0, sticky='w', padx=(10, 8), pady=3)
            if spec.kind == 'bool':
                var = tk.BooleanVar(value=bool(value))
                widget = tk.Checkbutton(parent, text='开启', variable=var, bg=bg, fg=TEXT,
                                        activebackground=bg, selectcolor=bg, font=(FONT, 9))
                widget.grid(row=i, column=1, sticky='w', padx=4, pady=3)
            elif spec.kind == 'choice':
                var = tk.StringVar(value='' if value is None else str(value))
                widget = ttk.Combobox(parent, textvariable=var, values=list(spec.choices),
                                      state='readonly', width=20)
                widget.grid(row=i, column=1, sticky='w', padx=4, pady=3)
            elif spec.kind in ('int', 'float') and spec.minimum is not None and spec.maximum is not None:
                var = tk.StringVar(value=param_to_text(value, spec))
                widget = ttk.Spinbox(parent, textvariable=var, from_=spec.minimum,
                                     to=spec.maximum, width=16,
                                     increment=1 if spec.kind == 'int' else 0.05)
                widget.grid(row=i, column=1, sticky='w', padx=4, pady=3)
            else:
                var = tk.StringVar(value=param_to_text(value, spec))
                widget = ttk.Entry(parent, textvariable=var, width=32)
                widget.grid(row=i, column=1, sticky='ew', padx=4, pady=3)
            tk.Label(parent, text=spec.hint or '', bg=bg, fg=DIM, font=(FONT, 8),
                     anchor='w').grid(row=i, column=2, sticky='w', padx=(6, 8), pady=3)
            if on_change is not None:
                if spec.kind == 'bool':
                    widget.configure(command=lambda s=spec, v=var: on_change(s, v))
                elif spec.kind == 'choice':
                    widget.bind('<<ComboboxSelected>>',
                                lambda e, s=spec, v=var: on_change(s, v))
                else:
                    widget.bind('<FocusOut>', lambda e, s=spec, v=var: on_change(s, v))
                    widget.bind('<Return>', lambda e, s=spec, v=var: on_change(s, v))
            rows.append({'spec': spec, 'var': var, 'widget': widget})
        return rows

    @staticmethod
    def _collect_param_rows(rows):
        out = {}
        for row in rows:
            spec = row['spec']
            out[spec.key] = coerce_param(row['var'].get(), spec)
        return out

    def _on_param_change(self, name, spec, var):
        """卡片里的控件改了 → 写回 configs/tasks/<name>.yaml。"""
        try:
            self._apply_task_params(name, {spec.key: var.get()}, rebuild=False)
        except Exception as e:  # noqa: BLE001
            self._log(f'参数保存失败 {name}.{spec.key}: {e}')
            try:
                messagebox.showerror('参数格式不对', str(e), parent=self.master)
            except Exception:  # noqa: BLE001
                pass
            return False
        return True

    def _apply_task_params(self, name, updates, rebuild=False):
        """校验并写回任务参数。返回写回后的完整配置 dict。"""
        cfg = load_task_cfg_for(name, self.config_dir)
        specs = {s.key: s for s in param_specs_for(name, cfg)}
        coerced = {}
        for key, raw in updates.items():
            spec = specs.get(key)
            coerced[key] = coerce_param(raw, spec) if spec is not None else raw
        for key, value in coerced.items():
            cfg_set(cfg, key, value)
        save_task_cfg_for(name, cfg, self.config_dir)
        shown = ', '.join(f'{k}={v}' for k, v in coerced.items())
        self._log(f'已保存 {name}: {shown[:180]}')
        if 'enabled' in coerced and hasattr(self, 'tree'):
            try:
                self._sync_task_enabled(name, bool(coerced['enabled']))
            except Exception:  # noqa: BLE001  树里可能没有这个任务
                pass
        if rebuild and hasattr(self, '_pipeline_cards_frame'):
            try:
                self._rebuild_pipeline_cards()
            except Exception:  # noqa: BLE001
                pass
        return cfg

    # ══ 实时触发 ══════════════════════════════════════════════════════════
    def _build_trigger(self, p):
        """实时触发：触发器增删改（configs/triggers.yaml）+ 每个触发器开关 + 简单轮询执行器。"""
        head = tk.Frame(p, bg=BG); head.pack(fill='x', padx=24, pady=(18, 4))
        self._label(head, '实时触发', 16, TEXT, bold=True).pack(anchor='w')
        self._label(head, '触发器保存在 configs/triggers.yaml（名称 / 类型 / 间隔 / 触发动作）；'
                           '打开执行器开关后，会按「截图器设置」里的间隔轮询画面，满足条件就运行对应任务',
                    10, DIM, wraplength=1040, justify='left').pack(anchor='w', pady=(3, 0))

        # 执行器启停
        bar = tk.Frame(p, bg=BG); bar.pack(fill='x', padx=24, pady=(8, 0))
        self.var_trigger_running = tk.BooleanVar(value=False)
        self.chk_trigger_running = tk.Checkbutton(
            bar, text='启用实时触发（轮询执行器）', variable=self.var_trigger_running,
            command=self._toggle_trigger_executor, bg=BG, fg=TEXT, activebackground=BG,
            selectcolor=BG, font=(FONT, 10))
        self.chk_trigger_running.pack(side='left')
        self.lbl_trigger_status = tk.Label(bar, text='执行器：未启动', bg=BG, fg=DIM,
                                           font=(FONT, 9))
        self.lbl_trigger_status.pack(side='left', padx=(12, 0))
        self._btn(bar, text='刷新', command=self._refresh_triggers, bg=CARD2, fg=TEXT,
                  hover='#e6e9f0', active=BLUE, radius=10, padx=12, pady=5).pack(side='right')
        self._btn(bar, text='打开配置目录', command=lambda: _open(self.config_dir), bg=CARD2,
                  fg=TEXT, hover='#e6e9f0', active=BLUE, radius=10,
                  padx=12, pady=5).pack(side='right', padx=(0, 6))

        # 触发器编辑（新建 / 编辑）
        form = tk.Frame(p, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        form.pack(fill='x', padx=24, pady=(8, 6))
        fhead = tk.Frame(form, bg=CARD); fhead.pack(fill='x', padx=12, pady=(8, 2))
        tk.Label(fhead, text='触发器编辑', bg=CARD, fg=TEXT, font=(FONT, 11, 'bold')).pack(side='left')
        self.lbl_trigger_editing = tk.Label(fhead, text='（新建）', bg=CARD, fg=DIM, font=(FONT, 9))
        self.lbl_trigger_editing.pack(side='left', padx=(10, 0))
        row = tk.Frame(form, bg=CARD); row.pack(fill='x', padx=12, pady=(4, 3))
        tk.Label(row, text='名称', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_name = tk.StringVar(value='')
        self.ent_trg_name = ttk.Entry(row, textvariable=self.var_trg_name, width=22)
        self.ent_trg_name.pack(side='left', padx=(4, 12))
        tk.Label(row, text='类型', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_type = tk.StringVar(value=trigger_type_label('state'))
        self.cb_trg_type = ttk.Combobox(row, textvariable=self.var_trg_type, state='readonly',
                                        width=12, values=list(TRIGGER_TYPE_LABELS.values()))
        self.cb_trg_type.pack(side='left', padx=(4, 12))
        tk.Label(row, text='间隔(秒)', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_interval = tk.StringVar(value='30')
        self.ent_trg_interval = ttk.Entry(row, textvariable=self.var_trg_interval, width=6)
        self.ent_trg_interval.pack(side='left', padx=(4, 12))
        tk.Label(row, text='条件状态', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_state = tk.StringVar(value='main_hud')
        self.cb_trg_state = ttk.Combobox(row, textvariable=self.var_trg_state, width=14,
                                         values=list(TRIGGER_STATES))
        self.cb_trg_state.pack(side='left', padx=(4, 12))
        tk.Label(row, text='（类型=画面状态时才生效）', bg=CARD, fg=DIM,
                 font=(FONT, 8)).pack(side='left')

        row2 = tk.Frame(form, bg=CARD); row2.pack(fill='x', padx=12, pady=(3, 8))
        tk.Label(row2, text='触发动作', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self._trg_task_choices = {}
        self.var_trg_task = tk.StringVar(value='（未选择）')
        self.cb_trg_task = ttk.Combobox(row2, textvariable=self.var_trg_task, state='readonly',
                                        width=28, values=['（未选择）'])
        self.cb_trg_task.pack(side='left', padx=(4, 10))
        self._refresh_trigger_task_choices()
        self._btn(row2, text='保存触发器', command=self._trigger_save, bg=BLUE, fg='white',
                  hover='#669dff', active=BLUE, radius=10, padx=12, pady=5).pack(side='right')
        self._btn(row2, text='删除', command=lambda: self._trigger_delete(),
                  bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE, radius=10,
                  padx=10, pady=5).pack(side='right', padx=(0, 6))
        self._btn(row2, text='清空 / 新建', command=self._trigger_clear_form,
                  bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE, radius=10,
                  padx=10, pady=5).pack(side='right', padx=(0, 6))
        tk.Label(row2, text='（保存后到列表勾选启用）',
                 bg=CARD, fg=DIM, font=(FONT, 8)).pack(side='left', padx=(6, 0))

        # 触发器列表
        card = tk.Frame(p, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill='both', expand=True, padx=24, pady=(0, 10))
        top = tk.Frame(card, bg=CARD); top.pack(fill='x', padx=12, pady=(8, 4))
        tk.Label(top, text='触发器列表', bg=CARD, fg=TEXT, font=(FONT, 11, 'bold')).pack(side='left')
        self.lbl_trigger_count = tk.Label(top, text='', bg=CARD, fg=DIM, font=(FONT, 9))
        self.lbl_trigger_count.pack(side='left', padx=(10, 0))
        self._trigger_canvas, self._trigger_frame = self._scroll_area(card)
        self._refresh_triggers()

    def _refresh_trigger_task_choices(self):
        mapping = {'（未选择）': ''}
        try:
            registry = task_registry()
        except Exception:  # noqa: BLE001
            registry = {}
        for name, cls in registry.items():
            mapping[f'{cls.label}（{name}）'] = name
        self._trg_task_choices = mapping
        try:
            self.cb_trg_task.configure(values=list(mapping.keys()))
            if self.var_trg_task.get() not in mapping:
                self.var_trg_task.set('（未选择）')
        except Exception:  # noqa: BLE001
            pass
        return mapping

    def _set_trigger_task_choice(self, task):
        """把任务名选到「触发动作」下拉里（编辑回填 / 测试入口）。"""
        if not hasattr(self, '_trg_task_choices'):
            self._trg_task_choices = {'（未选择）': ''}
        task = str(task or '')
        display = next((d for d, n in self._trg_task_choices.items() if n == task), None)
        if display is None and task:
            display = f'{task}（未知任务）'
            self._trg_task_choices[display] = task
            try:
                self.cb_trg_task.configure(values=list(self._trg_task_choices.keys()))
            except Exception:  # noqa: BLE001
                pass
        if display is None:
            display = '（未选择）'
        try:
            self.var_trg_task.set(display)
        except Exception:  # noqa: BLE001
            pass

    def _trigger_clear_form(self):
        self._trigger_editing = None
        try:
            self.var_trg_name.set('')
            self.var_trg_type.set(trigger_type_label('state'))
            self.var_trg_interval.set('30')
            self.var_trg_state.set('main_hud')
            self._set_trigger_task_choice('')
            self.lbl_trigger_editing.configure(text='（新建）')
        except Exception:  # noqa: BLE001
            pass

    def _trigger_edit(self, name):
        name = str(name or '')
        items = load_trigger_items(self.config_dir)
        item = next((it for it in items if _trigger_name_of(it) == name), None)
        if item is None:
            self._log(f'触发器不在 configs/triggers.yaml 里（其它 triggers_*.yaml 只能开关）：{name}')
            return False
        rec = trigger_record_from_item(item)
        self._trigger_editing = name
        try:
            self.var_trg_name.set(rec['name'])
            self.var_trg_type.set(trigger_type_label(rec['type']))
            self.var_trg_interval.set(str(rec['interval']))
            self.var_trg_state.set(rec['state'] or 'main_hud')
            self._set_trigger_task_choice(rec['task'])
            self.lbl_trigger_editing.configure(text=f'（编辑：{name}）')
        except Exception:  # noqa: BLE001
            pass
        return True

    def _trigger_save(self):
        name = self.var_trg_name.get().strip()
        if not name:
            self._log('触发器名称不能为空')
            return False
        try:
            interval = int(round(float(self.var_trg_interval.get().strip())))
            if interval < 1:
                raise ValueError
        except (TypeError, ValueError):
            self._log('触发间隔需要 >= 1 的整数（秒）')
            return False
        ttype = trigger_type_key(self.var_trg_type.get())
        state = self.var_trg_state.get().strip()
        task = self._trg_task_choices.get(self.var_trg_task.get(), '')
        if not task:
            self._log('请选择触发动作（要运行哪个任务）')
            return False
        rec = {'name': name, 'type': ttype, 'interval': interval, 'state': state, 'task': task}
        orig = getattr(self, '_trigger_editing', None)
        try:
            trigger_upsert_item(rec, self.config_dir, original_name=orig)
        except Exception as e:  # noqa: BLE001
            self._log(f'保存触发器失败：{e}')
            return False
        self._log(f'触发器已保存：{name}（{TRIGGER_TYPE_LABELS.get(ttype, ttype)}，每 {interval}s，'
                  f'状态 {state}，动作 {task}）')
        self._trigger_clear_form()
        self._refresh_triggers()
        return True

    def _trigger_delete(self, name=None):
        name = name or getattr(self, '_trigger_editing', None) or self.var_trg_name.get().strip()
        if not name:
            self._log('先选中 / 编辑一条触发器再删除')
            return False
        ok = trigger_delete_item(name, self.config_dir)
        if not ok:
            self._log(f'没找到触发器：{name}（其它 triggers_*.yaml 请直接改文件）')
            return False
        self._log(f'已删除触发器：{name}')
        if getattr(self, '_trigger_editing', None) == name:
            self._trigger_clear_form()
        self._refresh_triggers()
        return True

    def _trigger_summary(self, entry):
        rec = entry.get('record') or {}
        parts = [f"类型 {trigger_type_label(rec.get('type'))}",
                 f"间隔 {rec.get('interval', 30)}s"]
        if rec.get('type') == 'state':
            parts.append(f"状态 {rec.get('state') or '-'}")
        if rec.get('task'):
            parts.append(f"任务 {rec.get('task')}")
        try:
            src = os.path.relpath(entry.get('file', ''), self.config_dir)
        except Exception:  # noqa: BLE001
            src = str(entry.get('file', ''))
        parts.append(src)
        return ' · '.join(parts)

    def _refresh_triggers(self):
        if not hasattr(self, '_trigger_frame'):
            return
        for w in self._trigger_frame.winfo_children():
            w.destroy()
        self._trigger_rows = []
        try:
            ensure_triggers_file(self.config_dir)
            entries = load_trigger_entries(self.config_dir)
        except Exception as e:  # noqa: BLE001
            entries = []
            self._log(f'读取触发器配置失败: {e}')
        self._trigger_entries = entries
        try:
            self.lbl_trigger_count.configure(text=f'共 {len(entries)} 个 · configs/triggers*.yaml')
        except Exception:  # noqa: BLE001
            pass
        if not entries:
            tk.Label(self._trigger_frame,
                     text='还没有触发器。在上面的「触发器编辑」里填名称 / 类型 / 间隔 / 触发动作，\n'
                          '点「保存触发器」即可（保存到 configs/triggers.yaml）。',
                     bg=CARD, fg=DIM, font=(FONT, 9), justify='left').pack(anchor='w', padx=14, pady=16)
            return
        canonical = os.path.abspath(trigger_config_path(self.config_dir))
        for entry in entries:
            row = tk.Frame(self._trigger_frame, bg=CARD, highlightbackground=BORDER,
                           highlightthickness=1)
            row.pack(fill='x', padx=8, pady=4)
            var = tk.BooleanVar(value=bool(entry.get('enabled')))
            chk = tk.Checkbutton(row, variable=var, bg=CARD, fg=TEXT, activebackground=CARD,
                                 selectcolor=CARD,
                                 command=lambda e=entry, v=var: self._set_trigger_enabled(e, v.get()))
            chk.pack(side='left', padx=(8, 4), pady=7)
            text_col = tk.Frame(row, bg=CARD)
            text_col.pack(side='left', fill='x', expand=True, pady=5)
            tk.Label(text_col, text=entry.get('label') or entry.get('name') or '触发器',
                     bg=CARD, fg=TEXT, font=(FONT, 10), anchor='w').pack(anchor='w')
            sub_line = self._trigger_summary(entry)
            if sub_line:
                tk.Label(text_col, text=sub_line, bg=CARD, fg=DIM, font=(FONT, 8),
                         anchor='w').pack(anchor='w')
            row_name = str((entry.get('record') or {}).get('name') or entry.get('name') or '')
            tk.Label(row, text=row_name, bg=CARD, fg=DIM,
                     font=(FONT, 8)).pack(side='right', padx=8)
            is_canonical = False
            try:
                is_canonical = os.path.abspath(entry.get('file', '')) == canonical
            except Exception:  # noqa: BLE001
                pass
            if is_canonical:
                self._btn(row, text='删除', command=lambda n=row_name: self._trigger_delete(n),
                          bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE, radius=10,
                          padx=8, pady=4).pack(side='right', padx=(0, 6))
                self._btn(row, text='编辑', command=lambda n=row_name: self._trigger_edit(n),
                          bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE, radius=10,
                          padx=8, pady=4).pack(side='right', padx=(0, 4))
            self._trigger_rows.append({'entry': entry, 'var': var, 'frame': row, 'check': chk})

    def _set_trigger_enabled(self, entry, enabled):
        try:
            set_trigger_enabled(entry, bool(enabled))
        except Exception as e:  # noqa: BLE001
            self._log(f'保存触发器失败: {e}')
            return False
        entry['enabled'] = bool(enabled)
        rec = entry.get('record')
        if isinstance(rec, dict):
            rec['enabled'] = bool(enabled)
        self._log(f"触发器 {entry.get('name')}：{'启用' if enabled else '停用'}")
        return True

    # ── 实时触发执行器（简单轮询）──────────────────────────────────────────
    def _set_trigger_status(self, text):
        try:
            if hasattr(self, 'lbl_trigger_status'):
                self.lbl_trigger_status.configure(text=text)
        except Exception:  # noqa: BLE001
            pass

    def _toggle_trigger_executor(self):
        if self.var_trigger_running.get():
            self._start_trigger_executor()
        else:
            self._stop_trigger_executor()

    def _start_trigger_executor(self):
        th = getattr(self, '_trigger_thread', None)
        if th is not None and th.is_alive():
            return True
        self._trigger_stop = threading.Event()
        self._trigger_thread = threading.Thread(target=self._trigger_loop,
                                                args=(self._trigger_stop,),
                                                daemon=True, name='BsoGI-triggers')
        self._trigger_thread.start()
        self._set_trigger_status('执行器：运行中')
        self._log('实时触发执行器已启动')
        return True

    def _stop_trigger_executor(self):
        ev = getattr(self, '_trigger_stop', None)
        if ev is not None:
            ev.set()
        th = getattr(self, '_trigger_thread', None)
        if th is not None and th.is_alive():
            try:
                th.join(timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
        self._trigger_thread = None
        try:
            if hasattr(self, 'var_trigger_running') and self.var_trigger_running.get():
                self.var_trigger_running.set(False)
        except Exception:  # noqa: BLE001
            pass
        self._set_trigger_status('执行器：未启动')
        self._log('实时触发执行器已停止')
        return True

    def _trigger_loop(self, stop_event):
        """简单执行器：按 capture.trigger_interval_ms 轮询，满足条件的触发器运行对应任务。

        条件类型：
          - state  ：抓一帧 → screen_state.detect_state(use_ocr=False) 等于配置的状态；
          - window ：目标窗口存在（app.yaml 的 window.hwnd 有效，或自动找到游戏窗口）；
          - always ：到间隔就触发。
        触发器自己的 interval（秒）同时当冷却时间。触发后通过主线程 queue 调 _run_task_now(task)。
        """
        last_fire: dict[str, float] = {}
        cap = None
        cap_key = None
        try:
            from bso_gi.capture import ScreenCapture
            from bso_gi.vision.screen_state import detect_state
        except Exception:  # noqa: BLE001
            ScreenCapture = None
            detect_state = None
        while not stop_event.is_set():
            try:
                app_cfg = load_app_cfg(self.config_dir)
                ms = int(cfg_get(app_cfg, 'capture.trigger_interval_ms', 50) or 50)
            except Exception:  # noqa: BLE001
                app_cfg = {}
                ms = 50
            tick = max(0.05, min(5.0, ms / 1000.0))
            try:
                entries = [e for e in load_trigger_entries(self.config_dir) if e.get('enabled')]
            except Exception:  # noqa: BLE001
                entries = []
            now = time.monotonic()
            for entry in entries:
                if stop_event.is_set():
                    break
                rec = entry.get('record') or trigger_record_from_item({})
                name = str(rec.get('name') or entry.get('name') or '触发器')
                try:
                    interval = max(1, int(rec.get('interval') or 30))
                except (TypeError, ValueError):
                    interval = 30
                if now - last_fire.get(name, 0.0) < interval:
                    continue
                ttype = rec.get('type') or 'always'
                fire = False
                if ttype == 'window':
                    fire = self._resolve_target_hwnd() is not None
                elif ttype == 'state':
                    want = str(rec.get('state') or '').strip()
                    hwnd = self._resolve_target_hwnd()
                    if want and hwnd and ScreenCapture is not None and detect_state is not None:
                        try:
                            backend = capture_mode_backend(cfg_get(app_cfg, 'capture.backend', 'auto'))
                            if cap is None or cap_key != (hwnd, backend):
                                if cap is not None:
                                    try:
                                        cap.stop()
                                    except Exception:  # noqa: BLE001
                                        pass
                                cap = ScreenCapture(hwnd, backend=backend)
                                cap.start()
                                cap_key = (hwnd, backend)
                            frame = cap.grab()
                            state, _conf, _ev = detect_state(frame, use_ocr=False)
                            fire = (state == want)
                        except Exception as e:  # noqa: BLE001
                            self._log(f'触发器[{name}] 抓图/识别失败: {e}')
                            try:
                                if cap is not None:
                                    cap.stop()
                            except Exception:  # noqa: BLE001
                                pass
                            cap = None
                            cap_key = None
                else:  # always
                    fire = True
                if fire:
                    last_fire[name] = now
                    task = str(rec.get('task') or '').strip()
                    if task:
                        self._trigger_fire(name, task)
            try:
                stop_event.wait(tick)
            except Exception:  # noqa: BLE001
                time.sleep(tick)
        if cap is not None:
            try:
                cap.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.master.after(0, lambda: self._set_trigger_status('执行器：未启动'))
        except Exception:  # noqa: BLE001
            pass

    def _trigger_fire(self, trigger_name, task):
        """触发器命中：回到主线程记日志 / 通知 / 立即运行对应任务。"""
        def apply():
            self._log(f'触发器[{trigger_name}] 满足条件 → 运行任务 {task}')
            self._notify(f'触发器「{trigger_name}」触发 → 运行任务 {task}')
            self._run_task_now(task)

        try:
            self.master.after(0, apply)
        except Exception:  # noqa: BLE001
            pass

    # ══ 一条龙 ════════════════════════════════════════════════════════════
    def _build_pipeline(self, p):
        """一条龙：左「任务列表」右「配置」（任务链 + 可展开配置卡片的布局）。"""
        head = tk.Frame(p, bg=BG); head.pack(fill='x', padx=24, pady=(18, 4))
        self._label(head, '一条龙', 16, TEXT, bold=True).pack(anchor='w')
        self._label(head, '按顺序执行启用的任务 · 顺序 / 启用保存在 configs/onedragon.yaml · '
                           '参数写回 configs/tasks/<name>.yaml', 10, DIM).pack(anchor='w', pady=(3, 0))

        body = tk.Frame(p, bg=BG); body.pack(fill='both', expand=True, padx=24, pady=(6, 10))
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=5); body.columnconfigure(1, weight=6)
        left = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 8))
        right = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        right.grid(row=0, column=1, sticky='nsew', padx=(8, 0))

        # 左栏：任务列表（▶ 运行 / ＋ 添加任务）
        lhead = tk.Frame(left, bg=CARD); lhead.pack(fill='x', padx=12, pady=(10, 6))
        tk.Label(lhead, text='任务列表', bg=CARD, fg=TEXT,
                 font=(FONT, 11, 'bold')).pack(side='left')
        self._btn(lhead, text='＋ 添加任务', command=self._pipeline_add_task_menu,
                  bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE,
                  radius=10, padx=10, pady=5).pack(side='right')
        self.btn_pipeline_run = self._btn(lhead, text='▶ 运行', command=self._run_pipeline,
                                          bg=BLUE, fg='white', hover='#669dff', active=BLUE,
                                          radius=10, padx=12, pady=5)
        self.btn_pipeline_run.pack(side='right', padx=(0, 6))
        self._pipeline_rows_canvas, self._pipeline_rows_frame = self._scroll_area(left)

        # 右栏：配置下拉 + 新建/重命名/删除 + 参数卡片
        rhead = tk.Frame(right, bg=CARD); rhead.pack(fill='x', padx=12, pady=(10, 6))
        tk.Label(rhead, text='配置', bg=CARD, fg=TEXT, font=(FONT, 11, 'bold')).pack(side='left')
        self.var_dragon_cfg = tk.StringVar(value=self._pipeline_cfg)
        self.cb_dragon_cfg = ttk.Combobox(rhead, textvariable=self.var_dragon_cfg,
                                          state='readonly', width=16)
        self.cb_dragon_cfg.pack(side='left', padx=(10, 6))
        self.cb_dragon_cfg.bind('<<ComboboxSelected>>', self._on_dragon_config_change)
        for text, fn in (('删除', self._dragon_delete_clicked),
                         ('重命名', self._dragon_rename_clicked),
                         ('新建', self._dragon_new_clicked)):
            self._btn(rhead, text=text, command=fn, bg=CARD2, fg=TEXT, hover='#e6e9f0',
                      active=BLUE, radius=10, padx=9, pady=5).pack(side='right', padx=(4, 0))
        self._pipeline_cards_canvas, self._pipeline_cards_frame = self._scroll_area(right)

        try:
            self._dragon = load_onedragon(self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'读取 onedragon.yaml 失败: {e}')
            self._dragon = build_default_onedragon(self.config_dir)
        self._pipeline_cfg = self._dragon.get('current') or DEFAULT_DRAGON_CONFIG
        self._refresh_pipeline_all()

    def _pipe_cfg(self):
        """当前一条龙配置的字典（order / enabled）。"""
        configs = self._dragon.setdefault('configs', {})
        cfg = configs.get(self._pipeline_cfg)
        if not isinstance(cfg, dict):
            cfg = {'order': [], 'enabled': {}}
            configs[self._pipeline_cfg] = cfg
        cfg.setdefault('order', [])
        cfg.setdefault('enabled', {})
        return cfg

    def _save_dragon(self):
        self._dragon['current'] = self._pipeline_cfg
        save_onedragon(self._dragon, self.config_dir)

    def _refresh_pipeline_all(self):
        names = list(self._dragon.get('configs', {}).keys())
        if names and self._pipeline_cfg not in names:
            self._pipeline_cfg = names[0]
        try:
            self.cb_dragon_cfg.configure(values=names)
            self.var_dragon_cfg.set(self._pipeline_cfg)
        except Exception:  # noqa: BLE001
            pass
        self._rebuild_pipeline_rows()
        self._rebuild_pipeline_cards()

    def _rebuild_pipeline_rows(self):
        if not hasattr(self, '_pipeline_rows_frame'):
            return
        for w in self._pipeline_rows_frame.winfo_children():
            w.destroy()
        self._pipeline_rows = []
        try:
            registry = task_registry()
        except Exception as e:  # noqa: BLE001
            registry = {}
            self._log(f'任务注册表加载失败: {e}')
        order = [n for n in self._pipe_cfg().get('order', []) if n in registry]
        enabled = self._pipe_cfg().get('enabled', {}) or {}
        if not order:
            tk.Label(self._pipeline_rows_frame,
                     text='任务列表是空的，点右上角「＋ 添加任务」添加。',
                     bg=CARD, fg=DIM, font=(FONT, 9)).pack(anchor='w', padx=12, pady=12)
            return
        for i, name in enumerate(order, 1):
            cls = registry[name]
            row = tk.Frame(self._pipeline_rows_frame, bg=CARD, highlightbackground=BORDER,
                           highlightthickness=1)
            row.pack(fill='x', padx=8, pady=4)
            seq = tk.Label(row, text=str(i), bg=CARD, fg=DIM, width=2,
                           font=(FONT, 10), anchor='e')
            seq.pack(side='left', padx=(8, 4), pady=7)
            handle = tk.Label(row, text='⋮⋮', bg=CARD, fg=DIM, cursor='fleur',
                              font=(FONT, 11, 'bold'))
            handle.pack(side='left', padx=(0, 6), pady=6)
            var = tk.BooleanVar(value=bool(enabled.get(name, False)))
            chk = tk.Checkbutton(row, variable=var, bg=CARD, fg=TEXT, activebackground=CARD,
                                 selectcolor=CARD,
                                 command=lambda n=name, v=var: self._pipeline_set_enabled(n, v.get()))
            chk.pack(side='left', padx=(0, 4))
            tk.Label(row, text=cls.label, bg=CARD, fg=TEXT, font=(FONT, 10),
                     anchor='w').pack(side='left', fill='x', expand=True, pady=7)
            tk.Label(row, text=name, bg=CARD, fg=DIM, font=(FONT, 8)).pack(side='left', padx=(0, 6))
            rm = tk.Label(row, text='✕', bg=CARD, fg=DIM, cursor='hand2', font=(FONT, 9))
            rm.pack(side='right', padx=8)
            rm.bind('<Button-1>', lambda e, n=name: self._pipeline_remove_task(n))
            handle.bind('<ButtonPress-1>', lambda e, n=name: self._drag_start(n, e))
            handle.bind('<B1-Motion>', self._drag_motion)
            handle.bind('<ButtonRelease-1>', self._drag_end)
            self._pipeline_rows.append({'name': name, 'frame': row, 'var': var, 'check': chk,
                                        'seq': seq, 'handle': handle})

    # ── 拖动排序 ──────────────────────────────────────────────────────────
    def _drag_start(self, name, event=None):
        self._drag_name = name
        for r in self._pipeline_rows:
            if r['name'] == name:
                try:
                    r['frame'].configure(highlightbackground=BLUE, highlightthickness=2)
                except Exception:  # noqa: BLE001
                    pass

    def _drag_motion(self, event=None):
        return None  # 松手时按指针位置一次算完，拖动过程中只做高亮

    def _drag_end(self, event=None):
        name = self._drag_name
        self._drag_name = None
        if not name or event is None or not self._pipeline_rows:
            self._rebuild_pipeline_rows()
            return
        remaining = []
        for r in self._pipeline_rows:
            if r['name'] == name:
                continue
            try:
                mid = r['frame'].winfo_rooty() + r['frame'].winfo_height() / 2.0
            except Exception:  # noqa: BLE001
                mid = 0
            remaining.append((r['name'], mid))
        y = event.y_root
        new_index = sum(1 for _n, mid in remaining if y > mid)
        new_order = [n for n, _mid in remaining]
        new_order.insert(min(max(new_index, 0), len(new_order)), name)
        self._pipeline_reorder(new_order)

    def _pipeline_reorder(self, new_order):
        cfg = self._pipe_cfg()
        old = list(cfg.get('order', []))
        try:
            known = set(task_registry())
        except Exception:  # noqa: BLE001
            known = set(new_order)
        order = [n for n in new_order if n in known]
        if order == old:
            self._rebuild_pipeline_rows()
            return False
        cfg['order'] = order
        enabled = cfg.setdefault('enabled', {})
        for n in order:
            enabled.setdefault(n, True)
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
        self._log('一条龙顺序：' + ' → '.join(order))
        self._rebuild_pipeline_rows()
        self._rebuild_pipeline_cards()
        return True

    def _pipeline_move(self, name, new_index):
        """把任务移到指定下标（拖动排序的编程入口，测试也用它）。"""
        order = list(self._pipe_cfg().get('order', []))
        if name not in order:
            return False
        order.remove(name)
        idx = max(0, min(int(new_index), len(order)))
        order.insert(idx, name)
        return self._pipeline_reorder(order)

    def _pipeline_set_enabled(self, name, value):
        self._pipe_cfg().setdefault('enabled', {})[name] = bool(value)
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
            return False
        self._log(f'一条龙：{name} {"启用" if value else "停用"}')
        return True

    def _pipeline_add_task_menu(self):
        try:
            registry = task_registry()
        except Exception:  # noqa: BLE001
            registry = {}
        current = set(self._pipe_cfg().get('order', []))
        avail = [n for n in registry if n not in current]
        if not avail:
            self._log('没有可添加的任务了')
            return
        menu = tk.Menu(self.master, tearoff=0)
        for n in avail:
            menu.add_command(label=f'{registry[n].label}  ({n})',
                             command=lambda name=n: self._pipeline_add_task(name))
        try:
            menu.tk_popup(self.master.winfo_pointerx(), self.master.winfo_pointery())
        finally:
            try:
                menu.grab_release()
            except Exception:  # noqa: BLE001
                pass

    def _pipeline_add_task(self, name):
        try:
            registry = task_registry()
        except Exception:  # noqa: BLE001
            registry = {}
        if name not in registry:
            self._log(f'未知任务：{name}')
            return False
        cfg = self._pipe_cfg()
        order = cfg.setdefault('order', [])
        if name in order:
            self._log(f'任务已经在一条龙列表里：{name}')
            return False
        order.append(name)
        cfg.setdefault('enabled', {})[name] = True
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
        self._rebuild_pipeline_rows()
        self._rebuild_pipeline_cards()
        self._log(f'一条龙：已添加任务 {registry[name].label}')
        return True

    def _pipeline_remove_task(self, name):
        cfg = self._pipe_cfg()
        order = cfg.setdefault('order', [])
        if name not in order:
            return False
        order.remove(name)
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
        self._rebuild_pipeline_rows()
        self._rebuild_pipeline_cards()
        self._log(f'一条龙：已移除任务 {name}')
        return True

    # ── 参数卡片 ──────────────────────────────────────────────────────────
    def _rebuild_pipeline_cards(self):
        if not hasattr(self, '_pipeline_cards_frame'):
            return
        for w in self._pipeline_cards_frame.winfo_children():
            w.destroy()
        self._pipeline_cards = {}
        try:
            registry = task_registry()
        except Exception:  # noqa: BLE001
            registry = {}
        order = [n for n in self._pipe_cfg().get('order', []) if n in registry]
        if not order:
            tk.Label(self._pipeline_cards_frame, text='没有任务配置可显示。', bg=CARD,
                     fg=DIM, font=(FONT, 9)).pack(anchor='w', padx=12, pady=12)
            return
        for name in order:
            self._build_pipeline_card(name, registry[name])

    def _build_pipeline_card(self, name, cls):
        card = tk.Frame(self._pipeline_cards_frame, bg=CARD, highlightbackground=BORDER,
                        highlightthickness=1)
        card.pack(fill='x', padx=8, pady=5)
        hdr = tk.Frame(card, bg=CARD); hdr.pack(fill='x')
        top = tk.Frame(hdr, bg=CARD); top.pack(fill='x', padx=8, pady=(7, 0))
        arrow = tk.Label(top, text='▾' if name in self._expanded_cards else '▸',
                         bg=CARD, fg=DIM, font=(FONT, 10, 'bold'))
        arrow.pack(side='left')
        icon = tk.Label(top, text=TASK_GLYPHS.get(name, '◆'), bg=CARD, fg=BLUE,
                        font=(FONT, 11, 'bold'))
        icon.pack(side='left', padx=(6, 4))
        title = tk.Label(top, text=cls.label, bg=CARD, fg=TEXT, font=(FONT, 10, 'bold'))
        title.pack(side='left')
        tk.Label(top, text=name, bg=CARD, fg=DIM, font=(FONT, 8)).pack(side='left', padx=(6, 0))
        desc = tk.Label(hdr, text=cls.description, bg=CARD, fg=DIM, font=(FONT, 9),
                        anchor='w', justify='left', wraplength=520)
        desc.pack(fill='x', padx=(30, 8), pady=(2, 5))
        for w in (hdr, top, arrow, icon, title, desc):
            w.bind('<Button-1>', lambda e, n=name: self._toggle_pipeline_card(n))

        try:
            cfg = load_task_cfg_for(name, self.config_dir)
        except Exception as e:  # noqa: BLE001
            cfg = {}
            self._log(f'读取任务配置失败 {name}: {e}')
        specs = param_specs_for(name, cfg)
        body = tk.Frame(card, bg=CARD)
        body.columnconfigure(1, weight=1)
        rows = self._build_param_rows(
            body, name, specs, cfg,
            on_change=lambda spec, var, n=name: self._on_param_change(n, spec, var))
        advanced = advanced_param_keys(cfg, specs)
        if advanced:
            tk.Label(body, text='高级参数（直接编辑 YAML）：' + ', '.join(advanced),
                     bg=CARD, fg=DIM, font=(FONT, 8), anchor='w', justify='left',
                     wraplength=520).grid(row=len(specs), column=0, columnspan=3,
                                          sticky='w', padx=10, pady=(4, 8))
        open_now = name in self._expanded_cards
        if open_now:
            body.pack(fill='x', pady=(0, 6))
        self._pipeline_cards[name] = {
            'card': card, 'header': hdr, 'body': body, 'arrow': arrow,
            'rows': rows, 'open': open_now, 'advanced': advanced,
        }

    def _toggle_pipeline_card(self, name):
        info = self._pipeline_cards.get(name)
        if not info:
            return
        info['open'] = not info['open']
        if info['open']:
            self._expanded_cards.add(name)
            info['body'].pack(fill='x', pady=(0, 6))
            info['arrow'].configure(text='▾')
        else:
            self._expanded_cards.discard(name)
            info['body'].pack_forget()
            info['arrow'].configure(text='▸')

    # ── 一条龙配置：新建 / 重命名 / 删除 / 切换 ───────────────────────────
    def _dragon_new_clicked(self):
        suggested = f'配置{len(self._dragon.get("configs", {})) + 1}'
        name = simpledialog.askstring('新建配置', '配置名：', initialvalue=suggested,
                                      parent=self.master)
        if not name:
            return
        self._dragon_new(name)

    def _dragon_new(self, name):
        try:
            dragon_new_config(self._dragon, name, copy_from=self._pipeline_cfg)
        except Exception as e:  # noqa: BLE001
            self._log(f'新建配置失败：{e}')
            return False
        self._pipeline_cfg = str(name).strip()
        self._dragon['current'] = self._pipeline_cfg
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
        self._expanded_cards.clear()
        self._refresh_pipeline_all()
        self._log(f'一条龙：已新建配置「{self._pipeline_cfg}」')
        return True

    def _dragon_rename_clicked(self):
        new = simpledialog.askstring('重命名配置', '新名字：', initialvalue=self._pipeline_cfg,
                                     parent=self.master)
        if not new:
            return
        self._dragon_rename(new)

    def _dragon_rename(self, new):
        old = self._pipeline_cfg
        try:
            dragon_rename_config(self._dragon, old, new)
        except Exception as e:  # noqa: BLE001
            self._log(f'重命名失败：{e}')
            return False
        self._pipeline_cfg = str(new).strip()
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
        self._refresh_pipeline_all()
        self._log(f'一条龙：配置「{old}」改名为「{self._pipeline_cfg}」')
        return True

    def _dragon_delete_clicked(self):
        if len(self._dragon.get('configs', {})) <= 1:
            self._log('一条龙：至少要保留一个配置')
            return
        if not messagebox.askyesno('删除配置', f'删除一条龙配置「{self._pipeline_cfg}」？',
                                   parent=self.master):
            return
        self._dragon_delete()

    def _dragon_delete(self):
        old = self._pipeline_cfg
        try:
            dragon_delete_config(self._dragon, old)
        except Exception as e:  # noqa: BLE001
            self._log(f'删除配置失败：{e}')
            return False
        self._pipeline_cfg = self._dragon.get('current') or next(iter(self._dragon['configs']))
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
        self._expanded_cards.clear()
        self._refresh_pipeline_all()
        self._log(f'一条龙：已删除配置「{old}」')
        return True

    def _on_dragon_config_change(self, _event=None):
        name = self.var_dragon_cfg.get()
        if name == self._pipeline_cfg or name not in self._dragon.get('configs', {}):
            return
        self._pipeline_cfg = name
        self._dragon['current'] = name
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
        self._expanded_cards.clear()
        self._rebuild_pipeline_rows()
        self._rebuild_pipeline_cards()
        self._log(f'一条龙：切换到配置「{name}」')

    # ── ▶ 运行：按顺序把启用任务各跑一次 ─────────────────────────────────
    def _pipeline_enabled_names(self):
        cfg = self._pipe_cfg()
        enabled = cfg.get('enabled', {}) or {}
        try:
            known = set(task_registry())
        except Exception:  # noqa: BLE001
            known = set()
        return [n for n in cfg.get('order', []) if n in known and bool(enabled.get(n, False))]

    def _run_pipeline(self):
        """▶ 运行：按当前配置的顺序，把启用的任务各跑一次（提交给 TaskCoordinator）。"""
        names = self._pipeline_enabled_names()
        if not names:
            self._log('一条龙：当前配置里没有启用的任务')
            return False
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
        self._log('一条龙开始：' + ' → '.join(names))
        coord = getattr(self, 'coordinator', None)
        if coord is None:
            self._log('一条龙失败: 任务协调器不可用')
            return False
        if getattr(coord, 'resident', False):
            # 一条龙与常驻托管互斥（全进程同一时间只允许一个活动任务）
            self._log('一条龙：先停掉当前托管')
            self._stop_manage()
        if getattr(self, 'btn_start', None) is not None:
            try:
                self.btn_start.set_enabled(False)
                self.btn_stop.set_enabled(True)
            except Exception:  # noqa: BLE001
                pass
        jid = coord.run_pipeline(names, source='pipeline')
        if jid is None:
            self._log(f"一条龙无法启动：{coord.last_error or '被拒绝'}")
            self._pipeline_done()
            return False
        self._pipeline_thread = None
        return True

    def _pipeline_done(self):
        coord = getattr(self, 'coordinator', None)
        resident = bool(getattr(coord, 'resident', False)) if coord is not None else False
        if not resident:
            try:
                self.btn_start.set_enabled(True)
                self.btn_stop.set_enabled(False)
            except Exception:  # noqa: BLE001
                pass

    # ══ 独立任务：每任务「配置」弹窗 ═══════════════════════════════════════
    def _open_task_config_dialog(self, name=None):
        """打开某个任务的参数配置弹窗（独立任务页「配置」按钮 / 列表双击）。"""
        if name is None:
            sel = ()
            if hasattr(self, 'tree'):
                try:
                    sel = self.tree.selection()
                except Exception:  # noqa: BLE001
                    sel = ()
            name = sel[0] if sel else getattr(self, '_task_selected', None)
            if not name:
                self._log('先点一下任务卡片选中它，再点「配置」')
                return None
        try:
            registry = task_registry()
        except Exception:  # noqa: BLE001
            registry = {}
        cls = registry.get(name)
        if cls is None:
            self._log(f'未知任务：{name}')
            return None
        old = getattr(self, '_task_dialog', None)
        if old is not None:
            try:
                old.destroy()
            except Exception:  # noqa: BLE001
                pass
        dlg = tk.Toplevel(self.master)
        dlg.title(f'{cls.label} · 参数配置（{name}）')
        dlg.configure(bg=BG)
        dlg.geometry('640x600')
        try:
            dlg.transient(self.master)
        except Exception:  # noqa: BLE001
            pass
        self._task_dialog = dlg
        tk.Label(dlg, text=f'{cls.label}  ({name})', bg=BG, fg=TEXT,
                 font=(FONT, 13, 'bold')).pack(anchor='w', padx=16, pady=(14, 2))
        tk.Label(dlg, text=cls.description, bg=BG, fg=DIM, font=(FONT, 9),
                 wraplength=580, justify='left').pack(anchor='w', padx=16, pady=(0, 8))
        try:
            cfg = load_task_cfg_for(name, self.config_dir)
        except Exception:  # noqa: BLE001
            cfg = {}
        specs = param_specs_for(name, cfg)
        mid = tk.Frame(dlg, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        mid.pack(fill='both', expand=True, padx=16, pady=(0, 8))
        body = tk.Frame(mid, bg=CARD)
        body.pack(fill='both', expand=True, padx=4, pady=6)
        body.columnconfigure(1, weight=1)
        rows = self._build_param_rows(body, name, specs, cfg, on_change=None)
        advanced = advanced_param_keys(cfg, specs)
        if advanced:
            tk.Label(body, text='高级参数（直接编辑 YAML）：' + ', '.join(advanced),
                     bg=CARD, fg=DIM, font=(FONT, 8), anchor='w', justify='left',
                     wraplength=560).grid(row=len(specs), column=0, columnspan=3,
                                          sticky='w', padx=10, pady=(4, 8))
        foot = tk.Frame(dlg, bg=BG); foot.pack(fill='x', padx=16, pady=(0, 12))
        self._btn(foot, text='保存', command=self._save_task_dialog, bg=BLUE, fg='white',
                  hover='#669dff', active=BLUE, radius=10, padx=18, pady=7).pack(side='right')
        self._btn(foot, text='关闭', command=dlg.destroy, bg=CARD2, fg=TEXT,
                  hover='#e6e9f0', active=BLUE, radius=10, padx=14, pady=7).pack(
            side='right', padx=(0, 8))
        try:
            shown = os.path.relpath(task_cfg_path(name, self.config_dir), ROOT)
        except Exception:  # noqa: BLE001
            shown = task_cfg_path(name, self.config_dir)
        tk.Label(foot, text=f'写回 {shown}', bg=BG, fg=DIM, font=(FONT, 8)).pack(side='left')
        self._task_dialog_state = {'name': name, 'rows': rows, 'window': dlg,
                                   'specs': specs, 'advanced': advanced}
        return dlg

    def _save_task_dialog(self):
        state = getattr(self, '_task_dialog_state', None)
        if not state:
            return False
        name = state['name']
        try:
            values = self._collect_param_rows(state['rows'])
            self._apply_task_params(name, values, rebuild=True)
        except Exception as e:  # noqa: BLE001
            self._log(f'保存任务配置失败 {name}: {e}')
            try:
                messagebox.showerror('参数格式不对', str(e),
                                     parent=self._task_dialog or self.master)
            except Exception:  # noqa: BLE001
                pass
            return False
        return True

    def _build_settings(self, p):
        head = self._section(p, '界面', '白色主题')
        row = tk.Frame(head, bg=CARD); row.pack(anchor='w', pady=8)
        self._label(row, '窗口样式', 10, DIM).pack(side='left')
        self._label(row, '  极简风格  ', 10, TEXT).pack(side='left', padx=8)

        # 透明叠加层开关（游戏里的状态 HUD）
        self.var_overlay = tk.BooleanVar(value=True)
        row2 = tk.Frame(head, bg=CARD); row2.pack(anchor='w', pady=(0, 8))
        self._label(row2, '游戏内叠加层（透明 HUD）', 10, TEXT).pack(side='left')
        tk.Checkbutton(row2, text='开启', variable=self.var_overlay,
                       command=self._toggle_overlay,
                       bg=CARD, fg=TEXT, activebackground=CARD,
                       selectcolor=CARD, font=(FONT, 9)).pack(side='left', padx=12)

        # ── 通知 ─────────────────────────────────────────────────────────
        app_cfg = load_app_cfg(self.config_dir)
        head_notify = self._section(p, '通知', '结果提醒（当前版本没有系统通知，先写运行日志）', top=14)
        nrow = tk.Frame(head_notify, bg=CARD); nrow.pack(anchor='w', padx=18, pady=(6, 2))
        self.var_notify_enabled = tk.BooleanVar(
            value=bool(cfg_get(app_cfg, 'notify.enabled', False)))
        self.chk_notify = tk.Checkbutton(nrow, text='开启通知', variable=self.var_notify_enabled,
                                         command=self._save_notify_setting, bg=CARD, fg=TEXT,
                                         activebackground=CARD, selectcolor=CARD, font=(FONT, 9))
        self.chk_notify.pack(side='left')
        self._label(head_notify,
                    '提示：开启后，「实时触发」命中、一条龙结束等事件会写一条「通知：…」到运行日志；'
                    '系统级通知（Windows 气泡）暂未接入。', 9, DIM,
                    wraplength=980, justify='left').pack(anchor='w', padx=18, pady=(0, 10))

        # ── 快捷键（只改配置，热键注册已有）────────────────────────────────
        head_hk = self._section(p, '快捷键',
                                '写进 configs/app.yaml 的 hotkey.start / stop / pause / screenshot；重启托管后生效',
                                top=14)
        hk_row = tk.Frame(head_hk, bg=CARD); hk_row.pack(fill='x', padx=18, pady=(6, 8))
        self._hotkey_vars = {}
        hk_cfg = app_cfg.get('hotkey') if isinstance(app_cfg.get('hotkey'), dict) else {}
        for key, label in HOTKEY_FIELDS:
            self._label(hk_row, label, 9, DIM).pack(side='left')
            var = tk.StringVar(value=str(hk_cfg.get(key, HOTKEY_DEFAULTS.get(key, ''))
                                         or HOTKEY_DEFAULTS.get(key, '')))
            ttk.Entry(hk_row, textvariable=var, width=15).pack(side='left', padx=(4, 14))
            self._hotkey_vars[key] = var
        self.var_hk_start = self._hotkey_vars['start']
        self.var_hk_stop = self._hotkey_vars['stop']
        self.var_hk_pause = self._hotkey_vars['pause']
        self.var_hk_screenshot = self._hotkey_vars['screenshot']
        self._btn(hk_row, text='保存快捷键', command=self._save_hotkeys, bg=CARD2, fg=TEXT,
                  hover='#e6e9f0', active=BLUE, radius=10, padx=12, pady=6).pack(side='left')
        self._label(head_hk, '只改配置，不重新注册热键；下次点「开始托管」时会按新值注册。',
                    9, DIM).pack(anchor='w', padx=18, pady=(0, 10))

        head2 = self._section(p, '路径', '配置文件位置', top=14)
        self._label(head2, '配置目录：configs', 10, DIM).pack(anchor='w', pady=(2, 4))
        self._label(head2, '日志目录：logs', 10, DIM).pack(anchor='w', pady=(0, 8))
        self._btn(head2, text='打开配置目录', command=lambda: _open(self.config_dir)).pack(anchor='w')

    def _save_notify_setting(self):
        try:
            data = load_app_cfg(self.config_dir)
            cfg_set(data, 'notify.enabled', bool(self.var_notify_enabled.get()))
            save_app_cfg(data, self.config_dir)
            self._log(f'通知：{"开启" if self.var_notify_enabled.get() else "关闭"}（当前版本只写运行日志）')
        except Exception as e:  # noqa: BLE001
            self._log(f'保存通知开关失败: {e}')

    def _notify(self, message):
        """通知入口：当前版本只写运行日志（开关在设置页）。返回是否输出了通知。"""
        try:
            enabled = bool(self.var_notify_enabled.get())
        except Exception:  # noqa: BLE001
            enabled = False
        if not enabled:
            return False
        self._log(f'通知：{message}')
        return True

    def _save_hotkeys(self):
        values = {}
        for key, _label in HOTKEY_FIELDS:
            var = self._hotkey_vars.get(key) if hasattr(self, '_hotkey_vars') else None
            text = str(var.get()).strip() if var is not None else ''
            if not text:
                self._log(f'快捷键 {key} 不能为空')
                return False
            values[key] = text
        try:
            data = load_app_cfg(self.config_dir)
            hk = data.get('hotkey')
            if not isinstance(hk, dict):
                hk = {}
                data['hotkey'] = hk
            hk.update(values)
            hk.setdefault('enabled', True)
            save_app_cfg(data, self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'保存快捷键失败: {e}')
            return False
        self._log('快捷键已保存（重启托管后生效）：' + ' / '.join(f'{k}={v}' for k, v in values.items()))
        try:
            if hasattr(self, 'lbl_hotkey_strip'):
                self.lbl_hotkey_strip.configure(text=self._hotkey_strip_text())
        except Exception:  # noqa: BLE001
            pass
        return True

    def _toggle_overlay(self):
        ov = getattr(self, '_overlay', None)
        if ov is None:
            self._log('叠加层还没挂上（启动游戏后自动挂）')
            return
        on = bool(self.var_overlay.get())
        ov.set_visible(on)
        self._log(f'游戏内叠加层：{"开启" if on else "关闭"}')

    def _simple_page(self, p, title, subtitle, actions):
        head = tk.Frame(p, bg=BG); head.pack(fill='x', padx=24, pady=(20, 12))
        self._label(head, title, 16, TEXT, bold=True).pack(anchor='w')
        self._label(head, subtitle, 10, DIM).pack(anchor='w', pady=(3, 0))
        body = tk.Frame(p, bg=CARD); body.pack(fill='x', padx=24, pady=(0, 12))
        row = tk.Frame(body, bg=CARD); row.pack(fill='x', padx=18, pady=18)
        for text, fn in actions:
            self._btn(row, text=text, command=fn).pack(side='left', padx=(0, 9))

    def _section(self, p, title, subtitle='', top=0):
        head = tk.Frame(p, bg=BG); head.pack(fill='x', padx=24, pady=(20 if not top else top, 0))
        self._label(head, title, 16, TEXT, bold=True).pack(anchor='w')
        if subtitle:
            self._label(head, subtitle, 10, DIM).pack(anchor='w', pady=(3, 0))
        body = tk.Frame(p, bg=CARD); body.pack(fill='x', padx=24, pady=(8, 10))
        return body

    def _open_status(self): self._show_page('status')
    def _open_tools(self): self._show_page('tools')
    def _open_tasks(self): self._show_page('tasks')

    def _choose_game(self):
        from tkinter import filedialog
        try:
            init = os.path.dirname(self.ent_game.get().strip()) or 'E:\\'
        except Exception:  # noqa: BLE001
            init = 'E:\\'
        d = filedialog.askdirectory(title='选择游戏目录', parent=self.master,
                                    initialdir=init if os.path.isdir(init) else 'E:\\')
        if d:
            self.ent_game.delete(0, 'end')
            self.ent_game.insert(0, d)
            # 选完路径后自动反选服务器下拉框
            try:
                from bso_gi.servers import server_for_path
                srv = server_for_path(d)
                if srv:
                    self.var_server.set(srv.get('name', ''))
            except Exception:  # noqa: BLE001
                pass

    def _launch_game(self):
        """点一下「启动」直接进游戏：后台线程跑，别卡 GUI。"""
        path = self.ent_game.get().strip()
        # 启动前把启动参数（路径 / 参数 / 自动进入游戏）落到 app.yaml
        auto_enter = bool(self.var_auto_enter.get()) if hasattr(self, 'var_auto_enter') else True
        try:
            data = load_app_cfg(self.config_dir)
            cfg_set(data, 'launch.path', path)
            if hasattr(self, 'var_launch_args'):
                cfg_set(data, 'launch.args', self.var_launch_args.get().strip())
            if hasattr(self, 'var_auto_enter'):
                cfg_set(data, 'launch.auto_enter', auto_enter)
            save_app_cfg(data, self.config_dir)
        except Exception:  # noqa: BLE001
            pass
        self._log(f'请求启动游戏：{path}')
        if getattr(self, '_launching', False):
            self._log('正在启动中，请稍候……')
            return
        self._launching = True

        def work():
            try:
                res = self._cmd_launch_game({'path': path,
                                              'server': self.var_server.get(),
                                              'auto_enter': auto_enter})
                ok = res.get('ok')
                steps = res.get('steps') or []
                for s in steps:
                    self.master.after(0, lambda s=s: self._log(f'  · {s}'))
                if ok:
                    self.master.after(0, lambda: self._log('游戏已启动'))
                    self.master.after(0, self._attach_overlay)
                else:
                    errmsg = str(res.get("error"))
                    self.master.after(0, lambda errmsg=errmsg: self._log(f'启动未完成: {errmsg}'))
            except OSError as e:
                if getattr(e, 'winerror', None) == 740:
                    self.master.after(0, lambda: self._elevate_and_launch(path))
                else:
                    err = str(e)
                    self.master.after(0, lambda err=err: self._log(f'启动失败: {err}'))
            except Exception as e:  # noqa: BLE001
                err = str(e)
                self.master.after(0, lambda err=err: self._log(f'启动失败: {err}'))
            finally:
                self._launching = False

        threading.Thread(target=work, daemon=True).start()

    def _attach_overlay(self):
        """游戏窗口出现后挂上透明 HUD。"""
        try:
            from bso_gi.win32.window import AZUR_PROMILIA, find_game_window
            w = find_game_window(AZUR_PROMILIA)
            if not w:
                self._log('还没找到游戏窗口，叠加层稍后再挂')
                self.master.after(2000, self._attach_overlay)
                return
            if getattr(self, '_overlay', None) is not None:
                return
            from gui_overlay import Overlay
            try:
                from bso_gi.tasks.registry import all_tasks
                import yaml as _yaml
                _labels = []
                for _n, _c in all_tasks().items():
                    _p = os.path.join(ROOT, 'configs', 'tasks', _n + '.yaml')
                    _en = _c.default_enabled
                    if os.path.exists(_p):
                        _d = _yaml.safe_load(open(_p, encoding='utf-8')) or {}
                        if 'enabled' in _d:
                            _en = bool(_d['enabled'])
                    if _en:
                        _labels.append(_c.label)
                _cat = '   '.join(_labels)
            except Exception:  # noqa: BLE001
                _cat = ''
            lines = [
                'BsoGI · 就绪',
                _cat,
                'INF  BsoGI 助手 v1.0 · Beta',
                f'INF  遮罩窗口已启动，游戏大小 {w.client_size[0]}x{w.client_size[1]}，素材缩放 1.00',
                '热键  开始 Ctrl+Alt+F9  /  停止 Ctrl+Alt+F10',
            ]
            self._overlay = Overlay(self.master, w.hwnd, lines)
            self._log(f'叠加层已挂到游戏窗口 0x{w.hwnd:X}')
        except Exception as e:  # noqa: BLE001
            self._log(f'叠加层挂载失败: {e}')

    def _elevate_and_launch(self, path: str):
        """非管理员起不了启动器 → 走 start.bat 自动提权（弹一次 UAC，不弹黑框）。"""
        bat = os.path.join(ROOT, 'start.bat')
        self._log(f'需要管理员权限启动启动器，正在提权：{bat}')
        try:
            # /b = 后台启动；CREATE_NO_WINDOW = 不显示控制台窗口
            subprocess.Popen(
                ['cmd', '/c', 'start', '/b', '', bat], cwd=ROOT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except Exception as e2:  # noqa: BLE001
            self._log(f'提权启动失败: {e2}')

    # Text/日志/任务/状态沿用原逻辑，只换容器和样式
    def _build_status(self, parent):
        head = self._section(parent, '环境检测', '窗口、抓图后端和输入后端', top=18)
        row = tk.Frame(head, bg=CARD); row.pack(fill='x', padx=18, pady=(0, 12))
        self._label(row, '抓图:', 10, DIM).pack(side='left')
        self.var_capture = tk.StringVar(value='auto')
        cb = ttk.Combobox(row, textvariable=self.var_capture, width=15, state='readonly',
                          values=['auto', 'bitblt', 'printwindow', 'dxgi', 'mss'])
        cb.pack(side='left', padx=6)
        self._label(row, '输入:', 10, DIM).pack(side='left', padx=(18, 0))
        self.var_input = tk.StringVar(value='auto')
        ttk.Combobox(row, textvariable=self.var_input, width=15, state='readonly',
                     values=['auto', 'postmessage', 'sendinput', 'gamepad']).pack(side='left', padx=6)
        self._btn(row, text='重新检测窗口', command=self._refresh_status, padx=12, pady=6).pack(side='left', padx=(16, 0))
        self.txt_status = self._text(parent, height=18, state='disabled'); self.txt_status.pack(fill='both', expand=True, padx=24)
        row2 = tk.Frame(parent, bg=BG); row2.pack(fill='x', padx=24, pady=10)
        self._btn(row2, text='① 体检', command=self._run_doctor).pack(side='left')
        self._btn(row2, text='② 验证输入', command=self._run_probe).pack(side='left', padx=6)
        self._btn(row2, text='③ 抓图', command=self._screenshot).pack(side='left')

    def _text(self, parent, height=10, **kw):
        t = tk.Text(parent, height=height, wrap='word', font=('Consolas', 10), relief='flat',
                    bg=CARD, fg=TEXT, insertbackground=TEXT, padx=12, pady=10, **kw)
        t.tag_configure('ok', foreground=GREEN); t.tag_configure('err', foreground='#ff8a80')
        return t

    # ══ 独立任务：卡片列表（图标徽章 + 标题 + 说明 + 启用开关 + ▶ 启动 + 箭头展开配置）══
    def _build_tasks(self, parent):
        head = tk.Frame(parent, bg=BG); head.pack(fill='x', padx=24, pady=(18, 4))
        self._label(head, '独立任务', 16, TEXT, bold=True).pack(anchor='w')
        self._label(head, '每张卡片可单独启用 / 立即启动；点右侧箭头展开「配置」打开参数弹窗；'
                           '启用状态写回 configs/tasks/<name>.yaml', 10, DIM).pack(anchor='w', pady=(3, 0))

        # 兼容旧接口：Treeview 只作为数据 / 选中态的隐藏后备，不再显示在页面上
        cols = ('label', 'enabled', 'state', 'next', 'count', 'last')
        self.tree = ttk.Treeview(parent, columns=cols, show='headings', height=8)
        for c, t, w in (('label', '任务', 180), ('enabled', '启用', 60), ('state', '状态', 70),
                        ('next', '下次', 80), ('count', '已跑', 50), ('last', '上次结果', 360)):
            self.tree.heading(c, text=t); self.tree.column(c, width=w, anchor='w')
        # 故意不 pack：页面上显示的是卡片列表，不是表格

        pane = ttk.PanedWindow(parent, orient='vertical')
        pane.pack(fill='both', expand=True, padx=24, pady=(6, 0))
        cards_wrap = tk.Frame(pane, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        pane.add(cards_wrap, weight=3)
        self._task_cards_canvas, self._task_cards_frame = self._scroll_area(cards_wrap, bg=CARD)
        hist = tk.LabelFrame(pane, text='运行记录', bg=CARD, fg=DIM, bd=0)
        pane.add(hist, weight=2)
        self.txt_hist = self._text(hist, height=6)
        hs = ttk.Scrollbar(hist, orient='vertical', command=self.txt_hist.yview)
        self.txt_hist.configure(yscrollcommand=hs.set)
        self.txt_hist.pack(side='left', fill='both', expand=True); hs.pack(side='right', fill='y')

        row = tk.Frame(parent, bg=BG); row.pack(fill='x', padx=24, pady=10)
        self._task_buttons = {}
        for text, fn in [('启用/禁用', self._toggle_task), ('立即跑一次', self._run_task_now),
                         ('配置', self._open_task_config_dialog),
                         ('刷新', self._reload_tasks),
                         ('刷新记录', self._refresh_history), ('生成桌面快捷方式', self._make_shortcut)]:
            b = self._btn(row, text=text, command=fn, padx=11, pady=6)
            b.pack(side='left', padx=(0, 6))
            self._task_buttons[text] = b
        # 启动时就把卡片列表填上
        try:
            self._reload_tasks()
        except Exception as e:  # noqa: BLE001
            self._log(f'任务列表加载失败: {e}')
        # 启动后也把游戏内叠加层挂上（不用等「启动游戏」）
        try:
            self.master.after(1500, self._attach_overlay)
        except Exception:  # noqa: BLE001
            pass

    def _task_enabled_from_cfg(self, name, cls=None):
        """卡片 / 列表显示用：读 configs/tasks/<name>.yaml 的 enabled（优先于 default_enabled）。"""
        try:
            cfg = load_task_cfg_for(name, self.config_dir)
        except Exception:  # noqa: BLE001
            cfg = {}
        if 'enabled' in cfg:
            return bool(cfg['enabled'])
        if cls is None:
            cls = task_registry().get(name)
        return bool(getattr(cls, 'default_enabled', False)) if cls else False

    def _build_task_badge(self, parent, label, color):
        """首字圆形徽章：圆底 + 任务标题第一个字。"""
        c = tk.Canvas(parent, width=40, height=40, bg=CARD, highlightthickness=0, bd=0)
        c.create_oval(2, 2, 38, 38, fill=color, outline='')
        ch = (str(label or '?').strip() or '?')[:1]
        c.create_text(20, 20, text=ch, fill='white', font=(FONT, 13, 'bold'))
        return c

    def _rebuild_task_cards(self, registry=None):
        """重建独立任务页的卡片列表（任务顺序 = 注册表顺序）。"""
        frame = getattr(self, '_task_cards_frame', None)
        if frame is None:
            return
        for w in frame.winfo_children():
            w.destroy()
        self._task_cards = {}
        if registry is None:
            try:
                registry = task_registry()
            except Exception:  # noqa: BLE001
                registry = {}
        if not registry:
            tk.Label(frame, text='没有加载到任务。', bg=CARD, fg=DIM,
                     font=(FONT, 9)).pack(anchor='w', padx=12, pady=12)
            return
        for i, (name, cls) in enumerate(registry.items()):
            self._build_task_card(name, cls, i)
        self._update_task_selection()

    def _build_task_card(self, name, cls, index):
        color = TASK_BADGE_COLORS[index % len(TASK_BADGE_COLORS)]
        card = tk.Frame(self._task_cards_frame, bg=CARD, highlightbackground=BORDER,
                        highlightthickness=1)
        card.pack(fill='x', padx=6, pady=5)
        top = tk.Frame(card, bg=CARD); top.pack(fill='x', padx=10, pady=8)
        badge = self._build_task_badge(top, cls.label, color)
        badge.pack(side='left', padx=(0, 10))
        mid = tk.Frame(top, bg=CARD); mid.pack(side='left', fill='x', expand=True)
        title_row = tk.Frame(mid, bg=CARD); title_row.pack(fill='x')
        title = tk.Label(title_row, text=cls.label, bg=CARD, fg=TEXT,
                         font=(FONT, 11, 'bold'), anchor='w')
        title.pack(side='left')
        tk.Label(title_row, text=name, bg=CARD, fg=DIM, font=(FONT, 8)).pack(
            side='left', padx=(8, 0))
        desc = tk.Label(mid, text=cls.description, bg=CARD, fg=DIM, font=(FONT, 9),
                        anchor='w')
        desc.pack(fill='x', pady=(1, 0))

        right = tk.Frame(top, bg=CARD); right.pack(side='right')
        enabled = self._task_enabled_from_cfg(name, cls)
        var = tk.BooleanVar(value=enabled)
        chk = tk.Checkbutton(right, text='启用', variable=var, bg=CARD, fg=TEXT,
                             activebackground=CARD, selectcolor=CARD, font=(FONT, 9),
                             command=lambda n=name, v=var: self._set_task_enabled(n, v.get()))
        chk.pack(side='left', padx=(0, 6))
        run_btn = self._btn(right, text='▶ 启动', command=lambda n=name: self._run_task_now(n),
                            bg=BLUE, fg='white', hover='#669dff', active=BLUE,
                            radius=10, padx=12, pady=6)
        run_btn.pack(side='left', padx=(0, 4))
        open_now = name in self._task_cards_expanded
        arrow = self._btn(right, text='▾' if open_now else '▸',
                          command=lambda n=name: self._toggle_task_card(n),
                          bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE,
                          radius=10, padx=8, pady=6)
        arrow.pack(side='left')

        body = tk.Frame(card, bg=CARD)
        line = tk.Frame(body, bg=CARD); line.pack(fill='x', padx=10, pady=(0, 8))
        cfg_btn = self._btn(line, text='⚙ 配置',
                            command=lambda n=name: self._open_task_config_dialog(n),
                            bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE,
                            radius=10, padx=12, pady=6)
        cfg_btn.pack(side='left')
        tk.Label(line, text=f'参数保存在 configs/tasks/{name}.yaml，'
                            '也可以点卡片上的「启用」开关直接启用 / 停用',
                 bg=CARD, fg=DIM, font=(FONT, 8)).pack(side='left', padx=(10, 0))
        if open_now:
            body.pack(fill='x')

        # 点卡片任意位置 = 选中（底部「启用/禁用」「立即跑一次」「配置」对选中任务生效）
        for w in (card, top, badge, mid, title_row, title, desc, right):
            w.bind('<Button-1>', lambda e, n=name: self._select_task(n), add='+')
        self._task_cards[name] = {
            'card': card, 'top': top, 'badge': badge, 'title': title, 'desc': desc,
            'var': var, 'check': chk, 'run_btn': run_btn, 'arrow': arrow,
            'body': body, 'config_btn': cfg_btn, 'open': open_now, 'name': name,
        }

    def _select_task(self, name):
        if name not in getattr(self, '_task_cards', {}):
            return
        self._task_selected = name
        try:
            self.tree.selection_set(name)
        except Exception:  # noqa: BLE001
            pass
        self._update_task_selection()

    def _update_task_selection(self):
        for name, info in getattr(self, '_task_cards', {}).items():
            try:
                info['card'].configure(
                    highlightbackground=BLUE if name == self._task_selected else BORDER,
                    highlightthickness=2 if name == self._task_selected else 1)
            except Exception:  # noqa: BLE001
                pass

    def _toggle_task_card(self, name):
        info = self._task_cards.get(name)
        if not info:
            return
        info['open'] = not info['open']
        if info['open']:
            self._task_cards_expanded.add(name)
            info['body'].pack(fill='x')
            try:
                info['arrow'].configure(text='▾')
            except Exception:  # noqa: BLE001
                pass
        else:
            self._task_cards_expanded.discard(name)
            info['body'].pack_forget()
            try:
                info['arrow'].configure(text='▸')
            except Exception:  # noqa: BLE001
                pass

    def _set_task_enabled(self, name, value):
        """卡片开关 / 底部「启用/禁用」共用：写回 configs/tasks/<name>.yaml 并同步各处显示。"""
        value = bool(value)
        try:
            d = load_task_cfg_for(name, self.config_dir)
            d['enabled'] = value
            save_task_cfg_for(name, d, self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'写配置失败: {e}')
            return False
        self._sync_task_enabled(name, value)
        try:
            cls = task_registry().get(name)
            label = getattr(cls, 'label', name)
            self._log(f"{label} → {'启用' if value else '停用'}")
        except Exception:  # noqa: BLE001
            pass
        # 一条龙右栏的参数卡片也同步显示 enabled
        if hasattr(self, '_pipeline_cards_frame'):
            try:
                self._rebuild_pipeline_cards()
            except Exception:  # noqa: BLE001
                pass
        return True

    def _sync_task_enabled(self, name, value):
        """不碰 YAML，只把隐藏 Treeview / 卡片开关同步成 value。"""
        value = bool(value)
        try:
            vals = list(self.tree.item(name, 'values'))
            if len(vals) > 1:
                vals[1] = '是' if value else '否'
                self.tree.item(name, values=vals)
        except Exception:  # noqa: BLE001
            pass
        info = getattr(self, '_task_cards', {}).get(name)
        if info is not None:
            try:
                if bool(info['var'].get()) != value:
                    info['var'].set(value)
            except Exception:  # noqa: BLE001
                pass

    def _build_log(self, parent):
        head = self._section(parent, '运行日志', '实时输出', top=18)
        self.txt_log = self._text(head, height=20); self.txt_log.pack(fill='both', expand=True, padx=18, pady=(0, 12))
        row = tk.Frame(parent, bg=BG); row.pack(fill='x', padx=24, pady=10)
        self._btn(row, text='清空', command=lambda: self.txt_log.delete('1.0', 'end')).pack(side='left')
        self._btn(row, text='打开日志目录', command=lambda: _open(os.path.join(ROOT, 'logs'))).pack(side='left', padx=6)

    def _build_tools(self, parent):
        sections = [
            ('资源采集', [('抓底图', self._collect), ('量坐标', self._measure), ('找候选', self._suggest),
                       ('打开 _raw', lambda: _open(os.path.join(ROOT, 'templates', '_raw')))]),
            ('模板与配置', [('采集进度', self._tpl_list), ('任务就绪度', self._readiness), ('核对配置', self._check_config),
                        ('运行记录', self._show_session), ('打开模板目录', lambda: _open(os.path.join(ROOT, 'templates'))),
                        ('打开配置目录', lambda: _open(os.path.join(ROOT, 'configs')))]),
            ('标定与自测', [('窗口标定', lambda: self._run_tool('calibrate.py')), ('战斗标定', lambda: self._run_tool('combat_calib.py')),
                        ('战斗自动分析', lambda: self._run_tool('analyze_combat.py')), ('离线自测', self._selftest),
                        ('靶机试跑', lambda: self._run_tool('dry_run.py')), ('扫 Python', self._find_python)]),
            ('录制与回放', [('开始录制', self._record), ('回放最近一次', self._replay_latest)]),
        ]
        for i, (title, actions) in enumerate(sections):
            head = self._section(parent, title, top=14 if i == 0 else 6)
            row = tk.Frame(head, bg=CARD); row.pack(fill='x', padx=18, pady=12)
            for text, fn in actions:
                self._btn(row, text=text, command=fn, padx=10, pady=6).pack(side='left', padx=(0, 6))
        out = tk.LabelFrame(parent, text='输出', bg=CARD, fg=DIM, bd=0); out.pack(fill='both', expand=True, padx=24, pady=(6, 10))
        self.txt_tool = self._text(out, height=8); self.txt_tool.pack(fill='both', expand=True, padx=10, pady=8)

    # 其余动作复制原有实现，保留命令通道
    # @@ORIGINAL_METHODS@@
    def _poll_cmd_placeholder(self):
        try:
            import json
            cmd_path = os.path.join(ROOT, 'logs', 'gui_cmd.json'); res_path = os.path.join(ROOT, 'logs', 'gui_result.json')
            if os.path.exists(cmd_path):
                cmd = json.load(open(cmd_path, encoding='utf-8'))
                cid = str(cmd.get('id', ''))
                if cid and cid != getattr(self, '_last_cmd_id', ''):
                    self._last_cmd_id = cid
                    self._handle_cmd(cid, cmd.get('action', ''), cmd.get('args', {}) or {}, res_path)
        except Exception as e:
            self._log(f'cmd 轮询异常: {e}')
        self.after(500, self._poll_cmd)

        # 原实现从备份模块挂载（见下方 monkey patch），这里只保留入口
        return {'id': args.get('id', ''), 'ok': False, 'error': 'launcher module missing'}

    def _log(self, msg): self.log_q.put(f'{time.strftime("%H:%M:%S")}  {msg}')

    def _drain_log(self):
        while True:
            try: msg = self.log_q.get_nowait()
            except queue.Empty: break
            self.txt_log.insert('end', msg + '\n'); self.txt_log.see('end')
        self.after(150, self._drain_log)

    def _refresh_status(self):
        def work():
            try:
                from bso_gi.win32.window import AZUR_PROMILIA, find_game_window, list_candidate_windows
                wins = list_candidate_windows(AZUR_PROMILIA); game = find_game_window(AZUR_PROMILIA)
                lines = [f'已锁定: {game.exe_name}  {game.client_size[0]}x{game.client_size[1]}  pid={game.pid}  得分={game.score:.0f}' if game else f'未找到游戏窗口（候选 {len(wins)} 个）', '', '候选窗口:']
                for w in wins[:6]: lines.append(f'  [{w.score:5.1f}] {w.exe_name:<22} {w.client_size[0]}x{w.client_size[1]:<5} {w.title[:44]}')
            except Exception as e:  # noqa: BLE001
                lines = [f'状态检测失败: {e}']
            head = lines[0]

            def apply():
                # Tk 只能在主线程里改控件
                try:
                    self.lbl_window.configure(text=head)
                    self._set_status('\n'.join(lines))
                except Exception:  # noqa: BLE001
                    pass

            try:
                self.master.after(0, apply)
            except Exception:  # noqa: BLE001  窗口已销毁
                pass

        threading.Thread(target=work, daemon=True).start()
        try:
            self._reload_tasks()
        except Exception:  # noqa: BLE001
            pass

    def _set_status(self, text):
        self.txt_status.configure(state='normal'); self.txt_status.delete('1.0', 'end'); self.txt_status.insert('1.0', text); self.txt_status.configure(state='disabled')

    def _reload_tasks(self):
        """刷新独立任务：隐藏 Treeview（兼容）+ 卡片列表。enabled 读 YAML，读不到才退回 default_enabled。"""
        try:
            for iid in self.tree.get_children():
                self.tree.delete(iid)
        except Exception:  # noqa: BLE001
            pass
        try:
            registry = task_registry()
        except Exception as e:  # noqa: BLE001
            self._log(f'任务加载失败: {e}')
            registry = {}
        for name, cls in registry.items():
            enabled = self._task_enabled_from_cfg(name, cls)
            try:
                self.tree.insert('', 'end', iid=name, values=(
                    cls.label, '是' if enabled else '否', '就绪', '-', 0, cls.description[:90]))
            except Exception:  # noqa: BLE001
                pass
        try:
            if self._task_selected and self.tree.exists(self._task_selected):
                self.tree.selection_set(self._task_selected)
        except Exception:  # noqa: BLE001
            pass
        self._rebuild_task_cards(registry)

    def _refresh_history(self):
        try:
            from bso_gi.session import SessionStore
            s = SessionStore(); s.load_today(); self.txt_hist.delete('1.0', 'end'); self.txt_hist.insert('end', s.render_summary() + '\n\n最近：\n' + s.render(8))
        except Exception as e:
            if hasattr(self, 'txt_hist'): self.txt_hist.delete('1.0', 'end'); self.txt_hist.insert('end', f'读取运行记录失败: {e}')

    def _run_tool(self, script, *args):
        def work():
            path = os.path.join(TOOLS, script); cmd = [sys.executable, path, *args]
            self._log('$ ' + ' '.join(cmd))
            try:
                p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True,
                                     encoding='utf-8', errors='replace',
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                for line in p.stdout:
                    try:
                        self.master.after(0, lambda line=line: (self.txt_tool.insert('end', line), self.txt_tool.see('end')))
                    except Exception:  # noqa: BLE001  窗口已销毁
                        break
                p.wait(); self._log(f'{script} 结束 code={p.returncode}')
            except Exception as e: self._log(f'{script} 失败: {e}')
        threading.Thread(target=work, daemon=True).start()

    def _run_doctor(self): self._run_tool('doctor.py')
    def _run_probe(self): self._run_tool('probe.py')
    def _screenshot(self): self._run_tool('screenshot.py')
    def _collect(self): self._run_tool('collect.py', self.ent_set.get().strip() if hasattr(self, 'ent_set') else 'main_hud')
    def _measure(self): self._run_tool('measure.py')
    def _suggest(self): self._run_tool('suggest.py')
    def _tpl_list(self): self._run_tool('tpl_list.py')
    def _readiness(self): self._run_tool('readiness.py')
    def _check_config(self): self._run_tool('check_config.py')
    def _selftest(self): self._run_tool('selftest.py')
    def _find_python(self): self._run_tool('find_python.py')
    def _show_session(self): self._run_tool('session.py')
    def _record(self): self._log('录制请运行 tools/record.py')
    def _replay_latest(self): self._run_tool('replay.py', os.path.join(ROOT, 'logs', 'flow.json'), '--yes')
    def _make_shortcut(self): self._run_tool('make_shortcut.py')
    def _selected_task_name(self):
        """当前选中的任务：优先隐藏 Treeview 的选中项（兼容旧调用），再退回卡片选中项。"""
        if hasattr(self, 'tree'):
            try:
                sel = self.tree.selection()
                if sel:
                    self._task_selected = sel[0]
                    return sel[0]
            except Exception:  # noqa: BLE001
                pass
        return getattr(self, '_task_selected', None)

    def _toggle_task(self):
        name = self._selected_task_name()
        if not name:
            self._log('先点一下任务卡片选中它（或直接点卡片上的「启用」开关）')
            return
        cls = task_registry().get(name)
        cur = self._task_enabled_from_cfg(name, cls)
        self._set_task_enabled(name, not cur)

    def _run_task_now(self, name=None):
        """立即跑一次。name 为空时用当前选中的任务（卡片上的「▶ 启动」会直接传 name）。

        统一提交给 TaskCoordinator（全进程唯一运行入口）；正在跑别的任务时会被拒绝并说明原因。
        """
        if name is None:
            name = self._selected_task_name()
        if not name:
            self._log('先选中一个任务（或直接点卡片上的「▶ 启动」）')
            return False
        try:
            cls = task_registry().get(name)
            label = getattr(cls, 'label', None) or name
        except Exception:  # noqa: BLE001
            label = name
        self._log(f'立即运行：{label}')
        try:
            if getattr(self, '_overlay', None) is not None:
                self._overlay.set_lines(['BsoGI · 运行中', f'任务：{label}'])
        except Exception:  # noqa: BLE001
            pass
        # 照旧：没开游戏就先把游戏拉起来，拉起来后再跑这个任务
        try:
            from bso_gi.win32.window import AZUR_PROMILIA, find_game_window
            if find_game_window(AZUR_PROMILIA) is None:
                self._log('没找到游戏窗口 → 先自动拉起游戏')
                self._launch_game()
                try:
                    self.master.after(60000, lambda: self._run_task_now(name))
                except Exception:  # noqa: BLE001
                    pass
                return False
        except Exception:  # noqa: BLE001
            pass
        coord = getattr(self, 'coordinator', None)
        if coord is None:
            self._log('任务协调器不可用')
            return False
        rid = coord.run(name, source='manual')
        if rid is None:
            self._log(f"无法运行：{coord.last_error or '被拒绝'}")
            return False
        self._log(f'已提交：{label}  RunId={rid}')
        return True

    def _start(self):
        ok = self._start_manage()
        try:
            if ok:
                self.btn_start.set_enabled(False); self.btn_stop.set_enabled(True)
        except Exception:  # noqa: BLE001
            pass

    def _stop(self):
        # 停止放到后台线程里做，避免 coordinator.stop() 的等待把界面卡住（表现为“点了没反应”）
        try:
            self._log('停止中…')
        except Exception:  # noqa: BLE001
            pass
        try:
            threading.Thread(target=self._stop_manage, daemon=True).start()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.btn_start.set_enabled(True); self.btn_stop.set_enabled(False)
        except Exception:  # noqa: BLE001
            pass


def _open(path):
    try: os.startfile(path)
    except Exception: pass


def launch() -> int:
    try:
        import ctypes
        try: ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception: ctypes.windll.user32.SetProcessDPIAware()
    except Exception: pass
    root = tk.Tk(); AppFrame(root); root.mainloop(); return 0

if __name__ == '__main__': sys.exit(launch())
