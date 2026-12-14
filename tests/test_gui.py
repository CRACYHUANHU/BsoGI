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
# 辅助操控 / 运行日志 / 环境检测 / 设置）
check("有左侧导航按钮", hasattr(app, "_nav_buttons") and len(app._nav_buttons) == 8,
      str(getattr(app, "_nav_buttons", None) and len(app._nav_buttons)))
check("有 8 个主页面 + 旧页签别名", hasattr(app, "_pages") and len(app._pages) == 10,
      str(getattr(app, "_pages", None) and len(app._pages)))
names = list(app._nav_buttons.keys())
check("页面键名完整",
      names == ["home", "trigger", "tasks", "pipeline", "tools", "log", "status", "settings"],
      str(names))
check("首页和旧页签容器都存在",
      all(k in app._pages for k in ("home", "status", "task", "log", "tool")))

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
check("包含 self_check", "self_check" in rows, str(list(rows)[:3]))

# 状态刷新不应抛异常（内部起线程，等一小会儿）
app._refresh_status()
root.update_idletasks()
check("状态刷新不抛异常", True)

root.destroy()
print("-" * 50)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
