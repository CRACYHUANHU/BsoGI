"""WGC 窗口级抓屏后端（Windows Graphics Capture，Win10 2004+）。

用 Windows.Graphics.Capture 抓**窗口内容**（窗口被遮挡也能抓，不依赖前台），再用 D3D11
staging 纹理拷回 CPU，按客户区裁切后返回客户区对齐的 ``Frame``。

- 实现方式：纯 ctypes 调 WinRT（combase 激活工厂 + 手写 vtable）与 D3D11（d3d11.dll），不引入新依赖。
- 可用性：``is_available()`` 检查 Windows 版本（>= Win10 2004，build 19041）与系统
  ``GraphicsCaptureSession.IsSupported``；不满足返回 False（原因见 ``unavailable_reason()``）。
- 失败一律抛 :class:`CaptureError`，消息里带步骤与 HRESULT。
- 切换方式：``configs/app.yaml`` 的 ``capture.backend: wgc``（或 GUI 设置 → 抓屏方式选 WGC）。
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
import uuid
from typing import Optional

import numpy as np

from ..win32 import api
from .base import CaptureBackend, CaptureError
from .frame import Frame

# ── Win32 / WinRT 动态库 ────────────────────────────────────────────────
try:
    _combase = ctypes.WinDLL("combase")
    _d3d11 = ctypes.WinDLL("d3d11")
except OSError as _e:  # pragma: no cover - 非 Windows
    _combase = None
    _d3d11 = None
    _DLL_ERR = f"WinRT/D3D11 动态库不可用: {_e}"
else:
    _DLL_ERR = ""

if _combase is not None:
    _combase.RoInitialize.argtypes = [ctypes.c_int]
    _combase.RoInitialize.restype = ctypes.c_long
    _combase.WindowsCreateString.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
    _combase.WindowsCreateString.restype = ctypes.c_long
    _combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
    _combase.WindowsDeleteString.restype = ctypes.c_long
    _combase.RoGetActivationFactory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _combase.RoGetActivationFactory.restype = ctypes.c_long
if _d3d11 is not None:
    _d3d11.CreateDirect3D11DeviceFromDXGIDevice.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _d3d11.CreateDirect3D11DeviceFromDXGIDevice.restype = ctypes.c_long
    _d3d11.D3D11CreateDevice.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
        ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _d3d11.D3D11CreateDevice.restype = ctypes.c_long

MIN_BUILD = 19041                  # Windows 10 2004
_RO_INIT_STA = 0                   # 用 STA 初始化：comtypes 导入时按 STA 初始化也不会冲突
_RPC_E_CHANGED_MODE = 0x80010106   # 本线程已用别的模式初始化 COM 也算可用

# 像素格式 / 纹理参数
_PIXEL_FORMAT_BGRA8 = 87           # DirectXPixelFormat.B8G8R8A8UIntNormalized
_DXGI_FORMAT_BGRA8 = 87            # DXGI_FORMAT_B8G8R8A8_UNORM
_D3D11_USAGE_STAGING = 3
_D3D11_CPU_ACCESS_READ = 0x20000
_D3D11_MAP_READ = 1

# 手写 vtable 槽位（IUnknown 3 + ID3D11DeviceChild 4 为前缀）
_VT_DEV_CREATE_TEXTURE2D = 5       # ID3D11Device::CreateTexture2D
_VT_CTX_MAP = 14                   # ID3D11DeviceContext::Map
_VT_CTX_UNMAP = 15                 # ID3D11DeviceContext::Unmap
_VT_CTX_COPY_RESOURCE = 47         # ID3D11DeviceContext::CopyResource
_VT_FRAME_SURFACE = 6              # IDirect3D11CaptureFrame::get_Surface（IInspectable 起 6）
_VT_ITEM_SIZE = 7                  # IGraphicsCaptureItem::get_Size
_VT_POOL_TRY_NEXT_FRAME = 7        # IDirect3D11CaptureFramePool::TryGetNextFrame
_VT_POOL_CREATE_SESSION = 10       # IDirect3D11CaptureFramePool::CreateCaptureSession
_VT_SESSION_START = 6              # IGraphicsCaptureSession::StartCapture
_VT_SESSION2_PUT_CURSOR = 7        # IGraphicsCaptureSession2::put_IsCursorCaptureEnabled
_VT_SESSION3_PUT_BORDER = 7        # IGraphicsCaptureSession3::put_IsBorderRequired
_VT_ITEM_INTEROP_CREATE_FOR_WINDOW = 3   # IGraphicsCaptureItemInterop::CreateForWindow
_VT_ACCESS_GET_INTERFACE = 3       # IDirect3DDxgiInterfaceAccess::GetInterface


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text: str) -> _GUID:
    u = uuid.UUID(text)
    return _GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))


IID_IGraphicsCaptureItemInterop = _guid("3628e81b-3cac-4c60-b7f4-23ce0e0c3356")
IID_IGraphicsCaptureItem = _guid("79c3f95b-31f7-4ec2-a464-632ef5d30760")
IID_PoolStatics = _guid("7784056a-67aa-4d53-ae54-1088d5a8ca21")
IID_PoolStatics2 = _guid("589b103f-6bbc-5df5-a991-02e28b3b66d5")
IID_SessionStatics = _guid("2224a540-5974-49aa-b232-0882536f4cb5")
IID_Session2 = _guid("2c39ae40-7d2e-5044-804e-8b6799d4cf9e")
IID_Session3 = _guid("f2cdd966-22ae-5ea1-9596-3a289344c3be")
IID_DxgiInterfaceAccess = _guid("a9b3d012-3df2-4ee3-b8d1-8695f457d3c1")
IID_ID3D11Texture2D = _guid("6f15aaf2-d208-4e89-9ab4-489535d34f9c")
IID_IDXGIDevice = _guid("54ec77fa-1377-44e6-8c32-88fd5f44c84c")


class _SizeInt32(ctypes.Structure):
    _fields_ = [("width", ctypes.c_int32), ("height", ctypes.c_int32)]


class _D3D11MappedSubresource(ctypes.Structure):
    _fields_ = [("pData", ctypes.c_void_p), ("RowPitch", ctypes.c_uint), ("DepthPitch", ctypes.c_uint)]


class _DXGISampleDesc(ctypes.Structure):
    _fields_ = [("Count", ctypes.c_uint), ("Quality", ctypes.c_uint)]


class _D3D11Texture2DDesc(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint), ("Height", ctypes.c_uint), ("MipLevels", ctypes.c_uint),
        ("ArraySize", ctypes.c_uint), ("Format", ctypes.c_uint), ("SampleDesc", _DXGISampleDesc),
        ("Usage", ctypes.c_uint), ("BindFlags", ctypes.c_uint), ("CPUAccessFlags", ctypes.c_uint),
        ("MiscFlags", ctypes.c_uint),
    ]


_tls = threading.local()
_support_cache: Optional[bool] = None
_support_reason: str = ""


# ── COM / WinRT 小工具（手写 vtable）──────────────────────────────────────
def _vt_fn(ptr: int, index: int, restype, argtypes: tuple = ()):
    """取 COM 对象 vtable 第 index 个方法的可调用指针（自动把 this 放第一个参数）。"""
    vtable = ctypes.cast(ctypes.c_void_p(ptr), ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])


def _release(ptr: Optional[int]) -> None:
    if ptr:
        try:
            _vt_fn(int(ptr), 2, ctypes.c_ulong)(int(ptr))
        except Exception:  # noqa: BLE001
            pass


def _qi(ptr: int, iid: _GUID) -> Optional[int]:
    out = ctypes.c_void_p()
    try:
        hr = _vt_fn(ptr, 0, ctypes.c_long, (ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)))(
            ptr, ctypes.byref(iid), ctypes.byref(out))
    except Exception:  # noqa: BLE001
        return None
    return int(out.value) if hr >= 0 and out.value else None


def _hr(hr: int, what: str) -> None:
    if hr < 0:
        raise CaptureError(f"WGC {what} 失败（HRESULT=0x{hr & 0xFFFFFFFF:08X}）")


def _init_winrt(what: str = "初始化 WinRT") -> None:
    """每个线程一次 RoInitialize；线程已被别的模式（如 MTA）初始化过也继续用。"""
    if getattr(_tls, "inited", False):
        return
    if _combase is None:
        raise CaptureError(f"WGC {what} 失败：combase.dll 不可用")
    hr = int(_combase.RoInitialize(_RO_INIT_STA))
    if hr < 0 and (hr & 0xFFFFFFFF) != _RPC_E_CHANGED_MODE:
        raise CaptureError(f"WGC {what} 失败（RoInitialize HRESULT=0x{hr & 0xFFFFFFFF:08X}）")
    _tls.inited = True


def _activation_factory(class_name: str, iid: _GUID, what: str) -> int:
    h = ctypes.c_void_p()
    hr = int(_combase.WindowsCreateString(class_name, len(class_name), ctypes.byref(h)))
    if hr < 0:
        raise CaptureError(f"WGC {what} 失败（WindowsCreateString=0x{hr & 0xFFFFFFFF:08X}）")
    try:
        out = ctypes.c_void_p()
        hr = int(_combase.RoGetActivationFactory(h, ctypes.byref(iid), ctypes.byref(out)))
    finally:
        _combase.WindowsDeleteString(h)
    if hr < 0 or not out.value:
        raise CaptureError(
            f"WGC {what} 失败：拿不到激活工厂 {class_name}（HRESULT=0x{hr & 0xFFFFFFFF:08X}，"
            "需要 Windows 10 2004+）")
    return int(out.value)


def _windows_build() -> int:
    try:
        return int(sys.getwindowsversion().build)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return 0


def _wgc_supported() -> bool:
    """WGC 是否可用（缓存结果）；不可用时 _support_reason 写明原因。"""
    global _support_cache, _support_reason
    if _support_cache is not None:
        return _support_cache
    ok = False
    reason = ""
    try:
        build = _windows_build()
        if build < MIN_BUILD:
            reason = f"系统版本过低（build {build} < {MIN_BUILD}，需要 Windows 10 2004+）"
        elif _combase is None or _d3d11 is None:
            reason = _DLL_ERR or "WinRT/D3D11 动态库不可用"
        else:
            _init_winrt("可用性检查")
            factory = _activation_factory("Windows.Graphics.Capture.GraphicsCaptureSession",
                                           IID_SessionStatics, "可用性检查")
            try:
                supported = ctypes.c_int(0)
                hr = int(_vt_fn(factory, 6, ctypes.c_long, (ctypes.POINTER(ctypes.c_int),))(
                    factory, ctypes.byref(supported)))
                if hr >= 0 and supported.value:
                    ok = True
                else:
                    reason = ("系统 GraphicsCaptureSession.IsSupported=false"
                              f"（HRESULT=0x{hr & 0xFFFFFFFF:08X}）")
            finally:
                _release(factory)
    except CaptureError as e:
        reason = str(e)
    except Exception as e:  # noqa: BLE001
        reason = f"{type(e).__name__}: {e}"
    _support_cache = ok
    _support_reason = "" if ok else reason
    return ok


class WgcBackend(CaptureBackend):
    """Windows Graphics Capture 窗口级抓屏：抓窗口内容，按客户区裁切后返回 Frame。"""

    name = "wgc"
    requires_foreground = False
    #: grab 等新帧的最长时间（秒）
    grab_timeout = 0.25
    #: start 后等首帧的最长时间（秒）
    first_frame_timeout = 2.0

    def __init__(self, hwnd: int):
        super().__init__(hwnd)
        self._lock = threading.RLock()
        self._raw_device: Optional[int] = None
        self._raw_ctx: Optional[int] = None
        self._winrt_device: Optional[int] = None
        self._item: Optional[int] = None
        self._pool: Optional[int] = None
        self._session: Optional[int] = None
        self._staging: Optional[int] = None
        self._staging_size = (0, 0)
        self._item_size = (0, 0)
        self._last: Optional[np.ndarray] = None

    @classmethod
    def is_available(cls) -> bool:
        return bool(_wgc_supported())

    @classmethod
    def unavailable_reason(cls) -> str:
        _wgc_supported()
        return _support_reason

    # ── 生命周期 ────────────────────────────────────────────────────────
    def start(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            if not _wgc_supported():
                raise CaptureError(f"WGC 不可用：{_support_reason or '系统不支持'}")
            if not api.user32.IsWindow(int(self.hwnd)):
                raise CaptureError("WGC 启动失败：窗口句柄无效")
            step = "初始化"
            try:
                _init_winrt("启动")
                step = "创建 D3D11 设备"
                dev = ctypes.c_void_p()
                ctx = ctypes.c_void_p()
                hr = int(_d3d11.D3D11CreateDevice(
                    None, 1, None, 0x20, None, 0, 7, ctypes.byref(dev), None, ctypes.byref(ctx)))
                _hr(hr, "创建 D3D11 设备")
                if not dev.value or not ctx.value:
                    raise CaptureError("WGC 创建 D3D11 设备失败：返回空设备")
                self._raw_device = int(dev.value)
                self._raw_ctx = int(ctx.value)
                step = "创建 WinRT Direct3D 设备"
                dxgi_dev = _qi(self._raw_device, IID_IDXGIDevice)
                if not dxgi_dev:
                    raise CaptureError("WGC 创建 WinRT Direct3D 设备失败：D3D11 设备没有 IDXGIDevice")
                try:
                    inspectable = ctypes.c_void_p()
                    hr = int(_d3d11.CreateDirect3D11DeviceFromDXGIDevice(dxgi_dev, ctypes.byref(inspectable)))
                finally:
                    _release(dxgi_dev)
                _hr(hr, "创建 WinRT Direct3D 设备")
                self._winrt_device = int(inspectable.value)
                step = "创建 GraphicsCaptureItem"
                interop = _activation_factory("Windows.Graphics.Capture.GraphicsCaptureItem",
                                              IID_IGraphicsCaptureItemInterop, step)
                try:
                    item = ctypes.c_void_p()
                    hr = int(_vt_fn(interop, _VT_ITEM_INTEROP_CREATE_FOR_WINDOW, ctypes.c_long,
                                    (ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)))(
                        interop, int(self.hwnd), ctypes.byref(IID_IGraphicsCaptureItem), ctypes.byref(item)))
                finally:
                    _release(interop)
                if hr < 0 or not item.value:
                    raise CaptureError(
                        f"WGC 创建 GraphicsCaptureItem 失败（窗口 0x{int(self.hwnd):X} 不可捕获，"
                        f"HRESULT=0x{hr & 0xFFFFFFFF:08X}）")
                self._item = int(item.value)

                size = _SizeInt32()
                hr = int(_vt_fn(self._item, _VT_ITEM_SIZE, ctypes.c_long, (ctypes.POINTER(_SizeInt32),))(
                    self._item, ctypes.byref(size)))
                _hr(hr, "读取窗口尺寸")
                if size.width <= 0 or size.height <= 0:
                    raise CaptureError(f"WGC 窗口尺寸非法：{size.width}x{size.height}")
                self._item_size = (int(size.width), int(size.height))

                step = "创建帧池"
                self._pool = self._create_pool(self._item_size)
                session = ctypes.c_void_p()
                hr = int(_vt_fn(self._pool, _VT_POOL_CREATE_SESSION, ctypes.c_long,
                                (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)))(
                    self._pool, self._item, ctypes.byref(session)))
                if hr < 0 or not session.value:
                    raise CaptureError(f"WGC 创建抓取会话失败（HRESULT=0x{hr & 0xFFFFFFFF:08X}）")
                self._session = int(session.value)
                # 光标/黄框：能关就关（Win10 1809+ / Win11）；没有对应接口就跳过
                s2 = _qi(self._session, IID_Session2)
                if s2:
                    try:
                        _vt_fn(s2, _VT_SESSION2_PUT_CURSOR, ctypes.c_long, (ctypes.c_int,))(s2, 0)
                    finally:
                        _release(s2)
                s3 = _qi(self._session, IID_Session3)
                if s3:
                    try:
                        _vt_fn(s3, _VT_SESSION3_PUT_BORDER, ctypes.c_long, (ctypes.c_int,))(s3, 0)
                    finally:
                        _release(s3)
                hr = int(_vt_fn(self._session, _VT_SESSION_START, ctypes.c_long)(self._session))
                _hr(hr, "StartCapture")
                self._last = None
                step = "等首帧"
                first = self._grab_raw(max_wait=self.first_frame_timeout)
                if first is None:
                    raise CaptureError(
                        f"WGC 启动后 {self.first_frame_timeout:.1f}s 内没拿到画面（窗口可能已最小化，"
                        "或被受保护内容挡住）")
                self._last = first
            except CaptureError:
                self._release_all()
                raise
            except Exception as e:  # noqa: BLE001
                self._release_all()
                raise CaptureError(f"WGC {step} 异常：{type(e).__name__}: {e}") from e

    def _create_pool(self, size: tuple[int, int]) -> int:
        """建帧池：优先 CreateFreeThreaded（不依赖消息循环，跨线程可抓），老系统退普通 Create。"""
        w, h = int(size[0]), int(size[1])
        packed = ((h & 0xFFFFFFFF) << 32) | (w & 0xFFFFFFFF)
        pool = ctypes.c_void_p()
        hr = -1
        try:
            sf2 = _activation_factory("Windows.Graphics.Capture.Direct3D11CaptureFramePool",
                                      IID_PoolStatics2, "创建帧池")
        except CaptureError:
            sf2 = 0
        if sf2:
            try:
                hr = int(_vt_fn(sf2, 6, ctypes.c_long,
                                (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                 ctypes.POINTER(ctypes.c_void_p)))(
                    sf2, self._winrt_device, _PIXEL_FORMAT_BGRA8, 2, packed, ctypes.byref(pool)))
            finally:
                _release(sf2)
            if hr >= 0 and pool.value:
                return int(pool.value)
        sf = _activation_factory("Windows.Graphics.Capture.Direct3D11CaptureFramePool",
                                 IID_PoolStatics, "创建帧池")
        try:
            hr = int(_vt_fn(sf, 6, ctypes.c_long,
                            (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                             ctypes.POINTER(ctypes.c_void_p)))(
                sf, self._winrt_device, _PIXEL_FORMAT_BGRA8, 2, packed, ctypes.byref(pool)))
        finally:
            _release(sf)
        if hr < 0 or not pool.value:
            raise CaptureError(f"WGC 创建帧池失败（HRESULT=0x{hr & 0xFFFFFFFF:08X}）")
        return int(pool.value)

    def stop(self) -> None:
        with self._lock:
            self._release_all()

    def _release_all(self) -> None:
        for attr in ("_session", "_pool", "_item", "_winrt_device", "_staging", "_raw_ctx", "_raw_device"):
            ptr = getattr(self, attr)
            if ptr:
                _release(ptr)
                setattr(self, attr, None)
        self._staging_size = (0, 0)
        self._last = None

    # ── 抓帧 ────────────────────────────────────────────────────────────
    def _grab_raw(self, max_wait: float = 0.25) -> Optional[np.ndarray]:
        """从帧池取一帧（窗口整窗内容，BGRA→BGR numpy）；等不到返回 None。"""
        if self._pool is None:
            return None
        deadline = time.monotonic() + max(0.0, float(max_wait))
        frame_ptr = 0
        while True:
            f = ctypes.c_void_p()
            hr = int(_vt_fn(self._pool, _VT_POOL_TRY_NEXT_FRAME, ctypes.c_long,
                            (ctypes.POINTER(ctypes.c_void_p),))(self._pool, ctypes.byref(f)))
            if hr >= 0 and f.value:
                frame_ptr = int(f.value)
                break
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.005)
        surf = 0
        access = 0
        try:
            s = ctypes.c_void_p()
            hr = int(_vt_fn(frame_ptr, _VT_FRAME_SURFACE, ctypes.c_long,
                            (ctypes.POINTER(ctypes.c_void_p),))(frame_ptr, ctypes.byref(s)))
            _hr(hr, "取帧表面")
            if not s.value:
                return None
            surf = int(s.value)
            access = _qi(surf, IID_DxgiInterfaceAccess)
            if not access:
                raise CaptureError("WGC 取帧失败：surface 没有 IDirect3DDxgiInterfaceAccess")
            tex = ctypes.c_void_p()
            hr = int(_vt_fn(access, _VT_ACCESS_GET_INTERFACE, ctypes.c_long,
                            (ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)))(
                access, ctypes.byref(IID_ID3D11Texture2D), ctypes.byref(tex)))
            _hr(hr, "取帧纹理")
            if not tex.value:
                raise CaptureError("WGC 取帧失败：GetInterface 返回空纹理")
            try:
                return self._to_bgr(int(tex.value))
            finally:
                _release(int(tex.value))
        finally:
            if access:
                _release(access)
            if surf:
                _release(surf)
            _release(frame_ptr)

    def _to_bgr(self, tex_raw: int) -> np.ndarray:
        """ID3D11Texture2D → staging 纹理 → Map → BGR numpy（整窗尺寸）。"""
        w, h = self._item_size
        if self._staging is None or self._staging_size != (w, h):
            if self._staging is not None:
                _release(self._staging)
                self._staging = None
            desc = _D3D11Texture2DDesc()
            desc.Width = w
            desc.Height = h
            desc.MipLevels = 1
            desc.ArraySize = 1
            desc.Format = _DXGI_FORMAT_BGRA8
            desc.SampleDesc.Count = 1
            desc.SampleDesc.Quality = 0
            desc.Usage = _D3D11_USAGE_STAGING
            desc.CPUAccessFlags = _D3D11_CPU_ACCESS_READ
            desc.BindFlags = 0
            desc.MiscFlags = 0
            stage = ctypes.c_void_p()
            hr = int(_vt_fn(self._raw_device, _VT_DEV_CREATE_TEXTURE2D, ctypes.c_long,
                            (ctypes.POINTER(_D3D11Texture2DDesc), ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_void_p)))(
                self._raw_device, ctypes.byref(desc), None, ctypes.byref(stage)))
            if hr < 0 or not stage.value:
                raise CaptureError(f"WGC 创建 staging 纹理失败（HRESULT=0x{hr & 0xFFFFFFFF:08X}）")
            self._staging = int(stage.value)
            self._staging_size = (w, h)
        stage_raw = self._staging
        _vt_fn(self._raw_ctx, _VT_CTX_COPY_RESOURCE, None, (ctypes.c_void_p, ctypes.c_void_p))(
            self._raw_ctx, stage_raw, tex_raw)
        mapped = _D3D11MappedSubresource()
        hr = int(_vt_fn(self._raw_ctx, _VT_CTX_MAP, ctypes.c_long,
                        (ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                         ctypes.POINTER(_D3D11MappedSubresource)))(
            self._raw_ctx, stage_raw, 0, _D3D11_MAP_READ, 0, ctypes.byref(mapped)))
        if hr < 0 or not mapped.pData:
            raise CaptureError(f"WGC Map staging 纹理失败（HRESULT=0x{hr & 0xFFFFFFFF:08X}）")
        try:
            pitch = int(mapped.RowPitch)
            if pitch < w * 4:
                raise CaptureError(f"WGC staging 纹理行宽不足（pitch={pitch} < {w * 4}）")
            raw = ctypes.string_at(mapped.pData, pitch * h)
        finally:
            _vt_fn(self._raw_ctx, _VT_CTX_UNMAP, None, (ctypes.c_void_p, ctypes.c_uint))(
                self._raw_ctx, stage_raw, 0)
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(h, pitch)[:, : w * 4].reshape(h, w, 4)
        return arr[:, :, :3].copy()

    def _crop_to_client(self, full: np.ndarray) -> Frame:
        """整窗画面 → 按客户区裁切，返回客户区对齐的 Frame（偏移夹到画面内）。"""
        fh, fw = full.shape[:2]
        try:
            wr = api.get_window_rect(self.hwnd)
            cr = api.get_client_rect(self.hwnd)
            sl, st = api.client_to_screen(self.hwnd, 0, 0)
            ox = int(sl) - int(wr.left)
            oy = int(st) - int(wr.top)
            cw, ch = int(cr.width), int(cr.height)
        except Exception:  # noqa: BLE001 - 拿不到窗口几何就返回整窗
            if not api.user32.IsWindow(int(self.hwnd)):
                raise CaptureError(f"目标窗口 0x{int(self.hwnd):X} 已不存在")
            return Frame(image=full, source=self.name)
        if cw <= 0 or ch <= 0:
            return Frame(image=full, source=self.name)
        x0 = max(0, min(ox, fw - 1))
        y0 = max(0, min(oy, fh - 1))
        x1 = max(x0 + 1, min(fw, x0 + cw))
        y1 = max(y0 + 1, min(fh, y0 + ch))
        crop = full[y0:y1, x0:x1]
        # 画面原点对应客户区坐标 (x0-ox, y0-oy)（正常窗口是 (0,0)）
        return Frame(image=crop, offset=(x0 - ox, y0 - oy), source=self.name)

    def grab(self) -> Frame:
        with self._lock:
            if self._session is None:
                raise CaptureError("WGC 后端未 start()")
            # 窗口没了（已关闭/进程已退出）必须报错，不能把缓存旧帧当当前画面
            if not api.user32.IsWindow(int(self.hwnd)):
                raise CaptureError(f"目标窗口 0x{int(self.hwnd):X} 已不存在")
            _init_winrt("抓帧")
            try:
                full = self._grab_raw(max_wait=self.grab_timeout)
            except CaptureError:
                raise
            except Exception as e:  # noqa: BLE001
                raise CaptureError(f"WGC 抓帧异常：{type(e).__name__}: {e}") from e
            if full is None:
                if not api.user32.IsWindow(int(self.hwnd)):
                    raise CaptureError(f"目标窗口 0x{int(self.hwnd):X} 已不存在")
                if self._last is not None:
                    return self._crop_to_client(self._last)
                raise CaptureError(
                    f"WGC {self.grab_timeout:.2f}s 内没拿到新帧（窗口最小化或画面未更新）")
            self._last = full
            return self._crop_to_client(full)


__all__ = ["WgcBackend"]
