"""测试：一条龙 v2 接执行器（GUI 计划/参数覆写 + TaskCoordinator 的 stop_on_failure / after_action）。

不碰游戏、不需要 Tk root / pytest：
- GUI 侧只测纯函数（gui_tk.pipeline_plan_for / build_pipeline_tasks）与 v1→v2 读写迁移；
- 协调器侧用假 App / 假 capture 的任务上下文 + 内存任务。

覆盖：
1. resolve_plan → [(task, params)]：顺序 / enabled 过滤 / 深合并 params / 任务实例 config 被覆写；
2. on_failure：stop_on_failure=True 第一个非 done 就停；默认 continue 跑完；
3. after_action："" 不动；"wait" 不停运行环境；"stop" 停掉常驻并释放运行环境；
4. run_pipeline 支持 Task 实例与任务名；非法 after_action 被拒绝；
5. GUI 的 load/save/normalize 委托 OneDragonConfig：v1 自动迁 v2、v2 字段往返、原子写无 .tmp 残留。

用法::

    python tests/test_pipeline_v2.py
"""
from __future__ import annotations

import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT, TESTS_DIR, os.path.join(ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tempdir as _td  # noqa: E402  统一清理

from bso_gi.config import atomic_write_yaml, read_yaml  # noqa: E402
from bso_gi.session import SessionStore  # noqa: E402
from bso_gi.tasks.base import Task, TaskContext, TaskResult, Verb  # noqa: E402
from bso_gi.tasks.coordinator import TaskCoordinator  # noqa: E402

import gui_tk  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def wait_until(cond, timeout=5.0, step=0.01):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


TMP = _td.tempdir("bso_pipeline_v2_")


# ── 假环境（协调器）─────────────────────────────────────────────────────
class FakeCapture:
    def save_debug(self, name):
        return os.path.join(TMP, name)


class FakeInput:
    def click(self, *a, **k):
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
    def __init__(self, session, win_ref):
        self.session = session
        self.win_ref = win_ref
        self.config = None
        self.resources_started = False
        self.start_calls = 0
        self.stop_calls = 0

    def window_alive(self):
        return bool(self.win_ref[0]) and self.resources_started

    def start_resources(self, hotkey_handlers=None):
        self.start_calls += 1
        if not self.win_ref[0]:
            raise RuntimeError("没有找到游戏窗口")
        self.resources_started = True
        return self

    def stop_resources(self):
        self.stop_calls += 1
        self.resources_started = False

    def new_context(self, run_id=""):
        return make_context(run_id)

    def snapshot(self, name="snap.png"):
        return os.path.join(TMP, name)


class Work(Task):
    """跑一下就把预定结果返回的测试任务（记录是否跑过）。"""

    default_enabled = True

    def __init__(self, name, result=None, log=None):
        super().__init__({"enabled": True})
        self.name = name
        self.label = name
        self._result = result if result is not None else TaskResult.done("ok")
        self.log = log if log is not None else []
        self.ran = False

    def run(self, ctx):
        self.ran = True
        self.log.append(self.name)
        return self._result


def make_coord(session, tasks_by_name=None, provider_tasks=None, events=None):
    created = []
    win = [True]
    tasks_by_name = tasks_by_name or {}
    provider_tasks = provider_tasks if provider_tasks is not None else list(tasks_by_name.values())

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
        prepare=lambda ctx: None,
        resident_retry_delay=0.2,
        game_ready_detector=lambda frame: "main_hud",   # 假 ctx 不出帧：视为已进游戏
    )
    return coord, created, win


print("一条龙 v2 接 GUI / 执行器")
print("-" * 58)

# ════════════════════════════════════════════════════════════════════════
print("A. GUI：v1→v2 迁移 / v2 读写（委托 OneDragonConfig）")

cfg_dir = os.path.join(TMP, "cfg")
os.makedirs(os.path.join(cfg_dir, "tasks"), exist_ok=True)
atomic_write_yaml(os.path.join(cfg_dir, "tasks", "home_base.yaml"),
                  {"enabled": True, "feed_enabled": True, "load_timeout": 60,
                   "ocr": {"enabled": True, "min_stamina": 20}})
atomic_write_yaml(os.path.join(cfg_dir, "tasks", "claim_rewards.yaml"),
                  {"enabled": False, "max_rounds": 3})
atomic_write_yaml(os.path.join(cfg_dir, "tasks", "order_board.yaml"),
                  {"enabled": True, "max_orders": 3})

v1_text = (
    "current: 默认配置\n"
    "configs:\n"
    "  默认配置:\n"
    "    order: [home_base, claim_rewards]\n"
    "    enabled: {home_base: true, claim_rewards: false}\n"
    "  晚间:\n"
    "    order: [order_board]\n"
    "    enabled: {order_board: true}\n"
)
with open(os.path.join(cfg_dir, "onedragon.yaml"), "w", encoding="utf-8") as f:
    f.write(v1_text)
