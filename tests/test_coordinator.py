"""测试：TaskCoordinator（全进程唯一运行入口 / 状态机 / 取消 / 暂停 / 窗口重建）。

不碰游戏、不需要 GUI / pytest：注入假的 App（假 capture / input 的任务上下文）与内存任务。

用法::

    python tests/test_coordinator.py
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

from bso_gi.session import SessionStore  # noqa: E402
from bso_gi.tasks.base import Task, TaskContext, TaskResult, Verb  # noqa: E402
from bso_gi.tasks.coordinator import (  # noqa: E402
    TaskCoordinator,
    get_coordinator,
    reset_coordinator,
    set_coordinator,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


TMP = _td.tempdir("bso_coord_")


# ── 假环境 ────────────────────────────────────────────────────────────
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


def make_context(run_id=""):
    return TaskContext(capture=FakeCapture(), input_=FakeInput(), config=FakeConfig(),
                       logger=FakeLog(), template_dir=TMP, run_id=run_id)


class FakeApp:
    """假的 App 运行环境：只实现 coordinator 用到的接口。"""

    def __init__(self, session, win_ref):
        self.session = session
        self.win_ref = win_ref          # [True/False] 共享的「窗口存在」开关
        self.config = None
        self.resources_started = False
        self.start_calls = 0
        self.stop_calls = 0
        self.contexts = []
        self.hotkeys = None

    def window_alive(self):
        return bool(self.win_ref[0]) and self.resources_started

    def start_resources(self, hotkey_handlers=None):
        self.start_calls += 1
        if not self.win_ref[0]:
            raise RuntimeError("没有找到《蓝色星原：旅谣》的窗口，请先启动游戏并保持窗口化运行")
        self.resources_started = True
        self.hotkeys = hotkey_handlers
        return self

    def stop_resources(self):
        self.stop_calls += 1
        self.resources_started = False

    def new_context(self, run_id=""):
        ctx = make_context(run_id)
        self.contexts.append(ctx)
        return ctx

    def snapshot(self, name="snap.png"):
        return os.path.join(TMP, name)


class Work(Task):
    """测试任务：按 steps × delay 睡一会儿；可被取消 / 暂停。"""

    default_enabled = True

    def __init__(self, name, steps=2, delay=0.01, log=None, result=None, run_timeout=None):
        cfg = {} if run_timeout is None else {"run_timeout": run_timeout}
        super().__init__(cfg)
        self.name = name
        self.label = name
        self.steps = steps
        self.delay = delay
        self.log = log if log is not None else []
        self.result = result
        self.started = threading.Event()
        self.done = threading.Event()
        self.interrupted = False
        self.ticks = 0
        self.ctx_seen = []

    def run(self, ctx):
        self.started.set()
        self.ctx_seen.append(ctx)
        for _ in range(self.steps):
            if ctx.should_stop():
                self.interrupted = True
                return TaskResult.defer(60, "被中断")
            ctx.sleep(self.delay)
            self.ticks += 1
        self.done.set()
        if self.result is not None:
            return self.result
        self.log.append(self.name)
        return TaskResult.done("ok", steps=self.steps)


def make_coord(session, tasks_by_name=None, events=None, provider_tasks=None,
               win_ref=None):
    """组一个 coordinator：app_factory 是计数用的 FakeApp，任务工厂查 tasks_by_name。"""
    created = []
    win = win_ref if win_ref is not None else [True]
    tasks_by_name = tasks_by_name if tasks_by_name is not None else {}
    if provider_tasks is None:
        provider_tasks = list(tasks_by_name.values())

    def app_factory():
        app = FakeApp(session, win)
        created.append(app)
        return app

    coord = TaskCoordinator(
        app_factory=app_factory,
        task_factory=lambda n: tasks_by_name[n],
        tasks_provider=lambda cfg: list(provider_tasks),
        session=session,
        on_event=(events.append if events is not None else None),
        prepare=lambda ctx: None,      # 测试里不跑 back_to_main（不需要模板 / 画面）
        resident_retry_delay=0.2,
    )
    return coord, created, win


print("TaskCoordinator")
print("-" * 58)

# ── 1. run：单任务立即跑一次 ─────────────────────────────────────────
print("单任务 run")
s1 = SessionStore(path=os.path.join(TMP, "s1.jsonl"), keep=100)
ev1 = []
work = Work("work", steps=5, delay=0.01)
coord, created, win = make_coord(s1, {"work": work}, events=ev1)
rid = coord.run("work", source="manual")
check("run 返回 RunId（时间戳-uuid）",
      isinstance(rid, str) and re.match(r"^\d{8}-\d{6}-[0-9a-f]{8}$", rid), str(rid))
check("任务开始执行", work.started.wait(2.0))
snap = coord.snapshot()
check("运行中 snapshot：state=running / 当前任务 / 当前 RunId",
      snap["state"] == "running" and snap["current_task"] == "work"
      and snap["current_run_id"] == rid, str(snap))
check("运行中 version 是正数", snap["version"] > 0)
ok = coord.wait_idle(5.0)
check("跑完后回到 idle", ok and coord.state == "idle")
check("任务执行了一次", work.done.is_set() and work.log == ["work"])
check("任务拿到的 ctx.run_id == run 返回的 RunId",
      bool(work.ctx_seen) and work.ctx_seen[-1].run_id == rid)
starts = [e for e in ev1 if e.kind == "start"]
fin = [e for e in ev1 if e.kind == "finish"]
check("发 start 事件（带 run_id）", len(starts) == 1 and starts[0].run_id == rid)
check("发 finish 事件（带 run_id / start / end / source / result）",
      len(fin) == 1 and fin[0].task == "work" and fin[0].run_id == rid
      and fin[0].source == "manual" and fin[0].started_at > 0
      and fin[0].ended_at >= fin[0].started_at
      and fin[0].result is not None and fin[0].result.verb is Verb.DONE
      and fin[0].result.run_id == rid, str(fin[:1]))
recs = s1.recent(5)
check("session 写入一条统一记录（name/run_id/start/end/verb/message/stats）",
      len(recs) == 1 and recs[0].task == "work" and recs[0].verb == "done"
      and recs[0].message == "ok" and recs[0].run_id == rid
      and recs[0].started_at > 0 and recs[0].ended_at >= recs[0].started_at
      and recs[0].source == "manual" and recs[0].stats.get("steps") == 5,
      str(recs[0] if recs else None))
snap = coord.snapshot()
check("snapshot 能查上次结果 / 上次 RunId",
      snap["last_task"] == "work" and snap["last_run_id"] == rid
      and snap["last_result"] is not None and snap["last_result"]["verb"] == "done"
      and snap["last_result"]["stats"].get("steps") == 5
      and snap["current_task"] == "", str(snap))
check("内部持有一个 App 实例（只建了一次）",
      len(created) == 1 and created[0].start_calls == 1 and coord.app is created[0])
stopped = coord.stop()
check("stop 释放运行环境与 App",
      stopped and coord.app is None and created[0].stop_calls >= 1
      and not created[0].resources_started and coord.state == "idle")

# ── 2. 并发提交被拒绝（同一时间只允许一个任务）────────────────────────
print("\n并发提交被拒")
s2 = SessionStore(path=os.path.join(TMP, "s2.jsonl"), keep=100)
ev2 = []
slow = Work("slow", steps=20, delay=0.02)     # 约 0.4s
quick = Work("quick", steps=1, delay=0.001)
coord, created, win = make_coord(s2, {"slow": slow, "quick": quick}, events=ev2)
rid_slow = coord.run("slow")
slow.started.wait(2.0)
rid_second = coord.run("quick", source="manual")
check("正在跑任务时提交第二个任务被拒绝并给原因",
      rid_second is None and "忙" in coord.last_error, coord.last_error)
snap = coord.snapshot()
check("拒绝时 snapshot 仍显示当前任务",
      snap["state"] == "running" and snap["current_task"] == "slow"
      and snap["current_run_id"] == rid_slow)
coord.wait_idle(5.0)
rid_quick = coord.run("quick")
check("任务结束后可以再次提交", rid_quick is not None)
coord.wait_idle(5.0)
check("后来提交的 quick 也跑完了", quick.done.is_set())
coord.stop()

# ── 3. run_pipeline：按顺序各跑一次 ───────────────────────────────────
print("\nrun_pipeline")
s3 = SessionStore(path=os.path.join(TMP, "s3.jsonl"), keep=100)
ev3 = []
order = []
tasks3 = {n: Work(n, steps=1, delay=0.005, log=order) for n in ("b", "a", "c")}
coord, created, win = make_coord(s3, tasks3, events=ev3)
jid = coord.run_pipeline(["b", "a", "c"], source="pipeline")
check("run_pipeline 返回 job id", isinstance(jid, str) and bool(jid))
ok = coord.wait_idle(5.0)
check("按给定顺序执行", ok and order == ["b", "a", "c"], str(order))
fin3 = [e for e in ev3 if e.kind == "finish"]
check("每个任务都有 finish 事件，run_id 各不相同，source=pipeline",
      len(fin3) == 3 and len({e.run_id for e in fin3}) == 3
      and all(e.source == "pipeline" for e in fin3)
      and all(e.run_id for e in fin3), str([(e.task, e.run_id) for e in fin3]))
pf3 = [e for e in ev3 if e.kind == "pipeline_finish"]
check("发 pipeline_finish 事件并带结果汇总",
      len(pf3) == 1 and len(pf3[0].stats.get("results", [])) == 3
      and [r["task"] for r in pf3[0].stats["results"]] == ["b", "a", "c"],
      str(pf3[:1]))
snap = coord.snapshot()
check("进度可查（total=3 / done=3）",
      snap["progress"].get("total") == 3 and len(snap["progress"].get("done", [])) == 3
      and snap["progress"].get("index") == 3, str(snap["progress"]))
recs3 = s3.recent(10)
check("三次执行都写入 session（source=pipeline / 各有 run_id）",
      len(recs3) == 3 and all(r.source == "pipeline" and r.run_id for r in recs3)
      and [r.task for r in recs3] == ["b", "a", "c"], str([r.task for r in recs3]))
coord.stop()

# ── 4. pause / resume ────────────────────────────────────────────────
print("\npause / resume")
s4 = SessionStore(path=os.path.join(TMP, "s4.jsonl"), keep=100)
ev4 = []
p_task = Work("pausey", steps=20, delay=0.02)   # 约 0.4s
other = Work("other", steps=1, delay=0.001)
coord, created, win = make_coord(s4, {"pausey": p_task, "other": other}, events=ev4)
rid = coord.run("pausey")
p_task.started.wait(2.0)
time.sleep(0.06)
coord.pause()
check("pause 后状态 paused / paused=True",
      coord.state == "paused" and coord.snapshot()["paused"] is True)
check("pause 返回 True", coord.pause() is True)
time.sleep(0.08)
t1 = p_task.ticks
time.sleep(0.25)
t2 = p_task.ticks
check("暂停期间任务停在 sleep 不前进", t2 == t1, f"{t1} -> {t2}")
r_paused = coord.run("other")
check("暂停时提交新任务被拒绝", r_paused is None and "暂停" in coord.last_error,
      coord.last_error)
coord.resume()
check("resume 后状态回到 running", coord.state == "running")
ok = coord.wait_idle(5.0)
check("恢复后任务跑完（20 步）",
      ok and p_task.done.is_set() and p_task.ticks == 20,
      f"ticks={p_task.ticks} done={p_task.done}")
rec4 = s4.recent(5)
check("暂停恢复后结果正常记录", len(rec4) == 1 and rec4[0].verb == "done"
      and rec4[0].run_id == rid)
coord.stop()

# ── 5. stop：取消当前任务 / 释放环境 / 之后可重启 ──────────────────────
print("\nstop / 取消")
s5 = SessionStore(path=os.path.join(TMP, "s5.jsonl"), keep=100)
ev5 = []
tasks5 = {"long": Work("long", steps=200, delay=0.02)}   # 约 4s
coord, created, win = make_coord(s5, tasks5, events=ev5)
long_task = tasks5["long"]
rid = coord.run("long")
long_task.started.wait(2.0)
time.sleep(0.05)
t0 = time.time()
stopped = coord.stop(timeout=5.0)
dt = time.time() - t0
check("stop 取消当前任务并很快返回（<3s）", stopped and dt < 3.0, f"{dt:.2f}s")
check("任务收到取消并退出", long_task.interrupted and not long_task.done.is_set())
check("stop 后 idle / 常驻关闭", coord.state == "idle" and not coord.resident)
check("stop 释放 App 运行环境",
      coord.app is None and created[0].stop_calls >= 1
      and not created[0].resources_started)
rec5 = s5.recent(1)
check("取消记录写 session（reason=cancelled，run_id 对得上）",
      len(rec5) == 1 and rec5[0].run_id == rid and rec5[0].reason == "cancelled",
      str(rec5[0] if rec5 else None))
check("取消结果 partial=True（保留任务自己的 verb/message）",
      coord.last_result is not None and coord.last_result.partial is True
      and coord.last_result.reason == "cancelled", str(coord.last_result))
tasks5["after"] = Work("after", steps=1, delay=0.001)
rid_after = coord.run("after")
check("stop 之后可以重新提交（重建 App）", rid_after is not None)
coord.wait_idle(5.0)
check("重建的 App 执行了任务",
      len(created) >= 2 and tasks5["after"].done.is_set()
      and created[-1].start_calls >= 1, str(len(created)))
coord.stop()

# ── 6. 窗口消失 → 释放旧 App、重建新 App ──────────────────────────────
print("\n窗口消失 / 重建")
s6 = SessionStore(path=os.path.join(TMP, "s6.jsonl"), keep=100)
ev6 = []
tasks6 = {"t1": Work("t1", steps=1, delay=0.001), "t2": Work("t2", steps=1, delay=0.001)}
coord, created, win = make_coord(s6, tasks6, events=ev6)
coord.run("t1")
coord.wait_idle(5.0)
check("第一次运行用 App1", len(created) == 1 and created[0].start_calls == 1
      and tasks6["t1"].done.is_set())
created[0].window_alive = lambda: False   # 模拟窗口消失
coord.run("t2")
coord.wait_idle(5.0)
check("窗口消失后释放旧 App 并重建新 App",
      len(created) == 2 and created[0].stop_calls >= 1
      and created[0].resources_started is False
      and created[1].start_calls == 1 and tasks6["t2"].done.is_set(),
      f"created={len(created)} stop1={created[0].stop_calls}")
check("发了 window 事件", any(e.kind == "window" for e in ev6))
coord.stop()

# ── 7. 窗口不存在 → 报错不崩；窗口出现后重试成功 ──────────────────────
print("\n窗口不存在 → 重试")
s7 = SessionStore(path=os.path.join(TMP, "s7.jsonl"), keep=100)
ev7 = []
win_ref = [False]
t7 = Work("w", steps=1, delay=0.001)
coord, created, win = make_coord(s7, {"w": t7}, events=ev7, win_ref=win_ref)
rid7 = coord.run("w")
check("窗口不存在时 run 仍被受理（异步启动运行环境）", rid7 is not None)
coord.wait_idle(5.0)
check("运行环境启动失败：last_error 有原因、任务没执行、有 error 事件",
      not t7.done.is_set() and "运行环境" in coord.last_error
      and any(e.kind == "error" for e in ev7), coord.last_error)
check("失败时不写执行记录", len(s7.recent(5)) == 0)
win_ref[0] = True   # 窗口出现
rid7b = coord.run("w")
coord.wait_idle(5.0)
check("窗口出现后重试成功（同一个 App 再次 start_resources）",
      t7.done.is_set() and len(created) == 1 and created[0].start_calls == 2,
      f"created={len(created)} start={created[0].start_calls if created else '?'}")
coord.stop()

# ── 8. run_once ──────────────────────────────────────────────────────
print("\nrun_once")
s8 = SessionStore(path=os.path.join(TMP, "s8.jsonl"), keep=100)
ev8 = []
order8 = []
tasks8 = {"x": Work("x", steps=1, delay=0.002, log=order8),
          "y": Work("y", steps=1, delay=0.002, log=order8)}
coord, created, win = make_coord(s8, tasks8, events=ev8)
jid8 = coord.run_once(source="once")
check("run_once 被受理", jid8 is not None)
coord.wait_idle(5.0)
check("run_once 把所有启用任务各跑一次", order8 == ["x", "y"], str(order8))
check("run_once 发 pipeline_finish",
      any(e.kind == "pipeline_finish" for e in ev8))
coord.stop()

# ── 9. start_resident：常驻按 next_run 轮转，idle 时仍可提交立即任务 ───
print("\nstart_resident")
s9 = SessionStore(path=os.path.join(TMP, "s9.jsonl"), keep=100)
ev9 = []
tasks9 = {"r1": Work("r1", steps=1, delay=0.005), "r2": Work("r2", steps=1, delay=0.005)}
tasks9["r2"].next_run = time.time() + 3600      # 先不让它到点
coord, created, win = make_coord(s9, tasks9, events=ev9)
ok_res = coord.start_resident()
check("start_resident 成功", ok_res and coord.resident)
deadline = time.time() + 5.0
while time.time() < deadline and tasks9["r1"].run_count == 0:
    time.sleep(0.02)
check("常驻模式跑了到点的任务（r1，run_count=1）",
      tasks9["r1"].run_count == 1 and tasks9["r1"].done.is_set(),
      str(tasks9["r1"].run_count))
check("没到点的任务不跑", tasks9["r2"].run_count == 0 and not tasks9["r2"].done.is_set())
coord.wait_idle(2.0)
tasks9["extra"] = Work("extra", steps=1, delay=0.001)
rid_extra = coord.run("extra")
check("常驻 idle 时可以提交立即任务", rid_extra is not None, coord.last_error)
coord.wait_idle(5.0)
check("立即任务在常驻模式下被执行", tasks9["extra"].done.is_set())
snap9 = coord.snapshot()
check("snapshot 显示常驻状态与常驻任务",
      snap9["resident"] is True and "r1" in snap9["resident_tasks"]
      and snap9["last_task"] == "extra", str(snap9.get("resident_tasks")))
check("resident 任务那次执行 source=resident",
      any(e.kind == "finish" and e.task == "r1" and e.source == "resident" for e in ev9))
ok_stop9 = coord.stop()
check("stop 关闭常驻并释放 App",
      ok_stop9 and not coord.resident and coord.state == "idle" and coord.app is None)

# ── 10. cancel_active：取消 pipeline 当前任务并停止后续 ───────────────
print("\ncancel_active")
s10 = SessionStore(path=os.path.join(TMP, "s10.jsonl"), keep=100)
ev10 = []
tasks10 = {"a": Work("a", steps=20, delay=0.02), "b": Work("b", steps=1, delay=0.001)}
coord, created, win = make_coord(s10, tasks10, events=ev10)
coord.run_pipeline(["a", "b"], source="pipeline")
tasks10["a"].started.wait(2.0)
time.sleep(0.03)
ok_cancel = coord.cancel_active("cancelled")
coord.wait_idle(5.0)
check("cancel_active 取消当前任务并停止后续任务",
      ok_cancel and tasks10["a"].interrupted and not tasks10["b"].started.is_set(),
      str(tasks10["b"].started.is_set()))
check("pipeline 取消后也发 pipeline_finish",
      any(e.kind == "pipeline_finish" for e in ev10))
rec10 = s10.recent(5)
check("只记录了被取消的第一个任务", len(rec10) == 1 and rec10[0].task == "a"
      and rec10[0].reason == "cancelled", str([r.task for r in rec10]))
coord.stop()

# ── 11. 协调器里的超时 → retry（timeout）──────────────────────────────
print("\n协调器里的超时")
s11 = SessionStore(path=os.path.join(TMP, "s11.jsonl"), keep=100)
ev11 = []
t11 = Work("slow_timeout", steps=200, delay=0.02, run_timeout=0.2)
coord, created, win = make_coord(s11, {"slow_timeout": t11}, events=ev11)
rid11 = coord.run("slow_timeout")
t11.started.wait(2.0)
t0 = time.time()
ok11 = coord.wait_idle(5.0)
dt = time.time() - t0
check("协调器里超时 → retry + reason=timeout + partial=True",
      ok11 and coord.last_result is not None
      and coord.last_result.verb is Verb.RETRY
      and coord.last_result.reason == "timeout"
      and coord.last_result.partial is True, str(coord.last_result))
check("超时在 3s 内收尾", dt < 3.0, f"{dt:.2f}s")
rec11 = s11.recent(1)
check("超时记录写 session（reason=timeout / verb=retry / run_id 对得上）",
      len(rec11) == 1 and rec11[0].run_id == rid11
      and rec11[0].verb == "retry" and rec11[0].reason == "timeout",
      str(rec11[0] if rec11 else None))
coord.stop()

# ── 12. 进程级单例 ──────────────────────────────────────────────────
print("\n进程级单例")
reset_coordinator(shutdown=False)
c1 = get_coordinator()
c2 = get_coordinator()
check("get_coordinator 返回同一实例", c1 is c2)
newc = TaskCoordinator()
prev = set_coordinator(newc)
c3 = get_coordinator()
check("set_coordinator 可替换全局实例（测试用），返回旧实例",
      prev is c1 and c3 is newc and c3 is not c1)
reset_coordinator(shutdown=False)
c4 = get_coordinator()
check("reset_coordinator 后重新创建", c4 is not c3)
reset_coordinator(shutdown=False)

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
