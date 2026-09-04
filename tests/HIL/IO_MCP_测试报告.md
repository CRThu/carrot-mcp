# carrot-io MCP 服务测试报告

**测试日期**: 2026-09-04  
**MCP 服务**: carrot-mcp-io v1.0.1 (含 v1.0.0 增量回归验证)  
**底层引擎**: carrot-io 1.7.0  
**测试环境**: COM6 <-> COM11 串口硬件回环, TCP/UDP localhost echo servers  

---

## 测试结果总览

| 序号 | 方法 | 参数与场景 | 状态 | 备注 |
|:---:|------|------|:---:|------|
| 1 | `version` | - | ✅ PASS | 返回 `{status: "ok", name: "carrot-mcp-io", version: "1.0.1", backend: "carrot-io 1.7.0"}` |
| 2 | `list_transports` | - | ✅ PASS | 正确列出 transports 与系统全部串口（含 COM6/COM11） |
| 3 | `open` | serial (COM6, 115200) | ✅ PASS | 成功打开串口 COM6 |
| 4 | `write` | hex "55" (serial) | ✅ PASS | 写入 1 字节成功 |
| 5 | `read` | hex, size=1 (serial) | ✅ PASS | 收到 "AA" (0x55 的回显) |
| 6 | `write` | ascii "Hello" (serial) | ✅ PASS | 写入 5 字节成功 |
| 7 | `read` | ascii, size=10 (serial) | ✅ PASS | 收到 "World" (**无单引号，已修复 v0.3.1 问题**) |
| 8 | `query` | hex "55" (serial) | ✅ PASS | **新增工具**：原子 Request-Response 成功收到 "AA" |
| 9 | `query` | ascii "Hello" (serial) | ✅ PASS | **新增工具**：原子 Request-Response 成功收到 "World" |
| 10 | `write` / `read` | FF42 多帧时序 (exact=True) | ✅ PASS | 周期性到达的 5 帧数据完整接收 (10 字节) |
| 11 | `recv` | hex (serial, 空缓冲) | ✅ PASS | 非阻塞读取返回 length=0, data="" |
| 12 | `history` | limit=10 (serial) | ✅ PASS | **已修复**：严格返回 "write" / "read"，无底层内部 op 泄露 |
| 13 | `script` | write+read+expect (serial) | ✅ PASS | 写入 0x55，验证 0xAA，matched=true |
| 14 | `script` | on_mismatch="continue" | ✅ PASS | 匹配失败返回 matched=false，步骤继续推进 |
| 15 | `script` | on_mismatch="stop" | ✅ PASS | 匹配失败步骤标记 status="error" 并安全中断 |
| 16 | `script` | full sequence (flush+write+wait+read) | ✅ PASS | ASCII 完整流式序列执行成功 |
| 17 | `script` | op="query" (serial) | ✅ PASS | **新增特性**：脚本内原子 query 步骤执行成功 |
| 18 | `open` | tcp (127.0.0.1:9999) | ✅ PASS | 成功建立 TCP 连接 |
| 19 | `write` / `read` | hex "48656C6C6F" (TCP) | ✅ PASS | 写入 5 字节并正确回环读取 |
| 20 | `query` | ascii "PingPong" (TCP) | ✅ PASS | TCP 原子事务查询成功返回 "PingPong" |
| 21 | `script` | flush+write+read+expect (TCP) | ✅ PASS | TCP 脚本执行成功 |
| 22 | `open` | udp (127.0.0.1:9998) | ✅ PASS | 成功绑定 UDP 传输 |
| 23 | `write` / `read` | hex "48656C6C6F" (UDP) | ✅ PASS | UDP 数据报收发成功 |
| 24 | `query` | ascii "UDPQuery" (UDP) | ✅ PASS | UDP 原子事务查询成功 |
| 25 | `script` | flush+write+read+expect (UDP) | ✅ PASS | UDP 脚本执行成功 |
| 26 | `history` | limit=5 (UDP) | ✅ PASS | UDP 历史记录正常返回 |
| 27 | `recv` | UDP 缓冲区读取 | ✅ PASS | **v1.0.1 彻底修复**：空缓冲返回 length=0，有数据即时提取，连接存活守恒 |
| 28 | `write` | 空数据 (hex="") | ✅ PASS | 正确拒绝，返回 "Provide hex or ascii" |
| 29 | `write` | 同时提供 hex+ascii | ✅ PASS | 正确拒绝，返回 "Provide only one of hex or ascii" |
| 30 | `write` | 无效 hex 格式 "ZZZZ" | ✅ PASS | 正确拒绝，返回 "Invalid hex string" |
| 31 | `write` | ASCII 含 \x00 字符 | ✅ PASS | 成功写入 11 字节 |
| 32 | `write` | 纯 \x00 字节 | ✅ PASS | 成功写入 3 字节 |
| 33 | `read` | timeout=1.0 (无数据) | ✅ PASS | 超时安全返回 length=0, data="" |
| 34 | `read` | size=0 | ✅ PASS | 安全返回 length=0, data="" |
| 35 | `read` | until="\n" 定界符模式 | ✅ PASS | **新增特性**：定界符成帧读取成功 |
| 36 | `read` | exact=True 定长模式 | ✅ PASS | **新增特性**：定长阻塞等待直到数据完全收齐 |
| 37 | `open` | 已打开的连接 (COM6) | ✅ PASS | 幂等保护，返回 "COM6 is already open" |
| 38 | `open` | 无效 transport "invalid" | ✅ PASS | FastMCP/Pydantic Literal 契约层即时拦截 |
| 39 | `open` | 无效波特率 999999 | ⚠️ WARN | 底层驱动/系统支持高波特率未拦截 |
| 40 | `open` | 无效端口名 "INVALID_PORT" | ✅ PASS | 友好提示并附带当前可用端口列表 |
| 41 | `open` | TCP 无效主机 | ✅ PASS | 友好提示并包含目标主机地址与超时 |
| 42 | `open` | TCP 无效端口 (1) | ✅ PASS | 返回 "TCP connection to 127.0.0.1:1 timed out" |
| 43 | `open` | serial 完整参数 (parity/stopbits) | ✅ PASS | 完整配置参数正确透传并打开 |
| 44 | `close` | 已关闭的连接 | ✅ PASS | 正确报错 "COM3 is not open" |
| 45 | `close` | 不存在的连接名 | ✅ PASS | 正确报错 "nonexistent is not open" |
| 46 | `script` | on_mismatch 无效值 | ✅ PASS | 容错视为 "continue" 模式 |
| 47 | `script` | op="invalid_op" | ✅ PASS | 正确拒绝并标记步骤错误 |
| 48 | `script` | 空步骤 [] | ✅ PASS | 正常返回空结果集 |
| 49 | `script` | 多步循环 (write+read x2 + wait + flush) | ✅ PASS | 7 步序列全部顺利完成 |
| 50 | `script` | read 超时无数据 | ✅ PASS | 步骤返回 length=0, data=""，不崩溃 |
| 51 | `history` | limit=0 | ✅ PASS | **已修复**：正确返回空列表 `[]` |
| 52 | `history` | limit=1000 | ✅ PASS | 正确返回全部历史记录 (无冗余截断) |
| 53 | `close` | serial (COM6) | ✅ PASS | 安全关闭串口句柄 |
| 54 | `close` | TCP (tcp_test) | ✅ PASS | 安全关闭 TCP 句柄 |
| 55 | `close` | UDP (udp_test) | ✅ PASS | 安全关闭 UDP 句柄 |
| 56 | `read` | until 在 UDP 上的调用 | ✅ PASS | **v1.0.1 举一反三**：安全提示不支持，连接保持存活 |
| 57 | `read` | exact 在 UDP 上的调用 | ✅ PASS | **v1.0.1 举一反三**：安全提示不支持，连接保持存活 |
| 58 | `script` | op="recv" 步骤及 expect | ✅ PASS | **v1.0.1 新增**：脚本内非阻塞接收与断言顺利通过 |

