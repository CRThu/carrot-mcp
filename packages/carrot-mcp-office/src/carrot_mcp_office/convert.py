"""Legacy format conversion (.doc/.xls -> .docx/.xlsx) via win32com,
plus lock-tolerant read helpers for Office files opened in Word/Excel.
"""

from __future__ import annotations

import contextlib
import gc
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path

# 硬超时阈值（秒）：防止 COM 异常挂死拖垮 MCP 主进程，同时允许 10MB+ 大文档完成转换
CONVERT_TIMEOUT_SECONDS = 120

# Office 常量：禁用宏安全弹窗
_MSO_AUTOMATION_SECURITY_FORCE_DISABLE = 3
_WD_FORMAT_XML_DOCUMENT = 16
_XL_OPEN_XML_WORKBOOK = 51

_LEGACY_TO_MODERN = {".doc": ".docx", ".xls": ".xlsx"}


def _has_win32com() -> bool:
    """Check if win32com.client is available."""
    try:
        import win32com.client  # noqa: F401
        return True
    except ImportError:
        return False


def _converted_cache_path(src_path: str, target_ext: str) -> str:
    """计算只读隐式转换的临时缓存路径（按路径 + mtime_ns + size 生成指纹，杜绝同秒修改或旧 mtime 覆盖脏读）。"""
    abs_path = os.path.abspath(src_path)
    key = abs_path.lower() if sys.platform == "win32" else abs_path
    st = os.stat(abs_path)
    fingerprint = f"{key}|{st.st_mtime_ns}|{st.st_size}"
    digest = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:16]
    stem = Path(abs_path).stem
    return str(Path(tempfile.gettempdir()) / "carrot-mcp-office" / digest / f"{stem}{target_ext}")


def reject_legacy_write(path: str) -> dict | None:
    """写工具遇到 .doc/.xls 时直接拒绝并引导调用 convert_legacy。"""
    ext = Path(path).suffix.lower()
    if ext in _LEGACY_TO_MODERN:
        modern_ext = _LEGACY_TO_MODERN[ext]
        return {
            "status": "error",
            "message": (
                f"Legacy format '{ext}' cannot be edited in place. "
                f"Call convert_legacy(path, output_path) first to convert it to '{modern_ext}', "
                f"then edit the converted file."
            ),
        }
    return None


