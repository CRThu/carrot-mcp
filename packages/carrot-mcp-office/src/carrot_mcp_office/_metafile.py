"""Windows GDI+ metafile (EMF/WMF) to PNG rasterizer using ctypes (zero extra dependencies)."""

from __future__ import annotations

import atexit
import ctypes
import os
import sys
import tempfile
import threading
from ctypes import wintypes

_METAFILE_MIME_TYPES = {
    "image/x-emf",
    "image/emf",
    "image/x-wmf",
    "image/wmf",
    "application/x-msmetafile",
}
_METAFILE_EXTS = {".emf", ".wmf"}

# GDI+ 常量
_PIXEL_FORMAT_32BPP_ARGB = 0x0026200A
_INTERPOLATION_HIGH_QUALITY_BICUBIC = 7
_SMOOTHING_ANTI_ALIAS = 4
_TEXT_RENDERING_ANTI_ALIAS_GRID_FIT = 4
_WHITE_ARGB = 0xFFFFFFFF

# 默认渲染尺寸约束：小公式自动放大防模糊，大图封顶防内存膨胀
_DEFAULT_MAX_DIM = 2400
_SMALL_FORMULA_THRESHOLD = 300
_SMALL_FORMULA_SCALE = 3.0
_DEFAULT_SCALE = 2.0


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


# GDI+ 内置 PNG Encoder CLSID: {557CF406-1A04-11D3-9A73-0000F81EF32E}
_PNG_ENCODER_CLSID = _GUID(
    0x557CF406,
    0x1A04,
    0x11D3,
    (ctypes.c_ubyte * 8)(0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E),
)


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", wintypes.UINT),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", wintypes.BOOL),
        ("SuppressExternalCodecs", wintypes.BOOL),
    ]


_gdiplus_lock = threading.Lock()
_gdiplus_dll = None
_gdiplus_token = ctypes.c_void_p(0)


def _init_gdiplus():
    """懒加载并初始化 Windows GDI+（进程级单例，退出时自动关闭）。"""
    global _gdiplus_dll, _gdiplus_token
    if _gdiplus_dll is not None:
        return _gdiplus_dll

    if sys.platform != "win32":
        raise RuntimeError("EMF/WMF rasterization requires Windows GDI+")

    dll = ctypes.WinDLL("gdiplus")

    # 64 位 Windows 必须显式声明所有指针参数类型，防止句柄被 32 位截断
    dll.GdiplusStartup.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(_GdiplusStartupInput),
        ctypes.c_void_p,
    ]
    dll.GdiplusStartup.restype = wintypes.INT

    dll.GdiplusShutdown.argtypes = [ctypes.c_void_p]
    dll.GdiplusShutdown.restype = None

    dll.GdipLoadImageFromFile.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    dll.GdipLoadImageFromFile.restype = wintypes.INT

    dll.GdipDisposeImage.argtypes = [ctypes.c_void_p]
    dll.GdipDisposeImage.restype = wintypes.INT

    dll.GdipGetImageWidth.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.UINT)]
    dll.GdipGetImageWidth.restype = wintypes.INT

    dll.GdipGetImageHeight.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.UINT)]
    dll.GdipGetImageHeight.restype = wintypes.INT

    dll.GdipCreateBitmapFromScan0.argtypes = [
        wintypes.INT,
        wintypes.INT,
        wintypes.INT,
        wintypes.INT,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    dll.GdipCreateBitmapFromScan0.restype = wintypes.INT

    dll.GdipGetImageGraphicsContext.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    dll.GdipGetImageGraphicsContext.restype = wintypes.INT

    dll.GdipDeleteGraphics.argtypes = [ctypes.c_void_p]
    dll.GdipDeleteGraphics.restype = wintypes.INT

    dll.GdipGraphicsClear.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    dll.GdipGraphicsClear.restype = wintypes.INT

    dll.GdipSetInterpolationMode.argtypes = [ctypes.c_void_p, wintypes.INT]
    dll.GdipSetInterpolationMode.restype = wintypes.INT

    dll.GdipSetSmoothingMode.argtypes = [ctypes.c_void_p, wintypes.INT]
    dll.GdipSetSmoothingMode.restype = wintypes.INT

    dll.GdipSetTextRenderingHint.argtypes = [ctypes.c_void_p, wintypes.INT]
    dll.GdipSetTextRenderingHint.restype = wintypes.INT

    dll.GdipDrawImageRectI.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.INT,
        wintypes.INT,
        wintypes.INT,
        wintypes.INT,
    ]
    dll.GdipDrawImageRectI.restype = wintypes.INT

    dll.GdipSaveImageToFile.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
    ]
    dll.GdipSaveImageToFile.restype = wintypes.INT

    startup_input = _GdiplusStartupInput(1, None, False, False)
    token = ctypes.c_void_p(0)
    status = dll.GdiplusStartup(ctypes.byref(token), ctypes.byref(startup_input), None)
    if status != 0:
        raise RuntimeError(f"GdiplusStartup failed with status {status}")

    _gdiplus_dll = dll
    _gdiplus_token = token

    def _shutdown() -> None:
        global _gdiplus_dll, _gdiplus_token
        with _gdiplus_lock:
            if _gdiplus_dll is not None and _gdiplus_token.value:
                try:
                    _gdiplus_dll.GdiplusShutdown(_gdiplus_token)
                except Exception:
                    pass
                _gdiplus_token = ctypes.c_void_p(0)
                _gdiplus_dll = None

    atexit.register(_shutdown)
    return dll


