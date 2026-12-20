"""测试：声明式流程引擎 bso_gi.flow（识别 / 动作 / 确认 / 分支 / 重试 / 可选 / 取消 / YAML / 样板）。

用法：python tests/test_flow.py
"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

import cv2
import numpy as np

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


# 合成画面（1920x1080）：在测试自己画的位置放目标，点击必须来自这些位置的识别结果
SCENE_W, SCENE_H = 1920, 1080
CLOSE_X_POS = (1500, 280)          # 深色圆底 + 白叉（弹窗关闭 X）
BASKET1_POS = (385, 730)           # 篮 1
BASKET2_POS = (1675, 870)          # 篮 2
FAR_BRIGHT_POS = (1000, 500)       # 远离篮子的亮块（near/max_dist 必须挡掉）
MENU_ENVELOPE_POS = (306, 112)     # 菜单图标行里的信封
MENU_ENVELOPE_REGION = (200, 75, 420, 80)
SEED_GRID_REGION = (494, 386, 935, 306)   # 种子仓库 2x6 格子（点一键添加后变化）


def make_scene(*, close_x=True, brights=(BASKET1_POS, BASKET2_POS, FAR_BRIGHT_POS),
               envelope=True, base=100):
    """合成画面：灰底 + 可选的 深色圆底白叉 / 亮色块 / 信封图标。"""
    img = np.full((SCENE_H, SCENE_W, 3), base, np.uint8)
    if envelope:
        cx, cy = MENU_ENVELOPE_POS
        x0, y0, w, h = cx - 16, cy - 12, 32, 24
        white = (245, 245, 245)
        cv2.rectangle(img, (x0, y0), (x0 + w - 1, y0 + h - 1), white, 3)
        cv2.fillPoly(img, [np.array([[x0, y0], [x0 + w - 1, y0],
                                     [x0 + w // 2, y0 + 14]], np.int32)], white)
    if close_x:
        cx, cy = CLOSE_X_POS
        cv2.circle(img, (cx, cy), 24, (60, 60, 60), -1)
        for dx, dy in ((-16, -16), (16, -16), (-16, 16), (16, 16)):
            cv2.line(img, (cx, cy), (cx + dx, cy + dy), (250, 250, 250), 2)
    for bx, by in brights:
        cv2.circle(img, (bx, by), 16, (40, 200, 235), -1)
    return img


FLOW_IMAGE = make_scene()


def is_blank_click(ctx, x, y):
    """点到的是合成画面里一块均匀灰底（空白处），不是任何画出来的目标。"""
    img = ctx.image
    h, w = img.shape[:2]
    x0, y0 = max(0, int(x) - 10), max(0, int(y) - 10)
    patch = img[y0:min(h, y0 + 20), x0:min(w, x0 + 20), :3]
    if patch.size == 0:
        return False
    if float(patch.astype("float32").std()) != 0.0:
        return False
    for pos, r in ((CLOSE_X_POS, 30), (BASKET1_POS, 20), (BASKET2_POS, 20),
                   (FAR_BRIGHT_POS, 20), (MENU_ENVELOPE_POS, 25)):
        if abs(int(x) - pos[0]) <= r and abs(int(y) - pos[1]) <= r:
            return False
    return True


class FakeFlowCtx:
    """流程引擎测试用假 ctx：合成画面 / 模板可见集合 / OCR 文本 / 状态 / 输入记录。"""

    def __init__(self, image=None):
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
        self.bad_clicks = []
        self.image = FLOW_IMAGE.copy() if image is None else np.array(image, copy=True)

    def set_image(self, image):
        self.image = np.array(image, copy=True)

    def add_template(self, name, center=(100, 100), score=0.95, visible=True):
        self.positions[name] = tuple(center)
        if visible:
            self.visible.add(name)

    def frame(self, force=False):
        self.frames += 1
        return SimpleNamespace(force=force, image=self.image, offset=(0, 0))

    def grab_or_none(self):
        return SimpleNamespace(image=self.image, offset=(0, 0))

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
    if is_blank_click(ctx, x, y):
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
      res.verb is Verb.DONE and any(is_blank_click(ctx, x, y) for x, y in ctx.clicks)
      and "home_hub_title" in ctx.visible,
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
    if any(it.text == "获得" and it.x <= x <= it.x + it.w and it.y <= y <= it.y + it.h
           for it in ctx.ocr_items):
        ctx.ocr_items = [it for it in ctx.ocr_items if it.text != "获得"]
    elif is_blank_click(ctx, x, y):
        ctx.ocr_items = [it for it in ctx.ocr_items if it.text != "家园等级提升"]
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
check("两个弹窗依次被处理（空白处 + OCR 文字中心 900,245）→ 原目标出现",
      res.verb is Verb.DONE
      and any(is_blank_click(ctx, x, y) for x, y in ctx.clicks)
      and (900, 245) in ctx.clicks,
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

print("\nflow：奖励弹窗中断（reward_popup_close）——有「点击下方空白处关闭」点提示文字，不按 ESC")
print("-" * 58)
ctx = FakeFlowCtx()
ctx.ocr_items = [FakeText("点击下方空白处关闭", (820, 560, 240, 30), 0.99)]
ctx.positions["target_after_popup"] = (900, 300)


def _hook_hint(x, y):
    if (x, y) == (940, 575):
        ctx.ocr_items = []
        ctx.visible.add("target_after_popup")


ctx.click_hook = _hook_hint
flow = flow_from_dict({
    "name": "t_reward_popup_hint",
    "defaults": {"timeout": 0.3, "poll_interval": 0.01, "retry": 0},
    "interrupts": [{"when": {"type": "ocr_text", "keywords": ["点击下方空白处关闭", "恭喜获得"]},
                     "then": {"type": "reward_popup_close"}, "max_times": 5, "log": "奖励弹窗"}],
    "steps": [{"id": "target", "recognize": {"type": "template", "name": "target_after_popup"},
               "action": {"type": "none"}}],
})
res = run_flow(ctx, flow)
check("奖励弹窗有提示文字 → 点提示文字中心 (940,575) 关闭（不按 ESC）→ 原目标出现 → done",
      res.verb is Verb.DONE and ctx.clicks.count((940, 575)) == 1
      and not any(e[0] == "press" for e in ctx.input.events)
      and any("奖励弹窗：点提示文字「点击下方空白处关闭」(940,575) 关闭（不按 ESC）" in t
              for _, t in ctx.log.lines)
      and any("[确认] 奖励弹窗已关闭（点提示文字" in t for _, t in ctx.log.lines),
      f"{res.verb} {res.message} clicks={ctx.clicks} events={ctx.input.events}")

print("\nflow：奖励弹窗中断——没有提示文字/关闭 X → 确认是弹窗后只按 1 次 ESC，抓新帧确认消失")
ctx = FakeFlowCtx(image=make_scene(close_x=False, brights=(), envelope=False))
ctx.ocr_items = [FakeText("恭喜获得", (800, 200, 200, 50), 0.99)]
ctx.positions["target_after_popup"] = (900, 300)


def _hook_esc(vk, hold):
    if vk == 27 and ctx.ocr_items:
        ctx.ocr_items = []
        ctx.visible.add("target_after_popup")


ctx.input.on_key = _hook_esc
flow = flow_from_dict({
    "name": "t_reward_popup_esc",
    "defaults": {"timeout": 0.3, "poll_interval": 0.01, "retry": 0},
    "interrupts": [{"when": {"type": "ocr_text", "keywords": ["点击下方空白处关闭", "恭喜获得"]},
                     "then": {"type": "reward_popup_close"}, "max_times": 5, "log": "奖励弹窗"}],
    "steps": [{"id": "target", "recognize": {"type": "template", "name": "target_after_popup"},
               "action": {"type": "none"}}],
})
res = run_flow(ctx, flow)
_presses = [e for e in ctx.input.events if e[0] == "press"]
check("没有提示文字/关闭 X → 确认当前画面是弹窗后只按 1 次 ESC，新帧确认弹窗消失（不连按两次）→ done",
      res.verb is Verb.DONE and len(_presses) == 1 and _presses[0][1] == 27
      and any("确认当前画面是弹窗后按 1 次 ESC" in t for _, t in ctx.log.lines)
      and any("[确认] 奖励弹窗已关闭（ESC 后抓新帧确认弹窗消失，只按 1 次）" in t
              for _, t in ctx.log.lines)
      and not any("[未确认] 按 1 次 ESC 后奖励弹窗仍在" in t for _, t in ctx.log.lines),
      f"{res.verb} presses={_presses} logs={log_text(ctx)[-500:]}")

print("\nflow：奖励弹窗 ESC 没关掉 → 本轮不再按（限 1 次/轮），下一轮重新抓帧确认后才再按")
ctx = FakeFlowCtx(image=make_scene(close_x=False, brights=(), envelope=False))
ctx.ocr_items = [FakeText("恭喜获得", (800, 200, 200, 50), 0.99)]
ctx.positions["target_after_popup"] = (900, 300)
_esc_state = {"n": 0}


def _hook_esc2(vk, hold):
    if vk == 27 and ctx.ocr_items:
        _esc_state["n"] += 1
        if _esc_state["n"] >= 2:      # 第 1 次 ESC 没生效（弹窗还在），第 2 次才关掉
            ctx.ocr_items = []
            ctx.visible.add("target_after_popup")


ctx.input.on_key = _hook_esc2
flow = flow_from_dict({
    "name": "t_reward_popup_esc_retry",
    "defaults": {"timeout": 0.3, "poll_interval": 0.01, "retry": 0},
    "interrupts": [{"when": {"type": "ocr_text", "keywords": ["点击下方空白处关闭", "恭喜获得"]},
                     "then": {"type": "reward_popup_close"}, "max_times": 5, "log": "奖励弹窗"}],
    "steps": [{"id": "target", "recognize": {"type": "template", "name": "target_after_popup"},
               "action": {"type": "none"}}],
})
res = run_flow(ctx, flow)
_presses = [e for e in ctx.input.events if e[0] == "press"]
check("ESC 第 1 次没关掉 → 本轮不再按（日志『本轮不再按（不连按）』）；下一轮重新确认后第 2 次 ESC 才关掉 → done",
      res.verb is Verb.DONE and len(_presses) == 2
      and any("[未确认] 按 1 次 ESC 后奖励弹窗仍在 → 本轮不再按（不连按）" in t for _, t in ctx.log.lines)
      and any("[中断] 处理后画面仍有该弹窗 → 本轮不连按" in t for _, t in ctx.log.lines)
      and sum(1 for _, t in ctx.log.lines
              if "确认当前画面是弹窗后按 1 次 ESC" in t) == 2
      and any("[确认] 奖励弹窗已关闭（ESC 后抓新帧确认弹窗消失，只按 1 次）" in t
              for _, t in ctx.log.lines),
      f"{res.verb} presses={_presses} logs={log_text(ctx)[-700:]}")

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
check("expect 超时 → [轻推] 点当前画面的空白处 → 看到 target → 流程 done",
      res.verb is Verb.DONE and len(ctx.clicks) == 2 and ctx.clicks[0] == (10, 20)
      and is_blank_click(ctx, *ctx.clicks[1])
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
    if is_blank_click(ctx, x, y) and ctx.ocr_items:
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
      res.verb is Verb.DONE
      and sum(1 for x, y in ctx.clicks if is_blank_click(ctx, x, y)) == 2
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
    _pts_ref = {"20": (796, 993), "40": (1016, 993), "60": (1216, 993),
                "80": (1426, 993), "100": (1638, 993)}
    _bp = os.path.join(ROOT, "logs", "b_act_after1.png")
    if os.path.exists(_bp):
        _bimg = _cv2.imread(_bp)
        _lit = [k for k, (x, y) in _pts_ref.items() if milestone_box_lit(_bimg, x, y)]
        check("真实帧 b_act_after1（日常页 20 盒可领取高亮+红!）：只有 20 盒亮；40..100 不亮",
              _lit == ["20"], f"lit={_lit}")
        _cpts = milestone_color_points(_bimg)
        check("真实帧 b_act_after1：颜色探针只给可领取盒候选（20 盒附近）",
              any(abs(c[1] - 796) <= 45 and abs(c[2] - 993) <= 50 for c in _cpts)
              and all(abs(c[1] - 796) <= 60 for c in _cpts), f"cps={_cpts[:4]}")
    _wp = os.path.join(ROOT, "logs", "real", "activity_weekly_claimed.png")
    if os.path.exists(_wp):
        _wimg = _cv2.imread(_wp)
        _wlit = [k for k, (x, y) in _pts_ref.items() if milestone_box_lit(_wimg, x, y)]
        check("真实帧 activity_weekly_claimed（周常页 100 盒可领取高亮+红!）：只有 100 盒亮",
              _wlit == ["100"], f"lit={_wlit}")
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


def _kw_flat(spec):
    """把识别规格（含 any/all）里的 OCR keywords 摊平。"""
    if not isinstance(spec, dict):
        return []
    out = [str(k) for k in (spec.get("keywords") or [])]
    for sub in spec.get("of") or []:
        out += _kw_flat(sub)
    return out


def _has_tpl(spec):
    if not isinstance(spec, dict):
        return False
    if str(spec.get("type") or "") in ("template", "template_all"):
        return True
    return any(_has_tpl(sub) for sub in spec.get("of") or [])


def _has_type(spec, typ):
    if not isinstance(spec, dict):
        return False
    if str(spec.get("type") or "") == typ:
        return True
    return any(_has_type(sub, typ) for sub in spec.get("of") or [])


_by_id = {s.id: s for s in sample.steps}
check("home_base YAML：等待超时都在 25–40s（切页/确认给足等待）",
      all(25.0 <= float(s.timeout) <= 40.0 for s in sample.steps if s.timeout is not None)
      and all(25.0 <= float(s.timeout) <= 40.0 for s in sample.steps),
      str([(s.id, s.timeout) for s in sample.steps]))
check("home_base YAML：点击篮子/出售/看板的 expect 不含当前页也有的词（不自证）",
      not any(k in _kw_flat(_by_id["basket1"].expect) for k in ("家园中枢", "家园中", "篮子"))
      and not any(k in _kw_flat(_by_id["basket2"].expect) for k in ("家园中枢", "家园中", "篮子"))
      and "货品出售" not in _kw_flat(_by_id["sell"].expect)
      and "订单看板" not in _kw_flat(_by_id["sell_orders"].expect)
      and "家园中枢" not in _kw_flat(_by_id["seed_close"].expect),
      str({i: _kw_flat(_by_id[i].expect) for i in ("basket1", "sell", "sell_orders", "seed_close")}))
check("home_base YAML：seed_add 走回调按 OCR 确认（不用 frame_diff 等 25s；expect 是种子仓库页面锚点）",
      str((_by_id["seed_add"].action or {}).get("type")) == "call"
      and str((_by_id["seed_add"].action or {}).get("name")) == "seed_add"
      and not _has_type(_by_id["seed_add"].expect, "frame_diff")
      and any(k in _kw_flat(_by_id["seed_add"].expect) for k in ("种子仓库", "优先播种高星种子"))
      and all(str((s.expect or {}).get("type")) != "always" for s in sample.steps)
      and str(_by_id["seed_close"].recognize.get("type")) != "always",
      str(_by_id["seed_add"].action) + " " + str(_by_id["seed_add"].expect))
check("home_base YAML：模板恢复为并列候选（识别/确认里都有 type: template）",
      sum(1 for s in sample.steps if _has_tpl(s.recognize)) >= 8
      and any(_has_tpl(s.expect) for s in sample.steps)
      and sum(1 for s in sample.steps if _has_type(s.recognize, "shape")) >= 2,
      str([(s.id, _has_tpl(s.recognize), _has_tpl(s.expect)) for s in sample.steps]))
_beta_flow_names = {
    "home_planting", "home_watering", "home_processing", "home_dining",
    "weekly_tasks", "abyss_shade", "star_atlas", "achievements",
    "daily_checkin", "monthly_card", "event_checkin", "exploration_collect",
    "dungeon_event", "shop_economy", "character_growth", "social_association",
}
check("各 flow 模板恢复为并列候选（home/claim/activity/order/commission 都含 template）",
      all(any(_has_tpl(s.recognize) or _has_tpl(s.expect) for s in f.steps)
          for name, f in all_flows.items()
          if name != "menu_roundtrip" and name not in _beta_flow_names),
      str({name: sum(1 for s in f.steps if _has_tpl(s.recognize) or _has_tpl(s.expect))
           for name, f in all_flows.items()}))
_rp = next(i for i in sample.interrupts if i.id == "reward_popup")
check("_common reward_popup 的 ESC 限次（≤5）", _rp.max_times <= 5, str(_rp.max_times))
check("_common reward_popup 中断改用 reward_popup_close（点提示文字/关闭 X/确认后才 1 次 ESC），不是直接 key escape",
      str((getattr(_rp, "then", {}) or {}).get("type")) == "reward_popup_close"
      and str((getattr(_rp, "then", {}) or {}).get("name", "")) != "escape",
      str(getattr(_rp, "then", None)))
check("home_base YAML：sell_orders 走 click_tab（点文字上方/旁边图标；≤2s 短确认、最多 3 次、不干等 expect）",
      str((_by_id["sell_orders"].action or {}).get("type")) == "click_tab"
      and float(_by_id["sell_orders"].action.get("verify_timeout", 9)) <= 2.0
      and int(_by_id["sell_orders"].action.get("max_clicks", 0)) == 3
      and _by_id["sell_orders"].retry == 0,
      str(_by_id["sell_orders"].action))
check("home_base YAML：order_board 步骤 optional=true（订单看板失败不阻断后续耕作小屋/种子步骤）",
      getattr(_by_id["order_board"], "optional", False) is True,
      str(getattr(_by_id["order_board"], "optional", None)))
check("home_base YAML：close_popup 参数到位（出现后等 1.0–1.5s 再点、点后 OCR 连续≥2 次确认、不靠整帧静止）",
      all(1.0 <= float((s.action or {}).get("min_age", 0)) <= 1.5
          and float((s.action or {}).get("after_hold", 0)) >= 1.0
          and int((s.action or {}).get("confirm_need", 0)) >= 2
          and float((s.action or {}).get("poll", 0)) >= 0.3
          and "stable_diff" not in (s.action or {})
          for s in sample.steps if (s.action or {}).get("type") == "close_popup")
      and sum(1 for s in sample.steps if (s.action or {}).get("type") == "close_popup") >= 3,
      str([(s.id, s.action.get("min_age"), s.action.get("after_hold"))
           for s in sample.steps if (s.action or {}).get("type") == "close_popup"]))
_common_ids = [i.id for i in sample.interrupts]
check("_common.yaml 自动合并：所有流程带 interrupts（家园等级提升/奖励弹窗/月卡）",
      all(x in _common_ids for x in ("home_level_up", "reward_popup", "monthly_card"))
      and all("reward_popup" in [i.id for i in f.interrupts] for f in all_flows.values()),
      str({k: [i.id for i in v.interrupts] for k, v in all_flows.items()}))
check("_common.yaml 自动合并：不默认乱点/乱 ESC（nudge、fallback 关闭）+ blank_point=(960,900)",
      (not sample.nudge.get("enabled")) and (not sample.fallback.get("enabled"))
      and sample.blank_point is None, f"{sample.nudge} {sample.fallback} {sample.blank_point}")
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


print("\nflow：形状识别（合成画面）——深色圆底白叉 / 篮附近亮块 + near+max_dist / 信封")
print("-" * 58)

# 1) 篮附近亮块：near + max_dist 只命中篮中心附近的亮块；远处亮块不选
ctx = FakeFlowCtx(image=make_scene(close_x=False, envelope=False,
                                   brights=(BASKET1_POS, FAR_BRIGHT_POS)))
flow = flow_from_dict({
    "name": "t_shape_bright",
    "defaults": {"timeout": 0.1, "poll_interval": 0.01},
    "steps": [{"id": "basket1", "recognize": {"type": "shape", "kind": "bright",
                                               "near": list(BASKET1_POS), "max_dist": 120},
               "action": {"type": "click"}}],
})
res = run_flow(ctx, flow)
check("形状亮块 + near/max_dist：命中篮 1 附近亮块 (385,730)，不选 120px 外的亮块",
      res.verb is Verb.DONE and ctx.clicks == [BASKET1_POS],
      f"{res.verb} {res.message} clicks={ctx.clicks}")

ctx = FakeFlowCtx(image=make_scene(close_x=False, envelope=False, brights=(FAR_BRIGHT_POS,)))
res = run_flow(ctx, flow)
check("近处没有亮块（只有 120px 外的）→ 不盲点、defer",
      res.verb is Verb.DEFER and ctx.clicks == [], f"{res.verb} {res.message} clicks={ctx.clicks}")

# 2) click_shape 动作（home_base 流程用）：点 near 结果中心
ctx = FakeFlowCtx(image=make_scene(close_x=False, envelope=False, brights=(BASKET2_POS,)))
flow = flow_from_dict({
    "name": "t_click_shape", "defaults": {"timeout": 0.1, "poll_interval": 0.01},
    "steps": [{"id": "b2", "recognize": {"type": "always"},
               "action": {"type": "click_shape", "kind": "bright",
                          "near": list(BASKET2_POS), "max_dist": 120}}],
})
res = run_flow(ctx, flow)
check("click_shape kind=bright：点击 near 结果中心 (1675,870)",
      res.verb is Verb.DONE and ctx.clicks == [BASKET2_POS],
      f"{res.verb} {res.message} clicks={ctx.clicks}")

# 3) 深色圆底白叉：close_popup 命中并点击 X 中心；没有 X 时不盲点
flow = flow_from_dict({
    "name": "t_close_popup", "defaults": {"timeout": 0.1, "poll_interval": 0.01},
    "steps": [{"id": "close", "recognize": {"type": "always"},
               "action": {"type": "close_popup"}}],
})
ctx = FakeFlowCtx(image=make_scene(close_x=True, brights=(), envelope=False))
res = run_flow(ctx, flow)
check("close_popup：形状 find_close_x 命中合成 X (1500,280) → 点击",
      res.verb is Verb.DONE and ctx.clicks == [CLOSE_X_POS],
      f"{res.verb} {res.message} clicks={ctx.clicks}")

ctx = FakeFlowCtx(image=make_scene(close_x=False, brights=(), envelope=False))
res = run_flow(ctx, flow)
check("画面没有关闭 X（模板/形状/OCR 都没命中）→ 不盲点、defer",
      res.verb is Verb.DEFER and ctx.clicks == [], f"{res.verb} {res.message} clicks={ctx.clicks}")

# 4) 信封：菜单图标行 (200,75,420,80) 内 find_envelope 命中 → 点击中心；没有信封不点
flow = flow_from_dict({
    "name": "t_envelope", "defaults": {"timeout": 0.1, "poll_interval": 0.01},
    "steps": [{"id": "mail",
               "recognize": {"type": "shape", "kind": "envelope",
                             "region": list(MENU_ENVELOPE_REGION)},
               "action": {"type": "click"}}],
})
ctx = FakeFlowCtx(image=make_scene(close_x=False, brights=(), envelope=True))
res = run_flow(ctx, flow)
check("形状信封（region 菜单图标行）：命中 (306,112) → 点击",
      res.verb is Verb.DONE and ctx.clicks == [MENU_ENVELOPE_POS],
      f"{res.verb} {res.message} clicks={ctx.clicks}")

ctx = FakeFlowCtx(image=make_scene(close_x=False, brights=(), envelope=False))
res = run_flow(ctx, flow)
check("菜单区没有信封 → 不盲点、defer",
      res.verb is Verb.DEFER and ctx.clicks == [], f"{res.verb} {res.message} clicks={ctx.clicks}")

# 5) frame_diff：画面没变化 → expect 不成立 → defer（不假确认）
ctx = FakeFlowCtx(image=make_scene(close_x=False, brights=(), envelope=False))
flow = flow_from_dict({
    "name": "t_diff_fail", "defaults": {"timeout": 0.08, "poll_interval": 0.01},
    "steps": [{"id": "nochange", "recognize": {"type": "always"},
               "action": {"type": "none"},
               "expect": {"type": "frame_diff", "region": [0, 0, 100, 100],
                          "min_changed": 0.1}}],
})
res = run_flow(ctx, flow)
check("frame_diff：点完画面没变化 → expect 不成立 → defer（不假确认）",
      res.verb is Verb.DEFER and ctx.clicks == [], f"{res.verb} {res.message}")


print("\nflow：click_tab —— 点 OCR 文字框上方/旁边的图标；点后再抓帧看目标还在不在（不用整帧像素差）")
print("-" * 58)


def _tab_scene(icon=True):
    img = make_scene(close_x=False, brights=(), envelope=False)
    if icon:
        cv2.circle(img, (100, 950), 20, (225, 228, 232), -1)   # 文字上方的亮色 tab 图标
    return img


# ① 点图标：OCR 文字框 (80,990,40,20) 中心 (100,1000)；图标中心 (100,950) 才是点击点
ctx = FakeFlowCtx(image=_tab_scene(icon=True))
ctx.ocr_items = [FakeText("订单看板", (80, 990, 40, 20), 0.98)]
flow = flow_from_dict({
    "name": "t_click_tab_ok", "defaults": {"timeout": 0.2, "poll_interval": 0.01},
    "steps": [{"id": "tab", "recognize": {"type": "ocr_text", "keywords": ["订单看板"]},
               "action": {"type": "click_tab", "verify_timeout": 0.4, "verify_poll": 0.1,
                          "max_clicks": 3}}],
})


def _tab_ok_hook(x, y):
    if (x, y) == (100, 950):
        ctx.ocr_items = []          # 点后切页：tab 文字「订单看板」消失


ctx.click_hook = _tab_ok_hook
res = run_flow(ctx, flow)
check("click_tab：点的是文字上方图标中心 (100,950)，不是文字中心 (100,1000)；点后目标消失即确认成功",
      res.verb is Verb.DONE and ctx.clicks == [(100, 950)]
      and log_has(ctx, "tab 图标定位") and log_has(ctx, "目标已消失")
      and not log_has(ctx, "[未确认]"),
      f"{res.verb} {res.message} clicks={ctx.clicks}")

# ①b 画面一直在动（家园场景）但 OCR 目标消失 → 仍点并确认通过（不看整帧像素差）
ctx = FakeFlowCtx(image=_tab_scene(icon=True))
ctx.ocr_items = [FakeText("订单看板", (80, 990, 40, 20), 0.98)]
_tt = {"tick": 0}


def _tab_anim(_s):
    _tt["tick"] += 1
    img = _tab_scene(icon=True)
    img[200:600, 300:1500] = (30 + 35 * (_tt["tick"] % 6), 80, 90)   # 画面一直在动
    ctx.set_image(img)


ctx.on_sleep = _tab_anim
ctx.click_hook = _tab_ok_hook
res = run_flow(ctx, flow)
check("click_tab：画面一直在动但 OCR 目标消失 → 仍点图标并确认通过（不要求整帧静止）",
      res.verb is Verb.DONE and ctx.clicks == [(100, 950)]
      and log_has(ctx, "目标已消失"),
      f"{res.verb} {res.message} clicks={ctx.clicks}")

# ② 点了图标目标还在 → 短窗口（≤2s）内重识别再点，最多 3 次后 defer（不干等 expect 超时）
ctx = FakeFlowCtx(image=_tab_scene(icon=True))
ctx.ocr_items = [FakeText("订单看板", (80, 990, 40, 20), 0.98)]
flow = flow_from_dict({
    "name": "t_click_tab_nochange", "defaults": {"timeout": 0.2, "poll_interval": 0.01},
    "steps": [{"id": "tab", "recognize": {"type": "ocr_text", "keywords": ["订单看板"]},
               "action": {"type": "click_tab", "verify_timeout": 0.4, "verify_poll": 0.1,
                          "max_clicks": 3},
               "expect": {"type": "template", "name": "next_page"}}],
})
res = run_flow(ctx, flow)
check("click_tab：目标还在 → 最多 3 次点图标（每次都重识别），短窗口后立刻 defer、不干等 expect",
      res.verb is Verb.DEFER and ctx.clicks == [(100, 950)] * 3
      and sum(ctx.sleeps) <= 3.0 and "3 次" in res.message,
      f"{res.verb} {res.message} clicks={ctx.clicks} sleeps={ctx.sleeps}")

# ③ 文字上方没有图标 → 不点文字、不盲点，defer
ctx = FakeFlowCtx(image=_tab_scene(icon=False))
ctx.ocr_items = [FakeText("订单看板", (80, 990, 40, 20), 0.98)]
res = run_flow(ctx, flow)
check("click_tab：文字框上方没有图标 → 不点文字（clicks 为空）→ defer",
      res.verb is Verb.DEFER and ctx.clicks == [] and log_has(ctx, "不点文字"),
      f"{res.verb} {res.message} clicks={ctx.clicks}")



print("\nflow：close_popup 弹窗等待（等 1.2s 再点 X；点后 OCR 连续确认回上一页；不要求整帧静止）")
print("-" * 58)

ctx = FakeFlowCtx(image=make_scene(close_x=True, brights=(), envelope=False))
ctx.ocr_items = [FakeText("收获物品", (940, 330, 120, 30), 0.95)]
_state = {"tick": 0, "sleeps_at_click": None}


def _anim_sleep(_s):
    # 画面一直在动（模拟家园场景/弹窗粒子）：不要求整帧静止，只看 OCR 锚点
    _state["tick"] += 1
    img = make_scene(close_x=True, brights=(), envelope=False)
    img[200:520, 400:1300] = (30 + 35 * (_state["tick"] % 6), 80, 90)
    ctx.set_image(img)


ctx.on_sleep = _anim_sleep


def _popup_click_hook(x, y):
    if (x, y) == CLOSE_X_POS:
        _state["sleeps_at_click"] = round(sum(ctx.sleeps), 3)   # 点前等了多久
        # 点 X 后弹窗关闭 → 回到家园中枢
        ctx.ocr_items = [FakeText("家园中枢", (41, 20, 160, 45), 0.95)]
        ctx.set_image(make_scene(close_x=False, brights=(), envelope=False))


ctx.click_hook = _popup_click_hook
popup_flow = flow_from_dict({
    "name": "t_close_stable",
    "defaults": {"timeout": 0.3, "poll_interval": 0.01},
    "steps": [
        {"id": "popup", "recognize": {"type": "ocr_text", "keywords": ["收获物品"]},
         "action": {"type": "close_popup", "min_age": 0.8, "after_hold": 1.0,
                    "confirm_need": 2, "poll": 0.1, "wait_timeout": 3.0,
                    "confirm_timeout": 3.0},
         "expect": {"type": "ocr_text", "keywords": ["家园中枢"]}},
        {"id": "next", "recognize": {"type": "ocr_text", "keywords": ["家园中枢"]},
         "action": {"type": "click"}},
    ],
})
res = run_flow(ctx, popup_flow)
_texts = [t for _, t in ctx.log.lines]


def _log_i(needle):
    for i, t in enumerate(_texts):
        if needle in t:
            return i
    return 10 ** 9


check("画面一直动但 OCR 稳定：弹窗出现后等 ≥0.8s 再点 X（形状 find_close_x (1500,280)）",
      res.verb is Verb.DONE and ctx.clicks and ctx.clicks[0] == CLOSE_X_POS
      and _state["sleeps_at_click"] is not None
      and 0.8 <= _state["sleeps_at_click"] <= 1.5
      and _log_i("弹窗出现后先等") < _log_i("[流] 关闭弹窗：形状 find_close_x"),
      f"{res.verb} {res.message} clicks={ctx.clicks} slept={_state['sleeps_at_click']}")

check("点 X 后按 OCR 连续 2 次确认弹窗消失并看到家园中枢（不要求整帧静止），之后才跑下一步",
      len(ctx.clicks) == 2 and ctx.clicks[1] == (121, 42)
      and _log_i("[确认] 点 X 后连续") < _log_i("[流] 命中 next")
      and not log_has(ctx, "warn", "没确认到弹窗消失"),
      f"clicks={ctx.clicks} logs={_texts[-8:]}")

# 弹窗消失又出现 → 重置计时/重新等它出现再点；不在弹窗消失的那几帧点
ctx = FakeFlowCtx(image=make_scene(close_x=True, brights=(), envelope=False))
ctx.ocr_items = [FakeText("收获物品", (940, 330, 120, 30), 0.95)]
_s2 = {"tick": 0, "clicked_present": None}


def _sleep2(_s):
    _s2["tick"] += 1
    if _s2["tick"] in (2, 3):
        ctx.ocr_items = []                               # 弹窗消失两帧
    elif _s2["tick"] == 4:
        ctx.ocr_items = [FakeText("收获物品", (940, 330, 120, 30), 0.95)]   # 又出现


ctx.on_sleep = _sleep2


def _click2(x, y):
    if (x, y) == CLOSE_X_POS:
        _s2["clicked_present"] = any(it.text == "收获物品" for it in ctx.ocr_items)
        ctx.ocr_items = [FakeText("家园中枢", (41, 20, 160, 45), 0.95)]
        ctx.set_image(make_scene(close_x=False, brights=(), envelope=False))


ctx.click_hook = _click2
res = run_flow(ctx, popup_flow)
check("弹窗消失又出现 → 重新等它出现再点（日志有『弹窗消失 → 重新等它出现』，不在消失时点）",
      res.verb is Verb.DONE and ctx.clicks and ctx.clicks[0] == CLOSE_X_POS
      and _s2["clicked_present"] is True
      and log_has(ctx, "弹窗消失 → 重新等它出现"),
      f"{res.verb} {res.message} clicks={ctx.clicks} present={_s2['clicked_present']}")


def _ocr_at(text, x, y):
    return FakeText(text, (x - 20, y - 10, 40, 20), 0.98)


# ── home_base 假画面：每一步点对了才切到下一幕（OCR / 模板可见性 / 合成图同步变化）──
HUB_TEXT = (120, 42)
POPUP_TEXT = (962, 349)
SELL_BTN = (305, 850)
SELL_ORDERS_BTN = (100, 1000)       # 「订单看板」文字标签中心（不是可点区域）
SELL_ORDERS_ICON = (100, 950)       # 文字上方/旁边的 tab 图标中心（真正要点的位置）
BAG_TEXT = (740, 209)
FARM_BTN = (1293, 985)
COLLECT_BTN = (1385, 930)
SEED_MANAGE_BTN = (1595, 950)
SEED_ADD_BTN = (1696, 949)
SEED_TITLE_TEXT = (959, 289)
SEED_PRIOR_TEXT = (1483, 779)
SELL_TITLE = (120, 45)
BOARD_TITLE = (150, 60)


def _hub_scene():
    return {
        "ocr": [_ocr_at("家园中枢", *HUB_TEXT), _ocr_at("货品出售", *SELL_BTN),
                _ocr_at("耕作小屋", *FARM_BTN)],
        "tpl": {"home_hub_title": HUB_TEXT, "home_hub_basket_buildings": BASKET1_POS,
                "home_hub_basket_ranch": BASKET2_POS, "home_hub_sell": SELL_BTN,
                "home_hub_farm": FARM_BTN},
        "img": make_scene(close_x=False, envelope=False),
    }


def _popup_scene():
    return {"ocr": [_ocr_at("收获物品", *POPUP_TEXT)], "tpl": {},
            "img": make_scene(close_x=True, brights=(), envelope=False)}


def _sell_scene():
    img = make_scene(close_x=False, brights=(), envelope=False)
    cv2.circle(img, SELL_ORDERS_ICON, 20, (225, 228, 232), -1)   # 订单看板 tab 图标（低饱和亮块）
    return {"ocr": [_ocr_at("我的背包", *BAG_TEXT), _ocr_at("订单看板", *SELL_ORDERS_BTN)],
            "tpl": {"sell_page_title": SELL_TITLE, "sell_page_orders": SELL_ORDERS_BTN},
            "img": img}


def _board_scene():
    img = make_scene(close_x=False, brights=(), envelope=False)
    img[80:850, 250:1600] = (80, 160, 120)      # 订单看板页内容（与出售页画面明显不同）
    return {"ocr": [_ocr_at("订单上限", 1600, 100), _ocr_at("提交材料", 500, 600),
                    _ocr_at("总刷新次数", 1600, 1000)],
            "tpl": {"order_board_title": BOARD_TITLE},
            "img": img}


def _farm_scene():
    return {"ocr": [_ocr_at("一键收取", *COLLECT_BTN), _ocr_at("种子管理", *SEED_MANAGE_BTN),
                    _ocr_at("耕作小屋", *FARM_BTN)],
            "tpl": {"home_collect_all": COLLECT_BTN, "home_seed_manage": SEED_MANAGE_BTN},
            "img": make_scene(close_x=False, brights=(), envelope=False)}


def _seed_scene(changed=False):
    img = make_scene(close_x=False, brights=(), envelope=False)
    if changed:
        x, y, _w, _h = SEED_GRID_REGION
        img[y + 30:y + 230, x + 40:x + 560] = (90, 150, 210)
    return {"ocr": [_ocr_at("种子仓库", *SEED_TITLE_TEXT),
                    _ocr_at("优先播种高星种子", *SEED_PRIOR_TEXT)],
            "tpl": {"home_seed_add": SEED_ADD_BTN}, "img": img}


def _home_stages():
    """场景 + 该场景下唯一合法的下一次点击（None=由回调/ESC 推进）。"""
    return [
        {"scene": _hub_scene(), "click": BASKET1_POS},
        {"scene": _popup_scene(), "click": CLOSE_X_POS},
        {"scene": _hub_scene(), "click": BASKET2_POS},
        {"scene": _popup_scene(), "click": CLOSE_X_POS},
        {"scene": _hub_scene(), "click": SELL_BTN},
        {"scene": _sell_scene(), "click": SELL_ORDERS_ICON},
        {"scene": _board_scene(), "click": None},          # order_board 回调把画面带回中枢
        {"scene": _hub_scene(), "click": FARM_BTN},
        {"scene": _farm_scene(), "click": COLLECT_BTN},
        {"scene": _popup_scene(), "click": CLOSE_X_POS},
        {"scene": _farm_scene(), "click": SEED_MANAGE_BTN},
        {"scene": _seed_scene(), "click": SEED_ADD_BTN},
        {"scene": _seed_scene(changed=True), "click": None},  # ESC 关种子页
        {"scene": _farm_scene(), "click": None},            # 流程结束
    ]


class HomeFlowCtx(FakeFlowCtx):
    """home_base 假 ctx：点对位置才推进画面；画面随步骤切 OCR/模板/合成图。"""

    def __init__(self, levelup=False):
        super().__init__()
        self.stages = _home_stages()
        self.idx = 0
        self.calls = []
        self.levelup = bool(levelup)
        self._apply()
        self.click_hook = self._on_click
        self.input.on_key = self._on_key

    def _apply(self):
        st = self.stages[self.idx]["scene"]
        self.ocr_items = list(st["ocr"])
        self.visible = set(st["tpl"])
        self.positions = dict(st["tpl"])
        self.set_image(st["img"])
        if self.levelup and self.idx == 0:
            self.ocr_items = self.ocr_items + [
                _ocr_at("家园等级提升", 850, 320), _ocr_at("当前等级无新增效果", 850, 380)]

    def advance_to(self, idx):
        self.idx = idx
        self._apply()

    def _on_click(self, x, y):
        if self.levelup and self.idx == 0 and any(
                it.text == "家园等级提升" for it in self.ocr_items):
            if is_blank_click(self, x, y):
                self.ocr_items = [it for it in self.ocr_items
                                  if it.text not in ("家园等级提升", "当前等级无新增效果")]
                return
        exp = self.stages[self.idx]["click"]
        if exp is not None and abs(x - exp[0]) <= 6 and abs(y - exp[1]) <= 6:
            self.advance_to(min(self.idx + 1, len(self.stages) - 1))
        else:
            self.bad_clicks.append((x, y))

    def _on_key(self, vk, hold):
        if vk == 27 and self.idx == 12 and self.stages[self.idx]["click"] is None:
            self.advance_to(13)


def _home_callbacks(ctx):
    def goto_hub(c, step):
        ctx.calls.append("goto_hub")
        return True

    def order_board(c, step):
        ctx.calls.append("order_board")
        ctx.advance_to(7)          # 订单看板处理完回到家园中枢（画面由回调切换）
        return TaskResult.done("订单看板没有「材料不足」的订单")

    def collect_check(c, step):
        ctx.calls.append("collect_check")
        return {"ok": True, "message": "收获箱有产物"}

    def seed_add(c, step):
        ctx.calls.append("seed_add")
        ctx.click(*SEED_ADD_BTN)   # 真实回调点「一键添加」→ 假画面收到点击后切到 changed 场景
        return {"ok": True, "value": "✓", "message": "种子仓库一键添加成功（待添加槽已填）"}

    return {"goto_hub": goto_hub, "order_board_and_back": order_board,
            "collect_check": collect_check, "seed_add": seed_add}


def _seed_add_cb(c, step):
    c.calls.append("seed_add")
    c.click(*SEED_ADD_BTN)
    return {"ok": True, "value": "✓", "message": "种子仓库一键添加成功（待添加槽已填）"}


def _fast_flow(flow, timeout=0.25):
    """复制一份流程并把超时压到测试用短值（YAML 里的 25–40s 另行校验）。"""
    import copy as _copy
    fl = _copy.deepcopy(flow)
    for s in fl.steps:
        s.timeout = timeout
    return fl


print("\nflow：home_base 样板流程等价性（模板/OCR/形状/画面变化 + 回调）")
print("-" * 58)
ctx = HomeFlowCtx()
res = run_flow(ctx, _fast_flow(sample), callbacks=_home_callbacks(ctx))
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
    BASKET1_POS, CLOSE_X_POS, BASKET2_POS, CLOSE_X_POS,
    SELL_BTN, SELL_ORDERS_ICON, FARM_BTN, COLLECT_BTN,
    CLOSE_X_POS, SEED_MANAGE_BTN, SEED_ADD_BTN,
]
check("每次点击都来自当前画面的识别结果（篮1/弹窗X/篮2/出售/订单看板/耕作/收取/种子管理/一键添加）",
      ctx.clicks == expected_clicks and ctx.bad_clicks == [],
      f"{ctx.clicks} != {expected_clicks} bad={ctx.bad_clicks}")
check("回调按顺序调用：goto_hub → order_board → collect_check → seed_add",
      ctx.calls == ["goto_hub", "order_board", "collect_check", "seed_add"], str(ctx.calls))
check("最后关种子仓库 = escape(VK 27)，没有其它坐标兜底点击",
      ("press", 27) in ctx.input.events and len(ctx.clicks) == len(expected_clicks),
      f"events={ctx.input.events} clicks={ctx.clicks}")
check("日志有 [流] 命中 / [确认] / [流] 完成",
      log_has(ctx, "[流] 命中 basket1") and log_has(ctx, "[确认] 点basket1 → 看到")
      and log_has(ctx, "[确认] 点sell_orders → 看到")
      and log_has(ctx, "步骤 seed_add ✓")
      and log_has(ctx, "[流] 完成 home_base"), log_text(ctx)[-2000:])

print("\nflow：home_base 被「家园等级提升」挡住 → interrupts 关掉后继续")
print("-" * 58)
ctx = HomeFlowCtx(levelup=True)


def _cb_board_levelup(c, s):
    c.advance_to(7)
    return TaskResult.done("ok")


res = run_flow(ctx, _fast_flow(sample), callbacks={
    "goto_hub": lambda c, s: True, "order_board_and_back": _cb_board_levelup,
    "collect_check": lambda c, s: {"ok": True, "message": "收获箱有产物"},
    "seed_add": _seed_add_cb})
check("家园等级提升弹窗被 [中断] 点空白关闭 → 继续原流程到 done",
      res.verb is Verb.DONE and any(is_blank_click(ctx, x, y) for x, y in ctx.clicks)
      and ctx.bad_clicks == [],
      f"{res.verb} {res.message} clicks={ctx.clicks[:5]} bad={ctx.bad_clicks}")
check("日志含 [中断] 看到 家园等级提升 → 点空白处关闭",
      any("[中断] 看到 家园等级提升 → 点空白处关闭" in t for _, t in ctx.log.lines),
      log_text(ctx)[:1500])

print("\nflow：home_base 订单看板失败不阻断后续（optional 步骤）→ 耕作小屋/一键收取/种子管理/一键添加 照做")
print("-" * 58)
ctx = HomeFlowCtx()


def _cb_board_fail(c, _step):
    c.calls.append("order_board")
    c.advance_to(7)          # 订单看板失败后回到家园中枢（_goto_hub 恢复画面）
    return TaskResult.defer(600, "订单看板未完成：步骤 process_orders: 不在订单看板（ESC 菜单）")


res = run_flow(ctx, _fast_flow(sample), callbacks={
    "goto_hub": lambda c, s: True, "order_board_and_back": _cb_board_fail,
    "collect_check": lambda c, s: {"ok": True, "message": "收获箱有产物"},
    "seed_add": _seed_add_cb})
check("订单看板失败：流程继续 DONE、订单看板记 ×，后续 耕作小屋/一键收取/种子管理/一键添加 都 ✓",
      res.verb is Verb.DONE and res.stats.get("订单看板") == "×"
      and res.stats.get("耕作小屋") == "✓" and res.stats.get("一键收取") == "✓"
      and res.stats.get("种子管理") == "✓" and res.stats.get("一键添加") == "✓"
      and ctx.bad_clicks == []
      and any("[流] 步骤 order_board 可选，跳过" in t for _, t in ctx.log.lines),
      f"{res.verb} {res.message} stats={res.stats} bad={ctx.bad_clicks}")
check("订单看板失败后仍点击了 耕作/收取/种子管理/一键添加（步骤顺序继续）",
      FARM_BTN in ctx.clicks and COLLECT_BTN in ctx.clicks
      and SEED_MANAGE_BTN in ctx.clicks and SEED_ADD_BTN in ctx.clicks,
      f"clicks={ctx.clicks}")

check("home_base YAML：collect 前有 collect_check（call collect_check，skip_to seed_manage；空箱跳过收取）",
      "collect_check" in _by_id
      and str((_by_id["collect_check"].action or {}).get("type")) == "call"
      and str((_by_id["collect_check"].action or {}).get("name")) == "collect_check"
      and str(getattr(_by_id["collect_check"], "skip_to", "")) == "seed_manage"
      and str((_by_id["collect"].action or {}).get("type")) == "click",
      str((_by_id.get("collect_check").action if "collect_check" in _by_id else None)))

print("\nflow：call 返回 skip → 步骤跳过（跳到 skip_to，不跑 collect、不失败）")
print("-" * 58)
_skip_flow = flow_from_dict({
    "name": "t_collect_skip", "defaults": {"timeout": 0.2, "poll_interval": 0.01},
    "steps": [
        {"id": "collect_check", "recognize": {"type": "always"},
         "action": {"type": "call", "name": "collect_check"},
         "expect": {"type": "always"}, "timeout": 0.2,
         "stats_key": "一键收取", "skip_to": "next"},
        {"id": "collect", "recognize": {"type": "always"},
         "action": {"type": "none"}, "timeout": 0.2, "stats_key": "收取"},
        {"id": "next", "recognize": {"type": "always"},
         "action": {"type": "none"}, "timeout": 0.2, "stats_key": "种子管理"},
    ],
})
ctx = FakeFlowCtx()
res = run_flow(ctx, _skip_flow, callbacks={
    "collect_check": lambda c, s: {"ok": True, "skip": True, "value": "已空",
                                   "message": "收获箱计数全是 0（0/100）→ 已收完跳过"}})
check("call 返回 skip：不失败、不跑 collect、记 [跳过] 日志、stats=已空、跳到 seed_manage",
      res.verb is Verb.DONE and res.stats.get("一键收取") == "已空"
      and res.stats.get("收取") == "×" and res.stats.get("种子管理") == "✓"
      and any("[跳过] 步骤 collect_check" in t for _, t in ctx.log.lines)
      and not any("[流] 命中 collect:" in t for _, t in ctx.log.lines),
      f"{res.verb} {res.message} stats={res.stats} logs={[t for _, t in ctx.log.lines][-5:]}")

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