def _copy_file_shared(src: str, dst: str) -> None:
    """拷贝文件到目标路径；Windows 下若被 Word/Excel 占锁则降级用共享读句柄拷贝。"""
    try:
        shutil.copy2(src, dst)
        return
    except PermissionError:
        if sys.platform != "win32":
            raise

    # Windows 共享读降级：允许与已打开写句柄的 Office 进程并发读取快照
    import ctypes
    from ctypes import wintypes

    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 0x00000001
    FILE_SHARE_WRITE = 0x00000002
    FILE_SHARE_DELETE = 0x00000004
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # 64 位 Windows 必须显式声明 argtypes/restype，否则 HANDLE 按 32 位 c_int 截断
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateFileW(
        src,
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        raise PermissionError(13, f"Cannot read locked file (WinError {err})", src)

    try:
        chunk_size = 1024 * 1024
        buf = ctypes.create_string_buffer(chunk_size)
        bytes_read = wintypes.DWORD(0)
        with open(dst, "wb") as out_f:
            while True:
                ok = kernel32.ReadFile(handle, buf, chunk_size, ctypes.byref(bytes_read), None)
                if not ok:
                    err = ctypes.get_last_error()
                    raise OSError(f"ReadFile failed (WinError {err}): {src}")
                if bytes_read.value == 0:
                    break
                out_f.write(buf.raw[: bytes_read.value])
    finally:
        kernel32.CloseHandle(handle)


@contextlib.contextmanager
def readable_file_path(path: str) -> Iterator[str]:
    """为只读操作提供可安全打开的文件路径。

    默认零拷贝直接返回原路径；若原文件被 Word/Excel 独占加锁，则拷贝临时快照并在退出时清理。
    """
    can_read_directly = False
    try:
        with open(path, "rb"):
            can_read_directly = True
    except PermissionError:
        pass

    # yield 必须位于 try 块外，防止调用方 with 块内抛 PermissionError 触发二次 yield
    if can_read_directly:
        yield path
        return

    ext = Path(path).suffix
    tmp_dir = tempfile.mkdtemp(prefix="carrot_office_read_")
    tmp_path = os.path.join(tmp_dir, f"snapshot{ext}")
    try:
        _copy_file_shared(path, tmp_path)
        yield tmp_path
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def format_lock_error(path: str, exc: PermissionError) -> str:
    """将 Windows 文件占锁 PermissionError 转为可读提示。"""
    return (
        f"File is locked by another application (e.g. Word/Excel). "
        f"Please close it and retry: {path} ({exc})"
    )


def _convert_doc_to_docx_inproc(src_path: str, dst_path: str) -> None:
    """在当前进程内通过 Word COM 将临时 .doc 转为 .docx（全禁弹窗、宏与密码阻塞）。"""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    word = None
    doc = None
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        try:
            word.AutomationSecurity = _MSO_AUTOMATION_SECURITY_FORCE_DISABLE
        except Exception:
            pass
        doc = word.Documents.Open(
            os.path.abspath(src_path),
            ConfirmConversions=False,
            ReadOnly=True,
            AddToRecentFiles=False,
            PasswordDocument="",
            WritePasswordDocument="",
            NoEncodingDialog=True,
        )
        doc.SaveAs(os.path.abspath(dst_path), FileFormat=_WD_FORMAT_XML_DOCUMENT)
    finally:
        if doc is not None:
            try:
                doc.Close(SaveChanges=0)
            except Exception:
                pass
            doc = None
        if word is not None:
            try:
                word.Quit()
            except Exception:
                pass
            word = None
        gc.collect()
        pythoncom.CoUninitialize()


def _convert_xls_to_xlsx_inproc(src_path: str, dst_path: str) -> None:
    """在当前进程内通过 Excel COM 将临时 .xls 转为 .xlsx（全禁弹窗、宏与密码阻塞）。"""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    excel = None
    wb = None
    try:
        excel = win32com.client.DispatchEx("Excel.Application")
        excel.Visible = False
        excel.DisplayAlerts = False
        try:
            excel.AutomationSecurity = _MSO_AUTOMATION_SECURITY_FORCE_DISABLE
        except Exception:
            pass
        wb = excel.Workbooks.Open(
            os.path.abspath(src_path),
            UpdateLinks=0,
            ReadOnly=True,
            Password="",
            WriteResPassword="",
            IgnoreReadOnlyRecommended=True,
            Notify=False,
        )
        wb.SaveAs(os.path.abspath(dst_path), FileFormat=_XL_OPEN_XML_WORKBOOK)
    finally:
        if wb is not None:
            try:
                wb.Close(SaveChanges=False)
            except Exception:
                pass
            wb = None
        if excel is not None:
            try:
                excel.Quit()
            except Exception:
                pass
            excel = None
        gc.collect()
        pythoncom.CoUninitialize()


def _run_com_subprocess(kind: str, src_path: str, dst_path: str, timeout: int = CONVERT_TIMEOUT_SECONDS) -> None:
    """在独立子进程中执行 COM 转换，防止异常弹窗拖死 MCP 主进程。"""
    cmd = [sys.executable, "-m", "carrot_mcp_office.convert", kind, src_path, dst_path]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"COM conversion timed out after {timeout}s") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(detail)


def _convert_via_temp(
    src_path: str,
    dst_path: str,
    kind: str,
    timeout: int = CONVERT_TIMEOUT_SECONDS,
) -> str:
    """先拷贝原文件到临时目录再转换，成功后原子落盘到目标路径。"""
    abs_src = os.path.abspath(src_path)
    abs_dst = os.path.abspath(dst_path)
    src_ext = Path(abs_src).suffix
    dst_ext = Path(abs_dst).suffix

    os.makedirs(os.path.dirname(abs_dst), exist_ok=True)

    tmp_dir = tempfile.mkdtemp(prefix="carrot_office_conv_")
    tmp_src = os.path.join(tmp_dir, f"input{src_ext}")
    tmp_out = os.path.join(tmp_dir, f"output{dst_ext}")
    # 加入随机后缀，防止同进程并发转换同一目标时互相覆盖
    staged_target = f"{abs_dst}.tmp_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    try:
        # 拷贝副本彻底绕开前台 Word/Excel 对原文件的独占锁与锁定弹窗
        _copy_file_shared(abs_src, tmp_src)
        _run_com_subprocess(kind, tmp_src, tmp_out, timeout=timeout)
        if not os.path.exists(tmp_out):
            raise RuntimeError("Conversion finished without producing output file")
        # 先落盘到目标目录临时文件再原子替换，避免跨盘移动或中途失败留下坏文件
        shutil.copy2(tmp_out, staged_target)
        try:
            os.replace(staged_target, abs_dst)
        except PermissionError as exc:
            # 显式将 filename 归因到真实目标路径，避免泄漏 .tmp_* 暂存文件名
            raise PermissionError(13, str(exc), abs_dst) from exc
        return abs_dst
    finally:
        if os.path.exists(staged_target):
            try:
                os.remove(staged_target)
            except OSError:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _convert_doc_to_docx(doc_path: str, output_path: str | None = None) -> str:
    """Convert .doc to .docx via isolated win32com subprocess. Returns the output .docx path."""
    target = output_path if output_path is not None else _converted_cache_path(doc_path, ".docx")
    return _convert_via_temp(doc_path, target, "doc")


