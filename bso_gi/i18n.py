"""界面语言（zh / en）：configs/ui.yaml 存 language。

当前覆盖导航与顶栏等主框架文案；其它页面文案仍为中文，
可在后续版本继续把字面量换成 t("key", "中文")。
"""
from __future__ import annotations

import os
from typing import Optional

from .config import atomic_write_yaml, read_yaml
from .paths import CONFIG_DIR

LANGUAGES = ("zh", "en")
LANGUAGE_LABELS = {"zh": "中文", "en": "English"}

_STRINGS: dict[str, dict[str, str]] = {
    "nav.home": {"zh": "启动", "en": "Start"},
    "nav.trigger": {"zh": "实时触发", "en": "Triggers"},
    "nav.tasks": {"zh": "独立任务", "en": "Tasks"},
    "nav.pipeline": {"zh": "一条龙", "en": "Pipeline"},
    "nav.log": {"zh": "运行日志", "en": "Logs"},
    "nav.status": {"zh": "环境检测", "en": "Environment"},
    "nav.settings": {"zh": "设置", "en": "Settings"},
    "nav.developer": {"zh": "开发者", "en": "Developer"},
    "header.start": {"zh": "▶ 开始托管", "en": "▶ Start"},
    "header.stop": {"zh": "■ 停止", "en": "■ Stop"},
    "footer.app": {"zh": "BsoGI 助手", "en": "BsoGI Assistant"},
    "settings.language": {"zh": "界面语言", "en": "Language"},
}


def ui_config_path(config_dir: Optional[str] = None) -> str:
    return os.path.join(os.path.abspath(config_dir or CONFIG_DIR), "ui.yaml")


def load_language(config_dir: Optional[str] = None) -> str:
    data = read_yaml(ui_config_path(config_dir), default=None)
    lang = str((data or {}).get("language") or "zh").strip().lower() if isinstance(data, dict) else "zh"
    return lang if lang in LANGUAGES else "zh"


def save_language(lang: str, config_dir: Optional[str] = None) -> str:
    lang = str(lang or "zh").strip().lower()
    if lang not in LANGUAGES:
        raise ValueError(f"不支持的语言：{lang}（只支持 zh / en）")
    path = ui_config_path(config_dir)
    data = read_yaml(path, default=None)
    if not isinstance(data, dict):
        data = {}
    data["language"] = lang
    atomic_write_yaml(path, data)
    return lang


def normalize_language(value: str) -> str:
    v = str(value or "").strip().lower()
    if v in ("zh", "中文", "简体中文"):
        return "zh"
    if v in ("en", "english", "英文", "英语"):
        return "en"
    return v if v in LANGUAGES else "zh"


def t(key: str, default: str = "", *, lang: Optional[str] = None,
      config_dir: Optional[str] = None) -> str:
    cur = lang or load_language(config_dir)
    entry = _STRINGS.get(key)
    if entry is None:
        return default or key
    return entry.get(cur, entry.get("zh", default or key))
