"""配置体系：分层 YAML + 热重载。

```
configs/
├── app.yaml              全局（抓图后端、输入后端、日志级别、热键）
├── devices.json          探测结果缓存（哪个后端对这个游戏有效）
└── tasks/
    ├── daily_commission.yaml
    ├── home.yaml
    └── ...
```

所有配置都有默认值，缺文件也能跑。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Optional

log = logging.getLogger(__name__)

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(ROOT, "configs")
TASK_DIR = os.path.join(CONFIG_DIR, "tasks")
LOG_DIR = os.path.join(ROOT, "logs")
TEMPLATE_DIR = os.path.join(ROOT, "templates")


# ── 全局配置 ────────────────────────────────────────────────────────────
@dataclass
class CaptureConfig:
    backend: str = "auto"  # auto / bitblt / printwindow / dxgi / mss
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
    engine: str = "auto"  # auto / onnxocr / digits / none
    model_dir: str = ""
    timeout: float = 3.0


@dataclass
class HotkeyConfig:
    enabled: bool = True
    start: str = "ctrl+alt+f9"
    stop: str = "ctrl+alt+f10"
    pause: str = "ctrl+alt+f11"
    screenshot: str = "ctrl+alt+f12"


@dataclass
class LogConfig:
    level: str = "INFO"
    dir: str = "logs"
    keep_days: int = 7


@dataclass
class AppConfig:
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    input: InputConfig = field(default_factory=InputConfig)
    window: WindowConfig = field(default_factory=WindowConfig)
    behavior: BehaviorConfig = field(default_factory=BehaviorConfig)
    log: LogConfig = field(default_factory=LogConfig)
    ocr: OcrConfig = field(default_factory=OcrConfig)
    hotkey: HotkeyConfig = field(default_factory=HotkeyConfig)
    enable_tasks: list[str] = field(default_factory=list)
    disabled_tasks: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Optional[str] = None) -> "AppConfig":
        path = path or os.path.join(CONFIG_DIR, "app.yaml")
        cfg = cls()
        if not os.path.exists(path):
            return cfg
        if yaml is None:
            log.warning("未安装 pyyaml，跳过 %s", path)
            return cfg
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        for section in ("capture", "input", "window", "behavior", "log", "ocr", "hotkey"):
            sub = data.get(section)
            if isinstance(sub, dict):
                obj = getattr(cfg, section)
                for k, v in sub.items():
                    if hasattr(obj, k):
                        setattr(obj, k, v)
        for k in ("enable_tasks", "disabled_tasks"):
            if k in data and isinstance(data[k], list):
                setattr(cfg, k, data[k])
        return cfg

    def save(self, path: Optional[str] = None) -> None:
        path = path or os.path.join(CONFIG_DIR, "app.yaml")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = asdict(self)
        if yaml is None:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            return
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


# ── 设备探测结果缓存 ────────────────────────────────────────────────────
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
            for k, v in raw.items():
                if isinstance(v, dict):
                    v.setdefault("client_size", (0, 0))
                    self.profiles[k] = DeviceProfile(**v)
        except Exception as e:  # noqa: BLE001
            log.warning("读取 %s 失败: %s", self.path, e)

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with self._lock:
            data = {k: asdict(v) for k, v in self.profiles.items()}
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def get(self, prof: DeviceProfile) -> Optional[DeviceProfile]:
        return self.profiles.get(prof.key)

    def put(self, prof: DeviceProfile) -> None:
        prof.verified_at = time.time()
        self.profiles[prof.key] = prof
        self.save()


# ── 任务配置 ────────────────────────────────────────────────────────────
def load_task_config(name: str) -> dict[str, Any]:
    path = os.path.join(TASK_DIR, f"{name}.yaml")
    if not os.path.exists(path):
        path = os.path.join(TASK_DIR, f"{name}.json")
        if not os.path.exists(path):
            return {}
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    if yaml is None:
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def save_task_config(name: str, data: dict[str, Any]) -> None:
    os.makedirs(TASK_DIR, exist_ok=True)
    path = os.path.join(TASK_DIR, f"{name}.yaml")
    if yaml is None:
        path = os.path.join(TASK_DIR, f"{name}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def ensure_dirs() -> None:
    for d in (CONFIG_DIR, TASK_DIR, LOG_DIR, TEMPLATE_DIR, os.path.join(LOG_DIR, "frames")):
        os.makedirs(d, exist_ok=True)
