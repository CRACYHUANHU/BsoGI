"""AI 视觉兜底离线单测（不联网、不启动游戏）。

用法::

    python tests/test_ai_assist.py
"""
from __future__ import annotations

import json
import os
import socket
import sys
from types import SimpleNamespace

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.vision.ai_assist import (  # noqa: E402
    AiConfig,
    AiVisionAssist,
    LocalOpenAIBackend,
    build_messages,
    encode_frame_base64,
    load_ai_config,
    parse_ai_response,
)
from bso_gi.flow import flow_from_dict, run_flow  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


class Log:
    def __init__(self):
        self.lines = []

    def _add(self, lv, msg, *a):
        try:
            self.lines.append((lv, msg % a if a else str(msg)))
        except Exception:  # noqa: BLE001
            self.lines.append((lv, str(msg)))

    def info(self, m, *a): self._add("info", m, *a)
    def action(self, m, *a): self._add("action", m, *a)
    def warn(self, m, *a): self._add("warn", m, *a)
    def debug(self, m, *a): self._add("debug", m, *a)


class FakeText:
    def __init__(self, text, box=(10, 10, 40, 20), confidence=0.95):
        self.text = text
        self.box = box
        self.confidence = confidence
        self.x, self.y, self.w, self.h = box


class HookCtx:
    def __init__(self):
        self.log = Log()
        self.clicks = []
        self.state = {"clicked": False}
        self.frames = 0
        self._img = np.zeros((1080, 1920, 3), dtype=np.uint8)

    def should_stop(self): return False
    def sleep(self, _s): pass
    def invalidate(self): pass
    def frame(self, force=False):
        self.frames += 1
        return SimpleNamespace(image=self._img, offset=(0, 0))
    def click(self, x, y, **_kw):
        self.clicks.append((int(x), int(y)))
        self.state["clicked"] = True
    def read_text(self, region=None, min_conf=0.4, **_kw):
        if self.state["clicked"]:
            return [FakeText("完成", (500, 500, 80, 24))]
        return []


print("AI：配置默认关闭 / 未配置不可用")
import logging as _logging  # noqa: E402
from bso_gi.vision.ai_assist import (  # noqa: E402
    AiProvider, AnthropicBackend, GeminiBackend,
)
cfg = AiConfig.from_mapping({})
check("AiConfig 默认关闭：enabled=false、无 provider、不可用",
      cfg.enabled is False and cfg.providers == [] and cfg.endpoint == "" and cfg.model == ""
      and not cfg.available())
cfg_file = load_ai_config(None)
check("configs/app.yaml 使用 providers 列表（含 ollama_local 本地 / anthropic / gemini / 云 openai 兼容；默认关闭）",
      bool(cfg_file.providers) and cfg_file.enabled is False
      and any(p.name == "ollama_local" and p.type == "ollama" for p in cfg_file.providers)
      and any(p.name == "anthropic" and p.type == "anthropic" for p in cfg_file.providers)
      and any(p.name == "gemini" and p.type == "gemini" for p in cfg_file.providers)
      and any(p.name == "openai" and p.type == "openai_compatible" for p in cfg_file.providers),
      str([(p.name, p.type, p.enabled) for p in cfg_file.providers]))
legacy_cfg = AiConfig.from_mapping({"enabled": True, "endpoint": "http://127.0.0.1:11434",
                                    "model": "qwen3-vl:8b", "timeout": 30})
check("兼容旧单 endpoint/model 写法（本地无 key 可用）",
      legacy_cfg.available() and len(legacy_cfg.entries()) == 1
      and legacy_cfg.entries()[0][0].base_url == "http://127.0.0.1:11434")
assist_off = AiVisionAssist(cfg)
check("禁用时 available=False，assist 返回 None 不联网",
      assist_off.available is False
      and assist_off.assist(np.zeros((10, 10, 3), dtype=np.uint8)) is None)
assist_half = AiVisionAssist(AiConfig(enabled=True, endpoint="", model="qwen"))
check("只配 endpoint/model 一半 → 仍不可用，返回 None",
      assist_half.available is False
      and assist_half.assist(np.zeros((10, 10, 3), dtype=np.uint8)) is None)
