"""Carrot MCP IO Server - Async serial, TCP, UDP transport and physical framing."""
from __future__ import annotations

import asyncio
import atexit
import codecs
import sys
import time
import warnings
from importlib.metadata import version as pkg_version
from typing import Any, Literal

import cio
from cio.core.base import AsyncBaseTransport
from cio.core.exceptions import (
    ConnectionError as CioConnectionError,
    ReadTimeoutError,
    WriteTimeoutError,
)
from fastmcp import FastMCP

mcp = FastMCP("carrot-mcp-io")

_devices: dict[str, AsyncBaseTransport] = {}
_configs: dict[str, dict[str, Any]] = {}


def _encode(data: bytes, fmt: str) -> str:
    """Encode binary data to hex or ascii string representation."""
    if fmt == "hex":
        return data.hex().upper()
    return data.decode("ascii", errors="replace")


def _decode(data: str, fmt: str) -> bytes:
    """Decode hex or ascii string representation to raw bytes."""
    if fmt == "hex":
        return bytes.fromhex(data)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=DeprecationWarning)
        return codecs.decode(data, "unicode_escape").encode("raw_unicode_escape")


def _format_result(data: bytes, fmt: str) -> dict[str, Any]:
    """Format binary result with length and string data."""
    return {"length": len(data), "data": _encode(data, fmt)}


async def _cleanup_device(key: str) -> None:
    """Safely close device transport and remove from registry."""
    dev = _devices.pop(key, None)
    _configs.pop(key, None)
    if dev is not None:
        try:
            await dev.close()
        except Exception:
            pass


def _get_device(key: str) -> AsyncBaseTransport | None:
    """Get active open device by key, auto-clearing dead ones."""
    dev = _devices.get(key)
    if dev is None:
        return None
    if not dev.is_open:
        _devices.pop(key, None)
        _configs.pop(key, None)
        return None
    return dev


@mcp.tool()
def version() -> dict[str, Any]:
    """Get server version and underlying carrot-io engine info.

    Returns:
        {status, name, version, backend}
    """
    return {
        "status": "ok",
        "name": "carrot-mcp-io",
        "version": pkg_version("carrot-mcp-io"),
        "backend": f"carrot-io {cio.__version__}",
    }


@mcp.tool()
def list_transports() -> dict[str, Any]:
    """List available transport types and system serial ports.

    Returns:
        {status, transports: [serial, tcp, udp], serial_ports: [{port, description, hwid}]}
    """
    ports = cio.scan("serial")
    return {
        "status": "ok",
        "transports": ["serial", "tcp", "udp"],
        "serial_ports": [
            {
                "port": p.get("port", ""),
                "description": p.get("description", ""),
                "hwid": p.get("hwid", ""),
            }
            for p in ports
        ],
    }