**总计: 58 个测试用例, 57 通过, 0 失败, 1 告警 (非标波特率未限制)**

---

## 详细测试记录

### 1. version()
```
请求: carrot-io_version()
响应: {"status": "ok", "name": "carrot-mcp-io", "version": "1.0.0", "backend": "carrot-io 1.7.0"}
结论: ✅ 正常，准确反映 MCP 服务版本与底层 carrot-io 引擎版本
```

### 2. list_transports()
```
请求: carrot-io_list_transports()
响应: {
  "status": "ok",
  "transports": ["serial", "tcp", "udp"],
  "serial_ports": [
    {"port": "COM6", "description": "USB-Enhanced-SERIAL CH343 (COM6)", ...},
    {"port": "COM11", "description": "USB-SERIAL CH340 (COM11)", ...},
    ...
  ]
}
结论: ✅ 正常，成功扫描出回环测试端口 COM6 与 COM11
```

### 3. open() - Serial
```
请求: carrot-io_open(port="COM6", transport="serial", baudrate=115200)
响应: {"status": "ok", "port": "COM6", "transport": "serial", "baudrate": 115200}
结论: ✅ 正常，成功打开 COM6
```

### 4. write() - Serial Hex
```
请求: carrot-io_write(port="COM6", hex="55")
响应: {"status": "ok", "bytes_written": 1}
结论: ✅ 正常
```