def is_metafile(content_type: str | None, partname: str = "") -> bool:
    """判断图片是否为 Windows EMF/WMF 矢量元文件。"""
    if content_type and content_type.lower().strip() in _METAFILE_MIME_TYPES:
        return True
    lower_name = (partname or "").lower()
    return any(lower_name.endswith(ext) for ext in _METAFILE_EXTS)


def _compute_target_size(src_w: int, src_h: int, scale: float | None, max_dim: int) -> tuple[int, int]:
    """计算目标 PNG 像素尺寸：小公式自动放大，大图按上限等比缩放。"""
    if src_w <= 0 or src_h <= 0:
        raise ValueError(f"Invalid metafile dimensions: {src_w}x{src_h}")

    if scale is None:
        eff_scale = _SMALL_FORMULA_SCALE if max(src_w, src_h) <= _SMALL_FORMULA_THRESHOLD else _DEFAULT_SCALE
    else:
        eff_scale = max(0.1, float(scale))

    dst_w = max(1, int(round(src_w * eff_scale)))
    dst_h = max(1, int(round(src_h * eff_scale)))

    largest = max(dst_w, dst_h)
    if largest > max_dim:
        ratio = max_dim / largest
        dst_w = max(1, int(round(dst_w * ratio)))
        dst_h = max(1, int(round(dst_h * ratio)))

    return dst_w, dst_h


def metafile_to_png(
    data: bytes,
    ext: str = ".emf",
    scale: float | None = None,
    max_dim: int = _DEFAULT_MAX_DIM,
) -> bytes:
    """使用 Windows GDI+ 将 EMF/WMF 元文件栅格化为白底 PNG 字节流。"""
    if not data:
        raise ValueError("Empty metafile data")

    norm_ext = ext if ext.startswith(".") else f".{ext}"
    if norm_ext.lower() not in _METAFILE_EXTS:
        norm_ext = ".emf"

    with _gdiplus_lock:
        dll = _init_gdiplus()
        with tempfile.TemporaryDirectory(prefix="carrot_metafile_") as tmp_dir:
            src_path = os.path.join(tmp_dir, f"input{norm_ext}")
            dst_path = os.path.join(tmp_dir, "output.png")
            with open(src_path, "wb") as f:
                f.write(data)

            image = ctypes.c_void_p(0)
            bitmap = ctypes.c_void_p(0)
            graphics = ctypes.c_void_p(0)
            try:
                status = dll.GdipLoadImageFromFile(src_path, ctypes.byref(image))
                if status != 0 or not image.value:
                    raise RuntimeError(f"GdipLoadImageFromFile failed with status {status}")

                w = wintypes.UINT(0)
                h = wintypes.UINT(0)
                if dll.GdipGetImageWidth(image, ctypes.byref(w)) != 0 or dll.GdipGetImageHeight(image, ctypes.byref(h)) != 0:
                    raise RuntimeError("Failed to query metafile dimensions")

                dst_w, dst_h = _compute_target_size(w.value, h.value, scale=scale, max_dim=max_dim)

                status = dll.GdipCreateBitmapFromScan0(
                    dst_w, dst_h, 0, _PIXEL_FORMAT_32BPP_ARGB, None, ctypes.byref(bitmap)
                )
                if status != 0 or not bitmap.value:
                    raise RuntimeError(f"GdipCreateBitmapFromScan0 failed with status {status}")

                status = dll.GdipGetImageGraphicsContext(bitmap, ctypes.byref(graphics))
                if status != 0 or not graphics.value:
                    raise RuntimeError(f"GdipGetImageGraphicsContext failed with status {status}")

                # 填充纯白底，避免透明元文件在暗色/多模态渲染器中发黑
                dll.GdipGraphicsClear(graphics, _WHITE_ARGB)
                dll.GdipSetInterpolationMode(graphics, _INTERPOLATION_HIGH_QUALITY_BICUBIC)
                dll.GdipSetSmoothingMode(graphics, _SMOOTHING_ANTI_ALIAS)
                dll.GdipSetTextRenderingHint(graphics, _TEXT_RENDERING_ANTI_ALIAS_GRID_FIT)

                status = dll.GdipDrawImageRectI(graphics, image, 0, 0, dst_w, dst_h)
                if status != 0:
                    raise RuntimeError(f"GdipDrawImageRectI failed with status {status}")

                status = dll.GdipSaveImageToFile(bitmap, dst_path, ctypes.byref(_PNG_ENCODER_CLSID), None)
                if status != 0:
                    raise RuntimeError(f"GdipSaveImageToFile failed with status {status}")
            finally:
                if graphics.value:
                    dll.GdipDeleteGraphics(graphics)
                if bitmap.value:
                    dll.GdipDisposeImage(bitmap)
                if image.value:
                    dll.GdipDisposeImage(image)

            with open(dst_path, "rb") as f:
                return f.read()
