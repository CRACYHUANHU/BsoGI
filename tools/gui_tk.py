"""启动首页：全白色界面（浅色导航、白色内容区、白色卡片）。

页面：启动 / 实时触发 / 独立任务 / 一条龙 / 运行日志 / 环境检测 / 设置 / 开发者（导航最下面）。
其中「一条龙」和「实时触发」的配置读写都在本文件里（纯函数 + Tk 界面）：

- ``configs/onedragon.yaml``：多套「一条龙」配置，每套保存 ``order``（任务顺序）
  与 ``enabled``（每个任务是否启用），当前使用哪套记在 ``current``；
- ``configs/tasks/<name>.yaml``：任务参数（一条龙配置卡片和独立任务「配置」按钮
  都会写回这里）；
- ``configs/triggers*.yaml``：实时触发器清单（GUI 里可勾选启用，写回 ``enabled``）。
"""
from __future__ import annotations
import json, logging, os, queue, re, subprocess, sys, threading, time, tkinter as tk
import urllib.error, urllib.request, webbrowser
from dataclasses import dataclass
from tkinter import messagebox, simpledialog, ttk
from typing import Any, Optional

_SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SOURCE_ROOT not in sys.path:
    sys.path.insert(0, _SOURCE_ROOT)
# 路径解析：源码=仓库根；冻结 exe=exe 同级（可写）+ _MEIPASS（只读资源，启动时只补缺失复制到 exe 同级）
from bso_gi.paths import (  # noqa: E402
    APP_DIR as ROOT,
    BUNDLE_DIR as _BUNDLE_DIR,
    CONFIG_DIR as _CONFIG_DIR,
    LOG_DIR as _LOG_DIR,
    TEMPLATE_DIR as _TEMPLATE_DIR,
    TOOLS_DIR as TOOLS,
    ensure_user_data as _ensure_user_data,
)

try:
    _ensure_user_data()
except Exception:  # noqa: BLE001
    pass
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
try:
    from gui_widgets import RoundButton
except Exception:
    RoundButton = None

# 配置读写统一走 bso_gi.config 的原子写（不再自己写 .tmp 文件）
from bso_gi.config import (
    atomic_write_yaml as _cfg_atomic_write_yaml,
    atomic_write_text as _cfg_atomic_write_text,
    dump_yaml as _cfg_dump_yaml,
    flush_all as _cfg_flush_all,
    read_yaml as _cfg_read_yaml,
)
from bso_gi.tasks.base import ParamSpec  # noqa: E402  任务参数 schema 声明（任务类 param_schema）
# 触发器内核化：数据模型 / 读写 / 执行器都在 bso_gi.tasks.triggers（GUI 只做配置编辑、开关、显示状态）
from bso_gi.tasks.triggers import (
    ACTION_TYPE_LABELS, TRIGGER_STATES, TRIGGER_TYPE_LABELS, TRIGGERS_DEFAULT_TEXT, TriggerEngine,
    action_type_key, action_type_label,
    ensure_triggers_file, load_trigger_entries, load_trigger_items, save_trigger_items,
    set_trigger_enabled, trigger_config_path, trigger_delete_item, trigger_files,
    trigger_record_from_item, trigger_type_key, trigger_type_label, trigger_upsert_item,
    _trigger_name_of,
)
# 一条龙 v2（nav-dev）：读写 / 迁移 / 配置集操作 / resolve_plan 全在 bso_gi.onedragon
from bso_gi.onedragon import OneDragonConfig, OneDragonError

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
CONFIG_DIR = _CONFIG_DIR
DEFAULT_DRAGON_CONFIG = "默认配置"
#: 新建 onedragon.yaml 时的默认任务顺序（registry 里有就按这个排，其余追加在后面）
DEFAULT_PIPELINE_ORDER = ("open_game", "self_check", "claim_rewards", "daily_commission",
                          "home_base", "order_board", "combat", "menu_roundtrip")
#: 内部 / 示例任务，不进默认一条龙（用户仍可在「+ 添加任务」里手动加）
INTERNAL_TASKS = ("bridge", "example")

#: 一条龙 v2「完成后动作」：值 → 下拉显示名（"" 留空 / stop / wait）
DRAGON_AFTER_ACTION_LABELS: dict[str, str] = {
    "": "留空（不做额外动作）",
    "stop": "stop（停常驻 / 清空）",
    "wait": "wait（等当前任务结束）",
}
#: 一条龙 v2「失败策略」：值 → 下拉显示名（continue / stop）
DRAGON_ON_FAILURE_LABELS: dict[str, str] = {
    "continue": "continue（失败继续）",
    "stop": "stop（失败即停）",
}


def dragon_after_action_label(value: Any) -> str:
    v = str(value or "").strip().lower()
    return DRAGON_AFTER_ACTION_LABELS.get(v, DRAGON_AFTER_ACTION_LABELS[""])


def dragon_after_action_value(label: Any) -> str:
    s = str(label or "").strip()
    if s in DRAGON_AFTER_ACTION_LABELS:
        return s
    for key, text in DRAGON_AFTER_ACTION_LABELS.items():
        if text == s:
            return key
    low = s.lower()
    if low.startswith("stop"):
        return "stop"
    if low.startswith("wait"):
        return "wait"
    return ""


def dragon_on_failure_label(value: Any) -> str:
    v = str(value or "continue").strip().lower()
    return DRAGON_ON_FAILURE_LABELS.get(v, DRAGON_ON_FAILURE_LABELS["continue"])


def dragon_on_failure_value(label: Any) -> str:
    s = str(label or "").strip()
    if s in DRAGON_ON_FAILURE_LABELS:
        return s
    for key, text in DRAGON_ON_FAILURE_LABELS.items():
        if text == s:
            return key
    low = s.lower()
    if low.startswith("stop"):
        return "stop"
    if low.startswith("continue"):
        return "continue"
    return "continue"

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


# ── 版本检查（GitHub Releases latest）────────────────────────────────────
APP_UPDATE_API_URL = "https://api.github.com/repos/CRACYHUANHU/BsoGI/releases/latest"


def app_version() -> str:
    """当前版本号：读 bso_gi/__init__.py 的 __version__。"""
    try:
        import bso_gi
        v = str(getattr(bso_gi, "__version__", "") or "").strip()
        return v or "0.1.0"
    except Exception:  # noqa: BLE001
        return "0.1.0"


def _version_parts(version: Any) -> tuple[int, ...]:
    """'v1.2.3-beta' → (1, 2, 3)；非数字段忽略。"""
    text = str(version or "").strip().lstrip("vV")
    parts = [int(x) for x in re.findall(r"\d+", text)]
    return tuple(parts) or (0,)


def is_newer_version(latest: Any, current: Any) -> bool:
    lp, cp = _version_parts(latest), _version_parts(current)
    n = max(len(lp), len(cp))
    return lp + (0,) * (n - len(lp)) > cp + (0,) * (n - len(cp))