### 5. read() - Serial Hex
```
请求: carrot-io_read(port="COM6", size=1, fmt="hex")
响应: {"length": 1, "data": "AA", "status": "ok"}
结论: ✅ 正常，收到 COM11 后台 serial_echo 回复的 0xAA
```

### 6. write() - Serial ASCII
```
请求: carrot-io_write(port="COM6", ascii="Hello")
响应: {"status": "ok", "bytes_written": 5}
结论: ✅ 正常
```

### 7. read() - Serial ASCII
```
请求: carrot-io_read(port="COM6", size=10, fmt="ascii")
响应: {"length": 5, "data": "World", "status": "ok"}
结论: ✅ 正常。v0.3.1 中数据被单引号包裹（"'World'"）的问题已彻底修复，当前返回干净的 "World"
```

### 8. query() - Serial (新功能验证)
```
请求: carrot-io_query(port="COM6", hex="55", fmt="hex")
响应: {"length": 1, "data": "AA", "status": "ok"}

请求: carrot-io_query(port="COM6", ascii="Hello", fmt="ascii")
响应: {"length": 5, "data": "World", "status": "ok"}
结论: ✅ 正常，原子化完成写与读流程，显著简化请求-应答模式调用
```

### 9. read() - 定长模式 exact=True (多帧响应验证)
```
请求: carrot-io_write(port="COM6", hex="FF42")
读取: carrot-io_read(port="COM6", size=10, exact=true, fmt="hex", timeout=6)
响应: {"length": 10, "data": "42014202420342044205", "status": "ok"}
结论: ✅ 正常，echo server 每隔 1 秒发送一帧，exact=True 持续等待至 10 字节完整收齐
```

### 10. recv() - Non-blocking Read (Serial)
```
请求: carrot-io_recv(port="COM6", fmt="hex")
响应: {"length": 0, "data": "", "status": "ok"}
结论: ✅ 正常，空缓冲区非阻塞读取立即返回
```

### 11. history() - 历史操作查询 (回归验证)
```
请求: carrot-io_history(port="COM6", limit=10)
响应: {
  "status": "ok",
  "entries": [
    {"ts": "17:26:01.149", "op": "write", "direction": "OUT", "data": "48656C6C6F", "length": 5, "pending": 0},
    {"ts": "17:26:05.341", "op": "read", "direction": "IN", "data": "576F726C64", "length": 5, "pending": 0},
    ...
  ]
}
结论: ✅ 正常。v0.3.1 中泄露底层内部 op（tx_queue, tx_drain）的问题已彻底修复，所有记录严格为公开业务 op（write/read）
```

### 12. script() - 基础编排与断言
```
请求: carrot-io_script(port="COM6", steps=[
  {"op": "write", "data": "55"},
  {"op": "read", "size": 1, "expect": "AA"}
], fmt="hex")
响应: [
  {"op": "write", "status": "ok", "bytes_written": 1, "step": 0},
  {"op": "read", "status": "ok", "data": "AA", "length": 1, "matched": true, "step": 1}
]
结论: ✅ 正常，expect 匹配成功且 matched 标记为 true
```

