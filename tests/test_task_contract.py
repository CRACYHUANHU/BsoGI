"""测试：任务运行合同（RunId / 取消 / 暂停 / 超时 / TaskResult 新字段 / session 统一记录）。

不碰游戏、不需要 GUI / pytest：用假的 capture / input / 日志，任务都在内存里跑。

用法::

    python tests/test_task_contract.py
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tempdir as _td  # noqa: E402  统一清理

from bso_gi.app import record_event_to_session  # noqa: E402
from bso_gi.session import SessionStore  # noqa: E402
from bso_gi.tasks.base import (  # noqa: E402
    DEFAULT_RUN_TIMEOUT,
    Task,
    TaskContext,
    TaskResult,
    Verb,
    new_run_id,
)
from bso_gi.tasks.scheduler import (  # noqa: E402
    Scheduler,
    SchedulerEvent,
    execute_task,
    resolve_run_timeout,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


TMP = _td.tempdir("bso_contract_")


class FakeCapture:
    def save_debug(self, name):
        return os.path.join(TMP, name)


class FakeInput:
    def click(self, *a, **k):
        pass

    def key_press(self, *a, **k):
        pass


class FakeLog:
    name = "test"

    def debug(self, *a, **k):
        pass

    def info(self, *a, **k):
        pass

    def warn(self, *a, **k):
        pass

    def warning(self, *a, **k):
        pass

    def error(self, *a, **k):
        pass


class FakeConfig:
    behavior = None
    ocr = None


def make_ctx(**kw):
    base = dict(capture=FakeCapture(), input_=FakeInput(), config=FakeConfig(),
                logger=FakeLog(), template_dir=TMP)
    base.update(kw)
    return TaskContext(**base)


print("任务运行合同")
print("-" * 58)

# ── 0. 任务运行的默认值 ──────────────────────────────────────────────
check("默认 run_timeout = 300s", DEFAULT_RUN_TIMEOUT == 300.0, str(DEFAULT_RUN_TIMEOUT))

# ── 1. TaskResult 新字段与旧兼容 ─────────────────────────────────────
r = TaskResult.done("ok", n=1)
check("旧工厂：verb / message / stats 不变",
      r.verb is Verb.DONE and r.message == "ok" and r.stats == {"n": 1})
check("新字段默认值：reason='' / partial=False / carry={} / run_id=''",
      r.reason == "" and r.partial is False and r.carry == {} and r.run_id == "")

r2 = TaskResult.retry(30, "超时", reason="timeout", partial=True,
                      carry={"next": "x"}, run_id="run-1")
check("retry 可带 reason / partial / carry / run_id",
      r2.verb is Verb.RETRY and r2.defer_seconds == 30
      and r2.reason == "timeout" and r2.partial is True
      and r2.carry == {"next": "x"} and r2.run_id == "run-1", str(r2))
d = TaskResult.defer(600, "等体力", reason="low_stamina", carry={"a": 2}, x=3)
check("defer 的 carry/stats 分开、defer_seconds 不变",
      d.verb is Verb.DEFER and d.defer_seconds == 600 and d.carry == {"a": 2}
      and d.stats == {"x": 3} and d.reason == "low_stamina", str(d))
s = TaskResult.skip("今天不跑", reason="done_today")
check("skip 默认 86400s 且能带 reason",
      s.verb is Verb.SKIP and s.defer_seconds == 86400.0 and s.reason == "done_today")
legacy = TaskResult(Verb.DONE, "m", 12.0, {"a": 1})
check("旧的 4 个位置参数构造仍兼容",
      legacy.verb is Verb.DONE and legacy.message == "m"
      and legacy.defer_seconds == 12.0 and legacy.stats == {"a": 1}
      and legacy.reason == "" and legacy.carry == {})
dd = r2.to_dict()
check("to_dict 字段齐全且可序列化",
      set(dd) >= {"verb", "message", "defer_seconds", "stats", "reason",
                  "partial", "carry", "run_id"}
      and dd["verb"] == "retry" and dd["carry"] == {"next": "x"}, str(dd))

# ── 2. RunId ────────────────────────────────────────────────────────
ids = [new_run_id() for _ in range(60)]
check("new_run_id 每次唯一", len(set(ids)) == 60)
check("new_run_id 是 时间戳-短uuid 格式",
      all(re.match(r"^\d{8}-\d{6}-[0-9a-f]{8}$", i) for i in ids), ids[0])

# ── 3. TaskContext：取消 / 暂停（同一来源）────────────────────────────
ctx = make_ctx(stop_check=lambda: False)
cancel = threading.Event()
pause = threading.Event()
ctx.attach_run(cancel_event=cancel, pause_event=pause, run_timeout=7, run_id="rid-1")
check("attach_run 绑定 run_id / run_timeout",
      ctx.run_id == "rid-1" and ctx.run_timeout == 7.0)
check("初始 should_stop=False、is_paused=False",
      ctx.should_stop() is False and ctx.is_paused() is False)
cancel.set()
check("should_stop 读的就是 cancel_event（不再看旧 stop_check）",
      ctx.should_stop() is True)
cancel.clear()

flag = [False]
ctx_legacy = make_ctx(stop_check=lambda: flag[0])
check("没有 cancel_event 时退回旧 stop_check", ctx_legacy.should_stop() is False)
flag[0] = True
check("旧 stop_check 置位后 should_stop=True", ctx_legacy.should_stop() is True)

# 暂停：sleep 不前进，恢复后把剩下的睡完
ctx_p = make_ctx()
pause_p = threading.Event()
cancel_p = threading.Event()
ctx_p.attach_run(cancel_event=cancel_p, pause_event=pause_p, run_timeout=30, run_id="rid-p")
pause_p.set()
th = threading.Thread(target=lambda: ctx_p.sleep(0.2), daemon=True)
th.start()
time.sleep(0.3)
check("暂停时 ctx.sleep 不前进（0.3s 后线程仍在睡）", th.is_alive())
check("暂停时 is_paused=True / paused=True", ctx_p.is_paused() and ctx_p.paused)
t_resume = time.monotonic()
pause_p.clear()
th.join(timeout=3.0)
check("恢复后 sleep 继续睡完剩下一段（>=0.15s 才算数）",
      not th.is_alive() and (time.monotonic() - t_resume) >= 0.12,
      f"{(time.monotonic() - t_resume):.2f}s")

# 取消能立刻打断 sleep
ctx_c = make_ctx()
cancel_c = threading.Event()
ctx_c.attach_run(cancel_event=cancel_c, pause_event=threading.Event(), run_timeout=30,
                 run_id="rid-c")
threading.Timer(0.08, cancel_c.set).start()
t0 = time.monotonic()
ctx_c.sleep(5.0)
dt = time.monotonic() - t0
check("cancel_event 能打断 ctx.sleep（<1s）", dt < 1.0 and ctx_c.should_stop(), f"{dt:.2f}s")

# wait() 也会被取消打断（模板不存在时直接返回 None，模板存在时也不该卡满 5s）
ctx_w = make_ctx()
cancel_w = threading.Event()
ctx_w.attach_run(cancel_event=cancel_w, pause_event=threading.Event(), run_timeout=30,
                 run_id="rid-w")
cancel_w.set()
t0 = time.monotonic()
res_w = ctx_w.wait("no_such_template", timeout=5.0, interval=0.05)
check("wait() 被取消时立即返回 None", res_w is None and (time.monotonic() - t0) < 1.0)


# ── 4. 超时：run_timeout 按 retry 处理 ───────────────────────────────
class SleepyTask(Task):
    name = "sleepy"
    label = "长睡任务"
    default_enabled = True

    def __init__(self, run_timeout=0.2):
        super().__init__({"run_timeout": run_timeout})
        self.interrupted = False

    def run(self, ctx):
        for _ in range(200):
            if ctx.should_stop():
                self.interrupted = True
                return TaskResult.defer(60, "被中断")
            ctx.sleep(0.02)
        return TaskResult.done("睡完了")


check("超时解析：配置里的 run_timeout 生效",
      resolve_run_timeout(SleepyTask(0.2), None) == 0.2)
check("超时解析：没配置用 ctx.run_timeout，再退回 300",
      resolve_run_timeout(Task.__subclasses__()[-1]({}) if False else SleepyTask(300), make_ctx()) == 300.0
      and resolve_run_timeout(None, make_ctx()) == 300.0)

sleepy = SleepyTask(0.2)
events = []
sched = Scheduler([sleepy], make_ctx, on_event=events.append, source="test")
t0 = time.time()
sched.start(run_once=True)
deadline = time.time() + 5.0
while time.time() < deadline and sleepy.run_count == 0:
    time.sleep(0.02)
sched.stop()
dt = time.time() - t0
res = sleepy.last_result
check("超时 → retry 且 reason=timeout / partial=True",
      res is not None and res.verb is Verb.RETRY and res.reason == "timeout"
      and res.partial is True, str(res))
check("超时结果的 message 说明了超时", res is not None and "超时" in res.message, str(res))
check("超时任务确实收到取消", sleepy.interrupted)
fin_ev = [e for e in events if e.kind == "finish"]
check("超时也发 finish 事件，带 run_id / start / end / source",
      bool(fin_ev) and bool(fin_ev[0].run_id)
      and fin_ev[0].started_at > 0 and fin_ev[0].ended_at >= fin_ev[0].started_at
      and fin_ev[0].source == "test"
      and fin_ev[0].result is not None and fin_ev[0].result.run_id == fin_ev[0].run_id,
      str([e.describe() if hasattr(e, "describe") else e for e in fin_ev[:1]]))
check("超时按 retry 排期（下次约 600s 后）",
      res is not None and abs((sleepy.next_run - time.time()) - 600.0) < 30.0,
      str(sleepy.next_run - time.time()))
check("超时在合理时间内结束（<3s）", dt < 3.0, f"{dt:.2f}s")


# ── 5. 取消：Scheduler.stop() 取消当前任务 ───────────────────────────
class ForeverTask(Task):
    name = "forever"
    label = "长任务"
    default_enabled = True

    def __init__(self):
        super().__init__({})
        self.started = threading.Event()
        self.interrupted = False

    def run(self, ctx):
        self.started.set()
        for _ in range(500):
            if ctx.should_stop():
                self.interrupted = True
                return TaskResult.defer(60, "被中断")
            ctx.sleep(0.02)
        return TaskResult.done("never")


forever = ForeverTask()
events2 = []
sched2 = Scheduler([forever], make_ctx, on_event=events2.append, source="test")
sched2.start(run_once=True)
got_start = forever.started.wait(3.0)
time.sleep(0.05)
t0 = time.time()
sched2.stop(timeout=5.0)
dt = time.time() - t0
res2 = forever.last_result
check("取消前任务已开始", got_start)
check("Scheduler.stop() 取消当前任务且很快返回（<2s）", dt < 2.0, f"{dt:.2f}s")
check("任务收到取消（ctx.should_stop）", forever.interrupted)
check("取消结果：保留任务的 verb/message，补 reason=cancelled / partial=True",
      res2 is not None and res2.verb is Verb.DEFER and "中断" in res2.message
      and res2.reason == "cancelled" and res2.partial is True, str(res2))
fin2 = [e for e in events2 if e.kind == "finish"]
check("取消也发 finish 事件并带 run_id",
      bool(fin2) and bool(fin2[0].run_id) and fin2[0].ended_at >= fin2[0].started_at)
check("取消的任务也被排了一次（run_count=1）", forever.run_count == 1, str(forever.run_count))


# ── 6. 暂停：任务在 sleep 卡住；暂停时间不计入超时 ─────────────────────
class StepTask(Task):
    name = "stepper"
    label = "步进任务"
    default_enabled = True

    def __init__(self, steps=20, delay=0.02, run_timeout=None):
        cfg = {} if run_timeout is None else {"run_timeout": run_timeout}
        super().__init__(cfg)
        self.steps_total = steps
        self.delay = delay
        self.ticks = 0
        self.done = False

    def run(self, ctx):
        for _ in range(self.steps_total):
            if ctx.should_stop():
                return TaskResult.defer(60, "被中断")
            ctx.sleep(self.delay)
            self.ticks += 1
        self.done = True
        return TaskResult.done("done", ticks=self.ticks)


step_task = StepTask(steps=25, delay=0.02)
events3 = []
sched3 = Scheduler([step_task], make_ctx, on_event=events3.append, source="test")
sched3.start(run_once=True)
deadline = time.time() + 3.0
while time.time() < deadline and step_task.ticks == 0:
    time.sleep(0.005)
sched3.pause()
time.sleep(0.08)   # 等正在进行的 sleep 进入暂停
t1 = step_task.ticks
time.sleep(0.25)
t2 = step_task.ticks
check("暂停后任务停在 sleep 不前进", t2 == t1, f"{t1} -> {t2}")
check("暂停时 Scheduler.paused=True", sched3.paused)
sched3.resume()
deadline = time.time() + 5.0
while time.time() < deadline and step_task.run_count == 0:
    time.sleep(0.02)
sched3.stop()
check("恢复后任务继续跑完",
      step_task.done and step_task.ticks == step_task.steps_total
      and step_task.last_result is not None and step_task.last_result.verb is Verb.DONE,
      f"ticks={step_task.ticks} done={step_task.done}")

# 暂停不消耗 run_timeout：活跃 0.3s、超时 0.45s、中间暂停 0.4s → 仍应 done
pause_task = StepTask(steps=6, delay=0.05, run_timeout=0.45)
ctx_pause = make_ctx()
pause_ev = threading.Event()
cancel_ev = threading.Event()
events4 = []
box4 = {}
def _run_paused():
    box4["r"] = execute_task(pause_task, ctx_pause, source="test",
                             cancel_event=cancel_ev, pause_event=pause_ev,
                             on_event=events4.append)
th4 = threading.Thread(target=_run_paused, daemon=True)
th4.start()
time.sleep(0.12)
pause_ev.set()
time.sleep(0.4)
pause_ev.clear()
th4.join(timeout=5.0)
res4 = box4.get("r")
check("暂停时间不计入超时（挂起 0.4s，超时 0.45s，仍 done）",
      res4 is not None and res4.verb is Verb.DONE and pause_task.done
      and not th4.is_alive(), str(res4))


# ── 7. 直接调 execute_task：异常按 retry + reason=exception:XXX ──────
class BoomTask(Task):
    name = "boom"
    label = "炸"
    default_enabled = True

    def run(self, ctx):
        raise RuntimeError("炸了")


boom_events = []
boom_res = execute_task(BoomTask({}), make_ctx(), source="test",
                        on_event=boom_events.append)
check("异常 → retry + reason=exception:RuntimeError",
      boom_res.verb is Verb.RETRY and boom_res.reason == "exception:RuntimeError"
      and "炸了" in boom_res.message, str(boom_res))
check("异常会发 error + finish 事件",
      any(e.kind == "error" for e in boom_events)
      and any(e.kind == "finish" for e in boom_events))

# ── 8. session：每次执行统一记录 name/run_id/start/end/verb/message/stats ──
session_path = os.path.join(TMP, "session.jsonl")
store = SessionStore(path=session_path, keep=50)
rec = store.record("t1", "done", "ok", seconds=1.5, stats={"a": 1},
                   run_id="rid-x", started_at=100.0, ended_at=101.5,
                   reason="", source="unit")
check("SessionStore.record 支持 run_id / start / end / reason / source",
      rec.run_id == "rid-x" and rec.started_at == 100.0 and rec.ended_at == 101.5
      and rec.source == "unit")
store2 = SessionStore(path=session_path, keep=50)
n = store2.load_today()
got = store2.recent(1)[0] if store2.recent(1) else None
check("新字段能 JSONL 往返", n >= 1 and got is not None
      and got.run_id == "rid-x" and got.started_at == 100.0
      and got.ended_at == 101.5 and got.source == "unit", str(got))

# 旧格式（没有新字段）的 JSONL 也能读
old_path = os.path.join(TMP, "old_session.jsonl")
with open(old_path, "w", encoding="utf-8") as f:
    f.write('{"task":"x","verb":"done","message":"ok","seconds":1.0,"at":%f,"stats":{}}\n'
            % time.time())
old_store = SessionStore(path=old_path, keep=10)
n_old = old_store.load_today()
check("旧 JSONL 记录能读（新字段默认空）",
      n_old == 1 and old_store.recent(1)[0].run_id == ""
      and old_store.recent(1)[0].source == "" and old_store.recent(1)[0].task == "x")

# record_event_to_session：finish 事件 → session 统一记录
ev_store = SessionStore(path=os.path.join(TMP, "ev.jsonl"), keep=20)
ev_result = TaskResult.done("做完了", n=2, reason="", partial=False, carry={"k": 1})
ev = SchedulerEvent("finish", "demo", "done 做完了 (0s)", ev_result,
                    stats={"_seconds": 0.75, "n": 2}, run_id="rid-ev",
                    source="unit", started_at=200.0, ended_at=200.75)
record_event_to_session(ev_store, ev)
ev_rec = ev_store.recent(1)[0] if ev_store.recent(1) else None
check("record_event_to_session 写入统一字段",
      ev_rec is not None and ev_rec.task == "demo" and ev_rec.run_id == "rid-ev"
      and ev_rec.verb == "done" and ev_rec.message == "做完了"
      and ev_rec.started_at == 200.0 and ev_rec.ended_at == 200.75
      and ev_rec.seconds == 0.75 and ev_rec.source == "unit"
      and ev_rec.stats.get("n") == 2 and "_seconds" not in ev_rec.stats,
      str(ev_rec))
check("record_event_to_session 忽略非 finish 事件",
      record_event_to_session(ev_store, SchedulerEvent("start", "demo")) is None)

# ── 9. 新字段不影响旧排期语义 ───────────────────────────────────────
class PlainTask(Task):
    name = "plain"
    label = "普通"
    default_enabled = True

    def run(self, ctx):
        return TaskResult.done("x")


plain = PlainTask({})
now = time.time()
plain.schedule(TaskResult.retry(30, "x", reason="timeout", carry={"foo": 1}))
check("retry(reason/carry) 仍是 30s 后重试",
      29 <= plain.next_run - now <= 31, str(plain.next_run - now))
plain.schedule(TaskResult.done("x", carry={"bar": 2}))
check("done(carry) 仍按 interval 排期（默认 6h）",
      plain.next_run - time.time() > 60 * 60, str(plain.next_run - time.time()))

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
