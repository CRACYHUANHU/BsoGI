"""测试：配置持久化（原子写 / 版本 / 容错 / 校验 / 退出落盘）。

不碰游戏、不碰真实 configs/：所有读写都在临时目录里做。
覆盖：
1. 原子写：写临时文件 -> os.replace；替换失败 / 序列化失败原文件不受损；
   替换偶发失败会重试；写完后目录里没有 .tmp 残留；多线程同时写不损坏。
2. AppConfig：schema_version、字段规格全覆盖、保存 / 读取往返。
3. 读时容错：缺字段用默认、非法值回退默认、坏 YAML / 非映射不崩、
   未知字段（段内 + 顶层）原样保留、未来版本只告警。
4. 保存前校验：类型 / 范围 / 枚举 / 跨字段约束，save 失败抛 ConfigError 且不动原文件。
5. 退出落盘：mark_dirty -> flush_all；真实子进程退出时 atexit 自动落盘。
6. DeviceStore：原子写、往返、未知字段保留、坏文件不崩。
7. 任务配置：save_task_config / load_task_config、defaults 合并（缺字段用默认、
   未知字段保留）、坏文件容错、保存前校验、任务名不许带路径分隔符。

用法::

    python tests/test_config_store.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from dataclasses import fields
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import tempdir as _td  # noqa: E402  统一清理临时目录
import yaml  # noqa: E402

import bso_gi.config as config  # noqa: E402
from bso_gi.config import (  # noqa: E402
    CONFIG_SCHEMA_VERSION,
    AppConfig,
    ConfigError,
    DeviceProfile,
    DeviceStore,
    FieldSpec,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    atomic_write_yaml,
    dump_yaml,
    flush_all,
    load_task_config,
    pending_config_paths,
    read_yaml,
    save_task_config,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def close(a, b, tol=1e-9):
    return abs(float(a) - float(b)) <= tol


def read_text(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def tmp_leftovers(dirpath):
    return sorted(n for n in os.listdir(dirpath) if n.endswith(".tmp"))


def raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


tmp = _td.tempdir()
print("原子写")
print("-" * 56)

# ── 基本写 / 覆盖 / 自动建目录 ─────────────────────────────────────────
p_text = os.path.join(tmp, "sub", "a.txt")
ret = atomic_write_text(p_text, "你好\nworld\n")
check("atomic_write_text 返回绝对路径", os.path.isabs(ret) and os.path.normcase(ret) == os.path.normcase(os.path.abspath(p_text)), ret)
check("atomic_write_text 自动建目录并写入", open(p_text, "rb").read() == "你好\nworld\n".encode("utf-8"))
atomic_write_text(p_text, "v2\n")
check("atomic_write_text 覆盖旧内容", read_text(p_text) == "v2\n")
check("atomic_write_text 无 .tmp 残留", tmp_leftovers(os.path.dirname(p_text)) == [], str(tmp_leftovers(os.path.dirname(p_text))))

p_json = os.path.join(tmp, "data", "x.json")
atomic_write_json(p_json, {"name": "蓝色星原", "n": [1, 2, 3]})
with open(p_json, "r", encoding="utf-8") as f:
    loaded_json = json.load(f)
check("atomic_write_json 写出合法 JSON", loaded_json == {"name": "蓝色星原", "n": [1, 2, 3]})
check("atomic_write_json 无 .tmp 残留", tmp_leftovers(os.path.dirname(p_json)) == [])

p_bin = os.path.join(tmp, "data", "blob.bin")
atomic_write_bytes(p_bin, b"\x00\x01\xff")
check("atomic_write_bytes 原样写入", open(p_bin, "rb").read() == b"\x00\x01\xff")

p_yaml = os.path.join(tmp, "conf", "demo.yaml")
atomic_write_yaml(p_yaml, {"name": "测试", "items": ["甲", "乙"], "nested": {"k": 1}})
check("atomic_write_yaml 读回一致",
      read_yaml(p_yaml) == {"name": "测试", "items": ["甲", "乙"], "nested": {"k": 1}})
check("atomic_write_yaml 保留中文（非转义）", "蓝色" not in read_text(p_yaml) and "测试" in read_text(p_yaml))
check("atomic_write_yaml 无 .tmp 残留", tmp_leftovers(os.path.dirname(p_yaml)) == [])
p_yaml_head = os.path.join(tmp, "conf", "with_header.yaml")
atomic_write_yaml(p_yaml_head, {"a": 1}, header="# 头部注释\n")
check("atomic_write_yaml 支持 header", read_text(p_yaml_head).startswith("# 头部注释\n"))
check("dump_yaml 保持字段顺序", dump_yaml({"b": 1, "a": 2}).index("b:") < dump_yaml({"b": 1, "a": 2}).index("a:"))

# ── read_yaml 容错 ─────────────────────────────────────────────────────
check("read_yaml 缺文件返回 default", read_yaml(os.path.join(tmp, "nope.yaml"), default={"d": 1}) == {"d": 1})
p_empty = os.path.join(tmp, "conf", "empty.yaml")
with open(p_empty, "w", encoding="utf-8") as f:
    f.write("")
check("read_yaml 空文件返回 default", read_yaml(p_empty, default={"d": 2}) == {"d": 2})
p_bad = os.path.join(tmp, "conf", "bad.yaml")
with open(p_bad, "w", encoding="utf-8") as f:
    f.write("a: [1, 2\n  b: : :\n")
check("read_yaml 坏 YAML 不抛异常、返回 default",
      read_yaml(p_bad, default={"d": 3}) == {"d": 3})

# ── 原子性：替换偶发失败重试；持续失败不损坏原文件 ─────────────────────
p_atomic = os.path.join(tmp, "atomic", "keep.yaml")
atomic_write_yaml(p_atomic, {"version": 1, "name": "原文件"})
before = read_text(p_atomic)
real_replace = os.replace
calls = {"n": 0}


def flaky_replace(src, dst):
    calls["n"] += 1
    if calls["n"] <= 2:
        raise PermissionError("模拟文件被短暂占用")
    return real_replace(src, dst)


with mock.patch("bso_gi.config.os.replace", side_effect=flaky_replace):
    atomic_write_text(p_atomic, "version: 2\n", retries=4, retry_delay=0.0)
check("replace 偶发失败会重试（第 3 次成功）", calls["n"] == 3 and read_yaml(p_atomic) == {"version": 2}, f"calls={calls['n']}")
check("重试成功后无 .tmp 残留", tmp_leftovers(os.path.dirname(p_atomic)) == [])

before = read_text(p_atomic)
with mock.patch("bso_gi.config.os.replace", side_effect=PermissionError("一直被占用")):
    ok = raises(PermissionError, atomic_write_text, p_atomic, "version: 3\n", retries=2, retry_delay=0.0)
check("replace 持续失败抛异常", ok)
check("替换失败时原文件保持完整", read_text(p_atomic) == before)
check("替换失败后临时文件被清理", tmp_leftovers(os.path.dirname(p_atomic)) == [], str(tmp_leftovers(os.path.dirname(p_atomic))))

p_ser = os.path.join(tmp, "atomic", "ser.json")
atomic_write_json(p_ser, {"ok": 1})
before_ser = read_text(p_ser)
check("JSON 序列化失败抛异常", raises(TypeError, atomic_write_json, p_ser, {"bad": object()}))
check("JSON 序列化失败不动原文件", read_text(p_ser) == before_ser)

# ── 多线程同时写同一路径：最后是某个完整版本，不留 tmp ────────────────
p_conc = os.path.join(tmp, "atomic", "concurrent.txt")
payloads = [f"writer-{i}-" + ("x" * 200) + "\n" for i in range(4)]
atomic_write_text(p_conc, "init\n")
errors = []


def writer(idx):
    try:
        for _ in range(8):
            atomic_write_text(p_conc, payloads[idx])
    except Exception as e:  # noqa: BLE001
        errors.append(repr(e))


threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("多线程原子写无异常", errors == [], str(errors))
check("多线程原子写后文件是某个完整版本", read_text(p_conc) in payloads)
check("多线程原子写后无 .tmp 残留", tmp_leftovers(os.path.dirname(p_conc)) == [])

# ════════════════════════════════════════════════════════════════════════
print()
print("AppConfig：schema_version / 字段规格 / 往返")
print("-" * 56)

cfg0 = AppConfig()
check("CONFIG_SCHEMA_VERSION == 1", CONFIG_SCHEMA_VERSION == 1)
check("AppConfig 默认 schema_version = 当前版本", cfg0.schema_version == CONFIG_SCHEMA_VERSION)
check("AppConfig 默认分段齐全",
      all(hasattr(cfg0, s) for s in ("capture", "input", "window", "behavior", "ocr", "hotkey", "log", "launch", "notify", "recovery")))
check("AppConfig 默认值保持原样",
      cfg0.input.backend == "auto" and cfg0.behavior.jitter == 3 and cfg0.window.exe_names == ["azurpromilia.exe"]
      and cfg0.capture.trigger_interval_ms == 50 and cfg0.window.hwnd == 0
      and cfg0.launch.auto_enter is True and cfg0.notify.enabled is False)
check("默认值没有共享可变对象",
      (cfg0.window.exe_names.append("x.exe") or True) and AppConfig().window.exe_names == ["azurpromilia.exe"])
check("AppConfig 默认 validate 无问题", cfg0.validate() == [], str(cfg0.validate()))

# 字段规格必须覆盖所有 dataclass 字段（防止以后加字段忘了写校验）
section_types = {
    "capture": config.CaptureConfig, "input": config.InputConfig, "window": config.WindowConfig,
    "behavior": config.BehaviorConfig, "ocr": config.OcrConfig, "hotkey": config.HotkeyConfig,
    "log": config.LogConfig, "launch": config.LaunchConfig, "notify": config.NotifyConfig,
    "recovery": config.RecoveryConfig, "unattended": config.UnattendedConfig,
    "failure_policy": config.FailurePolicyConfig,
}
missing = []
for sec, cls in section_types.items():
    declared = {f.name for f in fields(cls)}
    specified = set(config._SECTION_SPECS.get(sec, {}))
    if declared != specified:
        missing.append(f"{sec}: 缺 {sorted(declared - specified)} 多 {sorted(specified - declared)}")
check("_SECTION_SPECS 覆盖全部字段", missing == [], "; ".join(missing))
top_declared = {"enable_tasks", "disabled_tasks"}
check("_TOP_SPECS 覆盖顶层列表字段", set(config._TOP_SPECS) == top_declared and set(config._TOP_SPECS) == top_declared)
check("_KNOWN_TOP_KEYS 包含全部已知段", set(section_types) <= set(config._KNOWN_TOP_KEYS))
check("_SECTION_ORDER 与段一致", set(config._SECTION_ORDER) == set(section_types))

# 保存 → 读取 往返
p_app = os.path.join(tmp, "cfg", "app.yaml")
cfg = AppConfig()
cfg.capture.backend = "dxgi"
cfg.capture.trigger_interval_ms = 80
cfg.capture.debug_save = True
cfg.input.backend = "sendinput"
cfg.input.key_mode = "scancode"
cfg.input.click_interval = 0.2
cfg.window.exe_names = ["azurpromilia.exe", "other.exe"]
cfg.window.hwnd = 12345
cfg.behavior.jitter = 5
cfg.behavior.click_delay_min = 0.1
cfg.behavior.click_delay_max = 0.4
cfg.ocr.engine = "ppocr"
cfg.ocr.timeout = 2.5
cfg.hotkey.start = "ctrl+alt+f1"
cfg.log.level = "DEBUG"
cfg.log.keep_days = 3
cfg.launch.path = r"D:\Games\AzurPromilia"
cfg.launch.args = "-windowed"
cfg.notify.enabled = True
cfg.enable_tasks = ["home_base", "daily_commission"]
cfg.disabled_tasks = ["combat"]
saved = cfg.save(p_app)
check("AppConfig.save 返回路径", os.path.normcase(saved) == os.path.normcase(os.path.abspath(p_app)))
check("AppConfig.save 写出文件、无 .tmp 残留",
      os.path.exists(p_app) and tmp_leftovers(os.path.dirname(p_app)) == [])
raw = read_yaml(p_app)
check("保存文件顶层带 schema_version", raw.get("schema_version") == CONFIG_SCHEMA_VERSION)
check("保存文件包含 launch / notify 段", raw.get("launch", {}).get("path") == r"D:\Games\AzurPromilia" and raw.get("notify", {}).get("enabled") is True)
check("保存文件是 YAML（非 JSON 括号开头）", read_text(p_app).lstrip().startswith("schema_version:"))
cfg2 = AppConfig.load(p_app)
check("AppConfig save -> load 完全一致", cfg2.to_dict() == cfg.to_dict())
check("载入后不处于 dirty 状态", cfg2.is_dirty is False)

# ════════════════════════════════════════════════════════════════════════
print()
print("读时容错：缺字段 / 非法值 / 未知字段")
print("-" * 56)

# 缺字段用默认
p_min = os.path.join(tmp, "cfg", "minimal.yaml")
with open(p_min, "w", encoding="utf-8") as f:
    f.write("input:\n  backend: sendinput\n")
cfg_min = AppConfig.load(p_min)
check("缺字段用默认（指定的字段生效）", cfg_min.input.backend == "sendinput")
check("缺字段用默认（未指定的字段回退默认）",
      cfg_min.input.key_mode == "vk" and cfg_min.behavior.jitter == 3 and cfg_min.launch.auto_enter is True)
check("缺 schema_version 的旧文件读成当前版本", cfg_min.schema_version == CONFIG_SCHEMA_VERSION)
check("缺字段的配置保存后补齐所有段",
      (lambda r: r.get("schema_version") == CONFIG_SCHEMA_VERSION and "launch" in r and "notify" in r)(read_yaml(cfg_min.save(os.path.join(tmp, "cfg", "min_saved.yaml")))))

# 非法值回退默认
p_bad_vals = os.path.join(tmp, "cfg", "bad_values.yaml")
bad_values = {
    "schema_version": "oops",
    "capture": {"backend": "nope", "trigger_interval_ms": "fast", "debug_save": 1},
    "input": {"backend": "postmessage", "key_mode": "bad", "click_interval": -1},
    "window": {"exe_names": "azurpromilia.exe", "hwnd": -5, "path_hints": ["ok", 2]},
    "behavior": {"jitter": -5, "click_delay_min": "x", "click_delay_max": 0.2},
    "ocr": {"engine": "weird"},
    "log": {"keep_days": "7"},
    "enable_tasks": "should-be-list",
    "disabled_tasks": ["ok", 3],
}
with open(p_bad_vals, "w", encoding="utf-8") as f:
    yaml.safe_dump(bad_values, f, allow_unicode=True, sort_keys=False)
cfg_bad = AppConfig.load(p_bad_vals)
check("非法枚举回退默认",
      cfg_bad.capture.backend == "auto" and cfg_bad.input.key_mode == "vk"
      and cfg_bad.ocr.engine == "auto")
check("非法类型回退默认",
      cfg_bad.capture.trigger_interval_ms == 50 and cfg_bad.capture.debug_save is False
      and cfg_bad.window.exe_names == ["azurpromilia.exe"] and cfg_bad.log.keep_days == 7)
check("非法范围回退默认（负数）",
      cfg_bad.behavior.jitter == 3 and cfg_bad.window.hwnd == 0 and cfg_bad.input.click_interval == 0.12)
check("非法列表回退默认", cfg_bad.enable_tasks == [] and cfg_bad.disabled_tasks == [])
check("非法 schema_version 按旧版读", cfg_bad.schema_version == CONFIG_SCHEMA_VERSION)
check("同一段里合法的字段照常生效", cfg_bad.input.backend == "postmessage" and close(cfg_bad.behavior.click_delay_max, 0.2))
check("回退后的配置可以正常保存", cfg_bad.validate() == [] and os.path.exists(cfg_bad.save(os.path.join(tmp, "cfg", "bad_values_saved.yaml"))))

# 坏 YAML / 顶层不是映射
p_broken = os.path.join(tmp, "cfg", "broken.yaml")
with open(p_broken, "w", encoding="utf-8") as f:
    f.write("capture: [unclosed\n")
cfg_broken = AppConfig.load(p_broken)
check("坏 YAML 不崩、读成默认配置", cfg_broken.to_dict() == AppConfig().to_dict())
p_list = os.path.join(tmp, "cfg", "list.yaml")
with open(p_list, "w", encoding="utf-8") as f:
    f.write("- 1\n- 2\n")
check("顶层不是映射不崩、读成默认配置", AppConfig.load(p_list).to_dict() == AppConfig().to_dict())
p_null = os.path.join(tmp, "cfg", "null.yaml")
with open(p_null, "w", encoding="utf-8") as f:
    f.write("null\n")
check("空 YAML 文档不崩、读成默认配置", AppConfig.load(p_null).to_dict() == AppConfig().to_dict())

# 未知字段保留（段内 + 顶层）
p_extra = os.path.join(tmp, "cfg", "extra.yaml")
extra_doc = {
    "schema_version": 1,
    "capture": {"backend": "bitblt", "future_flag": 123, "future_nested": {"a": [1, 2]}},
    "input": {"backend": "sendinput", "mystery": "保留我"},
    "notify": {"enabled": True, "future_channel": "webhook"},
    "custom_section": {"x": 1, "y": ["甲", "乙"]},
    "top_level_unknown": "也要保留",
    "note": "中文备注",
}
with open(p_extra, "w", encoding="utf-8") as f:
    yaml.safe_dump(extra_doc, f, allow_unicode=True, sort_keys=False)
cfg_extra = AppConfig.load(p_extra)
d_extra = cfg_extra.to_dict()
check("加载时保留段内未知字段",
      d_extra["capture"].get("future_flag") == 123 and d_extra["capture"].get("future_nested") == {"a": [1, 2]}
      and d_extra["input"].get("mystery") == "保留我" and d_extra["notify"].get("future_channel") == "webhook",
      str(d_extra["capture"]))
check("加载时保留顶层未知字段 / 未知段",
      d_extra.get("custom_section") == {"x": 1, "y": ["甲", "乙"]}
      and d_extra.get("top_level_unknown") == "也要保留" and d_extra.get("note") == "中文备注")
cfg_extra.input.backend = "postmessage"
p_extra_saved = os.path.join(tmp, "cfg", "extra_saved.yaml")
cfg_extra.save(p_extra_saved)
saved_extra = read_yaml(p_extra_saved)
check("修改已知字段后保存，未知字段仍在",
      saved_extra["input"]["backend"] == "postmessage"
      and saved_extra["input"]["mystery"] == "保留我"
      and saved_extra["capture"]["future_flag"] == 123
      and saved_extra["custom_section"] == {"x": 1, "y": ["甲", "乙"]}
      and saved_extra["top_level_unknown"] == "也要保留"
      and saved_extra["notify"]["future_channel"] == "webhook")
check("保存不会把未知字段写丢（再次载入 to_dict 相等）",
      AppConfig.load(p_extra_saved).to_dict() == cfg_extra.to_dict())

# 比程序新的 schema_version：只告警，不丢字段
p_future = os.path.join(tmp, "cfg", "future.yaml")
with open(p_future, "w", encoding="utf-8") as f:
    yaml.safe_dump({"schema_version": 99, "input": {"backend": "sendinput"},
                    "future_section": {"k": "v"}}, f, allow_unicode=True, sort_keys=False)
cfg_future = AppConfig.load(p_future)
check("未来版本可读、版本号保持", cfg_future.schema_version == 99 and cfg_future.input.backend == "sendinput")
check("未来版本的未知段保留", cfg_future.to_dict().get("future_section") == {"k": "v"})
cfg_future.save(os.path.join(tmp, "cfg", "future_saved.yaml"))
check("未来版本保存后版本号不被降级",
      read_yaml(os.path.join(tmp, "cfg", "future_saved.yaml")).get("schema_version") == 99)

# 读真实仓库的 configs/app.yaml（只读，不修改它）
real_app = os.path.join(ROOT, "configs", "app.yaml")
if os.path.exists(real_app):
    cfg_real = AppConfig.load(real_app)
    check("仓库 configs/app.yaml 可读且 schema_version 合理",
          isinstance(cfg_real, AppConfig) and cfg_real.schema_version >= 1)
else:
    check("仓库 configs/app.yaml 存在", False, real_app)

# ════════════════════════════════════════════════════════════════════════
print()
print("保存前校验")
print("-" * 56)

p_valid = os.path.join(tmp, "cfg", "valid.yaml")
base_cfg = AppConfig()
base_cfg.save(p_valid)
valid_before = read_text(p_valid)

bad_cfg = AppConfig()
bad_cfg.input.backend = "bogus"
problems = bad_cfg.validate()
check("validate 报出非法枚举", any("input.backend" in p for p in problems), str(problems))
check("save 校验失败抛 ConfigError", raises(ConfigError, bad_cfg.save, p_valid))
check("save 校验失败不动原文件", read_text(p_valid) == valid_before)

bad_cfg = AppConfig()
bad_cfg.behavior.jitter = "3"
check("validate 报出类型错误", any("behavior.jitter" in p for p in bad_cfg.validate()))
bad_cfg = AppConfig()
bad_cfg.behavior.click_delay_min = 1.0
check("validate 报出跨字段约束（min > max）",
      any("click_delay_min" in p for p in bad_cfg.validate()), str(bad_cfg.validate()))
bad_cfg = AppConfig()
bad_cfg.window.exe_names = ["ok", 1]
check("validate 报出列表元素类型错误", any("window.exe_names" in p for p in bad_cfg.validate()))
bad_cfg = AppConfig()
bad_cfg.enable_tasks = "abc"
check("validate 报出顶层列表类型错误", any("enable_tasks" in p for p in bad_cfg.validate()))
bad_cfg = AppConfig()
bad_cfg.schema_version = -1
check("validate 报出 schema_version 非法", any("schema_version" in p for p in bad_cfg.validate()))

p_create = os.path.join(tmp, "cfg", "should_not_exist.yaml")
bad_cfg2 = AppConfig()
bad_cfg2.capture.trigger_interval_ms = 0
check("save 校验失败不会创建文件", raises(ConfigError, bad_cfg2.save, p_create) and not os.path.exists(p_create))

fixed = AppConfig()
fixed.behavior.click_delay_min = 0.2
fixed.behavior.click_delay_max = 0.2
check("边界值（min == max）合法", fixed.validate() == [])
fixed.behavior.click_delay_min = -0.1
check("负的时间参数非法", any("click_delay_min" in p for p in fixed.validate()))

# ════════════════════════════════════════════════════════════════════════
print()
print("退出落盘（mark_dirty / flush_all / atexit）")
print("-" * 56)

p_flush = os.path.join(tmp, "cfg", "flush.yaml")
fcfg = AppConfig()
fcfg.save(p_flush)
fcfg = AppConfig.load(p_flush)
check("刚载入的配置不是 dirty", fcfg.is_dirty is False)
check("未改动时 flush_all 不写它", flush_all() == [], str(flush_all()))
check("pending_config_paths 为空", pending_config_paths() == [], str(pending_config_paths()))

fcfg.notify.enabled = True
fcfg.input.backend = "gamepad"
fcfg.mark_dirty()
check("mark_dirty 后 is_dirty 为 True", fcfg.is_dirty is True)
check("mark_dirty 后进入待落盘列表",
      os.path.normcase(os.path.abspath(p_flush)) in [os.path.normcase(p) for p in pending_config_paths()],
      str(pending_config_paths()))
saved_paths = flush_all()
check("flush_all 返回实际写入路径", len(saved_paths) == 1 and os.path.normcase(saved_paths[0]) == os.path.normcase(os.path.abspath(p_flush)), str(saved_paths))
check("flush_all 后改动真的落盘",
      read_yaml(p_flush)["notify"]["enabled"] is True and read_yaml(p_flush)["input"]["backend"] == "gamepad")
check("flush_all 后 dirty 清除、不再重复写", fcfg.is_dirty is False and flush_all() == [])

fresh = AppConfig()
fresh.mark_dirty()
check("没有路径的全新配置不产生待落盘路径", pending_config_paths() == [], str(pending_config_paths()))
check("没有路径的全新配置 flush_all 跳过", flush_all() == [])

# 真实子进程：改了、mark_dirty、不手动 save 直接退出 -> atexit 落盘
p_atexit = os.path.join(tmp, "cfg", "atexit.yaml")
acfg = AppConfig()
acfg.save(p_atexit)
child_code = (
    "import sys\n"
    f"sys.path.insert(0, {ROOT!r})\n"
    "from bso_gi.config import AppConfig\n"
    f"c = AppConfig.load({p_atexit!r})\n"
    "c.launch.args = '-windowed -popupwindow'\n"
    "c.window.hwnd = 4242\n"
    "c.mark_dirty()\n"
    "print('dirty', c.is_dirty)\n"
)
child = subprocess.run([sys.executable, "-c", child_code], capture_output=True, text=True, encoding="utf-8", errors="replace")
check("子进程正常退出（退出码 0）", child.returncode == 0, (child.stderr or "")[-300:])
check("子进程里 mark_dirty 生效", "dirty True" in (child.stdout or ""), child.stdout or "")
raw_atexit = read_yaml(p_atexit) if os.path.exists(p_atexit) else {}
check("子进程退出时 atexit 自动落盘",
      raw_atexit.get("launch", {}).get("args") == "-windowed -popupwindow"
      and raw_atexit.get("window", {}).get("hwnd") == 4242, str(raw_atexit.get("launch")))

# ════════════════════════════════════════════════════════════════════════
print()
print("DeviceStore（devices.json）")
print("-" * 56)

p_dev = os.path.join(tmp, "devices", "devices.json")
store = DeviceStore(path=p_dev)
check("devices.json 不存在时为空 store", store.profiles == {})
prof = DeviceProfile(window_title="蓝色星原", exe_name="azurpromilia.exe", client_size=(1920, 1080),
                     capture_backend="printwindow", input_backend="sendinput")
store.put(prof)
check("put 写出 devices.json、无 .tmp 残留",
      os.path.exists(p_dev) and tmp_leftovers(os.path.dirname(p_dev)) == [])
raw_dev = json.loads(read_text(p_dev))
prof_key = "azurpromilia.exe|1920x1080"
check("devices.json 是合法 JSON 且带 profile", prof_key in raw_dev and raw_dev[prof_key]["capture_backend"] == "printwindow")
check("verified_at 被填上", raw_dev[prof_key]["verified_at"] > 0)
store2 = DeviceStore(path=p_dev)
got = store2.get(DeviceProfile(exe_name="azurpromilia.exe", client_size=(1920, 1080)))
check("新 store 读回一致", got is not None and got.capture_backend == "printwindow"
      and tuple(got.client_size) == (1920, 1080) and got.window_title == "蓝色星原")

# 未知字段保留
raw_dev[prof_key]["future_field"] = {"k": 1}
with open(p_dev, "w", encoding="utf-8") as f:
    json.dump(raw_dev, f, ensure_ascii=False)
store3 = DeviceStore(path=p_dev)
store3.put(DeviceProfile(exe_name="other.exe", client_size=(1280, 720)))
raw_dev2 = json.loads(read_text(p_dev))
check("DeviceStore 保留 profile 里的未知字段", raw_dev2[prof_key].get("future_field") == {"k": 1}, str(raw_dev2.get(prof_key)))

# 坏文件不崩
p_dev_bad = os.path.join(tmp, "devices", "bad_devices.json")
with open(p_dev_bad, "w", encoding="utf-8") as f:
    f.write("{broken")
bad_store = DeviceStore(path=p_dev_bad)
check("坏 devices.json 不崩、按空处理", bad_store.profiles == {})
p_dev_list = os.path.join(tmp, "devices", "list_devices.json")
with open(p_dev_list, "w", encoding="utf-8") as f:
    f.write("[1, 2, 3]")
check("顶层不是对象的 devices.json 不崩", DeviceStore(path=p_dev_list).profiles == {})

# ════════════════════════════════════════════════════════════════════════
print()
print("任务配置（tasks/*.yaml）")
print("-" * 56)

orig_task_dir = config.TASK_DIR
config.TASK_DIR = os.path.join(tmp, "tasks")
try:
    task_data = {
        "enabled": True,
        "interval": 60.0,
        "max_runs": 3,
        "ocr": {"enabled": True, "min_stamina": 20},
        "unknown_section": {"keep": "我"},
        "备注": "中文键值",
    }
    tpath = save_task_config("demo_task", task_data)
    check("save_task_config 返回路径并在 TASK_DIR 下",
          os.path.normcase(os.path.dirname(os.path.abspath(tpath))) == os.path.normcase(os.path.abspath(config.TASK_DIR))
          and os.path.basename(tpath) == "demo_task.yaml")
    check("任务配置写文件、无 .tmp 残留",
          os.path.exists(tpath) and tmp_leftovers(config.TASK_DIR) == [])
    check("load_task_config 读回一致", load_task_config("demo_task") == task_data)
    check("任务配置保留中文与未知字段", read_yaml(tpath).get("unknown_section") == {"keep": "我"}
          and read_yaml(tpath).get("备注") == "中文键值")

    defaults = {
        "enabled": False,
        "max_runs": 1,
        "missing_top": "默认值",
        "ocr": {"enabled": False, "min_stamina": 5, "nested_default": "还在"},
        "unknown_section": {"default_only": 1},
    }
    merged = load_task_config("demo_task", defaults=defaults)
    check("defaults 合并：文件字段优先", merged["enabled"] is True and merged["max_runs"] == 3
          and merged["ocr"]["enabled"] is True and merged["ocr"]["min_stamina"] == 20)
    check("defaults 合并：缺字段用默认", merged["missing_top"] == "默认值" and merged["ocr"]["nested_default"] == "还在")
    check("defaults 合并：文件里的未知字段保留", merged["unknown_section"]["keep"] == "我" and merged["备注"] == "中文键值")
    check("defaults 合并：嵌套字典逐键合并（默认键 + 文件键都在）",
          merged["unknown_section"] == {"default_only": 1, "keep": "我"} and merged.get("interval") == 60.0)
    merged["ocr"]["min_stamina"] = 999
    check("每次 load 返回独立副本", load_task_config("demo_task", defaults=defaults)["ocr"]["min_stamina"] == 20)
    check("defaults 本身不被修改", defaults["ocr"]["min_stamina"] == 5)

    check("不存在的任务：无 defaults 返回 {}", load_task_config("no_such_task") == {})
    check("不存在的任务：带 defaults 返回 defaults 副本",
          load_task_config("no_such_task", defaults={"a": 1, "o": {"b": 2}}) == {"a": 1, "o": {"b": 2}})

    # 坏任务配置
    with open(os.path.join(config.TASK_DIR, "broken_task.yaml"), "w", encoding="utf-8") as f:
        f.write("enabled: [oops\n")
    check("坏任务配置不崩、回到 defaults",
          load_task_config("broken_task", defaults={"enabled": False, "x": 1}) == {"enabled": False, "x": 1})
    with open(os.path.join(config.TASK_DIR, "list_task.yaml"), "w", encoding="utf-8") as f:
        f.write("- 1\n- 2\n")
    check("顶层不是映射的任务配置不崩、回到 defaults",
          load_task_config("list_task", defaults={"x": 1}) == {"x": 1})
    with open(os.path.join(config.TASK_DIR, "empty_task.yaml"), "w", encoding="utf-8") as f:
        f.write("")
    check("空任务配置文件不崩、回到 defaults", load_task_config("empty_task", defaults={"x": 1}) == {"x": 1})

    # 保存前校验
    check("任务配置非映射被拒", raises(ConfigError, save_task_config, "bad_task", ["a", "b"]))
    check("任务配置非字符串键被拒", raises(ConfigError, save_task_config, "bad_task", {1: "x"}))
    check("任务配置嵌套非字符串键被拒", raises(ConfigError, save_task_config, "bad_task", {"a": {2: "x"}}))
    check("任务配置 NaN 被拒", raises(ConfigError, save_task_config, "bad_task", {"a": float("nan")}))
    check("任务配置不支持的类型被拒", raises(ConfigError, save_task_config, "bad_task", {"a": object()}))
    check("任务配置校验失败不留下文件", not os.path.exists(os.path.join(config.TASK_DIR, "bad_task.yaml")))
    check("任务名带路径分隔符被拒", raises(ValueError, save_task_config, "../evil", {"a": 1}))
    check("任务名带反斜杠被拒", raises(ValueError, load_task_config, "..\\evil"))
    check("空任务名被拒", raises(ValueError, save_task_config, "", {"a": 1}))

    # 没有 pyyaml 时落到 .json（兼容分支）
    with mock.patch.object(config, "yaml", None):
        jpath = save_task_config("json_fallback", {"enabled": True, "n": 2})
        check("无 pyyaml 时写 .json", jpath.endswith(".json") and os.path.exists(jpath))
        check("无 pyyaml 时 load 读 .json", load_task_config("json_fallback") == {"enabled": True, "n": 2})
finally:
    config.TASK_DIR = orig_task_dir

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