@mcp.tool()
async def open(
    port: str,
    transport: Literal["serial", "tcp", "udp"] = "serial",
    host: str = "",
    net_port: int = 0,
    baudrate: int = 115200,
    bytesize: int = 8,
    parity: str = "N",
    stopbits: float = 1,
    read_timeout: float = 1.0,
    write_timeout: float = 1.0,
    buffer_size: int = 1048576,
    url: str | None = None,
) -> dict[str, Any]:
    """Open a physical serial or network connection.

    Args:
        port: Connection identifier (e.g. 'COM3' for serial, or a label like 'mydevice' for tcp/udp).
        transport: Transport type - 'serial', 'tcp', or 'udp' (default 'serial').
        host: Remote host for tcp/udp (e.g. '192.168.1.100').
        net_port: Remote port for tcp/udp (e.g. 5000).
        baudrate: Baud rate for serial (default 115200).
        bytesize: Data bits for serial (5, 6, 7, or 8).
        parity: Parity for serial ('N', 'E', 'O', 'M', 'S').
        stopbits: Stop bits for serial (1, 1.5, or 2).
        read_timeout: Default read timeout in seconds.
        write_timeout: Default write timeout in seconds.
        buffer_size: RX/TX buffer size in bytes (default 1MB).
        url: Optional direct URL specification (e.g. 'serial://COM3?baud=115200').

    Returns:
        {status, port, transport, ...} or {status, message} on error.
    """
    if transport not in ("serial", "tcp", "udp"):
        return {"status": "error", "message": f"Unknown transport: {transport}"}

    existing = _get_device(port)
    if existing:
        return {"status": "ok", "message": f"{port} is already open"}

    if url:
        target_url = url
    elif transport == "serial":
        target_url = (
            f"serial://{port}?baud={baudrate}&bytesize={bytesize}&parity={parity}&stopbits={stopbits}"
        )
    elif transport == "tcp":
        if not host:
            return {"status": "error", "message": "host is required for tcp transport"}
        if not net_port:
            return {"status": "error", "message": "net_port is required for tcp transport"}
        target_url = f"tcp://{host}:{net_port}"
    elif transport == "udp":
        if not host:
            return {"status": "error", "message": "host is required for udp transport"}
        if not net_port:
            return {"status": "error", "message": "net_port is required for udp transport"}
        target_url = f"udp://{host}:{net_port}"
    else:
        return {"status": "error", "message": "unreachable"}

    try:
        dev = cio.connect(
            target_url,
            timeout=read_timeout,
            buffer_size=buffer_size,
        )
        await dev.open()
    except Exception as e:
        msg = str(e)
        if "PermissionError" in msg or "Access is denied" in msg:
            msg = f"Port '{port}' is locked by another process (PermissionError). Please close other serial monitors."
        elif "FileNotFoundError" in msg or "NoSuchPort" in msg:
            avail = [p.get("port", "") for p in cio.scan("serial")]
            msg = f"Port '{port}' not found. Available serial ports: {avail}"
        return {"status": "error", "message": msg}

    _devices[port] = dev
    _configs[port] = {
        "transport": transport,
        "read_timeout": read_timeout,
        "write_timeout": write_timeout,
    }

    if transport == "serial":
        return {"status": "ok", "port": port, "transport": "serial", "baudrate": baudrate}
    elif transport == "tcp":
        return {"status": "ok", "port": port, "transport": "tcp", "host": host, "net_port": net_port}
    else:
        return {"status": "ok", "port": port, "transport": "udp", "host": host, "net_port": net_port}


@mcp.tool()
async def close(port: str) -> dict[str, Any]:
    """Close an open connection.

    Args:
        port: Connection identifier.

    Returns:
        {status, port} or {status, message} on error.
    """
    dev = _devices.pop(port, None)
    _configs.pop(port, None)
    if dev is None:
        return {"status": "error", "message": f"{port} is not open"}
    try:
        await dev.close()
    except Exception:
        pass
    return {"status": "ok", "port": port}


@mcp.tool()
async def write(port: str, hex: str | None = None, ascii: str | None = None) -> dict[str, Any]:
    """Write raw data to an open connection. Provide exactly one of hex or ascii.

    Args:
        port: Connection identifier.
        hex: Hex string, e.g. '48656C6C6F'.
        ascii: ASCII string with escape support, e.g. 'Hello\\nWorld', '\\x00\\x01'.

    Returns:
        {status, bytes_written} or {status, message} on error.
    """
    dev = _get_device(port)
    if dev is None:
        return {"status": "error", "message": f"{port} is not open"}

    if hex and ascii:
        return {"status": "error", "message": "Provide only one of hex or ascii"}

    if hex:
        try:
            raw = bytes.fromhex(hex)
        except ValueError:
            return {"status": "error", "message": "Invalid hex string"}
    elif ascii:
        try:
            raw = _decode(ascii, "ascii")
        except (ValueError, UnicodeDecodeError):
            return {"status": "error", "message": "Invalid ascii string"}
    else:
        return {"status": "error", "message": "Provide hex or ascii"}

    w_timeout = _configs.get(port, {}).get("write_timeout", 1.0)
    try:
        written = await dev.write(raw, timeout=w_timeout)
        return {"status": "ok", "bytes_written": written}
    except (asyncio.TimeoutError, WriteTimeoutError):
        return {"status": "error", "message": "Write timed out"}
    except Exception as e:
        await _cleanup_device(port)
        return {"status": "error", "message": str(e)}