od = gui_tk.load_onedragon(cfg_dir)
entry0 = od["configs"]["默认配置"]
check("load_onedragon：v1 自动迁成 v2（schema_version=2 / params / after_action / on_failure）",
      od.get("schema_version") == 2
      and entry0["order"] == ["home_base", "claim_rewards"]
      and entry0["enabled"] == {"home_base": True, "claim_rewards": False}
      and entry0["params"] == {}
      and entry0["after_action"] == ""
      and entry0["on_failure"] == "continue", str(od))
check("load_onedragon：多套配置 / current 不丢",
      od.get("current") == "默认配置"
      and od["configs"]["晚间"]["order"] == ["order_board"]
      and od["configs"]["晚间"]["enabled"] == {"order_board": True})

od["configs"]["默认配置"]["params"] = {"home_base": {"feed_enabled": False}}
od["configs"]["默认配置"]["after_action"] = "wait"
od["configs"]["默认配置"]["on_failure"] = "stop"
gui_tk.save_onedragon(od, cfg_dir)
disk = read_yaml(os.path.join(cfg_dir, "onedragon.yaml"), {})
with open(os.path.join(cfg_dir, "onedragon.yaml"), "r", encoding="utf-8") as f:
    disk_text = f.read()
check("save_onedragon：写出 v2（schema_version / params / after_action / on_failure）",
      disk.get("schema_version") == 2
      and disk["configs"]["默认配置"]["params"] == {"home_base": {"feed_enabled": False}}
      and disk["configs"]["默认配置"]["after_action"] == "wait"
      and disk["configs"]["默认配置"]["on_failure"] == "stop", str(disk))
check("save_onedragon：带 v2 注释头且无 .tmp 残留",
      disk_text.startswith("# 一条龙配置 v2")
      and not [n for n in os.listdir(cfg_dir) if n.endswith(".tmp")])
od2 = gui_tk.load_onedragon(cfg_dir)
check("v2 字段经 save → load 往返不丢",
      od2["configs"]["默认配置"]["params"] == {"home_base": {"feed_enabled": False}}
      and od2["configs"]["默认配置"]["after_action"] == "wait"
      and od2["configs"]["默认配置"]["on_failure"] == "stop")

# normalize_onedragon 旧简式（顶层 order/enabled）→ v2
od3 = gui_tk.normalize_onedragon(
    {"order": ["home_base", "claim_rewards"],
     "enabled": {"home_base": True, "claim_rewards": False}}, cfg_dir)
check("normalize_onedragon：顶层简式包成 v2 的「默认配置」",
      od3.get("schema_version") == 2
      and od3.get("current") == "默认配置"
      and od3["configs"]["默认配置"]["order"] == ["home_base", "claim_rewards"]
      and od3["configs"]["默认配置"]["enabled"] == {"home_base": True, "claim_rewards": False}
      and od3["configs"]["默认配置"]["params"] == {}, str(od3))
od4 = gui_tk.normalize_onedragon(None, cfg_dir)
check("normalize_onedragon(None)：退回默认 v2（一套配置）",
      od4.get("schema_version") == 2 and len(od4.get("configs", {})) == 1
      and od4["configs"]["默认配置"]["order"][0] == "open_game", str(od4))

# ════════════════════════════════════════════════════════════════════════
print("\nB. resolve_plan：顺序 / enabled 过滤 / params 深合并 → Task 实例")
data = {
    "schema_version": 2,
    "current": "默认配置",
    "configs": {
        "默认配置": {
            "order": ["home_base", "self_check", "claim_rewards", "order_board", "no_such_task"],
            "enabled": {"home_base": True, "self_check": False, "claim_rewards": True,
                        "order_board": True, "no_such_task": True},
            "params": {"home_base": {"feed_enabled": False, "ocr": {"min_stamina": 5}},
                       "claim_rewards": {"max_rounds": 9}},
            "after_action": "stop",
            "on_failure": "stop",
        },
        "备用": {
            "order": ["order_board"],
            "enabled": {"order_board": True},
            "params": {"order_board": {"max_orders": 1}},
        },
    },
}
entry, plan = gui_tk.pipeline_plan_for(data, "默认配置", cfg_dir)
names = [n for n, _p in plan]
check("plan 顺序 = order 且过滤掉 enabled=false（self_check）",
      names == ["home_base", "claim_rewards", "order_board", "no_such_task"], str(names))
by_name = dict(plan)
hb = by_name["home_base"]
check("params 深合并：任务 yaml ← 一条龙 params（嵌套 ocr 逐键合并）",
      hb.get("enabled") is True and hb.get("feed_enabled") is False
      and hb.get("load_timeout") == 60
      and hb.get("ocr") == {"enabled": True, "min_stamina": 5}, str(hb))
