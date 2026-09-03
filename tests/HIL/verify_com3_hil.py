"""Hardware-in-the-loop verification script on real COM3 at 2Mbaud."""
from __future__ import annotations

import asyncio
from carrot_mcp_io.server import close, history, open, query, script


async def run_hil():
    port = "COM3"
    baudrate = 2000000

    print(f"[*] Opening {port} @ {baudrate} baud...")
    res = await open(port=port, baudrate=baudrate)
    print(f"    Open status: {res}")
    if res.get("status") != "ok":
        print(f"[!] Failed to open {port}: {res.get('message')}")
        return

    try:
        # 1. IIC.SCAN()
        print("\n[*] 1. IIC.SCAN():")
        scan_res = await query(port=port, ascii="IIC.SCAN()\n", until="\n", fmt="ascii")
        print(f"    {scan_res.get('data', '').strip()}")

        # 2. STS40 temperature sensor query
        print("\n[*] 2. STS40 (0x46) Readout:")
        await query(port=port, ascii="IIC.W(0x46, 0xFD, 1)\n", until="\n", fmt="ascii")
        await asyncio.sleep(0.02)
        r_sts40 = await query(port=port, ascii="IIC.R(0x46, 3)\n", until="\n", fmt="ascii")
        data_str = r_sts40.get("data", "").strip()
        print(f"    Raw: {data_str}")
        if "0x" in data_str:
            raw_hex = data_str.split("0x")[-1][:4]
            raw_val = int(raw_hex, 16)
            temp40 = -45.0 + 175.0 * raw_val / 65535.0
            print(f"    STS40 Temp: {temp40:.2f}°C")

        # 3. STS30 temperature sensor query
        print("\n[*] 3. STS30 (0x4A) Readout:")
        await query(port=port, ascii="IIC.W(0x4A, 0x2400, 2)\n", until="\n", fmt="ascii")
        await asyncio.sleep(0.02)
        r_sts30 = await query(port=port, ascii="IIC.R(0x4A, 6)\n", until="\n", fmt="ascii")
        data30_str = r_sts30.get("data", "").strip()
        print(f"    Raw: {data30_str}")
        if "0x" in data30_str:
            raw_hex = data30_str.split("0x")[-1][:4]
            raw_val = int(raw_hex, 16)
            temp30 = -45.0 + 175.0 * raw_val / 65535.0
            print(f"    STS30 Temp: {temp30:.2f}°C")

        # 4. Atomic script tool execution
        print("\n[*] 4. Atomic script tool verification:")
        steps = [
            {"op": "query", "ascii": "IIC.SCAN()\n", "until": "\n", "fmt": "ascii"},
            {"op": "query", "ascii": "IIC.W(0x46, 0xFD, 1)\n", "until": "\n", "fmt": "ascii"},
            {"op": "wait", "ms": 20},
            {"op": "query", "ascii": "IIC.R(0x46, 3)\n", "until": "\n", "fmt": "ascii"},
        ]
        script_res = await script(port=port, steps=steps, fmt="ascii")
        for step in script_res:
            print(f"    Step {step.get('step')}: [{step.get('op')}] {step.get('status')} -> {step.get('data', '').strip()}")

        # 5. History trace inspection
        print("\n[*] 5. Recent History Trace:")
        hist = await history(port=port, limit=4)
        for e in hist.get("entries", []):
            print(f"    [{e.get('ts')}] [{e.get('direction')}] {e.get('length')}B: {e.get('data')}")

    finally:
        c_res = await close(port=port)
        print(f"\n[*] Closed {port}: {c_res}")


if __name__ == "__main__":
    asyncio.run(run_hil())
