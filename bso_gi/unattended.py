"""无人值守：一条龙结束后的去向（保留等待定时任务 / 异常自动重启）。

策略读 configs/app.yaml 的 ``unattended`` 段：

    unattended:
      enabled: true
      stay_for_schedules: true   # 一条龙成功后若还有启用的定时任务 → 保持运行
      auto_restart: false        # 一条龙异常结束 → 过 restart_cooldown 秒自动再跑
      max_restarts: 3
      restart_cooldown: 60
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from .config import read_yaml
from .paths import CONFIG_DIR
from .schedules import ScheduleEntry, load_schedules, parse_hhmm


@dataclass
class UnattendedPolicy:
    enabled: bool = True
    stay_for_schedules: bool = True
    auto_restart: bool = False
    max_restarts: int = 3
    restart_cooldown: float = 60.0


def load_policy(config_dir: Optional[str] = None) -> UnattendedPolicy:
    base = os.path.abspath(config_dir or CONFIG_DIR)
    data = read_yaml(os.path.join(base, "app.yaml"), default=None)
    raw = (data or {}).get("unattended") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return UnattendedPolicy()
    pol = UnattendedPolicy()
    pol.enabled = bool(raw.get("enabled", True))
    pol.stay_for_schedules = bool(raw.get("stay_for_schedules", True))
    pol.auto_restart = bool(raw.get("auto_restart", False))
    try:
        pol.max_restarts = max(0, int(raw.get("max_restarts", 3)))
    except (TypeError, ValueError):
        pass
    try:
        pol.restart_cooldown = max(0.0, float(raw.get("restart_cooldown", 60.0)))
    except (TypeError, ValueError):
        pass
    return pol


def enabled_schedules(config_dir: Optional[str] = None) -> list[ScheduleEntry]:
    try:
        return [e for e in load_schedules(config_dir) if getattr(e, "enabled", False)]
    except Exception:  # noqa: BLE001
        return []


def next_run_after(entries: list[ScheduleEntry], now: Optional[datetime] = None) -> Optional[datetime]:
    """所有启用条目里，严格晚于 now 的最近一次触发时间。"""
    now = now or datetime.now()
    best: Optional[datetime] = None
    for ent in entries:
        try:
            hh_s, mm_s = parse_hhmm(getattr(ent, "time", "")).split(":")
            hh, mm = int(hh_s), int(mm_s)
        except Exception:  # noqa: BLE001
            continue
        days = tuple(getattr(ent, "days", ()) or ())
        for add in range(0, 8):
            day = (now + timedelta(days=add)).date()
            if days and day.isoweekday() not in days:
                continue
            cand = datetime(day.year, day.month, day.day, hh, mm)
            if cand > now and (best is None or cand < best):
                best = cand
            if best is not None and add >= 7:
                break
    return best


def decide_after_pipeline(ok: bool, config_dir: Optional[str] = None, *,
                          restarts_done: int = 0,
                          now: Optional[datetime] = None) -> dict[str, Any]:
    """一条龙结束后的决策：{action: 'stay'|'none'|'restart'|'stop', reason, ...}。"""
    pol = load_policy(config_dir)
    if not pol.enabled:
        return {"action": "none", "reason": "无人值守未开启"}
    if ok:
        entries = enabled_schedules(config_dir) if pol.stay_for_schedules else []
        if entries:
            nxt = next_run_after(entries, now)
            when = nxt.strftime("%Y-%m-%d %H:%M") if nxt else "—"
            return {"action": "stay", "reason": f"还有 {len(entries)} 条启用的定时任务，下次 {when}",
                    "next_run": nxt.isoformat(timespec="minutes") if nxt else "", "count": len(entries)}
        return {"action": "none", "reason": "没有启用的定时任务"}
    if not pol.auto_restart:
        return {"action": "stop", "reason": "一条龙异常结束，未开启自动重启"}
    if restarts_done >= pol.max_restarts:
        return {"action": "stop", "reason": f"自动重启已达上限 {pol.max_restarts} 次"}
    return {"action": "restart", "reason": f"一条龙异常结束 → {pol.restart_cooldown:.0f}s 后自动重启（第 {restarts_done + 1}/{pol.max_restarts} 次）",
            "delay": pol.restart_cooldown, "restart_index": restarts_done + 1}


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="BsoGI 无人值守状态")
    ap.add_argument("--config-dir", default=None)
    args = ap.parse_args(argv)
    entries = enabled_schedules(args.config_dir)
    nxt = next_run_after(entries)
    pol = load_policy(args.config_dir)
    print(f"无人值守：{'开启' if pol.enabled else '关闭'}；启用定时任务 {len(entries)} 条；下次 {nxt or '—'}；"
          f"自动重启={'开' if pol.auto_restart else '关'}（上限 {pol.max_restarts}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
