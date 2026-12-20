"""启动游戏任务：确保游戏进程在跑、窗口已就绪。

这一步在调度链最前面。如果游戏没开，就按配置里的路径拉起 launcher，
然后轮询等窗口出现。找不到窗口返回 defer，让调度器过一会儿再试。
"""
from __future__ import annotations

import os
import time

from ..base import ParamSpec, Task, TaskContext, TaskResult
from ...win32.window import AZUR_PROMILIA, find_any_game_exe_process, find_game_window


class OpenGameTask(Task):
    name = "open_game"
    label = "启动游戏"
    description = "确认游戏进程与窗口就绪；没开就按配置路径拉起"
    default_interval = 3600
    default_enabled = True
    hide_in_task_list = False
    param_schema = (
        ParamSpec("server", "服务器", "choice", choices=("bilibili", "official"), hint="B服 / 官服"),
        ParamSpec("launcher", "启动器路径", "text", hint="launcher.exe"),
        ParamSpec("game_exe", "游戏 EXE 路径", "text", hint="AzurPromilia.exe"),
        ParamSpec("launch_timeout", "启动超时（秒）", "int", minimum=10),
    )
    #: 不需要 App 运行环境（抓图/输入）：没窗口时也要能跑，才能拉起游戏/等窗口
    needs_window = False

    # 你机器上的实际路径，可在 configs/tasks/open_game.yaml 里覆盖
    DEFAULT_LAUNCHER = r"F:\AzurPromilia bilibili\1.0.2.3\launcher.exe"
    DEFAULT_GAME_EXE = r"F:\AzurPromilia bilibili\AzurPromilia_Game\AzurPromilia.exe"

    def __init__(self, config=None):
        super().__init__(config)
        # 双服适配：配置里写 server（official / bilibili）时按 configs/servers.yaml 解析；
        # 否则用 configs/servers.yaml 的 default；再否则用下面写死的兜底路径
        launcher = self.config.get("launcher")
        game_exe = self.config.get("game_exe")
        server_key = self.config.get("server")
        try:
            from ...servers import get_server, default_server, server_launcher
            srv = get_server(server_key) if server_key else default_server()
            if srv:
                launcher = launcher or server_launcher(srv)
                game_exe = game_exe or srv.get("game_exe") or None
        except Exception:  # noqa: BLE001
            pass
        self.launcher = launcher or self.DEFAULT_LAUNCHER
        self.game_exe = game_exe or self.DEFAULT_GAME_EXE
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

        # 没进程，走完整的启动流水线：启动器 → 点「启动游戏」→ 等游戏窗口 → 点「开始旅程」
        # （以前这里只 Popen 启动器就死等窗口，一龙一只会停在启动器界面）
        try:
            from ...launcher import launch_game
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(600, f"加载启动流水线失败: {e}")

        ctx.log.action("启动游戏（启动器 + 自动点击）: %s", self.launcher)
        try:
            res = launch_game(
                self.launcher,
                self.config.get("server"),
                auto_enter=bool(self.config.get("auto_enter", True)),
                timeout=float(self.launch_timeout),
                logger=ctx.log,
            )
        except OSError as e:
            if getattr(e, "winerror", None) == 740:
                return TaskResult.defer(600, "启动器需要管理员权限，请以管理员身份运行 BsoGI 后重试")
            return TaskResult.defer(600, f"启动失败: {e}")
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(600, f"启动失败: {e}")

        for step in res.get("steps") or []:
            ctx.log.info("  · %s", step)
        if res.get("ok"):
            return TaskResult.done("已启动")
        return TaskResult.defer(120, str(res.get("error") or "启动未完成"))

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
