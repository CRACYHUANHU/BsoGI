"""测试：可观测性 —— 通知中心（bso_gi.notify）+ 运行统计（bso_gi.session）。

不碰游戏 / 不弹真实托盘：托盘与 GUI 回调都注入假函数；日志都写临时目录。

覆盖：
1. notify：开关关闭→跳过不写；开启→写日志 + logs/notify.log（JSON 行）+ 托盘/GUI 回调；
2. 事件过滤：notify.events（默认 finish/error/pipeline_finish、timeout/cancelled、"*"、字符串写法）；
3. 异常吞掉：写文件失败 / 托盘或 GUI 回调抛异常 / 配置坏 / 通知器自己炸；
4. coordinator 事件 → 通知摘要（start/finish/timeout/cancelled/error/pipeline_finish/window/after_action）
   与 coordinator._emit 接线；notifier 注入生效；
5. SessionStore.stats_today：次数/成功/失败/超时/取消/平均耗时/top 任务、跨进程读盘、按日期过滤、坏行跳过；
6. CLI：python -m bso_gi.session --stats（文本 / --json）。

用法::

    python tests/test_notify.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
from dataclasses import asdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tempdir as _td  # noqa: E402  统一清理

import bso_gi.session as session_mod  # noqa: E402
from bso_gi.notify import (  # noqa: E402
    DEFAULT_NOTIFY_EVENTS,
    Notifier,
    format_coordinator_notification,
    load_notify_settings,
    notify,
    notify_coordinator_event,
    notify_keys_for_event,
)
from bso_gi.session import SessionRecord, SessionStore  # noqa: E402
from bso_gi.tasks.base import TaskResult, Verb  # noqa: E402
from bso_gi.tasks.coordinator import TaskCoordinator  # noqa: E402
from bso_gi.tasks.scheduler import SchedulerEvent  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


TMP = _td.tempdir("bso_notify_")
_counter = [0]


def new_app_cfg(enabled: bool = True, events=None, extra_text: str = "") -> str:
    _counter[0] += 1
    path = os.path.join(TMP, f"app_{_counter[0]}.yaml")
    lines = ["notify:", f"  enabled: {'true' if enabled else 'false'}"]
    if isinstance(events, str):
        lines.append(f"  events: {events}")
    elif events is not None:
        lines.append("  events:")
        for e in events:
            lines.append(f"    - {e}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n" + extra_text)
    return path


def new_log_path() -> str:
    _counter[0] += 1
    return os.path.join(TMP, f"notify_{_counter[0]}.log")


def read_lines(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class Tray:
    def __init__(self):
        self.calls = []

    def __call__(self, title, message, level):
        self.calls.append((title, message, level))
        return True


class BadTray:
    def __call__(self, *a, **k):
        raise RuntimeError("tray boom")


class Gui:
    def __init__(self):
        self.calls = []

    def __call__(self, title, message, level):
        self.calls.append((title, message, level))


class BadGui:
    def __call__(self, *a, **k):
        raise RuntimeError("gui boom")


class LogRec:
    def __init__(self, fail=False):
        self.messages = []
        self.fail = fail

    def info(self, *a, **k):
        if self.fail:
            raise RuntimeError("log boom")
        self.messages.append(("info", a))

    def warning(self, *a, **k):
        if self.fail:
            raise RuntimeError("log boom")
        self.messages.append(("warning", a))

    def error(self, *a, **k):
        if self.fail:
            raise RuntimeError("log boom")
        self.messages.append(("error", a))


print("可观测性：通知中心 + 运行统计")
print("-" * 58)

# ════════════════════════════════════════════════════════════════════════
print("A. notify：开关 / 写入 / 托盘 / GUI")

cfg_off = new_app_cfg(False, ["finish"])
cfg_on = new_app_cfg(True, ["finish", "error", "pipeline_finish"])

log = new_log_path()
tray = Tray()
logger = LogRec()
n_off = Notifier(config_path=cfg_off, log_path=log, tray=tray, logger=logger)
res = n_off.notify("标题", "内容")
check("开关关闭：跳过，不写文件 / 不调托盘 / 不写日志",
      res.get("sent") is False and res.get("skipped") == "disabled"
      and res.get("written") is False and not os.path.exists(log)
      and tray.calls == [] and logger.messages == [], str(res))

log = new_log_path()
tray = Tray()
logger = LogRec()
n_on = Notifier(config_path=cfg_on, log_path=log, tray=tray, logger=logger)
res = n_on.notify("标题A", "内容A", level="warning")
lines = read_lines(log)
check("开启：sent=True / written=True / 托盘被调",
      res.get("sent") is True and res.get("written") is True
      and res.get("displayed") == ["tray"] and len(lines) == 1
      and tray.calls == [("标题A", "内容A", "warning")], str(res))
rec = lines[0] if lines else {}
check("logs/notify.log 是 JSON 行：title/message/level/event/at/source",
      rec.get("title") == "标题A" and rec.get("message") == "内容A"
      and rec.get("level") == "warning" and rec.get("event") == ""
      and rec.get("source") == "" and isinstance(rec.get("time"), (int, float))
      and isinstance(rec.get("at"), str), str(rec))
check("写运行日志（通知：标题 — 内容）",
      any("通知：标题A — 内容A" in str(m[1]) for m in logger.messages),
      str(logger.messages))

res2 = n_on.notify("标题B", "内容B", level="error", event=["finish", "timeout"],
                   source="pipeline", task="t1", run_id="r1")
lines = read_lines(log)
check("第二条通知追加写（JSON 行带事件键 / task / run_id）",
      res2.get("sent") is True and len(lines) == 2
      and lines[1].get("event") == "finish,timeout"
      and lines[1].get("task") == "t1" and lines[1].get("run_id") == "r1"
      and lines[1].get("source") == "pipeline", str(lines[1] if lines else None))

# GUI 回调优先于托盘
log = new_log_path()
tray = Tray()
gui = Gui()
n_gui = Notifier(config_path=cfg_on, log_path=log, tray=tray, gui=gui)
res = n_gui.notify("T", "M")
check("GUI 回调已注册 → 走 GUI（不弹托盘），文件照样写",
      res.get("displayed") == ["gui"] and gui.calls == [("T", "M", "info")]
      and tray.calls == [] and len(read_lines(log)) == 1, str(res))
n_gui.remove_gui_callback(gui)
res = n_gui.notify("T2", "M2")
check("移除 GUI 回调后回落到托盘",
      res.get("displayed") == ["tray"] and len(tray.calls) == 1, str(res))

# 配置覆盖（测试 / 嵌入）
log = new_log_path()
tray = Tray()
n = Notifier(config_path=cfg_off, log_path=log, tray=tray, enabled=True)
check("enabled 覆盖 app.yaml（关→开）", n.notify("T", "M").get("sent") is True
      and len(read_lines(log)) == 1)
n = Notifier(config_path=cfg_on, log_path=log, tray=tray, enabled=False)
check("enabled 覆盖 app.yaml（开→关）", n.notify("T2", "M2").get("skipped") == "disabled"
      and len(read_lines(log)) == 1)

# ════════════════════════════════════════════════════════════════════════
print("\nB. 事件过滤（notify.events）")

log = new_log_path()
tray = Tray()
n = Notifier(config_path=cfg_on, log_path=log, tray=tray)   # 默认 finish/error/pipeline_finish
r_start = n.notify("T", "M", event="start")
check("默认 events：start 被过滤（不写文件 / 不调托盘）",
      r_start.get("skipped") == "event_filtered" and len(tray.calls) == 0
      and len(read_lines(log)) == 0, str(r_start))
r_finish = n.notify("T", "M", event=["finish", "timeout"])
r_timeout_only = n.notify("T", "M", event=["timeout"])
r_direct = n.notify("T", "M")       # 没有 event → 不受 events 过滤
r_error = n.notify("T", "M", event="error")
check("默认 events：finish 放行；只写 timeout 不放行；error 放行；无 event 直接放行",
      r_finish.get("sent") is True and r_timeout_only.get("skipped") == "event_filtered"
      and r_direct.get("sent") is True and r_error.get("sent") is True
      and len(read_lines(log)) == 3 and len(tray.calls) == 3,
      str((r_finish, r_timeout_only, r_error)))

log = new_log_path()
tray = Tray()
n = Notifier(config_path=cfg_on, log_path=log, tray=tray, events=["timeout"])
check("events 覆盖为 [timeout]：带 timeout 的 finish 放行，普通 finish 过滤",
      n.notify("T", "M", event=["finish", "timeout"]).get("sent") is True
      and n.notify("T", "M", event=["finish"]).get("skipped") == "event_filtered"
      and len(read_lines(log)) == 1)

log = new_log_path()
n = Notifier(config_path=cfg_on, log_path=log, tray=Tray(), events="finish, error")
check("events 逗号字符串写法：finish / error 放行", n.notify("T", "M", event="error").get("sent") is True
      and n.notify("T", "M", event="finish").get("sent") is True
      and n.notify("T", "M", event="window").get("skipped") == "event_filtered")

log = new_log_path()
n = Notifier(config_path=cfg_on, log_path=log, tray=Tray(), events=["*"])
check('events 含 "*" → 任何事件都放行', n.notify("T", "M", event="window").get("sent") is True)

cfg_default = new_app_cfg(True)      # 没写 events → 默认
st = load_notify_settings(config_path=cfg_default)
check("app.yaml 没写 notify.events → 默认 finish/error/pipeline_finish",
      st.enabled is True and tuple(st.events) == DEFAULT_NOTIFY_EVENTS == (
          "finish", "error", "pipeline_finish"), str(st))
st_bad = load_notify_settings(config_path=os.path.join(TMP, "no_such_app.yaml"))
check("app.yaml 不存在 → 关 + 默认 events",
      st_bad.enabled is False and tuple(st_bad.events) == DEFAULT_NOTIFY_EVENTS)
st_weird = load_notify_settings(config_path=new_app_cfg(True, events="{bad}"))
check("events 非法类型 → 回退默认", tuple(st_weird.events) == DEFAULT_NOTIFY_EVENTS)

# ════════════════════════════════════════════════════════════════════════
print("\nC. 异常吞掉（绝不外抛）")

# 写文件失败（log_path 落在一个已存在的普通文件下面）
blocker = os.path.join(TMP, "blocker_file")
with open(blocker, "w", encoding="utf-8") as f:
    f.write("x")
bad_log = os.path.join(blocker, "notify.log")
tray = Tray()
n = Notifier(config_path=cfg_on, log_path=bad_log, tray=tray, logger=LogRec(fail=True))
res = n.notify("T", "M")
check("写 notify.log 失败 / logger 抛异常 → 不外抛，托盘仍尝试",
      res.get("sent") is True and res.get("written") is False
      and "error" in res and len(tray.calls) == 1, str(res))

log = new_log_path()
n = Notifier(config_path=cfg_on, log_path=log, tray=BadTray())
res = n.notify("T", "M")
check("托盘回调抛异常 → 吞掉，文件照写", res.get("sent") is True
      and res.get("written") is True and res.get("displayed") == [])

log = new_log_path()
n = Notifier(config_path=cfg_on, log_path=log, gui=BadGui(), tray=Tray())
res = n.notify("T", "M")
check("GUI 回调抛异常 → 吞掉", res.get("sent") is True and res.get("written") is True
      and res.get("displayed") == [])

bad_cfg = os.path.join(TMP, "bad_app.yaml")
with open(bad_cfg, "w", encoding="utf-8") as f:
    f.write("notify: [unclosed\n")
n = Notifier(config_path=bad_cfg, log_path=new_log_path(), tray=Tray())
res = n.notify("T", "M")
check("app.yaml 坏文件 → 当作关闭，不外抛", res.get("sent") is False
      and res.get("skipped") == "disabled", str(res))


class BrokenNotifier:
    def notify(self, *a, **k):
        raise RuntimeError("notifier boom")


res = notify("T", "M", notifier=BrokenNotifier())
check("模块级 notify()：通知器自己抛异常 → 返回错误 dict 不外抛",
      res.get("sent") is False and "notifier boom" in str(res.get("error")), str(res))

log = new_log_path()
tray = Tray()
res = notify("T", "M", notifier=Notifier(config_path=cfg_off, log_path=log, tray=tray))
check("模块级 notify()：走注入通知器的开关判断", res.get("skipped") == "disabled"
      and not os.path.exists(log))
res = notify("T", "M", notifier=Notifier(config_path=cfg_on, log_path=log, tray=tray))
check("模块级 notify()：开启时正常发送", res.get("sent") is True
      and len(read_lines(log)) == 1 and len(tray.calls) == 1)

# ════════════════════════════════════════════════════════════════════════
print("\nD. coordinator 事件 → 通知摘要")

log = new_log_path()
tray = Tray()
n = Notifier(config_path=cfg_on, log_path=log, tray=tray)   # 默认 events

ev_start = SchedulerEvent("start", "t1", "开始 任务", run_id="r1", source="manual")
r = notify_coordinator_event(ev_start, n)
check("start 事件：默认事件表不含 start → 过滤", r is not None and r.get("skipped") == "event_filtered"
      and notify_keys_for_event(ev_start) == ["start"])

ev_done = SchedulerEvent(
    "finish", "t1", "done ok (1.5s)", TaskResult.done("ok"),
    stats={"_seconds": 1.5}, run_id="r1", source="manual")
r = notify_coordinator_event(ev_done, n)
last = read_lines(log)[-1] if read_lines(log) else {}
check("finish(done)：通知「任务完成」success，消息带耗时，事件键 [finish]",
      r is not None and r.get("sent") is True
      and notify_keys_for_event(ev_done) == ["finish"]
      and last.get("title") == "任务完成：t1" and last.get("level") == "success"
      and "ok" in last.get("message", "") and "1.5s" in last.get("message", "")
      and last.get("run_id") == "r1", str(last))

ev_timeout = SchedulerEvent(
    "finish", "t2", "超时", TaskResult.retry(600.0, "运行超时（300s）", reason="timeout",
                                              partial=True),
    stats={"_seconds": 300.0}, run_id="r2", source="pipeline")
r = notify_coordinator_event(ev_timeout, n)
last = read_lines(log)[-1]
check("finish(timeout)：通知「任务超时」error，事件键含 finish+timeout",
      r is not None and r.get("sent") is True
      and notify_keys_for_event(ev_timeout) == ["finish", "timeout"]
      and last.get("title") == "任务超时：t2" and last.get("level") == "error"
      and last.get("event") == "finish,timeout", str(last))

ev_cancel = SchedulerEvent(
    "finish", "t3", "取消", TaskResult.defer(60.0, "被中断", reason="cancelled", partial=True),
    stats={"_seconds": 2.0}, run_id="r3", source="manual")
r = notify_coordinator_event(ev_cancel, n)
last = read_lines(log)[-1]
check("finish(cancelled)：通知「任务已取消」warning，事件键 finish+cancelled",
      r is not None and r.get("sent") is True
      and notify_keys_for_event(ev_cancel) == ["finish", "cancelled"]
      and last.get("title") == "任务已取消：t3" and last.get("level") == "warning"
      and last.get("event") == "finish,cancelled", str(last))

ev_fail = SchedulerEvent(
    "finish", "t4", "异常", TaskResult.retry(600.0, "异常: 炸了", reason="exception:RuntimeError"),
    stats={"_seconds": 0.4}, run_id="r4", source="manual")
r = notify_coordinator_event(ev_fail, n)
last = read_lines(log)[-1]
check("finish(非 done)：通知「任务未完成」warning",
      r is not None and r.get("sent") is True and "任务未完成" in last.get("title", "")
      and last.get("level") == "warning"
      and notify_keys_for_event(ev_fail) == ["finish"], str(last))

ev_err = SchedulerEvent("error", "t5", "异常: 炸了", run_id="r5", source="manual")
r = notify_coordinator_event(ev_err, n)
last = read_lines(log)[-1]
check("error：通知「任务出错」error", r is not None and r.get("sent") is True
      and last.get("title") == "任务出错：t5" and last.get("level") == "error"
      and last.get("event") == "error", str(last))

ev_pf = SchedulerEvent("pipeline_finish", "", "t1:done；t2:retry",
                       stats={"results": [{"task": "t1", "verb": "done"}]},
                       source="pipeline")
r = notify_coordinator_event(ev_pf, n)
last = read_lines(log)[-1]
check("pipeline_finish：通知「一条龙结束」", r is not None and r.get("sent") is True
      and last.get("title") == "一条龙结束" and last.get("level") == "info"
      and last.get("event") == "pipeline_finish", str(last))

ev_win = SchedulerEvent("window", "", "游戏窗口已消失，释放运行环境", source="coordinator")
r = notify_coordinator_event(ev_win, n)
check("window：默认事件表不含 → 过滤", r is not None and r.get("skipped") == "event_filtered")
n_win = Notifier(config_path=cfg_on, log_path=new_log_path(), tray=Tray(), events=["window"])
r = notify_coordinator_event(ev_win, n_win)
info = format_coordinator_notification(ev_win)
check("window：events 含 window 时通知「窗口变化」（消失→warning）",
      r is not None and r.get("sent") is True and info.get("title") == "窗口变化"
      and info.get("level") == "warning", str(info))

ev_after = SchedulerEvent("after_action", "", "stop：停止常驻", source="pipeline")
n_after = Notifier(config_path=cfg_on, log_path=new_log_path(), tray=Tray(),
                   events=["after_action"])
r = notify_coordinator_event(ev_after, n_after)
check("after_action：events 含 after_action 时通知",
      r is not None and r.get("sent") is True
      and format_coordinator_notification(ev_after).get("title") == "一条龙完成动作")

# 只订阅 timeout：普通 finish / error 不通知，超时通知
log_t = new_log_path()
n_t = Notifier(config_path=cfg_on, log_path=log_t, tray=Tray(), events=["timeout"])
notify_coordinator_event(ev_done, n_t)
notify_coordinator_event(ev_err, n_t)
notify_coordinator_event(ev_timeout, n_t)
lines_t = read_lines(log_t)
check("只订阅 timeout：只收到超时那一条", len(lines_t) == 1
      and lines_t[0].get("title") == "任务超时：t2", str(lines_t))

# coordinator._emit 接线（notifier 注入）
log_c = new_log_path()
n_c = Notifier(config_path=cfg_on, log_path=log_c, tray=Tray())
coord = TaskCoordinator(notifier=n_c, session=SessionStore(
    path=os.path.join(TMP, "coord_notify_session.jsonl"), keep=20))
try:
    coord._emit(SchedulerEvent("start", "t1", "开始", run_id="r1", source="manual"))
    n_start = len(read_lines(log_c))
    coord._emit(SchedulerEvent("finish", "t1", "done", TaskResult.done("ok"),
                               stats={"_seconds": 0.5}, run_id="r1", source="manual"))
    n_finish = len(read_lines(log_c))
    coord._emit(SchedulerEvent("error", "t2", "炸了", run_id="r2", source="manual"))
    n_error = len(read_lines(log_c))
    coord._emit(SchedulerEvent("pipeline_finish", "", "t1:done", source="pipeline"))
    n_pf = len(read_lines(log_c))
    coord._emit(SchedulerEvent("window", "", "窗口已切换", source="coordinator"))
    n_win = len(read_lines(log_c))
    check("coordinator._emit：start/window 默认不通知；finish/error/pipeline_finish 通知",
          (n_start, n_finish, n_error, n_pf, n_win) == (0, 1, 2, 3, 3),
          f"{(n_start, n_finish, n_error, n_pf, n_win)}")
finally:
    coord.shutdown()

# ════════════════════════════════════════════════════════════════════════
print("\nE. SessionStore.stats_today / CLI")

sess_path = os.path.join(TMP, "stats_session.jsonl")
store = SessionStore(path=sess_path, keep=200)
store.record("home_base", "done", "ok", seconds=10.0)
store.record("home_base", "done", "ok", seconds=10.0)
store.record("claim_rewards", "defer", "等体力", seconds=2.0)
store.record("combat", "retry", "运行超时（300s）", seconds=5.0, reason="timeout")
store.record("order_board", "defer", "被中断", seconds=3.0, reason="cancelled")
store.record("daily", "retry", "异常: 炸了", seconds=1.0, reason="exception:RuntimeError")
store.record("self_check", "skip", "今天不跑", seconds=0.5)

# 昨天的记录 + 一行坏 JSON：都不该进今天统计
old_at = time.time() - 2 * 86400
old_day = time.strftime("%Y-%m-%d", time.localtime(old_at))
old_rec = SessionRecord(task="old_task", verb="done", message="昨天", seconds=1.0, at=old_at)
with open(sess_path, "a", encoding="utf-8") as f:
    f.write(json.dumps(asdict(old_rec), ensure_ascii=False) + "\n")
    f.write("{broken json line\n")

stats = store.stats_today()
check("stats_today：次数 / 成功 / 失败 / 超时 / 取消 互斥分类",
      stats["runs"] == 7 and stats["success"] == 2 and stats["failed"] == 3
      and stats["timeout"] == 1 and stats["cancelled"] == 1, str(stats))
check("stats_today：总耗时 / 平均耗时 / 成功率",
      abs(stats["total_seconds"] - 31.5) < 1e-6
      and abs(stats["avg_seconds"] - 4.5) < 1e-6
      and abs(stats["success_rate"] - round(2 / 7, 3)) < 1e-9, str(stats))
top = stats.get("top_tasks") or []
check("stats_today：top 任务（次数优先，再按耗时）",
      len(top) == 5 and top[0]["task"] == "home_base" and top[0]["runs"] == 2
      and top[0]["seconds"] == 20.0
      and [d["task"] for d in top[1:]] == ["combat", "order_board", "claim_rewards", "daily"],
      str(top))
check("stats_today：不统计昨天 / 坏 JSON 行被跳过",
      all(d["task"] != "old_task" for d in top) and stats["runs"] == 7)

store2 = SessionStore(path=sess_path, keep=200)
stats2 = store2.stats_today()
check("新进程（空内存）也能从 JSONL 读出今天的统计",
      stats2["runs"] == 7 and stats2["success"] == 2 and stats2["timeout"] == 1)

stats_old = store2.stats_today(old_day)
check("stats_today(day=昨天) 只统计那天的 1 条",
      stats_old["runs"] == 1 and stats_old["success"] == 1
      and stats_old["top_tasks"][0]["task"] == "old_task", str(stats_old))

empty_store = SessionStore(path=os.path.join(TMP, "empty_session.jsonl"), keep=10)
empty = empty_store.stats_today()
check("空记录：全 0 + 空 top_tasks", empty["runs"] == 0 and empty["success"] == 0
      and empty["failed"] == 0 and empty["timeout"] == 0 and empty["cancelled"] == 0
      and empty["avg_seconds"] == 0.0 and empty["top_tasks"] == [])

text = store.render_stats()
check("render_stats：含 次数/成功/失败/超时/取消/平均/Top 任务",
      "次数 7" in text and "成功 2" in text and "失败 3" in text
      and "超时 1" in text and "取消 1" in text and "平均耗时" in text
      and "Top 任务" in text and "home_base" in text, text)

# CLI：python -m bso_gi.session --stats
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc1 = session_mod._main(["--stats", "--path", sess_path])
out1 = buf.getvalue()
check("CLI --stats：打印统计文本", rc1 == 0 and "次数 7" in out1 and "home_base" in out1, out1)

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc2 = session_mod._main(["--stats", "--json", "--path", sess_path])
out2 = buf.getvalue()
try:
    cli_stats = json.loads(out2)
except Exception:  # noqa: BLE001
    cli_stats = {}
check("CLI --stats --json：可解析 JSON（键齐全）",
      rc2 == 0 and cli_stats.get("runs") == 7 and cli_stats.get("success") == 2
      and cli_stats.get("timeout") == 1 and cli_stats.get("cancelled") == 1
      and "top_tasks" in cli_stats and "avg_seconds" in cli_stats, out2[:200])

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc3 = session_mod._main(["--stats", "--path",
                             os.path.join(TMP, "empty_session.jsonl")])
out3 = buf.getvalue()
check("CLI --stats：空记录也能跑（次数 0）", rc3 == 0 and "次数 0" in out3, out3)

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
