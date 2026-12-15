"""测试：声明式流程引擎 bso_gi.flow（识别 / 动作 / 确认 / 分支 / 重试 / 可选 / 取消 / YAML / 样板）。

用法：python tests/test_flow.py
"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import tempdir as _td  # noqa: E402

from bso_gi.actions import Actions  # noqa: E402
from bso_gi.flow import (  # noqa: E402
    Flow, FlowRunner, Step, flow_from_dict, load_flow, load_flow_text, load_flows_dir,
    run_flow,
)
from bso_gi.tasks.base import TaskResult, Verb  # noqa: E402
from bso_gi.tasks.builtin import get_actions, set_actions  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def log_has(ctx, needle, level=None):
    for lv, txt in ctx.log.lines:
        if needle in txt and (level is None or lv == level):
            return True
    return False


def log_text(ctx):
    return "\n".join(f"{lv}: {txt}" for lv, txt in ctx.log.lines)


class FakeLog:
    def __init__(self):
        self.lines = []

    def _add(self, level, msg, *args):
        try:
            text = msg % args if args else str(msg)
        except Exception:  # noqa: BLE001
            text = str(msg)
        self.lines.append((level, text))

    def info(self, msg, *a):
        self._add("info", msg, *a)

    def action(self, msg, *a):
        self._add("action", msg, *a)

    def warn(self, msg, *a):
        self._add("warn", msg, *a)

    def debug(self, msg, *a):
        self._add("debug", msg, *a)


class FakeInput:
    def __init__(self):
        self.events = []
        self.on_key = None

    def key_press(self, vk, hold=0.03):
        self.events.append(("press", int(vk)))
        if self.on_key is not None:
            self.on_key(int(vk), hold)

    def type_text(self, text):
        self.events.append(("type", str(text)))


class FakeText:
    def __init__(self, text, box=(0, 0, 10, 10), confidence=0.95):
        self.text = text
        self.box = tuple(box)
        self.confidence = confidence
        x, y, w, h = self.box
        self.x, self.y, self.w, self.h = x, y, w, h


class FakeFlowCtx:
    """流程引擎测试用假 ctx：模板可见集合 / OCR 文本 / 状态 / 输入记录。"""

    def __init__(self):
        self.log = FakeLog()
        self.input = FakeInput()
        self.clicks = []
        self.sleeps = []
        self.shots = []
        self.frames = 0
        self.invalidations = 0
        self.visible = set()
        self.positions = {}
        self.ocr_items = []
        self.ocr_regions = []
        self.current_state = "main_hud"
        self.stop = False
        self.after_click_visible = []
        self.on_sleep = None
        self.click_hook = None

    def add_template(self, name, center=(100, 100), score=0.95, visible=True):
        self.positions[name] = tuple(center)
        if visible:
            self.visible.add(name)

    def frame(self, force=False):
        self.frames += 1
        return SimpleNamespace(force=force)

    def invalidate(self):
        self.invalidations += 1

    def _match(self, name):
        if name not in self.visible or name not in self.positions:
            return None
        x, y = self.positions[name]
        return SimpleNamespace(name=name, center=(int(x), int(y)), score=0.95,
                               box=(int(x) - 5, int(y) - 5, 10, 10))

    def find(self, name, **kw):
        return self._match(name)

    def find_on(self, frame, name, **kw):
        return self._match(name)

    def wait(self, name, timeout=1.0, threshold=0.85, **kw):
        return self._match(name)

    def read_text(self, region, min_conf=0.4):
        self.ocr_regions.append(tuple(region) if region else None)
        return [it for it in self.ocr_items if it.confidence >= min_conf]

    def click(self, x, y, button="left", jitter=True):
        self.clicks.append((int(x), int(y)))
        if self.after_click_visible:
            names = self.after_click_visible.pop(0)
            for n in names or []:
                self.visible.add(n)
        if self.click_hook is not None:
            self.click_hook(int(x), int(y))

    def snapshot(self, tag="snap"):
        self.shots.append(tag)
        return f"/tmp/{tag}.png"

    def should_stop(self):
        return bool(self.stop)

    def sleep(self, seconds):
        self.sleeps.append(round(float(seconds), 3))
        if self.on_sleep is not None:
            self.on_sleep(seconds)


set_actions(Actions())

print("flow：基础识别 / 点击 / 日志")
print("-" * 58)

ctx = FakeFlowCtx()
ctx.add_template("btn_a", (120, 240), 0.96)
flow = flow_from_dict({
    "name": "t_click",
    "steps": [
        {"id": "click_a", "recognize": {"type": "template", "name": "btn_a", "threshold": 0.8},
         "action": {"type": "click"}},
    ],
})
res = run_flow(ctx, flow)
check("模板命中 → 结果 done", res.verb is Verb.DONE, f"{res.verb} {res.message}")
check("点击落在模板中心 (120,240)", ctx.clicks == [(120, 240)], str(ctx.clicks))
check("日志含 [流] 命中 + 模板名/坐标 + [流] 点击",
      log_has(ctx, "[流] 命中 click_a") and log_has(ctx, "btn_a")
      and log_has(ctx, "@120,240") and log_has(ctx, "[流] 点击"), log_text(ctx))
check("动作后 invalidate（下一步识别用新帧）", ctx.invalidations >= 1)

print("\nflow：识别超时 → defer 不执行动作")
print("-" * 58)
ctx = FakeFlowCtx()
flow = flow_from_dict({
    "name": "t_timeout",
    "steps": [
        {"id": "miss", "recognize": {"type": "template", "name": "not_here"},
         "action": {"type": "click"}, "timeout": 0.08, "poll_interval": 0.01, "retry": 0},
        {"id": "never", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "should_not"}},
    ],
})
t0 = time.time()
res = run_flow(ctx, flow, callbacks={"should_not": lambda c, s: ctx.clicks.append((-1, -1))})
dt = time.time() - t0
check("识别超时 → defer（不 done）", res.verb is Verb.DEFER, f"{res.verb} {res.message}")
check("失败文案写明步骤与没等到什么",
      "miss" in res.message and "没等到" in res.message and "not_here" in res.message,
      res.message)
check("没命中不点击、不进入下一步", ctx.clicks == [] and (-1, -1) not in ctx.clicks)
check("日志有 [没找到] 等待重试 + [未确认]（超时）",
      log_has(ctx, "[没找到] 模板 not_here，等待重试")
      and log_has(ctx, "[未确认] 步骤 miss 没等到"), log_text(ctx))
check("超时按配置收尾（<1s）", dt < 1.0, f"{dt:.2f}s")

print("\nflow：expect 确认 → 失败重试 → 成功继续")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.add_template("src", (10, 20), 0.93)
ctx.positions["target"] = (500, 600)
# 第 1 次点击不出现 target；第 2 次点击后才出现
ctx.after_click_visible = [[], ["target"]]
flow = flow_from_dict({
    "name": "t_retry",
    "defaults": {"timeout": 0.08, "poll_interval": 0.01},
    "steps": [
        {"id": "confirm_me",
         "recognize": {"type": "template", "name": "src"},
         "action": {"type": "click"},
         "expect": {"type": "template", "name": "target"},
         "retry": 1},
        {"id": "after", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "mark"}},
    ],
})
called = []
res = run_flow(ctx, flow, callbacks={"mark": lambda c, s: called.append("after") or True})
check("第一次没确认 → 重试点击后确认 → 流程 done",
      res.verb is Verb.DONE and len(ctx.clicks) == 2 and ctx.clicks == [(10, 20), (10, 20)],
      f"{res.verb} {res.message} clicks={ctx.clicks}")
check("重试后继续下一步 after", called == ["after"], str(called))
check("日志有 [未确认] 点…后没出现…，重试1 + [确认] 点… → 看到模板 target",
      log_has(ctx, "[未确认] 点confirm_me后没出现模板 target，重试1")
      and log_has(ctx, "[确认] 点confirm_me → 看到模板 target"), log_text(ctx))

print("\nflow：expect 一直不出现 → 重试耗尽 → defer，不进入下一步")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.add_template("src", (10, 20), 0.93)
flow = flow_from_dict({
    "name": "t_expect_fail",
    "defaults": {"timeout": 0.06, "poll_interval": 0.01},
    "steps": [
        {"id": "confirm_fail",
         "recognize": {"type": "template", "name": "src"},
         "action": {"type": "click"},
         "expect": {"type": "template", "name": "target"},
         "retry": 1},
        {"id": "should_not", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "mark"}},
    ],
})
called = []
res = run_flow(ctx, flow, callbacks={"mark": lambda c, s: called.append("bad") or True})
check("重试耗尽 → defer（不假 done）", res.verb is Verb.DEFER and "confirm_fail" in res.message
      and "target" in res.message, f"{res.verb} {res.message}")
check("尝试次数 = 1+retry（点击 2 次），下一步未执行",
      len(ctx.clicks) == 2 and called == [], f"clicks={ctx.clicks} called={called}")
check("日志有 [未确认]（重试）", log_has(ctx, "[未确认] 点confirm_fail后没出现"), log_text(ctx))

print("\nflow：optional 可选步骤失败 → 跳过继续")
print("-" * 58)
ctx = FakeFlowCtx()
flow = flow_from_dict({
    "name": "t_optional",
    "defaults": {"timeout": 0.05, "poll_interval": 0.01},
    "steps": [
        {"id": "maybe", "recognize": {"type": "template", "name": "maybe_here"},
         "action": {"type": "click"}, "optional": True, "retry": 0},
        {"id": "then", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "mark"}},
    ],
})
called = []
res = run_flow(ctx, flow, callbacks={"mark": lambda c, s: called.append("then") or True})
check("optional 步骤超时被跳过，后续步骤执行、流程 done",
      res.verb is Verb.DONE and called == ["then"] and ctx.clicks == [],
      f"{res.verb} {res.message} called={called}")
check("日志有可选跳过", log_has(ctx, "可选，跳过"), log_text(ctx))

print("\nflow：branch 成功/失败分支")
print("-" * 58)
ctx = FakeFlowCtx()
called = []
flow = flow_from_dict({
    "name": "t_branch",
    "defaults": {"timeout": 0.05, "poll_interval": 0.01},
    "steps": [
        {"id": "probe", "recognize": {"type": "template", "name": "absent"},
         "action": {"type": "none"}, "branch": {"failure": "fallback"}},
        {"id": "normal", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "mark_normal"}},
        {"id": "fallback", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "mark_fallback"}, "branch": {"success": "end"}},
        {"id": "after_fallback", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "mark_after"}},
    ],
})
cbs = {
    "mark_normal": lambda c, s: called.append("normal") or True,
    "mark_fallback": lambda c, s: called.append("fallback") or True,
    "mark_after": lambda c, s: called.append("after") or True,
}
res = run_flow(ctx, flow, callbacks=cbs)
check("识别失败 → 走 failure 分支；success=end 结束；不跑中间/后续步骤",
      res.verb is Verb.DONE and called == ["fallback"], f"{res.verb} {res.message} {called}")
check("日志有失败分支跳转", log_has(ctx, "失败分支 fallback"), log_text(ctx))

ctx = FakeFlowCtx()
called = []
flow = flow_from_dict({
    "name": "t_branch_success",
    "steps": [
        {"id": "s1", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "a"}, "branch": {"success": "end"}},
        {"id": "s2", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "b"}},
    ],
})
res = run_flow(ctx, flow, callbacks={
    "a": lambda c, s: called.append("a") or True,
    "b": lambda c, s: called.append("b") or True,
})
check("success 分支指向 end → 跳过后续步骤", res.verb is Verb.DONE and called == ["a"], str(called))

print("\nflow：动作类型（key / type_text / wait / snapshot / 显式模板&OCR click / call）")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.add_template("explicit_btn", (7, 8), 0.9)
ctx.ocr_items.append(FakeText("确认", (300, 400, 40, 20), 0.99))
seen = []
flow = flow_from_dict({
    "name": "t_actions",
    "steps": [
        {"id": "key", "recognize": {"type": "always"}, "action": {"type": "key", "name": "escape"}},
        {"id": "text", "recognize": {"type": "always"}, "action": {"type": "type_text", "text": "abc"}},
        {"id": "wait", "recognize": {"type": "always"}, "action": {"type": "wait", "seconds": 0.3}},
        {"id": "snap", "recognize": {"type": "always"}, "action": {"type": "snapshot", "name": "shot1"}},
        {"id": "click_tpl", "recognize": {"type": "always"},
         "action": {"type": "click", "template": "explicit_btn", "threshold": 0.8}},
        {"id": "click_ocr", "recognize": {"type": "always"},
         "action": {"type": "click", "ocr": {"keywords": ["确认"], "region": [280, 380, 120, 80], "min_conf": 0.5}}},
        {"id": "call", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "cb"}},
    ],
})
res = run_flow(ctx, flow, callbacks={"cb": lambda c, s: seen.append("cb") or True})
check("全部动作步骤 done", res.verb is Verb.DONE, f"{res.verb} {res.message}")
check("key 走 Actions（escape=VK 27）", ("press", 27) in ctx.input.events, str(ctx.input.events))
check("type_text 调用 ctx.input.type_text", ("type", "abc") in ctx.input.events, str(ctx.input.events))
check("wait 调用 ctx.sleep(0.3)", 0.3 in ctx.sleeps, str(ctx.sleeps))
check("snapshot 记录 tag", ctx.shots == ["shot1"], str(ctx.shots))
check("显式模板点击 (7,8) / OCR 点击文字框中心 (320,410)",
      ctx.clicks == [(7, 8), (320, 410)], str(ctx.clicks))
check("call 回调被调用", seen == ["cb"], str(seen))
check("OCR 用了指定 region", (280, 380, 120, 80) in ctx.ocr_regions, str(ctx.ocr_regions))

print("\nflow：识别类型 state / numeric / ocr_text(regex) / always")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.current_state = "home_hub"
ctx.ocr_items = [FakeText("体力 150/200", (10, 10, 100, 20), 0.9),
                 FakeText("订单看板", (500, 900, 80, 20), 0.95)]
flow = flow_from_dict({
    "name": "t_recognizers",
    "steps": [
        {"id": "st", "recognize": {"type": "state", "state": "home_hub"}, "action": {"type": "none"}},
        {"id": "num", "recognize": {"type": "numeric", "region": [0, 0, 200, 60],
                                    "regex": r"(\d+)/\d+", "min": 100, "max": 200},
         "action": {"type": "none"}},
        {"id": "re", "recognize": {"type": "ocr_text", "regex": r"订单\s*看板",
                                   "region": [450, 850, 300, 100], "min_conf": 0.5},
         "action": {"type": "none"}},
        {"id": "any", "recognize": {"type": "any", "of": [
            {"type": "template", "name": "nope"}, {"type": "always"}]}, "action": {"type": "none"}},
        {"id": "all", "recognize": {"type": "all", "of": [
            {"type": "state", "state": "home_hub"},
            {"type": "ocr_text", "keywords": ["订单看板"]}]}, "action": {"type": "none"}},
    ],
})
res = run_flow(ctx, flow, state_detector=lambda f: ctx.current_state)
check("state / numeric(范围) / regex / any / all 全部识别命中", res.verb is Verb.DONE,
      f"{res.verb} {res.message}")
check("日志显示数值/状态/OCR 内容",
      log_has(ctx, "OCR 数值 150") and log_has(ctx, "状态 home_hub")
      and log_has(ctx, "OCR「订单看板」"), log_text(ctx))

ctx = FakeFlowCtx()
ctx.current_state = "main_hud"
flow = flow_from_dict({"name": "t_numeric_fail", "defaults": {"timeout": 0.05},
                       "steps": [{"id": "num", "recognize": {"type": "numeric",
                                                             "region": [0, 0, 200, 60],
                                                             "regex": r"(\d+)/\d+", "min": 300},
                                  "action": {"type": "none"}}]})
ctx.ocr_items = [FakeText("150/200", (0, 0, 100, 20), 0.9)]
res = run_flow(ctx, flow)
check("数值不在范围内 → 不算命中 → defer", res.verb is Verb.DEFER, f"{res.verb} {res.message}")

print("flow：interrupts 中断弹窗（命中→处理→继续原步骤）")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.ocr_items = [FakeText("家园等级提升", (700, 300, 300, 40), 0.99)]
ctx.positions["home_hub_title"] = (100, 45)      # 目标先不可见；关掉弹窗后才出现


def _hook_level(x, y):
    if (x, y) == (960, 900):
        ctx.ocr_items = []
        ctx.visible.add("home_hub_title")


ctx.click_hook = _hook_level
flow = flow_from_dict({
    "name": "t_interrupt",
    "defaults": {"timeout": 0.3, "poll_interval": 0.01, "retry": 0},
    "interrupts": [
        {"when": {"type": "ocr_text", "keywords": ["家园等级提升"], "min_conf": 0.45},
         "then": {"type": "blank_click"}, "max_times": 2, "log": "家园等级提升"},
    ],
    "steps": [
        {"id": "see_hub", "recognize": {"type": "template", "name": "home_hub_title"},
         "action": {"type": "none"}},
    ],
})
res = run_flow(ctx, flow)
check("interrupt 命中 → 点空白处关弹窗 → 继续等原目标 → done",
      res.verb is Verb.DONE and (960, 900) in ctx.clicks and "home_hub_title" in ctx.visible,
      f"{res.verb} {res.message} clicks={ctx.clicks}")
check("日志 [中断] 看到 家园等级提升 → 点空白处关闭",
      any("[中断] 看到 家园等级提升 → 点空白处关闭" in t for _, t in ctx.log.lines),
      log_text(ctx))

print("\nflow：多个 interrupts 顺序处理")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.ocr_items = [FakeText("家园等级提升", (700, 300, 300, 40), 0.99),
                 FakeText("获得", (800, 220, 200, 50), 0.99)]
ctx.positions["target_after_popups"] = (50, 60)


def _hook_multi(x, y):
    if (x, y) == (960, 900):
        ctx.ocr_items = [it for it in ctx.ocr_items if it.text != "家园等级提升"]
    elif (x, y) == (900, 245):
        ctx.ocr_items = [it for it in ctx.ocr_items if it.text != "获得"]
    if not ctx.ocr_items:
        ctx.visible.add("target_after_popups")


ctx.click_hook = _hook_multi
flow = flow_from_dict({
    "name": "t_interrupt_multi",
    "defaults": {"timeout": 0.3, "poll_interval": 0.01, "retry": 0},
    "interrupts": [
        {"when": {"type": "ocr_text", "keywords": ["家园等级提升"]},
         "then": {"type": "blank_click"}, "max_times": 2, "log": "家园等级提升"},
        {"when": {"type": "ocr_text", "regex": "^\\s*获得\\s*$"},
         "then": {"type": "click"}, "max_times": 2, "log": "奖励弹窗"},
    ],
    "steps": [
        {"id": "after", "recognize": {"type": "template", "name": "target_after_popups"},
         "action": {"type": "none"}},
    ],
})
res = run_flow(ctx, flow)
check("两个弹窗依次被处理（空白点 960,900 + OCR 文字中心 900,245）→ 原目标出现",
      res.verb is Verb.DONE and (960, 900) in ctx.clicks and (900, 245) in ctx.clicks,
      f"{res.verb} clicks={ctx.clicks}")
check("两条 [中断] 日志都有",
      any("家园等级提升" in t and "[中断]" in t for _, t in ctx.log.lines)
      and any("奖励弹窗" in t and "[中断]" in t for _, t in ctx.log.lines),
      log_text(ctx))

print("\nflow：interrupt max_times 用尽后不再处理（不无限循环）")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.ocr_items = [FakeText("家园等级提升", (700, 300, 300, 40), 0.99)]
flow = flow_from_dict({
    "name": "t_interrupt_max",
    "defaults": {"timeout": 0.12, "poll_interval": 0.02, "retry": 0},
    "interrupts": [
        {"when": {"type": "ocr_text", "keywords": ["家园等级提升"]},
         "then": {"type": "blank_click"}, "max_times": 2, "log": "家园等级提升"},
    ],
    "steps": [
        {"id": "never", "recognize": {"type": "template", "name": "never_here"},
         "action": {"type": "none"}},
    ],
})
res = run_flow(ctx, flow)
check("max_times=2 → 只处理 2 次弹窗，之后放行超时 → defer（不无限循环）",
      res.verb is Verb.DEFER and len(ctx.clicks) == 2
      and sum(1 for _, t in ctx.log.lines if "[中断]" in t and "家园等级提升" in t) == 2,
      f"{res.verb} clicks={ctx.clicks} logs={log_text(ctx)}")

print("\nflow：nudge（expect 超时前点空白再重试）")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.add_template("src", (10, 20), 0.93)
ctx.positions["target"] = (500, 600)
ctx.after_click_visible = [[], ["target"]]   # 第 1 次点源目标无效；第 2 次（轻推空白）后才出现
flow = flow_from_dict({
    "name": "t_nudge",
    "defaults": {"timeout": 0.06, "poll_interval": 0.01, "retry": 0},
    "nudge": {"enabled": True, "max_times": 1, "wait": 0.01},
    "steps": [
        {"id": "click_n_src",
         "recognize": {"type": "template", "name": "src"},
         "action": {"type": "click"},
         "expect": {"type": "template", "name": "target"}},
    ],
})
res = run_flow(ctx, flow)
check("expect 超时 → [轻推] 点空白 (960,900) → 看到 target → 流程 done",
      res.verb is Verb.DONE and ctx.clicks == [(10, 20), (960, 900)]
      and any("[轻推] 页面没跳转，点空白处再试" in t for _, t in ctx.log.lines)
      and any("[确认] 点click_n_src → 看到模板 target" in t for _, t in ctx.log.lines),
      f"{res.verb} {res.message} clicks={ctx.clicks} logs={log_text(ctx)}")

print("flow：通用兜底 ESC（未知弹窗挡住目标 → 按 ESC → 继续）")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.positions["hidden_target"] = (200, 300)
ctx._esc_hook_done = False


def _key_hook(vk, hold):
    if vk == 27 and not ctx._esc_hook_done:
        ctx._esc_hook_done = True
        ctx.visible.add("hidden_target")


ctx.input.on_key = _key_hook
flow = flow_from_dict({
    "name": "t_fallback_esc",
    "defaults": {"timeout": 0.3, "poll_interval": 0.01, "retry": 0},
    "fallback": {"enabled": True, "after": 0.03, "max_times": 2,
                 "esc_max": 2, "esc_total": 3, "timeout_add": 0.2},
    "steps": [
        {"id": "need_target", "recognize": {"type": "template", "name": "hidden_target"},
         "action": {"type": "none"}},
    ],
})
res = run_flow(ctx, flow)
check("任意弹窗挡住目标 → 超时前 [兜底] 按 ESC 一次 → 弹窗消失 → 继续 done",
      res.verb is Verb.DONE and ("press", 27) in ctx.input.events
      and any("[兜底] 目标没出现，按 ESC 试关闭 (第1次)" in t for _, t in ctx.log.lines),
      f"{res.verb} {res.message} events={ctx.input.events} logs={log_text(ctx)}")

print("\nflow：通用兜底 ESC 次数用尽 → 仍找不到 → defer（不乱退）")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.positions["never_target"] = (200, 300)
flow = flow_from_dict({
    "name": "t_fallback_esc_max",
    "defaults": {"timeout": 0.35, "poll_interval": 0.01, "retry": 0},
    "fallback": {"enabled": True, "after": 0.03, "max_times": 4,
                 "esc_max": 2, "esc_total": 2, "timeout_add": 0.08},
    "steps": [
        {"id": "never", "recognize": {"type": "template", "name": "never_target"},
         "action": {"type": "none"}},
    ],
})
res = run_flow(ctx, flow)
_presses = [e for e in ctx.input.events if e[0] == "press" and e[1] == 27]
check("ESC 上限 2 次：只按 2 次 ESC（之后走空白/超时）→ defer",
      res.verb is Verb.DEFER and len(_presses) == 2
      and sum(1 for _, t in ctx.log.lines if "[兜底] 目标没出现，按 ESC 试关闭" in t) == 2,
      f"{res.verb} {res.message} press27={len(_presses)} logs={log_text(ctx)}")

print("\nflow：兜底轮 popup_close 模板命中 → 关掉后重试目标")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.add_template("popup_close", (1850, 80), 0.95)
ctx.positions["after_close"] = (70, 80)


def _hook_popup(x, y):
    if (x, y) == (1850, 80):
        ctx.visible.add("after_close")


ctx.click_hook = _hook_popup
flow = flow_from_dict({
    "name": "t_fallback_tpl",
    "defaults": {"timeout": 0.3, "poll_interval": 0.01, "retry": 0},
    "fallback": {"enabled": True, "after": 0.03, "max_times": 2,
                 "esc_max": 2, "esc_total": 2, "timeout_add": 0.2,
                 "template": "popup_close"},
    "steps": [
        {"id": "after_close", "recognize": {"type": "template", "name": "after_close"},
         "action": {"type": "none"}},
    ],
})
res = run_flow(ctx, flow)
check("目标没出现 → [兜底] 点到 popup_close (1850,80) → 再找到原目标 → done",
      res.verb is Verb.DONE and ctx.clicks == [(1850, 80)]
      and any("[兜底] 目标没出现，尝试关弹窗 → 点到 popup_close (1850,80)" in t
              for _, t in ctx.log.lines),
      f"{res.verb} {res.message} clicks={ctx.clicks} logs={log_text(ctx)}")

print("\nflow：报刊/财经弹窗（今日集市行情/财报）挡住 activity_page 与 sell_page_orders")
print("-" * 58)
_newspaper = [FakeText("财报", (100, 100, 80, 30), 0.99),
              FakeText("今日集市行情", (700, 300, 200, 34), 0.98),
              FakeText("今日新闻", (980, 300, 140, 34), 0.98),
              FakeText("明日预告", (1240, 300, 140, 34), 0.98)]
# 从 home_base.yaml 读取已合并 _common 的 interrupts（含 newspaper_popup）
_hb = load_flow(os.path.join(ROOT, "configs", "flows", "home_base.yaml"))
_common_intr = [i.to_dict() for i in _hb.interrupts]
ctx = FakeFlowCtx()
ctx.positions["activity_page"] = (900, 45)
ctx.positions["sell_page_orders"] = (100, 1000)
ctx.ocr_items = list(_newspaper)


def _hook_news(x, y):
    if (x, y) == (960, 900) and ctx.ocr_items:
        ctx.ocr_items = []
        if "activity_page" not in ctx.visible:
            ctx.visible.add("activity_page")
        else:
            ctx.visible.add("sell_page_orders")


ctx.click_hook = _hook_news


def _show_news_again(c, step):
    ctx.ocr_items = list(_newspaper)
    ctx.visible.discard("sell_page_orders")
    return True


# 报刊弹窗里可能没有 popup_close 模板（实机未裁）→ close_popup 走 OCR X/空白
ctx.positions["popup_close"] = (1850, 80)      # 但模板不 visible → 走空白
flow = flow_from_dict({
    "name": "t_newspaper",
    "defaults": {"timeout": 0.3, "poll_interval": 0.01, "retry": 0},
    "interrupts": _common_intr,
    "steps": [
        {"id": "activity", "recognize": {"type": "template", "name": "activity_page"},
         "action": {"type": "none"}},
        {"id": "again", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "show_again"}},
        {"id": "sell_orders", "recognize": {"type": "template", "name": "sell_page_orders"},
         "action": {"type": "none"}},
    ],
})
res = run_flow(ctx, flow, callbacks={"show_again": _show_news_again})
check("报刊/财经弹窗挡住 activity_page → interrupt 关掉 → 继续；再挡住 sell_page_orders → 再关掉 → done",
      res.verb is Verb.DONE and (960, 900) in ctx.clicks
      and sum(1 for _, t in ctx.log.lines if "[中断] 看到 报刊/财经弹窗" in t) == 2
      and "activity_page" in ctx.visible and "sell_page_orders" in ctx.visible,
      f"{res.verb} {res.message} clicks={ctx.clicks} logs={log_text(ctx)}")
check("newspaper 中断在 _common 中配置 max_times=10 且关键词含今日集市行情/今日新闻/明日预告/财报",
      any(i.id == "newspaper_popup" and i.max_times >= 10 for i in _hb.interrupts)
      and "今日集市行情" in open(os.path.join(ROOT, "configs", "flows", "_common.yaml"),
                                 encoding="utf-8").read()
      and "财报" in open(os.path.join(ROOT, "configs", "flows", "_common.yaml"),
                         encoding="utf-8").read(),
      "common newspaper interrupt missing")

print("\nflow：多结果 FindAll（template_all / ocr_all）+ click index/filter")
print("-" * 58)


class AllCtx(FakeFlowCtx):
    def find_all(self, name, **kw):
        return [
            SimpleNamespace(name=name, center=(100, 200), box=(90, 190, 20, 20), score=0.90),
            SimpleNamespace(name=name, center=(300, 200), box=(290, 190, 20, 20), score=0.97),
            SimpleNamespace(name=name, center=(100, 400), box=(90, 390, 20, 20), score=0.85),
        ]


ctx = AllCtx()
flow = flow_from_dict({
    "name": "t_all_tpl", "defaults": {"timeout": 0.2, "poll_interval": 0.01},
    "steps": [{"id": "multi", "recognize": {"type": "template_all", "name": "box", "max_results": 5},
               "action": {"type": "click", "index": 1}}]})
res = run_flow(ctx, flow)
check("template_all 返回全部候选（按分数排序），click index=1 点第二高分 (100,200)",
      res.verb is Verb.DONE and ctx.clicks == [(100, 200)] and "×3" in log_text(ctx),
      f"{res.verb} clicks={ctx.clicks}")

ctx = AllCtx()
flow = flow_from_dict({
    "name": "t_all_filter", "defaults": {"timeout": 0.2, "poll_interval": 0.01},
    "steps": [{"id": "multi", "recognize": {"type": "template_all", "name": "box"},
               "action": {"type": "click", "filter": {"sort": "y", "region": [0, 0, 500, 500]},
                          "index": 0}}]})
res = run_flow(ctx, flow)
check("filter sort=y → 取最上面的候选 (100,200)", res.verb is Verb.DONE and ctx.clicks == [(100, 200)],
      f"{res.verb} clicks={ctx.clicks}")

ctx = FakeFlowCtx()
ctx.ocr_items = [FakeText("领取", (100, 100, 50, 20)), FakeText("领取", (100, 300, 50, 20)),
                 FakeText("已领取", (100, 500, 50, 20))]
flow = flow_from_dict({
    "name": "t_ocr_all", "defaults": {"timeout": 0.2, "poll_interval": 0.01},
    "steps": [{"id": "rows", "recognize": {"type": "ocr_all", "keywords": ["领取"],
                                            "exclude": ["已领取"], "sort": "row"},
               "action": {"type": "click", "index": 1}}]})
res = run_flow(ctx, flow)
check("ocr_all 返回全部「领取」并排除「已领取」；按行排序取 index=1 (125,310)",
      res.verb is Verb.DONE and ctx.clicks == [(125, 310)],
      f"{res.verb} clicks={ctx.clicks}")

print("\nflow：颜色识别 ColorMatch（HSV/RGB + 占比 + 连通域多候选）")
print("-" * 58)
import numpy as np  # noqa: E402

_img = np.zeros((120, 240, 3), dtype=np.uint8)
_img[20:60, 20:70] = (0, 0, 255)     # 红块 50x40（最大）
_img[30:55, 140:170] = (0, 0, 255)   # 红块 30x25
from bso_gi.capture.frame import Frame  # noqa: E402
from bso_gi.vision.color import find_color  # noqa: E402


class ColorCtx(FakeFlowCtx):
    def __init__(self, image):
        super().__init__()
        self._image = image

    def frame(self, force=False):
        self.frames += 1
        return SimpleNamespace(image=self._image, offset=(0, 0))


_fc = find_color(Frame(image=_img), {"region": [0, 0, 240, 120], "rgb": [255, 0, 0],
                                     "tolerance": 40, "min_ratio": 0.001, "min_area": 10,
                                     "max_results": 5})
check("颜色多候选：两个红块按面积降序返回，score=区域像素占比",
      len(_fc) == 2 and _fc[0].area > _fc[1].area and _fc[0].score > 0,
      str([(m.box, round(m.score, 3)) for m in _fc]))
ctx = ColorCtx(_img)
flow = flow_from_dict({
    "name": "t_color", "defaults": {"timeout": 0.2, "poll_interval": 0.01},
    "steps": [{"id": "red", "recognize": {"type": "color", "region": [0, 0, 240, 120],
                                           "rgb": [255, 0, 0], "tolerance": 40,
                                           "min_ratio": 0.001, "min_area": 10},
               "action": {"type": "click", "index": 1}}]})
res = run_flow(ctx, flow)
check("color 识别多块后 click index=1 点较小红块中心 (155,42)",
      res.verb is Verb.DONE and ctx.clicks == [(155, 42)],
      f"{res.verb} clicks={ctx.clicks} logs={log_text(ctx)[-300:]}")
_hsv = np.zeros((60, 60, 3), dtype=np.uint8)
_hsv[10:40, 10:40] = (0, 255, 0)  # BGR 绿
check("color HSV 模式命中绿色块（min_ratio 过滤）",
      len(find_color(Frame(image=_hsv), {"region": [0, 0, 60, 60], "hsv_min": [35, 70, 90],
                                         "hsv_max": [95, 255, 255], "min_ratio": 0.01,
                                         "min_area": 5})) == 1)
try:
    import cv2 as _cv2
    from bso_gi.tasks.builtin.activity_daily import milestone_box_lit, milestone_color_points
    _rf = os.path.join(ROOT, "logs", "rec", "v2", "f_0.png")
    _rimg = _cv2.imread(_rf) if os.path.exists(_rf) else None
    if _rimg is not None:
        _lit = [k for k, (x, y) in {"20": (800, 1015), "40": (1016, 1015), "60": (1234, 1015),
                                     "80": (1439, 1015), "100": (1637, 1015)}.items()
                if milestone_box_lit(_rimg, x, y)]
        _cpts = milestone_color_points(_rimg)
        check("真实帧(v2/f_0)颜色识别能给出亮块候选（多结果）",
              bool(_lit) and len(_cpts) >= 1,
              f"lit={_lit} color_pts={_cpts[:3]}")
        _near_lit = all(any(abs(c[1] - x) <= 45 and abs(c[2] - y) <= 45 for c in _cpts)
                        for label in _lit
                        for x, y in [{"20": (800, 1015), "40": (1016, 1015),
                                      "60": (1234, 1015), "80": (1439, 1015),
                                      "100": (1637, 1015)}[label]])
        check("真实帧(v2/f_0)亮块候选与 OCR 40/60 盒位置对齐（≈±45px）",
              bool(_lit) and _near_lit, f"lit={_lit} color_pts={_cpts[:4]}")
    # 颜色双保险/难度选中态辅助函数
    from bso_gi.tasks.builtin.activity_daily import claim_button_claimed_color
    from bso_gi.tasks.builtin.commission_activity import CommissionActivityTask
    _gray = np.full((120, 240, 3), 150, dtype=np.uint8)
    _gray[50:70, 100:140] = (60, 220, 60)   # 绿勾
    check("已领取行颜色双保险：灰底+绿勾命中，白底不命中",
          claim_button_claimed_color(_gray, 120, 60)
          and not claim_button_claimed_color(np.full((120, 240, 3), 255, dtype=np.uint8), 120, 60))
    _dark = np.zeros((120, 240, 3), dtype=np.uint8)
    _litimg = np.zeros((120, 240, 3), dtype=np.uint8)
    _litimg[30:90, 80:160] = (80, 200, 240)
    check("难度选中态颜色：高亮块判定选中，暗块判定未选中",
          CommissionActivityTask.difficulty_selected_color(_litimg, 960, 540)
          and not CommissionActivityTask.difficulty_selected_color(_dark, 960, 540))
except Exception as _e:  # noqa: BLE001
    check("真实帧颜色回放检查", False, str(_e))

print("\nflow：skip_if 条件跳过（收获箱空空如也 → 不点击等待，直接跳种子管理）")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.ocr_items = [FakeText("收获箱空空如也，暂时还没有产物哦", (500, 300, 400, 30))]
flow = flow_from_dict({
    "name": "t_skip", "defaults": {"timeout": 0.2, "poll_interval": 0.01},
    "steps": [
        {"id": "collect", "recognize": {"type": "ocr_text", "keywords": ["一键收取"]},
         "action": {"type": "click"},
         "skip_if": {"type": "ocr_text", "keywords": ["收获箱空空如也"], "min_conf": 0.3},
         "skip_to": "seed_manage"},
        {"id": "collect_popup", "recognize": {"type": "ocr_text", "keywords": ["获得"]},
         "action": {"type": "click"}},
        {"id": "seed_manage", "recognize": {"type": "always"}, "action": {"type": "none"}},
    ]})
res = run_flow(ctx, flow)
check("命中 skip_if → 不点击 collect/collect_popup，直接执行 seed_manage → done",
      res.verb is Verb.DONE and ctx.clicks == []
      and any("[跳过] 步骤 collect" in t for _, t in ctx.log.lines),
      f"{res.verb} clicks={ctx.clicks} logs={log_text(ctx)[-400:]}")

print("\nflow：取消（cancel）/ 复用 TaskContext 状态")
print("-" * 58)
print("-" * 58)
ctx = FakeFlowCtx()
ctx.on_sleep = lambda s: setattr(ctx, "stop", True)
flow = flow_from_dict({"name": "t_cancel", "defaults": {"timeout": 0.3, "poll_interval": 0.02},
                       "steps": [{"id": "wait_forever",
                                  "recognize": {"type": "template", "name": "absent"},
                                  "action": {"type": "click"}}]})
res = run_flow(ctx, flow)
check("取消 → defer + reason=cancelled + 文案被中断",
      res.verb is Verb.DEFER and res.reason == "cancelled" and "被中断" in res.message,
      f"{res.verb} {res.reason} {res.message}")
check("取消后没有点击", ctx.clicks == [])
check("日志有 [流] 中断", log_has(ctx, "[流] 中断"), log_text(ctx))

print("\nflow：YAML 加载（文本 / 文件 / 目录）")
print("-" * 58)
yaml_text = """
name: yaml_demo
description: 加载测试
done_message: yaml 流程完成
defaults: {timeout: 0.05, poll_interval: 0.01, retry: 0}
steps:
  - id: see
    recognize: {type: ocr_text, keywords: ["开始旅程"], region: [0, 0, 400, 200], min_conf: 0.5}
    action: {type: none}
    stats_key: 看见开始
  - id: click_ok
    recognize: {type: template, name: ok_btn, threshold: 0.85}
    action: {type: click}
    expect: {type: template, name: next_btn, threshold: 0.85}
    stats_key: 点确认