check("AiConfig 容错：timeout 非法回退 12",
      AiConfig.from_mapping({"enabled": True, "timeout": "bad"}).timeout == 12.0)

print("\nAI：JSON 解析容错")
good = {"action": "click", "x": 960, "y": 540, "confidence": 0.9, "reason": "点击确认"}
r1 = parse_ai_response(json.dumps(good, ensure_ascii=False))
check("纯 JSON click 解析", r1 and r1["action"] == "click" and r1["x"] == 960 and r1["y"] == 540,
      str(r1))
fenced = "```json\n" + json.dumps(good) + "\n```"
r2 = parse_ai_response(fenced)
check("```json 代码块包裹可解析", r2 and r2["x"] == 960, str(r2))
prose = "我觉得应该点这里：{\"action\":\"click\",\"x\":\"100\",\"y\":\"200\",\"confidence\":\"0.8\",\"reason\":\"目标\"} 这是结果"
r3 = parse_ai_response(prose)
check("前后有废话 + 字符串数字坐标可解析", r3 and (r3["x"], r3["y"]) == (100, 200)
      and r3["confidence"] == 0.8, str(r3))
check("malformed / 空文本 → None",
      parse_ai_response("not json at all") is None and parse_ai_response("") is None
      and parse_ai_response("{\"action\":\"click\",\"x\":\"abc\",\"y\":1}") is None)
check("越界坐标 / action 不合法 / 不允许动作 → None",
      parse_ai_response(json.dumps({"action": "click", "x": 2000, "y": 10})) is None
      and parse_ai_response(json.dumps({"action": "fly", "x": 10, "y": 10})) is None
      and parse_ai_response(json.dumps({"action": "key", "key": "escape"}),
                            allowed_actions=("click", "none")) is None)
r_none = parse_ai_response(json.dumps({"action": "none", "confidence": 0.2, "reason": "不确定"}))
check("action=none 合法返回（不猜坐标）", r_none and r_none["action"] == "none")
r_key = parse_ai_response(json.dumps({"action": "key", "key": "escape", "confidence": 0.7}))
check("action=key 必须带 key", r_key and r_key["key"] == "escape"
      and parse_ai_response(json.dumps({"action": "key"})) is None)
r_clamp = parse_ai_response(json.dumps({"action": "wait", "confidence": 5}))
check("confidence 截到 0~1、wait 合法", r_clamp and r_clamp["confidence"] == 1.0)

print("\nAI：backend mock / 超时 / 请求格式")
img = np.zeros((108, 192, 3), dtype=np.uint8)
check("encode_frame_base64 输出 PNG base64",
      isinstance(encode_frame_base64(img), str) and len(encode_frame_base64(img)) > 20)
msgs = build_messages("AAAA", step="open_mail", goal="点邮件", allowed_actions=("click", "none"))
check("messages：system 要求只输出 JSON、1920x1080、不确定 none；含 image_url base64",
      "只输出一个 JSON" in msgs[0]["content"] and "1920x1080" in msgs[0]["content"]
      and "action=none" in msgs[0]["content"]
      and msgs[1]["content"][1]["image_url"]["url"] == "data:image/png;base64,AAAA")

calls = []


def fake_post(url, payload, timeout):
    calls.append((url, payload, timeout))
    return json.dumps({"choices": [{"message": {"content": "```json\n" + json.dumps(good) + "\n```"}}]})


backend = LocalOpenAIBackend("http://127.0.0.1:11434", "qwen2.5-vl", timeout=9, post_fn=fake_post)
assist = AiVisionAssist(AiConfig(enabled=True, endpoint="http://127.0.0.1:11434",
                                 model="qwen2.5-vl", timeout=9), backend=backend)
res = assist.assist(img, step="confirm", goal="点确认")
check("OpenAI 兼容请求：URL=/v1/chat/completions、model、image_url、timeout=9",
      res and res["action"] == "click" and res["x"] == 960
      and calls and calls[0][0] == "http://127.0.0.1:11434/v1/chat/completions"
      and calls[0][1]["model"] == "qwen2.5-vl" and calls[0][2] == 9
      and calls[0][1]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"),
      str(calls[:1])[:200])
