"""测试：触发器内核（bso_gi.tasks.triggers）—— 数据模型 / YAML 读写 / TriggerEngine。

不碰游戏、不需要 GUI / pytest：假 capture（假帧）、假 hwnd_resolver、假状态识别、假协调器、假时钟。

覆盖：
- 规范写法与旧写法（label / when / action / cooldown / enable / switch）兼容、多文件多格式；
- TriggerEngine：状态触发 / 总是触发 / 窗口触发；停用不触发；冷却 = interval；
  协调器忙就跳过（不记冷却）；运行中启用/停用；抓图后端取自 app.yaml。

用法::

    python tests/test_triggers.py
"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tempdir as _td  # noqa: E402  统一清理

from bso_gi.config import atomic_write_text, atomic_write_yaml, read_yaml  # noqa: E402
from bso_gi.tasks.triggers import (  # noqa: E402
    TRIGGER_STATES,
    TRIGGER_TYPE_LABELS,
    Trigger,
    TriggerEngine,
    ensure_triggers_file,
    load_trigger_entries,
    load_trigger_items,
    load_triggers,
    save_trigger_items,
    set_trigger_enabled,
    trigger_config_path,
    trigger_delete_item,
    trigger_record_from_item,
    trigger_type_key,
    trigger_type_label,
    trigger_upsert_item,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def wait_until(cond, timeout=3.0, step=0.01):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


TMP = _td.tempdir("bso_triggers_")


class Clock:
    def __init__(self, t=100.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += float(dt)


class FakeFrame:
    def __init__(self, tag="frame"):
        self.tag = tag


class FakeCapture:
    def __init__(self, hwnd, backend):
        self.hwnd = hwnd
        self.backend = backend
        self.grabs = 0
        self.stopped = 0

    def grab(self):
        self.grabs += 1
        return FakeFrame(f"f{self.grabs}")

    def stop(self):
        self.stopped += 1


class FakeCoordinator:
    def __init__(self):
        self.busy = False
        self.last_error = ""
        self.calls = []
        self.attempts = []

    def run(self, task_name, *, source="manual"):
        self.attempts.append({"task": task_name, "source": source})
        if self.busy:
            self.last_error = "忙：正在运行 其它任务（全进程同一时间只允许一个任务）"
            return None
        rid = f"rid-{len(self.calls) + 1}"
        self.calls.append({"task": task_name, "source": source, "run_id": rid})
        self.last_error = ""
        return rid


def make_cfg_dir(name, *, ms=20, backend="dxgi", triggers=None, extra_files=None):
    cfg = os.path.join(TMP, name)
    os.makedirs(cfg, exist_ok=True)
    atomic_write_yaml(os.path.join(cfg, "app.yaml"), {
        "capture": {"backend": backend, "trigger_interval_ms": ms},
    })
    if triggers is not None:
        atomic_write_yaml(trigger_config_path(cfg), {"triggers": list(triggers)},
                          header="# test triggers\n")
    for fn, text in (extra_files or {}).items():
        atomic_write_text(os.path.join(cfg, fn), text)
    return cfg


def make_engine(cfg, coord, *, clock=None, state_ref=None, hwnd_ref=None, events=None):
    caps = []
    state_ref = state_ref if state_ref is not None else ["main_hud"]
    hwnd_ref = hwnd_ref if hwnd_ref is not None else [1234]

    def cap_factory(hwnd, backend):
        cap = FakeCapture(hwnd, backend)
        caps.append(cap)
        return cap

    engine = TriggerEngine(
        coordinator=coord,
        config_dir=cfg,
        capture_factory=cap_factory,
        hwnd_resolver=lambda: hwnd_ref[0],
        state_detector=lambda frame: state_ref[0],
        clock=clock if clock is not None else Clock(100.0),
        on_event=(events.append if events is not None else None),
        min_tick=0.01,
    )
    return engine, caps, state_ref, hwnd_ref


print("触发器内核（bso_gi.tasks.triggers）")
print("-" * 58)

# ── 1. 数据模型：规范写法 / 旧写法 / 默认值 ────────────────────────────
print("数据模型 / 旧写法兼容")
rec = trigger_record_from_item({
    "name": "领奖励", "type": "state", "interval": 30,
    "state": "main_hud", "task": "claim_rewards", "enabled": True,
})
check("规范写法：字段原样读出",
      rec["name"] == "领奖励" and rec["type"] == "state" and rec["interval"] == 30
      and rec["state"] == "main_hud" and rec["task"] == "claim_rewards"
      and rec["enabled"] is True, str(rec))

old = trigger_record_from_item({
    "label": "老写法", "when": {"state": "main_hud"},
    "action": {"task": "claim_rewards"}, "cooldown": "5", "enable": True,
})
check("旧写法 when/action/cooldown/enable/label 全兼容",
      old["name"] == "老写法" and old["type"] == "state" and old["interval"] == 5
      and old["state"] == "main_hud" and old["task"] == "claim_rewards"
      and old["enabled"] is True, str(old))

old2 = trigger_record_from_item({"action": {"task": "self_check"}, "switch": False})
check("旧写法没 when → type=always；没 interval → 30；没 name → 默认名",
      old2["type"] == "always" and old2["interval"] == 30 and old2["state"] == ""
      and old2["task"] == "self_check" and old2["enabled"] is False, str(old2))
check("未知 type 退回 always / 非法 interval 退回 30 / interval 下限 1",
      trigger_record_from_item({"type": "weird"})["type"] == "always"
      and trigger_record_from_item({"interval": "abc"})["interval"] == 30
      and trigger_record_from_item({"interval": 0})["interval"] == 1)

t_obj = Trigger.from_item({
    "name": "窗口在就查", "label": "显示名", "type": "window", "interval": 10,
    "task": "self_check", "enabled": True, "description": "说明文字",
})
check("Trigger.from_item：name/type/interval/state/task/enabled/label/description",
      t_obj.name == "窗口在就查" and t_obj.type == "window" and t_obj.interval == 10.0
      and t_obj.state == "" and t_obj.task == "self_check" and t_obj.enabled is True
      and t_obj.label == "显示名" and t_obj.description == "说明文字")
t_obj_legacy = Trigger.from_item({
    "when": {"state": "main_hud"}, "action": {"task": "claim_rewards"},
    "cooldown": 4, "enable": True,
}, default_name="默认名")
check("Trigger.from_item 旧写法：default_name 兜底 + type 推断 + cooldown→interval",
      t_obj_legacy.name == "默认名" and t_obj_legacy.type == "state"
      and t_obj_legacy.interval == 4.0 and t_obj_legacy.state == "main_hud"
      and t_obj_legacy.task == "claim_rewards" and t_obj_legacy.enabled is True,
      str(t_obj_legacy))
check("Trigger.to_item 写回规范字段",
      t_obj.to_item() == {"name": "窗口在就查", "type": "window", "interval": 10,
                          "state": "", "task": "self_check", "enabled": True},
      str(t_obj.to_item()))
check("类型中文名互转一致",
      trigger_type_label("state") == TRIGGER_TYPE_LABELS["state"]
      and trigger_type_key("画面状态") == "state"
      and trigger_type_key("游戏窗口存在") == "window"
      and trigger_type_key("不存在") == "always"
      and trigger_type_label("不存在") == TRIGGER_TYPE_LABELS["always"])
check("TRIGGER_STATES 含 main_hud / menu",
      "main_hud" in TRIGGER_STATES and "menu" in TRIGGER_STATES)

# ── 2. YAML 读写：规范文件 / 多格式 / 开关写回 ─────────────────────────
print("\nYAML 读写")
cfg_items = make_cfg_dir("items", triggers=[])
check("空目录 ensure_triggers_file 生成 triggers.yaml（triggers: []）",
      ensure_triggers_file(cfg_items) == trigger_config_path(cfg_items)
      and load_trigger_items(cfg_items) == [] and os.path.exists(trigger_config_path(cfg_items)))

try:
    trigger_upsert_item({"name": "新触发器", "type": "state", "interval": 12,
                         "state": "main_hud", "task": "claim_rewards",
                         "enabled": False}, cfg_items)
    items = load_trigger_items(cfg_items)
    check("trigger_upsert_item 新增",
          len(items) == 1 and items[0]["name"] == "新触发器"
          and items[0]["interval"] == 12 and items[0]["task"] == "claim_rewards",
          str(items))
    trigger_upsert_item({"name": "改名了", "type": "always", "interval": 7,
                         "state": "", "task": "self_check", "enabled": True},
                        cfg_items, original_name="新触发器")
    items = load_trigger_items(cfg_items)
    check("trigger_upsert_item 按旧名更新（新名字 / 新字段生效）",
          len(items) == 1 and items[0]["name"] == "改名了" and items[0]["type"] == "always"
          and items[0]["interval"] == 7 and items[0]["task"] == "self_check", str(items))
    dup_ok = False
    try:
        trigger_upsert_item({"name": "改名了", "type": "always", "task": "x"}, cfg_items)
    except ValueError:
        dup_ok = True
    check("同名触发器拒绝重复新增", dup_ok)
    check("trigger_delete_item 删除", trigger_delete_item("改名了", cfg_items) is True
          and load_trigger_items(cfg_items) == []
          and trigger_delete_item("不存在", cfg_items) is False)
except Exception as e:  # noqa: BLE001
    check("trigger_upsert_item / delete 不抛异常", False, f"{type(e).__name__}: {e}")

# 多文件 / 多格式：顶层列表 + triggers 映射 + 顶层映射 + 旧 schema
raw_old = (
    "# 旧写法\n"
    "triggers:\n"
    "- name: 老写法\n"
    "  label: 旧触发器\n"
    "  enabled: true\n"
    "  when: {state: main_hud}\n"
    "  action: {task: claim_rewards}\n"
    "  cooldown: 2\n"
)
raw_map = (
    "triggers:\n"
    "  映射触发器:\n"
    "    enable: true\n"
    "    when: {state: menu}\n"
    "    action: {task: self_check}\n"
    "    cooldown: 3\n"
)
raw_list = (
    "- name: 列表触发器\n"
    "  type: window\n"
    "  interval: 9\n"
    "  task: daily_commission\n"
    "  switch: false\n"
)
cfg_multi = make_cfg_dir("multi", extra_files={
    "triggers_old.yaml": raw_old,
    "triggers_map.yaml": raw_map,
    "triggers_list.yaml": raw_list,
})
entries = load_trigger_entries(cfg_multi)
by_name = {e["name"]: e for e in entries}
check("多文件读出 3 条（triggers_old / triggers_map / triggers_list）",
      set(by_name) == {"老写法", "映射触发器", "列表触发器"}, str(sorted(by_name)))
check("旧 schema：when/action/cooldown → state/task/interval、type=state",
      by_name["老写法"]["record"]["type"] == "state"
      and by_name["老写法"]["record"]["state"] == "main_hud"
      and by_name["老写法"]["record"]["task"] == "claim_rewards"
      and by_name["老写法"]["record"]["interval"] == 2
      and by_name["老写法"]["enabled"] is True
      and by_name["老写法"]["label"] == "旧触发器", str(by_name["老写法"]))
check("triggers 映射格式：默认名取 key、enable 生效",
      by_name["映射触发器"]["record"]["state"] == "menu"
      and by_name["映射触发器"]["record"]["task"] == "self_check"
      and by_name["映射触发器"]["enabled"] is True
      and by_name["映射触发器"]["enabled_key"] == "enable",
      str(by_name["映射触发器"]))
check("顶层列表格式：type=window / interval=9 / switch 为启用键",
      by_name["列表触发器"]["record"]["type"] == "window"
      and by_name["列表触发器"]["record"]["interval"] == 9
      and by_name["列表触发器"]["enabled"] is False
      and by_name["列表触发器"]["enabled_key"] == "switch",
      str(by_name["列表触发器"]))

triggers_multi = {t.name: t for t in load_triggers(cfg_multi)}
check("load_triggers 转成 Trigger 模型（含旧写法）",
      len(triggers_multi) == 3 and triggers_multi["老写法"].type == "state"
      and triggers_multi["老写法"].interval == 2.0
      and triggers_multi["映射触发器"].enabled is True
      and triggers_multi["列表触发器"].type == "window"
      and triggers_multi["列表触发器"].task == "daily_commission")

# 开关写回：映射格式用 enable 键，必须写回同一个键
set_trigger_enabled(by_name["映射触发器"], False)
raw_after = read_yaml(os.path.join(cfg_multi, "triggers_map.yaml"), {})
check("set_trigger_enabled 写回原来的 enable 键（triggers 映射格式）",
      raw_after["triggers"]["映射触发器"]["enable"] is False
      and "enabled" not in raw_after["triggers"]["映射触发器"], str(raw_after))
set_trigger_enabled(by_name["列表触发器"], True)
raw_after2 = read_yaml(os.path.join(cfg_multi, "triggers_list.yaml"), [])
check("set_trigger_enabled 写回原来的 switch 键（顶层列表格式）",
      raw_after2[0]["switch"] is True and "enabled" not in raw_after2[0], str(raw_after2))

# ── 3. TriggerEngine：三种条件 + 停用 + 旧写法（多文件一起跑）───────────
print("\nTriggerEngine：条件判定 / 停用 / 旧写法")
coord = FakeCoordinator()
events3 = []
cfg3 = make_cfg_dir("engine3", triggers=[
    {"name": "总是触发", "type": "always", "interval": 5, "task": "task_always", "enabled": True},
    {"name": "主界面触发", "type": "state", "interval": 5, "state": "main_hud",
     "task": "task_state", "enabled": True},
    {"name": "窗口触发", "type": "window", "interval": 5, "task": "task_window", "enabled": True},
    {"name": "停用的", "type": "always", "interval": 5, "task": "task_off", "enabled": False},
], extra_files={"triggers_legacy.yaml": raw_old.replace("老写法", "旧写法")})
clock3 = Clock(1000.0)
engine3, caps3, state3, hwnd3 = make_engine(cfg3, coord, clock=clock3, events=events3)
check("start() 后线程在跑", engine3.start() is True and engine3.is_running)
wait_until(lambda: len(coord.calls) >= 4, 3.0)
time.sleep(0.12)
tasks3 = [c["task"] for c in coord.calls]
check("always / state / window / 旧写法 共 4 个命中",
      sorted(tasks3) == sorted(["task_always", "task_state", "task_window", "claim_rewards"]),
      str(tasks3))
check("停用的不触发", "task_off" not in tasks3)
check("全部走 source=trigger", all(c["source"] == "trigger" for c in coord.calls))
check("state 触发抓了图，抓图后端/窗口取自 app.yaml + resolver",
      len(caps3) >= 1 and caps3[0].hwnd == 1234 and caps3[0].backend == "dxgi"
      and caps3[0].grabs >= 1,
      str([(c.hwnd, c.backend, c.grabs) for c in caps3]))
check("事件里有 4 次 fire，带 name/task/run_id",
      len([e for e in events3 if e.get("kind") == "fire"]) == 4
      and all(e.get("run_id") for e in events3 if e.get("kind") == "fire"))
snap3 = engine3.snapshot()
check("snapshot：运行中 / fired=4 / 无忙跳过 / 无错误 / interval_ms=20 / 启用数=4",
      snap3["running"] is True and snap3["fired"] == 4 and snap3["skipped_busy"] == 0
      and snap3["last_error"] == "" and snap3["interval_ms"] == 20
      and snap3["trigger_count"] == 4 and snap3["last_fired"] is not None,
      str(snap3))
check("status() 与 snapshot() 同内容", engine3.status()["fired"] == 4)
check("冷却内不会重复触发（等 0.12s 仍 4 次）", len(coord.calls) == 4, str(len(coord.calls)))
check("stop() 停线程并释放抓图", engine3.stop() is True and not engine3.is_running
      and caps3[0].stopped >= 1)
check("stop() 幂等", engine3.stop() is True and engine3.snapshot()["running"] is False)
check("可以再次 start()", engine3.start() is True and engine3.is_running)
engine3.stop()

# ── 4. 条件不满足：窗口不在 / 状态不对 → 不触发；条件满足后触发 ──────────
print("\nTriggerEngine：条件不满足")
coord4 = FakeCoordinator()
events4 = []
cfg4 = make_cfg_dir("engine4", triggers=[
    {"name": "总是", "type": "always", "interval": 5, "task": "a_always", "enabled": True},
    {"name": "状态", "type": "state", "interval": 5, "state": "main_hud",
     "task": "b_state", "enabled": True},
    {"name": "窗口", "type": "window", "interval": 5, "task": "c_window", "enabled": True},
])
clock4 = Clock(100.0)
state4 = ["menu"]
hwnd4 = [None]
engine4, caps4, _, _ = make_engine(cfg4, coord4, clock=clock4, state_ref=state4,
                                   hwnd_ref=hwnd4)
engine4.start()
wait_until(lambda: any(c["task"] == "a_always" for c in coord4.calls), 3.0)
time.sleep(0.15)
tasks4 = {c["task"] for c in coord4.calls}
check("窗口不在 + 状态不对：只有 always 触发",
      tasks4 == {"a_always"}, str(tasks4))
check("窗口不在时不抓图", len(caps4) == 0, str(len(caps4)))
hwnd4[0] = 1234
wait_until(lambda: any(c["task"] == "c_window" for c in coord4.calls), 2.0)
time.sleep(0.12)
tasks4 = {c["task"] for c in coord4.calls}
check("窗口出现后 window 触发；状态仍不对所以 state 不触发",
      "c_window" in tasks4 and "b_state" not in tasks4, str(tasks4))
state4[0] = "main_hud"
wait_until(lambda: any(c["task"] == "b_state" for c in coord4.calls), 2.0)
tasks4 = {c["task"] for c in coord4.calls}
check("状态对了之后 state 触发（同一会话里 3 种都命中过）",
      tasks4 == {"a_always", "b_state", "c_window"}, str(tasks4))
engine4.stop()
check("stop 后抓图被释放", caps4 and caps4[0].stopped >= 1)

# ── 5. 冷却 = interval（假时钟推进）────────────────────────────────────
print("\nTriggerEngine：冷却")
coord5 = FakeCoordinator()
cfg5 = make_cfg_dir("engine5", triggers=[
    {"name": "冷却触发", "type": "always", "interval": 5, "task": "task_cd", "enabled": True},
])
clock5 = Clock(100.0)
engine5, caps5, _, _ = make_engine(cfg5, coord5, clock=clock5)
engine5.start()
check("第一次命中", wait_until(lambda: len(coord5.calls) == 1, 2.0))
clock5.advance(3.0)
time.sleep(0.15)
check("冷却 3s < interval 5s：不重复触发", len(coord5.calls) == 1, str(len(coord5.calls)))
clock5.advance(1.5)
time.sleep(0.12)
check("冷却 4.5s 仍不到：不重复触发", len(coord5.calls) == 1, str(len(coord5.calls)))
clock5.advance(1.0)     # 距上次 5.5s ≥ 5s
check("过了 interval（5.5s）再次命中", wait_until(lambda: len(coord5.calls) >= 2, 2.0),
      str(len(coord5.calls)))
engine5.stop()

# ── 6. 协调器忙 → 跳过（不记冷却），空下来立刻补触发 ────────────────────
print("\nTriggerEngine：协调器忙跳过")
coord6 = FakeCoordinator()
coord6.busy = True
events6 = []
cfg6 = make_cfg_dir("engine6", triggers=[
    {"name": "忙测试", "type": "always", "interval": 5, "task": "task_busy", "enabled": True},
])
clock6 = Clock(100.0)
engine6, _, _, _ = make_engine(cfg6, coord6, clock=clock6, events=events6)
engine6.start()
check("忙时反复尝试但不入队（attempts>=2 / calls=0）",
      wait_until(lambda: len(coord6.attempts) >= 2, 2.0) and len(coord6.calls) == 0,
      f"attempts={len(coord6.attempts)} calls={len(coord6.calls)}")
snap6 = engine6.snapshot()
check("忙：fired=0 / skipped_busy>=1 / last_error 有原因",
      snap6["fired"] == 0 and snap6["skipped_busy"] >= 1 and "忙" in snap6["last_error"],
      str(snap6))
check("忙事件有发出", any(e.get("kind") == "busy" for e in events6))
coord6.busy = False
check("协调器空下来后马上补触发（不用等冷却）",
      wait_until(lambda: len(coord6.calls) == 1, 2.0),
      f"calls={len(coord6.calls)}")
snap6 = engine6.snapshot()
check("补触发后 fired=1 / 记录 last_fired（task/run_id）",
      snap6["fired"] == 1 and snap6["last_fired"] is not None
      and snap6["last_fired"]["task"] == "task_busy"
      and snap6["last_fired"]["run_id"] == "rid-1", str(snap6))
clock6.advance(6.0)
check("之后按 interval 正常再触发", wait_until(lambda: len(coord6.calls) == 2, 2.0))
engine6.stop()

# ── 7. 运行中启用 / 停用（改文件即时生效）──────────────────────────────
print("\nTriggerEngine：启用 / 停用")
coord7 = FakeCoordinator()
cfg7 = make_cfg_dir("engine7", triggers=[
    {"name": "开关测试", "type": "always", "interval": 5, "task": "task_toggle",
     "enabled": False},
])
clock7 = Clock(100.0)
engine7, _, _, _ = make_engine(cfg7, coord7, clock=clock7)
engine7.start()
time.sleep(0.18)
check("停用状态下不触发", len(coord7.calls) == 0, str(len(coord7.calls)))
entry7 = next(e for e in load_trigger_entries(cfg7) if e["name"] == "开关测试")
set_trigger_enabled(entry7, True)
check("改成启用后（引擎下个 tick 重读文件）触发",
      wait_until(lambda: len(coord7.calls) == 1, 2.0), str(len(coord7.calls)))
entry7 = next(e for e in load_trigger_entries(cfg7) if e["name"] == "开关测试")
set_trigger_enabled(entry7, False)
time.sleep(0.12)
clock7.advance(10.0)     # 越过冷却，验证是「停用」而不是「冷却」挡住
time.sleep(0.18)
check("再停用后即使过了冷却也不再触发",
      len(coord7.calls) == 1, str(len(coord7.calls)))
engine7.stop()

# ── 8. 扩展条件 / 动作（OCR / 模板 / YOLO / AI，按键 / 点击 / 通知）────────
print("\n数据模型：扩展条件/动作")
rec8 = trigger_record_from_item({
    "name": "OCR弹窗通知", "type": "ocr", "interval": 12,
    "condition": {"type": "ocr", "keywords": ["恭喜获得", "点击下方空白处关闭"],
                  "region": [500, 200, 800, 300], "min_conf": 0.5, "match": "all"},
    "action": {"type": "notify", "message": "出现奖励弹窗"},
    "enabled": True,
})
check("OCR 条件：keywords 列表 / region / min_conf / match 保留",
      rec8["type"] == "ocr" and rec8["condition"]["keywords"] == ["恭喜获得", "点击下方空白处关闭"]
      and rec8["condition"]["region"] == [500, 200, 800, 300]
      and rec8["condition"]["min_conf"] == 0.5 and rec8["condition"]["match"] == "all"
      and rec8["action"] == {"type": "notify", "message": "出现奖励弹窗"}, str(rec8))
rec8t = trigger_record_from_item({
    "name": "模板", "type": "template", "interval": 8,
    "condition": {"template": "hud_minimap", "threshold": 0.82},
    "action": {"type": "key", "key": "escape"}, "enabled": True,
})
check("模板条件 + 按键动作规整", rec8t["condition"]["template"] == "hud_minimap"
      and rec8t["condition"]["threshold"] == 0.82
      and rec8t["action"] == {"type": "key", "key": "escape"}, str(rec8t))
rec8y = trigger_record_from_item({
    "name": "YOLO", "type": "yolo", "interval": 8,
    "condition": {"classes": "enemy, boss", "model": "combat", "conf": 0.6},
    "action": {"type": "click", "text": "开始战斗"}, "enabled": True,
})
check("YOLO 条件 classes 逗号拆分 + 点击文字动作", rec8y["condition"]["classes"] == ["enemy", "boss"]
      and rec8y["condition"]["model"] == "combat" and rec8y["condition"]["conf"] == 0.6
      and rec8y["action"] == {"type": "click", "text": "开始战斗", "button": "left"}, str(rec8y))
rec8a = trigger_record_from_item({
    "name": "AI", "type": "ai", "interval": 8,
    "condition": {"prompt": "画面里有确认按钮吗"}, "action": {"type": "click", "x": 960, "y": 540},
    "enabled": True,
})
check("AI 条件 prompt + 点击坐标动作", rec8a["condition"]["prompt"] == "画面里有确认按钮吗"
      and rec8a["action"]["x"] == 960 and rec8a["action"]["y"] == 540, str(rec8a))
t8 = Trigger.from_item({"name": "富触发器", "type": "ocr", "interval": 6,
                        "condition": {"type": "ocr", "keywords": ["获得"]},
                        "action": {"type": "notify", "message": "有奖励"}, "enabled": True})
check("Trigger.to_item：扩展条件/动作带上 condition/action；summary 展示条件与动作",
      t8.to_item().get("condition", {}).get("keywords") == ["获得"]
      and t8.to_item().get("action", {}).get("type") == "notify"
      and "OCR" in t8.summary() and "通知" in t8.summary(), f"{t8.to_item()} / {t8.summary()}")

print("\nTriggerEngine：OCR / 模板 / YOLO / AI 条件 + 按键 / 点击 / 通知动作")
cfg8 = make_cfg_dir("engine8", ms=20, triggers=[
    {"name": "OCR通知", "type": "ocr", "interval": 5, "enabled": True,
     "condition": {"type": "ocr", "keywords": ["恭喜获得", "开始战斗"], "match": "all", "min_conf": 0.5},
     "action": {"type": "notify", "message": "弹窗出现"}},
    {"name": "模板按键", "type": "template", "interval": 5, "enabled": True,
     "condition": {"type": "template", "template": "btn_ok", "threshold": 0.9},
     "action": {"type": "key", "key": "escape"}},
    {"name": "YOLO点击文字", "type": "yolo", "interval": 5, "enabled": True,
     "condition": {"type": "yolo", "classes": ["enemy"], "model": "m1", "conf": 0.6},
     "action": {"type": "click", "text": "开始战斗"}},
    {"name": "AI点击坐标", "type": "ai", "interval": 5, "enabled": True,
     "condition": {"type": "ai", "prompt": "确认按钮", "min_conf": 0.5},
     "action": {"type": "click", "x": 960, "y": 540}},
    {"name": "不满足条件", "type": "ocr", "interval": 5, "enabled": True,
     "condition": {"type": "ocr", "keywords": ["不存在的字"], "match": "any"},
     "action": {"type": "notify", "message": "不应出现"}},
])
calls8 = {"ocr": [], "tpl": [], "yolo": [], "ai": [], "ops": [], "notify": []}
events8 = []
clock8 = Clock(100.0)
coord8 = FakeCoordinator()


class _FakeInput8:
    def key_press(self, vk, hold=0.03):
        calls8["ops"].append(("key", int(vk)))

    def click(self, x, y, button="left"):
        calls8["ops"].append(("click", int(x), int(y), button))


def _ocr8(frame, region, min_conf):
    calls8["ocr"].append((getattr(frame, "tag", ""), region, min_conf))
    return [
        SimpleNamespace(text="恭喜获得", box=(100, 200, 60, 30), confidence=0.99),
        SimpleNamespace(text="开始战斗", box=(400, 300, 80, 30), confidence=0.98),
    ]


def _tpl8(frame, name, threshold, region):
    calls8["tpl"].append((name, threshold, region))
    return name == "btn_ok"


def _yolo8(frame, model, conf):
    calls8["yolo"].append((model, conf))
    return [SimpleNamespace(cls="enemy", label="enemy", conf=0.8, box=(10, 10, 40, 60))] if model == "m1" else []


def _ai8(frame, *, step="", goal=""):
    calls8["ai"].append((step, goal))
    return {"action": "click", "x": 10, "y": 20, "confidence": 0.9, "reason": "确认"}


engine8 = TriggerEngine(
    coordinator=coord8, config_dir=cfg8,
    capture_factory=lambda hwnd, backend: FakeCapture(hwnd, backend),
    hwnd_resolver=lambda: 1234, state_detector=lambda frame: "main_hud",
    ocr_reader=_ocr8, template_matcher=_tpl8, yolo_detector=_yolo8, ai_assist=_ai8,
    input_factory=lambda hwnd: _FakeInput8(), notifier=lambda msg, trig: calls8["notify"].append((msg, getattr(trig, "name", ""))),
    clock=clock8, on_event=events8.append, min_tick=0.01,
)
engine8.start()
_fire_names = lambda: [e.get("name") for e in events8 if e.get("kind") == "fire"]
check("四种扩展条件都命中（OCR关键词 all / 模板 / YOLO类别 / AI兜底）",
      wait_until(lambda: set(_fire_names()) >= {"OCR通知", "模板按键", "YOLO点击文字", "AI点击坐标"}, 3.0),
      f"fired={_fire_names()} events={events8[-8:]}")
check("不满足条件的触发器不命中", "不满足条件" not in _fire_names(), str(_fire_names()))
check("通知动作：写通知回调 + fire 事件（含 message/action）",
      any(m == "弹窗出现" and n == "OCR通知" for m, n in calls8["notify"])
      and any(e.get("kind") == "fire" and e.get("name") == "OCR通知" and e.get("action") == "notify"
              and e.get("message") == "弹窗出现" for e in events8), str(events8)[-300:])
check("按键动作：escape → 输入后端 key_press(27)",
      ("key", 27) in calls8["ops"], str(calls8["ops"]))
check("点击动作：OCR 文字「开始战斗」→ 点其中心 (440,315)；坐标动作 → (960,540)",
      ("click", 440, 315, "left") in calls8["ops"] and ("click", 960, 540, "left") in calls8["ops"],
      str(calls8["ops"]))
check("依赖调用参数正确：OCR region/min_conf、模板 threshold、YOLO model/conf、AI prompt",
      any(r is None and abs(mc - 0.5) < 1e-9 for _, r, mc in calls8["ocr"])
      and any(n == "btn_ok" and abs(th - 0.9) < 1e-9 for n, th, _ in calls8["tpl"])
      and ("m1", 0.6) in [(m, round(c, 3)) for m, c in calls8["yolo"]]
      and any("确认按钮" in g for _, g in calls8["ai"]),
      f"ocr={calls8['ocr'][:1]} tpl={calls8['tpl'][:1]} yolo={calls8['yolo'][:1]} ai={calls8['ai'][:1]}")
_limit = len([e for e in events8 if e.get("kind") == "fire"])
clock8.advance(2.0)
time.sleep(0.12)
check("命中限频：间隔未到（2s < 5s）不再重复触发",
      len([e for e in events8 if e.get("kind") == "fire"]) == _limit, str(_limit))
clock8.advance(4.0)
check("过冷却后按 interval 再次触发",
      wait_until(lambda: len([e for e in events8 if e.get("kind") == "fire"]) > _limit, 2.0), "")
engine8.stop()

print("\nTriggerEngine：点击文字找不到 → miss 事件 + 按间隔节流（不刷屏）")
cfg9 = make_cfg_dir("engine9", ms=20, triggers=[
    {"name": "点不到", "type": "always", "interval": 5, "enabled": True,
     "action": {"type": "click", "text": "永远没有的字"}},
])
events9 = []
clock9 = Clock(100.0)
engine9 = TriggerEngine(
    coordinator=FakeCoordinator(), config_dir=cfg9,
    capture_factory=lambda hwnd, backend: FakeCapture(hwnd, backend),
    hwnd_resolver=lambda: 1234, state_detector=lambda frame: "main_hud",
    ocr_reader=lambda frame, region, mc: [], input_factory=lambda hwnd: _FakeInput8(),
    clock=clock9, on_event=events9.append, min_tick=0.01,
)
engine9.start()
check("OCR 找不到目标文字 → 发 miss 事件、不点击",
      wait_until(lambda: any(e.get("kind") == "miss" for e in events9), 2.0)
      and not any(e.get("kind") == "fire" for e in events9), str(events9[-4:]))
time.sleep(0.1)
_miss_n = sum(1 for e in events9 if e.get("kind") == "miss")
check("miss 也按 interval 节流（5s 内只尝试 1 次）", _miss_n == 1, str(_miss_n))
engine9.stop()

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
