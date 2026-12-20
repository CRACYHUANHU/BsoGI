"""第二批框架功能单测：配置方案 / 流程导入导出 / 坐标适配 / 宏 / 区域 / 无人值守。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml

from bso_gi.config import AppConfig
from bso_gi.input.coords import REFERENCE_SIZE, is_reference_size, scale_point, unscale_point
from bso_gi.win32.window import WindowInfo, pick_window_by_title
from bso_gi import profiles as prof_mod
from bso_gi import flow_io
from bso_gi import macro as macro_mod
from bso_gi import region_tool
from bso_gi import unattended
from bso_gi.schedules import ScheduleEntry, save_schedules

passed = 0
failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print(f"[FAIL] {name} {detail}")


def raises(fn, exc=Exception):
    try:
        fn()
    except exc:
        return True
    return False


tmp = tempfile.mkdtemp(prefix="bsogi-batch2-")
try:
    # ── 1. 配置方案 ──────────────────────────────────────────────
    cfg = os.path.join(tmp, "cfg")
    os.makedirs(os.path.join(cfg, "tasks"), exist_ok=True)
    os.makedirs(os.path.join(cfg, "flows"), exist_ok=True)
    (Path(cfg) / "app.yaml").write_text("ocr:\n  engine: auto\n", encoding="utf-8")
    (Path(cfg) / "onedragon.yaml").write_text("current: default\n", encoding="utf-8")
    (Path(cfg) / "tasks" / "t1.yaml").write_text("enabled: true\n", encoding="utf-8")
    (Path(cfg) / "flows" / "f1.yaml").write_text("name: f1\nsteps: []\n", encoding="utf-8")
    store = prof_mod.ProfileStore(cfg)
    check("方案名非法拒绝", raises(lambda: prof_mod.validate_profile_name("../x"), prof_mod.ProfileError))
    check("方案名中文允许", prof_mod.validate_profile_name("默认方案A") == "默认方案A")
    prof = store.save_current("A")
    check("新建方案 A", store.exists("A") and "app.yaml" in prof.files)
    (Path(cfg) / "app.yaml").write_text("ocr:\n  engine: rknn\n", encoding="utf-8")
    (Path(cfg) / "tasks" / "t2.yaml").write_text("enabled: false\n", encoding="utf-8")
    store.save_current("B")
    backup = store.activate("A")
    check("切换 A 恢复 app.yaml", "engine: auto" in (Path(cfg) / "app.yaml").read_text(encoding="utf-8"))
    check("切换 A 移除非方案的任务", not (Path(cfg) / "tasks" / "t2.yaml").exists())
    check("切换 A 写 active", store.current() == "A")
    check("切换前备份存在", os.path.isdir(backup))
    b_zip = os.path.join(tmp, "A.zip")
    store.export_profile("A", b_zip)
    check("导出方案 zip", zipfile.is_zipfile(b_zip))
    imp = store.import_profile(b_zip, name="C")
    check("导入方案 C", store.exists("C") and "app.yaml" in imp.files)
    check("删除方案 B", store.delete("B") and not store.exists("B"))
    bad_zip = os.path.join(tmp, "bad.zip")
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../evil.yaml", "x: 1")
    check("导入非法 zip 拒绝", raises(lambda: store.import_profile(bad_zip, name="BAD"), prof_mod.ProfileError))

    # ── 2. 流程 / 任务 / 一条龙 导入导出 ────────────────────────
    cfg2 = os.path.join(tmp, "cfg2")
    (Path(cfg2) / "tasks").mkdir(parents=True)
    (Path(cfg2) / "flows").mkdir(parents=True)
    (Path(cfg2) / "tasks" / "demo_task.yaml").write_text("enabled: true\ninterval: 30\n", encoding="utf-8")
    demo_flow = {
        "name": "demo_flow",
        "steps": [
            {"id": "s1", "recognize": {"type": "always"},
             "action": {"type": "wait_ms", "ms": 100}},
        ],
        "defaults": {"timeout": 5, "poll_interval": 0.5},
    }
    (Path(cfg2) / "flows" / "demo_flow.yaml").write_text(
        yaml.safe_dump(demo_flow, allow_unicode=True), encoding="utf-8")
    shutil.copy2(ROOT / "configs" / "onedragon.yaml", Path(cfg2) / "onedragon.yaml")
    check("列出任务配置", flow_io.list_task_configs(cfg2) == ["demo_task"])
    check("列出流程", flow_io.list_flows(cfg2) == ["demo_flow"])
    b_task = os.path.join(tmp, "task.json")
    flow_io.export_bundle(cfg2, "task", "demo_task", b_task)
    tdata = json.loads(Path(b_task).read_text(encoding="utf-8"))
    check("导出任务 json", tdata["format"] == "bso_gi.bundle" and tdata["name"] == "demo_task")
    b_flow = os.path.join(tmp, "flow.zip")
    flow_io.export_bundle(cfg2, "flow", "demo_flow", b_flow)
    check("导出流程 zip", zipfile.is_zipfile(b_flow))
    b_all = os.path.join(tmp, "all.zip")
    flow_io.export_bundle(cfg2, "all", "", b_all)
    check("导出全部 zip", zipfile.is_zipfile(b_all))
    b_one = os.path.join(tmp, "one.json")
    flow_io.export_bundle(cfg2, "onedragon", "", b_one)
    check("导出一条龙 json", json.loads(Path(b_one).read_text(encoding="utf-8"))["kind"] == "onedragon")
    cfg3 = os.path.join(tmp, "cfg3")
    (Path(cfg3) / "tasks").mkdir(parents=True)
    (Path(cfg3) / "flows").mkdir(parents=True)
    res = flow_io.import_bundle(b_all, cfg3)
    check("导入全部到空配置", "tasks/demo_task.yaml" in res.files and "flows/demo_flow.yaml" in res.files)
    check("导入任务内容", "interval: 30" in (Path(cfg3) / "tasks" / "demo_task.yaml").read_text(encoding="utf-8"))
    bad_bundle = os.path.join(tmp, "bad_bundle.zip")
    with zipfile.ZipFile(bad_bundle, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": "bso_gi.bundle", "version": 1, "kind": "all",
            "entries": [{"kind": "flow", "name": "badflow", "file": "files/flows/badflow.yaml"}]}))
        zf.writestr("files/flows/badflow.yaml", "name: badflow\nsteps: not-a-list\n")
    before = sorted(os.listdir(Path(cfg3) / "flows"))
    check("非法流程包拒绝", raises(lambda: flow_io.import_bundle(bad_bundle, cfg3), flow_io.BundleError))
    check("非法导入不改现状", sorted(os.listdir(Path(cfg3) / "flows")) == before)

    # ── 3. 坐标映射 / 标题选窗口 ────────────────────────────────
    check("参考尺寸原样", scale_point(960, 540, (1920, 1080)) == (960, 540))
    check("1280x720 映射参考坐标", scale_point(960, 540, (1280, 720)) == (640, 360))
    check("2560x1440 映射参考坐标", scale_point(960, 540, (2560, 1440)) == (1280, 720))
    check("unscale 往返", unscale_point(640, 360, (1280, 720)) == (960, 540))
    check("参考尺寸判断", is_reference_size((1920, 1080)) and not is_reference_size((1280, 720)))
    cands = [WindowInfo(hwnd=1, pid=1, title="蓝色星原：旅谣 - 角色甲", class_name="UnityWndClass", exe_name="azurpromilia.exe"),
             WindowInfo(hwnd=2, pid=2, title="蓝色星原：旅谣 - 角色乙", class_name="UnityWndClass", exe_name="azurpromilia.exe")]
    picked = pick_window_by_title(cands, "角色乙")
    check("按标题子串选窗口", picked is not None and picked.hwnd == 2)
    check("标题空返回 None", pick_window_by_title(cands, "") is None)
    check("标题无匹配返回 None", pick_window_by_title(cands, "不存在") is None)

    # ── 4. 宏录制 / 回放 ────────────────────────────────────────
    now = [0.0]
    rec = macro_mod.MacroRecorder("demo", clock=lambda: now[0])
    now[0] = 0.0
    rec.record_click(100, 200)
    now[0] = 0.5
    rec.record_key("enter")
    now[0] = 1.2
    rec.record_wait(0.25)
    rec.record_confirm("看结果")
    m = rec.to_macro()
    check("录制步骤数", len(m.steps) == 4)
    check("录制间隔", abs(m.steps[1].delay - 0.5) < 1e-6 and abs(m.steps[2].delay) < 1e-6)
    mdir = os.path.join(tmp, "macros")
    macro_mod.save_macro(m, directory=mdir)
    loaded = macro_mod.load_macro("demo", directory=mdir)
    check("宏存盘读回", loaded.name == "demo" and len(loaded.steps) == 4)
    check("列出宏", macro_mod.list_macros(mdir) == ["demo"])

    class FakeInput:
        def __init__(self):
            self.calls = []

        def click(self, x, y, button="left"):
            self.calls.append(("click", x, y, button))

        def key_press(self, vk=0, **kw):
            self.calls.append(("key", vk))

        def key_down(self, vk=0):
            pass

        def key_up(self, vk=0):
            pass

    import numpy as np

    def Frame(v):
        return np.full((8, 8, 3), int(v), dtype=np.uint8)

    fi = FakeInput()
    frames = iter([Frame(1), Frame(2)])
    res = macro_mod.replay_macro(loaded, fi, grab=lambda: next(frames, None),
                                 sleep=lambda s: None, frame_dir=os.path.join(tmp, "mf"),
                                 logger=lambda s: None)
    check("宏回放成功", res.ok and res.executed == 4 and res.total == 4, res.error)
    check("宏回放执行 click", ("click", 100, 200, "left") in fi.calls)
    check("宏回放截图确认点", len(res.frames) == 1 and os.path.isfile(res.frames[0]))
    fi2 = FakeInput()
    res2 = macro_mod.replay_macro(loaded, fi2, grab=lambda: Frame(3),
                                  verify=lambda frame, st: False,
                                  sleep=lambda s: None, frame_dir=os.path.join(tmp, "mf"))
    check("宏验证失败停住", (not res2.ok) and res2.failed_step == 3 and res2.executed == 3, str(res2))
    fi3 = FakeInput()
    res3 = macro_mod.replay_macro(loaded, fi3, grab=lambda: Frame(3), dry_run=True,
                                  sleep=lambda s: None, frame_dir=os.path.join(tmp, "mf"))
    check("宏 dry_run 不发输入", res3.ok and len(fi3.calls) == 0)
    check("坏宏文件报错", raises(lambda: macro_mod.Macro.from_dict({"name": "", "steps": []}), macro_mod.MacroError))

    # ── 5. 区域标定 ─────────────────────────────────────────────
    check("区域归一化（反向拖选）", region_tool.normalize_region(300, 400, 100, 200) == (100, 200, 200, 200))
    check("区域格式化", region_tool.format_region(100, 200, 300, 250) == "100,200,200,50")
    check("区域裁剪", region_tool.clamp_region(-10, -5, 2000, 1200, 1920, 1080) == (0, 0, 1920, 1080))
    check("区域点集", region_tool.region_from_points([(10, 20), (110, 80)]) == (10, 20, 100, 60))

    # ── 6. 无人值守 ─────────────────────────────────────────────
    cfg4 = os.path.join(tmp, "cfg4")
    os.makedirs(cfg4, exist_ok=True)
    (Path(cfg4) / "app.yaml").write_text(yaml.safe_dump({"unattended": {
        "enabled": True, "stay_for_schedules": True, "auto_restart": True,
        "max_restarts": 2, "restart_cooldown": 30}}), encoding="utf-8")
    save_schedules([ScheduleEntry(name="早班", time="08:00", action="run_pipeline", enabled=True),
                    ScheduleEntry(name="停用", time="09:00", action="run_pipeline", enabled=False)], cfg4)
    d = unattended.decide_after_pipeline(True, cfg4, now=datetime(2026, 12, 21, 7, 0))
    check("成功后定时任务保持", d["action"] == "stay" and d["next_run"] == "2026-12-21T08:00" and d["count"] == 1, str(d))
    d2 = unattended.decide_after_pipeline(False, cfg4, restarts_done=0)
    check("异常后自动重启", d2["action"] == "restart" and d2["delay"] == 30 and d2["restart_index"] == 1, str(d2))
    d3 = unattended.decide_after_pipeline(False, cfg4, restarts_done=2)
    check("重启达上限停止", d3["action"] == "stop")
    cfg5 = os.path.join(tmp, "cfg5")
    os.makedirs(cfg5, exist_ok=True)
    save_schedules([ScheduleEntry(name="早班", time="08:00", action="run_pipeline", enabled=False)], cfg5)
    d4 = unattended.decide_after_pipeline(True, cfg5)
    check("成功后无启用任务结束", d4["action"] == "none")
    d5 = unattended.decide_after_pipeline(False, cfg5, restarts_done=0)
    check("默认不自动重启", d5["action"] == "stop")
    nxt = unattended.next_run_after([ScheduleEntry(name="周末", time="23:30", action="run_pipeline",
                                                   enabled=True, days=(6, 7))],
                                    datetime(2026, 12, 21, 22, 0))
    check("下次计划跳过未到周日", nxt == datetime(2026, 12, 26, 23, 30), str(nxt))
    ac = AppConfig.load(os.path.join(cfg4, "app.yaml"))
    check("config 读取 unattended", ac.unattended.max_restarts == 2 and ac.unattended.auto_restart is True)
    real = AppConfig.load(ROOT / "configs" / "app.yaml")
    check("正式 app.yaml 校验通过", real.validate() == [] and real.unattended.stay_for_schedules is True)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"通过 {passed} 项，失败 {failed} 项")
print("全部通过" if failed == 0 else "有失败项")
sys.exit(1 if failed else 0)