def fetch_latest_release(api_url: str = APP_UPDATE_API_URL, timeout: float = 8.0,
                         opener: Any = None) -> dict:
    """请求 GitHub API releases/latest，返回 tag_name / name / html_url（失败抛异常由调用方提示）。"""
    url = str(api_url or APP_UPDATE_API_URL)
    req = urllib.request.Request(url, headers={
        "User-Agent": "BsoGI-Updater",
        "Accept": "application/vnd.github+json",
    })
    fn = opener or urllib.request.urlopen
    resp = fn(req, timeout=float(timeout))
    try:
        raw = resp.read()
    finally:
        close = getattr(resp, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("GitHub API 返回格式不对")
    tag = str(data.get("tag_name") or "").strip()
    name = str(data.get("name") or "").strip()
    html_url = str(data.get("html_url") or "").strip()
    if not tag and not html_url:
        raise ValueError("GitHub 返回里没有版本信息")
    return {"tag_name": tag, "name": name, "html_url": html_url}


def evaluate_update(current: Any, release: dict) -> dict:
    """比较当前版本与 release，返回 {has_update, message, latest, html_url, name}。"""
    release = release if isinstance(release, dict) else {}
    tag = str(release.get("tag_name") or "").strip()
    name = str(release.get("name") or "").strip()
    html_url = str(release.get("html_url") or "").strip()
    latest = tag or name
    cur = str(current or app_version()).strip().lstrip("vV")
    has_new = bool(latest) and is_newer_version(latest, cur)
    msg = (f"发现新版本 {latest}（当前 v{cur}）" if has_new else f"已是最新 v{cur}")
    return {"has_update": has_new, "message": msg, "latest": latest,
            "html_url": html_url, "name": name}


def config_dir_of(config_dir: Optional[str] = None) -> str:
    return os.path.abspath(config_dir or CONFIG_DIR)


def _write_text_atomic(path: str, text: str) -> None:
    """原子写文本（转调 bso_gi.config.atomic_write_text：临时文件 + fsync + os.replace）。"""
    _cfg_atomic_write_text(path, text)


def _read_yaml(path: str, default: Any = None) -> Any:
    """读 YAML（转调 bso_gi.config.read_yaml；读不到 / 坏文件返回 default）。"""
    return _cfg_read_yaml(path, default)


def _dump_yaml(data: Any, header: str = "") -> str:
    """YAML 序列化（转调 bso_gi.config.dump_yaml）。"""
    return _cfg_dump_yaml(data, header)


def _atomic_write_yaml(path: str, data: Any, header: str = "") -> None:
    """原子写 YAML（转调 bso_gi.config.atomic_write_yaml）。"""
    _cfg_atomic_write_yaml(path, data, header=header)


# ── 任务参数控件定义 ──────────────────────────────────────────────────────
# ParamSpec 由任务类在 param_schema 上声明（bso_gi.tasks.base.ParamSpec），
# GUI 只负责按 schema + configs/tasks/<name>.yaml 自动生成参数行。
#: 旧版按任务名写死的参数表已移除（这里留空 dict 仅为兼容旧引用）
TASK_PARAM_SPECS: dict[str, tuple[ParamSpec, ...]] = {}


def _coerce_param_spec(spec: Any) -> Optional[ParamSpec]:
    if isinstance(spec, ParamSpec):
        return spec
    if isinstance(spec, dict) and spec.get("key"):
        try:
            return ParamSpec(
                key=str(spec.get("key")),
                label=str(spec.get("label") or spec.get("key")),
                kind=str(spec.get("kind") or "text"),
                choices=tuple(spec.get("choices") or ()),
                hint=str(spec.get("hint") or ""),
                minimum=spec.get("minimum"),
                maximum=spec.get("maximum"),
                default=spec.get("default"),
            )
        except Exception:  # noqa: BLE001
            return None
    return None


#: 任务卡片上的小图标（纯字符，避免依赖 emoji 字体）
TASK_GLYPHS: dict[str, str] = {
    "open_game": "▶", "self_check": "◎", "menu_roundtrip": "⇄",
    "claim_rewards": "★", "daily_commission": "⚔", "home_base": "⌂",
    "order_board": "☰", "combat": "✦", "bridge": "⇄", "example": "✎",
    "world_route": "◈",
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
    # 任务类自己声明的参数 schema（新增任务只需在类上写 param_schema + 注册一行）
    class_schema = getattr(cls, "param_schema", ()) if cls is not None else ()
    for raw_spec in (class_schema or ()):
        spec = _coerce_param_spec(raw_spec)
        if spec is None or spec.key in seen:
            continue
        specs.append(spec)
        seen.add(spec.key)
    for spec in TASK_PARAM_SPECS.get(name, ()):   # 兼容旧表（当前为空）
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
    _cfg_atomic_write_yaml(task_cfg_path(name, config_dir), data)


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


def _od_task_loader(config_dir: Optional[str] = None):
    """给 OneDragonConfig 用的任务参数加载器：读 config_dir/tasks/<name>.yaml。"""
    def _load(name: str) -> dict:
        return load_task_cfg_for(name, config_dir)

    return _load


def _od_from_dict(data: Any, config_dir: Optional[str] = None):
    """dict → OneDragonConfig（v1 自动迁移；default_order 用默认一条龙顺序）。"""
    return OneDragonConfig.from_dict(
        data if isinstance(data, dict) else None,
        default_order=default_pipeline_order(),
        default_name=DEFAULT_DRAGON_CONFIG,
        task_loader=_od_task_loader(config_dir),
    )


def _od_commit(data: Any, cfg) -> dict:
    """把 OneDragonConfig 的 v2 结果写回调用方手里的 dict（保持旧的就地修改语义）。"""
    new = cfg.to_dict()
    if isinstance(data, dict):
        data.clear()
        data.update(new)
        return data
    return new


def build_default_onedragon(config_dir: Optional[str] = None) -> dict:
    """默认一条龙（v2 结构）：默认顺序 + 各任务 yaml 的默认启用状态。"""
    order = default_pipeline_order()
    enabled = {n: _task_default_enabled(n, config_dir) for n in order}
    raw = {"current": DEFAULT_DRAGON_CONFIG,
           "configs": {DEFAULT_DRAGON_CONFIG: {"order": order, "enabled": enabled}}}
    try:
        return _od_from_dict(raw, config_dir).to_dict()
    except Exception:  # noqa: BLE001  OneDragon 核心不可用时退回旧结构
        return raw


def normalize_onedragon(raw: Any, config_dir: Optional[str] = None) -> dict:
    """把 onedragon.yaml 的各种写法迁成 v2 字典（委托 bso_gi.onedragon.OneDragonConfig）。"""
    if not isinstance(raw, dict) or (not raw.get("configs") and "order" not in raw
                                     and "enabled" not in raw):
        return build_default_onedragon(config_dir)
    try:
        return _od_from_dict(raw, config_dir).to_dict()
    except OneDragonError:
        # 坏结构：退回默认配置（GUI 继续可用）；要细查错误用 load_onedragon
        return build_default_onedragon(config_dir)


def load_onedragon(config_dir: Optional[str] = None) -> dict:
    """读 configs/onedragon.yaml → v2 字典（v1 自动迁移；没有文件 → 默认配置）。"""
    path = onedragon_path(config_dir)
    if not os.path.exists(path):
        return build_default_onedragon(config_dir)
    cfg = OneDragonConfig.load(
        path,
        default_order=default_pipeline_order(),
        default_name=DEFAULT_DRAGON_CONFIG,
        task_loader=_od_task_loader(config_dir),
    )
    return cfg.to_dict()


def save_onedragon(data: dict, config_dir: Optional[str] = None) -> None:
    """把一条龙 v2 字典交给 OneDragonConfig 校验后原子写回 configs/onedragon.yaml。"""
    cfg = _od_from_dict(data, config_dir)
    cfg.save(onedragon_path(config_dir))


def ensure_onedragon_file(config_dir: Optional[str] = None) -> None:
    if not os.path.exists(onedragon_path(config_dir)):
        save_onedragon(build_default_onedragon(config_dir), config_dir)


def dragon_new_config(data: dict, name: str, copy_from: Optional[str] = None,
                      config_dir: Optional[str] = None) -> dict:
    """新建一套配置（委托 OneDragonConfig.add_config：复制来源配置的 order/enabled/params 等）。"""
    cfg = _od_from_dict(data, config_dir)
    cfg.add_config(name, copy_from=copy_from)
    return _od_commit(data, cfg)


def dragon_rename_config(data: dict, old: str, new: str,
                         config_dir: Optional[str] = None) -> dict:
    """重命名一套配置（委托 OneDragonConfig.rename；当前配置会跟着改名）。"""
    cfg = _od_from_dict(data, config_dir)
    try:
        cfg.rename(old, new)
    except KeyError as e:
        raise ValueError(str(e)) from e
    return _od_commit(data, cfg)


def dragon_delete_config(data: dict, name: str,
                         config_dir: Optional[str] = None) -> dict:
    """删除一套配置（委托 OneDragonConfig.delete；至少保留一套）。"""
    cfg = _od_from_dict(data, config_dir)
    try:
        cfg.delete(name)
    except KeyError as e:
        raise ValueError(str(e)) from e
    return _od_commit(data, cfg)


# ── 一条龙 v2 执行计划（GUI / 测试共用的纯函数）────────────────────────────
def pipeline_plan_for(data: Any, config_name: Optional[str] = None,
                      config_dir: Optional[str] = None):
    """一条龙 v2 数据 → ``(entry, [(任务名, 合并后的参数), ...])``。

    顺序 / 启用过滤 / 参数合并由 ``OneDragonConfig.resolve_plan()`` 负责；
    ``entry.after_action`` / ``entry.on_failure`` 由调用方（▶ 运行）传给协调器。
    """
    cfg = _od_from_dict(data, config_dir)
    name = config_name or cfg.current()
    entry = cfg.get_config(name)
    plan = cfg.resolve_plan(name, task_loader=_od_task_loader(config_dir))
    return entry, plan


def build_pipeline_tasks(plan, registry: Optional[dict] = None) -> list:
    """把 ``resolve_plan()`` 的 ``[(任务名, params)]`` 变成 Task 实例（config = 合并后的 params）。"""
    registry = registry if registry is not None else task_registry()
    tasks = []
    for item in plan or []:
        try:
            name, params = item
        except Exception:  # noqa: BLE001
            continue
        cls = registry.get(name) if isinstance(registry, dict) else None
        if cls is None:
            continue
        task = cls(dict(params or {}))
        task.enabled = True      # 一条龙 plan 里出现 = 这次要跑
        tasks.append(task)
    return tasks


# ── 全局设置（configs/app.yaml）─────────────────────────────────────────────
#: 启动页「截屏模式」下拉：显示名 → capture.backend
CAPTURE_MODE_CHOICES: tuple[tuple[str, str], ...] = (
    ("自动", "auto"),
    ("WGC", "wgc"),
    ("BitBlt", "bitblt"),
    ("DXGI", "dxgi"),
    ("PrintWindow", "printwindow"),
)
LAUNCH_ARGS_DEFAULT = "-popupwindow -screen-width 1920 -screen-height 1080"
#: 设置页「快捷键」：key → 中文说明（写入 app.yaml 的 hotkey.<key>）
HOTKEY_FIELDS: tuple[tuple[str, str], ...] = (
    ("start", "开始"), ("stop", "停止"), ("pause", "暂停"), ("screenshot", "截图"),
    ("toggle_pipeline", "开始/停止一条龙"), ("continue_route", "继续路线"),
)
HOTKEY_DEFAULTS: dict[str, str] = {
    "start": "ctrl+alt+f9", "stop": "ctrl+alt+f10",
    "pause": "ctrl+alt+f11", "screenshot": "ctrl+alt+f12",
    "toggle_pipeline": "f9",
    "continue_route": "ctrl+alt+f8",
}


def app_cfg_path(config_dir: Optional[str] = None) -> str:
    return os.path.join(config_dir_of(config_dir), "app.yaml")


def load_app_cfg(config_dir: Optional[str] = None) -> dict:
    data = _read_yaml(app_cfg_path(config_dir), {})
    return dict(data) if isinstance(data, dict) else {}


def save_app_cfg(data: dict, config_dir: Optional[str] = None) -> None:
    _cfg_atomic_write_yaml(app_cfg_path(config_dir), data)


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
        self.trigger_engine = None
        self.schedule_runner = None
        self.hotkey_manager = None
        self._auto_restart_count = 0
        self._last_pipeline_stats = {}
        self._auto_services = config_dir is None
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
        # 通知中心 → GUI「通知：…」日志（worker 线程回主线程）；只接回调，不改外观
        try:
            from bso_gi.notify import get_notifier
            self._notify_cb = (lambda title, message, level:
                               self.after(0, lambda: self._notify(f'{title}：{message}')))
            get_notifier().add_gui_callback(self._notify_cb)
        except Exception:  # noqa: BLE001
            self._notify_cb = None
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
        if self._auto_services:
            self.after(400, self._start_services)

    # 固定视觉样式，不依赖之前的 theme 文件
    def _poll_cmd(self) -> None:
        try:
            import json

            cmd_path = os.path.join(ROOT, "logs", "gui_cmd.json")
            res_path = os.path.join(ROOT, "logs", "gui_result.json")
            # 启动时先记下文件里已有的 id 当基线：那是上一次运行留下的旧命令，
            # 不能一开界面就把它执行掉（之前会导致“刚打开 BsoGI 就自己拉起游戏”）。
            if not getattr(self, "_cmd_baseline_ready", False):
                self._cmd_baseline_ready = True
                try:
                    if os.path.exists(cmd_path):
                        with open(cmd_path, "r", encoding="utf-8") as f:
                            self._last_cmd_id = str(json.load(f).get("id", ""))
                except Exception:  # noqa: BLE001
                    pass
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
            elif action == "run_pipeline":
                ok = self._run_pipeline()
                result = {"id": cid, "ok": bool(ok), "action": "run_pipeline"}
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
                # 放后台线程执行：这个流程要几十秒，同步跑会把界面卡死。
                def _launch_work(a=args):
                    try:
                        self._cmd_launch_game(a)
                    except Exception as e:  # noqa: BLE001
                        self._log(f"launch_game 失败: {e}")
                try:
                    threading.Thread(target=_launch_work, daemon=True).start()
                    result = {"id": cid, "ok": True, "action": "launch_game", "queued": True}
                except Exception as e:  # noqa: BLE001
                    result = {"id": cid, "ok": False, "error": str(e)[:200]}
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
        """拉起启动器 → 点「启动游戏」→ 等游戏窗口 → 点「开始旅程」。

        核心实现在 ``bso_gi.launcher.launch_game``（steps 文本格式与旧实现一致）；
        这里只做参数转交，保留 OSError（如 740 需提权）给调用方处理。
        """
        from bso_gi.launcher import launch_game

        kwargs = {}
        if args.get("timeout") is not None:
            try:
                kwargs["timeout"] = float(args.get("timeout"))
            except (TypeError, ValueError):
                pass
        return launch_game(
            args.get("path") or args.get("launcher"),
            args.get("server"),
            auto_enter=bool(args.get("auto_enter", True)),
            direct=bool(args.get("direct", False)),
            **kwargs,
        )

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
                self._last_pipeline_stats = getattr(ev, 'stats', None) or {}
                try:
                    self.master.after(0, self._pipeline_done)
                except Exception:  # noqa: BLE001
                    pass
            elif kind == 'after_action':
                self._log(f'一条龙完成动作：{message}')
        except Exception:  # noqa: BLE001
            pass

    def _on_close(self):
        """关窗口：停触发器执行器 → 取消正在跑的任务 → 配置落盘（flush_all）→ 销毁窗口。"""
        for attr in ('hotkey_manager', 'schedule_runner'):
            try:
                svc = getattr(self, attr, None)
                if svc is not None:
                    svc.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            engine = getattr(self, 'trigger_engine', None)
            if engine is not None:
                engine.stop(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            coord = getattr(self, 'coordinator', None)
            if coord is not None:
                coord.stop(timeout=3.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            _cfg_flush_all()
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
        try:
            cb = getattr(self, '_notify_cb', None)
            if cb is not None:
                from bso_gi.notify import get_notifier
                get_notifier().remove_gui_callback(cb)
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
        from bso_gi.i18n import load_language, t as _tr
        _lang = load_language(self.config_dir)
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
            ('home', _tr('nav.home', '启动', lang=_lang), '▷'), ('trigger', _tr('nav.trigger', '实时触发', lang=_lang), '◷'),
            ('tasks', _tr('nav.tasks', '独立任务', lang=_lang), '▤'), ('pipeline', _tr('nav.pipeline', '一条龙', lang=_lang), '⛓'),
            ('log', _tr('nav.log', '运行日志', lang=_lang), '≡'), ('status', _tr('nav.status', '环境检测', lang=_lang), '◉'),
            ('settings', _tr('nav.settings', '设置', lang=_lang), '⚙')]:
            row = tk.Frame(nav, bg=NAV); row.pack(fill='x', padx=10, pady=2)
            b = self._btn(row, text=f'{glyph}   {text}', command=lambda k=key: self._show_page(k),
                          bg=NAV, fg=DIM, hover='#e6e9f0', active='#e6e9f0', radius=10,
                          padx=12, pady=9, font=(FONT, 10), width=158, height=40)
            b.pack(fill='x'); self._nav_buttons[key] = b
        # 开发者工具单独放导航最下面（素材/标定/录制回放等整页工具都挪到这里）
        tk.Frame(nav, bg='#e3e7ef', height=1).pack(fill='x', padx=16, pady=(10, 8))
        dev_row = tk.Frame(nav, bg=NAV); dev_row.pack(fill='x', padx=10, pady=2)
        dev_btn = self._btn(dev_row, text='🛠   ' + _tr('nav.developer', '开发者', lang=_lang),
                            command=lambda: self._show_page('developer'),
                            bg=NAV, fg=DIM, hover='#e6e9f0', active='#e6e9f0', radius=10,
                            padx=12, pady=9, font=(FONT, 10), width=158, height=40)
        dev_btn.pack(fill='x'); self._nav_buttons['developer'] = dev_btn
        # 左下角信息区（参考同类工具的样式：名称 / 版本 / 链接，小字贴底）
        foot = tk.Frame(nav, bg=NAV); foot.pack(side='bottom', fill='x', padx=18, pady=(0, 14))
        self._label(foot, _tr('footer.app', 'BsoGI 助手', lang=_lang), 9, TEXT, bold=True, anchor='w').pack(fill='x')
        self._label(foot, f'v{app_version()} · Beta', 8, '#9aa3b2', anchor='w').pack(fill='x')
        self._label(foot, 'github.com/CRACYHUANHU/BsoGI', 8, '#7f8aa0', anchor='w').pack(fill='x')

    def _show_page(self, key):
        key = {'tools': 'developer', 'tool': 'developer', 'task': 'tasks'}.get(key, key)
        for k, b in self._nav_buttons.items():
            b.configure(bg='#dce6fa' if k == key else NAV, fg=TEXT if k == key else DIM)
        # 首页用白色底，其它页面保持深色（左侧导航始终黑色）
        # 注意：_pages 里还有 task/tools/tool 别名指向同一 Frame；这里只遍历正经 8 个 key，
        # 否则别名会把刚 pack 出来的页面又 pack_forget 掉（表现为整页空白）。
        for k in ('home', 'trigger', 'tasks', 'pipeline', 'developer', 'log', 'status', 'settings'):
            f = self._pages[k]
            f.configure(bg='#ffffff' if k == 'home' else BG)
            f.pack(fill='both', expand=True) if k == key else f.pack_forget()

    def _build_content(self):
        from bso_gi.i18n import load_language, t as _tr
        _lang = load_language(self.config_dir)
        self._content = tk.Frame(self, bg=BG); self._content.pack(side='left', fill='both', expand=True)
        self._header = tk.Frame(self._content, bg=BG); self._header.pack(fill='x', padx=22, pady=(18, 10))
        self.lbl_window = self._label(self._header, '窗口：检测中……', 10, DIM, anchor='w')
        self.lbl_window.pack(side='left', fill='x', expand=True)
        self.btn_stop = self._btn(self._header, text=_tr('header.stop', '■ 停止', lang=_lang), command=self._stop,
                                  bg='#ffecec', fg='#c62828', hover='#ffdada',
                                  radius=12, padx=14, pady=7)
        self.btn_stop.pack(side='right', padx=(8, 0)); self.btn_stop.set_enabled(False)
        self.btn_start = self._btn(self._header, text=_tr('header.start', '▶ 开始托管', lang=_lang), command=self._start,
                                   bg=BLUE, fg='white', hover='#669dff',
                                   radius=12, padx=16, pady=7)
        self.btn_start.pack(side='right')

    def _build_pages(self):
        self._pages = {}
        for key in ('home', 'trigger', 'tasks', 'pipeline', 'developer', 'log', 'status', 'settings'):
            self._pages[key] = tk.Frame(self._content, bg=BG)
        self._build_home(self._pages['home'])
        self._build_trigger(self._pages['trigger'])
        self._build_tasks(self._pages['tasks'])
        self._build_pipeline(self._pages['pipeline'])
        self._build_tools(self._pages['developer'])
        self._build_log(self._pages['log'])
        self._build_status(self._pages['status'])
        self._build_settings(self._pages['settings'])
        # 兼容旧测试/旧代码的页签别名（旧页面映射到新页面；tools/tool 指向开发者页）
        self.tab_status = self._pages['status']; self.tab_task = self._pages['tasks']
        self.tab_log = self._pages['log']; self.tab_tool = self._pages['developer']
        self._pages['task'] = self._pages['tasks']
        self._pages['tools'] = self._pages['developer']
        self._pages['tool'] = self._pages['developer']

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
        # 横幅：完整源图（16:9）等比缩放到画布宽度，高度跟着宽度走 —— 不裁剪
        self._banner_path = os.path.join(ROOT, 'assets', 'home_banner.png')
        self._banner_pic = None
        self._banner_item = None
        try:
            self._banner_item = banner.create_image(0, 0, anchor='nw')
        except Exception:  # noqa: BLE001
            self._label(banner, 'BsoGI  ·  更好的蓝色星原体验', 24, dark, bold=True).place(x=36, y=40)
        banner.create_text(42, 52, text='BsoGI', fill=dark, font=(FONT, 27, 'bold'), anchor='w')
        banner.create_text(42, 96, text='蓝色星原：旅谣  ·  自动化助手', fill='#5a6070', font=(FONT, 13), anchor='w')
        banner.create_text(42, 126, text='免费、开源、专注游戏自动化', fill='#7a8190', font=(FONT, 10), anchor='w')

        def _fit_banner(_evt=None):
            try:
                from PIL import Image, ImageTk
                w = banner.winfo_width()
                if w <= 1:
                    return
                img = Image.open(self._banner_path)
                h = max(1, int(round(w * img.height / max(1, img.width))))
                img = img.resize((w, h), Image.LANCZOS)
                self._banner_pic = ImageTk.PhotoImage(img)
                banner.configure(height=h)
                if self._banner_item is not None:
                    banner.itemconfigure(self._banner_item, image=self._banner_pic)
                banner.tag_raise('text')
            except Exception:  # noqa: BLE001
                pass
        banner.bind('<Configure>', _fit_banner)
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
                f'暂停 {get("pause")}   ·   截图 {get("screenshot")}   ·   '
                f'继续路线 {get("continue_route")}')

    def _hotkey_strip(self, p):
        c = self._light_card(p)
        c.pack(fill='x', padx=22, pady=(0, 16))
        self.lbl_hotkey_strip = self._light_label(c, self._hotkey_strip_text(), 9, '#7a8190')
        self.lbl_hotkey_strip.pack(side='left', padx=18, pady=12)
        self._btn(c, text='继续路线', command=self._continue_route_clicked, bg='#f2f4f8', fg='#3b4252',
                  hover='#e6e9f0', active='#e6e9f0', radius=12, padx=12, pady=6).pack(side='right', padx=12)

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
        """实时触发：触发器增删改（configs/triggers.yaml）+ 每个触发器开关 + 后台轮询执行器。"""
        head = tk.Frame(p, bg=BG); head.pack(fill='x', padx=24, pady=(18, 4))
        self._label(head, '实时触发', 16, TEXT, bold=True).pack(anchor='w')
        self._label(head, '触发器保存在 configs/triggers.yaml；条件支持 画面状态 / OCR关键词 / 模板 / '
                           'YOLO类别 / AI兜底，动作支持 运行任务 / 按键 / 点击(文字或坐标) / 通知；'
                           '打开执行器开关后按「截图器设置」的间隔轮询，命中后按间隔限频执行',
                    10, DIM, wraplength=1040, justify='left').pack(anchor='w', pady=(3, 0))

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
        self.ent_trg_name = ttk.Entry(row, textvariable=self.var_trg_name, width=20)
        self.ent_trg_name.pack(side='left', padx=(4, 10))
        tk.Label(row, text='条件类型', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_type = tk.StringVar(value=trigger_type_label('state'))
        self.cb_trg_type = ttk.Combobox(row, textvariable=self.var_trg_type, state='readonly',
                                        width=12, values=list(TRIGGER_TYPE_LABELS.values()))
        self.cb_trg_type.pack(side='left', padx=(4, 10))
        self.cb_trg_type.bind('<<ComboboxSelected>>', self._trg_type_changed)
        tk.Label(row, text='间隔(秒)', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_interval = tk.StringVar(value='30')
        self.ent_trg_interval = ttk.Entry(row, textvariable=self.var_trg_interval, width=6)
        self.ent_trg_interval.pack(side='left', padx=(4, 10))
        tk.Label(row, text='冷却(秒)', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_cooldown = tk.StringVar(value='')
        self.ent_trg_cooldown = ttk.Entry(row, textvariable=self.var_trg_cooldown, width=5)
        self.ent_trg_cooldown.pack(side='left', padx=(4, 8))
        self.var_trg_queue = tk.BooleanVar(value=False)
        self.chk_trg_queue = tk.Checkbutton(row, text='忙时排队', variable=self.var_trg_queue,
                                            bg=CARD, fg=TEXT, activebackground=CARD,
                                            selectcolor=CARD, font=(FONT, 9))
        self.chk_trg_queue.pack(side='left', padx=(0, 8))
        tk.Label(row, text='动作类型', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_action_type = tk.StringVar(value=action_type_label('run_task'))
        self.cb_trg_action = ttk.Combobox(row, textvariable=self.var_trg_action_type, state='readonly',
                                          width=10, values=list(ACTION_TYPE_LABELS.values()))
        self.cb_trg_action.pack(side='left', padx=(4, 6))
        self.cb_trg_action.bind('<<ComboboxSelected>>', self._trg_action_changed)

        # 条件参数（按条件类型启用对应控件）
        rc1 = tk.Frame(form, bg=CARD); rc1.pack(fill='x', padx=12, pady=(3, 2))
        tk.Label(rc1, text='条件参数', bg=CARD, fg=DIM, font=(FONT, 8)).pack(side='left', padx=(0, 6))
        tk.Label(rc1, text='状态', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_state = tk.StringVar(value='main_hud')
        self.cb_trg_state = ttk.Combobox(rc1, textvariable=self.var_trg_state, width=12,
                                         values=list(TRIGGER_STATES))
        self.cb_trg_state.pack(side='left', padx=(4, 8))
        tk.Label(rc1, text='OCR关键词', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_keywords = tk.StringVar(value='')
        self.ent_trg_keywords = ttk.Entry(rc1, textvariable=self.var_trg_keywords, width=22)
        self.ent_trg_keywords.pack(side='left', padx=(4, 8))
        tk.Label(rc1, text='模板', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_template = tk.StringVar(value='')
        self.ent_trg_template = ttk.Entry(rc1, textvariable=self.var_trg_template, width=14)
        self.ent_trg_template.pack(side='left', padx=(4, 8))
        tk.Label(rc1, text='阈值', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_threshold = tk.StringVar(value='0.85')
        self.ent_trg_threshold = ttk.Entry(rc1, textvariable=self.var_trg_threshold, width=5)
        self.ent_trg_threshold.pack(side='left', padx=(4, 8))
        rc2 = tk.Frame(form, bg=CARD); rc2.pack(fill='x', padx=12, pady=(1, 2))
        tk.Label(rc2, text='YOLO类别', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left', padx=(63, 0))
        self.var_trg_yolo_classes = tk.StringVar(value='')
        self.ent_trg_yolo_classes = ttk.Entry(rc2, textvariable=self.var_trg_yolo_classes, width=18)
        self.ent_trg_yolo_classes.pack(side='left', padx=(4, 8))
        tk.Label(rc2, text='模型', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_yolo_model = tk.StringVar(value='')
        self.ent_trg_yolo_model = ttk.Entry(rc2, textvariable=self.var_trg_yolo_model, width=10)
        self.ent_trg_yolo_model.pack(side='left', padx=(4, 8))
        tk.Label(rc2, text='AI提示', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_ai_prompt = tk.StringVar(value='')
        self.ent_trg_ai_prompt = ttk.Entry(rc2, textvariable=self.var_trg_ai_prompt, width=38)
        self.ent_trg_ai_prompt.pack(side='left', padx=(4, 8))

        # 动作参数（按动作类型启用对应控件）
        ra1 = tk.Frame(form, bg=CARD); ra1.pack(fill='x', padx=12, pady=(2, 1))
        tk.Label(ra1, text='动作参数', bg=CARD, fg=DIM, font=(FONT, 8)).pack(side='left', padx=(0, 6))
        tk.Label(ra1, text='任务', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self._trg_task_choices = {}
        self.var_trg_task = tk.StringVar(value='（未选择）')
        self.cb_trg_task = ttk.Combobox(ra1, textvariable=self.var_trg_task, state='readonly',
                                        width=30, values=['（未选择）'])
        self.cb_trg_task.pack(side='left', padx=(4, 8))
        self._refresh_trigger_task_choices()
        tk.Label(ra1, text='按键', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_key = tk.StringVar(value='')
        self.ent_trg_key = ttk.Entry(ra1, textvariable=self.var_trg_key, width=10)
        self.ent_trg_key.pack(side='left', padx=(4, 8))
        ra2 = tk.Frame(form, bg=CARD); ra2.pack(fill='x', padx=12, pady=(1, 2))
        tk.Label(ra2, text='点击文字', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left', padx=(63, 0))
        self.var_trg_click_text = tk.StringVar(value='')
        self.ent_trg_click_text = ttk.Entry(ra2, textvariable=self.var_trg_click_text, width=16)
        self.ent_trg_click_text.pack(side='left', padx=(4, 8))
        tk.Label(ra2, text='或坐标 x', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_click_x = tk.StringVar(value='')
        self.ent_trg_click_x = ttk.Entry(ra2, textvariable=self.var_trg_click_x, width=6)
        self.ent_trg_click_x.pack(side='left', padx=(4, 4))
        tk.Label(ra2, text='y', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_click_y = tk.StringVar(value='')
        self.ent_trg_click_y = ttk.Entry(ra2, textvariable=self.var_trg_click_y, width=6)
        self.ent_trg_click_y.pack(side='left', padx=(4, 8))
        tk.Label(ra2, text='通知内容', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_trg_notify_msg = tk.StringVar(value='')
        self.ent_trg_notify_msg = ttk.Entry(ra2, textvariable=self.var_trg_notify_msg, width=28)
        self.ent_trg_notify_msg.pack(side='left', padx=(4, 8))

        row2 = tk.Frame(form, bg=CARD); row2.pack(fill='x', padx=12, pady=(3, 8))
        tk.Label(row2, text='（保存后到列表勾选启用）', bg=CARD, fg=DIM,
                 font=(FONT, 8)).pack(side='left', padx=(0, 10))
        self._btn(row2, text='保存触发器', command=self._trigger_save, bg=BLUE, fg='white',
                  hover='#669dff', active=BLUE, radius=10, padx=12, pady=5).pack(side='right')
        self._btn(row2, text='删除', command=lambda: self._trigger_delete(),
                  bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE, radius=10,
                  padx=10, pady=5).pack(side='right', padx=(0, 6))
        self._btn(row2, text='清空 / 新建', command=self._trigger_clear_form,
                  bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE, radius=10,
                  padx=10, pady=5).pack(side='right', padx=(0, 6))

        # 触发器列表
        card = tk.Frame(p, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill='both', expand=True, padx=24, pady=(0, 10))
        top = tk.Frame(card, bg=CARD); top.pack(fill='x', padx=12, pady=(8, 4))
        tk.Label(top, text='触发器列表', bg=CARD, fg=TEXT, font=(FONT, 11, 'bold')).pack(side='left')
        self.lbl_trigger_count = tk.Label(top, text='', bg=CARD, fg=DIM, font=(FONT, 9))
        self.lbl_trigger_count.pack(side='left', padx=(10, 0))
        self._trigger_canvas, self._trigger_frame = self._scroll_area(card)
        # 执行器内核化：TriggerEngine（后台线程按 trigger_interval_ms 轮询）；
        # GUI 只负责配置编辑、开关与显示状态
        try:
            self.trigger_engine = TriggerEngine(
                coordinator=getattr(self, 'coordinator', None),
                config_dir=self.config_dir,
                on_event=self._on_trigger_engine_event,
            )
        except Exception as e:  # noqa: BLE001
            self.trigger_engine = None
            self._log(f'触发器执行器初始化失败: {e}')
        self._trg_type_changed()
        self._trg_action_changed()
        self._refresh_triggers()

    @staticmethod
    def _trg_widget_enabled(widget, enabled):
        try:
            if isinstance(widget, ttk.Combobox):
                widget.configure(state='readonly' if enabled else 'disabled')
            else:
                widget.configure(state='normal' if enabled else 'disabled')
        except Exception:  # noqa: BLE001
            pass

    def _trg_type_changed(self, event=None):
        """条件类型下拉变化：只启用当前类型对应的条件参数控件。"""
        try:
            ttype = trigger_type_key(self.var_trg_type.get())
            self._trg_widget_enabled(self.cb_trg_state, ttype == 'state')
            self._trg_widget_enabled(self.ent_trg_keywords, ttype == 'ocr')
            for w in (self.ent_trg_template, self.ent_trg_threshold):
                self._trg_widget_enabled(w, ttype == 'template')
            for w in (self.ent_trg_yolo_classes, self.ent_trg_yolo_model):
                self._trg_widget_enabled(w, ttype == 'yolo')
            self._trg_widget_enabled(self.ent_trg_ai_prompt, ttype == 'ai')
            return ttype
        except Exception:  # noqa: BLE001
            return 'always'

    def _trg_action_changed(self, event=None):
        """动作类型下拉变化：只启用当前动作对应的参数控件。"""
        try:
            atype = action_type_key(self.var_trg_action_type.get())
            self._trg_widget_enabled(self.cb_trg_task, atype == 'run_task')
            self._trg_widget_enabled(self.ent_trg_key, atype == 'key')
            for w in (self.ent_trg_click_text, self.ent_trg_click_x, self.ent_trg_click_y):
                self._trg_widget_enabled(w, atype == 'click')
            self._trg_widget_enabled(self.ent_trg_notify_msg, atype == 'notify')
            return atype
        except Exception:  # noqa: BLE001
            return 'run_task'

    def _refresh_trigger_task_choices(self):
        mapping = {'（未选择）': ''}
        try:
            registry = task_registry()
        except Exception:  # noqa: BLE001
            registry = {}
        for name, cls in registry.items():
            if getattr(cls, 'hide_in_task_list', False):
                continue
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
            self.var_trg_cooldown.set('')
            self.var_trg_queue.set(False)
            self.var_trg_state.set('main_hud')
            self.var_trg_keywords.set('')
            self.var_trg_template.set('')
            self.var_trg_threshold.set('0.85')
            self.var_trg_yolo_classes.set('')
            self.var_trg_yolo_model.set('')
            self.var_trg_ai_prompt.set('')
            self.var_trg_action_type.set(action_type_label('run_task'))
            self.var_trg_key.set('')
            self.var_trg_click_text.set('')
            self.var_trg_click_x.set('')
            self.var_trg_click_y.set('')
            self.var_trg_notify_msg.set('')
            self._set_trigger_task_choice('')
            self.lbl_trigger_editing.configure(text='（新建）')
            self._trg_type_changed()
            self._trg_action_changed()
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
        cond = rec.get('condition') or {}
        act = rec.get('action') or {}
        self._trigger_editing = name
        try:
            self.var_trg_name.set(rec['name'])
            self.var_trg_type.set(trigger_type_label(rec['type']))
            self.var_trg_interval.set(str(rec['interval']))
            self.var_trg_cooldown.set('' if rec.get('cooldown') is None else str(rec.get('cooldown')))
            self.var_trg_queue.set(bool(rec.get('queue', False)))
            self.var_trg_state.set(cond.get('state') or rec.get('state') or 'main_hud')
            self.var_trg_keywords.set(', '.join(str(k) for k in (cond.get('keywords') or [])))
            self.var_trg_template.set(str(cond.get('template') or ''))
            self.var_trg_threshold.set(str(cond.get('threshold', 0.85)))
            self.var_trg_yolo_classes.set(', '.join(str(c) for c in (cond.get('classes') or [])))
            self.var_trg_yolo_model.set(str(cond.get('model') or ''))
            self.var_trg_ai_prompt.set(str(cond.get('prompt') or ''))
            atype = str(act.get('type') or 'run_task')
            self.var_trg_action_type.set(action_type_label(atype))
            self.var_trg_key.set(str(act.get('key') or ''))
            self.var_trg_click_text.set(str(act.get('text') or ''))
            self.var_trg_click_x.set('' if act.get('x') is None else str(act.get('x')))
            self.var_trg_click_y.set('' if act.get('y') is None else str(act.get('y')))
            self.var_trg_notify_msg.set(str(act.get('message') or ''))
            if atype == 'run_task':
                self._set_trigger_task_choice(act.get('task') or rec.get('task') or '')
            else:
                self._set_trigger_task_choice('')
            self._trg_type_changed()
            self._trg_action_changed()
            self.lbl_trigger_editing.configure(text=f'（编辑：{name}）')
        except Exception:  # noqa: BLE001
            pass
        return True

    def _trigger_collect_form(self):
        """从表单读出 (rec)；校验失败抛 ValueError（供保存与测试）。"""
        name = self.var_trg_name.get().strip()
        if not name:
            raise ValueError('触发器名称不能为空')
        try:
            interval = int(round(float(self.var_trg_interval.get().strip())))
            if interval < 1:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError('触发间隔需要 >= 1 的整数（秒）')
        ttype = trigger_type_key(self.var_trg_type.get())
        if ttype == 'state':
            state = self.var_trg_state.get().strip()
            if not state:
                raise ValueError('条件类型=画面状态 需要选择条件状态')
            cond = {'type': 'state', 'state': state}
        elif ttype == 'ocr':
            kws = [k for k in re.split(r'[,，\s]+', self.var_trg_keywords.get().strip()) if k]
            if not kws:
                raise ValueError('条件类型=OCR关键词 需要填写至少一个关键词')
            cond = {'type': 'ocr', 'keywords': kws, 'min_conf': 0.4, 'match': 'any'}
        elif ttype == 'template':
            tpl = self.var_trg_template.get().strip()
            if not tpl:
                raise ValueError('条件类型=模板 需要填写模板名')
            try:
                thr = float(self.var_trg_threshold.get().strip() or '0.85')
            except ValueError:
                raise ValueError('模板阈值需要是数字（0~1）')
            cond = {'type': 'template', 'template': tpl, 'threshold': thr}
        elif ttype == 'yolo':
            classes = [c for c in re.split(r'[,，\s]+', self.var_trg_yolo_classes.get().strip()) if c]
            if not classes:
                raise ValueError('条件类型=YOLO类别 需要填写至少一个类别名')
            cond = {'type': 'yolo', 'classes': classes,
                    'model': self.var_trg_yolo_model.get().strip(), 'conf': 0.5}
        elif ttype == 'ai':
            prompt = self.var_trg_ai_prompt.get().strip()
            if not prompt:
                raise ValueError('条件类型=AI兜底 需要填写提示词')
            cond = {'type': 'ai', 'prompt': prompt, 'min_conf': 0.0}
        else:
            cond = {'type': ttype}
            state = ''
        atype = action_type_key(self.var_trg_action_type.get())
        task = self._trg_task_choices.get(self.var_trg_task.get(), '')
        if atype == 'run_task':
            if not task:
                raise ValueError('请选择触发动作（要运行哪个任务）')
            act = {'type': 'run_task', 'task': task}
        elif atype == 'key':
            key = self.var_trg_key.get().strip()
            if not key:
                raise ValueError('动作类型=按键 需要填写按键名（如 escape / f5 / 27）')
            act = {'type': 'key', 'key': key}
        elif atype == 'click':
            text = self.var_trg_click_text.get().strip()
            act = {'type': 'click', 'text': text, 'button': 'left'}
            if not text:
                try:
                    act['x'] = int(round(float(self.var_trg_click_x.get().strip())))
                    act['y'] = int(round(float(self.var_trg_click_y.get().strip())))
                except ValueError:
                    raise ValueError('动作类型=点击 需填写文字，或填写整数坐标 x / y')
        elif atype == 'notify':
            act = {'type': 'notify', 'message': self.var_trg_notify_msg.get().strip()}
        else:
            raise ValueError(f'未知动作类型：{atype}')
        legacy_state = cond.get('state', '') if ttype == 'state' else ''
        legacy_task = act.get('task', '') if atype == 'run_task' else ''
        cd_text = self.var_trg_cooldown.get().strip()
        cd_val = None
        if cd_text:
            try:
                cd_val = float(cd_text)
            except ValueError:
                raise ValueError('冷却时间需要是 >= 0 的数字（秒）；留空表示用间隔')
            if cd_val < 0:
                raise ValueError('冷却时间需要是 >= 0 的数字（秒）；留空表示用间隔')
            if abs(cd_val - float(interval)) < 1e-9:
                cd_val = None
        rec = {'name': name, 'type': ttype, 'interval': interval,
               'state': legacy_state, 'task': legacy_task,
               'condition': cond, 'action': act}
        if cd_val is not None:
            rec['cooldown'] = cd_val
        if bool(self.var_trg_queue.get()):
            rec['queue'] = True
        return rec

    def _trigger_save(self):
        try:
            rec = self._trigger_collect_form()
        except ValueError as e:
            self._log(str(e))
            return False
        orig = getattr(self, '_trigger_editing', None)
        try:
            trigger_upsert_item(rec, self.config_dir, original_name=orig)
        except Exception as e:  # noqa: BLE001
            self._log(f'保存触发器失败：{e}')
            return False
        act = rec.get('action') or {}
        atype = action_type_key(act.get('type'))
        act_brief = (f'任务 {act.get("task")}' if atype == 'run_task'
                     else f'按键 {act.get("key")}' if atype == 'key'
                     else (f'点击 {act.get("text")}' if act.get('text') else f'点击 ({act.get("x")},{act.get("y")})')
                     if atype == 'click' else f'通知 {act.get("message") or ""}'.strip())
        self._log(f'触发器已保存：{rec["name"]}（{TRIGGER_TYPE_LABELS.get(rec["type"], rec["type"])}，'
                  f'每 {rec["interval"]}s，动作 {action_type_label(atype)}：{act_brief}）')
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
        cond = rec.get('condition') or {}
        act = rec.get('action') or {}
        ttype = rec.get('type') or 'always'
        parts = [f"条件 {trigger_type_label(ttype)}", f"间隔 {rec.get('interval', 30)}s"]
        if rec.get('cooldown') is not None:
            parts.append(f"冷却 {rec.get('cooldown')}s")
        if rec.get('queue'):
            parts.append("忙时排队")
        if ttype == 'state':
            parts.append(f"状态 {cond.get('state') or rec.get('state') or '-'}")
        elif ttype == 'ocr':
            parts.append("OCR " + ("/".join(str(k) for k in (cond.get('keywords') or [])) or '-'))
        elif ttype == 'template':
            parts.append(f"模板 {cond.get('template') or '-'}")
        elif ttype == 'yolo':
            parts.append("YOLO " + ("/".join(str(c) for c in (cond.get('classes') or [])) or '-'))
        elif ttype == 'ai':
            parts.append(f"AI {cond.get('prompt') or '-'}")
        atype = str(act.get('type') or 'run_task')
        if atype == 'run_task':
            parts.append(f"任务 {act.get('task') or rec.get('task') or '-'}")
        elif atype == 'key':
            parts.append(f"按键 {act.get('key') or '-'}")
        elif atype == 'click':
            parts.append("点击 " + str(act.get('text') or f"({act.get('x')},{act.get('y')})"))
        elif atype == 'notify':
            parts.append(f"通知 {act.get('message') or ''}".strip())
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
            stat_lbl = tk.Label(text_col, text='', bg=CARD, fg=DIM, font=(FONT, 8), anchor='w')
            stat_lbl.pack(anchor='w')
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
            self._trigger_rows.append({'entry': entry, 'var': var, 'frame': row, 'check': chk,
                                       'stat_lbl': stat_lbl, 'name': row_name})
        self._update_trigger_status_label()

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

    # ── 实时触发执行器（TriggerEngine，内核在 bso_gi.tasks.triggers）──────────
    def _update_trigger_status_label(self):
        """按引擎快照刷新状态标签（运行中 / 未启动 + 命中 / 跳过计数）。"""
        try:
            engine = getattr(self, 'trigger_engine', None)
            snap = engine.snapshot() if engine is not None else {}
            if bool(snap.get('running')):
                text = (f"执行器：运行中 · 命中 {int(snap.get('fired', 0) or 0)}"
                        f" · 跳过（忙）{int(snap.get('skipped_busy', 0) or 0)}")
            else:
                text = '执行器：未启动'
            if hasattr(self, 'lbl_trigger_status'):
                self.lbl_trigger_status.configure(text=text)
            for r in getattr(self, '_trigger_rows', []) or []:
                lbl = r.get('stat_lbl')
                if lbl is not None:
                    try:
                        lbl.configure(text=self._trigger_stats_line(r.get('name') or '', snap))
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _trigger_stats_line(name, snap):
        """一条触发器的状态行：冷却剩余 / 上次触发时间 / 命中次数 / 是否排队。"""
        st = ((snap or {}).get('trigger_stats') or {}).get(name) or {}
        hits = int(st.get('hits', 0) or 0)
        last = st.get('last_fire_at')
        last_s = time.strftime('%H:%M:%S', time.localtime(float(last))) if last else '—'
        cd = float(st.get('cooldown_remaining', 0) or 0)
        parts = [f"冷却剩余 {cd:.1f}s" if cd > 0 else "冷却 0s",
                 f"上次触发 {last_s}", f"命中 {hits} 次"]
        if st.get('queued'):
            parts.append('已排队')
        return ' · '.join(parts)

    def _on_trigger_engine_event(self, ev):
        """TriggerEngine 事件（引擎线程里调用）：只写日志队列 + 回主线程刷新界面。"""
        try:
            kind = str(ev.get('kind') or '')
            name = ev.get('name') or ''
            task = ev.get('task') or ''
            msg = ev.get('message') or ''
            action = str(ev.get('action') or 'run_task')
            if kind == 'fire':
                if action == 'run_task':
                    self._log(f'触发器[{name}] 命中 → 运行任务 {task}')
                    try:
                        self.master.after(0, lambda n=name, t=task: self._notify(
                            f'触发器「{n}」触发 → 运行任务 {t}'))
                    except Exception:  # noqa: BLE001
                        pass
                elif action == 'key':
                    self._log(f"触发器[{name}] 命中 → 按键 {ev.get('key') or ''}")
                elif action == 'click':
                    self._log(f"触发器[{name}] 命中 → 点击 ({ev.get('x')},{ev.get('y')})")
                elif action == 'notify':
                    self._log(f"触发器[{name}] 通知：{msg}")
                    try:
                        self.master.after(0, lambda n=name, m=msg: self._notify(
                            f'触发器「{n}」通知：{m}'))
                    except Exception:  # noqa: BLE001
                        pass
            elif kind == 'busy':
                if ev.get('queued'):
                    self._log(f'触发器[{name}] 命中但协调器忙，已排队：{msg}')
                else:
                    self._log(f'触发器[{name}] 命中但协调器忙，已跳过：{msg}')
            elif kind == 'notify':
                self._log(f'触发器[{name}] 通知：{msg}')
                try:
                    self.master.after(0, lambda n=name, m=msg: self._notify(
                        f'触发器「{n}」通知：{m}'))
                except Exception:  # noqa: BLE001
                    pass
            elif kind == 'miss':
                self._log(f'触发器[{name}] {msg}')
            elif kind == 'error':
                self._log(f'触发器错误：{msg}')
            try:
                self.master.after(0, self._update_trigger_status_label)
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    def _toggle_trigger_executor(self):
        if self.var_trigger_running.get():
            self._start_trigger_executor()
        else:
            self._stop_trigger_executor()

    def _start_trigger_executor(self):
        engine = getattr(self, 'trigger_engine', None)
        if engine is None:
            self._log('实时触发执行器不可用')
            return False
        ok = engine.start()
        self._trigger_thread = engine.thread
        self._update_trigger_status_label()
        return bool(ok)

    def _stop_trigger_executor(self):
        engine = getattr(self, 'trigger_engine', None)
        if engine is not None:
            try:
                engine.stop(timeout=2.0)
            except Exception as e:  # noqa: BLE001
                self._log(f'停止实时触发执行器失败: {e}')
        self._trigger_thread = None
        try:
            if hasattr(self, 'var_trigger_running') and self.var_trigger_running.get():
                self.var_trigger_running.set(False)
        except Exception:  # noqa: BLE001
            pass
        self._update_trigger_status_label()
        return True

    def _set_trigger_status(self, text):
        """兼容旧调用：直接设置状态标签文字。"""
        try:
            if hasattr(self, 'lbl_trigger_status'):
                self.lbl_trigger_status.configure(text=text)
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
        self.btn_pipeline_run = self._btn(lhead, text='▶ 运行', command=self._run_pipeline_manual,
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
        # 一条龙 v2 的两个选项下拉（直接写 onedragon.yaml 的 after_action / on_failure）
        ropt = tk.Frame(right, bg=CARD); ropt.pack(fill='x', padx=12, pady=(0, 6))
        tk.Label(ropt, text='完成后动作', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_dragon_after_action = tk.StringVar(
            value=dragon_after_action_label(''))
        self.cb_dragon_after_action = ttk.Combobox(
            ropt, textvariable=self.var_dragon_after_action, state='readonly', width=20,
            values=list(DRAGON_AFTER_ACTION_LABELS.values()))
        self.cb_dragon_after_action.pack(side='left', padx=(6, 14))
        self.cb_dragon_after_action.bind('<<ComboboxSelected>>',
                                         self._on_dragon_option_change)
        tk.Label(ropt, text='失败策略', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
        self.var_dragon_on_failure = tk.StringVar(
            value=dragon_on_failure_label('continue'))
        self.cb_dragon_on_failure = ttk.Combobox(
            ropt, textvariable=self.var_dragon_on_failure, state='readonly', width=16,
            values=list(DRAGON_ON_FAILURE_LABELS.values()))
        self.cb_dragon_on_failure.pack(side='left', padx=(6, 14))
        self.cb_dragon_on_failure.bind('<<ComboboxSelected>>',
                                       self._on_dragon_option_change)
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
        # 两个 v2 下拉跟着当前配置回填（切换配置 / 新建 / 删除后都走这里）
        self._sync_dragon_option_vars()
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
            dragon_new_config(self._dragon, name, copy_from=self._pipeline_cfg,
                              config_dir=self.config_dir)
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
            dragon_rename_config(self._dragon, old, new, config_dir=self.config_dir)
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
            dragon_delete_config(self._dragon, old, config_dir=self.config_dir)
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

    # ── 一条龙 v2 选项：完成后动作 / 失败策略（直接写 onedragon.yaml）────────────
    def _sync_dragon_option_vars(self):
        """把当前配置的 after_action / on_failure 回填到两个下拉（读回显示当前值）。"""
        try:
            cfg = self._pipe_cfg()
        except Exception:  # noqa: BLE001
            return
        try:
            if hasattr(self, 'var_dragon_after_action'):
                self.var_dragon_after_action.set(
                    dragon_after_action_label(cfg.get('after_action', '')))
            if hasattr(self, 'var_dragon_on_failure'):
                self.var_dragon_on_failure.set(
                    dragon_on_failure_label(cfg.get('on_failure', 'continue')))
        except Exception:  # noqa: BLE001
            pass

    def _on_dragon_option_change(self, _event=None):
        """两个下拉改了 → 写进当前配置的 after_action / on_failure 并原子保存；下次 ▶ 运行 生效。"""
        cfg = self._pipe_cfg()
        after_action = dragon_after_action_value(
            self.var_dragon_after_action.get()
            if hasattr(self, 'var_dragon_after_action') else '')
        on_failure = dragon_on_failure_value(
            self.var_dragon_on_failure.get()
            if hasattr(self, 'var_dragon_on_failure') else 'continue')
        cfg['after_action'] = after_action
        cfg['on_failure'] = on_failure
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
            return False
        self._log(f'一条龙选项：完成后动作={after_action or "留空"}，失败策略={on_failure}')
        return True

    def _set_dragon_after_action(self, value):
        """编程 / 测试入口：设置「完成后动作」（'' / 'stop' / 'wait'）并写回文件。"""
        self.var_dragon_after_action.set(dragon_after_action_label(value))
        return self._on_dragon_option_change()

    def _set_dragon_on_failure(self, value):
        """编程 / 测试入口：设置「失败策略」（'continue' / 'stop'）并写回文件。"""
        self.var_dragon_on_failure.set(dragon_on_failure_label(value))
        return self._on_dragon_option_change()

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
        """▶ 运行：v2 resolve_plan → 按合并后的 params 建 Task 实例 → 交给 TaskCoordinator。

        - on_failure=stop：第一个非 done 的任务就停（continue = 失败继续）；
        - after_action：""=什么都不做 / "stop"=停掉常驻并清空 / "wait"=等当前任务结束，
          由协调器在整条流水线结束时执行。
        """
        try:
            entry, plan = pipeline_plan_for(self._dragon, self._pipeline_cfg,
                                            self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'一条龙：读取配置失败: {e}')
            return False
        if not plan:
            self._log('一条龙：当前配置里没有启用的任务')
            return False
        try:
            registry = task_registry()
        except Exception as e:  # noqa: BLE001
            registry = {}
            self._log(f'任务注册表加载失败: {e}')
        tasks = build_pipeline_tasks(plan, registry=registry)
        if not tasks:
            self._log('一条龙：没有可用的任务（任务名都不在注册表里）')
            return False
        names = [t.name for t in tasks]
        try:
            self._save_dragon()
        except Exception as e:  # noqa: BLE001
            self._log(f'保存 onedragon.yaml 失败: {e}')
        on_failure = str(getattr(entry, 'on_failure', 'continue') or 'continue')
        after_action = str(getattr(entry, 'after_action', '') or '')
        stop_on_failure = (on_failure == 'stop')
        self._log('一条龙开始：' + ' → '.join(names))
        if stop_on_failure or after_action:
            self._log(f'一条龙选项：on_failure={on_failure}'
                      + (f'，after_action={after_action}' if after_action else ''))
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
        jid = coord.run_pipeline(tasks, source='pipeline',
                                 stop_on_failure=stop_on_failure,
                                 after_action=after_action)
        if jid is None:
            self._log(f"一条龙无法启动：{coord.last_error or '被拒绝'}")
            self._pipeline_done()
            return False
        self._pipeline_thread = None
        return True

    def _run_pipeline_manual(self):
        self._auto_restart_count = 0
        return self._run_pipeline()

    def _pipeline_done(self):
        coord = getattr(self, 'coordinator', None)
        resident = bool(getattr(coord, 'resident', False)) if coord is not None else False
        if not resident:
            try:
                self.btn_start.set_enabled(True)
                self.btn_stop.set_enabled(False)
            except Exception:  # noqa: BLE001
                pass
        try:
            from bso_gi.unattended import decide_after_pipeline
            stats = getattr(self, '_last_pipeline_stats', None) or {}
            results = stats.get('results') if isinstance(stats, dict) else None
            ok = bool(results) and not stats.get('stopped_early') and \
                int(stats.get('completed', len(results))) == int(stats.get('total', len(results))) and \
                all(str(r.get('verb', '')).lower() == 'done' for r in results if isinstance(r, dict))
            decision = decide_after_pipeline(
                ok, getattr(self, 'config_dir', None),
                restarts_done=int(getattr(self, '_auto_restart_count', 0) or 0))
            action = decision.get('action')
            if action == 'stay':
                self._log(f"无人值守：一条龙完成，{decision.get('reason')} → 保持运行")
                self._auto_restart_count = 0
            elif action == 'none':
                if ok:
                    self._auto_restart_count = 0
            elif action == 'stop':
                if not ok:
                    self._log(f"无人值守：{decision.get('reason')}")
            elif action == 'restart':
                self._auto_restart_count = int(decision.get('restart_index', 0) or 0)
                delay_ms = max(0, int(float(decision.get('delay', 0.0)) * 1000))
                self._log(f"无人值守：{decision.get('reason')}")
                try:
                    self.after(delay_ms, self._auto_restart_pipeline)
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            self._log(f'无人值守决策失败：{e}')

    def _auto_restart_pipeline(self):
        """无人值守：到点自动重启一条龙（协调器不空闲则跳过并计时）。"""
        coord = getattr(self, 'coordinator', None)
        try:
            state = coord.state() if coord is not None else 'idle'
        except Exception:  # noqa: BLE001
            state = 'idle'
        if state in ('running', 'paused', 'stopping'):
            self._log(f'无人值守：自动重启时协调器忙（{state}），本次跳过')
            return False
        self._log('无人值守：自动重启一条龙')
        return bool(self._run_pipeline())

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
        # 界面语言（zh / en；导航与顶栏立即按配置渲染，其余文案逐步覆盖）
        from bso_gi.i18n import LANGUAGE_LABELS, load_language
        lang_row = tk.Frame(head, bg=CARD); lang_row.pack(anchor='w', pady=(0, 8))
        self._label(lang_row, '界面语言', 10, DIM).pack(side='left')
        self.var_ui_lang = tk.StringVar(value=LANGUAGE_LABELS.get(load_language(self.config_dir), '中文'))
        cb_lang = ttk.Combobox(lang_row, textvariable=self.var_ui_lang, state='readonly',
                               values=['中文', 'English'], width=12)
        cb_lang.pack(side='left', padx=8)
        cb_lang.bind('<<ComboboxSelected>>', self._save_ui_language)
        self._label(lang_row, '（切换后重启 BsoGI 生效）', 9, DIM).pack(side='left')

        # 透明叠加层开关（游戏里的状态 HUD）
        self.var_overlay = tk.BooleanVar(value=True)
        row2 = tk.Frame(head, bg=CARD); row2.pack(anchor='w', pady=(0, 8))
        self._label(row2, '游戏内叠加层（透明 HUD）', 10, TEXT).pack(side='left')
        tk.Checkbutton(row2, text='开启', variable=self.var_overlay,
                       command=self._toggle_overlay,
                       bg=CARD, fg=TEXT, activebackground=CARD,
                       selectcolor=CARD, font=(FONT, 9)).pack(side='left', padx=12)

        # ── 配置方案（配置档案 profiles）─────────────────────────────────
        app_cfg = load_app_cfg(self.config_dir)
        head_pf = self._section(p, '配置方案',
                                f'把 configs 关键文件（app/onedragon/schedules/triggers/tasks/flows 等）'
                                f'快照成档案，可新建/切换/删除/导出 zip/导入 zip；目录：{os.path.join(self.config_dir, "profiles")}',
                                top=14)
        pf_row = tk.Frame(head_pf, bg=CARD); pf_row.pack(fill='x', padx=18, pady=(6, 2))
        self._label(pf_row, '方案', 9, DIM).pack(side='left')
        self.var_profile_sel = tk.StringVar(value='')
        self.var_profile_name = tk.StringVar(value='')
        self.cb_profile = ttk.Combobox(pf_row, textvariable=self.var_profile_sel, state='readonly', width=20, values=[])
        self.cb_profile.pack(side='left', padx=(4, 14))
        self._label(pf_row, '新名称', 9, DIM).pack(side='left')
        ttk.Entry(pf_row, textvariable=self.var_profile_name, width=16).pack(side='left', padx=(4, 12))
        for _text, _cmd in (('新建（保存当前）', self._profile_save), ('切换', self._profile_activate),
                            ('删除', self._profile_delete), ('导出 zip', self._profile_export),
                            ('导入 zip', self._profile_import)):
            self._btn(pf_row, text=_text, command=_cmd, bg=CARD2, fg=TEXT, hover='#e6e9f0',
                      active=BLUE, radius=10, padx=10, pady=5).pack(side='left', padx=(0, 6))
        self.lbl_profile_status = tk.Label(head_pf, text='', bg=CARD, fg=DIM, font=(FONT, 9), anchor='w')
        self.lbl_profile_status.pack(anchor='w', padx=18, pady=(0, 10))
        self._refresh_profiles()

        # ── 窗口适配（分辨率映射 / 多开账号窗口）──────────────────────────
        head_win = self._section(p, '窗口适配',
                                 '截图客户区不等于 1920x1080 时点击坐标按比例映射（1920x1080 原样不变）；'
                                 '多开时按「标题包含」或下方候选列表选账号窗口（写回 app.yaml window，重启生效）',
                                 top=14)
        wrow = tk.Frame(head_win, bg=CARD); wrow.pack(fill='x', padx=18, pady=(6, 2))
        self._label(wrow, '标题包含', 9, DIM).pack(side='left')
        self.var_win_title = tk.StringVar(value=str(cfg_get(app_cfg, 'window.title_match', '') or ''))
        ttk.Entry(wrow, textvariable=self.var_win_title, width=20).pack(side='left', padx=(4, 14))
        self.var_win_remember = tk.BooleanVar(value=bool(cfg_get(app_cfg, 'window.remember_last', True)))
        tk.Checkbutton(wrow, text='记住上次窗口', variable=self.var_win_remember, bg=CARD, fg=TEXT,
                       activebackground=CARD, selectcolor=CARD, font=(FONT, 9)).pack(side='left', padx=(0, 14))
        self._label(wrow, '候选窗口', 9, DIM).pack(side='left')
        self.var_win_hwnd = tk.StringVar(value=str(int(cfg_get(app_cfg, 'window.hwnd', 0) or 0)))
        self.cb_win_cands = ttk.Combobox(wrow, textvariable=self.var_win_hwnd, state='readonly', width=46, values=[])
        self.cb_win_cands.pack(side='left', padx=(4, 12))
        for _text, _cmd in (('刷新候选', self._refresh_window_candidates), ('设为账号窗口', self._save_account_window)):
            self._btn(wrow, text=_text, command=_cmd, bg=CARD2, fg=TEXT, hover='#e6e9f0',
                      active=BLUE, radius=10, padx=10, pady=5).pack(side='left', padx=(0, 6))
        self.lbl_window_status = tk.Label(head_win, text='', bg=CARD, fg=DIM, font=(FONT, 9), anchor='w')
        self.lbl_window_status.pack(anchor='w', padx=18, pady=(0, 10))

        # ── 通知 ─────────────────────────────────────────────────────────
        head_notify = self._section(p, '通知', '结果提醒：运行日志 + 可选 webhook（企业微信 / 钉钉 / 飞书 / 通用），配置在 configs/app.yaml 的 notify', top=14)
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
                                '写进 configs/app.yaml 的 hotkey（start / stop / pause / screenshot / toggle_pipeline / continue_route）；'
                                '默认 F9 = 开始/停止一条龙，Ctrl+Alt+F8 = 继续路线',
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
        self._label(head_hk, '保存后重启 BsoGI 生效（启动时注册全局热键，冲突会写进运行日志，不影响界面）。',
                    9, DIM).pack(anchor='w', padx=18, pady=(0, 10))

        # ── 定时任务（configs/schedules.yaml）────────────────────────────────
        head_sch = self._section(p, '定时任务',
                                 'configs/schedules.yaml：每天 HH:MM（可选 days=1..7，留空=每天）'
                                 '自动触发 run_pipeline 或 run_task:<任务名>；后台每分钟检查一次',
                                 top=14)
        self._sched_rows_frame = tk.Frame(head_sch, bg=CARD)
        self._sched_rows_frame.pack(fill='x', padx=18, pady=(4, 2))
        srow = tk.Frame(head_sch, bg=CARD); srow.pack(fill='x', padx=18, pady=(4, 4))
        self._label(srow, '名称', 9, DIM).pack(side='left')
        self.var_sch_name = tk.StringVar(value='')
        ttk.Entry(srow, textvariable=self.var_sch_name, width=10).pack(side='left', padx=(4, 8))
        self._label(srow, '时间', 9, DIM).pack(side='left')
        self.var_sch_time = tk.StringVar(value='08:00')
        ttk.Entry(srow, textvariable=self.var_sch_time, width=5).pack(side='left', padx=(4, 8))
        self._label(srow, '周几(1-7)', 9, DIM).pack(side='left')
        self.var_sch_days = tk.StringVar(value='')
        ttk.Entry(srow, textvariable=self.var_sch_days, width=8).pack(side='left', padx=(4, 8))
        self._label(srow, '动作', 9, DIM).pack(side='left')
        self.var_sch_action = tk.StringVar(value='run_pipeline')
        try:
            _tr = list(task_registry().keys())
        except Exception:  # noqa: BLE001
            _tr = []
        self.cb_sch_action = ttk.Combobox(
            srow, textvariable=self.var_sch_action, state='readonly', width=22,
            values=['run_pipeline'] + [f'run_task:{n}' for n in _tr])
        self.cb_sch_action.pack(side='left', padx=(4, 8))
        self._btn(srow, text='添加/保存', command=self._schedule_save, bg=CARD2, fg=TEXT,
                  hover='#e6e9f0', active=BLUE, radius=10, padx=10, pady=5).pack(side='left')
        self.lbl_schedule_status = tk.Label(head_sch, text='', bg=CARD, fg=DIM, font=(FONT, 9))
        self.lbl_schedule_status.pack(anchor='w', padx=18, pady=(0, 8))
        self._refresh_schedules()

        # ── 数据统计导出 ────────────────────────────────────────────────────
        head_exp = self._section(p, '数据统计', '运行记录（logs/session.jsonl）导出为 CSV / JSON，含每次运行时间、任务、结果、耗时', top=14)
        erow = tk.Frame(head_exp, bg=CARD); erow.pack(fill='x', padx=18, pady=(6, 8))
        self._btn(erow, text='导出统计 CSV', command=self._export_sessions_csv, bg=CARD2, fg=TEXT,
                  hover='#e6e9f0', active=BLUE, radius=10, padx=12, pady=6).pack(side='left')
        self._btn(erow, text='导出统计 JSON', command=self._export_sessions_json, bg=CARD2, fg=TEXT,
                  hover='#e6e9f0', active=BLUE, radius=10, padx=12, pady=6).pack(side='left', padx=(8, 0))
        self.lbl_export_status = tk.Label(head_exp, text='', bg=CARD, fg=DIM, font=(FONT, 9))
        self.lbl_export_status.pack(anchor='w', padx=18, pady=(0, 8))

        # ── 版本更新（GitHub Releases latest）────────────────────────────────
        head_upd = self._section(p, '版本更新', '检查 GitHub Releases 最新版本（网络失败只提示，不会卡界面）', top=14)
        urow = tk.Frame(head_upd, bg=CARD); urow.pack(fill='x', padx=18, pady=(6, 4))
        self.lbl_update_version = self._label(urow, f'当前版本：v{app_version()}', 10, TEXT)
        self.lbl_update_version.pack(side='left')
        self.btn_update_download = self._btn(urow, text='打开下载页', command=self._open_update_download,
                                             bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE,
                                             radius=10, padx=12, pady=6)
        self.btn_update_download.pack(side='right')
        self.btn_check_update = self._btn(urow, text='检查更新', command=self._check_update,
                                          bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE,
                                          radius=10, padx=12, pady=6)
        self.btn_check_update.pack(side='right', padx=(0, 6))
        self.lbl_update_status = tk.Label(head_upd, text='点「检查更新」查询最新版本', bg=CARD, fg=DIM,
                                          font=(FONT, 9), anchor='w', justify='left')
        self.lbl_update_status.pack(anchor='w', padx=18, pady=(0, 10))
        self._update_download_url = ''
        self._update_checking = False

        head2 = self._section(p, '路径', '配置文件位置', top=14)
        self._label(head2, '配置目录：configs', 10, DIM).pack(anchor='w', pady=(2, 4))
        self._label(head2, '日志目录：logs', 10, DIM).pack(anchor='w', pady=(0, 8))
        self._btn(head2, text='打开配置目录', command=lambda: _open(self.config_dir)).pack(anchor='w')

    # ── 配置方案（configs/profiles）────────────────────────────────────────
    def _profile_store(self):
        from bso_gi.profiles import ProfileStore
        return ProfileStore(self.config_dir)

    def _save_ui_language(self, _event=None):
        """保存界面语言（configs/ui.yaml），重启 BsoGI 后生效。"""
        from bso_gi.i18n import normalize_language, save_language
        lang = normalize_language(self.var_ui_lang.get())
        try:
            save_language(lang, self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'界面语言保存失败：{e}')
            return False
        self._log(f'界面语言已切换为 {"中文" if lang == "zh" else "English"}（重启 BsoGI 生效）')
        return True

    def _refresh_profiles(self):
        try:
            store = self._profile_store()
            names = [p.name for p in store.list()]
            cur = store.current()
        except Exception as e:  # noqa: BLE001
            self._log(f'配置方案列表失败: {e}')
            return
        cb = getattr(self, 'cb_profile', None)
        if cb is not None:
            try:
                cb.configure(values=names)
                sel = self.var_profile_sel.get()
                if cur:
                    self.var_profile_sel.set(cur)
                elif sel not in names:
                    self.var_profile_sel.set(names[0] if names else '')
            except Exception:  # noqa: BLE001
                pass
        try:
            self.lbl_profile_status.configure(
                text=f'当前方案：{cur or "（在使用当前 configs，未切换）"} · 共 {len(names)} 套')
        except Exception:  # noqa: BLE001
            pass

    def _profile_save(self):
        name = str(self.var_profile_name.get()).strip() if hasattr(self, 'var_profile_name') else ''
        if not name:
            name = simpledialog.askstring('新建配置方案', '给当前配置起个名字：', parent=self.master) or ''
        if not name.strip():
            return
        try:
            pr = self._profile_store().save_current(name.strip())
            self.var_profile_name.set('')
            self._refresh_profiles()
            self.var_profile_sel.set(pr.name)
            self._log(f'配置方案已保存：{pr.summary()}')
        except Exception as e:  # noqa: BLE001
            self._log(f'保存配置方案失败: {e}')

    def _profile_activate(self):
        name = str(self.var_profile_sel.get()).strip() if hasattr(self, 'var_profile_sel') else ''
        if not name:
            self._log('配置方案：先选一个方案')
            return
        try:
            backup = self._profile_store().activate(name)
            self._refresh_profiles()
            self._log(f'配置方案已切换：{name}（旧配置备份在 {backup}）；重启 BsoGI 后生效')
        except Exception as e:  # noqa: BLE001
            self._log(f'切换配置方案失败: {e}')

    def _profile_delete(self):
        name = str(self.var_profile_sel.get()).strip() if hasattr(self, 'var_profile_sel') else ''
        if not name:
            return
        try:
            if not messagebox.askyesno('删除配置方案', f'删除配置方案「{name}」？', parent=self.master):
                return
            ok = self._profile_store().delete(name)
            self._refresh_profiles()
            self._log(f'配置方案{"已删除" if ok else "不存在"}：{name}')
        except Exception as e:  # noqa: BLE001
            self._log(f'删除配置方案失败: {e}')

    def _profile_export(self):
        name = str(self.var_profile_sel.get()).strip() if hasattr(self, 'var_profile_sel') else ''
        if not name:
            self._log('配置方案：先选一个方案再导出')
            return
        try:
            from tkinter import filedialog
            out = filedialog.asksaveasfilename(
                parent=self.master, title='导出配置方案', defaultextension='.zip',
                initialfile=f'{name}.zip', filetypes=[('配置方案 zip', '*.zip')])
            if not out:
                return
            path = self._profile_store().export_profile(name, out)
            self._log(f'配置方案已导出：{path}')
        except Exception as e:  # noqa: BLE001
            self._log(f'导出配置方案失败: {e}')

    def _profile_import(self):
        try:
            from tkinter import filedialog
            path = filedialog.askopenfilename(parent=self.master, title='导入配置方案',
                                              filetypes=[('配置方案 zip', '*.zip')])
            if not path:
                return
            pr = self._profile_store().import_profile(path)
            self._refresh_profiles()
            self.var_profile_sel.set(pr.name)
            self._log(f'配置方案已导入：{pr.summary()}')
        except Exception as e:  # noqa: BLE001
            self._log(f'导入配置方案失败: {e}')

    # ── 窗口适配（候选窗口 / 账号窗口）────────────────────────────────────
    def _refresh_window_candidates(self):
        def work():
            try:
                from bso_gi.win32.window import AZUR_PROMILIA, list_candidate_windows
                wins = list_candidate_windows(AZUR_PROMILIA)
                vals = [f"0x{int(w.hwnd):X}  {(w.title or '')[:54]}" for w in wins]
            except Exception as e:  # noqa: BLE001
                vals = []
                self._log(f'读取候选窗口失败: {e}')

            def apply():
                try:
                    self.cb_win_cands.configure(values=vals)
                    if vals:
                        self.var_win_hwnd.set(vals[0])
                    self.lbl_window_status.configure(text=f'找到 {len(vals)} 个候选游戏窗口')
                except Exception:  # noqa: BLE001
                    pass
            try:
                self.after(0, apply)
            except Exception:  # noqa: BLE001
                pass
        self._log('正在查找游戏窗口…')
        threading.Thread(target=work, daemon=True).start()

    def _save_account_window(self):
        raw = str(self.var_win_hwnd.get()).strip()
        m = re.match(r'^(0x[0-9A-Fa-f]+|\d+)', raw)
        hwnd = int(m.group(1), 0) if m else 0
        title = str(self.var_win_title.get()).strip()
        if not hwnd and not title:
            self._log('账号窗口：候选列表为空时请先点「刷新候选」，或填标题包含')
            return
        try:
            data = load_app_cfg(self.config_dir)
            win = data.get('window')
            if not isinstance(win, dict):
                win = {}
                data['window'] = win
            if hwnd:
                win['hwnd'] = int(hwnd)
            win['title_match'] = title
            win['remember_last'] = bool(self.var_win_remember.get())
            save_app_cfg(data, self.config_dir)
            self.lbl_window_status.configure(
                text=f'账号窗口：hwnd=0x{hwnd:X}' if hwnd else f'账号窗口：按标题包含「{title}」')
            self._log(f'账号窗口已保存：hwnd=0x{hwnd:X} 标题包含「{title}」 记住上次={bool(self.var_win_remember.get())}（重启 BsoGI 生效）')
        except Exception as e:  # noqa: BLE001
            self._log(f'保存账号窗口失败: {e}')

    # ── 定时任务（configs/schedules.yaml）──────────────────────────────────
    def _refresh_schedules(self):
        frame = getattr(self, '_sched_rows_frame', None)
        if frame is None:
            return
        for w in frame.winfo_children():
            w.destroy()
        self._sched_rows = []
        try:
            from bso_gi.schedules import load_schedules
            entries = load_schedules(self.config_dir)
        except Exception as e:  # noqa: BLE001
            entries = []
            self._log(f'读取定时任务失败: {e}')
        running = False
        try:
            if self.schedule_runner is not None:
                running = bool(self.schedule_runner.is_running)
        except Exception:  # noqa: BLE001
            running = False
        if hasattr(self, 'lbl_schedule_status'):
            self.lbl_schedule_status.configure(
                text=('后台检查：运行中' if running else '后台检查：未启动（正常启动 BsoGI 后自动开始）')
                + f' · 共 {len(entries)} 条')
        if not entries:
            tk.Label(frame, text='还没有定时任务。在下面填名称 / 时间 HH:MM / 动作，点「添加/保存」。',
                     bg=CARD, fg=DIM, font=(FONT, 9)).pack(anchor='w', pady=4)
            return
        for ent in entries:
            row = tk.Frame(frame, bg=CARD)
            row.pack(fill='x', pady=2)
            var = tk.BooleanVar(value=bool(ent.enabled))
            tk.Checkbutton(row, variable=var, bg=CARD, activebackground=CARD, selectcolor=CARD,
                           command=lambda n=ent.name, v=var: self._schedule_toggle(n, v.get()),
                           ).pack(side='left')
            tk.Label(row, text=ent.summary(), bg=CARD, fg=TEXT, font=(FONT, 9),
                     anchor='w').pack(side='left', padx=(4, 8))
            self._btn(row, text='删除', command=lambda n=ent.name: self._schedule_delete(n),
                      bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE, radius=10,
                      padx=8, pady=3).pack(side='right', padx=(0, 4))
            self._btn(row, text='编辑', command=lambda e=ent: self._schedule_fill_form(e),
                      bg=CARD2, fg=TEXT, hover='#e6e9f0', active=BLUE, radius=10,
                      padx=8, pady=3).pack(side='right', padx=(0, 4))
            self._sched_rows.append({'entry': ent, 'var': var})

    def _schedule_fill_form(self, ent):
        try:
            self.var_sch_name.set(ent.name)
            self.var_sch_time.set(ent.time)
            self.var_sch_days.set(','.join(str(d) for d in ent.days) if len(ent.days) < 7 else '')
            self.var_sch_action.set(ent.action)
        except Exception:  # noqa: BLE001
            pass

    def _schedule_save(self):
        try:
            from bso_gi.schedules import schedule_from_dict, schedule_upsert_item
            days_txt = self.var_sch_days.get().strip()
            data = {
                'name': self.var_sch_name.get().strip(),
                'enabled': True,
                'time': self.var_sch_time.get().strip(),
                'action': self.var_sch_action.get().strip(),
            }
            if days_txt:
                data['days'] = [int(x) for x in re.split(r'[,，\s]+', days_txt) if x.strip()]
            # 同名的已有条目编辑时保留原开关状态
            try:
                from bso_gi.schedules import load_schedules
                old = next((e for e in load_schedules(self.config_dir) if e.name == data['name']), None)
                if old is not None:
                    data['enabled'] = bool(old.enabled)
            except Exception:  # noqa: BLE001
                pass
            schedule_from_dict(data)
            schedule_upsert_item(data, self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'保存定时任务失败：{e}')
            return False
        self._log(f"定时任务已保存：{data['name']} {data['time']}")
        self._refresh_schedules()
        return True

    def _schedule_toggle(self, name, enabled):
        try:
            from bso_gi.schedules import schedule_set_enabled
            ok = schedule_set_enabled(name, bool(enabled), self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'保存定时任务开关失败：{e}')
            return False
        self._log(f"定时任务 {name}：{'开启' if enabled else '关闭'}")
        return bool(ok)

    def _schedule_delete(self, name):
        try:
            from bso_gi.schedules import schedule_delete_item
            ok = schedule_delete_item(name, self.config_dir)
        except Exception as e:  # noqa: BLE001
            self._log(f'删除定时任务失败：{e}')
            return False
        self._log(f'已删除定时任务：{name}')
        self._refresh_schedules()
        return bool(ok)

    # ── 运行统计导出 ────────────────────────────────────────────────────────
    def _export_sessions(self, fmt):
        try:
            from bso_gi.session import export_sessions
            path = export_sessions(fmt)
        except Exception as e:  # noqa: BLE001
            self._log(f'导出统计失败：{e}')
            return None
        self._log(f'运行统计已导出（{fmt.upper()}）：{path}')
        try:
            self.lbl_export_status.configure(text=f'已导出：{path}')
        except Exception:  # noqa: BLE001
            pass
        return path

    def _export_sessions_csv(self):
        return self._export_sessions('csv')

    def _export_sessions_json(self):
        return self._export_sessions('json')

    # ── 后台服务：定时任务检查 + 全局热键 ──────────────────────────────────
    def _start_services(self):
        # 定时任务：后台线程每分钟检查 configs/schedules.yaml
        try:
            from bso_gi.schedules import ScheduleRunner
            self.schedule_runner = ScheduleRunner(
                config_dir=self.config_dir, coordinator=getattr(self, 'coordinator', None),
                on_event=self._on_schedule_event)
            self.schedule_runner.start()
            self._log('定时任务：后台检查已启动（configs/schedules.yaml）')
        except Exception as e:  # noqa: BLE001
            self._log(f'定时任务后台启动失败：{e}')
        try:
            self._refresh_schedules()
        except Exception:  # noqa: BLE001
            pass
        # 全局热键：默认 F9 = 开始/停止一条龙
        try:
            from bso_gi.hotkey import HotkeyManager
            cfg = load_app_cfg(self.config_dir)
            hk = cfg_get(cfg, 'hotkey', {}) or {}
            if not isinstance(hk, dict):
                hk = {}
            spec = str(hk.get('toggle_pipeline') or HOTKEY_DEFAULTS.get('toggle_pipeline') or '').strip()
            mgr = HotkeyManager(on_error=lambda msg: self._log(f'[热键] {msg}'))
            self.hotkey_manager = mgr
            jobs = (
                ('toggle_pipeline', '开始/停止一条龙', spec),
                ('continue_route', '继续路线',
                 str(hk.get('continue_route') or HOTKEY_DEFAULTS.get('continue_route') or '').strip()),
            )
            registered = 0
            for key, label, hk_spec in jobs:
                if not hk_spec:
                    self._log(f'热键 {key} 没配置，跳过注册')
                    continue
                ok = mgr.register(hk_spec, lambda k=key: self._on_hotkey(k))
                registered += 1
                snap = mgr.snapshot()
                conflicts = snap.get('conflicts') or []
                if conflicts:
                    self._log(f'热键 {hk_spec}（{label}）注册冲突，已跳过：{conflicts}')
                elif ok:
                    self._log(f'热键已注册：{hk_spec} = {label}')
            if registered:
                mgr.start()
        except Exception as e:  # noqa: BLE001
            self._log(f'热键注册失败（不影响使用）：{e}')

    def _on_schedule_event(self, ev):
        try:
            kind = str((ev or {}).get('kind') or '')
            name = (ev or {}).get('name') or ''
            action = (ev or {}).get('action') or ''
            msg = (ev or {}).get('message') or ''
            if kind == 'fire':
                if bool((ev or {}).get('ok')):
                    self._log(f'定时任务[{name}] 到点触发：{action}')
                else:
                    self._log(f'定时任务[{name}] 到点但本次未提交（忙/被拒绝）：{action}')
            elif kind == 'error':
                self._log(f'定时任务[{name}] 执行失败：{msg}')
            elif kind == 'skipped':
                self._log(f'定时任务[{name}] 到点但本次未提交（忙/被拒绝）：{action}')
        except Exception:  # noqa: BLE001
            pass

    def _on_hotkey(self, name):
        """热键线程回调：切回主线程执行。"""
        def _do():
            if name == 'toggle_pipeline':
                self._toggle_pipeline_hotkey()
            elif name == 'continue_route':
                self._continue_route_clicked()
        try:
            self.after(0, _do)
        except Exception:  # noqa: BLE001
            pass

    def _toggle_pipeline_hotkey(self):
        coord = getattr(self, 'coordinator', None)
        if coord is None:
            self._log('热键：任务协调器不可用')
            return False
        try:
            snap = coord.snapshot()
            state = str(snap.get('state') or 'idle')
        except Exception:  # noqa: BLE001
            state = 'idle'
        if state in ('running', 'paused', 'stopping'):
            self._log(f'热键 F9：停止当前运行（状态 {state}）')
            threading.Thread(target=lambda: coord.stop(timeout=3.0), daemon=True).start()
            return True
        self._log('热键 F9：开始一条龙')
        return bool(self._run_pipeline())

    def _continue_route_clicked(self):
        """按钮 / 热键：通知大世界路线执行器从闪光暂停点继续。"""
        try:
            from bso_gi.tasks.routes import request_route_continue
            request_route_continue()
        except Exception as e:  # noqa: BLE001
            self._log(f'发送「继续路线」指令失败：{e}')
            return False
        self._log('已发送「继续路线」指令')
        return True

    def _save_notify_setting(self):
        try:
            data = load_app_cfg(self.config_dir)
            cfg_set(data, 'notify.enabled', bool(self.var_notify_enabled.get()))
            save_app_cfg(data, self.config_dir)
            self._log(f'通知：{"开启" if self.var_notify_enabled.get() else "关闭"}（运行日志'
                      + (' + webhook' if cfg_get(load_app_cfg(self.config_dir), 'notify.url', '') else '')
                      + '）')
        except Exception as e:  # noqa: BLE001
            self._log(f'保存通知开关失败: {e}')

    def _on_recognition(self, rec):
        """flow 引擎识别结果 → 主线程 Overlay 识别框（红=recognize，绿=expect）。"""
        try:
            self.after(0, lambda r=dict(rec): self._show_recognition_boxes(r))
        except Exception:  # noqa: BLE001
            pass

    def _show_recognition_boxes(self, rec):
        ov = getattr(self, '_overlay', None)
        if ov is None:
            return
        var = getattr(self, 'var_dev_boxes', None)
        if var is None or not bool(var.get()):
            return
        try:
            keep = getattr(self, '_recent_recognition', [])
            keep.append(rec)
            self._recent_recognition = keep[-8:]
            ov.set_recognition_boxes(self._recent_recognition)
        except Exception:  # noqa: BLE001
            pass

    def _toggle_dev_boxes(self):
        """开发者页「识别框叠加」开关：开启后才把识别结果画到 overlay，关闭时清空。"""
        on = False
        try:
            on = bool(self.var_dev_boxes.get())
        except Exception:  # noqa: BLE001
            pass
        try:
            if getattr(self, 'coordinator', None) is not None:
                self.coordinator.on_recognition = self._on_recognition
        except Exception:  # noqa: BLE001
            pass
        try:
            ov = getattr(self, '_overlay', None)
            if ov is not None:
                ov.set_recognition_boxes(getattr(self, '_recent_recognition', []) if on else [])
        except Exception:  # noqa: BLE001
            pass
        self._log('识别框叠加：' + ('开启（仅调试用）' if on else '关闭'))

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

    # ── 设置页：检查更新 / 打开下载页 ────────────────────────────────────
    def _set_update_status(self, text, color=None):
        try:
            self.lbl_update_status.configure(text=str(text), fg=color or DIM)
        except Exception:  # noqa: BLE001
            pass

    def _open_update_download(self):
        url = str(getattr(self, '_update_download_url', '') or '').strip()
        if not url:
            self._log('还没有可打开的下载页：请先点「检查更新」')
            return False
        try:
            webbrowser.open(url)
            self._log(f'已打开下载页：{url}')
            return True
        except Exception as e:  # noqa: BLE001
            self._log(f'打开下载页失败：{e}')
            self._set_update_status(f'打开下载页失败：{e}', '#c62828')
            return False

    def _apply_update_result(self, current, release=None, error=None):
        """检查更新结果上屏（主线程）：成功显示已是最新/发现新版本，失败只提示不崩。"""
        try:
            if error is not None:
                self._update_download_url = ''
                self._set_update_status(f'检查更新失败：{error}', '#c62828')
                try:
                    self.btn_update_download.set_enabled(False)
                except Exception:  # noqa: BLE001
                    try:
                        self.btn_update_download.configure(state='disabled')
                    except Exception:
                        pass
                self._log(f'检查更新失败：{error}')
                return {'has_update': False, 'message': f'检查更新失败：{error}',
                        'html_url': '', 'latest': ''}
            info = evaluate_update(current, release or {})
            self._update_download_url = str(info.get('html_url') or '')
            try:
                self.lbl_update_version.configure(text=f'当前版本：v{current}')
            except Exception:  # noqa: BLE001
                pass
            self._set_update_status(info.get('message') or '', GREEN if info.get('has_update') else DIM)
            enabled = bool(self._update_download_url)
            try:
                self.btn_update_download.set_enabled(enabled)
            except Exception:  # noqa: BLE001
                try:
                    self.btn_update_download.configure(state='normal' if enabled else 'disabled')
                except Exception:
                    pass
            self._log(info.get('message') or '')
            return info
        except Exception as e:  # noqa: BLE001
            self._set_update_status(f'检查更新失败：{e}', '#c62828')
            return {'has_update': False, 'message': f'检查更新失败：{e}',
                    'html_url': '', 'latest': ''}

    def _check_update(self, api_url=None, opener=None):
        """后台线程请求 GitHub latest release → 回主线程更新界面（不阻塞 UI，失败只提示）。"""
        if getattr(self, '_update_checking', False):
            self._log('正在检查更新，请稍候…')
            return False
        self._update_checking = True
        current = app_version()
        self._set_update_status('正在检查更新…', DIM)
        self._log('正在检查更新…')
        try:
            self.btn_check_update.set_enabled(False)
        except Exception:  # noqa: BLE001
            try:
                self.btn_check_update.configure(state='disabled')
            except Exception:
                pass

        def work():
            release = None
            err = None
            try:
                release = fetch_latest_release(api_url or APP_UPDATE_API_URL, opener=opener)
            except Exception as e:  # noqa: BLE001
                err = str(e) or type(e).__name__

            def apply():
                self._update_checking = False
                try:
                    self.btn_check_update.set_enabled(True)
                except Exception:  # noqa: BLE001
                    try:
                        self.btn_check_update.configure(state='normal')
                    except Exception:
                        pass
                self._apply_update_result(current, release, err)

            try:
                self.master.after(0, apply)
            except Exception:  # noqa: BLE001
                self._update_checking = False
        threading.Thread(target=work, daemon=True, name='BsoGI-update-check').start()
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
    def _open_tools(self): self._show_page('developer')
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
            # flow 识别结果只在开发者页打开「识别框叠加」后显示（默认关闭，由 _show_recognition_boxes 判定）
            try:
                if getattr(self, 'coordinator', None) is not None:
                    self.coordinator.on_recognition = self._on_recognition
            except Exception:  # noqa: BLE001
                pass
            # 点击动效层（透明穿透）：任务每次点击 → 在点击位置闪一圈
            try:
                from gui_clickfx import ClickFX
                from bso_gi import feedback as _fb
                self._clickfx = ClickFX(self.master, w.hwnd)
                _fb.set_click_feedback(self._clickfx.flash)
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            self._log(f'叠加层挂载失败: {e}')

    def _elevate_and_launch(self, path: str):
        """非管理员起不了启动器 → 走 start.bat 自动提权（弹一次 UAC，不弹黑框）。

        冻结 exe 没有 start.bat：用 ShellExecuteW(runas) 以管理员重启 exe（不开参数，
        和源码版 start.bat 无参提权重开 GUI 的做法一致；新窗口里再点启动）。
        """
        # 重启 / 提权前先把手头有未保存改动的配置落盘
        try:
            _cfg_flush_all()
        except Exception:  # noqa: BLE001
            pass
        if getattr(sys, 'frozen', False):
            try:
                import ctypes
                rc = ctypes.windll.shell32.ShellExecuteW(
                    None, "runas", sys.executable, None, ROOT, 1)
                self._log(f'已请求以管理员身份重新启动（ShellExecuteW={rc}）')
            except Exception as e2:  # noqa: BLE001
                self._log(f'提权启动失败: {e2}')
            return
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
                          values=['auto', 'wgc', 'bitblt', 'printwindow', 'dxgi', 'mss'])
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
            logging.getLogger(__name__).exception('任务列表加载失败: %s', e)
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
        for i, (name, cls) in enumerate(
                (n, c) for n, c in registry.items()
                if not getattr(c, 'hide_in_task_list', False)):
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
        desc = tk.Label(mid, text=cls.description, bg=CARD, fg=DIM, font=(FONT, 9),
                        anchor='w', justify='left', wraplength=430)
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
            ('宏与流程包', [('录制宏', self._macro_record), ('停止录制', self._macro_stop),
                        ('回放宏', self._macro_play), ('流程/任务列表', self._dev_library_list),
                        ('导入配置包', self._bundle_import), ('导出全部配置', self._bundle_export_all),
                        ('导出一条龙', self._bundle_export_onedragon)]),
        ]
        for i, (title, actions) in enumerate(sections):
            head = self._section(parent, title, top=14 if i == 0 else 6)
            row = tk.Frame(head, bg=CARD); row.pack(fill='x', padx=18, pady=12)
            for text, fn in actions:
                self._btn(row, text=text, command=fn, padx=10, pady=6).pack(side='left', padx=(0, 6))
        out = tk.LabelFrame(parent, text='输出', bg=CARD, fg=DIM, bd=0); out.pack(fill='both', expand=True, padx=24, pady=(6, 10))
        self.txt_tool = self._text(out, height=8); self.txt_tool.pack(fill='both', expand=True, padx=10, pady=8)
        # 开发者工具：识别框叠加（默认关）、区域标定器、保存当前截图
        head_dev = self._section(parent, '开发者工具', '识别框叠加默认关闭；区域标定拖选后 x,y,w,h 复制到剪贴板；截图存 logs/frames', top=6)
        drow = tk.Frame(head_dev, bg=CARD); drow.pack(fill='x', padx=18, pady=10)
        self.var_dev_boxes = tk.BooleanVar(value=False)
        tk.Checkbutton(drow, text='识别框叠加（调试，默认关）', variable=self.var_dev_boxes,
                       command=self._toggle_dev_boxes, bg=CARD, fg=TEXT, activebackground=CARD,
                       selectcolor=CARD, font=(FONT, 9)).pack(side='left', padx=(0, 14))
        self._btn(drow, text='区域标定器（拖选）', command=self._region_picker_live, bg=CARD2, fg=TEXT,
                  hover='#e6e9f0', active=BLUE, radius=10, padx=10, pady=6).pack(side='left', padx=(0, 6))
        self._btn(drow, text='保存当前截图', command=self._dev_save_screenshot, bg=CARD2, fg=TEXT,
                  hover='#e6e9f0', active=BLUE, radius=10, padx=10, pady=6).pack(side='left')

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
            # 游戏内叠加层同步显示最近几行日志（实时流程，跟右边/日志页一致）
            try:
                ov = getattr(self, '_overlay', None)
                if ov is not None:
                    self._ov_lines = [str(m)[:36] for m in (getattr(self, '_ov_lines', []) + [msg])[-2:]]
                    ov.set_lines(['BsoGI · 助手'] + self._ov_lines)
            except Exception:  # noqa: BLE001
                pass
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
            logging.getLogger(__name__).info('任务列表：注册 %d 个任务', len(registry))
        except Exception as e:  # noqa: BLE001
            logging.getLogger(__name__).exception('任务加载失败: %s', e)
            self._log(f'任务加载失败: {e}')
            registry = {}
        for name, cls in registry.items():
            if getattr(cls, 'hide_in_task_list', False):
                continue  # 已并入一条线的子任务不在独立任务列表里显示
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
        try:
            self._rebuild_task_cards(registry)
            logging.getLogger(__name__).info('任务卡片：已显示 %d 张', len(self._task_cards))
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).exception('任务卡片加载失败')
            raise

    def _refresh_history(self):
        try:
            from bso_gi.session import SessionStore
            s = SessionStore(); s.load_today(); self.txt_hist.delete('1.0', 'end'); self.txt_hist.insert('end', s.render_summary() + '\n\n最近：\n' + s.render(8))
        except Exception as e:
            if hasattr(self, 'txt_hist'): self.txt_hist.delete('1.0', 'end'); self.txt_hist.insert('end', f'读取运行记录失败: {e}')

    def _run_tool(self, script, *args):
        if getattr(sys, 'frozen', False):
            # 打包版没有外部 Python 解释器可跑 tools/*.py；这些按钮在 exe 里提示用源码版/命令行
            self._log(f'打包版不提供外部工具脚本（需要时请用源码版/命令行）：{script}')
            return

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

    # ── 宏录制回放（bso_gi/macro.py）────────────────────────────────────────
    def _macro_record(self):
        from bso_gi.macro import macro_dir
        default = time.strftime('macro-%H%M%S')
        name = simpledialog.askstring('录制宏', '宏名称（存到 configs/macros/<名称>.json）：', initialvalue=default, parent=self.master)
        if not name or not str(name).strip():
            return
        try:
            secs = float(simpledialog.askstring('录制宏', '录制秒数（这段时间去游戏里操作）：', initialvalue='10', parent=self.master) or '10')
        except Exception:  # noqa: BLE001
            secs = 10.0
        stop_event = threading.Event()
        self._macro_stop_event = stop_event

        def work():
            try:
                from bso_gi.macro import record_live
                record_live(str(name).strip(), secs, directory=macro_dir(self.config_dir),
                            logger=self._log, stop_event=stop_event)
            except Exception as e:  # noqa: BLE001
                self._log(f'录制宏失败: {e}')
        self._log(f'开始录制宏 {name}（{secs:.0f} 秒）')
        threading.Thread(target=work, daemon=True).start()

    def _macro_stop(self):
        ev = getattr(self, '_macro_stop_event', None)
        if ev is not None:
            ev.set()
            self._log('正在停止宏录制（保存已录步骤）…')
        else:
            self._log('当前没有在录制宏')

    def _macro_play(self):
        from bso_gi.macro import list_macros, load_macro, macro_dir, replay_macro
        names = list_macros(macro_dir(self.config_dir))
        if not names:
            self._log('还没有宏：先点「录制宏」')
            return
        name = simpledialog.askstring('回放宏', f'宏名称（已有：{", ".join(names)}）：', initialvalue=names[0], parent=self.master)
        if not name or not str(name).strip():
            return

        def work():
            try:
                macro = load_macro(str(name).strip(), directory=macro_dir(self.config_dir))
            except Exception as e:  # noqa: BLE001
                self._log(f'回放宏失败: {e}')
                return
            try:
                from bso_gi.app import App
                app = App()
                app.start_resources()
                try:
                    ctx = app.new_context(run_id='macro')
                    res = replay_macro(macro, ctx.input, grab=ctx.grab, logger=self._log)
                finally:
                    app.stop_resources()
                self._log(f'宏回放{"完成" if res.ok else "失败"}：{res.executed}/{res.total} 步' +
                          (f' — {res.error}' if res.error else ''))
            except Exception as e:  # noqa: BLE001
                self._log(f'回放宏失败: {e}')
        self._log(f'开始回放宏 {name}')
        threading.Thread(target=work, daemon=True).start()

    # ── 流程/任务配置包导入导出（bso_gi/flow_io.py）──────────────────────────
    def _dev_library_list(self):
        try:
            from bso_gi.flow_io import list_flows, list_task_configs
            flows = list_flows(self.config_dir)
            tasks = list_task_configs(self.config_dir)
            text = f'流程（{len(flows)}）：{", ".join(flows) or "（空）"}    任务配置（{len(tasks)}）：{", ".join(tasks) or "（空）"}'
            self._log(text)
            if hasattr(self, 'txt_tool'):
                self.txt_tool.insert('end', text + '\n')
                self.txt_tool.see('end')
            return flows, tasks
        except Exception as e:  # noqa: BLE001
            self._log(f'读取流程/任务列表失败: {e}')
            return [], []

    def _bundle_import(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.master, title='导入流程/任务配置包',
                                          filetypes=[('配置包 (zip/json)', '*.zip *.json'), ('所有文件', '*.*')])
        if not path:
            return
        try:
            from bso_gi.flow_io import import_bundle
            res = import_bundle(path, self.config_dir)
            self._log('配置包' + res.summary())
            self._dev_library_list()
            try:
                self._reload_tasks()
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            self._log(f'导入配置包失败：{e}（现有配置未改动）')

    def _bundle_export(self, kind: str, name: str = ''):
        from tkinter import filedialog
        from bso_gi.flow_io import export_bundle
        default = f'bso-{kind or "all"}-{time.strftime("%Y%m%d-%H%M%S")}.zip'
        out = filedialog.asksaveasfilename(parent=self.master, title='导出配置包', defaultextension='.zip',
                                           initialfile=default, filetypes=[('配置包 zip', '*.zip')])
        if not out:
            return
        try:
            path = export_bundle(self.config_dir, kind, name, out)
            self._log(f'配置包已导出：{path}')
        except Exception as e:  # noqa: BLE001
            self._log(f'导出配置包失败: {e}')

    def _bundle_export_all(self):
        self._bundle_export('all')

    def _bundle_export_onedragon(self):
        self._bundle_export('onedragon')

    # ── 开发者工具：截图 / 区域标定器 ──────────────────────────────────────
    def _grab_dev_frame(self):
        from bso_gi.win32.window import AZUR_PROMILIA, find_game_window
        from bso_gi.capture import ScreenCapture
        w = find_game_window(AZUR_PROMILIA)
        if w is None:
            raise RuntimeError('没有找到游戏窗口')
        cap = ScreenCapture(w.hwnd, 'auto')
        try:
            frame = cap.grab()
        finally:
            try:
                cap.stop()
            except Exception:  # noqa: BLE001
                pass
        return frame.image

    def _dev_save_screenshot(self):
        def work():
            try:
                import cv2
                img = self._grab_dev_frame()
                d = os.path.join(ROOT, 'logs', 'frames')
                os.makedirs(d, exist_ok=True)
                path = os.path.join(d, time.strftime('dev-shot-%Y%m%d-%H%M%S.png'))
                cv2.imwrite(path, img)
                self._log(f'截图已保存：{path}（{img.shape[1]}x{img.shape[0]}）')
            except Exception as e:  # noqa: BLE001
                self._log(f'保存截图失败: {e}')
        self._log('正在抓取当前游戏画面…')
        threading.Thread(target=work, daemon=True).start()

    def _region_picker_live(self):
        def work():
            try:
                img = self._grab_dev_frame()
            except Exception as e:  # noqa: BLE001
                self._log(f'区域标定器：抓图失败 {e}')
                return
            try:
                self.after(0, lambda im=img: self._open_region_picker(im))
            except Exception:  # noqa: BLE001
                pass
        self._log('区域标定器：正在抓取当前截图…')
        threading.Thread(target=work, daemon=True).start()

    def _open_region_picker(self, image):
        """截图预览里拖选矩形 → 1920x1080 参考坐标 x,y,w,h → 剪贴板。"""
        try:
            from PIL import Image, ImageTk
            from bso_gi.input.coords import unscale_point
            from bso_gi.region_tool import normalize_region
            arr = image
            try:
                arr = image[:, :, ::-1]  # BGR → RGB
            except Exception:  # noqa: BLE001
                pass
            pil = Image.fromarray(arr)
            h, w = pil.size[1], pil.size[0]
            scale = min(1.0, 980.0 / w, 560.0 / h)
            dw, dh = max(1, int(w * scale)), max(1, int(h * scale))
            disp = pil.resize((dw, dh)) if scale != 1.0 else pil
            photo = ImageTk.PhotoImage(disp)
            self._region_photo = photo
            top = tk.Toplevel(self.master)
            top.title(f'区域标定器 — {w}x{h}，拖选区域')
            top.configure(bg=CARD)
            if hasattr(self, 'icon') and self.icon:
                try:
                    top.iconphoto(False, self.icon)
                except Exception:  # noqa: BLE001
                    pass
            cv = tk.Canvas(top, width=dw, height=dh, cursor='crosshair', highlightthickness=0)
            cv.pack(padx=10, pady=(10, 4))
            cv.create_image(0, 0, anchor='nw', image=photo)
            info = tk.Label(top, text='按住左键拖选一个矩形，松开后自动复制 x,y,w,h 到剪贴板', bg=CARD, fg=DIM, font=(FONT, 9))
            info.pack(anchor='w', padx=10)
            res_var = tk.StringVar(value='')
            erow = tk.Frame(top, bg=CARD); erow.pack(fill='x', padx=10, pady=(4, 10))
            tk.Label(erow, text='区域', bg=CARD, fg=DIM, font=(FONT, 9)).pack(side='left')
            ttk.Entry(erow, textvariable=res_var, width=26).pack(side='left', padx=6)
            state = {'x0': 0, 'y0': 0, 'rect': None}

            def on_press(ev):
                state['x0'], state['y0'] = int(ev.x), int(ev.y)
                if state['rect'] is not None:
                    cv.delete(state['rect'])
                state['rect'] = cv.create_rectangle(ev.x, ev.y, ev.x, ev.y, outline='#ff3030', width=2)

            def on_drag(ev):
                if state['rect'] is not None:
                    cv.coords(state['rect'], state['x0'], state['y0'], ev.x, ev.y)

            def on_release(ev):
                x0, y0 = min(state['x0'], int(ev.x)), min(state['y0'], int(ev.y))
                x1, y1 = max(state['x0'], int(ev.x)), max(state['y0'], int(ev.y))
                if x1 - x0 < 2 or y1 - y0 < 2:
                    info.configure(text='区域太小，请重新拖选')
                    return
                nx0, ny0 = int(round(x0 / scale)), int(round(y0 / scale))
                nx1, ny1 = int(round(x1 / scale)), int(round(y1 / scale))
                rx0, ry0 = unscale_point(nx0, ny0, (w, h))
                rx1, ry1 = unscale_point(nx1, ny1, (w, h))
                rx, ry, rw, rh = normalize_region(rx0, ry0, rx1, ry1)
                text = f'{rx},{ry},{rw},{rh}'
                res_var.set(text)
                try:
                    top.clipboard_clear(); top.clipboard_append(text); top.update()
                except Exception:  # noqa: BLE001
                    pass
                info.configure(text=f'已复制到剪贴板：{text}（截图 {w}x{h} → 参考 1920x1080）')
                self._log(f'[区域标定] x,y,w,h = {text}（已复制到剪贴板）')

            cv.bind('<ButtonPress-1>', on_press)
            cv.bind('<B1-Motion>', on_drag)
            cv.bind('<ButtonRelease-1>', on_release)
        except Exception as e:  # noqa: BLE001
            self._log(f'区域标定器打开失败: {e}')

    def _region_pick_math(self, x0, y0, x1, y1, native_size):
        """标定器坐标换算（可单测）：预览像素已还原为截图坐标，再反算到 1920x1080。"""
        from bso_gi.input.coords import unscale_point
        from bso_gi.region_tool import normalize_region
        rx0, ry0 = unscale_point(x0, y0, native_size)
        rx1, ry1 = unscale_point(x1, y1, native_size)
        return normalize_region(rx0, ry0, rx1, ry1)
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

    def _wait_game_ready_then_run(self, name, timeout=240):
        """等游戏真的进入「游戏内画面」（main_hud / home_inside / home_hub）再触发任务。"""
        import time as _t
        from bso_gi.capture import ScreenCapture
        from bso_gi.capture.frame import Frame
        from bso_gi.win32.window import AZUR_PROMILIA, find_game_window
        try:
            from bso_gi.vision.screen_state import detect_state
        except Exception:  # noqa: BLE001
            detect_state = None
        t0 = _t.time()
        while _t.time() - t0 < timeout:
            _t.sleep(2.0)
            w = find_game_window(AZUR_PROMILIA)
            if w is None:
                continue
            st = "unknown"
            try:
                with ScreenCapture(w.hwnd) as cap:
                    img = cap.grab().image
                if detect_state is not None:
                    st = detect_state(Frame(image=img))[0]
            except Exception:  # noqa: BLE001
                continue
            if st not in ("title", "loading", "unknown"):
                # 只要不是标题/加载/未知 —— 大世界(main_hud)、家园(home_*)、菜单、邮件…都是「已进游戏」
                self._log(f"游戏已就绪（{st}）→ 运行任务")
                try:
                    self.master.after(0, lambda n=name: self._run_task_now(n))
                except Exception:  # noqa: BLE001
                    pass
                return
        self._log("等游戏就绪超时，任务未启动")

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
        # 没开游戏 / 还在标题画面·加载中 → 先拉起并等「真正进入游戏」再跑任务
        try:
            from bso_gi.win32.window import AZUR_PROMILIA, find_game_window
            w = find_game_window(AZUR_PROMILIA)
            ready = False
            if w is not None:
                try:
                    from bso_gi.capture import ScreenCapture
                    from bso_gi.capture.frame import Frame
                    from bso_gi.vision.screen_state import detect_state
                    with ScreenCapture(w.hwnd) as cap:
                        _img = cap.grab().image
                    _st = detect_state(Frame(image=_img))[0]
                    ready = _st not in ("title", "loading", "unknown")
                except Exception:  # noqa: BLE001
                    ready = True
            if not ready:
                self._log('游戏未就绪（没开或还在标题/加载）→ 先拉起并等待就绪')
                if w is None:
                    self._launch_game()
                try:
                    threading.Thread(target=self._wait_game_ready_then_run,
                                     args=(name,), daemon=True).start()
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
