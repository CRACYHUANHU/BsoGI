# -*- coding: utf-8 -*-
"""通用自动化框架第一批单测：触发器护栏 / 定时任务 / 热键 / webhook / 恢复 / 统计导出。

全部用 fake 时钟、fake 网络、fake 窗口，不起真实线程做等待（只做一次 1s 级 runner start/stop）。
运行： python tests/test_automation_framework.py
"""
from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

fails = 0
passed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global fails, passed
    if cond:
        passed += 1
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def _raises(fn) -> bool:
    try:
        fn()
    except Exception:  # noqa: BLE001
        return True
    return False


TMP = tempfile.mkdtemp(prefix="bsogi_afw_")
print(f"临时目录: {TMP}")

try:
    # ════════════════════════════════════════════════════════════════════
    # 1) 实时触发引擎护栏（冷却 / 连续失败退避 / 协调器忙跳过或排队 / 状态）
    # ════════════════════════════════════════════════════════════════════
    from bso_gi.tasks.triggers import TriggerEngine
    print("\n[1] 实时触发引擎护栏")

    class _StopLoop(Exception):
        pass

    class _FakeClock:
        def __init__(self, limit: float):
            self.t = 0.0
            self.limit = limit
            self.step = 1.0
            self.armed = True

        def __call__(self) -> float:
            self.t += self.step
            if self.armed and self.t > self.limit:
                raise _StopLoop()
            return self.t

    class _FakeCap:
        def grab(self):
            return "frame"

        def close(self):
            pass

    class _FakeInput:
        def __init__(self):
            self.clicks = []

        def click(self, x, y, btn="left"):
            self.clicks.append((x, y, btn))

    # 1a) 冷却：cooldown=5s，interval=1s → 8 个 tick 内只应触发 2 次（t=1、t=6）
    cd_clock = _FakeClock(8.0)
    cd_notes = []
    cd_trig = SimpleNamespace(
        name="冷却测试", source="", interval=1.0, cooldown=5.0, enabled=True,
        condition={"type": "always"}, action={"type": "notify", "message": "hi"},
        task="", queue=False,
    )
    cd_events = []
    eng_cd = TriggerEngine(
        config_dir=TMP, triggers_loader=lambda c: [cd_trig],
        app_cfg_loader=lambda c: {"capture": {"trigger_interval_ms": 10}},
        clock=cd_clock, on_event=cd_events.append, min_tick=0.001,
        notifier=lambda msg, trig: cd_notes.append(msg),
    )
    try:
        eng_cd._loop(threading.Event())
    except _StopLoop:
        pass
    cd_clock.armed = False
    stats_cd = eng_cd.trigger_stats("冷却测试")
    check("冷却 5s：8 个 tick 内只命中 2 次（t=1 与 t=6，中间被冷却挡住）",
          len(cd_notes) == 2 and stats_cd.get("hits") == 2,
          f"notes={len(cd_notes)} stats={stats_cd}")
    check("触发事件里带 fire 且次数=2",
          sum(1 for e in cd_events if e.get("kind") == "fire") == 2, str(cd_events[:3]))

    # 1b) 连续失败退避：点击找不到目标 → miss 退避 interval×2^n；成功后复位并计命中
    state = {"hwnd": 1, "ocr": []}
    fake_input = _FakeInput()
    bo_clock = _FakeClock(4.0)
    bo_events = []
    bo_trig = SimpleNamespace(
        name="退避测试", source="", interval=1.0, cooldown=0.0, enabled=True,
        condition={"type": "always"}, action={"type": "click", "text": "确定"},
        task="", queue=False,
    )
    eng_bo = TriggerEngine(
        config_dir=TMP, triggers_loader=lambda c: [bo_trig],
        app_cfg_loader=lambda c: {"capture": {"trigger_interval_ms": 10}, "input": {}},
        hwnd_resolver=lambda: state["hwnd"],
        capture_factory=lambda hwnd, backend: _FakeCap(),
        ocr_reader=lambda fr, region, min_conf: list(state["ocr"]),
        input_factory=lambda hwnd: fake_input,
        clock=bo_clock, on_event=bo_events.append, min_tick=0.001,
    )
    try:
        eng_bo._loop(threading.Event())
    except _StopLoop:
        pass
    bo_clock.armed = False
    key_bo = list(eng_bo._fail_counts.keys())[0]
    check("连续 miss：t=1、3 两次失败，连续失败计数=2，退避到 t=7",
          eng_bo._fail_counts.get(key_bo) == 2 and abs(eng_bo._next_attempt.get(key_bo, 0) - 7.0) < 1e-6,
          f"fails={eng_bo._fail_counts} next={eng_bo._next_attempt}")
    check("退避期间 t=2、4 被跳过（不重复尝试）", len([e for e in bo_events if e.get("kind") == "miss"]) == 2,
          str([e.get("kind") for e in bo_events]))
    bo_clock.limit = 7.0
    bo_clock.armed = True
    state["ocr"] = [SimpleNamespace(text="确定", box=(10, 10, 20, 20))]
    try:
        eng_bo._loop(threading.Event())
    except _StopLoop:
        pass
    bo_clock.armed = False
    stats_bo = eng_bo.snapshot().get("trigger_stats", {}).get("退避测试", {})
    check("退避到点后成功：连续失败复位为 0，命中=1，点击一次",
          eng_bo._fail_counts.get(key_bo) == 0 and stats_bo.get("hits") == 1 and len(fake_input.clicks) == 1,
          f"fails={eng_bo._fail_counts} stats={stats_bo} clicks={fake_input.clicks}")

    # 1c) 协调器忙：queue=false 跳过并记 busy 事件；queue=true 排队，空闲后执行
    class _FakeCoord:
        def __init__(self):
            self.state = "running"
            self.current_task = "home_base"
            self.calls = []

        def snapshot(self):
            return {"state": self.state, "current_task": self.current_task, "progress": {}}

        def run(self, task, source="manual"):
            self.calls.append((task, source))
            return "rid-1"

    coord = _FakeCoord()
    events_busy = []
    busy_trig = SimpleNamespace(name="忙跳过", source="", interval=1.0, cooldown=0.0, enabled=True,
                                condition={"type": "always"}, action={"type": "run_task", "task": "claim_rewards"},
                                task="claim_rewards", queue=False)
    eng_skip = TriggerEngine(coordinator=coord, config_dir=TMP, triggers_loader=lambda c: [busy_trig],
                             clock=lambda: 10.0, on_event=events_busy.append)
    ok_skip = eng_skip._fire_run_task(busy_trig, "claim_rewards", 10.0)
    check("忙时 queue=false：不并发、不调用 coordinator.run，返回 False",
          ok_skip is False and coord.calls == [], f"calls={coord.calls}")
    check("忙时跳过发 busy(queued=False) 事件",
          any(e.get("kind") == "busy" and e.get("queued") is False for e in events_busy), str(events_busy))

    coord.calls.clear()
    events_busy.clear()
    q_trig = SimpleNamespace(name="忙排队", source="", interval=1.0, cooldown=0.0, enabled=True,
                             condition={"type": "always"}, action={"type": "run_task", "task": "claim_rewards"},
                             task="claim_rewards", queue=True)
    eng_q = TriggerEngine(coordinator=coord, config_dir=TMP, triggers_loader=lambda c: [q_trig],
                          clock=lambda: 10.0, on_event=events_busy.append)
    ok_q = eng_q._fire_run_task(q_trig, "claim_rewards", 10.0)
    snap_q = eng_q.snapshot()
    check("忙时 queue=true：不并发，任务进排队，状态行标已排队",
          ok_q is False and coord.calls == [] and snap_q.get("queued") == 1
          and snap_q.get("queued_tasks") == ["claim_rewards"]
          and snap_q.get("trigger_stats", {}).get("忙排队", {}).get("queued") is True,
          f"snap={snap_q}")
    coord.state = "idle"
    eng_q._drain_queue(11.0)
    snap_q2 = eng_q.snapshot()
    check("协调器空闲后排队任务被执行并计命中",
          coord.calls == [("claim_rewards", "trigger")] and snap_q2.get("queued") == 0
          and snap_q2.get("trigger_stats", {}).get("忙排队", {}).get("hits") == 1,
          f"calls={coord.calls} snap={snap_q2}")

    # 1d) 状态快照：冷却剩余 / 上次触发时间 / 命中次数
    stats_clock = SimpleNamespace(now=100.0)
    eng_st = TriggerEngine(config_dir=TMP, clock=lambda: stats_clock.now)
    st_trig = SimpleNamespace(name="状态行", source="", interval=2.0, cooldown=10.0)
    eng_st._mark_fired(st_trig, 100.0, {"name": "状态行", "action": "notify", "message": "x"})
    stats_clock.now = 103.0
    st = eng_st.trigger_stats("状态行")
    check("状态快照：冷却剩余 7.0s、上次触发时间>0、命中 1 次",
          abs(float(st.get("cooldown_remaining", 0)) - 7.0) < 1e-6
          and float(st.get("last_fire_at", 0)) > 0 and st.get("hits") == 1, str(st))
    stats_clock.now = 111.0
    st2 = eng_st.trigger_stats("状态行")
    check("冷却结束后 cooldown_remaining=0", float(st2.get("cooldown_remaining", -1)) == 0.0, str(st2))

    # ════════════════════════════════════════════════════════════════════
    # 2) 定时任务（schedules.yaml + ScheduleRunner）
    # ════════════════════════════════════════════════════════════════════
    from bso_gi import schedules as sched
    print("\n[2] 定时任务")

    cfg_dir = os.path.join(TMP, "sched_cfg")
    os.makedirs(cfg_dir, exist_ok=True)
    # 2a) 解析 / 校验
    check("HH:MM 解析：08:05 → 08:05；非法 25:00 拒绝",
          sched.parse_hhmm("8:05") == "08:05" and _raises(lambda: sched.parse_hhmm("25:00")))
    check("days 解析：[1,3,5] 与中文 周一/周日",
          sched.parse_days([1, 3, 5]) == (1, 3, 5) and sched.parse_days("周一,周日") == (1, 7))
    check("action 校验：run_pipeline / run_task:claim_rewards 通过，乱写拒绝",
          sched.validate_action("run_pipeline") == "run_pipeline"
          and sched.validate_action("run_task:claim_rewards") == "run_task:claim_rewards"
          and _raises(lambda: sched.validate_action("reboot")))
    check("默认 schedules.yaml 生成（schedules: [] 注释示例）",
          os.path.exists(sched.ensure_schedules_file(cfg_dir)) and sched.load_schedules(cfg_dir) == [])

    # 2b) 增删改查
    sched.save_schedules([
        {"name": "每天凌晨一条龙", "enabled": True, "time": "04:05", "action": "run_pipeline"},
        {"name": "工作日邮件", "enabled": True, "time": "08:00", "days": [1, 2, 3, 4, 5], "action": "run_task:claim_rewards"},
    ], cfg_dir)
    ent = sched.load_schedules(cfg_dir)
    check("保存/读取 2 条计划任务（字段完整）",
          len(ent) == 2 and ent[0].time == "04:05" and ent[0].days == (1, 2, 3, 4, 5, 6, 7)
          and ent[1].days == (1, 2, 3, 4, 5) and ent[1].action == "run_task:claim_rewards", str(ent))
    sched.schedule_set_enabled("工作日邮件", False, cfg_dir)
    check("开关：schedule_set_enabled 关掉后 enabled=False",
          sched.load_schedules(cfg_dir)[1].enabled is False)
    sched.schedule_upsert_item({"name": "工作日邮件", "enabled": True, "time": "09:30", "days": [1, 2, 3, 4, 5],
                                "action": "run_task:claim_rewards"}, cfg_dir)
    ent2 = sched.load_schedules(cfg_dir)
    check("编辑同名条目：时间改为 09:30，不产生重复条目",
          len(ent2) == 2 and ent2[1].time == "09:30" and ent2[1].enabled is True, str(ent2))
    check("删除条目：schedule_delete_item 返回 True 且只剩 1 条",
          sched.schedule_delete_item("工作日邮件", cfg_dir) is True and len(sched.load_schedules(cfg_dir)) == 1)

    # 2c) 到点触发 / 同日去重 / 次日再触发 / days 过滤 / 失败事件
    rcfg = os.path.join(TMP, "runner_cfg")
    os.makedirs(rcfg, exist_ok=True)
    sched.save_schedules([
        {"name": "A每天", "enabled": True, "time": "08:00", "action": "run_pipeline"},
        {"name": "B周一", "enabled": True, "time": "08:00", "days": [1], "action": "run_task:claim_rewards"},
        {"name": "C关闭", "enabled": False, "time": "08:00", "action": "run_pipeline"},
        {"name": "D失败", "enabled": True, "time": "08:01", "action": "run_pipeline"},
    ], rcfg)
    fired_calls = []
    runner_events = []

    def _exec(entry):
        fired_calls.append(entry.name)
        if entry.name == "D失败":
            return False
        return True

    runner = sched.ScheduleRunner(rcfg, executor=_exec, poll=1.0, on_event=runner_events.append)
    monday = datetime(2026, 12, 21, 8, 0, 5)   # 周一 08:00
    fired = runner.check(monday)
    check("周一 08:00：A每天、B周一 同时到点触发（C关闭不触发）",
          sorted(e.name for e in fired) == ["A每天", "B周一"] and fired_calls == ["A每天", "B周一"],
          f"fired={[e.name for e in fired]} calls={fired_calls}")
    fired2 = runner.check(datetime(2026, 12, 21, 8, 0, 40))
    check("同一分钟再检查：同日防重复，不再触发", fired2 == [] and len(fired_calls) == 2)
    fired3 = runner.check(datetime(2026, 12, 21, 8, 1, 1))   # 08:01 → D 返回 False
    check("执行器返回 False：记 skipped 事件、不崩", [e.name for e in fired3] == ["D失败"]
          and any(ev.get("kind") == "skipped" and ev.get("name") == "D失败" and ev.get("ok") is False
                  for ev in runner_events), str(runner_events))
    tuesday = datetime(2026, 12, 22, 8, 0, 1)   # 周二
    fired4 = runner.check(tuesday)
    check("次日 08:00：A 再次触发，B（仅周一）不触发",
          [e.name for e in fired4] == ["A每天"], str([e.name for e in fired4]))
    check("快照：fired_today 记录 A/B/D，events 保留事件",
          set(runner.snapshot().get("fired_today", {})) == {"A每天", "B周一", "D失败"}
          and len(runner.snapshot().get("events", [])) >= 4, str(runner.snapshot()))

    # 2d) start/stop 后台线程（poll 最小 1s）
    rr = sched.ScheduleRunner(rcfg, executor=lambda e: True, poll=1.0, clock=lambda: datetime(2020, 1, 1, 0, 0, 0))
    rr.start()
    alive1 = rr.is_running
    time.sleep(0.05)
    rr.stop(timeout=3.0)
    check("ScheduleRunner 后台线程可启动/停止", alive1 is True and rr.is_running is False)

    # 2e) default_executor → coordinator（run_task / run_pipeline 过滤）
    class _CoordRec:
        def __init__(self):
            self.calls = []
            self.busy = False

        def run(self, task, source="manual"):
            if self.busy:
                return None
            self.calls.append(("run", task, source))
            return "rid1"

        def run_pipeline(self, names, source="manual"):
            if self.busy:
                return None
            self.calls.append(("pipeline", list(names), source))
            return "rid2"

    ocfg = os.path.join(TMP, "one_cfg")
    os.makedirs(ocfg, exist_ok=True)
    with open(os.path.join(ocfg, "onedragon.yaml"), "w", encoding="utf-8") as f:
        f.write("current: default\nconfigs:\n  default:\n    order: [open_game, claim_rewards, home_base]\n"
                "    enabled: {open_game: true, claim_rewards: true, home_base: false}\n")
    crec = _CoordRec()
    e1 = sched.schedule_from_dict({"name": "t", "time": "08:00", "action": "run_task:claim_rewards"})
    ok1 = sched.default_executor(e1, coordinator=crec, config_dir=ocfg, task_registry={})
    e2 = sched.schedule_from_dict({"name": "p", "time": "08:00", "action": "run_pipeline"})
    ok2 = sched.default_executor(e2, coordinator=crec, config_dir=ocfg,
                                 task_registry={"open_game": 1, "claim_rewards": 1, "home_base": 1})
    check("default_executor：run_task 走 coordinator.run(source=schedule)",
          ok1 is True and ("run", "claim_rewards", "schedule") in crec.calls, str(crec.calls))
    check("default_executor：run_pipeline 按 onedragon enabled 过滤（home_base 关闭）",
          ok2 is True and ("pipeline", ["open_game", "claim_rewards"], "schedule") in crec.calls, str(crec.calls))
    crec.busy = True
    ok3 = sched.default_executor(e1, coordinator=crec, config_dir=ocfg, task_registry={})
    check("default_executor：协调器忙（返回 None）→ False 不抛", ok3 is False)

    # ════════════════════════════════════════════════════════════════════
    # 3) 全局热键（F9 默认 + 注册冲突不崩）
    # ════════════════════════════════════════════════════════════════════
    from bso_gi import hotkey as hk
    from bso_gi import config as bcfg
    print("\n[3] 全局热键")

    mods, vk = hk.parse_hotkey("f9")
    check("parse_hotkey('f9') → vk=0x78 (F9)，无修饰键", mods == 0 and vk == 0x78, f"mods={mods} vk={vk}")
    app_cfg = bcfg.AppConfig.load(os.path.join(ROOT, "configs", "app.yaml"))
    check("configs/app.yaml hotkey.toggle_pipeline 默认 f9",
          getattr(app_cfg.hotkey, "toggle_pipeline", "") == "f9", getattr(app_cfg.hotkey, "toggle_pipeline", ""))

    class _FakeHotkeyApi:
        def __init__(self, ok: bool):
            self.ok = ok
            self.unregistered = []
            self.posted = []

        def RegisterHotKey(self, hwnd, hid, mods, vk):
            return self.ok

        def UnregisterHotKey(self, hwnd, hid):
            self.unregistered.append(hid)
            return True

        def PostThreadMessageW(self, tid, msg, wparam, lparam):
            self.posted.append((tid, msg, wparam, lparam))
            return True

    errs = []
    mgr_bad = hk.HotkeyManager(on_error=errs.append, api=_FakeHotkeyApi(False))
    ok_reg = mgr_bad.register("f9", lambda: None)
    mgr_bad._register_pending()
    check("热键被占用（RegisterHotKey 失败）：不崩，记冲突 + on_error 文案",
          ok_reg is True and mgr_bad.snapshot()["conflicts"] == ["f9"] and mgr_bad.snapshot()["registered"] == []
          and any("f9" in e and "占用" in e for e in errs), f"errs={errs} snap={mgr_bad.snapshot()}")
    api_ok = _FakeHotkeyApi(True)
    mgr_ok = hk.HotkeyManager(on_error=errs.append, api=api_ok)
    mgr_ok.register("f9", lambda: None)
    mgr_ok._register_pending()
    check("热键注册成功：registered=[f9]，无冲突",
          mgr_ok.snapshot()["registered"] == ["f9"] and mgr_ok.snapshot()["conflicts"] == [], str(mgr_ok.snapshot()))
    mgr_ok.unregister_all()
    check("注销后 registered 为空且调用了 UnregisterHotKey",
          mgr_ok.snapshot()["registered"] == [] and len(api_ok.unregistered) == 1)

    # GUI 热键 toggle 逻辑（不创建窗口，直接调方法）
    from tools.gui_tk import AppFrame, HOTKEY_FIELDS, HOTKEY_DEFAULTS
    check("GUI HOTKEY_FIELDS 含 toggle_pipeline（开始/停止一条龙），默认 f9",
          any(k == "toggle_pipeline" and "一条龙" in lbl for k, lbl in HOTKEY_FIELDS)
          and HOTKEY_DEFAULTS.get("toggle_pipeline") == "f9", str(HOTKEY_DEFAULTS))

    stopped = threading.Event()
    logs = []

    class _RunCoord:
        def snapshot(self):
            return {"state": "running", "current_task": "home_base", "progress": {}}

        def stop(self, timeout=3.0):
            stopped.set()
            return True

    dummy = SimpleNamespace(coordinator=_RunCoord(), _log=logs.append, _run_pipeline=lambda: True)
    r = AppFrame._toggle_pipeline_hotkey(dummy)
    check("F9 toggle：运行中 → 调 coordinator.stop 停止并写日志",
          r is True and stopped.wait(1.0) and any("热键 F9：停止当前运行" in x for x in logs), str(logs))

    idle_logs = []
    started = []
    class _IdleCoord:
        def snapshot(self):
            return {"state": "idle", "current_task": "", "progress": {}}
    dummy2 = SimpleNamespace(coordinator=_IdleCoord(), _log=idle_logs.append,
                             _run_pipeline=lambda: (started.append(1), True)[1])
    r2 = AppFrame._toggle_pipeline_hotkey(dummy2)
    check("F9 toggle：空闲 → 调 _run_pipeline 开始一条龙",
          r2 is True and started == [1] and any("热键 F9：开始一条龙" in x for x in idle_logs), str(idle_logs))

    line = AppFrame._trigger_stats_line("X", {"trigger_stats": {"X": {
        "cooldown_remaining": 2.4, "last_fire_at": 1700000000.0, "hits": 3, "queued": True}}})
    check("触发表状态行：冷却剩余/上次触发/命中次数/已排队",
          "冷却剩余 2.4s" in line and "上次触发" in line and "命中 3 次" in line and "已排队" in line, line)
    line0 = AppFrame._trigger_stats_line("Y", {"trigger_stats": {"Y": {"hits": 0}}})
    check("触发表状态行：没触发过 → 冷却 0s / 上次触发 — / 命中 0 次",
          "冷却 0s" in line0 and "上次触发 —" in line0 and "命中 0 次" in line0, line0)

    # ════════════════════════════════════════════════════════════════════
    # 4) webhook 通知（企业微信/钉钉/飞书/generic；失败只记日志不抛）
    # ════════════════════════════════════════════════════════════════════
    from bso_gi import notify as nt
    print("\n[4] webhook 通知")

    p_wecom = nt.build_webhook_payload("wecom", "标题", "正文")
    check("wecom → msgtype=markdown + markdown.content 含 ### 标题",
          p_wecom.get("msgtype") == "markdown" and "### 标题" in p_wecom.get("markdown", {}).get("content", ""), str(p_wecom))
    p_ding = nt.build_webhook_payload("dingtalk", "标题", "正文")
    check("dingtalk → msgtype=markdown + markdown.title/text",
          p_ding.get("msgtype") == "markdown" and p_ding.get("markdown", {}).get("title") == "标题"
          and "正文" in p_ding.get("markdown", {}).get("text", ""), str(p_ding))
    p_fs = nt.build_webhook_payload("feishu", "标题", "正文")
    check("feishu → msg_type=text + content.text",
          p_fs.get("msg_type") == "text" and p_fs.get("content", {}).get("text") == "标题\n正文", str(p_fs))
    p_gen = nt.build_webhook_payload("generic", "标题", "正文")
    check("generic → {text: '标题\\n正文'}", p_gen == {"text": "标题\n正文"}, str(p_gen))

    posted = []

    def _poster_ok(url, payload, timeout):
        posted.append((url, payload, timeout))
        return 200, "ok"

    wh = nt.send_webhook("https://example.invalid/hook", "dingtalk", "标题", "正文", timeout=2.0, poster=_poster_ok)
    check("send_webhook 成功：返回 sent=True/status=200，POST 带对应 payload",
          wh.get("sent") is True and wh.get("status") == 200 and len(posted) == 1
          and posted[0][1].get("msgtype") == "markdown", str(wh))
    wh_empty = nt.send_webhook("", "generic", "t", "m")
    check("url 为空：不发送，返回 sent=False", wh_empty.get("sent") is False and wh_empty.get("error") == "url empty", str(wh_empty))
    wh_bad = nt.send_webhook("ftp://x", "generic", "t", "m")
    check("url 非 http(s)：不发送", wh_bad.get("sent") is False and wh_bad.get("error") == "invalid url", str(wh_bad))

    def _poster_boom(url, payload, timeout):
        raise TimeoutError("timed out")

    wh_fail = nt.send_webhook("https://example.invalid/hook", "generic", "t", "m", poster=_poster_boom)
    check("POST 抛异常：被吞掉，返回 sent=False + error，不抛出",
          wh_fail.get("sent") is False and "TimeoutError" in str(wh_fail.get("error", "")), str(wh_fail))

    ncfg = os.path.join(TMP, "notify_cfg")
    os.makedirs(ncfg, exist_ok=True)
    with open(os.path.join(ncfg, "app.yaml"), "w", encoding="utf-8") as f:
        f.write("notify:\n  enabled: true\n  type: feishu\n  url: https://example.invalid/hook\n"
                "  timeout: 1.5\n  events: [task_done, pipeline_done]\n")
    wh_calls = []
    n = nt.Notifier(config_dir=ncfg, log_path=os.path.join(ncfg, "notify.log"),
                    tray=lambda t, m, lv: True, logger=SimpleNamespace(info=lambda *a, **k: None,
                                                                       warning=lambda *a, **k: None,
                                                                       debug=lambda *a, **k: None),
                    webhook_poster=lambda url, payload, timeout: (wh_calls.append((url, payload, timeout)) or (200, "ok")))
    res = n.notify("任务完成", "一条龙跑完了", event="task_done", task="claim_rewards", run_id="r1")
    check("Notifier 开启 + 事件命中：写日志、显示、发 webhook（feishu 请求体）",
          res.get("sent") is True and res.get("written") is True and "webhook" in (res.get("displayed") or [])
          and len(wh_calls) == 1 and wh_calls[0][1].get("msg_type") == "text"
          and wh_calls[0][0] == "https://example.invalid/hook" and abs(wh_calls[0][2] - 1.5) < 1e-6,
          f"res={res} calls={wh_calls}")
    res2 = n.notify("任务失败", "x", event="task_fail")
    check("事件不在 notify.events：event_filtered，不写不发",
          res2.get("skipped") == "event_filtered" and len(wh_calls) == 1, str(res2))

    n_bad = nt.Notifier(config_dir=ncfg, log_path=os.path.join(ncfg, "notify2.log"),
                        tray=lambda t, m, lv: False,
                        logger=SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None,
                                               debug=lambda *a, **k: None),
                        webhook_poster=_poster_boom)
    res3 = n_bad.notify("完成", "x", event="task_done")
    check("Notifier 里 webhook 超时：整体仍不外抛，webhook.sent=False 带错误",
          res3.get("sent") is True and res3.get("webhook", {}).get("sent") is False
          and "TimeoutError" in str(res3.get("webhook", {}).get("error", "")), str(res3))

    # 别名：协调器 finish(done) → task_done 能命中 events=[task_done]
    ev_finish = SimpleNamespace(kind="finish", task="claim_rewards", run_id="r9", source="manual",
                                message="ok", result=SimpleNamespace(verb=SimpleNamespace(value="done"), reason=""))
    aliases = nt.notice_alias_keys(ev_finish)
    check("事件别名：finish(done) → task_done", "task_done" in aliases, str(aliases))

    # ════════════════════════════════════════════════════════════════════
    # 5) 掉线 / 卡死恢复（RecoveryWatcher + Coordinator 接入）
    # ════════════════════════════════════════════════════════════════════
    from bso_gi import recovery as rec
    from bso_gi.tasks.coordinator import TaskCoordinator
    from bso_gi.tasks.base import Verb
    print("\n[5] 掉线 / 卡死恢复")

    try:
        import numpy as np
        arr_a = np.zeros((48, 64, 3), dtype=np.uint8)
        arr_b = np.full((48, 64, 3), 200, dtype=np.uint8)
        sig_a = rec.frame_signature(arr_a)
        sig_b = rec.frame_signature(arr_b)
        check("frame_signature/frames_changed：同图不变、换图判变",
              sig_a is not None and rec.frames_changed(sig_a, sig_a) is False
              and rec.frames_changed(sig_a, sig_b) is True)
    except Exception as e:  # noqa: BLE001
        check("numpy 画面签名可用", False, repr(e))

    pol = rec.RecoveryPolicy.from_dict({"enabled": True, "max_restarts": 2, "relaunch_cooldown": 5.0,
                                        "stall_seconds": 20.0, "nudge_max": 2, "nudge_cooldown": 10.0})
    check("RecoveryPolicy.from_dict 容错解析", pol.max_restarts == 2 and pol.stall_seconds == 20.0)
    lt = os.path.join(TMP, "rec_app.yaml")
    with open(lt, "w", encoding="utf-8") as f:
        f.write("recovery:\n  enabled: true\n  max_restarts: 3\n  stall_seconds: 12\n")
    rc = os.path.join(TMP, "rec_cfg")
    os.makedirs(rc, exist_ok=True)
    shutil.copyfile(lt, os.path.join(rc, "app.yaml"))
    pol2 = rec.load_recovery_policy(rc)
    check("load_recovery_policy 读 app.yaml recovery 段", pol2.max_restarts == 3 and pol2.stall_seconds == 12.0)

    # 5a) 窗口消失 → relaunch（最多 N 次，带冷却）→ 恢复
    t = {"now": 0.0}
    alive = {"v": False}
    relaunches = []
    rev = []

    class _Log:
        def __init__(self):
            self.lines = []

        def warning(self, msg, *a):
            self.lines.append(("W", msg % a if a else msg))

        def info(self, msg, *a):
            self.lines.append(("I", msg % a if a else msg))

    rlog = _Log()
    w = rec.RecoveryWatcher(window_alive=lambda: alive["v"],
                            relaunch=lambda: (relaunches.append(t["now"]), True)[1],
                            policy=pol, logger=rlog, clock=lambda: t["now"], on_event=rev.append)
    r1 = w.tick()
    check("窗口消失第 1 次 → 记日志并走 relaunch(第1/2次)",
          r1 == "relaunch" and relaunches == [0.0] and w.restarts == 1
          and any("游戏窗口消失" in m for _, m in rlog.lines), f"{r1} {relaunches} {rlog.lines}")
    t["now"] = 2.0
    r2 = w.tick()
    check("冷却 5s 内再 tick：等待不重复 relaunch", r2 == "window_lost_wait" and len(relaunches) == 1, r2)
    t["now"] = 6.0
    r3 = w.tick()
    check("冷却后仍消失 → 第 2 次 relaunch", r3 == "relaunch" and len(relaunches) == 2 and w.restarts == 2)
    t["now"] = 12.0
    r4 = w.tick()
    check("超过 max_restarts=2 → 不再拉起，发 relaunch_exhausted",
          r4 == "window_lost" and len(relaunches) == 2
          and any(e.get("action") == "relaunch_exhausted" for e in rev), f"{r4} {rev}")
    t["now"] = 13.0
    w.tick()
    check("超限只提示一次（不刷屏）", sum(1 for e in rev if e.get("action") == "relaunch_exhausted") == 1)
    alive["v"] = True
    r5 = w.tick()
    check("窗口回来后发 window_back 事件", any(e.get("action") == "window_back" for e in rev), str(rev[-3:]))

    # 5b) 画面长时间完全不变 → 按 ESC（nudge），有冷却/次数上限；等待中才按
    t2 = {"now": 0.0}
    frame_v = {"same": True}
    nudges = []
    try:
        import numpy as _np
        same_img = _np.zeros((12, 16, 3), dtype=_np.uint8)
        other_img = _np.full((12, 16, 3), 180, dtype=_np.uint8)
    except Exception:  # noqa: BLE001
        same_img = other_img = None

    def _frame_getter():
        return same_img if frame_v["same"] else other_img

    pol3 = rec.RecoveryPolicy(enabled=True, stall_seconds=20.0, nudge_max=2, nudge_cooldown=10.0)
    w2 = rec.RecoveryWatcher(window_alive=lambda: True, relaunch=lambda: True,
                             frame_getter=_frame_getter, is_waiting=lambda: True,
                             nudge=lambda: nudges.append(t2["now"]), policy=pol3, logger=_Log(),
                             clock=lambda: t2["now"])
    check("首帧 → changed（开始计不动时间）", w2.tick() == "changed")
    t2["now"] = 5.0
    check("不动 5s < 20s → stall，不按 ESC", w2.tick() == "stall" and nudges == [])
    t2["now"] = 20.0
    check("连续 20s 完全不变 → 按 1 次 ESC", w2.tick() == "nudge" and nudges == [20.0] and w2.nudges == 1)
    t2["now"] = 25.0
    check("nudge 后 5s（< stall_seconds）→ 不按", w2.tick() == "stall" and len(nudges) == 1)
    t2["now"] = 40.0
    check("再连续 20s 不动 → 按第 2 次 ESC（冷却 10s 已过）", w2.tick() == "nudge" and len(nudges) == 2)
    t2["now"] = 80.0
    check("达到 nudge_max=2 后不再按 ESC（只返 stall）", w2.tick() == "stall" and len(nudges) == 2,
          f"nudges={nudges}")
    frame_v["same"] = False
    r_ch = w2.tick()
    check("画面变化 → changed（计时重置，不按 ESC）", r_ch == "changed" and len(nudges) == 2, r_ch)

    # 非等待状态不看不按
    w3 = rec.RecoveryWatcher(window_alive=lambda: True, relaunch=lambda: True,
                             frame_getter=lambda: None, is_waiting=lambda: False,
                             nudge=lambda: nudges.append(-1), policy=pol3, logger=_Log(),
                             clock=lambda: t2["now"])
    check("流程不在等待（is_waiting=False）→ idle，不按 ESC", w3.tick() == "idle" and len(nudges) == 2)

    # 5c) Coordinator 接入：恢复看门狗开关 / 事件 / open_game 重新拉起
    co_en = TaskCoordinator(recovery_policy=rec.RecoveryPolicy(enabled=True, max_restarts=1))
    co_dis = TaskCoordinator(recovery_policy=rec.RecoveryPolicy(enabled=False))
    check("Coordinator：恢复关 → 不建看门狗；开 → 建 RecoveryWatcher",
          co_dis._make_recovery_watcher() is None and isinstance(co_en._make_recovery_watcher(), rec.RecoveryWatcher))
    evs2 = []
    co_en.add_listener(evs2.append)
    co_en._on_recovery_event({"action": "stall_nudge", "message": "画面 20s 不变 → 按一次 ESC"})
    co_en._on_recovery_event({"action": "window_lost", "message": "游戏窗口消失"})
    co_en._on_recovery_event({"action": "relaunch", "message": "走 open_game 重新拉起"})
    check("Coordinator 恢复事件：nudge → kind=nudge，窗口恢复 → kind=recovery，写进运行事件",
          [e.kind for e in evs2] == ["nudge", "recovery", "recovery"]
          and all(e.source == "recovery" for e in evs2), str([(e.kind, e.message) for e in evs2]))

    import bso_gi.tasks.coordinator as cmod
    released = []
    co_en._release_app = lambda: released.append(1)
    co_en._windowless_context = lambda rid: SimpleNamespace(run_id=rid)
    co_en._task_factory = lambda name: SimpleNamespace(name=name)
    orig_exec = cmod.execute_task
    seen_exec = []

    def _fake_exec(task, ctx, **kw):
        seen_exec.append((task.name, kw.get("source"), kw.get("run_id")))
        return SimpleNamespace(verb=Verb.DONE, message="已启动")

    cmod.execute_task = _fake_exec
    try:
        ok_rel = co_en._recovery_relaunch_open_game()
    finally:
        cmod.execute_task = orig_exec
    check("恢复重新拉起：释放旧 App → 走 open_game（source=recovery，记日志）",
          ok_rel is True and released == [1] and seen_exec and seen_exec[0][0] == "open_game"
          and seen_exec[0][1] == "recovery" and bool(seen_exec[0][2]),
          f"ok={ok_rel} released={released} exec={seen_exec}")
    check("重新拉起写了 recovery 事件日志",
          any(e.kind == "recovery" and "open_game" in e.message for e in evs2),
          str([(e.kind, e.message) for e in evs2]))

    # ════════════════════════════════════════════════════════════════════
    # 6) 数据统计导出（CSV / JSON / CLI）
    # ════════════════════════════════════════════════════════════════════
    from bso_gi import session as sess
    print("\n[6] 数据统计导出")

    sjsonl = os.path.join(TMP, "session.jsonl")
    store = sess.SessionStore(path=sjsonl)
    store.record("claim_rewards", "done", "邮件已领取 3 封", 12.345, run_id="r1",
                 started_at=1700000000.0, ended_at=1700000012.345, source="pipeline")
    store.record("home_base", "defer", "订单看板未完成", 30.0, run_id="r2",
                 started_at=1700000100.0, ended_at=1700000130.0, reason="defer", source="pipeline")
    # 追加一条旧格式（无 run_id/source，只有 at）
    with open(sjsonl, "a", encoding="utf-8") as f:
        f.write(json.dumps({"task": "old_task", "verb": "done", "message": "旧记录", "seconds": 2.0,
                            "at": 1700000200.0}, ensure_ascii=False) + "\n")
        f.write("not-json-line\n")
    out_csv = os.path.join(TMP, "out", "sessions.csv")
    p_csv = sess.export_sessions("csv", out_path=out_csv, path=sjsonl)
    with open(out_csv, "r", encoding="utf-8-sig", newline="") as f:
        rows_csv = list(csv.DictReader(f))
    check("CSV 导出：3 条记录、9 列、含 run_id/task/result/seconds",
          p_csv == out_csv and len(rows_csv) == 3
          and list(rows_csv[0].keys()) == list(sess.EXPORT_FIELDS)
          and rows_csv[0]["task"] == "claim_rewards" and rows_csv[0]["result"] == "done"
          and rows_csv[0]["seconds"] == "12.35", str(rows_csv[:1]))
    check("CSV 导出：旧记录补上 started_at 时间字符串",
          rows_csv[2]["task"] == "old_task" and len(rows_csv[2]["started_at"]) == 19, str(rows_csv[2]))
    out_json = os.path.join(TMP, "out", "sessions.json")
    p_json = sess.export_sessions("json", out_path=out_json, path=sjsonl)
    with open(out_json, "r", encoding="utf-8") as f:
        rows_json = json.load(f)
    check("JSON 导出：列表结构、字段值正确",
          p_json == out_json and isinstance(rows_json, list) and len(rows_json) == 3
          and rows_json[1]["task"] == "home_base" and rows_json[1]["result"] == "defer"
          and rows_json[1]["reason"] == "defer", str(rows_json[:1]))
    check("非法格式抛出 ValueError", _raises(lambda: sess.export_sessions("xml", path=sjsonl)))
    out_cli = os.path.join(TMP, "out", "cli.json")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = sess._main(["--export", "json", "--out", out_cli, "--path", sjsonl])
    check("CLI --export json --out：返回 0，输出路径，文件存在",
          rc == 0 and out_cli in buf.getvalue() and os.path.exists(out_cli), buf.getvalue())
    # 默认导出路径在 logs/exports/ 下（仅验证路径形状，不写真实 logs）
    fake_root = os.path.join(TMP, "logsroot")
    old_log_dir = sess.LOG_DIR
    sess.LOG_DIR = fake_root
    try:
        auto = sess.export_sessions("csv", path=sjsonl)
    finally:
        sess.LOG_DIR = old_log_dir
    check("默认导出路径：<logs>/exports/sessions-<时间>.csv",
          os.path.dirname(auto) == os.path.join(fake_root, "exports")
          and os.path.basename(auto).startswith("sessions-") and auto.endswith(".csv")
          and os.path.exists(auto), auto)

    # ════════════════════════════════════════════════════════════════════
    # 配置示例检查
    # ════════════════════════════════════════════════════════════════════
    print("\n[7] 配置")
    check("configs/schedules.yaml 存在且含 schedules 键",
          os.path.exists(os.path.join(ROOT, "configs", "schedules.yaml"))
          and "schedules" in open(os.path.join(ROOT, "configs", "schedules.yaml"), encoding="utf-8").read())
    acfg = bcfg.AppConfig.load(os.path.join(ROOT, "configs", "app.yaml"))
    check("app.yaml → AppConfig.recovery / notify.events 可读",
          acfg.recovery.max_restarts == 1 and acfg.recovery.stall_seconds == 20.0
          and "task_done" in acfg.notify.events and acfg.notify.timeout == 3.0,
          f"recovery={acfg.recovery} events={acfg.notify.events}")
    check("AppConfig.validate() 无问题", acfg.validate() == [], str(acfg.validate()))

finally:
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass

print("-" * 60)
print(f"通过 {passed} 项，失败 {fails} 项")
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