@mcp.tool()
async def read(
    port: str,
    size: int = 256,
    until: str | None = None,
    exact: bool = False,
    fmt: Literal["hex", "ascii"] = "hex",
    timeout: float | None = None,
) -> dict[str, Any]:
    """Read data with physical framing options.

    Modes:
    1. Default: Reads available bytes from buffer or stream (up to `size`).
    2. Delimiter (`until`): Reads until specified delimiter is encountered (e.g. '\\n').
    3. Fixed length (`exact=True`): Waits until exactly `size` bytes have arrived.

    Args:
        port: Connection identifier.
        size: Max bytes to read (or exact bytes to read when exact=True, default 256).
        until: Delimiter string to wait for (e.g. '\\n' or '\\r\\n').
        exact: If True, blocks until exactly `size` bytes are read.
        fmt: Output format - 'hex' or 'ascii' (default 'hex').
        timeout: Override read timeout in seconds (optional, None uses session default).

    Returns:
        {status, length, data} or {status, message} on error.
    """
    dev = _get_device(port)
    if dev is None:
        return {"status": "error", "message": f"{port} is not open"}

    effective_timeout = timeout if timeout is not None else _configs.get(port, {}).get("read_timeout", 1.0)

    try:
        if until is not None:
            if not hasattr(dev, "read_until"):
                transport_name = _configs.get(port, {}).get("transport", "current")
                return {
                    "status": "error",
                    "message": f"{transport_name} transport does not support delimiter reading (until)",
                }
            raw_delim = _decode(until, "ascii")
            data = await dev.read_until(delimiter=raw_delim, timeout=effective_timeout)
        elif exact:
            if not hasattr(dev, "read_exact"):
                transport_name = _configs.get(port, {}).get("transport", "current")
                return {
                    "status": "error",
                    "message": f"{transport_name} transport does not support exact length reading (exact)",
                }
            data = await dev.read_exact(nbytes=size, timeout=effective_timeout)
        else:
            try:
                data = await dev.read(nbytes=size, timeout=effective_timeout)
            except (ReadTimeoutError, asyncio.TimeoutError):
                data = b""

        result = _format_result(data, fmt)
        result["status"] = "ok"
        return result
    except (ReadTimeoutError, asyncio.TimeoutError) as e:
        return {"status": "error", "message": f"Read timed out after {effective_timeout}s"}
    except Exception as e:
        await _cleanup_device(port)
        return {"status": "error", "message": str(e)}


@mcp.tool()
async def recv(port: str, size: int | None = None, fmt: Literal["hex", "ascii"] = "hex") -> dict[str, Any]:
    """Non-blocking read. Pulls available bytes from physical layer and returns whatever is in buffer.

    Args:
        port: Connection identifier.
        size: Max bytes to read (default: all available).
        fmt: Output format - 'hex' or 'ascii' (default 'hex').

    Returns:
        {status, length, data} or {status, message} on error.
    """
    dev = _get_device(port)
    if dev is None:
        return {"status": "error", "message": f"{port} is not open"}

    try:
        # Non-blocking pull from underlying physical pipe into FifoBuffer (Serial)
        if hasattr(dev, "_serial") and dev._serial and getattr(dev._serial, "in_waiting", 0) > 0:
            try:
                await asyncio.wait_for(dev._fetch_more(), timeout=0.01)
            except Exception:
                pass

        if hasattr(dev, "fifo"):
            avail = len(dev.fifo)
            read_len = avail if size is None else min(size, avail)
            data = dev.fifo.read(read_len)
        elif hasattr(dev, "packet_queue") and len(dev.packet_queue) > 0:
            pkt = dev.packet_queue.get()
            data = pkt or b""
            if size is not None and size > 0:
                data = data[:size]
        elif hasattr(dev, "_async_queue"):
            try:
                data = dev._async_queue.get_nowait()
                if size is not None and size > 0:
                    data = data[:size]
            except (asyncio.QueueEmpty, AttributeError):
                data = b""
        else:
            try:
                data = await dev.read(size or -1, timeout=0.001)
            except (ReadTimeoutError, asyncio.TimeoutError):
                data = b""

        result = _format_result(data, fmt)
        result["status"] = "ok"
        return result
    except Exception as e:
        await _cleanup_device(port)
        return {"status": "error", "message": str(e)}


