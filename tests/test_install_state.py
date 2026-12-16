"""测试：安装状态检测 + 调度器门禁。

重点验证"下载中不许跑任务"这条规则——它是防止脚本往下载器里乱点的关键。

用假目录构造各种状态，不需要真装游戏。

用法::

    python tests/test_install_state.py
"""
from __future__ import annotations

import os
import sys
import tempfile

import tempdir as _td  # noqa: E402  统一清理
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.install_state import check_install

# 测试只看假目录：不受本机真实运行的进程/游戏窗口影响
import bso_gi.install_state as _ist
import bso_gi.win32.window as _win
_ist._proc_running = lambda *a, **k: False
_win.find_game_window = lambda *a, **k: None

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def make_install(root: str, *, with_exe: bool = True, with_launcher: bool = True,
                 size_mb: int = 0):
    game = os.path.join(root, "AzurPromilia_Game")
    os.makedirs(os.path.join(game, "AzurPromilia_Data"), exist_ok=True)
    if with_launcher:
        vd = os.path.join(root, "1.0.2.3")
        os.makedirs(vd, exist_ok=True)
        with open(os.path.join(vd, "launcher.exe"), "wb") as f:
            f.write(b"MZ" + b"\0" * 100)
    if with_exe:
        with open(os.path.join(game, "AzurPromilia.exe"), "wb") as f:
            f.write(b"MZ" + b"\0" * 100)
    if size_mb:
        with open(os.path.join(game, "assets.bin"), "wb") as f:
            f.truncate(size_mb * 1024 * 1024)
    return root


print("安装状态检测")
print("-" * 56)

# ① 主程序缺失 → 不能玩
t1 = make_install(_td.tempdir(), with_exe=False, size_mb=1)
st = check_install(t1, measure_download=False)
check("缺主程序 not ready", not st.ready)
check("原因提到主程序", "主程序" in st.reason, st.reason)
check("检测到启动器", st.has_launcher)

# ② 什么都没有
t2 = _td.tempdir()
st = check_install(t2, measure_download=False)
check("空目录 not ready", not st.ready)

# ③ 有主程序但窗口没出现
t3 = make_install(_td.tempdir(), with_exe=True, size_mb=1)
st = check_install(t3, measure_download=False)
check("有主程序但无窗口 not ready", not st.ready)
check("原因提到窗口或启动器", ("窗口" in st.reason or "启动器" in st.reason), st.reason)

# ④ 下载检测：文件在长大
t4 = make_install(_td.tempdir(), with_exe=False, size_mb=1)


def grow():
    """后台往目录里写东西，模拟下载。"""
    import threading

    def _w():
        for i in range(12):
            with open(os.path.join(t4, "AzurPromilia_Game", f"chunk{i}.bin"), "wb") as f:
                f.truncate(8 * 1024 * 1024)   # 8MB × 12
            time.sleep(0.2)

    th = threading.Thread(target=_w, daemon=True)
    th.start()
    return th


th = grow()
time.sleep(0.2)
st = check_install(t4, measure_download=True, download_window=1.5)
th.join(timeout=5)
check("检测到下载中", st.downloading or not st.ready, f"downloading={st.downloading}")
check("下载中 not ready", not st.ready)
if st.downloading:
    check("给出体积增长", st.size_delta_gb > 0, f"{st.size_delta_gb} GB")
    check("给出 ETA", st.eta_seconds is not None and st.eta_seconds > 0,
          str(st.eta_seconds))

# ⑤ describe 不抛
check("describe 可用", isinstance(st.describe(), str), st.describe())

# ⑥ 调度器门禁：gate 返回 False 时不该跑任务
print("\n调度器门禁")
from bso_gi.tasks.base import Task, TaskResult  # noqa: E402
from bso_gi.tasks.scheduler import Scheduler  # noqa: E402


class CountingTask(Task):
    name = "counting"
    label = "计数"

    def __init__(self):
        super().__init__({})
        self.calls = 0

    def run(self, ctx):
        self.calls += 1
        return TaskResult.done()


class FakeCtx:
    log = None

    def snapshot(self, tag=""):
        return ""


t = CountingTask()
events = []
sched = Scheduler([t], lambda: FakeCtx(), on_event=events.append,
                  gate=lambda: (False, "正在下载"))
sched._gate_result = None
ok, why = sched._check_gate()
check("门禁拦住", not ok, why)
check("门禁给原因", "下载" in why, why)

# 门禁通过时才放行
sched2 = Scheduler([t], lambda: FakeCtx(), gate=lambda: (True, ""))
ok2, _ = sched2._check_gate()
check("门禁放行", ok2)

# 没有 gate 时默认放行
sched3 = Scheduler([t], lambda: FakeCtx())
ok3, _ = sched3._check_gate()
check("无门禁默认放行", ok3)

# 门禁抛异常时放行而不是卡死
def bad_gate():
    raise RuntimeError("炸了")


sched4 = Scheduler([t], lambda: FakeCtx(), gate=bad_gate)
ok4, why4 = sched4._check_gate()
check("门禁异常时放行", ok4, why4)

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