cr = by_name["claim_rewards"]
check("任务 yaml 的 enabled=false 在 plan 里统一变 true，仍按一条龙 enabled 决定是否执行",
      cr.get("enabled") is True and cr.get("max_rounds") == 9, str(cr))
check("entry 的 after_action / on_failure 可读出来",
      entry.after_action == "stop" and entry.on_failure == "stop")
check("plan 返回副本（改 plan 不影响原 data）",
      hb is not data["configs"]["默认配置"]["params"]["home_base"]
      and hb.get("feed_enabled") is False)
check("另一套配置（缺 params 字段的旧写法）走默认值",
      gui_tk.pipeline_plan_for(data, "备用", cfg_dir)[0].after_action == ""
      and gui_tk.pipeline_plan_for(data, "备用", cfg_dir)[0].on_failure == "continue"
      and gui_tk.pipeline_plan_for(data, "备用", cfg_dir)[1][0][1]["max_orders"] == 1)

tasks = gui_tk.build_pipeline_tasks(plan)
check("build_pipeline_tasks：注册表里有的才建（no_such_task 跳过）",
      [t.name for t in tasks] == ["home_base", "claim_rewards", "order_board"],
      str([t.name for t in tasks]))
hbt = next(t for t in tasks if t.name == "home_base")
crt = next(t for t in tasks if t.name == "claim_rewards")
obt = next(t for t in tasks if t.name == "order_board")
check("Task 实例 config = 合并后的 params（覆写生效）",
      hbt.config.get("feed_enabled") is False
      and hbt.config.get("ocr") == {"enabled": True, "min_stamina": 5}
      and hbt.config.get("load_timeout") == 60
      and crt.config.get("max_rounds") == 9
      and obt.config.get("max_orders") == 3)
check("Task 实例 enabled=True（一条龙 plan 里出现 = 要跑）",
      hbt.enabled is True and crt.enabled is True and obt.enabled is True)

class DummyTask(Task):
    name = "dummy"
    label = "dummy"

    def run(self, ctx):
        return TaskResult.done("x")


dummies = gui_tk.build_pipeline_tasks([("dummy", {"enabled": True, "x": 5}),
                                       ("missing", {"enabled": True})],
                                      registry={"dummy": DummyTask})
check("build_pipeline_tasks 支持注入自定义 registry，未知任务跳过",
      len(dummies) == 1 and dummies[0].name == "dummy"
      and dummies[0].config.get("x") == 5)

# ════════════════════════════════════════════════════════════════════════
print("\nC. coordinator.run_pipeline：stop_on_failure")
s1 = SessionStore(path=os.path.join(TMP, "c1.jsonl"), keep=100)
ev1 = []
order1 = []
a1 = Work("a", TaskResult.done("a ok"), order1)
b1 = Work("b", TaskResult.retry(30, "b 失败"), order1)
c1 = Work("c", TaskResult.done("c ok"), order1)
coord, created, win = make_coord(s1, {"a": a1, "b": b1, "c": c1}, events=ev1)
jid = coord.run_pipeline([a1, b1, c1], stop_on_failure=True)
check("run_pipeline 接受 Task 实例列表", jid is not None)
coord.wait_idle(5.0)
check("stop_on_failure=True：a 跑、b 非 done → 停，c 不跑",
      a1.ran and b1.ran and not c1.ran and order1 == ["a", "b"], str(order1))
fin1 = [e for e in ev1 if e.kind == "finish"]
check("只有 a / b 有 finish 事件", [e.task for e in fin1] == ["a", "b"])
pf1 = [e for e in ev1 if e.kind == "pipeline_finish"]
st1 = pf1[0].stats if pf1 else {}
check("pipeline_finish 统计：stop_on_failure / stopped_early / completed / total",
      bool(pf1) and st1.get("stop_on_failure") is True and st1.get("stopped_early") is True
      and st1.get("completed") == 2 and st1.get("total") == 3, str(st1))
check("被停下的流水线回到 idle", coord.state == "idle")
coord.stop()

# 默认 continue：失败也继续
s2 = SessionStore(path=os.path.join(TMP, "c2.jsonl"), keep=100)
ev2 = []
order2 = []
a2 = Work("a", TaskResult.done("a ok"), order2)
b2 = Work("b", TaskResult.defer(60, "b 条件不满足"), order2)
c2 = Work("c", TaskResult.done("c ok"), order2)
coord, created, win = make_coord(s2, {"a": a2, "b": b2, "c": c2}, events=ev2)
coord.run_pipeline([a2, b2, c2])
coord.wait_idle(5.0)
check("stop_on_failure 默认 False：b 失败后仍继续跑 c",
      order2 == ["a", "b", "c"] and a2.ran and b2.ran and c2.ran, str(order2))
