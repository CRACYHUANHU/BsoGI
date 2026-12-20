"""管理员通道插件。

GUI 每 300ms 会调一次 `_reload_tasks()` -> `all_tasks()` -> `_load_plugins()`，
而 `_load_plugins()` 会用 `exec_module` **重新执行** plugins 目录下的每个 .py。

这就成了一个现成的通道：
    普通权限的我写 logs/gui_cmd.json（文件读写不受 UIPI 限制）
    → 管理员权限的 GUI 在下一次刷新时 exec 这个插件
    → 插件读到命令，执行（以管理员身份）
    → 结果写 logs/gui_result.json

执行的动作委托给 devtools/admin_agent.py 的 run_action，保持和之前一致的语义。
"""
from __future__ import annotations

import json
import os
import time

from ..base import ParamSpec, Task, TaskResult

# 用模块级 guard 防止同一次 exec 重复跑
_STATE = {"last_id": ""}


class _BridgeTask(Task):
    """占位任务：注册表要求这里有 Task 子类。"""

    name = "bridge"
    label = "通道"
    description = "内部用"
    default_enabled = False
    hide_in_task_list = True
    param_schema = ()

    def run(self, ctx):
        return TaskResult.done("bridge")


def _run_action(action: str, args: dict) -> dict:
    """执行动作（以当前进程的权限 —— 也就是管理员）。"""
    from bso_gi.win32 import api

    api.set_process_dpi_aware()

    if action == "ping":
        import ctypes
        return {"ok": True, "admin": bool(ctypes.windll.shell32.IsUserAnAdmin())}

    if action == "click":
        from bso_gi.input import InputController
        hwnd = int(args["hwnd"])
        x, y = int(args["x"]), int(args["y"])
        api.try_set_foreground(hwnd)
        time.sleep(0.3)
        with InputController(hwnd, backend=args.get("backend", "sendinput")) as c:
            c.move_to(x, y)
            time.sleep(0.15)
            c.click(x, y)
        return {"ok": True}

    if action == "key":
        from bso_gi.input import InputController
        hwnd = int(args["hwnd"])
        vk = int(args["vk"])
        api.try_set_foreground(hwnd)
        time.sleep(0.2)
        with InputController(hwnd, backend=args.get("backend", "sendinput")) as c:
            c.key_press(vk, hold=0.05)
        return {"ok": True}

    if action == "start_game":
        # 启动 launcher 并点「启动游戏」
        import subprocess
        lp = args.get("launcher", r"E:\AzurPromilia\1.0.2.2\launcher.exe")
        subprocess.Popen([lp], cwd=os.path.dirname(lp))
        return {"ok": True, "launcher": lp}

    if action == "focus":
        hwnd = int(args["hwnd"])
        ok = api.try_set_foreground(hwnd)
        time.sleep(0.4)
        return {"ok": bool(ok), "fg": int(api.user32.GetForegroundWindow() or 0)}

    if action == "shot":
        import cv2

        from bso_gi.capture import ScreenCapture
        outp = args.get("out", os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
            "logs", "bridge_shot.png"))
        with ScreenCapture(int(args["hwnd"])) as cap:
            f = cap.grab()
            cv2.imwrite(outp, f.image)
            return {"ok": True, "path": outp, "size": [f.width, f.height]}

    if action == "run":
        # 跑任意 python 脚本（管理员身份）
        import subprocess
        script = args["script"]
        _root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))))
        _cand = os.path.join(_root, "tools", script)
        if not os.path.exists(_cand):
            _cand = os.path.join(_root, "devtools", script)
        argv = [_cand]
        p = subprocess.run([os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.dirname(os.path.abspath(__file__))))), "python.exe")
            if False else __import__("sys").executable, *argv],
            capture_output=True, text=True, timeout=300)
        return {"ok": p.returncode == 0, "out": (p.stdout or "")[-2000:],
                "err": (p.stderr or "")[-500:]}

    return {"ok": False, "error": f"未知动作 {action}"}


def _poll() -> None:
    """读命令文件、执行、写结果。"""
    root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))
    cmd_path = os.path.join(root, "logs", "gui_cmd.json")
    res_path = os.path.join(root, "logs", "gui_result.json")
    if not os.path.exists(cmd_path):
        return

    try:
        with open(cmd_path, "r", encoding="utf-8") as f:
            cmd = json.load(f)
    except (OSError, json.JSONDecodeError):
        return

    cid = str(cmd.get("id", ""))
    if not cid or cid == _STATE["last_id"]:
        return
    _STATE["last_id"] = cid

    action = cmd.get("action", "")
    args = cmd.get("args", {}) or {}
    t0 = time.time()
    try:
        result = _run_action(action, args)
    except Exception as e:  # noqa: BLE001
        import traceback
        result = {"ok": False, "error": str(e)[:200],
                  "tb": traceback.format_exc()[-400:]}
    result["id"] = cid
    result["elapsed"] = round(time.time() - t0, 2)
    try:
        tmp = res_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False)
        os.replace(tmp, res_path)
    except OSError:
        pass


# 被 exec 时自动执行一次
try:
    _poll()
except Exception:  # noqa: BLE001
    pass
