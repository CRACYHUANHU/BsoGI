"""BsoGI：蓝色星原：旅谣 键鼠自动化助手。

分层：
- ``win32``    平台底座（句柄、坐标、DPI、提权判定）
- ``capture``  抓图（WGC / DXGI / PrintWindow / mss / BitBlt，自动降级）
- ``input``    输入（PostMessage / SendInput / 虚拟手柄，自动探测）
- ``vision``   识别（多倍率模板、颜色、蓝图、OCR）
- ``tasks``    任务（调度器 + 内置任务 + 插件）
"""

__version__ = "1.0.0"
__app_name__ = "BsoGI"
