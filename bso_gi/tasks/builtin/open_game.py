"""启动游戏任务：确保游戏进程在跑、窗口已就绪。

这一步在调度链最前面。如果游戏没开，就按配置里的路径拉起 launcher，
然后轮询等窗口出现。找不到窗口返回 defer，让调度器过一会儿再试。
"""
from __future__ import annotations

import os
import subprocess
import time

from ..base import Task, TaskContext, TaskResult
from ...win32.window import AZUR_PROMILIA, find_any_game_exe_process, find_game_window


class OpenGameTask(Task):
    name = "open_game"
    label = "启动游戏"
    description = "确认游戏进程与窗口就绪；没开就按配置路径拉起"
    default_interval = 3600
    default_enabled = True

    # 你机器上的实际路径，可在 configs/tasks/open_game.yaml 里覆盖
    DEFAULT_LAUNCHER = r"F:\AzurPromilia bilibili\1.0.2.3\launcher.exe"
    DEFAULT_GAME_EXE = r"F:\AzurPromilia bilibili\AzurPromilia_Game\AzurPromilia.exe"

    def __init__(self, config=None):
        super().__init__(config)
        self.launcher = self.config.get("launcher", self.DEFAULT_LAUNCHER)
        self.game_exe = self.config.get("game_exe", self.DEFAULT_GAME_EXE)
        self.launch_timeout = float(self.config.get("launch_timeout", 180))

    def run(self, ctx: TaskContext) -> TaskResult:
        w = find_game_window(AZUR_PROMILIA)
        if w is not None:
            ctx.log.info("游戏窗口已就绪: %s", w.describe())
            return TaskResult.done("窗口已在")

        pids = find_any_game_exe_process(AZUR_PROMILIA)
        if pids:
            ctx.log.info("游戏进程在跑 (pid=%s)，等窗口出现……", pids)
            return self._wait_for_window(ctx, self.launch_timeout)

        # 没进程，尝试拉起
        exe = self.launcher if os.path.exists(self.launcher) else self.game_exe
        if not os.path.exists(exe):
            return TaskResult.defer(
                1800,
                f"找不到游戏可执行文件（launcher={self.launcher}, game={self.game_exe}），"
                "请在 configs/tasks/open_game.yaml 里改成实际路径",
            )

        ctx.log.action("启动游戏: %s", exe)
        try:
            subprocess.Popen([exe], cwd=os.path.dirname(exe), close_fds=True)
        except OSError as e:
            return TaskResult.defer(600, f"启动失败: {e}")

        return self._wait_for_window(ctx, self.launch_timeout)

    def _wait_for_window(self, ctx: TaskContext, timeout: float) -> TaskResult:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if ctx.should_stop():
                return TaskResult.defer(60, "被中断")
            w = find_game_window(AZUR_PROMILIA)
            if w is not None:
                ctx.log.info("窗口已出现: %s", w.describe())
                return TaskResult.done("已启动")
            ctx.sleep(2.0)
        return TaskResult.defer(120, f"等了 {timeout:.0f}s 还没出现窗口")