"""
flow = load_flow_text(yaml_text, source="<test>")
check("load_flow_text：name/steps/defaults/done_message 正确",
      isinstance(flow, Flow) and flow.name == "yaml_demo" and len(flow.steps) == 2
      and flow.steps[0].recognize["type"] == "ocr_text"
      and flow.steps[1].stats_key == "点确认" and flow.defaults["timeout"] == 0.05,
      repr(flow))
ctx = FakeFlowCtx()
ctx.ocr_items = [FakeText("开始旅程", (200, 300, 120, 30), 0.95)]
ctx.add_template("ok_btn", (50, 60), 0.9)
ctx.add_template("next_btn", (70, 80), 0.9)
res = run_flow(ctx, flow)
check("YAML 流程运行 done，stats_key 记录 ✓",
      res.verb is Verb.DONE and res.message == "yaml 流程完成"
      and res.stats.get("看见开始") == "✓" and res.stats.get("点确认") == "✓",
      f"{res.verb} {res.message} {res.stats}")
check("YAML 命中 OCR 文字框后下一步点模板中心",
      ctx.clicks == [(50, 60)], str(ctx.clicks))

flows_dir = os.path.join(ROOT, "configs", "flows")
sample = load_flow(os.path.join(flows_dir, "home_base.yaml"))
all_flows = load_flows_dir(flows_dir)
check("configs/flows/home_base.yaml 可加载并登记在目录里",
      sample.name == "home_base" and "home_base" in all_flows and len(sample.steps) >= 10,
      f"{sample.name} {len(sample.steps)}")
for _fn, _name in (("activity_daily.yaml", "activity_daily"),
                   ("commission_activity.yaml", "commission_activity"),
                   ("claim_rewards.yaml", "claim_rewards"),
                   ("order_board.yaml", "order_board")):
    _fl = all_flows.get(_name)
    check(f"configs/flows/{_fn} 可加载（步骤识别/动作齐全）",
          _fl is not None and all(s.recognize and s.action for s in _fl.steps),
          f"{_name}: {None if _fl is None else len(_fl.steps)}")
check("home_base YAML 每步有 recognize/action，关键点击步有 expect 确认",
      all(s.recognize and s.action for s in sample.steps)
      and all(s.expect is not None for s in sample.steps if s.id in (
          "enter_hub", "basket1", "basket2", "sell", "sell_orders", "farm", "collect",
          "seed_manage", "seed_add", "seed_close")),
      str([(s.id, s.expect is not None) for s in sample.steps]))
check("home_base YAML 不含坐标兜底常量（流程里没有 point/fallback/坐标字段）",
      "fallback" not in open(os.path.join(flows_dir, "home_base.yaml"), encoding="utf-8").read().lower()
      and "point" not in open(os.path.join(flows_dir, "home_base.yaml"), encoding="utf-8").read().lower())
_common_ids = [i.id for i in sample.interrupts]
check("_common.yaml 自动合并：所有流程带 interrupts（家园等级提升/奖励弹窗/月卡）",
      all(x in _common_ids for x in ("home_level_up", "reward_popup", "monthly_card"))
      and all("reward_popup" in [i.id for i in f.interrupts] for f in all_flows.values()),
      str({k: [i.id for i in v.interrupts] for k, v in all_flows.items()}))
check("_common.yaml 自动合并：不默认乱点/乱 ESC（nudge、fallback 关闭）+ blank_point=(960,900)",
      (not sample.nudge.get("enabled")) and (not sample.fallback.get("enabled"))
      and tuple(sample.blank_point) == (960, 900), f"{sample.nudge} {sample.fallback} {sample.blank_point}")
check("_common 通用兜底不再默认点 popup_close（避免误关页面右上角 X）",
      not sample.fallback.get("template"), str(sample.fallback))

print("\nflow：识别结果钩子（Overlay 识别框数据）")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.add_template("hook_src", (12, 34), 0.95)
_records = []
ctx.on_recognition = _records.append
flow = flow_from_dict({"name": "t_hook", "defaults": {"timeout": 0.2, "poll_interval": 0.01},
                       "steps": [{"id": "hook", "recognize": {"type": "template", "name": "hook_src"},
                                  "action": {"type": "none"}}]})
res = run_flow(ctx, flow)
check("recognize 命中时发布识别钩子（flow/step/phase/center/score）",
      res.verb is Verb.DONE and _records and _records[0].get("flow") == "t_hook"
      and _records[0].get("phase") == "recognize" and tuple(_records[0].get("center")) == (12, 34),
      str(_records[:2]))

print("\nflow：home_base 样板流程等价性（全部走模板/OCR + 回调）")
print("-" * 58)
ctx = FakeFlowCtx()
for _name, _xy in {
    "home_hub_title": (100, 45),
    "home_hub_basket_buildings": (385, 730),
    "home_hub_basket_ranch": (1675, 870),
    "harvest_popup_close": (1815, 230),
    "home_hub_sell": (305, 850),
    "sell_page_title": (120, 48),
    "sell_page_orders": (100, 1000),
    "order_board_title": (160, 40),
    "home_hub_farm": (1293, 985),
    "home_collect_all": (1385, 930),
    "home_seed_manage": (1595, 950),
    "home_seed_add": (1699, 973),
}.items():
    ctx.add_template(_name, _xy, 0.95)
calls = []


def cb_goto_hub(c, step):
    calls.append("goto_hub")
    return True


def cb_order_board(c, step):
    calls.append("order_board")
    return TaskResult.done("订单看板没有「材料不足」的订单")


res = run_flow(ctx, sample, callbacks={"goto_hub": cb_goto_hub,
                                      "order_board_and_back": cb_order_board})
check("样板流程 done / 文案=家园基础流程完成",
      res.verb is Verb.DONE and res.message == "家园基础流程完成",
      f"{res.verb} {res.message}")
expected_stats = {
    "家园中枢": "✓", "篮1": "✓", "篮2": "✓", "货品出售": "✓",
    "订单看板": "订单看板没有「材料不足」的订单", "耕作小屋": "✓",
    "一键收取": "✓", "种子管理": "✓", "一键添加": "✓",
}
check("样板流程 stats 与旧任务字段等价（各步 ✓；订单看板保留子任务文案）",
      all(res.stats.get(k) == v for k, v in expected_stats.items()),
      str(res.stats))
expected_clicks = [
    (385, 730), (1815, 230), (1675, 870), (1815, 230),
    (305, 850), (100, 1000), (1293, 985), (1385, 930),
    (1815, 230), (1595, 950), (1699, 973),
]
check("每次点击都来自识别中心（篮1/弹窗/篮2/出售/订单看板/耕作/收取/种子管理/一键添加）",
      ctx.clicks == expected_clicks, f"{ctx.clicks} != {expected_clicks}")
check("回调按顺序调用：goto_hub → order_board",
      calls == ["goto_hub", "order_board"], str(calls))
check("最后关种子仓库 = escape(VK 27)，没有其它坐标兜底点击",
      ("press", 27) in ctx.input.events and not any(
          n in ctx.clicks for n in [(93, 1038), (578, 1006), (970, 500)]),
      f"events={ctx.input.events} clicks={ctx.clicks}")
check("日志有 [流] 命中 / [确认] / [流] 完成",
      log_has(ctx, "[流] 命中 basket1") and log_has(ctx, "[确认] 点basket1 → 看到")
      and log_has(ctx, "[确认] 点sell_orders → 看到模板 order_board_title")
      and log_has(ctx, "[流] 完成 home_base"), log_text(ctx)[-2000:])

print("\nflow：home_base 被「家园等级提升」挡住 → interrupts 关掉后继续")
print("-" * 58)
ctx = FakeFlowCtx()
for _name, _xy in {
    "home_hub_basket_buildings": (385, 730),
    "home_hub_basket_ranch": (1675, 870),
    "harvest_popup_close": (1815, 230),
    "home_hub_sell": (305, 850),
    "sell_page_title": (120, 48),
    "sell_page_orders": (100, 1000),
    "order_board_title": (160, 40),
    "home_hub_farm": (1293, 985),
    "home_collect_all": (1385, 930),
    "home_seed_manage": (1595, 950),
    "home_seed_add": (1699, 973),
}.items():
    ctx.add_template(_name, _xy, 0.95)
ctx.add_template("home_hub_title", (100, 45), 0.95, visible=False)   # 被弹窗挡住
ctx.ocr_items = [FakeText("家园等级提升", (700, 300, 300, 40), 0.99),
                 FakeText("当前等级无新增效果", (700, 360, 360, 30), 0.95)]
_levelup_cleared = {"done": False}


def _hook_home(x, y):
    if (x, y) == (960, 900) and not _levelup_cleared["done"]:
        _levelup_cleared["done"] = True
        ctx.ocr_items = []
        ctx.visible.add("home_hub_title")


ctx.click_hook = _hook_home
res = run_flow(ctx, sample, callbacks={"goto_hub": lambda c, s: True,
                                      "order_board_and_back": lambda c, s: TaskResult.done("ok")})
check("家园等级提升弹窗被 [中断] 点空白关闭 → 继续原流程到 done",
      res.verb is Verb.DONE and (960, 900) in ctx.clicks and _levelup_cleared["done"],
      f"{res.verb} {res.message} clicks={ctx.clicks[:5]}")
check("日志含 [中断] 看到 家园等级提升 → 点空白处关闭",
      any("[中断] 看到 家园等级提升 → 点空白处关闭" in t for _, t in ctx.log.lines),
      log_text(ctx)[:1500])

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
