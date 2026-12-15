"""日志：控制台 + 按天滚动的文件，结构化便于事后分析。"""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import time
from typing import Optional

_CONFIGURED = False


class _ColorFormatter(logging.Formatter):
    COLORS = {
        "DEBUG": "\033[36m",
        "INFO": "\033[32m",
        "WARNING": "\033[33m",
        "ERROR": "\033[31m",
        "CRITICAL": "\033[41m",
    }
    RESET = "\033[0m"

    def __init__(self, fmt: str, use_color: bool = True):
        super().__init__(fmt)
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        s = super().format(record)
        if not self.use_color:
            return s
        color = self.COLORS.get(record.levelname)
        if color:
            return f"{color}{s}{self.RESET}"
        return s


def setup_logging(level: str = "INFO", log_dir: str = "logs", to_console: bool = True,
                  prefix: str = "BsoGI") -> str:
    """初始化全局日志，返回今天的日志文件路径。"""
    global _CONFIGURED
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, f"{prefix}-{time.strftime('%Y%m%d')}.log")

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # 清掉重复的 handler（重复调用时）
    for h in list(root.handlers):
        if getattr(h, "_bso_gi", False):
            root.removeHandler(h)

    fmt = "%(asctime)s %(levelname)-7s %(name)-18s %(message)s"
    datefmt = "%H:%M:%S"

    fh = logging.handlers.TimedRotatingFileHandler(
        log_path, when="midnight", backupCount=7, encoding="utf-8"
    )
    fh.setFormatter(logging.Formatter(fmt, datefmt))
    fh._bso_gi = True  # type: ignore[attr-defined]
    root.addHandler(fh)

    # PyInstaller --windowed 下 sys.stdout 可能是 None：此时不挂控制台 handler
    if to_console and getattr(sys, "stdout", None) is not None:
        ch = logging.StreamHandler(sys.stdout)
        try:
            use_color = sys.stdout.isatty() or os.environ.get("TERM") is not None
        except Exception:  # noqa: BLE001
            use_color = False
        ch.setFormatter(_ColorFormatter(fmt, use_color=use_color))
        ch._bso_gi = True  # type: ignore[attr-defined]
        root.addHandler(ch)

    # 第三方库降噪
    for noisy in ("PIL", "urllib3", "matplotlib"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _CONFIGURED = True
    return log_path


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


class TaskLogger:
    """给任务用的 logger 包装：自动加 [任务名] 前缀，并记录操作计数。"""

    def __init__(self, task_name: str, base: Optional[logging.Logger] = None):
        self.name = task_name
        self.log = base or logging.getLogger(f"task.{task_name}")
        self.actions = 0

    def _log(self, level: int, msg: str, *args) -> None:
        self.log.log(level, f"[{self.name}] {msg}", *args)

    def debug(self, msg: str, *args) -> None:
        self._log(logging.DEBUG, msg, *args)

    def info(self, msg: str, *args) -> None:
        self._log(logging.INFO, msg, *args)

    def warn(self, msg: str, *args) -> None:
        self._log(logging.WARNING, msg, *args)

    def error(self, msg: str, *args) -> None:
        self._log(logging.ERROR, msg, *args)

    def action(self, msg: str, *args) -> None:
        self.actions += 1
        self._log(logging.INFO, "▶ " + msg, *args)
