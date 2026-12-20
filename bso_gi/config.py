"""配置体系：分层 YAML + 热重载 + 原子落盘。

```
configs/
├── app.yaml              全局（抓图后端、输入后端、日志级别、热键、启动、通知）
├── devices.json          探测结果缓存（哪个后端对这个游戏有效）
└── tasks/
    ├── daily_commission.yaml
    ├── home.yaml
    └── ...
```

所有配置都有默认值，缺文件也能跑。持久化这块有三条保证（都是「跑一整晚」
不出事的正确性要求，不是风格问题）：

1. **原子写**：所有配置写入都走「同目录临时文件 → flush + fsync →
   ``os.replace`` 覆盖」。写到一半崩溃 / 断电，原文件还是完整的旧版本，
   不会留下半截 YAML。临时文件带 pid + 随机后缀，Windows 上目标被短暂
   占用时自动重试几次。对外导出的函数：``atomic_write_text`` /
   ``atomic_write_json`` / ``atomic_write_yaml`` / ``dump_yaml`` / ``read_yaml``。
2. **读时容错**：缺字段用默认值；字段类型 / 取值范围不对 → 记警告并回退
   默认值，不崩；**未知字段（段内、顶层都算）原样保留**，下次保存还在。
   这样新版 GUI 写的字段不会因为旧核心保存一次就丢掉。
3. **保存前校验 + 版本**：``AppConfig.validate()`` 检查每个字段的类型 /
   范围 / 枚举和几个跨字段约束；``save()`` 校验失败抛 ``ConfigError``
   且不碰原文件。``schema_version`` 记录配置结构版本（旧文件没有这个
   字段 → 按 v0 读入并升到当前版本；比程序新的版本只记警告，未知字段
   照样保留）。

退出落盘：``AppConfig.load()`` 之后改了字段，调用 ``mark_dirty()``，
``flush_all()`` 会把所有「有未保存改动」的配置原子写回各自路径。
``flush_all`` 已经用 ``atexit`` 注册（进程正常退出自动落盘）；GUI 在
``WM_DELETE_WINDOW`` / 重启 / 切换页面时也可以主动调用它。
"""
from __future__ import annotations

import atexit
import copy
import json
import logging
import math
import os
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, field, asdict, fields
from typing import Any, Mapping, Optional

log = logging.getLogger(__name__)

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


# 路径统一由 bso_gi.paths 解析：源码运行时 ROOT=仓库根；冻结（PyInstaller one-dir）时
# ROOT=exe 同级目录（logs/configs/templates/assets 可写），只读资源在 sys._MEIPASS。
from .paths import (  # noqa: E402
    APP_DIR,
    BUNDLE_DIR,
    CONFIG_DIR,
    LOG_DIR,
    ROOT,
    TASK_DIR,
    TEMPLATE_DIR,
    ensure_user_data,
)

#: 配置结构版本。改动字段语义 / 重命名字段时 +1，并在 AppConfig.from_dict 里加迁移。
CONFIG_SCHEMA_VERSION = 1


class ConfigError(ValueError):
    """配置内容不合法（保存前校验失败等）。"""


# ════════════════════════════════════════════════════════════════════════
# 原子写（导出给别的模块用）
# ════════════════════════════════════════════════════════════════════════
def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _replace_with_retry(src: str, dst: str, retries: int = 5, retry_delay: float = 0.05) -> None:
    """``os.replace`` 带重试：Windows 上目标文件被别的进程短暂占用时会报
    PermissionError，等一下通常就好了。重试用完仍失败则抛出最后一次异常。"""
    attempts = max(1, int(retries))
    last_error: Optional[OSError] = None
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as e:
            last_error = e
            if i >= attempts - 1:
                break
            time.sleep(max(0.0, float(retry_delay)))
    assert last_error is not None
    raise last_error