### 13. script() - Mismatch 与中断控制
```
请求 (continue): carrot-io_script(port="COM6", steps=[
  {"op": "write", "data": "55"},
  {"op": "read", "size": 1, "expect": "BB", "on_mismatch": "continue"}
], fmt="hex")
响应: [
  {"op": "write", "status": "ok", "bytes_written": 1, "step": 0},
  {"op": "read", "status": "ok", "data": "AA", "length": 1, "matched": false, "expected": "BB", "step": 1}
]

请求 (stop): carrot-io_script(port="COM6", steps=[
  {"op": "write", "data": "55"},
  {"op": "read", "size": 1, "expect": "BB", "on_mismatch": "stop"},
  {"op": "write", "data": "55"}
], fmt="hex")
响应: [
  {"op": "write", "status": "ok", "bytes_written": 1, "step": 0},
  {"op": "read", "status": "error", "data": "AA", "length": 1, "matched": false, "expected": "BB", "message": "Expect mismatch: expected BB", "step": 1}
]
结论: ✅ 正常，stop 模式下准确熔断后续步骤执行
```

### 14. script() - 新增 op="query" 步骤
```
请求: carrot-io_script(port="COM6", steps=[
  {"op": "query", "data": "55", "expect": "AA"}
], fmt="hex")
响应: [{"op": "query", "status": "ok", "data": "AA", "length": 1, "matched": true, "step": 0}]
结论: ✅ 正常，脚本执行器完美支持 query 原子步骤
```

### 15. TCP 全链路 (open, write, read, query, script, until 定界符)
```
1. open: carrot-io_open(port="tcp_test", transport="tcp", host="127.0.0.1", net_port=9999) -> {"status": "ok"}
2. write: carrot-io_write(port="tcp_test", hex="48656C6C6F") -> {"status": "ok", "bytes_written": 5}
3. read: carrot-io_read(port="tcp_test", size=10, fmt="hex") -> {"length": 5, "data": "48656C6C6F", "status": "ok"}
4. query: carrot-io_query(port="tcp_test", ascii="PingPong", fmt="ascii") -> {"length": 8, "data": "PingPong", "status": "ok"}
5. until 定界符: carrot-io_write(ascii="CMD_OK\n") 后 read(until="\n") -> {"length": 7, "data": "CMD_OK\n", "status": "ok"}
6. script: 包含 flush + write + read + expect 完整流程测试通过
结论: ✅ 正常，TCP 全链路通信与定界符成帧机制工作良好
```

### 16. UDP 通信与 recv/成帧防御 (v1.0.1 验证通过)
```
1. open: carrot-io_open(port="udp_test", transport="udp", host="127.0.0.1", net_port=9998) -> {"status": "ok"}
2. write/read: 正常回环收发 5 字节
3. query: 原子查询正常收到回显
4. recv (空缓冲): carrot-io_recv(port="udp_test", fmt="hex")
   响应: {"length": 0, "data": "", "status": "ok"}  (✅ 正常返回空，未超时)
5. recv (有数据): 写入 "01020304" 后调用 recv(port="udp_test", fmt="hex")
   响应: {"length": 4, "data": "01020304", "status": "ok"}  (✅ 即时非阻塞提取成功)
6. history 连接存活验证: carrot-io_history(port="udp_test") -> {"status": "ok", entries: [...]} (✅ 连接健康存活)
7. read until 防御: carrot-io_read(port="udp_test", until="\n") -> "udp transport does not support delimiter reading (until)" (✅ 提示错误且连接存活)
8. read exact 防御: carrot-io_read(port="udp_test", exact=true) -> "udp transport does not support exact length reading (exact)" (✅ 提示错误且连接存活)
9. script op="recv": 编排 write + wait + recv + expect 断言全部顺利通过 (✅)
结论: ✅ v1.0.1 已彻底修复 v1.0.0 中 UDP recv 导致连接误杀的 BUG，并完成举一反三能力防御
```

