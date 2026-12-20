# -*- coding: utf-8 -*-
"""测试：失败策略/聚合（A）、i18n（B）、beta 游戏任务（C）。

独立脚本：
    python tests/test_framework_batch3.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tempdir as _td  # noqa: E402

from bso_gi import config as config_mod  # noqa: E402
from bso_gi import i18n  # noqa: E402
from bso_gi import failure_policy as fp  # noqa: E402
from bso_gi.tasks.base import Task, TaskContext, TaskResult  # noqa: E402
from bso_gi.tasks.coordinator import TaskCoordinator  # noqa: E402
from bso_gi.tasks.registry import BUILTIN, all_tasks  # noqa: E402
from bso_gi.tasks.builtin.beta_tasks import BETA_TASKS  # noqa: E402
from bso_gi.flow import load_flow  # noqa: E402
from bso_gi.session import SessionStore  # noqa: E402
from bso_gi.recovery import RecoveryPolicy  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def raises(fn) -> bool:
    try:
        fn()
    except Exception:  # noqa: BLE001
        return True
    return False


TMP = tempfile.mkdtemp(prefix="bso_b3_")
print("失败策略 / 聚合")
print("-" * 58)

cfg_dir = os.path.join(TMP, "cfg")
os.makedirs(os.path.join(cfg_dir, "tasks"), exist_ok=True)
with open(os.path.join(cfg_dir, "app.yaml"), "w", encoding="utf-8") as f:
    f.write("failure_policy:\n  enabled: true\n  task_retries: 2\n  retry_delay: 0.0\n  on_failure: retry\n")
with open(os.path.join(cfg_dir, "tasks", "skipme.yaml"), "w", encoding="utf-8") as f:
    f.write("retry: 1\non_failure: skip\nretry_delay: 0.0\n")
with open(os.path.join(cfg_dir, "tasks", "one.yaml"), "w", encoding="utf-8") as f:
    f.write("max_retries: 1\n")

pol = fp.load_default_policy(cfg_dir)
check("load_default_policy 读 app.yaml failure_policy",
      pol.enabled and pol.retries == 2 and pol.retry_delay == 0.0 and pol.on_failure == "retry", str(pol))
p_skip = fp.policy_for_task("skipme", cfg_dir)
check("policy_for_task 用任务 yaml 覆盖 retry/on_failure",
      p_skip.retries == 1 and p_skip.on_failure == "skip", str(p_skip))
p_one = fp.policy_for_task("one", cfg_dir)
check("policy_for_task 支持 max_retries 别名", p_one.retries == 1 and p_one.on_failure == "retry", str(p_one))
p_default = fp.load_default_policy(os.path.join(TMP, "no_such_dir"))
check("缺配置返回默认策略", p_default.enabled and p_default.retries == 0 and p_default.on_failure == "", str(p_default))

check("decide_failure: 关闭策略时跟随 stop_on_failure",
      fp.decide_failure(fp.FailurePolicy(enabled=False), 1, stop_on_failure=True) == "stop"
      and fp.decide_failure(fp.FailurePolicy(enabled=False), 1, stop_on_failure=False) == "continue")
retry_pol = fp.FailurePolicy(enabled=True, retries=2, retry_delay=0, on_failure="retry")
check("decide_failure: retry 次数内 retry，超限 stop",
      fp.decide_failure(retry_pol, 1, stop_on_failure=False) == "retry"
      and fp.decide_failure(retry_pol, 2, stop_on_failure=False) == "retry"
      and fp.decide_failure(retry_pol, 3, stop_on_failure=False) == "stop")
check("decide_failure: skip / stop",
      fp.decide_failure(fp.FailurePolicy(on_failure="skip"), 1, stop_on_failure=True) == "skip"
      and fp.decide_failure(fp.FailurePolicy(on_failure="stop"), 1, stop_on_failure=False) == "stop")
check("decide_failure: on_failure 空时用 retries>0 或 stop_on_failure",
      fp.decide_failure(fp.FailurePolicy(retries=1), 1, stop_on_failure=True) == "retry"
      and fp.decide_failure(fp.FailurePolicy(retries=1), 2, stop_on_failure=False) == "continue"
      and fp.decide_failure(fp.FailurePolicy(retries=0), 1, stop_on_failure=True) == "stop")

done_res = TaskResult.done("ok")
bad_res = TaskResult.defer(30, "没认到按钮", reason="defer")
entries = fp.failure_entries([("a", done_res), ("b", bad_res)])
check("failure_entries 只列非 done", len(entries) == 1 and entries[0]["task"] == "b"
      and entries[0]["verb"] == "defer" and entries[0]["reason"] == "defer", str(entries))
fail_log = os.path.join(TMP, "failures.jsonl")
agg = fp.aggregate_failures([("a", done_res), ("b", bad_res)], path=fail_log)
check("aggregate_failures 返回汇总文本并写 JSONL",
      agg.startswith("失败汇总：b:defer") and os.path.isfile(fail_log)
      and len(fp.load_failure_history(fail_log)) == 1, agg)
check("无失败时 aggregate 返回空串且不写文件",
      fp.aggregate_failures([("a", done_res)], path=os.path.join(TMP, "none.jsonl")) == ""
      and not os.path.exists(os.path.join(TMP, "none.jsonl")))

print("协调器：失败自动重试 / 跳过 / 聚合")
print("-" * 58)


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


class FakeApp:
    def __init__(self, session, win_ref):
        self.session = session
        self.win_ref = win_ref
        self.config = None
        self.resources_started = False
        self.hotkeys = None

    def window_alive(self):
        return bool(self.win_ref[0]) and self.resources_started

    def start_resources(self, hotkey_handlers=None):
        if not self.win_ref[0]:
            raise RuntimeError("没有窗口")
        self.resources_started = True
        self.hotkeys = hotkey_handlers
        return self

    def stop_resources(self):
        self.resources_started = False

    def new_context(self, run_id=""):
        return TaskContext(capture=FakeCapture(), input_=FakeInput(), config=FakeConfig(),
                           logger=FakeLog(), template_dir=TMP, run_id=run_id)

    def snapshot(self, name="snap.png"):
        return os.path.join(TMP, name)


class Flaky(Task):
    default_enabled = True

    def __init__(self, name, outcomes, delay=0.0):
        super().__init__({})
        self.name = name
        self.label = name
        self.outcomes = list(outcomes)
        self.calls = 0
        self.delay = delay

    def run(self, ctx):
        self.calls += 1
        if self.delay:
            ctx.sleep(self.delay)
        out = self.outcomes[min(self.calls - 1, len(self.outcomes) - 1)]
        if out == "done":
            return TaskResult.done("ok")
        return TaskResult.defer(10, f"失败第 {self.calls} 次", reason="defer")


def make_coord(tasks, events, config_dir):
    session = SessionStore(path=os.path.join(TMP, "session.jsonl"), keep=100)
    win = [True]

    def app_factory():
        return FakeApp(session, win)

    coord = TaskCoordinator(
        app_factory=app_factory,
        task_factory=lambda n: tasks[n],
        tasks_provider=lambda cfg: list(tasks.values()),
        session=session,
        on_event=events.append,
        prepare=lambda ctx: None,
        resident_retry_delay=0.2,
        game_ready_detector=lambda frame: "main_hud",
        game_ready_timeout=10.0,
        game_ready_poll=0.05,
        game_ready_click_title=False,
        recovery_policy=RecoveryPolicy(enabled=False),
    )
    coord.config_dir = config_dir
    coord.log_dir = TMP
    return coord


# 1) 自动重试两次后成功
ev1 = []
t1 = Flaky("flaky", ["fail", "fail", "done"])
c1 = make_coord({"flaky": t1}, ev1, cfg_dir)
c1.run_pipeline(["flaky"], source="pipeline", stop_on_failure=True)
ok1 = c1.wait_idle(5.0)
c1.stop()
pf1 = [e for e in ev1 if e.kind == "pipeline_finish"]
check("失败自动重试：失败 2 次 → 第 3 次成功",
      ok1 and t1.calls == 3 and len(pf1) == 1
      and pf1[0].stats.get("completed") == 1
      and not pf1[0].stats.get("stopped_early"), f"calls={t1.calls} stats={pf1[0].stats if pf1 else None}")
check("重试事件 2 次且带 attempt/max_retries",
      len([e for e in ev1 if e.kind == "retry"]) == 2
      and any((e.stats or {}).get("attempt") == 1 and (e.stats or {}).get("max_retries") == 2 for e in ev1 if e.kind == "retry"))

# 2) 跳过策略：失败后继续执行下一个任务
ev2 = []
t2a = Flaky("skipme", ["fail"])
t2b = Flaky("after", ["done"])
c2 = make_coord({"skipme": t2a, "after": t2b}, ev2, cfg_dir)
c2.run_pipeline(["skipme", "after"], source="pipeline", stop_on_failure=True)
ok2 = c2.wait_idle(5.0)
c2.stop()
check("skip 策略：失败任务被跳过，后续任务继续跑",
      ok2 and t2a.calls == 1 and t2b.calls == 1 and any(e.kind == "skip" for e in ev2),
      f"a={t2a.calls} b={t2b.calls} kinds={[e.kind for e in ev2]}")

# 3) 重试耗尽：最终失败聚合进 pipeline_finish 和 failures.jsonl
ev3 = []
t3 = Flaky("bad", ["fail", "fail", "fail", "fail"])
c3 = make_coord({"bad": t3}, ev3, cfg_dir)
c3.run_pipeline(["bad"], source="pipeline", stop_on_failure=True)
ok3 = c3.wait_idle(5.0)
c3.stop()
pf3 = [e for e in ev3 if e.kind == "pipeline_finish"]
stats3 = pf3[0].stats if pf3 else {}
check("重试耗尽后停止：共尝试 3 次（首次+2 次重试）",
      ok3 and t3.calls == 3, f"calls={t3.calls}")
check("pipeline_finish 带 failures 汇总，summary 含失败汇总",
      bool(stats3.get("failures")) and len(stats3.get("failures")) == 1
      and "失败汇总" in str(pf3[0].message), f"stats={stats3} msg={pf3[0].message if pf3 else ''}")
hist = fp.load_failure_history(os.path.join(TMP, "failures.jsonl"))
check("失败记录写入 logs/failures.jsonl（含任务名/原因）",
      any(h.get("task") == "bad" and h.get("verb") == "defer" for h in hist), str(hist))

print("多语言 i18n")
print("-" * 58)
check("默认语言 zh；英文翻译存在", i18n.load_language(os.path.join(TMP, "empty")) == "zh"
      and i18n.t("nav.home", "启动", lang="en") == "Start"
      and i18n.t("nav.settings", "设置", lang="zh") == "设置")
check("normalize_language 支持 中文/English/zh/en",
      i18n.normalize_language("中文") == "zh" and i18n.normalize_language("English") == "en"
      and i18n.normalize_language("en") == "en" and i18n.normalize_language("xx") == "zh")
lang_dir = os.path.join(TMP, "lang")
os.makedirs(lang_dir, exist_ok=True)
check("save_language 写 ui.yaml，load_language 读回",
      i18n.save_language("en", lang_dir) == "en" and i18n.load_language(lang_dir) == "en")
check("save_language 拒绝非法语言", raises(lambda: i18n.save_language("fr", lang_dir)))
check("仓库 configs/ui.yaml 存在且 language=zh",
      i18n.load_language(os.path.join(ROOT, "configs")) == "zh")
from tools.gui_tk import AppFrame  # noqa: E402
logs = []
fake_app = type("FakeAppFrame", (), {})()
fake_app.config_dir = lang_dir
fake_app._log = logs.append
fake_app.var_ui_lang = type("V", (), {"get": lambda self: "中文"})()
ok_lang = AppFrame._save_ui_language(fake_app)
check("GUI _save_ui_language 保存语言并写日志",
      ok_lang and i18n.load_language(lang_dir) == "zh" and any("界面语言已切换" in s for s in logs), str(logs))

print("beta 游戏任务与流程")
print("-" * 58)
reg = all_tasks()
check("registry 注册 14 个 beta 任务", len(BETA_TASKS) == 14 and all(c.name in reg for c in BETA_TASKS))
check("daily_commission（日常委托 清体力）仍在 registry", "daily_commission" in BUILTIN and "daily_commission" in reg)
check("beta 任务默认停用、在 GUI 可见、label 中文带 beta",
      all(not c.default_enabled and not c.hide_in_task_list and "beta" in c.label for c in BETA_TASKS))
ok_cfg, ok_flow = True, True
for c in BETA_TASKS:
    tp = os.path.join(ROOT, "configs", "tasks", f"{c.name}.yaml")
    fpath = os.path.join(ROOT, "configs", "flows", f"{c.name}.yaml")
    if not os.path.isfile(tp) or not os.path.isfile(fpath):
        ok_cfg = ok_flow = False
        print("  missing", c.name, os.path.isfile(tp), os.path.isfile(fpath))
        continue
    data = config_mod.read_yaml(tp, default={}) or {}
    if data.get("enabled") is not False or not data.get("beta"):
        ok_cfg = False
        print("  bad cfg", c.name, data)
    try:
        fl = load_flow(fpath)
        if not fl.steps or fl.steps[0].id != "open_menu":
            ok_flow = False
            print("  bad flow steps", c.name)
    except Exception as e:  # noqa: BLE001
        ok_flow = False
        print("  load_flow fail", c.name, e)
check("每个 beta 任务有 configs/tasks/<name>.yaml（enabled:false + beta:true）", ok_cfg)
check("每个 beta 任务有可加载的 configs/flows/<name>.yaml（open_menu 起头）", ok_flow)

home_dining_flow = load_flow(os.path.join(ROOT, "configs", "flows", "home_dining.yaml"))
food_step = next(s for s in home_dining_flow.steps if s.id == "add_food")
check("家园餐桌流程的添加食物步骤排除金色",
      "金色" in (food_step.recognize.get("exclude") or []), str(food_step.recognize))
check("每日委托配置存在并默认停用",
      os.path.isfile(os.path.join(ROOT, "configs", "tasks", "daily_commission.yaml"))
      and (config_mod.read_yaml(os.path.join(ROOT, "configs", "tasks", "daily_commission.yaml"), default={}) or {}).get("enabled") is False)
app_cfg_path = os.path.join(ROOT, "configs", "app.yaml")
app_data = config_mod.read_yaml(app_cfg_path, default={}) or {}
check("configs/app.yaml 含 failure_policy 段",
      isinstance(app_data.get("failure_policy"), dict)
      and app_data["failure_policy"].get("task_retries") == 0)
check("AppConfig.load(configs/app.yaml).validate() 通过",
      config_mod.AppConfig.load(app_cfg_path).validate() == [])

shutil.rmtree(TMP, ignore_errors=True)
print("-" * 58)
print("全部通过" if fails == 0 else f"失败 {fails} 项")
sys.exit(0 if fails == 0 else 1)