def atomic_write_text(
    path: str,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str = "\n",
    retries: int = 5,
    retry_delay: float = 0.05,
) -> str:
    """原子写文本文件：同目录临时文件 → flush + fsync → ``os.replace``。

    Args:
        path: 目标文件路径（父目录不存在会自动创建）。
        text: 要写入的文本。
        retries / retry_delay: ``os.replace`` 失败（Windows 文件占用）时的重试次数与间隔。
    Returns:
        目标文件的绝对路径。
    Raises:
        写入或替换失败时抛出 ``OSError``；临时文件会清理掉，原文件保持不动。
    """
    target = os.path.abspath(os.fspath(path))
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, exist_ok=True)
    base = os.path.basename(target)
    tmp = os.path.join(directory, f".{base}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding=encoding, newline=newline) as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:  # pragma: no cover - 某些文件系统不支持 fsync
                pass
        _replace_with_retry(tmp, target, retries=retries, retry_delay=retry_delay)
    except BaseException:
        _remove_quietly(tmp)
        raise
    return target


def atomic_write_bytes(
    path: str,
    data: bytes,
    *,
    retries: int = 5,
    retry_delay: float = 0.05,
) -> str:
    """原子写二进制文件（用于帧图 / npz 等）。逻辑同 ``atomic_write_text``。"""
    target = os.path.abspath(os.fspath(path))
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, exist_ok=True)
    base = os.path.basename(target)
    tmp = os.path.join(directory, f".{base}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:  # pragma: no cover
                pass
        _replace_with_retry(tmp, target, retries=retries, retry_delay=retry_delay)
    except BaseException:
        _remove_quietly(tmp)
        raise
    return target


def atomic_write_json(
    path: str,
    data: Any,
    *,
    indent: int = 2,
    ensure_ascii: bool = False,
    retries: int = 5,
    retry_delay: float = 0.05,
) -> str:
    """原子写 JSON 文件（UTF-8、可读缩进、末尾换行）。序列化失败不会动原文件。"""
    text = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent) + "\n"
    return atomic_write_text(path, text, retries=retries, retry_delay=retry_delay)


def dump_yaml(data: Any, header: str = "") -> str:
    """数据 → YAML 文本（``allow_unicode``、保持字段顺序）。"""
    if yaml is None:
        raise RuntimeError("需要 pyyaml：pip install pyyaml")
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    return (header + text) if header else text


def atomic_write_yaml(
    path: str,
    data: Any,
    *,
    header: str = "",
    retries: int = 5,
    retry_delay: float = 0.05,
) -> str:
    """原子写 YAML 文件：``dump_yaml`` → ``atomic_write_text``。"""
    return atomic_write_text(
        path, dump_yaml(data, header), retries=retries, retry_delay=retry_delay)


def read_yaml(path: str, default: Any = None) -> Any:
    """容错读 YAML：文件不存在 / 空文件 → ``default``；解析失败记警告并返回 ``default``。"""
    if yaml is None or not path:
        return default
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception as e:  # noqa: BLE001 - 坏文件不应该把程序带崩
        log.warning("读取 YAML 失败 %s: %s", path, e)
        return default
    return default if data is None else data


def _read_json(path: str, default: Any = None) -> Any:
    """容错读 JSON（文件不存在 / 解析失败 → ``default``）。"""
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:  # noqa: BLE001
        log.warning("读取 JSON 失败 %s: %s", path, e)
        return default


# ════════════════════════════════════════════════════════════════════════
# 字段校验（读时容错 + 保存前校验共用）
# ════════════════════════════════════════════════════════════════════════
@dataclass(frozen=True)
class FieldSpec:
    """一个配置字段的类型 / 取值范围描述。

    ``kind``：``bool`` / ``int`` / ``float``（接受 int 并转 float）/ ``str`` /
    ``str_list``（列表或元组，元素都是 str）。
    """

    kind: str
    choices: tuple[Any, ...] = ()
    minimum: Optional[float] = None
    maximum: Optional[float] = None


def _check_value(spec: FieldSpec, value: Any) -> tuple[bool, Any, str]:
    """检查一个值是否符合 spec。返回 ``(是否合法, 规范化后的值, 不合法原因)``。"""
    kind = spec.kind
    if kind == "bool":
        if isinstance(value, bool):
            return True, value, ""
        return False, value, f"应为 bool，实际 {type(value).__name__}"
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return False, value, f"应为 int，实际 {type(value).__name__}"
        if spec.minimum is not None and value < spec.minimum:
            return False, value, f"应 >= {spec.minimum}，实际 {value}"
        if spec.maximum is not None and value > spec.maximum:
            return False, value, f"应 <= {spec.maximum}，实际 {value}"
        return True, value, ""
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False, value, f"应为数字，实际 {type(value).__name__}"
        v = float(value)
        if not math.isfinite(v):
            return False, value, "应为有限数"
        if spec.minimum is not None and v < spec.minimum:
            return False, value, f"应 >= {spec.minimum}，实际 {value}"
        if spec.maximum is not None and v > spec.maximum:
            return False, value, f"应 <= {spec.maximum}，实际 {value}"
        return True, v, ""
    if kind == "str":
        if not isinstance(value, str):
            return False, value, f"应为 str，实际 {type(value).__name__}"
        if spec.choices and value not in spec.choices:
            return False, value, f"应为 {spec.choices} 之一，实际 {value!r}"
        return True, value, ""
    if kind == "str_list":
        if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
            return False, value, f"应为字符串列表，实际 {type(value).__name__}"
        items: list[str] = []
        for i, item in enumerate(value):
            if not isinstance(item, str):
                return False, value, f"第 {i} 项不是字符串: {item!r}"
            items.append(item)
        return True, items, ""
    return False, value, f"未知字段类型 {kind!r}"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# ════════════════════════════════════════════════════════════════════════
