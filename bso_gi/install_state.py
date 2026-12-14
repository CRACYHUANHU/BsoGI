"""安装状态检测：游戏在下载/更新时不该跑任务。

为什么需要：游戏启动器在下载或打补丁时，画面是下载器而不是游戏本体。
这时候如果任务调度器瞎跑，会：

- 抓到的是下载界面，模板全匹配不上 → 一堆 defer
- 更糟的是往下载器窗口里乱点，可能点到"取消下载""暂停"

所以调度器每轮开头先问一句"游戏现在能操作吗"，不能就整体推迟。

判断依据（按可靠性排序）：
1. **主程序不在** → 一定不能玩（官网版下载中就是这个状态）
2. **进程里有 launcher 但没有游戏主程序** → 在启动器界面 / 下载中
3. **游戏窗口还没出现** → 不能玩
4. **磁盘上文件数在持续增长** → 正在下载

用法::

    from bso_gi.install_state import check_install
    st = check_install()
    if not st.ready:
        print(st.reason, "预计还需", st.eta_seconds, "秒")
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class InstallState:
    ready: bool
    reason: str = ""
    # 检测到的安装目录
    root: str = ""
    has_exe: bool = False
    has_launcher: bool = False
    launcher_running: bool = False
    game_running: bool = False
    window_found: bool = False
    size_gb: float = 0.0
    # 下载中的估计
    downloading: bool = False
    size_delta_gb: float = 0.0
    eta_seconds: Optional[float] = None
    details: dict = field(default_factory=dict)

    def describe(self) -> str:
        if self.ready:
            return f"可以操作（{self.root}）"
        parts = [self.reason]
        if self.size_gb:
            parts.append(f"当前 {self.size_gb:.1f} GB")
        if self.eta_seconds:
            parts.append(f"预计还需 {self.eta_seconds / 60:.0f} 分钟")
        return " · ".join(parts)


def _dir_size_gb(root: str) -> float:
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return round(total / (1024 ** 3), 2)


def _proc_running(names: tuple[str, ...]) -> bool:
    try:
        import psutil
    except ImportError:  # pragma: no cover
        return False
    low = {n.lower() for n in names}
    for p in psutil.process_iter(["name"]):
        try:
            n = (p.info.get("name") or "").lower()
            if n in low:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def find_install_roots(hints: Optional[list[str]] = None) -> list[str]:
    """找所有安装目录。优先用配置里给的，其次常见位置。"""
    cands = list(hints or [])
    cands += [r"E:\AzurPromilia", r"F:\AzurPromilia bilibili"]
    out = []
    for c in cands:
        if c and os.path.isdir(c) and c not in out:
            out.append(c)
    return out


def check_install(root: Optional[str] = None, *, measure_download: bool = True,
                  download_window: float = 3.0) -> InstallState:
    """检查安装状态。

    Args:
        root: 指定安装目录；不传就自动找第一个
        measure_download: 是否测"文件在不在长大"（会花几秒）
        download_window: 测体积增长的等待时长（秒）
    """
    roots = [root] if root else find_install_roots()
    if not roots:
        return InstallState(ready=False, reason="没找到安装目录")

    root = roots[0]
    game_dir = os.path.join(root, "AzurPromilia_Game")
    exe = os.path.join(game_dir, "AzurPromilia.exe")
    has_exe = os.path.exists(exe)

    # 启动器
    has_launcher = False
    for d in (os.listdir(root) if os.path.isdir(root) else []):
        lp = os.path.join(root, d, "launcher.exe")
        if os.path.exists(lp):
            has_launcher = True
            break

    st = InstallState(ready=False, root=root, has_exe=has_exe,
                      has_launcher=has_launcher)

    # 体积 + 是否在增长
    size0 = _dir_size_gb(root)
    st.size_gb = size0
    if measure_download and download_window > 0:
        time.sleep(download_window)
        size1 = _dir_size_gb(root)
        st.size_delta_gb = round(size1 - size0, 2)
        st.size_gb = size1
        st.downloading = st.size_delta_gb > 0.01
        if st.downloading:
            # 用这 3 秒的增长估剩余时间。目标按 97GB（B服版实测）
            remain = max(0.0, 97.0 - size1)
            rate = st.size_delta_gb / download_window   # GB/s
            if rate > 0:
                st.eta_seconds = remain / rate

    # 进程
    st.launcher_running = _proc_running(("launcher.exe",))
    st.game_running = _proc_running(("azurpromilia.exe",))

    # 窗口
    try:
        from .win32.window import AZUR_PROMILIA, find_game_window

        w = find_game_window(AZUR_PROMILIA)
        st.window_found = w is not None
    except Exception:  # noqa: BLE001
        st.window_found = False

    # ── 判定 ────────────────────────────────────────────────────────────
    if st.downloading:
        st.reason = "正在下载/更新（文件持续增长）"
        return st
    if not has_exe:
        st.reason = "主程序不存在（安装未完成）"
        if has_launcher:
            st.reason += "，启动器在但游戏本体还没装好"
        return st
    if st.launcher_running and not st.game_running:
        st.reason = "启动器在运行但游戏没起（可能停在启动器界面）"
        return st
    if not st.window_found:
        st.reason = "游戏窗口还没出现"
        return st

    st.ready = True
    st.reason = "就绪"
    return st


def wait_until_ready(root: Optional[str] = None, timeout: float = 1800,
                     interval: float = 30.0, on_tick=None) -> InstallState:
    """等安装就绪（下载中会一直等）。"""
    deadline = time.time() + timeout
    st = check_install(root)
    while not st.ready and time.time() < deadline:
        if on_tick:
            try:
                on_tick(st)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(interval)
        st = check_install(root)
    return st
