"""任务失败策略与失败聚合日志（自动重试 / 跳过 / 停止）。

app.yaml 默认策略：
    failure_policy:
      enabled: true
      task_retries: 0      # 失败后最多自动重试次数
      retry_delay: 1.0     # 两次尝试间隔秒
      on_failure: ''       # '' 跟随一条龙 stop_on_failure；retry / skip / stop

单个任务可在 configs/tasks/<name>.yaml 覆盖：
    retry: 2
    on_failure: retry
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from .config import read_yaml
from .paths import CONFIG_DIR, LOG_DIR


@dataclass
class FailurePolicy:
    enabled: bool = True
    retries: int = 0
    retry_delay: float = 1.0
    on_failure: str = ""      # '' | retry | skip | stop


def load_default_policy(config_dir: Optional[str] = None) -> FailurePolicy:
    base = os.path.abspath(config_dir or CONFIG_DIR)
    data = read_yaml(os.path.join(base, "app.yaml"), default=None)
    raw = (data or {}).get("failure_policy") if isinstance(data, dict) else None
    pol = FailurePolicy()
    if isinstance(raw, dict):
        pol.enabled = bool(raw.get("enabled", True))
        try:
            pol.retries = max(0, int(raw.get("task_retries", 0)))
        except (TypeError, ValueError):
            pass
        try:
            pol.retry_delay = max(0.0, float(raw.get("retry_delay", 1.0)))
        except (TypeError, ValueError):
            pass
        action = str(raw.get("on_failure") or "").strip().lower()
        if action in ("retry", "skip", "stop"):
            pol.on_failure = action
    return pol


def policy_for_task(name: str, config_dir: Optional[str] = None) -> FailurePolicy:
    pol = load_default_policy(config_dir)
    base = os.path.abspath(config_dir or CONFIG_DIR)
    data = read_yaml(os.path.join(base, "tasks", f"{name}.yaml"), default=None)
    if isinstance(data, dict):
        raw_retry = data.get("retry", data.get("max_retries"))
        if raw_retry is not None:
            try:
                pol.retries = max(0, int(raw_retry))
            except (TypeError, ValueError):
                pass
        if data.get("retry_delay") is not None:
            try:
                pol.retry_delay = max(0.0, float(data.get("retry_delay")))
            except (TypeError, ValueError):
                pass
        act = str(data.get("on_failure") or "").strip().lower()
        if act in ("retry", "skip", "stop"):
            pol.on_failure = act
    return pol


def decide_failure(policy: FailurePolicy, attempts: int, *, stop_on_failure: bool) -> str:
    """返回 'retry' / 'skip' / 'stop'。attempts 是已经失败的次数（第 1 次失败后传 1）。"""
    if not policy.enabled:
        return "stop" if stop_on_failure else "continue"
    action = policy.on_failure
    if action == "retry":
        return "retry" if attempts <= policy.retries else "stop"
    if action == "skip":
        return "skip"
    if action == "stop":
        return "stop"
    # 跟随一条龙：只有显式配了 retries>0 才重试，否则沿用 stop_on_failure
    if policy.retries > 0 and attempts <= policy.retries:
        return "retry"
    return "stop" if stop_on_failure else "continue"


def failure_entries(results: Iterable[tuple[Any, Any]]) -> list[dict[str, Any]]:
    out = []
    for task, res in results:
        verb = getattr(getattr(res, "verb", None), "value", getattr(res, "verb", ""))
        if str(verb).lower() == "done":
            continue
        out.append({
            "task": getattr(task, "name", str(task)),
            "verb": str(verb),
            "reason": getattr(res, "reason", "") or "",
            "message": getattr(res, "message", "") or "",
            "run_id": getattr(res, "run_id", "") or "",
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
    return out


def aggregate_failures(results: Iterable[tuple[Any, Any]], *, log_dir: Optional[str] = None,
                       path: Optional[str] = None) -> str:
    """把本次运行所有失败任务汇总写进 logs/failures.jsonl，返回一行汇总文本。"""
    entries = failure_entries(results)
    if not entries:
        return ""
    target = path or os.path.join(log_dir or LOG_DIR, "failures.jsonl")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
    except OSError:
        pass
    parts = [f"{e['task']}:{e['verb']}" + (f"({e['reason']})" if e["reason"] else "") for e in entries]
    return "失败汇总：" + "；".join(parts)


def load_failure_history(path: Optional[str] = None, limit: int = 20) -> list[dict[str, Any]]:
    target = path or os.path.join(LOG_DIR, "failures.jsonl")
    if not os.path.isfile(target):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(target, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
    except OSError:
        return []
    return rows[-max(1, int(limit)):]