# 全局配置
# ════════════════════════════════════════════════════════════════════════
@dataclass
class CaptureConfig:
    backend: str = "auto"  # auto / wgc / dxgi / bitblt / printwindow / mss
    trigger_interval_ms: int = 50  # 实时触发轮询间隔（毫秒）
    debug_save: bool = False
    debug_dir: str = "logs/frames"


@dataclass
class InputConfig:
    backend: str = "auto"  # auto / postmessage / sendinput / gamepad
    # sendinput 后端的按键模式：vk（默认）/ scancode / both
    # 有些游戏只认扫描码，认不出时先试 scancode
    key_mode: str = "vk"
    focus_on_demand: bool = True
    click_interval: float = 0.12  # 两次点击最小间隔
    key_hold: float = 0.03


@dataclass
class WindowConfig:
    exe_names: list[str] = field(default_factory=lambda: ["azurpromilia.exe"])
    title_keywords: list[str] = field(default_factory=lambda: ["蓝色星原", "旅谣", "Azur Promilia"])
    class_names: list[str] = field(default_factory=lambda: ["UnityWndClass"])
    # 可执行文件路径里包含这些片段之一才优先（装了两份同名游戏时区分用）
    path_hints: list[str] = field(default_factory=list)
    auto_focus: bool = True
    hwnd: int = 0  # 上次绑定的窗口句柄（0 = 没记录）
    title_match: str = ""  # 多开时按窗口标题子串选（空 = 自动）
    remember_last: bool = True  # 记住上次成功的窗口（写回 hwnd）


@dataclass
class BehaviorConfig:
    """防封的人性化参数。"""

    jitter: int = 3  # 点击坐标随机偏移 ±px
    click_delay_min: float = 0.08
    click_delay_max: float = 0.25
    thinking_delay_min: float = 0.3
    thinking_delay_max: float = 1.2
    long_pause_every: int = 40  # 每 N 次操作长停一次
    long_pause_min: float = 2.0
    long_pause_max: float = 6.0


@dataclass
class OcrConfig:
    engine: str = "auto"  # auto / onnxocr / ppocr / digits / none
    model_dir: str = ""
    timeout: float = 3.0


@dataclass
class HotkeyConfig:
    enabled: bool = True
    start: str = "ctrl+alt+f9"
    stop: str = "ctrl+alt+f10"
    pause: str = "ctrl+alt+f11"
    screenshot: str = "ctrl+alt+f12"
    #: 全局热键：开始/停止一条龙（toggle）；留空 = 不注册
    toggle_pipeline: str = "f9"
    #: 全局热键：大世界路线闪光暂停后继续；留空 = 不注册
    continue_route: str = "ctrl+alt+f8"


@dataclass
class LogConfig:
    level: str = "INFO"
    dir: str = "logs"
    keep_days: int = 7


@dataclass
class LaunchConfig:
    """游戏启动参数（GUI 启动页 / 启动任务用）。"""

    path: str = ""
    args: str = "-popupwindow -screen-width 1920 -screen-height 1080"
    auto_enter: bool = True
    start_with_bot: bool = False


@dataclass
class NotifyConfig:
    """通知开关 + webhook 推送（wecom / dingtalk / feishu / generic）。"""

    enabled: bool = False
    type: str = "generic"
    url: str = ""
    timeout: float = 3.0
    events: list[str] = field(
        default_factory=lambda: ["task_done", "task_fail", "pipeline_done"])


@dataclass
class RecoveryConfig:
    """一条龙运行中的掉线 / 卡死恢复。"""

    enabled: bool = True
    max_restarts: int = 1
    stall_seconds: float = 20.0
    poll_seconds: float = 1.0
    nudge_max: int = 2
    nudge_cooldown: float = 10.0


@dataclass
class UnattendedConfig:
    """长时间运行的无人值守策略。"""

    enabled: bool = True
    stay_for_schedules: bool = True
    auto_restart: bool = False
    max_restarts: int = 3
    restart_cooldown: float = 60.0


