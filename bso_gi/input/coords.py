"""客户区坐标 → 屏幕坐标的 DPI 校正工具。

用户截图坐标可能来自：
1. 我们自己抓的帧（客户区原点，最可靠，**首选**）
2. 整屏截图（需要减窗口位置，且受 DPI 缩放影响）
3. 别人给的截图（分辨率不同，需要按比例缩放）

这个模块把"任何一路输入的坐标"统一换算成客户区坐标。
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
from typing import Optional

from ..win32 import api

# GetSystemMetrics 索引（虚拟桌面：多显示器并集）
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79

try:  # Win10 1607+：查询 DPI 感知（HANDLE 返回值不设 restype 会被截成 int）
    api.user32.GetThreadDpiAwarenessContext.argtypes = []
    api.user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    api.user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    api.user32.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
except AttributeError:  # pragma: no cover
    pass

_AWARENESS_NAMES = {0: "unaware", 1: "system", 2: "per-monitor"}

#: 所有 flow / 模板 / 点击配置按这个参考分辨率书写
REFERENCE_SIZE: tuple[int, int] = (1920, 1080)


def scale_point(x: int, y: int, client_size: tuple[int, int],
                reference: tuple[int, int] = REFERENCE_SIZE) -> tuple[int, int]:
    """把参考分辨率（默认 1920x1080）上的坐标映射到当前客户区。

    客户区正好是参考尺寸时原样返回（不改变现有 1920x1080 行为）。
    """
    rw, rh = int(reference[0]), int(reference[1])
    cw, ch = (int(client_size[0]), int(client_size[1])) if len(client_size) > 1 else (0, 0)
    if rw <= 0 or rh <= 0 or cw <= 0 or ch <= 0:
        return int(x), int(y)
    if (cw, ch) == (rw, rh):
        return int(x), int(y)
    return int(round(float(x) * cw / rw)), int(round(float(y) * ch / rh))


def unscale_point(x: int, y: int, client_size: tuple[int, int],
                  reference: tuple[int, int] = REFERENCE_SIZE) -> tuple[int, int]:
    """把当前客户区坐标反算回参考分辨率（用于标定工具显示/导出）。"""
    rw, rh = int(reference[0]), int(reference[1])
    cw, ch = int(client_size[0]), int(client_size[1])
    if rw <= 0 or rh <= 0 or cw <= 0 or ch <= 0 or (cw, ch) == (rw, rh):
        return int(x), int(y)
    return int(round(float(x) * rw / cw)), int(round(float(y) * rh / ch))


def is_reference_size(client_size: tuple[int, int],
                      reference: tuple[int, int] = REFERENCE_SIZE) -> bool:
    return int(client_size[0]) == int(reference[0]) and int(client_size[1]) == int(reference[1])


def dpi_awareness() -> Optional[int]:
    """当前线程的 DPI 感知等级：0= unaware / 1= system / 2= per-monitor；查不到返回 None。"""
    try:
        ctx = api.user32.GetThreadDpiAwarenessContext()
        if not ctx:
            return None
        return int(api.user32.GetAwarenessFromDpiAwarenessContext(ctx))
    except Exception:  # noqa: BLE001
        return None


def virtual_screen_rect() -> tuple[int, int, int, int]:
    """虚拟桌面 (x, y, w, h)——多显示器时为所有显示器并集，原点可为负。"""
    u = api.user32
    return (int(u.GetSystemMetrics(_SM_XVIRTUALSCREEN)), int(u.GetSystemMetrics(_SM_YVIRTUALSCREEN)),
            int(u.GetSystemMetrics(_SM_CXVIRTUALSCREEN)), int(u.GetSystemMetrics(_SM_CYVIRTUALSCREEN)))


def coordinate_env(hwnd: int) -> dict:
    """坐标换算依赖的环境快照：DPI 感知 / 窗口缩放 / 虚拟桌面 / 客户区原点与尺寸。"""
    r = api.get_client_rect(hwnd)
    ox, oy = api.client_to_screen(hwnd, 0, 0)
    aw = dpi_awareness()
    return {
        "awareness": aw,
        "awareness_name": _AWARENESS_NAMES.get(aw, "unknown") if aw is not None else "unknown",
        "dpi_scale": float(get_dpi_scale(hwnd)),
        "virtual_screen": virtual_screen_rect(),
        "client_origin": (int(ox), int(oy)),
        "client_size": (int(r.width), int(r.height)),
    }


def describe_coordinate_env(env: dict) -> str:
    """把 coordinate_env 的结果排成一行日志。"""
    vx, vy, vw, vh = env.get("virtual_screen", (0, 0, 0, 0))
    ox, oy = env.get("client_origin", (0, 0))
    cw, ch = env.get("client_size", (0, 0))
    return (f"DPI 感知={env.get('awareness_name', '?')} 窗口缩放={float(env.get('dpi_scale', 1.0)):.2f} "
            f"虚拟桌面=({vx},{vy},{vw}x{vh}) 客户区原点=({ox},{oy}) 客户区={cw}x{ch}")


def coordinate_env_warnings(env: dict) -> list[str]:
    """会让点击坐标偏掉的环境组合：DPI 被虚拟化 / 客户区与 1920x1080 流程坐标不一致。"""
    out: list[str] = []
    aw = env.get("awareness")
    scale = float(env.get("dpi_scale", 1.0) or 1.0)
    if aw is not None and aw < 2 and abs(scale - 1.0) > 1e-6:
        out.append(
            f"进程 DPI 感知为 {env.get('awareness_name')}，窗口所在显示器缩放 {scale:.2f}："
            "坐标会被 DPI 虚拟化，点击可能偏（需要 Per-Monitor V2 感知）")
    vw, vh = (env.get("virtual_screen") or (0, 0, 0, 0))[2:4]
    cw, ch = env.get("client_size", (0, 0))
    if cw and ch and (cw > vw or ch > vh):
        out.append(f"客户区 {cw}x{ch} 超过虚拟桌面 {vw}x{vh}：窗口可能部分在屏幕外或被 DPI 虚拟化")
    if cw and ch and (cw, ch) != (1920, 1080):
        out.append(f"客户区 {cw}x{ch} 不是 1920x1080：flow 的 region / blank_point 按 1920x1080 写死，"
                   "可能找不到目标或点到别处")
    return out


def get_dpi_scale(hwnd: int = 0) -> float:
    """窗口所在显示器的缩放比例（1.0 / 1.25 / 1.5 …）。

    进程已设 Per-Monitor V2 感知时应当恒为 1.0；未设置时 GetClientRect
    拿到的是物理像素而输入坐标是逻辑像素，两者会差出这个倍数。
    """
    try:
        dpi = api.user32.GetDpiForWindow(hwnd) if hwnd else 96
    except AttributeError:  # pragma: no cover
        dpi = 96
    return (dpi or 96) / 96.0


@dataclass
class CoordinateMapper:
    """把各种来源的坐标换算到客户区坐标系。"""

    hwnd: int
    client_size: tuple[int, int]

    @classmethod
    def from_window(cls, hwnd: int) -> "CoordinateMapper":
        r = api.get_client_rect(hwnd)
        return cls(hwnd=hwnd, client_size=(r.width, r.height))

    def refresh(self) -> None:
        r = api.get_client_rect(self.hwnd)
        self.client_size = (r.width, r.height)

    # ── 来源 1：整屏坐标 ────────────────────────────────────────────────
    def screen_to_client(self, sx: int, sy: int) -> tuple[int, int]:
        return api.screen_to_client(self.hwnd, sx, sy)

    # ── 来源 2：别的分辨率的截图 ────────────────────────────────────────
    def scaled_to_client(self, x: int, y: int, from_size: tuple[int, int]) -> tuple[int, int]:
        """把「from_size 尺寸截图」上的点映射到当前客户区。"""
        fw, fh = from_size
        cw, ch = self.client_size
        if fw <= 0 or fh <= 0:
            return x, y
        return int(round(x * cw / fw)), int(round(y * ch / fh))

    # ── 编辑器侧的参考分辨率 ────────────────────────────────────────────
    def reference_to_client(self, x: int, y: int, ref: tuple[int, int]) -> tuple[int, int]:
        """reference 坐标系（例如设计稿 1920x1080）→ 当前客户区。"""
        return self.scaled_to_client(x, y, ref)


def safe_click_center(box: tuple[int, int, int, int]) -> tuple[int, int]:
    """(x, y, w, h) → 中心点。"""
    x, y, w, h = box
    return x + w // 2, y + h // 2