check("endpoint 已带 /v1 不重复拼接",
      LocalOpenAIBackend("http://x:1234/v1", "m").chat_url() == "http://x:1234/v1/chat/completions"
      and LocalOpenAIBackend("http://x:1234/v1/chat/completions", "m").chat_url()
      == "http://x:1234/v1/chat/completions")


def timeout_post(url, payload, timeout):
    raise socket.timeout("timed out")


assist_to = AiVisionAssist(AiConfig(enabled=True, endpoint="http://x", model="m", timeout=8),
                           backend=LocalOpenAIBackend("http://x", "m", 8, post_fn=timeout_post))
check("超时（socket.timeout）→ 返回 None、不抛异常", assist_to.assist(img) is None)
check("后端返回 None / 非法 JSON → 返回 None 不抛",
      AiVisionAssist(AiConfig(enabled=True, endpoint="http://x", model="m"),
                     backend=LocalOpenAIBackend("http://x", "m", post_fn=lambda u, p, t: "not json")
                     ).assist(img) is None
      and AiVisionAssist(AiConfig(enabled=True, endpoint="http://x", model="m"),
                         backend=LocalOpenAIBackend("http://x", "m", post_fn=lambda u, p, t: "{}")
                         ).assist(img) is None)

print("\nAI：多供应商 providers（mock 请求/解析/鉴权/失败切换/日志）")
# OpenAI 兼容：Bearer 头
seen_h = {}
def post4(url, payload, timeout, headers):
    seen_h["url"] = url; seen_h["payload"] = payload; seen_h["timeout"] = timeout
    seen_h["headers"] = dict(headers)
    return json.dumps({"choices": [{"message": {"content": json.dumps(good)}}]})
b_openai = LocalOpenAIBackend("https://api.example.com/v1", "m1", 6, post_fn=post4, api_key="sk-1")
r = b_openai.complete("BASE64IMG")
check("OpenAI 兼容：Authorization Bearer + /chat/completions + model",
      r is not None and seen_h["headers"].get("Authorization") == "Bearer sk-1"
      and seen_h["url"] == "https://api.example.com/v1/chat/completions"
      and seen_h["payload"]["model"] == "m1", str(seen_h)[:200])

# Anthropic：x-api-key + anthropic-version + image source base64
seen_a = {}
def post_a(url, payload, timeout, headers):
    seen_a["url"] = url; seen_a["payload"] = payload; seen_a["timeout"] = timeout
    seen_a["headers"] = dict(headers)
    return json.dumps({"content": [{"type": "text", "text": json.dumps(good)}]})
b_anth = AnthropicBackend("https://api.anthropic.com", "claude-x", "ak-1", 7, post_fn=post_a)
r = b_anth.complete("BASE64IMG")
img_part = seen_a["payload"]["messages"][0]["content"][0]
check("Anthropic：x-api-key + anthropic-version:2023-06-01 + /v1/messages + image source base64 png",
      r is not None and seen_a["url"] == "https://api.anthropic.com/v1/messages"
      and seen_a["headers"].get("x-api-key") == "ak-1"
      and seen_a["headers"].get("anthropic-version") == "2023-06-01"
      and img_part["type"] == "image" and img_part["source"]["type"] == "base64"
      and img_part["source"]["media_type"] == "image/png"
      and img_part["source"]["data"] == "BASE64IMG"
      and seen_a["timeout"] == 7, str(seen_a)[:240])

# Gemini：x-goog-api-key + inline_data
seen_g = {}
def post_g(url, payload, timeout, headers):
    seen_g["url"] = url; seen_g["payload"] = payload; seen_g["timeout"] = timeout
    seen_g["headers"] = dict(headers)
    return json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(good)}]}}]})
