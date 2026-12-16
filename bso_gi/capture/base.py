"""抓图后端基类。

五个实现，能力与适用场景不同，按需选择：

===========================  ==========  ==========  =============  ==================
后端                          需要前台    后台可用    独显全屏       提速
===========================  ==========  ==========  =============  ==================
WGC（窗口级 Windows Graphics Capture） 否  是        可用           中，需 Win10 2004+
DXGI DesktopDuplication       否          是          可用           快，需要 dxcam
mss（GDI 屏幕）               是          否          可用           快
PrintWindow（PW_RENDERFULLCONTENT）  否   是          通常可用       中
BitBlt（窗口 DC）             否          是          常拿到全黑     最快
===========================  ==========  ==========  =============  ==================

选择顺序（auto，最好 → 最差）：WGC → DXGI → mss → PrintWindow → BitBlt，每个都做
「非空帧」校验，第一个能稳定出图的就地采用。前一个不可用/启动失败/校验失败，或运行中
连续抓帧失败，都会逐级降级到下一个，并在日志里写清原因；已经失败的后端不会重选回去。
切换方式：configs/app.yaml 的 capture.backend 改成 wgc / dxgi / bitblt / printwindow / mss，
或 GUI 设置页「截图器设置 → 截屏模式」选。
"""
from __future__ import annotations

import abc
import time
from typing import Optional

from .frame import Frame


class CaptureError(RuntimeError):
    """抓图失败。"""


class CaptureBackend(abc.ABC):
    """抓图后端接口。"""

    name: str = "base"
    requires_foreground: bool = False

    def __init__(self, hwnd: int):
        self.hwnd = hwnd
        self._init_error: Optional[str] = None

    @classmethod
    @abc.abstractmethod
    def is_available(cls) -> bool:
        """依赖是否满足（比如 dxcam 有没有装）。"""

    @abc.abstractmethod
    def start(self) -> None:
        """打开后端，失败抛 CaptureError。"""

    @abc.abstractmethod
    def grab(self) -> Frame:
        """抓一帧。"""

    def stop(self) -> None:
        """释放资源。"""

    def __enter__(self) -> "CaptureBackend":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # ── 公共工具 ────────────────────────────────────────────────────────
    def validate(self, retries: int = 3, delay: float = 0.05) -> tuple[bool, str]:
        """连抓几帧，确认不是全黑/异常尺寸。返回 (ok, 原因)。"""
        last_err = ""
        for _ in range(retries):
            try:
                f = self.grab()
            except Exception as e:  # noqa: BLE001
                last_err = f"抓帧异常: {e}"
                time.sleep(delay)
                continue
            if f.width < 32 or f.height < 32:
                last_err = f"尺寸异常 {f.width}x{f.height}"
            elif f.is_blank():
                last_err = "全黑帧（独显/DWM 合成常见）"
            else:
                return True, "ok"
            time.sleep(delay)
        return False, last_err or "未知原因"