@dataclass
class FailurePolicyConfig:
    """任务失败后的重试 / 跳过 / 停止策略。"""

    enabled: bool = True
    task_retries: int = 0
    retry_delay: float = 1.0
    on_failure: str = ""


@dataclass
class AppConfig:
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    input: InputConfig = field(default_factory=InputConfig)
    window: WindowConfig = field(default_factory=WindowConfig)
    behavior: BehaviorConfig = field(default_factory=BehaviorConfig)
    log: LogConfig = field(default_factory=LogConfig)
    ocr: OcrConfig = field(default_factory=OcrConfig)
    hotkey: HotkeyConfig = field(default_factory=HotkeyConfig)
    launch: LaunchConfig = field(default_factory=LaunchConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    recovery: RecoveryConfig = field(default_factory=RecoveryConfig)
    unattended: UnattendedConfig = field(default_factory=UnattendedConfig)
    failure_policy: FailurePolicyConfig = field(default_factory=FailurePolicyConfig)
    enable_tasks: list[str] = field(default_factory=list)
    disabled_tasks: list[str] = field(default_factory=list)
    schema_version: int = CONFIG_SCHEMA_VERSION

    def __post_init__(self) -> None:
        # 非 dataclass 字段：落盘状态（asdict 不会带出去）
        self._path: Optional[str] = None
        self._dirty: bool = False

    # ── 读取 ────────────────────────────────────────────────────────────
    @classmethod
    def load(cls, path: Optional[str] = None) -> "AppConfig":
        """读 app.yaml（容错）。

        缺文件 / 坏文件 → 默认配置；缺字段 → 默认值；字段值非法 → 警告 +
        回退默认；未知字段 / 未知段 → 原样保留在内存里，保存时写回去。
        """
        path = os.path.abspath(path or os.path.join(CONFIG_DIR, "app.yaml"))
        raw = read_yaml(path, default=None)
        if raw is None and yaml is None:
            # 没装 pyyaml 时，兼容早先 JSON 落盘的同一路径
            raw = _read_json(path, default=None)
        if raw is None:
            cfg = cls()
        elif not isinstance(raw, Mapping):
            log.warning("配置 %s 顶层不是映射（%s），按默认值处理", path, type(raw).__name__)
            cfg = cls()
        else:
            cfg = cls.from_dict(raw)
        cfg._path = path
        cfg._dirty = False
        _register_config(cfg)
        return cfg

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AppConfig":
        """从容错字典构造配置（不读写文件、不登记 flush）。"""
        if not isinstance(data, Mapping):
            raise TypeError(f"配置应为映射，实际 {type(data).__name__}")
        cfg = cls()

        # 版本：缺省按 0（旧版）读；比程序新的版本只警告，不丢字段
        raw_version = data.get("schema_version", None)
        if raw_version is None:
            version = 0
        elif isinstance(raw_version, bool) or not isinstance(raw_version, int) or raw_version < 0:
            log.warning("配置 schema_version 非法（%r），按旧版（0）处理", raw_version)
            version = 0
        else:
            version = int(raw_version)
        if version > CONFIG_SCHEMA_VERSION:
            log.warning("配置 schema_version=%d 比当前程序支持的 %d 新；已知字段照常读取，"
                        "未知字段原样保留", version, CONFIG_SCHEMA_VERSION)
            cfg.schema_version = version
        else:
            # 目前只有 v0→v1：字段名没变，只是补上版本号；以后有字段迁移加在这里
            cfg.schema_version = CONFIG_SCHEMA_VERSION

        # 已知段
        for section, specs in _SECTION_SPECS.items():
            raw_section = data.get(section)
            if raw_section is None:
                continue
            if not isinstance(raw_section, Mapping):
                log.warning("配置段 %s 不是映射（%s），整段用默认值",
                            section, type(raw_section).__name__)
                continue
            obj = getattr(cfg, section)
            extras: dict[str, Any] = {}
            for key, value in raw_section.items():
                spec = specs.get(key)
                if spec is None:
                    extras[key] = value  # 未知字段原样保留
                    continue
                ok, normalized, why = _check_value(spec, value)
                if ok:
                    setattr(obj, key, normalized)
                else:
                    log.warning("配置 %s.%s 非法（%s），回退默认值 %r",
                                section, key, why, getattr(obj, key))
            if extras:
                setattr(obj, "_extras", extras)

        # 顶层列表字段
        for key, spec in _TOP_SPECS.items():
            if key not in data:
                continue
            ok, normalized, why = _check_value(spec, data[key])
            if ok:
                setattr(cfg, key, normalized)
            else:
                log.warning("配置 %s 非法（%s），回退默认值 %r", key, why, getattr(cfg, key))

        # 顶层未知字段（含未知段）
        extras_top = {k: v for k, v in data.items() if k not in _KNOWN_TOP_KEYS}
        if extras_top:
            cfg._extras = extras_top
        return cfg

    def to_dict(self) -> dict[str, Any]:
        """转成可写回文件的字典（含未知字段、含 schema_version）。"""
        raw = asdict(self)
        out: dict[str, Any] = {"schema_version": raw.pop("schema_version")}
        for section in _SECTION_ORDER:
            section_data = raw.pop(section, {})
            extras = getattr(getattr(self, section), "_extras", None)
            if extras:
                for k, v in extras.items():
                    if k not in section_data:
                        section_data[k] = v
            out[section] = section_data
        for key in ("enable_tasks", "disabled_tasks"):
            out[key] = raw.pop(key, [])
        extras_top = getattr(self, "_extras", None)
        if extras_top:
            for k, v in extras_top.items():
                if k not in out:
                    out[k] = v
        # 理论上不会剩：防御性兜底
        for k, v in raw.items():
            if k not in out:
                out[k] = v
        return out

    # ── 校验 / 保存 ─────────────────────────────────────────────────────
    def validate(self) -> list[str]:
        """保存前校验：类型 / 范围 / 枚举 / 跨字段约束。返回问题列表（空 = 合法）。"""
        problems: list[str] = []
        for section, specs in _SECTION_SPECS.items():
            obj = getattr(self, section)
            for key, spec in specs.items():
                ok, _normalized, why = _check_value(spec, getattr(obj, key))
                if not ok:
                    problems.append(f"{section}.{key}: {why}")
        for key, spec in _TOP_SPECS.items():
            ok, _normalized, why = _check_value(spec, getattr(self, key))
            if not ok:
                problems.append(f"{key}: {why}")
        if (isinstance(self.schema_version, bool)
                or not isinstance(self.schema_version, int) or self.schema_version < 0):
            problems.append(
                f"schema_version: 应为非负整数，实际 {self.schema_version!r}")

        b = self.behavior
        for lo, hi, label in (
            (b.click_delay_min, b.click_delay_max,
             "behavior: click_delay_min 不能大于 click_delay_max"),
            (b.thinking_delay_min, b.thinking_delay_max,
             "behavior: thinking_delay_min 不能大于 thinking_delay_max"),
            (b.long_pause_min, b.long_pause_max,
             "behavior: long_pause_min 不能大于 long_pause_max"),
        ):
            if _is_number(lo) and _is_number(hi) and lo > hi:
                problems.append(label)
        return problems

    def save(self, path: Optional[str] = None) -> str:
        """校验后原子写回。校验失败抛 ``ConfigError``，原文件不动。"""
        target = os.path.abspath(
            path or getattr(self, "_path", None) or os.path.join(CONFIG_DIR, "app.yaml"))
        problems = self.validate()
        if problems:
            raise ConfigError(
                "配置校验失败，未写入 %s:\n  - %s" % (target, "\n  - ".join(problems)))
        data = self.to_dict()
        if yaml is not None:
            atomic_write_yaml(target, data)
        else:  # pragma: no cover - 正常环境都有 pyyaml
            atomic_write_json(target, data)
        self._path = target
        self._dirty = False
        _register_config(self)
        return target

    # ── 变更追踪（退出落盘用）──────────────────────────────────────────
    def mark_dirty(self) -> None:
        """标记「有未保存改动」。之后 ``flush_all()``（或进程退出）会把它写回。"""
        self._dirty = True
        _register_config(self)

    @property
    def is_dirty(self) -> bool:
        return bool(getattr(self, "_dirty", False))


# 段的保存顺序（和 configs/app.yaml 现有顺序一致，diff 干净些）
_SECTION_ORDER: tuple[str, ...] = (
    "capture", "input", "window", "behavior", "ocr", "hotkey", "log",
    "launch", "notify", "recovery", "unattended", "failure_policy",
)

#: 每个段的字段规格。必须覆盖该段 dataclass 的全部字段（tests/test_config_store.py 会检查）。
_SECTION_SPECS: dict[str, dict[str, FieldSpec]] = {
    "capture": {
        "backend": FieldSpec("str", choices=("auto", "wgc", "bitblt", "printwindow", "dxgi", "mss")),
        "trigger_interval_ms": FieldSpec("int", minimum=1),
        "debug_save": FieldSpec("bool"),
        "debug_dir": FieldSpec("str"),
    },
    "input": {
        "backend": FieldSpec("str", choices=("auto", "postmessage", "sendinput", "gamepad")),
        "key_mode": FieldSpec("str", choices=("vk", "scancode", "both")),
        "focus_on_demand": FieldSpec("bool"),
        "click_interval": FieldSpec("float", minimum=0.0),
        "key_hold": FieldSpec("float", minimum=0.0),
    },
    "window": {
        "exe_names": FieldSpec("str_list"),
        "title_keywords": FieldSpec("str_list"),
        "class_names": FieldSpec("str_list"),
        "path_hints": FieldSpec("str_list"),
        "auto_focus": FieldSpec("bool"),
        "hwnd": FieldSpec("int", minimum=0),
        "title_match": FieldSpec("str"),
        "remember_last": FieldSpec("bool"),
    },
    "behavior": {
        "jitter": FieldSpec("int", minimum=0),
        "click_delay_min": FieldSpec("float", minimum=0.0),
        "click_delay_max": FieldSpec("float", minimum=0.0),
        "thinking_delay_min": FieldSpec("float", minimum=0.0),
        "thinking_delay_max": FieldSpec("float", minimum=0.0),
        "long_pause_every": FieldSpec("int", minimum=0),
        "long_pause_min": FieldSpec("float", minimum=0.0),
        "long_pause_max": FieldSpec("float", minimum=0.0),
    },
    "ocr": {
        "engine": FieldSpec("str", choices=("auto", "onnxocr", "ppocr", "digits", "none")),
        "model_dir": FieldSpec("str"),
        "timeout": FieldSpec("float", minimum=0.0),
    },
    "hotkey": {
        "enabled": FieldSpec("bool"),
        "start": FieldSpec("str"),
        "stop": FieldSpec("str"),
        "pause": FieldSpec("str"),
        "screenshot": FieldSpec("str"),
        "toggle_pipeline": FieldSpec("str"),
        "continue_route": FieldSpec("str"),
    },
    "log": {
        "level": FieldSpec("str"),
        "dir": FieldSpec("str"),
        "keep_days": FieldSpec("int", minimum=0),
    },
    "launch": {
        "path": FieldSpec("str"),
        "args": FieldSpec("str"),
        "auto_enter": FieldSpec("bool"),
        "start_with_bot": FieldSpec("bool"),
    },
    "notify": {
        "enabled": FieldSpec("bool"),
        "type": FieldSpec("str", choices=("wecom", "dingtalk", "feishu", "generic")),
        "url": FieldSpec("str"),
        "timeout": FieldSpec("float", minimum=0.0),
        "events": FieldSpec("str_list"),
    },
    "recovery": {
        "enabled": FieldSpec("bool"),
        "max_restarts": FieldSpec("int", minimum=0),
        "stall_seconds": FieldSpec("float", minimum=0.0),
        "poll_seconds": FieldSpec("float", minimum=0.05),
        "nudge_max": FieldSpec("int", minimum=0),
        "nudge_cooldown": FieldSpec("float", minimum=0.0),
    },
    "unattended": {
        "enabled": FieldSpec("bool"),
        "stay_for_schedules": FieldSpec("bool"),
        "auto_restart": FieldSpec("bool"),
        "max_restarts": FieldSpec("int", minimum=0),
        "restart_cooldown": FieldSpec("float", minimum=0.0),
    },
    "failure_policy": {
        "enabled": FieldSpec("bool"),
        "task_retries": FieldSpec("int", minimum=0),
        "retry_delay": FieldSpec("float", minimum=0.0),
        "on_failure": FieldSpec("str", choices=("", "retry", "skip", "stop")),
    },
}

_TOP_SPECS: dict[str, FieldSpec] = {
    "enable_tasks": FieldSpec("str_list"),
    "disabled_tasks": FieldSpec("str_list"),
}

_KNOWN_TOP_KEYS: frozenset[str] = frozenset(
    set(_SECTION_SPECS) | set(_TOP_SPECS) | {"schema_version"})


# ════════════════════════════════════════════════════════════════════════
# 退出落盘：登记所有 load / save 过的 AppConfig
# ════════════════════════════════════════════════════════════════════════
_REGISTRY_LOCK = threading.RLock()
_REGISTRY: list[weakref.ref] = []


def _register_config(cfg: "AppConfig") -> None:
    """把配置对象登记进 weakref 表（不阻止回收；同一对象只登记一次）。"""
    with _REGISTRY_LOCK:
        _REGISTRY[:] = [r for r in _REGISTRY if r() is not None]
        if not any(r() is cfg for r in _REGISTRY):
            _REGISTRY.append(weakref.ref(cfg))


def pending_config_paths() -> list[str]:
    """当前登记在册、有未保存改动的配置路径（调试 / 测试用）。"""
    out: list[str] = []
    with _REGISTRY_LOCK:
        for ref in _REGISTRY:
            cfg = ref()
            if cfg is None or not getattr(cfg, "_dirty", False):
                continue
            path = getattr(cfg, "_path", None)
            if path:
                out.append(path)
    return out


def flush_all() -> list[str]:
    """把所有「有未保存改动」的 AppConfig 原子写回各自路径。

    - 只写调过 ``mark_dirty()`` 的配置；没改过的不碰磁盘。
    - 单条失败只记 error 日志（退出路径上不能把进程带崩），继续写其它的。
    - 进程退出时由 ``atexit`` 自动调用；GUI 在关窗 / 重启 / 切换页面前也可主动调。
    Returns:
        实际写入的文件路径列表。
    """
    saved: list[str] = []
    with _REGISTRY_LOCK:
        refs = list(_REGISTRY)
    for ref in refs:
        cfg = ref()
        if cfg is None or not getattr(cfg, "_dirty", False):
            continue
        path = getattr(cfg, "_path", None)
        if not path:
            continue
        try:
            saved.append(cfg.save(path))
        except Exception as e:  # noqa: BLE001 - 退出路径，记日志继续
            log.error("配置退出落盘失败 %s: %s", path, e)
    return saved


atexit.register(flush_all)


# ════════════════════════════════════════════════════════════════════════
# 设备探测结果缓存
# ════════════════════════════════════════════════════════════════════════
@dataclass
class DeviceProfile:
    """记住「这个窗口用哪个后端有效」，省得每次探测。"""

    window_title: str = ""
    exe_name: str = ""
    client_size: tuple[int, int] = (0, 0)
    capture_backend: str = "auto"
    input_backend: str = "auto"
    verified_at: float = 0.0

    @property
    def key(self) -> str:
        w, h = self.client_size
        return f"{self.exe_name}|{w}x{h}"


_PROFILE_FIELDS: frozenset[str] = frozenset(f.name for f in fields(DeviceProfile))


class DeviceStore:
    def __init__(self, path: Optional[str] = None):
        self.path = path or os.path.join(CONFIG_DIR, "devices.json")
        self._lock = threading.Lock()
        self.profiles: dict[str, DeviceProfile] = {}
        self.load()

    def load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:  # noqa: BLE001
            log.warning("读取 %s 失败: %s", self.path, e)
            return
        if not isinstance(raw, dict):
            log.warning("%s 顶层不是对象，忽略设备缓存", self.path)
            return
        for key, value in raw.items():
            if not isinstance(value, dict):
                continue
            known = {k: v for k, v in value.items() if k in _PROFILE_FIELDS}
            extras = {k: v for k, v in value.items() if k not in _PROFILE_FIELDS}
            cs = known.get("client_size")
            if isinstance(cs, (list, tuple)) and len(cs) == 2:
                try:
                    known["client_size"] = (int(cs[0]), int(cs[1]))
                except (TypeError, ValueError):
                    known.pop("client_size", None)
            known.setdefault("client_size", (0, 0))
            try:
                prof = DeviceProfile(**known)
            except TypeError as e:
                log.warning("设备缓存条目 %r 无法解析，跳过: %s", key, e)
                continue
            if extras:
                setattr(prof, "_extras", extras)  # 未知字段保留
            self.profiles[str(key)] = prof

    def save(self) -> None:
        with self._lock:
            data: dict[str, Any] = {}
            for k, v in self.profiles.items():
                item = asdict(v)
                extras = getattr(v, "_extras", None)
                if extras:
                    for ek, ev in extras.items():
                        if ek not in item:
                            item[ek] = ev
                data[k] = item
            atomic_write_json(self.path, data)

    def get(self, prof: DeviceProfile) -> Optional[DeviceProfile]:
        return self.profiles.get(prof.key)

    def put(self, prof: DeviceProfile) -> None:
        prof.verified_at = time.time()
        self.profiles[prof.key] = prof
        self.save()


# ════════════════════════════════════════════════════════════════════════
# 任务配置
# ════════════════════════════════════════════════════════════════════════
def _task_name(name: str) -> str:
    """任务名 → 文件名前校验（不允许路径分隔符，防越出 configs/tasks）。"""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("任务名不能为空")
    if (name in (".", "..")
            or any(sep and sep in name for sep in (os.sep, os.altsep))
            or ":" in name):
        raise ValueError(f"任务名不合法（不能包含路径分隔符）: {name!r}")
    return name


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """递归合并两份参数：``override`` 优先；两边都是映射时逐键合并。

    返回值是新 dict（deepcopy），不修改入参。列表 / 标量直接整体替换。
    导出给一条龙配置（``onedragon.resolve_plan`` 合并任务参数）等复用。
    """
    out: dict[str, Any] = copy.deepcopy(dict(base)) if isinstance(base, Mapping) else {}
    for key, value in override.items():
        if key in out and isinstance(out[key], Mapping) and isinstance(value, Mapping):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


# 兼容旧名（内部/老代码可能还在用）
_deep_merge = deep_merge


def load_task_config(name: str, defaults: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """读 ``configs/tasks/<name>.yaml``（没有则试 .json）。

    容错：文件不存在 / 空文件 / 解析失败 / 顶层不是映射 → 按空配置读，
    结合 ``defaults`` 返回。

    Args:
        name: 任务名。
        defaults: 可选的任务默认参数。**缺字段用默认**（嵌套字典逐键合并），
            文件里的字段（包括 defaults 里没有的未知字段）原样保留且优先。
    Returns:
        新的 dict（每次调用都是独立副本，调用方可以随便改）。
    """
    name = _task_name(name)
    base: dict[str, Any] = copy.deepcopy(dict(defaults)) if isinstance(defaults, Mapping) else {}

    yaml_path = os.path.join(TASK_DIR, f"{name}.yaml")
    json_path = os.path.join(TASK_DIR, f"{name}.json")
    data: Any = None
    if os.path.exists(yaml_path):
        data = read_yaml(yaml_path, default=None)
    elif os.path.exists(json_path):
        data = _read_json(json_path, default=None)

    if data is None:
        return base
    if not isinstance(data, Mapping):
        log.warning("任务配置 %s 顶层不是映射（%s），按默认值处理", name, type(data).__name__)
        return base
    return deep_merge(base, data)


def _validate_task_data(data: Any, label: str) -> None:
    """保存前校验任务配置：键必须是字符串，值必须是 YAML 能安全表示的类型。"""

    def walk(value: Any, where: str, depth: int) -> None:
        if depth > 32:
            raise ConfigError(f"{label}: 嵌套层数过深（{where}）")
        if value is None or isinstance(value, (str, bool, int)):
            return
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ConfigError(f"{label}: {where} 不是有限数: {value!r}")
            return
        if isinstance(value, Mapping):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ConfigError(f"{label}: {where} 的键必须是字符串: {key!r}")
                walk(item, f"{where}.{key}" if where else key, depth + 1)
            return
        if isinstance(value, (list, tuple)):
            for i, item in enumerate(value):
                walk(item, f"{where}[{i}]", depth + 1)
            return
        raise ConfigError(
            f"{label}: {where} 的类型不能写进 YAML: {type(value).__name__}")

    walk(data, "", 0)


def save_task_config(name: str, data: dict[str, Any]) -> str:
    """原子写 ``configs/tasks/<name>.yaml``；保存前校验数据，失败抛 ``ConfigError``。

    未知字段不删（调用方传进来的整份数据原样写入）。没有 pyyaml 时退回写
    ``<name>.json``。Returns: 实际写入路径。
    """
    name = _task_name(name)
    if not isinstance(data, Mapping):
        raise ConfigError(
            f"任务配置 {name!r} 必须是映射（dict），实际 {type(data).__name__}")
    _validate_task_data(data, f"任务配置 {name!r}")
    os.makedirs(TASK_DIR, exist_ok=True)
    if yaml is None:
        path = os.path.join(TASK_DIR, f"{name}.json")
        atomic_write_json(path, data)
        return path
    path = os.path.join(TASK_DIR, f"{name}.yaml")
    atomic_write_yaml(path, data)
    return path


def ensure_dirs() -> None:
    # 冻结运行时：先把 _MEIPASS 的默认 configs/templates/assets 只补缺失复制到 exe 同级
    try:
        ensure_user_data()
    except Exception:  # noqa: BLE001
        pass
    for d in (CONFIG_DIR, TASK_DIR, LOG_DIR, TEMPLATE_DIR, os.path.join(LOG_DIR, "frames")):
        os.makedirs(d, exist_ok=True)