b_gem = GeminiBackend("https://generativelanguage.googleapis.com", "gemini-2.0-flash", "gk-1", 8, post_fn=post_g)
r = b_gem.complete("BASE64IMG")
g_part = seen_g["payload"]["contents"][0]["parts"][1]
check("Gemini：x-goog-api-key + /v1beta/models/{model}:generateContent + inline_data mime_type/image",
      r is not None
      and seen_g["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent"
      and seen_g["headers"].get("x-goog-api-key") == "gk-1"
      and g_part["inline_data"]["mime_type"] == "image/png"
      and g_part["inline_data"]["data"] == "BASE64IMG", str(seen_g)[:240])

# 多 provider：顺序尝试、缺 key 跳过、禁用跳过、失败切换、环境变量 key、日志 provider/model/耗时
os.environ["TEST_GEMINI_KEY"] = "env-gemini-key"
multi_cfg = AiConfig.from_mapping({
    "enabled": True,
    "providers": [
        {"name": "p1", "type": "openai_compatible", "base_url": "https://api.example.com/v1",
         "api_key": "k1", "model": "m1", "timeout": 5, "enabled": True},
        {"name": "p2", "type": "anthropic", "base_url": "https://api.example.com",
         "api_key": "k2", "model": "m2", "timeout": 6, "enabled": True},
        {"name": "p3", "type": "gemini", "base_url": "https://generativelanguage.googleapis.com",
         "api_key_env": "TEST_GEMINI_KEY", "model": "m3", "timeout": 9, "enabled": True},
        {"name": "p4_no_key", "type": "openai_compatible", "base_url": "https://api.example.com/v1",
         "model": "m4", "enabled": True},
        {"name": "p5_disabled", "type": "openai_compatible", "base_url": "https://api.example.com/v1",
         "api_key": "k5", "model": "m5", "enabled": False},
    ],
})
factory_calls = []


class _FakeBE:
    def __init__(self, name):
        self.name = name
        self.last_error = "fake"

    def complete(self, image_b64, **kw):
        if self.name == "p1":
            raise TimeoutError("mock timeout")
        if self.name == "p2":
            return "not a json"
        if self.name == "p3":
            return "```json\n" + json.dumps(good) + "\n```"
        return "{}"


def factory(provider, key):
    factory_calls.append((provider.name, provider.type, key, provider.timeout))
    return _FakeBE(provider.name)


class _Cap(_logging.Handler):
    def __init__(self):
        super().__init__()
        self.msgs = []
    def emit(self, record):
        self.msgs.append(record.getMessage())


cap = _Cap()
_lg = _logging.getLogger("bso_gi.vision.ai_assist")
_lg.addHandler(cap)
_lg.setLevel(_logging.DEBUG)
multi = AiVisionAssist(multi_cfg, backend_factory=factory)
res = multi.assist(img, step="s", goal="g")
_lg.removeHandler(cap)
check("多 provider 顺序：p1 超时→p2 非法 JSON→p3 成功；p4 缺 key 跳过、p5 禁用跳过；env key 生效",
      res and res["action"] == "click" and multi.last_provider == "p3"
      and [(x[0], x[2], x[3]) for x in factory_calls]
      == [("p1", "k1", 5.0), ("p2", "k2", 6.0), ("p3", "env-gemini-key", 9.0)],
      str(factory_calls))
check("日志记清 provider/type/model/耗时：p1 失败、p2 非法、p3 成功",
      any(("provider=p1" in m and "model=m1" in m and "s)" in m and "失败" in m) for m in cap.msgs)
      and any(("provider=p2" in m and "model=m2" in m and "非法" in m) for m in cap.msgs)
      and any(("provider=p3" in m and "model=m3" in m and "成功" in m) for m in cap.msgs),
      str(cap.msgs[-4:]))

# keys 文件加载 + 本地无 key 可用
import tempfile as _tf  # noqa: E402
with _tf.TemporaryDirectory() as td:
    kp = os.path.join(td, "ai_keys.yaml")
    with open(kp, "w", encoding="utf-8") as f:
        f.write("providers:\n  p_file: sk-from-keys\n")
    file_cfg = AiConfig.from_mapping({
        "enabled": True, "keys_file": kp,
        "providers": [
            {"name": "p_file", "type": "openai_compatible", "base_url": "https://api.example.com/v1",
             "model": "mf", "timeout": 4, "enabled": True},
            {"name": "local", "type": "ollama", "base_url": "http://127.0.0.1:11434",
             "model": "qwen3-vl:8b", "timeout": 11, "enabled": True},
        ],
    })
    calls2 = []
    def factory2(provider, key):
        calls2.append((provider.name, key))
        return _FakeBE("ok")
    # 仅验证 attempts 构建顺序与 key 来源
    a2 = AiVisionAssist(file_cfg, backend_factory=factory2)
    check("ai_keys.yaml 按键名取 key；本地 ollama 无 key 仍可用",
          calls2 == [("p_file", "sk-from-keys"), ("local", "")], str(calls2))
# 全部失败返回 None 不抛
fail_cfg = AiConfig.from_mapping({"enabled": True, "providers": [
    {"name": "f1", "type": "openai_compatible", "base_url": "https://x/v1", "api_key": "k", "model": "m", "enabled": True},
]})
a_fail = AiVisionAssist(fail_cfg, backend_factory=lambda p, k: _FakeBE("f1"))
check("所有 provider 失败 → 返回 None 不抛异常", a_fail.assist(img) is None)
# 远程缺环境变量 key → 不可用
os.environ.pop("MISSING_KEY_FOR_TEST", None)
nokey_cfg = AiConfig.from_mapping({"enabled": True, "providers": [
    {"name": "nk", "type": "openai_compatible", "base_url": "https://x/v1",
     "api_key_env": "MISSING_KEY_FOR_TEST", "model": "m", "enabled": True},
]})
a_nokey = AiVisionAssist(nokey_cfg, backend_factory=lambda p, k: _FakeBE("x"))
check("远程 provider 无 key → 跳过/不可用、不调用后端",
      not a_nokey.available and a_nokey.assist(img) is None)

print("\nAI：flow 引擎兜底闭环（注入 fake AI，离线）")
import bso_gi.flow.engine as _eng  # noqa: E402


class FakeAI:
    def __init__(self, result, available=True):
        self.available = available
        self.last_error = ""
        self.result = result
        self.calls = []

    def assist(self, frame, **kw):
        self.calls.append(kw)
        return self.result


flow = flow_from_dict({
    "name": "t_ai_hook",
    "defaults": {"timeout": 0.05, "poll_interval": 0.01, "retry": 0},
    "steps": [
        {"id": "find_target",
         "recognize": {"type": "ocr_text", "keywords": ["目标"], "min_conf": 0.3},
         "action": {"type": "click"},
         "expect": {"type": "ocr_text", "keywords": ["完成"], "min_conf": 0.3}},
    ],
})
ctx = HookCtx()
ai = FakeAI({"action": "click", "x": 960, "y": 540, "confidence": 0.92, "reason": "测试"})
res = run_flow(ctx, flow, ai_assist=ai)
check("recognize 超时 → 问 AI → click → 新帧 expect 看到「完成」→ 流程 done",
      res.verb.value == "done" and ctx.clicks == [(960, 540)] and ai.calls
      and any("[AI兜底] 步骤 find_target 由 AI 定位点击 (960,540) 成功" in t
              for _, t in ctx.log.lines),
      f"{res.verb} {res.message} clicks={ctx.clicks} logs={ctx.log.lines[-5:]}")

ctx2 = HookCtx()
ai_off = FakeAI({"action": "click", "x": 10, "y": 10}, available=False)
res2 = run_flow(ctx2, flow, ai_assist=ai_off)
check("AI 不可用 → 照旧 defer，不点击、无 AI 日志",
      res2.verb.value == "defer" and ctx2.clicks == []
      and not any("[AI兜底]" in t for _, t in ctx2.log.lines))

ctx3 = HookCtx()
ai_none = FakeAI({"action": "none", "confidence": 0.9, "reason": "不确定"})
res3 = run_flow(ctx3, flow, ai_assist=ai_none)
check("AI 返回 none → 不点击、照旧 defer，日志标出 AI 兜底",
      res3.verb.value == "defer" and ctx3.clicks == []
      and any("[AI兜底]" in t for _, t in ctx3.log.lines))

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
