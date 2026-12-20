"""测试 GUI 能否构建（不进入 mainloop，不进事件循环）。

之前用 `root.mainloop()` + `after(destroy)` 的方式测，在非交互环境下会卡住；
这里改成只 `update()` 一次，验证控件树建好了就行。

用法::

    python tests/test_gui.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


print("GUI 构建")
print("-" * 50)

try:
    import tkinter as tk
except ImportError:
    print("  没有 tkinter，跳过")
    sys.exit(0)

import gui_tk

root = tk.Tk()
root.withdraw()  # 不显示窗口，只建控件
app = gui_tk.AppFrame(root)
root.update_idletasks()

check("AppFrame 建好了", app is not None)

# 首页：8 个导航入口（启动 / 实时触发 / 独立任务 / 一条龙 /
# 运行日志 / 环境检测 / 设置 / 开发者（最下面））
check("有左侧导航按钮", hasattr(app, "_nav_buttons") and len(app._nav_buttons) == 8,
      str(getattr(app, "_nav_buttons", None) and len(app._nav_buttons)))
check("有 8 个主页面 + 旧页签别名", hasattr(app, "_pages") and len(app._pages) == 11,
      str(getattr(app, "_pages", None) and len(app._pages)))
names = list(app._nav_buttons.keys())
check("页面键名完整（开发者单独一项在导航最下面）",
      names == ["home", "trigger", "tasks", "pipeline", "log", "status", "settings", "developer"],
      str(names))
check("首页和旧页签容器都存在",
      all(k in app._pages for k in ("home", "status", "task", "log", "tool")))
check("开发者页承载原辅助操控整页工具（tools/tool 是 developer 别名）",
      app._pages["developer"] is app._pages["tools"] is app._pages["tool"] and hasattr(app, "txt_tool"))

# 切换页面不抛异常
try:
    app._show_page("task")
    root.update_idletasks()
    app._show_page("status")
    ok_switch = True
except Exception as e:  # noqa: BLE001
    ok_switch = False
check("切换页面不抛异常", ok_switch)

# 图标是否设置（assets/bso.ico 存在时应挂上）
check("窗口图标资源存在",
      os.path.exists(os.path.join(ROOT, "assets", "bso.ico")))

check("任务树存在", hasattr(app, "tree"))
check("日志框存在", hasattr(app, "txt_log"))
check("工具输出框存在", hasattr(app, "txt_tool"))
check("抓图下拉存在", hasattr(app, "var_capture"))
check("输入下拉存在", hasattr(app, "var_input"))

# 任务列表应当被填上内置任务
app._reload_tasks()
root.update_idletasks()
rows = app.tree.get_children()
check("任务列表有内容", len(rows) >= 6, f"{len(rows)} 行")
check("包含 open_game 且 self_check 已隐藏", "open_game" in rows and "self_check" not in rows, str(list(rows)[:3]))

# 状态刷新不应抛异常（内部起线程，等一小会儿）
app._refresh_status()
root.update_idletasks()
check("状态刷新不抛异常", True)

root.destroy()

# ══ 一条龙配置界面 / 独立任务配置弹窗 / 实时触发（临时 configs，不碰真实配置）══
print("\n配置界面（临时 configs）")
import shutil
import tempfile
import time

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

tmp_cfg = tempfile.mkdtemp(prefix="bso_gui_cfg_")
tmp_empty = tempfile.mkdtemp(prefix="bso_gui_empty_")
os.makedirs(os.path.join(tmp_cfg, "tasks"))
real_tasks_dir = os.path.join(ROOT, "configs", "tasks")
for _fn in os.listdir(real_tasks_dir):
    if _fn.endswith(".yaml"):
        shutil.copy(os.path.join(real_tasks_dir, _fn), os.path.join(tmp_cfg, "tasks", _fn))
with open(os.path.join(tmp_cfg, "triggers.yaml"), "w", encoding="utf-8") as _f:
    _f.write("triggers:\n"
             "  - name: test_claim_rewards\n"
             "    label: 测试自动领取\n"
             "    description: 看到主界面就领\n"
             "    enabled: false\n"
             "  - name: test_auto_home\n"
             "    label: 测试自动家园\n"
             "    enable: true\n")
with open(os.path.join(tmp_cfg, "triggers_hotkey.yaml"), "w", encoding="utf-8") as _f:
    _f.write("triggers:\n  test_hotkey_claim:\n    label: 测试热键领取\n    switch: false\n")
with open(os.path.join(tmp_cfg, "app.yaml"), "w", encoding="utf-8") as _f:
    _f.write(
        "capture:\n"
        "  backend: dxgi\n"
        "  trigger_interval_ms: 80\n"
        "input:\n"
        "  backend: sendinput\n"
        "window:\n"
        "  title_keywords:\n"
        "  - 蓝色星原\n"
        "  hwnd: 0\n"
        "launch:\n"
        "  path: 'F:\\TestGame'\n"
        "  args: '-popupwindow -screen-width 1280 -screen-height 720'\n"
        "  auto_enter: false\n"
        "  start_with_bot: false\n"
        "notify:\n"
        "  enabled: true\n"
        "hotkey:\n"
        "  enabled: true\n"
        "  start: ctrl+alt+f1\n"
        "  stop: ctrl+alt+f2\n"
        "  pause: ctrl+alt+f3\n"
        "  screenshot: ctrl+alt+f4\n")

root2 = tk.Tk()
root2.withdraw()
app2 = gui_tk.AppFrame(root2, config_dir=tmp_cfg)
root2.update_idletasks()

# 设置页「检查更新」控件
check("设置页有检查更新（当前版本/检查更新按钮/下载页按钮/状态标签）",
      all(hasattr(app2, _a) for _a in (
          "lbl_update_version", "btn_check_update", "btn_update_download", "lbl_update_status")))
check("当前版本从 bso_gi.__version__ 读取",
      gui_tk.app_version() in app2.lbl_update_version.cget("text"),
      app2.lbl_update_version.cget("text"))
# 纯逻辑：已是最新 / 发现新版本 / 网络失败（不真正联网）
import gui_tk as _gt
_cur = _gt.app_version()
_info_new = app2._apply_update_result(_cur, {"tag_name": "v9.9.9", "name": "新版本", "html_url": "https://example.com/dl"})
check("检查更新：发现新版本 → 显示 发现新版本 v9.9.9 + 记录下载页 URL",
      _info_new.get("has_update") is True and "发现新版本" in app2.lbl_update_status.cget("text")
      and "v9.9.9" in app2.lbl_update_status.cget("text")
      and app2._update_download_url == "https://example.com/dl", app2.lbl_update_status.cget("text"))
_opened = []
_old_open = _gt.webbrowser.open
_gt.webbrowser.open = lambda url: (_opened.append(url), True)[1]
try:
    _ok_dl = app2._open_update_download()
finally:
    _gt.webbrowser.open = _old_open
check("打开下载页按钮 → webbrowser.open(html_url)", _ok_dl is True and _opened == ["https://example.com/dl"], str(_opened))
_info_latest = app2._apply_update_result(_cur, {"tag_name": "v0.0.1", "name": "", "html_url": "https://example.com/x"})
check("检查更新：版本不旧 → 已是最新 v当前版本",
      _info_latest.get("has_update") is False and f"已是最新 v{_cur}" in app2.lbl_update_status.cget("text"),
      app2.lbl_update_status.cget("text"))
_info_err = app2._apply_update_result(_cur, None, "URLError: offline")
check("检查更新：网络失败 → 提示检查更新失败、不崩、下载 URL 清空",
      _info_err.get("has_update") is False and "检查更新失败" in app2.lbl_update_status.cget("text")
      and app2._update_download_url == "", app2.lbl_update_status.cget("text"))
app2._apply_update_result(_cur, {"tag_name": "v9.9.9", "name": "", "html_url": "https://example.com/dl"})

# 页面能切过去
_ok_switch = True
try:
    for _key in ("pipeline", "trigger", "tasks", "developer", "tools"):
        app2._show_page(_key)
        root2.update_idletasks()
except Exception as _e:  # noqa: BLE001
    _ok_switch = False
    print(f"        切换异常: {_e}")
check("新页面切换不抛异常", _ok_switch)

# ── 启动页：截图器设置 / 窗口选择 / 启动参数 / 启动开关 ─────────────────
print("\n启动页设置")
check("启动页有截图器设置与窗口选择控件",
      all(hasattr(app2, _a) for _a in (
          "var_capture_mode", "cb_capture_mode", "var_trigger_ms", "ent_trigger_ms",
          "btn_test_capture", "btn_select_window", "lbl_selected_window", "lbl_capture_result")))
check("截屏模式从 app.yaml 读出来（DXGI）",
      app2.var_capture_mode.get() == "DXGI", app2.var_capture_mode.get())
check("触发器间隔从 app.yaml 读出来（80）",
      app2.var_trigger_ms.get() == "80", app2.var_trigger_ms.get())
check("启动页有游戏安装位置 / 启动参数 / 自动进入游戏 / 同时启动游戏(置灰)",
      all(hasattr(app2, _a) for _a in (
          "ent_game", "ent_launch_args", "var_launch_args", "var_auto_enter",
          "var_start_with_bot", "chk_start_with_bot")))
check("游戏安装位置从 app.yaml launch.path 预填",
      app2.ent_game.get() == r"F:\TestGame", app2.ent_game.get())
check("启动参数从 app.yaml launch.args 预填",
      app2.var_launch_args.get() == "-popupwindow -screen-width 1280 -screen-height 720",
      app2.var_launch_args.get())
check("自动进入游戏从 app.yaml 读（false）", app2.var_auto_enter.get() is False)
check("同时启动游戏开关置灰（无效）",
      str(app2.chk_start_with_bot.cget("state")) == "disabled")

app2.var_capture_mode.set("BitBlt")
app2._on_capture_mode_change()
_cfg = gui_tk.load_app_cfg(tmp_cfg)
check("截屏模式写回 app.yaml capture.backend=bitblt（其它字段保留）",
      (_cfg.get("capture") or {}).get("backend") == "bitblt"
      and (_cfg.get("capture") or {}).get("trigger_interval_ms") == 80
      and (_cfg.get("input") or {}).get("backend") == "sendinput", str(_cfg.get("capture")))
app2.var_trigger_ms.set("120")
app2._on_trigger_ms_change()
_cfg = gui_tk.load_app_cfg(tmp_cfg)
check("触发器间隔写回 app.yaml capture.trigger_interval_ms",
      (_cfg.get("capture") or {}).get("trigger_interval_ms") == 120)
app2.var_trigger_ms.set("abc")
_bad_ms = app2._on_trigger_ms_change()
check("非法触发器间隔被拒绝并恢复",
      _bad_ms is False and app2.var_trigger_ms.get() == "120", app2.var_trigger_ms.get())

app2.var_launch_args.set("-gui-test-arg")
app2._save_launch_args()
_cfg = gui_tk.load_app_cfg(tmp_cfg)
check("启动参数写回 app.yaml launch.args",
      (_cfg.get("launch") or {}).get("args") == "-gui-test-arg", str(_cfg.get("launch")))
app2.var_auto_enter.set(True)
app2._save_launch_flags()
_cfg = gui_tk.load_app_cfg(tmp_cfg)
check("自动进入游戏开关写回 app.yaml launch.auto_enter",
      (_cfg.get("launch") or {}).get("auto_enter") is True)

from types import SimpleNamespace
_fake_win = SimpleNamespace(hwnd=0x1234, title="GUI测试窗口", exe_name="AzurPromilia.exe",
                            client_size=(1920, 1080))
_ok_sel = app2._select_window(_fake_win)
_cfg = gui_tk.load_app_cfg(tmp_cfg)
_win = _cfg.get("window") or {}
check("选择窗口写回 window.hwnd + window.title_keywords",
      _ok_sel and _win.get("hwnd") == 0x1234 and _win.get("title_keywords") == ["GUI测试窗口"],
      str(_win))
check("目标窗口标签更新为手动", "手动" in app2.lbl_selected_window.cget("text"),
      app2.lbl_selected_window.cget("text"))

_res_txt = app2._apply_capture_result({"ok": True, "w": 1920, "h": 1080, "ms": 42.5, "backend": "dxgi"})
check("抓图测试结果显示尺寸 / 耗时",
      "1920x1080" in _res_txt and "42.5" in _res_txt
      and app2.lbl_capture_result.cget("text") == _res_txt, _res_txt)
_err = app2._capture_test_sync(None, "auto")
check("没有窗口时抓图测试返回错误不崩",
      _err.get("ok") is False and bool(_err.get("error")), str(_err))

# ── 设置页：通知 / 快捷键 ─────────────────────────────────────────────
print("\n设置页：通知 / 快捷键")
check("通知开关从 app.yaml 读（true）", app2.var_notify_enabled.get() is True)
check("快捷键从 app.yaml 读出来",
      (app2.var_hk_start.get(), app2.var_hk_stop.get(),
       app2.var_hk_pause.get(), app2.var_hk_screenshot.get())
      == ("ctrl+alt+f1", "ctrl+alt+f2", "ctrl+alt+f3", "ctrl+alt+f4"),
      str((app2.var_hk_start.get(), app2.var_hk_stop.get())))
check("通知提示文字控件存在", hasattr(app2, "chk_notify"))
_ok_notify = app2._notify("测试通知内容")
check("通知开启时写一条运行日志",
      _ok_notify is True and any("通知：测试通知内容" in str(x) for x in list(app2.log_q.queue)))
app2.var_notify_enabled.set(False)
app2._save_notify_setting()
_cfg = gui_tk.load_app_cfg(tmp_cfg)
check("通知开关写回 app.yaml notify.enabled=False",
      (_cfg.get("notify") or {}).get("enabled") is False)
check("通知关闭时 _notify 不输出", app2._notify("不应出现") is False)

app2.var_hk_start.set("ctrl+alt+shift+1")
app2.var_hk_stop.set("ctrl+alt+shift+2")
app2.var_hk_pause.set("ctrl+alt+shift+3")
app2.var_hk_screenshot.set("ctrl+alt+shift+4")
_ok_hk = app2._save_hotkeys()
_cfg = gui_tk.load_app_cfg(tmp_cfg)
_hk = _cfg.get("hotkey") or {}
check("快捷键写回 app.yaml hotkey.start/stop/pause/screenshot",
      _ok_hk and _hk.get("start") == "ctrl+alt+shift+1"
      and _hk.get("stop") == "ctrl+alt+shift+2"
      and _hk.get("pause") == "ctrl+alt+shift+3"
      and _hk.get("screenshot") == "ctrl+alt+shift+4", str(_hk))
check("首页热键条跟着更新",
      "ctrl+alt+shift+1" in app2.lbl_hotkey_strip.cget("text"),
      app2.lbl_hotkey_strip.cget("text"))
app2.var_hk_start.set("")
_empty_hk = app2._save_hotkeys()
check("空快捷键被拒绝", _empty_hk is False)
app2.var_hk_start.set("ctrl+alt+shift+1")

# ── 一条龙：左栏任务列表 ─────────────────────────────────────────────
order = list(app2._pipe_cfg().get("order", []))
names = [r["name"] for r in app2._pipeline_rows]
check("一条龙左栏任务行 = onedragon.yaml 的 order", names == order, f"{names} vs {order}")
check("一条龙任务行有 序号 / 拖动把手 / 启用开关",
      bool(app2._pipeline_rows) and all(
          r.get("seq") is not None and r.get("handle") is not None and r.get("check") is not None
          for r in app2._pipeline_rows))
check("一条龙顶部有 ▶ 运行 与 + 添加任务",
      hasattr(app2, "btn_pipeline_run") and hasattr(app2, "cb_dragon_cfg"))
check("配置下拉默认是「默认配置」",
      app2.var_dragon_cfg.get() == "默认配置"
      and "默认配置" in tuple(app2.cb_dragon_cfg.cget("values")),
      app2.var_dragon_cfg.get())

# ── 一条龙：右栏配置卡片 ─────────────────────────────────────────────
cards = app2._pipeline_cards
check("配置卡片按任务分组", list(cards.keys()) == order, str(list(cards.keys())))
_kinds = set()
for _c in cards.values():
    for _row in _c["rows"]:
        _kinds.add(_row["spec"].kind)
check("参数控件类型含 开关 / 数字 / 下拉", {"bool", "int", "choice"} <= _kinds, str(_kinds))
_hb_keys = [r["spec"].key for r in cards["home_base"]["rows"]]
check("home_base 卡片含 feed_enabled / feed_golden",
      "feed_enabled" in _hb_keys and "feed_golden" in _hb_keys, str(_hb_keys))
_ob_keys = [r["spec"].key for r in cards["order_board"]["rows"]]
check("order_board 卡片含 produce / refresh_enabled / max_orders / icon_dy",
      all(k in _ob_keys for k in ("produce", "refresh_enabled", "max_orders", "icon_dy")),
      str(_ob_keys))
app2._toggle_pipeline_card("home_base")
root2.update_idletasks()
check("参数卡片可以展开",
      cards["home_base"]["open"] and cards["home_base"]["body"].winfo_manager() == "pack")
app2._toggle_pipeline_card("home_base")
root2.update_idletasks()
check("参数卡片可以收起",
      not cards["home_base"]["open"] and cards["home_base"]["body"].winfo_manager() == "")

# ── 一条龙：顺序 / 启用写回 onedragon.yaml ────────────────────────────
_dragon_file = os.path.join(tmp_cfg, "onedragon.yaml")
app2._pipeline_set_enabled("daily_commission", True)
_d = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("启用开关写回 onedragon.yaml",
      _d["configs"]["默认配置"]["enabled"].get("daily_commission") is True)

app2._pipeline_move("order_board", 0)
_d = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("调整顺序（拖动/移动）写回 onedragon.yaml",
      _d["configs"]["默认配置"]["order"][0] == "order_board",
      str(_d["configs"]["默认配置"]["order"][:3]))
check("调整顺序后左栏行跟着变",
      [r["name"] for r in app2._pipeline_rows][0] == "order_board")

_ok_add = app2._pipeline_add_task("example")
_ok_rm = app2._pipeline_remove_task("example")
_d = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("+ 添加任务 / 移除任务写回 onedragon.yaml",
      _ok_add and _ok_rm and "example" not in _d["configs"]["默认配置"]["order"])
check("未知任务加不进去", app2._pipeline_add_task("no_such_task") is False)

# ── 一条龙：配置的新建 / 重命名 / 删除 ────────────────────────────────
_ok_new = app2._dragon_new("测试配置")
check("新建配置",
      _ok_new and app2._pipeline_cfg == "测试配置"
      and "测试配置" in tuple(app2.cb_dragon_cfg.cget("values")),
      app2._pipeline_cfg)
_ok_ren = app2._dragon_rename("改名配置")
_d = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("重命名配置写回 onedragon.yaml",
      _ok_ren and "改名配置" in _d["configs"] and "测试配置" not in _d["configs"]
      and _d.get("current") == "改名配置", str(list(_d["configs"])))
_ok_del = app2._dragon_delete()
_d = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("删除配置写回 onedragon.yaml",
      _ok_del and "改名配置" not in _d["configs"] and _d.get("current") == "默认配置",
      f"{_ok_del} {list(_d['configs'])}")

# ── 一条龙 v2：GUI 读写委托 OneDragonConfig（schema_version / params / after_action / on_failure）──
_d0 = _d.get("configs", {}).get("默认配置", {})
check("GUI 写出的 onedragon.yaml 是 v2（schema_version=2 / params / after_action / on_failure）",
      _d.get("schema_version") == 2 and isinstance(_d0.get("params"), dict)
      and _d0.get("after_action") == "" and _d0.get("on_failure") == "continue",
      str((_d.get("schema_version"), sorted(_d0.keys()))))
_od_cfg2 = app2._pipe_cfg()
_od_cfg2["params"] = {"home_base": {"feed_enabled": False}}
_od_cfg2["after_action"] = "stop"
_od_cfg2["on_failure"] = "stop"
app2._save_dragon()
_od_round = gui_tk.load_onedragon(tmp_cfg)
_d_r = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("params / after_action / on_failure 经 GUI 保存 + load_onedragon 往返不丢",
      _od_round["configs"]["默认配置"]["params"] == {"home_base": {"feed_enabled": False}}
      and _od_round["configs"]["默认配置"]["after_action"] == "stop"
      and _od_round["configs"]["默认配置"]["on_failure"] == "stop"
      and _d_r["configs"]["默认配置"]["params"] == {"home_base": {"feed_enabled": False}}
      and _d_r["configs"]["默认配置"]["after_action"] == "stop"
      and _d_r["configs"]["默认配置"]["on_failure"] == "stop",
      str(_od_round["configs"]["默认配置"]))
_od_cfg2["params"] = {}
_od_cfg2["after_action"] = ""
_od_cfg2["on_failure"] = "continue"
app2._save_dragon()

# v1 → v2 自动迁移（临时目录）
_tmp_mig = tempfile.mkdtemp(prefix="bso_gui_mig_")
with open(os.path.join(_tmp_mig, "onedragon.yaml"), "w", encoding="utf-8") as _fm:
    _fm.write("current: 默认配置\n"
              "configs:\n"
              "  默认配置:\n"
              "    order: [open_game, self_check, claim_rewards]\n"
              "    enabled: {open_game: true, self_check: false, claim_rewards: true}\n"
              "  晚间:\n"
              "    order: [home_base, combat]\n"
              "    enabled: {home_base: true, combat: false}\n")
_od_mig = gui_tk.load_onedragon(_tmp_mig)
check("load_onedragon：v1 自动迁成 v2（schema_version / params / after_action / on_failure）",
      _od_mig.get("schema_version") == 2
      and _od_mig.get("current") == "默认配置"
      and _od_mig["configs"]["默认配置"]["order"] == ["open_game", "self_check", "claim_rewards"]
      and _od_mig["configs"]["默认配置"]["enabled"] == {
          "open_game": True, "self_check": False, "claim_rewards": True}
      and _od_mig["configs"]["默认配置"]["params"] == {}
      and _od_mig["configs"]["默认配置"]["after_action"] == ""
      and _od_mig["configs"]["默认配置"]["on_failure"] == "continue"
      and "晚间" in _od_mig["configs"]
      and _od_mig["configs"]["晚间"]["order"] == ["home_base", "combat"],
      str(_od_mig)[:300])
_od_short = gui_tk.normalize_onedragon(
    {"order": ["home_base", "self_check"],
     "enabled": {"home_base": True, "self_check": False}}, _tmp_mig)
check("normalize_onedragon：顶层旧简式迁成 v2 的「默认配置」",
      _od_short.get("schema_version") == 2 and _od_short.get("current") == "默认配置"
      and _od_short["configs"]["默认配置"]["order"] == ["home_base", "self_check"]
      and _od_short["configs"]["默认配置"]["enabled"] == {"home_base": True, "self_check": False}
      and _od_short["configs"]["默认配置"]["params"] == {}, str(_od_short))
shutil.rmtree(_tmp_mig, ignore_errors=True)

# ── 一条龙 v2 选项下拉：完成后动作 / 失败策略（写回 onedragon.yaml + 读回显示）──
check("一条龙右栏有 完成后动作 / 失败策略 两个下拉",
      all(hasattr(app2, _a) for _a in (
          "var_dragon_after_action", "cb_dragon_after_action",
          "var_dragon_on_failure", "cb_dragon_on_failure")))
_af_vals = tuple(app2.cb_dragon_after_action.cget("values"))
_fs_vals = tuple(app2.cb_dragon_on_failure.cget("values"))
check("下拉选项：完成后动作=留空/stop/wait；失败策略=continue/stop",
      len(_af_vals) == 3 and any("留空" in v for v in _af_vals)
      and any(v.startswith("stop") for v in _af_vals)
      and any(v.startswith("wait") for v in _af_vals)
      and len(_fs_vals) == 2 and any(v.startswith("continue") for v in _fs_vals)
      and any(v.startswith("stop") for v in _fs_vals),
      f"{_af_vals} / {_fs_vals}")
check("默认显示：完成后动作=留空、失败策略=continue",
      "留空" in app2.var_dragon_after_action.get()
      and "continue" in app2.var_dragon_on_failure.get(),
      f"{app2.var_dragon_after_action.get()} / {app2.var_dragon_on_failure.get()}")
_ok_af = app2._set_dragon_after_action("stop")
_ok_fs = app2._set_dragon_on_failure("stop")
_d_opt = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("两个下拉改成 stop/stop → 写回 onedragon.yaml 的 after_action / on_failure",
      _ok_af and _ok_fs
      and _d_opt["configs"]["默认配置"].get("after_action") == "stop"
      and _d_opt["configs"]["默认配置"].get("on_failure") == "stop",
      str(_d_opt["configs"]["默认配置"]))
app2._refresh_pipeline_all()
check("刷新后下拉回填当前值（stop / stop）",
      "stop" in app2.var_dragon_after_action.get()
      and "stop" in app2.var_dragon_on_failure.get(),
      f"{app2.var_dragon_after_action.get()} / {app2.var_dragon_on_failure.get()}")
check("改下拉后立即可被 load_onedragon 读回",
      gui_tk.load_onedragon(tmp_cfg)["configs"]["默认配置"]["after_action"] == "stop"
      and gui_tk.load_onedragon(tmp_cfg)["configs"]["默认配置"]["on_failure"] == "stop")
app2._set_dragon_after_action("wait")
_d_opt2 = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("完成后动作改成 wait 写回", _d_opt2["configs"]["默认配置"].get("after_action") == "wait")
app2._set_dragon_after_action("")
app2._set_dragon_on_failure("continue")
_d_opt3 = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("改回 留空 / continue 写回（空串 / continue）",
      _d_opt3["configs"]["默认配置"].get("after_action") == ""
      and _d_opt3["configs"]["默认配置"].get("on_failure") == "continue",
      str(_d_opt3["configs"]["默认配置"]))

# 新建一套配置 → 改选项 → 切回再切走：下拉跟着各配置回填，互不串写
_ok_newopt = app2._dragon_new("选项验证")
_ok_af2 = app2._set_dragon_after_action("wait")
_ok_fs2 = app2._set_dragon_on_failure("stop")
app2.var_dragon_cfg.set("默认配置")
app2._on_dragon_config_change()
check("切换配置后下拉回填该配置的值（默认配置=留空/continue）",
      app2._pipeline_cfg == "默认配置"
      and "留空" in app2.var_dragon_after_action.get()
      and "continue" in app2.var_dragon_on_failure.get(),
      f"{app2.var_dragon_after_action.get()} / {app2.var_dragon_on_failure.get()}")
app2.var_dragon_cfg.set("选项验证")
app2._on_dragon_config_change()
check("切回「选项验证」：下拉显示 wait / stop",
      _ok_newopt and _ok_af2 and _ok_fs2
      and "wait" in app2.var_dragon_after_action.get()
      and "stop" in app2.var_dragon_on_failure.get(),
      f"{app2.var_dragon_after_action.get()} / {app2.var_dragon_on_failure.get()}")
_d_opt4 = yaml.safe_load(open(_dragon_file, encoding="utf-8"))
check("切换配置不改写各自的选项（值在 onedragon.yaml 里分开保存）",
      _d_opt4["configs"]["选项验证"]["after_action"] == "wait"
      and _d_opt4["configs"]["选项验证"]["on_failure"] == "stop"
      and _d_opt4["configs"]["默认配置"]["after_action"] == ""
      and _d_opt4["configs"]["默认配置"]["on_failure"] == "continue",
      str({k: (v.get("after_action"), v.get("on_failure"))
           for k, v in _d_opt4["configs"].items()}))
_ok_delopt = app2._dragon_delete()
check("清理「选项验证」配置并回到默认配置", _ok_delopt and app2._pipeline_cfg == "默认配置")

# ── 任务参数写回 configs/tasks/<name>.yaml ────────────────────────────
app2._apply_task_params("home_base", {"feed_enabled": True, "load_timeout": 90})
_hb = yaml.safe_load(open(os.path.join(tmp_cfg, "tasks", "home_base.yaml"), encoding="utf-8"))
check("home_base 参数写回 YAML",
      _hb.get("feed_enabled") is True and _hb.get("load_timeout") == 90, str(_hb))

app2._apply_task_params("order_board", {"produce": False, "refresh_enabled": False,
                                        "max_orders": 2, "icon_dy": -130})
_ob = yaml.safe_load(open(os.path.join(tmp_cfg, "tasks", "order_board.yaml"), encoding="utf-8"))
check("order_board 参数写回 YAML",
      _ob.get("produce") is False and _ob.get("refresh_enabled") is False
      and _ob.get("max_orders") == 2 and _ob.get("icon_dy") == -130,
      str({k: _ob.get(k) for k in ("produce", "refresh_enabled", "max_orders", "icon_dy")}))

_bad_range = _bad_type = False
try:
    app2._apply_task_params("order_board", {"max_orders": 9})
except ValueError:
    _bad_range = True
try:
    app2._apply_task_params("order_board", {"icon_dy": "abc"})
except ValueError:
    _bad_type = True
_ob2 = yaml.safe_load(open(os.path.join(tmp_cfg, "tasks", "order_board.yaml"), encoding="utf-8"))
check("越界 / 非数字被拒绝且不写坏 YAML",
      _bad_range and _bad_type and _ob2.get("max_orders") == 2 and _ob2.get("icon_dy") == -130,
      f"range={_bad_range} type={_bad_type} now={_ob2.get('max_orders')},{_ob2.get('icon_dy')}")

app2._apply_task_params("self_check", {"probe_point": "0.4, 0.3",
                                       "anchors": "hud_minimap, hud_skillbar"})
_sc = yaml.safe_load(open(os.path.join(tmp_cfg, "tasks", "self_check.yaml"), encoding="utf-8"))
check("point / csv 参数类型正确",
      _sc.get("probe_point") == [0.4, 0.3]
      and _sc.get("anchors") == ["hud_minimap", "hud_skillbar"],
      f"{_sc.get('probe_point')} / {_sc.get('anchors')}")

app2._apply_task_params("daily_commission", {"ocr.min_stamina": 30, "ocr.enabled": True})
_dc = yaml.safe_load(open(os.path.join(tmp_cfg, "tasks", "daily_commission.yaml"), encoding="utf-8"))
check("嵌套参数（ocr.min_stamina / ocr.enabled）写回",
      isinstance(_dc.get("ocr"), dict) and _dc["ocr"].get("min_stamina") == 30
      and _dc["ocr"].get("enabled") is True, str(_dc.get("ocr")))

# ── 独立任务页：每任务「配置」弹窗 ────────────────────────────────────
_order_board_cls = gui_tk.task_registry().get("order_board")
if _order_board_cls is not None:
    _order_board_cls.hide_in_task_list = False  # 测试里临时恢复显示，验证配置弹窗
app2._reload_tasks()
root2.update_idletasks()
if "order_board" in app2.tree.get_children():
    app2.tree.selection_set("order_board")
    _dlg = app2._open_task_config_dialog()
    root2.update_idletasks()
    _state = app2._task_dialog_state or {}
    _keys = [r["spec"].key for r in _state.get("rows", [])]
    check("独立任务「配置」按钮打开参数弹窗",
          _dlg is not None and _state.get("name") == "order_board", str(_state.get("name")))
    check("弹窗里的参数与 YAML 一致（produce=False）",
          "produce" in _keys and any(r["spec"].key == "produce" and r["var"].get() is False
                                      for r in _state.get("rows", [])), str(_keys))
    for _r in _state.get("rows", []):
        if _r["spec"].key == "refresh_max_per_run":
            _r["var"].set("3")
    _ok_save = app2._save_task_dialog()
    _ob3 = yaml.safe_load(open(os.path.join(tmp_cfg, "tasks", "order_board.yaml"), encoding="utf-8"))
    check("弹窗保存写回 YAML", _ok_save and _ob3.get("refresh_max_per_run") == 3,
          str(_ob3.get("refresh_max_per_run")))
    if _dlg is not None:
        _dlg.destroy()
else:
    check("独立任务列表有 order_board", False, str(app2.tree.get_children()))
if _order_board_cls is not None:
    _order_board_cls.hide_in_task_list = True   # 恢复隐藏
    app2._reload_tasks()
    root2.update_idletasks()

# ── 独立任务页：卡片列表（替代 Treeview 表格）──────────────────────────
print("\n独立任务卡片")
_cards = getattr(app2, "_task_cards", {})
_registry = gui_tk.task_registry()
_visible_registry = [n for n, c in _registry.items()
                     if not getattr(c, "hide_in_task_list", False)]
check("独立任务页是卡片列表（每任务一张卡）",
      bool(_cards) and list(_cards.keys()) == _visible_registry, str(list(_cards.keys())))
check("独立任务卡片隐藏 示例任务/通道（内部用）",
      "example" not in _cards and "bridge" not in _cards
      and all(not getattr(c, "hide_in_task_list", False) for n, c in
              ((n, _registry[n]) for n in _cards)),
      str(list(_cards)))
check("任务声明框架：参数 schema 在任务类上（order_board/home_base）",
      any(s.key == "produce" for s in getattr(_registry.get("order_board"), "param_schema", ()))
      and any(s.key == "feed_enabled" for s in getattr(_registry.get("home_base"), "param_schema", ()))
      and all(hasattr(c, "param_schema") for c in _registry.values()),
      str([n for n, c in _registry.items() if not hasattr(c, "param_schema")]))
from types import SimpleNamespace as _SN
_DummyCls = _SN(label="临时", default_enabled=False, default_interval=120, hide_in_task_list=False,
                param_schema=(_gt.ParamSpec("foo", "Foo 参数", "int", minimum=0),))
_dummy_specs = _gt.param_specs_for("dummy_new_task", {"foo": 3, "enabled": False}, registry={"dummy_new_task": _DummyCls})
check("新增任务只要类上声明 param_schema：GUI 自动生成 启用/间隔 + 自定义参数行",
      [s.key for s in _dummy_specs] == ["enabled", "interval", "foo"]
      and _dummy_specs[2].label == "Foo 参数", str([s.key for s in _dummy_specs]))
_card_keys = ("badge", "title", "desc", "var", "check", "run_btn", "arrow", "body", "config_btn")
check("卡片有徽章 / 标题 / 说明 / 启用开关 / ▶ 启动 / 箭头 / 配置按钮",
      bool(_cards) and all(all(k in c for k in _card_keys) for c in _cards.values()),
      str([n for n, c in _cards.items() if not all(k in c for k in _card_keys)]))
_mismatch = []
for _n, _cls in _registry.items():
    _cfg = gui_tk.load_task_cfg_for(_n, tmp_cfg)
    _exp = bool(_cfg.get("enabled", getattr(_cls, "default_enabled", False)))
    if _n in _cards and bool(_cards[_n]["var"].get()) != _exp:
        _mismatch.append((_n, bool(_cards[_n]["var"].get()), _exp))
check("卡片启用开关 = configs/tasks/*.yaml 的 enabled（不读 default_enabled）",
      not _mismatch, str(_mismatch))
check("daily_commission 配置 false（default_enabled=true）→ 卡片显示关闭",
      "daily_commission" in _cards and _cards["daily_commission"]["var"].get() is False)

if "combat" in _cards:
    _before = gui_tk.load_task_cfg_for("combat", tmp_cfg).get("enabled")
    _cards["combat"]["check"].invoke()
    root2.update_idletasks()
    _after = gui_tk.load_task_cfg_for("combat", tmp_cfg).get("enabled")
    _tree_val = list(app2.tree.item("combat", "values"))[1] if app2.tree.exists("combat") else None
    check("卡片启用开关写回 configs/tasks/combat.yaml",
          _before is False and _after is True and _cards["combat"]["var"].get() is True
          and _tree_val == "是",
          f"before={_before} after={_after} var={_cards['combat']['var'].get()} tree={_tree_val}")
    _cards["combat"]["check"].invoke()
    root2.update_idletasks()
    check("卡片启用开关再点一次恢复 false",
          gui_tk.load_task_cfg_for("combat", tmp_cfg).get("enabled") is False)
else:
    check("卡片列表包含 combat", False, str(list(_cards)))

app2._toggle_task_card("home_base")
root2.update_idletasks()
check("卡片箭头展开出配置区",
      _cards["home_base"]["open"] and _cards["home_base"]["body"].winfo_manager() == "pack")
_cfg_btn = _cards["home_base"].get("config_btn")
try:
    if hasattr(_cfg_btn, "invoke"):
        _cfg_btn.invoke()
    else:
        _cfg_btn._command()
    root2.update_idletasks()
    _st = app2._task_dialog_state or {}
    check("展开的「配置」按钮打开参数弹窗", _st.get("name") == "home_base", str(_st.get("name")))
    if getattr(app2, "_task_dialog", None) is not None:
        app2._task_dialog.destroy()
except Exception as _e:  # noqa: BLE001
    check("展开的「配置」按钮打开参数弹窗", False, repr(_e))
app2._toggle_task_card("home_base")
root2.update_idletasks()
check("卡片箭头可以收起",
      not _cards["home_base"]["open"] and _cards["home_base"]["body"].winfo_manager() == "")

_called = []
_orig_run = app2._run_task_now
app2._run_task_now = lambda name=None: _called.append(name)
try:
    _rb = _cards["home_base"]["run_btn"]
    if hasattr(_rb, "invoke"):
        _rb.invoke()
    else:
        _rb._command()
finally:
    app2._run_task_now = _orig_run
check("卡片 ▶ 启动 走 _run_task_now(name)", _called == ["home_base"], str(_called))

app2._select_task("claim_rewards")
root2.update_idletasks()
check("点击卡片选中（隐藏 Treeview 同步）",
      app2._selected_task_name() == "claim_rewards"
      and tuple(app2.tree.selection()) == ("claim_rewards",),
      f"{app2._selected_task_name()} {app2.tree.selection()}")
_rw_before = gui_tk.load_task_cfg_for("claim_rewards", tmp_cfg).get("enabled")
app2._toggle_task()   # 底部「启用/禁用」
_rw_after = gui_tk.load_task_cfg_for("claim_rewards", tmp_cfg).get("enabled")
check("底部「启用/禁用」切换选中任务并写回 YAML",
      _rw_before is True and _rw_after is False
      and _cards["claim_rewards"]["var"].get() is False,
      f"{_rw_before}->{_rw_after} var={_cards['claim_rewards']['var'].get()}")
app2._toggle_task()
check("再点一次恢复启用", gui_tk.load_task_cfg_for("claim_rewards", tmp_cfg).get("enabled") is True)

_btn_names = set(getattr(app2, "_task_buttons", {}).keys())
check("底部 6 个按钮都在",
      {"启用/禁用", "立即跑一次", "配置", "刷新", "刷新记录", "生成桌面快捷方式"} <= _btn_names,
      str(sorted(_btn_names)))
check("运行记录文本框还在", hasattr(app2, "txt_hist"))

# ── 实时触发页 ────────────────────────────────────────────────────────
_entries = app2._trigger_entries
check("实时触发页列出现有触发器（两种文件 / 列表与映射写法）",
      len(_entries) == 3
      and {e["format"] for e in _entries} == {"triggers_list", "triggers_map"},
      str([(e["name"], e["format"]) for e in _entries]))
check("触发器启用状态读的是 enabled / enable / switch",
      [(e["name"], e["enabled"]) for e in _entries]
      == [("test_claim_rewards", False), ("test_auto_home", True), ("test_hotkey_claim", False)],
      str([(e["name"], e["enabled"]) for e in _entries]))
_ok_t0 = app2._set_trigger_enabled(_entries[0], True)
_tr = yaml.safe_load(open(os.path.join(tmp_cfg, "triggers.yaml"), encoding="utf-8"))
check("勾选触发器写回 enabled",
      _ok_t0 and _tr["triggers"][0].get("enabled") is True, str(_tr))
_ok_t2 = app2._set_trigger_enabled(_entries[2], True)
_tr2 = yaml.safe_load(open(os.path.join(tmp_cfg, "triggers_hotkey.yaml"), encoding="utf-8"))
check("映射写法的触发器写回原键（switch）",
      _ok_t2 and _tr2["triggers"]["test_hotkey_claim"].get("switch") is True, str(_tr2))
app2._refresh_triggers()
root2.update_idletasks()
check("刷新后触发器状态跟着变",
      any(e["name"] == "test_claim_rewards" and e["enabled"] for e in app2._trigger_entries))

# ── 实时触发：触发器增删改 + 轮询执行器启停 ───────────────────────────
print("\n触发器增删改 / 执行器")
app2._trigger_clear_form()
app2.var_trg_name.set("测试状态触发")
app2.var_trg_type.set("画面状态")
app2.var_trg_interval.set("5")
app2.var_trg_state.set("main_hud")
app2._set_trigger_task_choice("claim_rewards")
_ok_tsave = app2._trigger_save()
_items = gui_tk.load_trigger_items(tmp_cfg)
_it = next((it for it in _items if it.get("name") == "测试状态触发"), {})
check("新增触发器写回 configs/triggers.yaml（名称/类型/间隔/状态/动作）",
      _ok_tsave and _it.get("type") == "state" and _it.get("interval") == 5
      and _it.get("state") == "main_hud" and _it.get("task") == "claim_rewards"
      and _it.get("enabled") is False, str(_it))

app2._trigger_clear_form()
app2.var_trg_name.set("测试状态触发")
app2.var_trg_interval.set("5")
app2._set_trigger_task_choice("claim_rewards")
_dup = app2._trigger_save()
check("触发器重名被拒绝",
      _dup is False and sum(1 for it in gui_tk.load_trigger_items(tmp_cfg)
                            if it.get("name") == "测试状态触发") == 1)

_ok_edit = app2._trigger_edit("测试状态触发")
check("编辑触发器回填表单",
      _ok_edit and app2.var_trg_name.get() == "测试状态触发"
      and app2.var_trg_type.get() == "画面状态"
      and app2.var_trg_interval.get() == "5"
      and app2.var_trg_state.get() == "main_hud", app2.var_trg_name.get())
app2.var_trg_interval.set("7")
app2.var_trg_type.set("定时 / 总是")
app2._set_trigger_task_choice("self_check")
_ok_tsave2 = app2._trigger_save()
_it = next((it for it in gui_tk.load_trigger_items(tmp_cfg)
            if it.get("name") == "测试状态触发"), {})
check("编辑触发器写回（类型 / 间隔 / 动作）",
      _ok_tsave2 and _it.get("type") == "always" and _it.get("interval") == 7
      and _it.get("task") == "self_check", str(_it))

app2._refresh_triggers()
root2.update_idletasks()
_rows = [r["entry"] for r in app2._trigger_rows]
check("触发器列表包含新增条目且默认关闭",
      any(e.get("name") == "测试状态触发" and not e.get("enabled") for e in _rows),
      str([(e.get("name"), e.get("enabled")) for e in _rows]))

_ok_del = app2._trigger_delete("测试状态触发")
check("删除触发器写回 configs/triggers.yaml",
      _ok_del and not any(it.get("name") == "测试状态触发"
                          for it in gui_tk.load_trigger_items(tmp_cfg)))

# ── 实时触发：新条件（OCR/模板/YOLO/AI）+ 新动作（按键/点击/通知）──
_tv_types = tuple(app2.cb_trg_type.cget("values"))
_tv_acts = tuple(app2.cb_trg_action.cget("values"))
check("实时触发：条件类型下拉含 画面状态/OCR关键词/模板/YOLO类别/AI兜底/定时总是/窗口",
      all(any(x in v for v in _tv_types) for x in ("画面状态", "OCR 关键词", "模板", "YOLO 类别", "AI 兜底", "定时 / 总是", "游戏窗口存在")),
      str(_tv_types))
check("实时触发：动作类型下拉含 运行任务/按键/点击/通知",
      all(any(x in v for v in _tv_acts) for x in ("运行任务", "按键", "点击", "通知")), str(_tv_acts))

app2._trigger_clear_form()
app2.var_trg_name.set("测试OCR通知")
app2.var_trg_type.set("OCR 关键词")
app2.var_trg_interval.set("9")
app2.var_trg_keywords.set("恭喜获得, 点击下方空白处关闭")
app2.var_trg_action_type.set("通知")
app2.var_trg_notify_msg.set("出现奖励弹窗")
_ok_n1 = app2._trigger_save()
_it1 = next((it for it in gui_tk.load_trigger_items(tmp_cfg) if it.get("name") == "测试OCR通知"), {})
check("新触发器 OCR关键词 + 通知 写回 condition/action",
      _ok_n1 and _it1.get("type") == "ocr"
      and (_it1.get("condition") or {}).get("keywords") == ["恭喜获得", "点击下方空白处关闭"]
      and (_it1.get("action") or {}).get("type") == "notify"
      and (_it1.get("action") or {}).get("message") == "出现奖励弹窗",
      str(_it1))
_ok_e1 = app2._trigger_edit("测试OCR通知")
check("编辑回填：OCR关键词 / 通知内容 / 动作类型",
      _ok_e1 and app2.var_trg_type.get() == "OCR 关键词"
      and app2.var_trg_keywords.get() == "恭喜获得, 点击下方空白处关闭"
      and app2.var_trg_action_type.get() == "通知"
      and app2.var_trg_notify_msg.get() == "出现奖励弹窗",
      f"{app2.var_trg_type.get()} / {app2.var_trg_keywords.get()} / {app2.var_trg_action_type.get()}")

app2._trigger_clear_form()
app2.var_trg_name.set("测试模板按键")
app2.var_trg_type.set("模板")
app2.var_trg_interval.set("6")
app2.var_trg_template.set("hud_minimap")
app2.var_trg_threshold.set("0.82")
app2.var_trg_action_type.set("按键")
app2.var_trg_key.set("escape")
_ok_n2 = app2._trigger_save()
_it2 = next((it for it in gui_tk.load_trigger_items(tmp_cfg) if it.get("name") == "测试模板按键"), {})
check("新触发器 模板 + 按键 写回 condition/action",
      _ok_n2 and _it2.get("type") == "template"
      and (_it2.get("condition") or {}).get("template") == "hud_minimap"
      and abs(float((_it2.get("condition") or {}).get("threshold", 0)) - 0.82) < 1e-6
      and (_it2.get("action") or {}).get("type") == "key"
      and (_it2.get("action") or {}).get("key") == "escape", str(_it2))

app2._trigger_clear_form()
app2.var_trg_name.set("测试YOLO点击")
app2.var_trg_type.set("YOLO 类别")
app2.var_trg_interval.set("8")
app2.var_trg_yolo_classes.set("enemy, boss")
app2.var_trg_yolo_model.set("combat")
app2.var_trg_action_type.set("点击")
app2.var_trg_click_text.set("开始战斗")
_ok_n3 = app2._trigger_save()
_it3 = next((it for it in gui_tk.load_trigger_items(tmp_cfg) if it.get("name") == "测试YOLO点击"), {})
check("新触发器 YOLO类别 + 点击文字 写回 condition/action",
      _ok_n3 and _it3.get("type") == "yolo"
      and (_it3.get("condition") or {}).get("classes") == ["enemy", "boss"]
      and (_it3.get("condition") or {}).get("model") == "combat"
      and (_it3.get("action") or {}).get("type") == "click"
      and (_it3.get("action") or {}).get("text") == "开始战斗", str(_it3))

app2._trigger_clear_form()
app2.var_trg_name.set("测试AI点击坐标")
app2.var_trg_type.set("AI 兜底")
app2.var_trg_interval.set("10")
app2.var_trg_ai_prompt.set("画面里出现确认按钮时点它")
app2.var_trg_action_type.set("点击")
app2.var_trg_click_x.set("960")
app2.var_trg_click_y.set("540")
_ok_n4 = app2._trigger_save()
_it4 = next((it for it in gui_tk.load_trigger_items(tmp_cfg) if it.get("name") == "测试AI点击坐标"), {})
check("新触发器 AI兜底 + 点击坐标 写回 condition/action",
      _ok_n4 and _it4.get("type") == "ai"
      and (_it4.get("condition") or {}).get("prompt") == "画面里出现确认按钮时点它"
      and (_it4.get("action") or {}).get("type") == "click"
      and (_it4.get("action") or {}).get("x") == 960 and (_it4.get("action") or {}).get("y") == 540,
      str(_it4))
for _nm in ("测试OCR通知", "测试模板按键", "测试YOLO点击", "测试AI点击坐标"):
    app2._trigger_delete(_nm)
check("新触发器删除干净",
      not any(it.get("name") in ("测试OCR通知", "测试模板按键", "测试YOLO点击", "测试AI点击坐标")
              for it in gui_tk.load_trigger_items(tmp_cfg)))

# 执行器启停：先把所有触发器关掉，避免测试中真的去抓游戏画面
for _e in list(app2._trigger_entries):
    app2._set_trigger_enabled(_e, False)
app2._refresh_triggers()
root2.update_idletasks()
app2.var_trigger_running.set(True)
app2._toggle_trigger_executor()
root2.update_idletasks()
check("实时触发执行器能启动（开关控制）",
      app2._trigger_thread is not None and app2._trigger_thread.is_alive()
      and "运行中" in app2.lbl_trigger_status.cget("text"),
      app2.lbl_trigger_status.cget("text"))
time.sleep(0.2)
app2.var_trigger_running.set(False)
app2._toggle_trigger_executor()
check("实时触发执行器能停止",
      app2._trigger_thread is None and "未启动" in app2.lbl_trigger_status.cget("text"),
      app2.lbl_trigger_status.cget("text"))
root2.destroy()

# ── 空配置目录：自动建 onedragon.yaml / triggers.yaml ─────────────────
root3 = tk.Tk()
root3.withdraw()
app3 = gui_tk.AppFrame(root3, config_dir=tmp_empty)
root3.update_idletasks()
check("空配置目录自动建 onedragon.yaml / triggers.yaml",
      os.path.exists(os.path.join(tmp_empty, "onedragon.yaml"))
      and os.path.exists(os.path.join(tmp_empty, "triggers.yaml")))
_tr_empty = yaml.safe_load(open(os.path.join(tmp_empty, "triggers.yaml"), encoding="utf-8"))
check("空 triggers.yaml 是空结构（triggers: []）",
      isinstance(_tr_empty, dict) and _tr_empty.get("triggers") == [], str(_tr_empty))
check("空目录也能建出默认一条龙任务列表", len(app3._pipeline_rows) >= 6,
      str(len(app3._pipeline_rows)))
for _n in list(app3._pipe_cfg().get("enabled", {})):
    app3._pipe_cfg()["enabled"][_n] = False
check("没有启用任务时 ▶ 运行 直接返回 False 不启动线程",
      app3._run_pipeline() is False and app3._pipeline_thread is None)

# ── ▶ 运行：resolve_plan → Task 实例（params 覆写）/ on_failure / after_action 传给协调器 ──
class _FakeCoord:
    resident = False
    last_error = ""

    def __init__(self):
        self.calls = []

    def run_pipeline(self, tasks, *, source="pipeline", stop_on_failure=False,
                     after_action=""):
        self.calls.append({"tasks": list(tasks), "source": source,
                           "stop_on_failure": stop_on_failure,
                           "after_action": after_action})
        return f"job-{len(self.calls)}"


_od_cfg3 = app3._pipe_cfg()
_od_cfg3["enabled"] = {n: False for n in _od_cfg3.get("order", [])}
_od_cfg3["enabled"]["home_base"] = True
_od_cfg3["params"] = {"home_base": {"feed_enabled": False}}
_od_cfg3["on_failure"] = "stop"
_od_cfg3["after_action"] = "wait"
_old_coord3 = app3.coordinator
app3.coordinator = _FakeCoord()
_ok_run3 = app3._run_pipeline()
_call3 = app3.coordinator.calls[0] if app3.coordinator.calls else {}
_tasks3 = _call3.get("tasks") or []
check("▶ 运行 按 resolve_plan 建 Task（params 覆写进 config）",
      _ok_run3 and len(_tasks3) == 1 and _tasks3[0].name == "home_base"
      and _tasks3[0].config.get("feed_enabled") is False
      and _tasks3[0].enabled is True,
      str(_call3)[:220])
check("▶ 运行 把 on_failure=stop / after_action=wait / source=pipeline 传给协调器",
      _call3.get("stop_on_failure") is True and _call3.get("after_action") == "wait"
      and _call3.get("source") == "pipeline",
      str({k: _call3.get(k) for k in ("stop_on_failure", "after_action", "source")}))
_od_cfg3["enabled"]["self_check"] = True
_od_cfg3["on_failure"] = "continue"
_od_cfg3["after_action"] = ""
_ok_run3b = app3._run_pipeline()
_call3b = app3.coordinator.calls[1] if len(app3.coordinator.calls) > 1 else {}
_names3b = [t.name for t in (_call3b.get("tasks") or [])]
check("on_failure=continue → stop_on_failure=False；after_action 空 → ''",
      _ok_run3b and _call3b.get("stop_on_failure") is False
      and _call3b.get("after_action") == ""
      and _names3b == ["self_check", "home_base"],
      str((_names3b, _call3b.get("stop_on_failure"), _call3b.get("after_action"))))
app3.coordinator = _old_coord3
root3.destroy()

# ── 只读保护：测试没往真实 configs 写东西 ─────────────────────────────
_real_dragon = os.path.join(ROOT, "configs", "onedragon.yaml")
_rd = yaml.safe_load(open(_real_dragon, encoding="utf-8")) if os.path.exists(_real_dragon) else {}
check("测试没往真实 onedragon.yaml 写测试配置",
      "测试配置" not in (_rd.get("configs") or {})
      and "改名配置" not in (_rd.get("configs") or {}))
_real_trig = os.path.join(ROOT, "configs", "triggers.yaml")
_txt = open(_real_trig, encoding="utf-8").read() if os.path.exists(_real_trig) else ""
check("测试没往真实 triggers.yaml 写测试触发器", "test_claim_rewards" not in _txt
      and "test_hotkey_claim" not in _txt)
_real_app = os.path.join(ROOT, "configs", "app.yaml")
_real_app_txt = open(_real_app, encoding="utf-8").read() if os.path.exists(_real_app) else ""
check("测试没往真实 app.yaml 写测试设置",
      "gui-test-arg" not in _real_app_txt and "ctrl+alt+shift+" not in _real_app_txt
      and "GUI测试窗口" not in _real_app_txt)

shutil.rmtree(tmp_cfg, ignore_errors=True)
shutil.rmtree(tmp_empty, ignore_errors=True)

print("-" * 50)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