@mcp.tool()
async def query(
    port: str,
    hex: str | None = None,
    ascii: str | None = None,
    until: str | None = None,
    delay: float = 0.0,
    timeout: float | None = None,
    fmt: Literal["hex", "ascii"] = "hex",
) -> dict[str, Any]:
    """Atomic Request-Response: writes command, waits optional delay, and reads response.

    Args:
        port: Connection identifier.
        hex: Hex command string to write.
        ascii: ASCII command string to write.
        until: Optional delimiter to wait for in response (e.g. '\\n').
        delay: Physical delay in seconds between write and read (default 0.0).
        timeout: Read timeout in seconds (optional).
        fmt: Output data format - 'hex' or 'ascii' (default 'hex').

    Returns:
        {status, length, data} or {status, message} on error.
    """
    w_res = await write(port=port, hex=hex, ascii=ascii)
    if w_res.get("status") != "ok":
        return w_res

    if delay > 0:
        await asyncio.sleep(delay)

    return await read(port=port, size=-1, until=until, fmt=fmt, timeout=timeout)


@mcp.tool()
async def history(port: str, limit: int = 50) -> dict[str, Any]:
    """Get structured TX/RX communication and timing history for a connection.

    Args:
        port: Connection identifier.
        limit: Max entries to return (default 50).

    Returns:
        {status, entries: [{ts, op, direction, data, length, pending}]}
    """
    dev = _get_device(port)
    if dev is None:
        return {"status": "error", "message": f"{port} is not open"}

    entries = dev.history(limit=limit)
    formatted = []
    for e in entries:
        data_bytes = e.data if e.data else b""
        formatted.append({
            "ts": e.time_str,
            "op": "write" if e.direction == "OUT" else "read",
            "direction": e.direction,
            "data": data_bytes.hex().upper(),
            "length": len(data_bytes),
            "pending": 0,
        })
    return {"status": "ok", "entries": formatted}


async def _exec_step(dev: AsyncBaseTransport, port: str, step: dict[str, Any], fmt: str) -> dict[str, Any]:
    """Execute a single script step."""
    op = step.get("op")
    if op == "write":
        data_str = step.get("data")
        hex_val = step.get("hex")
        ascii_val = step.get("ascii")
        if hex_val is None and ascii_val is None and data_str is not None:
            if fmt == "hex":
                hex_val = data_str
            else:
                ascii_val = data_str
        w_res = await write(port=port, hex=hex_val, ascii=ascii_val)
        if w_res.get("status") != "ok":
            return {"op": "write", "status": "error", "message": w_res.get("message", "Write failed")}
        return {"op": "write", "status": "ok", "bytes_written": w_res.get("bytes_written", 0)}

    elif op == "read":
        size = step.get("size", 256)
        timeout = step.get("timeout", 1.0)
        until = step.get("until")
        exact = step.get("exact", False)
        expect = step.get("expect")
        on_mismatch = step.get("on_mismatch", "stop")

        r_res = await read(port=port, size=size, until=until, exact=exact, fmt=fmt, timeout=timeout)
        if r_res.get("status") != "ok":
            return {"op": "read", "status": "error", "message": r_res.get("message", "Read failed")}

        data_str = r_res.get("data", "")
        result: dict[str, Any] = {"op": "read", "status": "ok", "data": data_str, "length": r_res.get("length", 0)}

        if expect is not None:
            expected_str = expect.upper() if fmt == "hex" else expect
            actual_str = data_str.upper() if fmt == "hex" else data_str
            if actual_str == expected_str:
                result["matched"] = True
            else:
                result["matched"] = False
                result["expected"] = expect
                if on_mismatch == "stop":
                    result["status"] = "error"
                    result["message"] = f"Expect mismatch: expected {expect}"
        return result

    elif op == "query":
        hex_val = step.get("hex")
        ascii_val = step.get("ascii")
        data_str = step.get("data")
        if hex_val is None and ascii_val is None and data_str is not None:
            if fmt == "hex":
                hex_val = data_str
            else:
                ascii_val = data_str
        until = step.get("until")
        delay = step.get("delay", 0.0)
        timeout = step.get("timeout")
        expect = step.get("expect")
        on_mismatch = step.get("on_mismatch", "stop")

        q_res = await query(
            port=port, hex=hex_val, ascii=ascii_val, until=until, delay=delay, timeout=timeout, fmt=fmt
        )
        if q_res.get("status") != "ok":
            return {"op": "query", "status": "error", "message": q_res.get("message", "Query failed")}

        q_data = q_res.get("data", "")
        result = {"op": "query", "status": "ok", "data": q_data, "length": q_res.get("length", 0)}
        if expect is not None:
            expected_str = expect.upper() if fmt == "hex" else expect
            actual_str = q_data.upper() if fmt == "hex" else q_data
            if actual_str == expected_str:
                result["matched"] = True
            else:
                result["matched"] = False
                result["expected"] = expect
                if on_mismatch == "stop":
                    result["status"] = "error"
                    result["message"] = f"Expect mismatch: expected {expect}"
        return result

    elif op == "recv":
        size = step.get("size")
        expect = step.get("expect")
        on_mismatch = step.get("on_mismatch", "stop")

        r_res = await recv(port=port, size=size, fmt=fmt)
        if r_res.get("status") != "ok":
            return {"op": "recv", "status": "error", "message": r_res.get("message", "Recv failed")}

        data_str = r_res.get("data", "")
        result = {"op": "recv", "status": "ok", "data": data_str, "length": r_res.get("length", 0)}
        if expect is not None:
            expected_str = expect.upper() if fmt == "hex" else expect
            actual_str = data_str.upper() if fmt == "hex" else data_str
            if actual_str == expected_str:
                result["matched"] = True
            else:
                result["matched"] = False
                result["expected"] = expect
                if on_mismatch == "stop":
                    result["status"] = "error"
                    result["message"] = f"Expect mismatch: expected {expect}"
        return result

    elif op == "wait":
        ms = step.get("ms", 0)
        await asyncio.sleep(ms / 1000.0)
        return {"op": "wait", "status": "ok", "ms": ms}

    elif op == "flush":
        if hasattr(dev, "flush"):
            await dev.flush()
        return {"op": "flush", "status": "ok"}

    else:
        return {"op": op, "status": "error", "message": f"Unknown op: {op}"}