pf2 = [e for e in ev2 if e.kind == "pipeline_finish"]
st2 = pf2[0].stats if pf2 else {}
check("默认统计：stop_on_failure=False / stopped_early=False / completed=3",
      st2.get("stop_on_failure") is False and st2.get("stopped_early") is False
      and st2.get("completed") == 3, str(st2))
coord.stop()

# 任务名列表（旧调用方式）+ 未知任务拒绝 + 非法 after_action 拒绝
s3 = SessionStore(path=os.path.join(TMP, "c3.jsonl"), keep=100)
order3 = []
x3 = Work("x", TaskResult.done("x"), order3)
y3 = Work("y", TaskResult.done("y"), order3)
coord, created, win = make_coord(s3, {"x": x3, "y": y3})
check("run_pipeline 仍接受任务名列表", coord.run_pipeline(["x", "y"]) is not None)
coord.wait_idle(5.0)
check("任务名列表照旧执行", order3 == ["x", "y"], str(order3))
bad_name = coord.run_pipeline(["nope"])
check("未知任务名被拒绝并给原因",
      bad_name is None and "无效任务" in coord.last_error, coord.last_error)
bad_action = coord.run_pipeline(["x"], after_action="bogus")
check("非法 after_action 被拒绝并给原因",
      bad_action is None and "after_action" in coord.last_error, coord.last_error)
check("被拒绝时不执行任务", order3 == ["x", "y"], str(order3))
coord.stop()

# ════════════════════════════════════════════════════════════════════════
print("\nD. coordinator.run_pipeline：after_action")
s4 = SessionStore(path=os.path.join(TMP, "c4.jsonl"), keep=100)
ev4 = []
t4a = Work("t4a", TaskResult.done("ok"))
t4b = Work("t4b", TaskResult.done("ok"))
t4c = Work("t4c", TaskResult.done("ok"))
idle_task = Work("idle_resident", TaskResult.done("ok"))
idle_task.next_run = time.time() + 3600     # 常驻模式在跑，但暂时没有到点的任务
coord, created, win = make_coord(s4, {"t4a": t4a, "t4b": t4b, "t4c": t4c},
                                 provider_tasks=[idle_task], events=ev4)

coord.run_pipeline([t4a], after_action="")
coord.wait_idle(5.0)
check('after_action=""：跑完不动运行环境（App 仍活着）',
      t4a.ran and coord.app is created[0] and created[0].stop_calls == 0
      and created[0].resources_started is True)
pf4a = [e for e in ev4 if e.kind == "pipeline_finish"]
check('after_action=""：统计里 after_action 为空、无 after_action 事件',
      bool(pf4a) and pf4a[0].stats.get("after_action") == ""
      and not any(e.kind == "after_action" for e in ev4))

coord.run_pipeline([t4b], after_action="wait")
coord.wait_idle(5.0)
check('after_action="wait"：等当前任务结束（idle）但不停运行环境',
      t4b.ran and coord.state == "idle" and coord.app is created[0]
      and created[0].resources_started is True and created[0].stop_calls == 0)
pf4b = [e for e in ev4 if e.kind == "pipeline_finish" and e.stats.get("after_action") == "wait"]
aa4 = [e for e in ev4 if e.kind == "after_action"]
check('after_action="wait"：有统计与 after_action 事件',
      bool(pf4b) and any("wait" in e.message for e in aa4), str([e.message for e in aa4]))

# after_action=stop：常驻开着（空闲）→ 跑完停常驻 + 释放运行环境
ok_res = coord.start_resident()
wait_until(lambda: coord.resident, 2.0)
check("（准备）常驻模式已开启且空闲", ok_res and coord.resident and coord.state == "idle")
coord.run_pipeline([t4c], after_action="stop")
ok_idle = coord.wait_idle(5.0)
snap = coord.snapshot()
aa_stop = [e for e in ev4 if e.kind == "after_action" and "stop" in e.message]
pf4c = [e for e in ev4 if e.kind == "pipeline_finish" and e.stats.get("after_action") == "stop"]
check('after_action="stop"：任务照跑完', ok_idle and t4c.ran)
check('after_action="stop"：停掉常驻 / 清空', snap["resident"] is False
      and coord.state == "idle" and not coord.resident)
check('after_action="stop"：运行环境（App）被释放',
      coord.app is None and created[0].stop_calls >= 1
      and created[0].resources_started is False,
      f"app={coord.app} stop_calls={created[0].stop_calls}")
check('after_action="stop"：有统计与 after_action 事件',
      bool(pf4c) and bool(aa_stop), str([e.message for e in aa_stop]))

coord.stop()

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
