"""桌面分身（bso_gi.desktop_clone）单测：CreateDesktop 成功、句柄关闭、状态/CLI。

用法：python tests/test_desktop_clone.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


from bso_gi import desktop_clone as DC  # noqa: E402

NAME = f"BsoGI_Clone_Test_{os.getpid()}"
print("desktop_clone 单测")
print("-" * 52)

# 清理可能残留的同名桌面
if DC.desktop_exists(NAME):
    DC.leave(NAME)

# ── 1. CreateDesktopW / CloseDesktop ────────────────────────────────────
print("[CreateDesktop / CloseDesktop]")
h = DC.create_desktop(NAME)
check("CreateDesktopW 成功返回句柄", bool(h), hex(h or 0))
check("新建后 desktop_exists=True", DC.desktop_exists(NAME) is True)
h2 = DC.open_desktop(NAME)
check("OpenDesktopW 能打开同名桌面", bool(h2), hex(h2 or 0))
if h2:
    DC.close_desktop(h2)
ok_close = DC.close_desktop(h)
check("CloseDesktop 返回成功", ok_close is True)
check("关闭句柄（无进程占用）后桌面消失：desktop_exists=False", DC.desktop_exists(NAME) is False)

# ── 2. ensure_desktop ───────────────────────────────────────────────────
print("[ensure_desktop]")
h, created = DC.ensure_desktop(NAME)
check("ensure_desktop 首次：新建 (created=True)", bool(h) and created is True)
h_b, created_b = DC.ensure_desktop(NAME)
check("ensure_desktop 再次：复用已有 (created=False)", bool(h_b) and created_b is False)
check("两个句柄不同但都有效", h_b != h and bool(h_b))
DC.close_desktop(h_b)
DC.close_desktop(h)
check("关闭后桌面消失", DC.desktop_exists(NAME) is False)

# ── 3. enter / status / leave（不启动启动器）─────────────────────────────
print("[enter / status / leave]")
r = DC.enter(NAME, launch_launcher=False)
check("enter(launch_launcher=False) 成功且新建桌面",
      r.get("ok") and r.get("desktop") == NAME and r.get("created") is True, str(r)[:160])
check("enter 后 status.desktop_exists=True", DC.status(NAME)["desktop_exists"] is True)
check("enter 后写了状态文件", os.path.exists(DC.STATE_FILE))
check("状态文件记录了桌面名", json.load(open(DC.STATE_FILE, encoding="utf-8")).get("desktop") == NAME)
check("list_desktop_windows 返回列表", isinstance(DC.list_desktop_windows(NAME), list))
check("CAPABILITIES 标明：已有窗口不能挪 / WGC 抓不到克隆桌面 / SendInput 需激活桌面",
      DC.CAPABILITIES.get("move_existing_window") is False
      and DC.CAPABILITIES.get("wgc_capture_on_clone") is False
      and DC.CAPABILITIES.get("sendinput_without_active_desktop") is False)

# ── 4. 在克隆桌面上启动进程 ─────────────────────────────────────────────
print("[launch_on_desktop]")
pid = DC.launch_on_desktop(NAME, os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"),
                           ["/c", "exit 0"])
check("在克隆桌面上 CreateProcess 成功，返回 pid>0", isinstance(pid, int) and pid > 0, str(pid))
dead = False
for _ in range(30):
    if not DC.pid_alive(pid):
        dead = True
        break
    time.sleep(0.1)
check("该进程很快退出（pid_alive→False）", dead)
try:
    DC.launch_on_desktop(NAME, os.path.join(ROOT, "no_such_exe_xyz.exe"))
    raised = None
except FileNotFoundError as e:
    raised = e
check("不存在的 exe：launch_on_desktop 抛 FileNotFoundError", raised is not None)

# ── 5. leave 清理 ───────────────────────────────────────────────────────
rl = DC.leave(NAME)
check("leave 成功且桌面消失", rl.get("ok") and DC.desktop_exists(NAME) is False, str(rl))
check("leave 后状态文件清除", not os.path.exists(DC.STATE_FILE))
check("leave 后 status.desktop_exists=False", DC.status(NAME)["desktop_exists"] is False)

# ── 6. CLI status ───────────────────────────────────────────────────────
print("[CLI]")
try:
    p = subprocess.run([sys.executable, "-m", "bso_gi.desktop_clone", "status"],
                       cwd=ROOT, capture_output=True, text=True, timeout=30, encoding="utf-8", errors="ignore")
    out = (p.stdout or "").strip()
    ok_cli = False
    try:
        j = json.loads(out)
        ok_cli = p.returncode == 0 and j.get("route") == "rdp_child_session"
    except Exception:
        pass
    check("CLI `python -m bso_gi.desktop_clone status` 可运行且输出 JSON", ok_cli, f"rc={p.returncode} out={out[:120]}")
except Exception as e:  # noqa: BLE001
    check("CLI status 可运行", False, f"{type(e).__name__}: {e}")

print("-" * 52)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