@mcp.tool()
async def script(port: str, steps: list[dict[str, Any]], fmt: Literal["hex", "ascii"] = "hex") -> list[dict[str, Any]]:
    """Execute a sequence of I/O operations with expect matching.

    Args:
        port: Connection identifier.
        steps: List of operations. Each step is a dict with 'op' field:
            - {"op": "write", "hex"?: str, "ascii"?: str, "data"?: str}
            - {"op": "read", "size"?: int, "until"?: str, "exact"?: bool, "timeout"?: float, "expect"?: str, "on_mismatch"?: "stop"|"continue"}
            - {"op": "recv", "size"?: int, "expect"?: str, "on_mismatch"?: "stop"|"continue"}
            - {"op": "query", "hex"?: str, "ascii"?: str, "until"?: str, "delay"?: float, "timeout"?: float, "expect"?: str}
            - {"op": "wait", "ms": int}
            - {"op": "flush"}
        fmt: Data format for all steps - 'hex' or 'ascii' (default 'hex').

    Returns:
        List of step results with status, data, and step index.
    """
    dev = _get_device(port)
    if dev is None:
        return [{"op": "script", "status": "error", "message": f"{port} is not open"}]

    results: list[dict[str, Any]] = []
    for i, step in enumerate(steps):
        try:
            result = await _exec_step(dev, port, step, fmt)
            result["step"] = i
            results.append(result)
            if result.get("status") == "error":
                break
        except Exception as e:
            await _cleanup_device(port)
            results.append({"op": step.get("op"), "step": i, "status": "error", "message": str(e)})
            break
    return results


def _shutdown_all() -> None:
    """Synchronous atexit safety net to force release all OS device handles."""
    for port, dev in list(_devices.items()):
        try:
            if hasattr(dev, "_serial") and dev._serial:
                dev._serial.close()
            if hasattr(dev, "_writer") and dev._writer:
                dev._writer.close()
            if hasattr(dev, "_sock") and dev._sock:
                dev._sock.close()
            dev._is_open = False
        except Exception:
            pass
    _devices.clear()
    _configs.clear()


def main():
    """Main CLI entry point for carrot-mcp-io."""
    atexit.register(_shutdown_all)
    print("carrot-mcp-io server ready", file=sys.stderr)
    mcp.run()


if __name__ == "__main__":
    main()