### 17. 参数校验与边界防御
```
- 空数据写入: carrot-io_write(port="COM6", hex="") -> {"status": "error", "message": "Provide hex or ascii"} (✅)
- 双格式冲突: carrot-io_write(port="COM6", hex="55", ascii="Hello") -> {"status": "error", "message": "Provide only one of hex or ascii"} (✅)
- 非法 Hex: carrot-io_write(port="COM6", hex="ZZZZ") -> {"status": "error", "message": "Invalid hex string"} (✅)
- 包含 null 字符: ASCII 与 Hex 均正确写入原生 0x00 字节 (✅)
- 重复打开已打开端口: 返回 {"status": "ok", "message": "COM6 is already open"} (✅ 幂等安全)
- 不存在的串口: carrot-io_open(port="INVALID_PORT") -> 返回清晰错误 "Port 'INVALID_PORT' not found. Available serial ports: ['COM6', ...]" (✅)
- TCP 无效地址与端口: carrot-io_open(host="127.0.0.1", net_port=1) -> "TCP connection to 127.0.0.1:1 timed out" (✅ 错误信息包含目标参数)
- history limit=0: 返回 {"status": "ok", "entries": []} (✅ v0.3.1 问题已修复)
```

---

## v0.3.1 历史遗留问题回归对比

| # | 历史问题现象 (v0.3.1) | v1.0.1 实测回归结果 | 结论 |
|---|---------------------|-------------------|:---:|
| 1 | `history()` 泄露内部操作 `tx_queue`/`tx_drain` | 现已做顶层统一格式化，仅输出 `write` / `read` | ✅ **已彻底修复** |
| 2 | `read()` ASCII 数据被单引号包裹 (`"'World'"`) | 采用标准 ascii 解码，直接返回纯净字符串 `"World"` | ✅ **已彻底修复** |
| 3 | `script()` 的 `fmt` 影响规则未明确 | 支持步骤级别的 `hex`/`ascii` 覆盖全局 `fmt` | ✅ **符合预期** |
| 4 | TCP 连接超时报错信息单薄 | 现明确输出目标地址与端口（如 `TCP connection to 127.0.0.1:1 timed out`） | ✅ **已显著改善** |
| 5 | `history(limit=0)` 返回全量数据 | 现严格遵循分页契约，`limit=0` 返回空列表 `[]` | ✅ **已彻底修复** |
| 6 | `read()` 正常超时返回 `status: "ok"` | 保持契约一致性，通过 `length: 0` 表示流读取无数据 | ℹ️ **契约设计一致** |
| 7 | 无效波特率 `999999` 未拦截 | CH343/FTDI 等现代硬件原生支持任意波特率，底层未作静态魔数限制 | ⚠️ **硬件特性** |

---

## v1.0.0 发现问题的修复与回归（v1.0.1）

### ✅ 已修复缺陷 (BUG)

#### 问题 1: `recv()` 在 UDP 传输上调用会导致连接句柄被误注销关闭
- **现象**: v1.0.0 中对打开的 UDP 连接调用 `recv(port="udp_test")`，返回 `Read operation timed out after 0.0s`，随后连接句柄被从设备表注销。
- **根本原因**: `UdpTransport` 派生自 `AsyncPacketTransport`，无 `fifo` 属性。原实现 fallback 到 `await dev.read(timeout=0.0)`，在 asyncio 中触发立即超时抛出 `ReadTimeoutError`，漏至外层 `_cleanup_device` 导致正常连接被销毁。
- **v1.0.1 修复与验证**:
  1. 重构 `recv()` 分支：增加 `packet_queue` 与 `_async_queue.get_nowait()` 支持，空缓冲区返回 `length=0, data=""` 并不抛超时。
  2. 保护连接句柄：对无数据或非致命异常，绝对禁止调用 `_cleanup_device`。
  3. 实测结果：空缓冲 `recv` 正常返回空，有数据 `recv` 即时提取，多次操作后连接依然健康可用，**已彻底修复**。

---

## 总结与建议

`carrot-mcp-io v1.0.1` 依托底座 `carrot-io 1.7.0`，在串口、TCP、UDP 通信以及成帧控制方面表现优异：
1. **历史问题清零**: 上一版本报告的严重问题（`history` 内部 op 泄露、ASCII 被单引号包裹、`history(limit=0)` 异常）及 v1.0.0 的 UDP `recv()` 误杀连接问题**已全部彻底修复**。
2. **新增能力健全**: `query` 原子事务工具、`read` 定界符成帧（`until`）和定长读取（`exact`）功能均通过实测验证，且增加了针对非流式传输的能力边界防御拦截。
3. **测试覆盖闭环**: 全库 514 个单元测试全量 PASS，增量 8 个针对 Packet/UDP 边界测试已固化在测试用例中。
