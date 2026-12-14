"""客户区坐标 → 屏幕坐标的 DPI 校正工具。

用户截图坐标可能来自：
1. 我们自己抓的帧（客户区原点，最可靠，**首选**）
2. 整屏截图（需要减窗口位置，且受 DPI 缩放影响）
3. 别人给的截图（分辨率不同，需要按比例缩放）

这个模块把"任何一路输入的坐标"统一换算成客户区坐标。
"""
from __future__ import annotations

from dataclasses import dataclass

from ..win32 import api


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