def _convert_xls_to_xlsx(xls_path: str, output_path: str | None = None) -> str:
    """Convert .xls to .xlsx via isolated win32com subprocess. Returns the output .xlsx path."""
    target = output_path if output_path is not None else _converted_cache_path(xls_path, ".xlsx")
    return _convert_via_temp(xls_path, target, "xls")


def convert_legacy_file(path: str, output_path: str) -> str:
    """显式将 .doc/.xls 转换为指定路径的 .docx/.xlsx（供 convert_legacy 工具调用）。"""
    ext = Path(path).suffix.lower()
    if ext not in _LEGACY_TO_MODERN:
        raise ValueError(f"Unsupported legacy format '{ext}'. Expected '.doc' or '.xls'.")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Source file not found: {path}")

    expected_ext = _LEGACY_TO_MODERN[ext]
    out_ext = Path(output_path).suffix.lower()
    if out_ext != expected_ext:
        raise ValueError(f"Output path must end with '{expected_ext}' for '{ext}' input, got '{output_path}'.")

    if not _has_win32com():
        raise RuntimeError(f"Legacy {ext} conversion requires pywin32 (Windows only). Install with: pip install pywin32")

    if ext == ".doc":
        return _convert_doc_to_docx(path, output_path=output_path)
    return _convert_xls_to_xlsx(path, output_path=output_path)


def ensure_docx_format(path: str) -> tuple[str, str | None]:
    """Ensure the file is readable in .docx format (read-only temp cache conversion).

    Returns (path, error_message). For .doc files, converts into the system temp cache
    directory without polluting the source directory, reusing the cached .docx if newer.
    """
    ext = Path(path).suffix.lower()
    if ext != ".doc":
        return path, None

    if not os.path.isfile(path):
        return path, None

    try:
        cached_path = _converted_cache_path(path, ".docx")
        if os.path.isfile(cached_path):
            return cached_path, None
    except OSError as e:
        return path, f"Failed to inspect .doc file: {e}"

    if not _has_win32com():
        return path, "Legacy .doc conversion requires pywin32 (Windows only). Install with: pip install pywin32"

    try:
        new_path = _convert_doc_to_docx(path, output_path=cached_path)
        return new_path, None
    except Exception as e:
        return path, f"Failed to convert .doc to .docx: {e}"


def ensure_xlsx_format(path: str) -> tuple[str, str | None]:
    """Ensure the file is readable in .xlsx format (read-only temp cache conversion).

    Returns (path, error_message). For .xls files, converts into the system temp cache
    directory without polluting the source directory, reusing the cached .xlsx if unchanged.
    """
    ext = Path(path).suffix.lower()
    if ext != ".xls":
        return path, None

    if not os.path.isfile(path):
        return path, None

    try:
        cached_path = _converted_cache_path(path, ".xlsx")
        if os.path.isfile(cached_path):
            return cached_path, None
    except OSError as e:
        return path, f"Failed to inspect .xls file: {e}"

    if not _has_win32com():
        return path, "Legacy .xls conversion requires pywin32 (Windows only). Install with: pip install pywin32"

    try:
        new_path = _convert_xls_to_xlsx(path, output_path=cached_path)
        return new_path, None
    except Exception as e:
        return path, f"Failed to convert .xls to .xlsx: {e}"


def _cli_main(argv: list[str]) -> int:
    """子进程入口：python -m carrot_mcp_office.convert <doc|xls> <src> <dst>"""
    if len(argv) != 4 or argv[1] not in ("doc", "xls"):
        print("Usage: python -m carrot_mcp_office.convert <doc|xls> <src> <dst>", file=sys.stderr)
        return 2
    kind, src, dst = argv[1], argv[2], argv[3]
    try:
        if kind == "doc":
            _convert_doc_to_docx_inproc(src, dst)
        else:
            _convert_xls_to_xlsx_inproc(src, dst)
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv))
