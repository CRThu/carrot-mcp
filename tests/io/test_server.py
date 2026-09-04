"""Comprehensive tests for MCP IO Server tools based on carrot-io engine."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from cio.testing.mock import MockTransport

from carrot_mcp_io.server import (
    _cleanup_device,
    _configs,
    _decode,
    _devices,
    _encode,
    _format_result,
    _get_device,
    _shutdown_all,
    close,
    history,
    list_transports,
    open,
    query,
    read,
    recv,
    script,
    version,
    write,
)


@pytest.fixture(autouse=True)
def cleanup_devices():
    """Ensure clean registry before and after each test."""
    _shutdown_all()
    yield
    _shutdown_all()


def _register_mock(port: str = "COM3", is_open: bool = True) -> MockTransport:
    """Register an in-memory mock transport into the server session registry."""
    dev = MockTransport(address=port)
    dev._is_open = is_open
    _devices[port] = dev
    _configs[port] = {
        "transport": "serial",
        "read_timeout": 1.0,
        "write_timeout": 1.0,
    }
    return dev


# ==============================================================================
# 1. Version & Encoding / Decoding Helpers
# ==============================================================================


def test_version():
    res = version()
    assert res["status"] == "ok"
    assert res["name"] == "carrot-mcp-io"
    assert isinstance(res["version"], str)
    assert "carrot-io" in res["backend"]


def test_encode_hex():
    assert _encode(b"\x48\x65\x6c\x6c\x6f", "hex") == "48656C6C6F"


def test_encode_hex_empty():
    assert _encode(b"", "hex") == ""


def test_encode_ascii_printable():
    assert _encode(b"Hello", "ascii") == "Hello"


def test_encode_ascii_newline():
    assert _encode(b"Hello\nWorld", "ascii") == "Hello\nWorld"


def test_encode_ascii_null():
    assert _encode(b"\x00", "ascii") == "\x00"


def test_encode_ascii_mixed():
    assert _encode(b"\x41\x00\x0a", "ascii") == "A\x00\n"


def test_decode_hex():
    assert _decode("4142", "hex") == b"\x41\x42"
    assert _decode("aabbcc", "hex") == b"\xaa\xbb\xcc"


def test_decode_hex_empty():
    assert _decode("", "hex") == b""


def test_decode_ascii():
    assert _decode("AB", "ascii") == b"AB"


def test_decode_ascii_empty():
    assert _decode("", "ascii") == b""


def test_decode_ascii_newline():
    assert _decode("Hello\\nWorld", "ascii") == b"Hello\nWorld"


def test_decode_ascii_tab():
    assert _decode("Col1\\tCol2", "ascii") == b"Col1\tCol2"


def test_decode_ascii_hex_escape():
    assert _decode("\\x41\\x42", "ascii") == b"AB"


def test_decode_ascii_mixed():
    assert _decode("A\\nB\\x00C", "ascii") == b"A\nB\x00C"


def test_decode_ascii_escape_backslash_n():
    assert _decode("line1\\nline2", "ascii") == b"line1\nline2"


def test_decode_ascii_escape_backslash_t():
    assert _decode("a\\tb", "ascii") == b"a\tb"


def test_decode_ascii_escape_backslash_r():
    assert _decode("a\\rb", "ascii") == b"a\rb"


def test_decode_ascii_escape_backslash_0():
    assert _decode("a\\0b", "ascii") == b"a\x00b"


def test_decode_ascii_escape_hex_bytes():
    assert _decode("\\x48\\x65\\x6c\\x6c\\x6f", "ascii") == b"Hello"


def test_decode_ascii_mixed_escapes():
    assert _decode("\\x41\\n\\x42\\t\\r", "ascii") == b"A\nB\t\r"


def test_decode_ascii_invalid_escape_z():
    assert _decode("\\z", "ascii") == b"\\z"


def test_decode_ascii_invalid_escape_question():
    assert _decode("\\?", "ascii") == b"\\?"


def test_decode_ascii_latin1_chars():
    result = _decode("\\xe9\\xe8\\xea", "ascii")
    assert result == b"\xe9\xe8\xea"


def test_format_result_hex():
    assert _format_result(b"\x01\x02", "hex") == {"length": 2, "data": "0102"}


def test_format_result_ascii():
    assert _format_result(b"OK", "ascii") == {"length": 2, "data": "OK"}


def test_format_result_empty():
    assert _format_result(b"", "hex") == {"length": 0, "data": ""}
    assert _format_result(b"", "ascii") == {"length": 0, "data": ""}


# ==============================================================================
# 2. Internal Device Registry & Lifecycle Helpers
# ==============================================================================


def test_get_device_not_exists():
    assert _get_device("COM99") is None


def test_get_device_open():
    dev = _register_mock("COM3", is_open=True)
    assert _get_device("COM3") is dev


def test_get_device_closed():
    _register_mock("COM3", is_open=False)
    assert _get_device("COM3") is None
    assert "COM3" not in _devices


@pytest.mark.asyncio
async def test_cleanup_device():
    dev = _register_mock("COM3", is_open=True)
    await _cleanup_device("COM3")
    assert "COM3" not in _devices
    assert not dev.is_open


@pytest.mark.asyncio
async def test_cleanup_device_not_exists():
    await _cleanup_device("COM99")  # should not raise


@pytest.mark.asyncio
async def test_cleanup_device_exception():
    dev = _register_mock("COM3", is_open=True)
    with patch.object(dev, "close", side_effect=Exception("close failed")):
        await _cleanup_device("COM3")
        assert "COM3" not in _devices


# ==============================================================================
# 3. list_transports
# ==============================================================================


def test_list_transports():
    with patch("cio.scan", return_value=[{"port": "COM1", "description": "USB Serial", "hwid": "USB\\123"}]):
        res = list_transports()
        assert res["status"] == "ok"
        assert "serial" in res["transports"]
        assert len(res["serial_ports"]) == 1
        assert res["serial_ports"][0]["port"] == "COM1"


def test_list_transports_empty():
    with patch("cio.scan", return_value=[]):
        res = list_transports()
        assert res["status"] == "ok"
        assert res["serial_ports"] == []


# ==============================================================================
# 4. open & close
# ==============================================================================


@pytest.mark.asyncio
async def test_open_serial_success():
    mock_dev = MockTransport()
    with patch("cio.connect", return_value=mock_dev):
        res = await open(port="COM3", transport="serial", baudrate=115200)
        assert res["status"] == "ok"
        assert res["port"] == "COM3"
        assert res["transport"] == "serial"
        assert res["baudrate"] == 115200
        assert mock_dev.is_open


@pytest.mark.asyncio
async def test_open_custom_params():
    mock_dev = MockTransport()
    with patch("cio.connect", return_value=mock_dev) as mock_conn:
        res = await open(
            port="COM3",
            transport="serial",
            baudrate=9600,
            bytesize=7,
            parity="E",
            stopbits=2,
            read_timeout=2.5,
            write_timeout=3.5,
        )
        assert res["status"] == "ok"
        assert res["baudrate"] == 9600
        assert _configs["COM3"]["read_timeout"] == 2.5
        assert _configs["COM3"]["write_timeout"] == 3.5
        args, kwargs = mock_conn.call_args
        target_url = args[0]
        assert "baud=9600" in target_url
        assert "bytesize=7" in target_url
        assert "parity=E" in target_url
        assert "stopbits=2" in target_url


@pytest.mark.asyncio
async def test_open_tcp_success():
    mock_dev = MockTransport()
    with patch("cio.connect", return_value=mock_dev):
        res = await open(port="net1", transport="tcp", host="127.0.0.1", net_port=5000)
        assert res["status"] == "ok"
        assert res["port"] == "net1"
        assert res["transport"] == "tcp"
        assert res["host"] == "127.0.0.1"
        assert res["net_port"] == 5000


@pytest.mark.asyncio
async def test_open_udp_success():
    mock_dev = MockTransport()
    with patch("cio.connect", return_value=mock_dev):
        res = await open(port="udp1", transport="udp", host="127.0.0.1", net_port=8888)
        assert res["status"] == "ok"
        assert res["port"] == "udp1"
        assert res["transport"] == "udp"


@pytest.mark.asyncio
async def test_open_already_open():
    _register_mock("COM3")
    res = await open(port="COM3")
    assert res["status"] == "ok"
    assert "already open" in res["message"]


@pytest.mark.asyncio
async def test_open_invalid_transport():
    res = await open(port="COM3", transport="invalid")
    assert res["status"] == "error"
    assert "Unknown transport" in res["message"]


@pytest.mark.asyncio
async def test_open_tcp_missing_params():
    res1 = await open(port="t1", transport="tcp", host="", net_port=5000)
    assert res1["status"] == "error"
    assert "host is required" in res1["message"]

    res2 = await open(port="t1", transport="tcp", host="127.0.0.1", net_port=0)
    assert res2["status"] == "error"
    assert "net_port is required" in res2["message"]


@pytest.mark.asyncio
async def test_open_udp_missing_params():
    res1 = await open(port="u1", transport="udp", host="", net_port=8888)
    assert res1["status"] == "error"
    assert "host is required" in res1["message"]

    res2 = await open(port="u1", transport="udp", host="127.0.0.1", net_port=0)
    assert res2["status"] == "error"
    assert "net_port is required" in res2["message"]


@pytest.mark.asyncio
async def test_open_permission_error_diagnostics():
    with patch("cio.connect", side_effect=PermissionError("Access is denied")):
        res = await open(port="COM3")
        assert res["status"] == "error"
        assert "locked by another process" in res["message"]


@pytest.mark.asyncio
async def test_open_not_found_diagnostics():
    with patch("cio.connect", side_effect=FileNotFoundError("NoSuchPort")), patch(
        "cio.scan", return_value=[{"port": "COM1"}]
    ):
        res = await open(port="COM9")
        assert res["status"] == "error"
        assert "not found" in res["message"]
        assert "COM1" in res["message"]


@pytest.mark.asyncio
async def test_close_success():
    dev = _register_mock("COM3")
    res = await close(port="COM3")
    assert res["status"] == "ok"
    assert res["port"] == "COM3"
    assert not dev.is_open
    assert _get_device("COM3") is None


@pytest.mark.asyncio
async def test_close_not_open():
    res = await close(port="COM_NONEXISTENT")
    assert res["status"] == "error"
    assert "not open" in res["message"]


@pytest.mark.asyncio
async def test_close_exception_in_close():
    dev = _register_mock("COM3")
    with patch.object(dev, "close", side_effect=Exception("hardware error")):
        res = await close(port="COM3")
        assert res["status"] == "ok"
        assert "COM3" not in _devices


# ==============================================================================
# 5. write
# ==============================================================================


@pytest.mark.asyncio
async def test_write_hex():
    dev = _register_mock("COM3")
    res = await write(port="COM3", hex="55AA")
    assert res["status"] == "ok"
    assert res["bytes_written"] == 2
    assert dev.tx_history[-1] == b"\x55\xAA"


@pytest.mark.asyncio
async def test_write_ascii():
    dev = _register_mock("COM3")
    res = await write(port="COM3", ascii="Hello")
    assert res["status"] == "ok"
    assert res["bytes_written"] == 5
    assert dev.tx_history[-1] == b"Hello"


@pytest.mark.asyncio
async def test_write_ascii_with_escape():
    dev = _register_mock("COM3")
    res = await write(port="COM3", ascii="Hello\\n")
    assert res["status"] == "ok"
    assert res["bytes_written"] == 6
    assert dev.tx_history[-1] == b"Hello\n"


@pytest.mark.asyncio
async def test_write_ascii_hex_escape():
    dev = _register_mock("COM3")
    res = await write(port="COM3", ascii="\\x41")
    assert res["status"] == "ok"
    assert res["bytes_written"] == 1
    assert dev.tx_history[-1] == b"A"


@pytest.mark.asyncio
async def test_write_both_params():
    _register_mock("COM3")
    res = await write(port="COM3", hex="55", ascii="AA")
    assert res["status"] == "error"
    assert "Provide only one" in res["message"]


@pytest.mark.asyncio
async def test_write_no_params():
    _register_mock("COM3")
    res = await write(port="COM3")
    assert res["status"] == "error"
    assert "Provide hex or ascii" in res["message"]


@pytest.mark.asyncio
async def test_write_invalid_hex():
    _register_mock("COM3")
    res = await write(port="COM3", hex="ZZZZ")
    assert res["status"] == "error"
    assert "Invalid hex string" in res["message"]


@pytest.mark.asyncio
async def test_write_not_open():
    res = await write(port="NONEXISTENT", hex="55")
    assert res["status"] == "error"
    assert "not open" in res["message"]


@pytest.mark.asyncio
async def test_write_timeout():
    dev = _register_mock("COM3")
    with patch.object(dev, "write", side_effect=asyncio.TimeoutError):
        res = await write(port="COM3", hex="55")
        assert res["status"] == "error"
        assert "Write timed out" in res["message"]


@pytest.mark.asyncio
async def test_write_exception():
    dev = _register_mock("COM3")
    with patch.object(dev, "write", side_effect=Exception("write failed")):
        res = await write(port="COM3", hex="55")
        assert res["status"] == "error"
        assert "COM3" not in _devices


# ==============================================================================
# 6. read & recv
# ==============================================================================


@pytest.mark.asyncio
async def test_read_default():
    dev = _register_mock("COM3")
    dev.push_rx(b"\x01\x02\x03\x04")

    res = await read(port="COM3", size=2, fmt="hex")
    assert res["status"] == "ok"
    assert res["length"] == 2
    assert res["data"] == "0102"


@pytest.mark.asyncio
async def test_read_empty():
    _register_mock("COM3")
    res = await read(port="COM3", size=10, timeout=0.01)
    assert res["status"] == "ok"
    assert res["length"] == 0
    assert res["data"] == ""


@pytest.mark.asyncio
async def test_read_fmt_hex():
    dev = _register_mock("COM3")
    dev.push_rx(b"\xAA\xBB")
    res = await read(port="COM3", size=2, fmt="hex")
    assert res["status"] == "ok"
    assert res["data"] == "AABB"


@pytest.mark.asyncio
async def test_read_fmt_ascii():
    dev = _register_mock("COM3")
    dev.push_rx(b"Hello\n")
    res = await read(port="COM3", size=10, fmt="ascii")
    assert res["status"] == "ok"
    assert res["length"] == 6
    assert res["data"] == "Hello\n"


@pytest.mark.asyncio
async def test_read_with_timeout_override():
    dev = _register_mock("COM3")
    dev.push_rx(b"1234")
    res = await read(port="COM3", size=4, timeout=0.5)
    assert res["status"] == "ok"
    assert res["length"] == 4


@pytest.mark.asyncio
async def test_read_until_delimiter():
    dev = _register_mock("COM3")
    dev.push_rx(b"LINE1\nLINE2\n")

    res = await read(port="COM3", until="\\n", fmt="ascii")
    assert res["status"] == "ok"
    assert res["data"] == "LINE1\n"

    res2 = await read(port="COM3", until="\\n", fmt="ascii")
    assert res2["status"] == "ok"
    assert res2["data"] == "LINE2\n"


@pytest.mark.asyncio
async def test_read_exact():
    dev = _register_mock("COM3")
    dev.push_rx(b"\xAA\xBB\xCC\xDD")

    res = await read(port="COM3", size=4, exact=True, fmt="hex")
    assert res["status"] == "ok"
    assert res["length"] == 4
    assert res["data"] == "AABBCCDD"


@pytest.mark.asyncio
async def test_read_not_open():
    res = await read(port="COM_DEAD")
    assert res["status"] == "error"
    assert "not open" in res["message"]


@pytest.mark.asyncio
async def test_read_not_open_after_close():
    _register_mock("COM3")
    await close(port="COM3")
    res = await read(port="COM3")
    assert res["status"] == "error"
    assert "not open" in res["message"]


@pytest.mark.asyncio
async def test_recv_data():
    dev = _register_mock("COM3")
    dev.push_rx(b"\x10\x20\x30")

    # Initial read pulls from mock into fifo
    await read(port="COM3", size=1)
    res = await recv(port="COM3", fmt="hex")
    assert res["status"] == "ok"
    assert res["data"] == "2030"
    assert res["length"] == 2


@pytest.mark.asyncio
async def test_recv_empty():
    _register_mock("COM3")
    res = await recv(port="COM3", fmt="hex")
    assert res["status"] == "ok"
    assert res["length"] == 0
    assert res["data"] == ""


@pytest.mark.asyncio
async def test_recv_with_size():
    dev = _register_mock("COM3")
    dev.push_rx(b"\x01\x02\x03\x04")
    await read(port="COM3", size=1)

    res = await recv(port="COM3", size=2, fmt="hex")
    assert res["status"] == "ok"
    assert res["length"] == 2
    assert res["data"] == "0203"


@pytest.mark.asyncio
async def test_recv_fmt_ascii():
    dev = _register_mock("COM3")
    dev.push_rx(b"XABC")
    await read(port="COM3", size=1)

    res = await recv(port="COM3", fmt="ascii")
    assert res["status"] == "ok"
    assert res["data"] == "ABC"


@pytest.mark.asyncio
async def test_recv_not_open():
    res = await recv(port="NONEXISTENT")
    assert res["status"] == "error"
    assert "not open" in res["message"]


@pytest.mark.asyncio
async def test_recv_not_open_after_close():
    _register_mock("COM3")
    await close(port="COM3")
    res = await recv(port="COM3")
    assert res["status"] == "error"


# ==============================================================================
# 7. query (Atomic Request-Response)
# ==============================================================================


@pytest.mark.asyncio
async def test_query_ascii_until():
    dev = _register_mock("COM3")
    dev.add_auto_reply(b"*IDN?\n", b"TEKTRONIX,4000\n")

    res = await query(port="COM3", ascii="*IDN?\\n", until="\\n", fmt="ascii")
    assert res["status"] == "ok"
    assert res["data"] == "TEKTRONIX,4000\n"


@pytest.mark.asyncio
async def test_query_hex_delay():
    dev = _register_mock("COM3")
    dev.add_auto_reply(b"\x01\x03", b"\x01\x03\x02\x00\x0A")

    res = await query(port="COM3", hex="0103", delay=0.005, fmt="hex")
    assert res["status"] == "ok"
    assert res["data"] == "010302000A"


@pytest.mark.asyncio
async def test_query_not_open():
    res = await query(port="NONEXISTENT", ascii="*IDN?\n")
    assert res["status"] == "error"
    assert "not open" in res["message"]


# ==============================================================================
# 8. history
# ==============================================================================


@pytest.mark.asyncio
async def test_history():
    dev = _register_mock("COM3")
    await write(port="COM3", hex="A1B2")
    dev.push_rx(b"\xC3\xD4")
    await read(port="COM3", size=2)

    res = await history(port="COM3", limit=10)
    assert res["status"] == "ok"
    assert len(res["entries"]) >= 2
    assert res["entries"][0]["op"] == "write"
    assert res["entries"][0]["data"] == "A1B2"
    assert res["entries"][1]["op"] == "read"
    assert res["entries"][1]["data"] == "C3D4"


@pytest.mark.asyncio
async def test_history_not_open():
    res = await history(port="NO_PORT")
    assert res["status"] == "error"
    assert "not open" in res["message"]


@pytest.mark.asyncio
async def test_history_limit():
    dev = _register_mock("COM3")
    for i in range(5):
        await write(port="COM3", hex=f"{i:02X}")
    res = await history(port="COM3", limit=3)
    assert res["status"] == "ok"
    assert len(res["entries"]) == 3


# ==============================================================================
# 9. script
# ==============================================================================


@pytest.mark.asyncio
async def test_script_write_only():
    dev = _register_mock("COM3")
    steps = [{"op": "write", "data": "AABB"}]
    res = await script(port="COM3", steps=steps, fmt="hex")
    assert len(res) == 1
    assert res[0]["status"] == "ok"
    assert res[0]["bytes_written"] == 2
    assert dev.tx_history[-1] == b"\xAA\xBB"


@pytest.mark.asyncio
async def test_script_wait():
    _register_mock("COM3")
    steps = [{"op": "wait", "ms": 5}]
    res = await script(port="COM3", steps=steps)
    assert len(res) == 1
    assert res[0]["status"] == "ok"
    assert res[0]["ms"] == 5


@pytest.mark.asyncio
async def test_script_flush():
    dev = _register_mock("COM3")
    dev.push_rx(b"12345")
    steps = [{"op": "flush"}]
    res = await script(port="COM3", steps=steps)
    assert len(res) == 1
    assert res[0]["status"] == "ok"


@pytest.mark.asyncio
async def test_script_read():
    dev = _register_mock("COM3")
    dev.push_rx(b"\xAA\xBB")
    steps = [{"op": "read", "size": 2, "timeout": 0.5}]
    res = await script(port="COM3", steps=steps, fmt="hex")
    assert len(res) == 1
    assert res[0]["status"] == "ok"
    assert res[0]["data"] == "AABB"
    assert res[0]["length"] == 2


@pytest.mark.asyncio
async def test_script_read_with_match():
    dev = _register_mock("COM3")
    dev.push_rx(b"\xAA\xBB")
    steps = [{"op": "read", "size": 2, "expect": "AABB"}]
    res = await script(port="COM3", steps=steps, fmt="hex")
    assert res[0]["matched"] is True


@pytest.mark.asyncio
async def test_script_read_no_match():
    dev = _register_mock("COM3")
    dev.push_rx(b"\xAA\xBB")
    steps = [{"op": "read", "size": 2, "expect": "CCDD", "on_mismatch": "stop"}]
    res = await script(port="COM3", steps=steps, fmt="hex")
    assert res[0]["matched"] is False
    assert res[0]["status"] == "error"
    assert res[0]["expected"] == "CCDD"


@pytest.mark.asyncio
async def test_script_read_mismatch_stops():
    dev = _register_mock("COM3")
    dev.push_rx(b"\xAA\xBB")
    steps = [
        {"op": "read", "size": 2, "expect": "CCDD", "on_mismatch": "stop"},
        {"op": "write", "data": "11"},
    ]
    res = await script(port="COM3", steps=steps, fmt="hex")
    assert len(res) == 1
    assert res[0]["status"] == "error"
    assert res[0]["matched"] is False


@pytest.mark.asyncio
async def test_script_read_mismatch_continues():
    dev = _register_mock("COM3")
    dev.push_rx(b"\xAA\xBB")
    steps = [
        {"op": "read", "size": 2, "expect": "CCDD", "on_mismatch": "continue"},
        {"op": "write", "data": "11"},
    ]
    res = await script(port="COM3", steps=steps, fmt="hex")
    assert len(res) == 2
    assert res[0]["matched"] is False
    assert res[0]["status"] == "ok"
    assert res[1]["status"] == "ok"


@pytest.mark.asyncio
async def test_script_multi_steps():
    dev = _register_mock("COM3")
    dev.push_rx(b"\xBB")
    steps = [
        {"op": "write", "data": "AA"},
        {"op": "wait", "ms": 5},
        {"op": "read", "size": 1, "timeout": 1.0},
    ]
    res = await script(port="COM3", steps=steps, fmt="hex")
    assert len(res) == 3
    assert res[0]["op"] == "write"
    assert res[1]["op"] == "wait"
    assert res[2]["op"] == "read"
    assert res[2]["data"] == "BB"


@pytest.mark.asyncio
async def test_script_exception_stops():
    dev = _register_mock("COM3")
    with patch.object(dev, "write", side_effect=Exception("write failed")):
        steps = [
            {"op": "write", "data": "AA"},
            {"op": "wait", "ms": 10},
        ]
        res = await script(port="COM3", steps=steps, fmt="hex")
        assert len(res) == 1
        assert res[0]["status"] == "error"
        assert "COM3" not in _devices


@pytest.mark.asyncio
async def test_script_ascii_fmt():
    dev = _register_mock("COM3")
    steps = [{"op": "write", "data": "Hello"}]
    res = await script(port="COM3", steps=steps, fmt="ascii")
    assert res[0]["status"] == "ok"
    assert dev.tx_history[-1] == b"Hello"


@pytest.mark.asyncio
async def test_script_empty_steps():
    _register_mock("COM3")
    res = await script(port="COM3", steps=[])
    assert res == []


@pytest.mark.asyncio
async def test_script_unknown_op():
    _register_mock("COM3")
    steps = [{"op": "unknown_op"}]
    res = await script(port="COM3", steps=steps)
    assert res[0]["status"] == "error"
    assert "Unknown op" in res[0]["message"]


@pytest.mark.asyncio
async def test_script_not_open():
    res = await script(port="NOT_OPEN", steps=[{"op": "flush"}])
    assert len(res) == 1
    assert res[0]["status"] == "error"


# ==============================================================================
# 10. Shutdown Safety
# ==============================================================================


def test_shutdown_all():
    dev1 = _register_mock("COM3")
    dev2 = _register_mock("COM4")
    _shutdown_all()
    assert len(_devices) == 0
    assert not dev1.is_open
    assert not dev2.is_open


def test_shutdown_all_with_handles():
    dev = _register_mock("COM3")
    dev._serial = MagicMock()
    dev._writer = MagicMock()
    dev._sock = MagicMock()
    _shutdown_all()
    assert dev._serial.close.called
    assert dev._writer.close.called
    assert dev._sock.close.called
    assert len(_devices) == 0


def test_shutdown_all_empty():
    _shutdown_all()  # should not raise


# ==============================================================================
# 11. Additional Edge Cases & main() Coverage
# ==============================================================================


@pytest.mark.asyncio
async def test_open_url_direct():
    mock_dev = MockTransport()
    with patch("cio.connect", return_value=mock_dev) as mock_conn:
        res = await open(port="COM3", url="serial://COM3?baud=9600")
        assert res["status"] == "ok"
        mock_conn.assert_called_once()
        assert mock_conn.call_args[0][0] == "serial://COM3?baud=9600"


@pytest.mark.asyncio
async def test_read_until_timeout():
    dev = _register_mock("COM3")
    from cio.core.exceptions import ReadTimeoutError
    with patch.object(dev, "read_until", side_effect=ReadTimeoutError("timeout")):
        res = await read(port="COM3", until="\\n")
        assert res["status"] == "error"
        assert "Read timed out" in res["message"]


@pytest.mark.asyncio
async def test_read_exception():
    dev = _register_mock("COM3")
    with patch.object(dev, "read", side_effect=Exception("read fatal")):
        res = await read(port="COM3")
        assert res["status"] == "error"
        assert "COM3" not in _devices


@pytest.mark.asyncio
async def test_recv_with_serial_in_waiting():
    dev = _register_mock("COM3")
    fake_ser = MagicMock()
    fake_ser.in_waiting = 2
    dev._serial = fake_ser
    dev.push_rx(b"12")
    res = await recv(port="COM3")
    assert res["status"] == "ok"


@pytest.mark.asyncio
async def test_recv_exception():
    dev = _register_mock("COM3")
    with patch.object(dev.fifo, "read", side_effect=Exception("fifo fatal")):
        res = await recv(port="COM3")
        assert res["status"] == "error"
        assert "COM3" not in _devices


@pytest.mark.asyncio
async def test_script_query_step():
    dev = _register_mock("COM3")
    dev.add_auto_reply(b"*IDN?\n", b"TEK\n")
    steps = [
        {"op": "query", "ascii": "*IDN?\\n", "until": "\\n", "expect": "TEK\n"}
    ]
    res = await script(port="COM3", steps=steps, fmt="ascii")
    assert len(res) == 1
    assert res[0]["status"] == "ok"
    assert res[0]["matched"] is True


@pytest.mark.asyncio
async def test_script_query_step_mismatch():
    dev = _register_mock("COM3")
    dev.add_auto_reply(b"*IDN?\n", b"TEK\n")
    steps = [
        {"op": "query", "ascii": "*IDN?\\n", "until": "\\n", "expect": "WRONG", "on_mismatch": "stop"}
    ]
    res = await script(port="COM3", steps=steps, fmt="ascii")
    assert len(res) == 1
    assert res[0]["status"] == "error"
    assert res[0]["matched"] is False


@pytest.mark.asyncio
async def test_script_query_step_failure():
    _register_mock("COM3")
    with patch("carrot_mcp_io.server.write", return_value={"status": "error", "message": "fail"}):
        steps = [{"op": "query", "ascii": "test"}]
        res = await script(port="COM3", steps=steps)
        assert res[0]["status"] == "error"


@pytest.mark.asyncio
async def test_script_write_step_failure():
    _register_mock("COM3")
    with patch("carrot_mcp_io.server.write", return_value={"status": "error", "message": "write err"}):
        steps = [{"op": "write", "data": "11"}]
        res = await script(port="COM3", steps=steps)
        assert res[0]["status"] == "error"


@pytest.mark.asyncio
async def test_script_read_step_failure():
    _register_mock("COM3")
    with patch("carrot_mcp_io.server.read", return_value={"status": "error", "message": "read err"}):
        steps = [{"op": "read", "size": 1}]
        res = await script(port="COM3", steps=steps)
        assert res[0]["status"] == "error"


class MockPacketTransport:
    """In-memory mock packet transport simulating UdpTransport / AsyncPacketTransport."""

    def __init__(self, address: str = "udp_test") -> None:
        self.address = address
        self._is_open = True
        self._async_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.packet_queue = MagicMock()
        self.packet_queue.__len__.return_value = 0
        self.packet_queue.get.return_value = None

    @property
    def is_open(self) -> bool:
        return self._is_open

    async def open(self) -> None:
        self._is_open = True

    async def close(self) -> None:
        self._is_open = False

    async def write(self, data: bytes, timeout: float | None = None) -> int:
        return len(data)

    async def read(self, nbytes: int = -1, timeout: float | None = None) -> bytes:
        from cio.core.exceptions import ReadTimeoutError
        try:
            return self._async_queue.get_nowait()
        except asyncio.QueueEmpty:
            raise ReadTimeoutError("Read operation timed out")


def _register_mock_packet(port: str = "udp_test") -> MockPacketTransport:
    dev = MockPacketTransport(address=port)
    _devices[port] = dev  # type: ignore[assignment]
    _configs[port] = {
        "transport": "udp",
        "read_timeout": 1.0,
        "write_timeout": 1.0,
    }
    return dev


@pytest.mark.asyncio
async def test_recv_udp_empty():
    _register_mock_packet("udp_test")
    res = await recv(port="udp_test")
    assert res["status"] == "ok"
    assert res["length"] == 0
    assert res["data"] == ""
    assert "udp_test" in _devices


@pytest.mark.asyncio
async def test_recv_udp_with_data():
    dev = _register_mock_packet("udp_test")
    dev._async_queue.put_nowait(b"\x55\xaa")
    res = await recv(port="udp_test", fmt="hex")
    assert res["status"] == "ok"
    assert res["length"] == 2
    assert res["data"] == "55AA"
    assert "udp_test" in _devices


@pytest.mark.asyncio
async def test_recv_udp_with_size():
    dev = _register_mock_packet("udp_test")
    dev._async_queue.put_nowait(b"\x01\x02\x03\x04")
    res = await recv(port="udp_test", size=2, fmt="hex")
    assert res["status"] == "ok"
    assert res["length"] == 2
    assert res["data"] == "0102"


@pytest.mark.asyncio
async def test_recv_udp_packet_queue():
    dev = _register_mock_packet("udp_test")
    dev.packet_queue.__len__.return_value = 1
    dev.packet_queue.get.return_value = b"\xde\xad"
    res = await recv(port="udp_test", fmt="hex")
    assert res["status"] == "ok"
    assert res["length"] == 2
    assert res["data"] == "DEAD"


@pytest.mark.asyncio
async def test_read_udp_until_unsupported():
    _register_mock_packet("udp_test")
    res = await read(port="udp_test", until="\\n")
    assert res["status"] == "error"
    assert "does not support delimiter reading" in res["message"]
    assert "udp_test" in _devices


@pytest.mark.asyncio
async def test_read_udp_exact_unsupported():
    _register_mock_packet("udp_test")
    res = await read(port="udp_test", exact=True)
    assert res["status"] == "error"
    assert "does not support exact length reading" in res["message"]
    assert "udp_test" in _devices


@pytest.mark.asyncio
async def test_script_recv_step():
    dev = _register_mock_packet("udp_test")
    dev._async_queue.put_nowait(b"\xaa")
    steps = [{"op": "recv", "expect": "AA"}]
    res = await script(port="udp_test", steps=steps, fmt="hex")
    assert len(res) == 1
    assert res[0]["status"] == "ok"
    assert res[0]["matched"] is True


@pytest.mark.asyncio
async def test_script_recv_step_mismatch():
    dev = _register_mock_packet("udp_test")
    dev._async_queue.put_nowait(b"\xbb")
    steps = [{"op": "recv", "expect": "AA", "on_mismatch": "stop"}]
    res = await script(port="udp_test", steps=steps, fmt="hex")
    assert len(res) == 1
    assert res[0]["status"] == "error"
    assert res[0]["matched"] is False


def test_main():
    from carrot_mcp_io.server import main
    with patch("fastmcp.FastMCP.run") as mock_run, patch("builtins.print"):
        main()
        assert mock_run.called

