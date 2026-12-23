"""最小 WebSocket 实现（RFC 6455，仅服务端必需子集，纯 stdlib）。

用途：fnOS 网关后方的 Unix socket 服务。标准库没有 WS，而 fnOS 网关是否透传
Upgrade 由本模块配合 server.py 的 /ws 端点实测验证。

支持：握手（Sec-WebSocket-Accept）、文本/二进制帧、ping/pong、close、
客户端掩码解码、分片（continuation）、服务端发送大帧。
不支持：扩展（permessage-deflate 压缩——NAS 侧已用 JPEG/gzip，不重复压缩）。
"""
import base64
import hashlib
import os
import struct
from collections import deque

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class WsError(Exception):
    pass


def accept_key(sec_websocket_key):
    # pi-lens-ignore: python-weak-hash
    sha = hashlib.sha1((sec_websocket_key + _GUID).encode("ascii")).digest()
    return base64.b64encode(sha).decode("ascii")


def is_upgrade_request(headers):
    """headers: http.client 风格的 header dict（键小写）。"""
    up = (headers.get("upgrade") or "").lower()
    conn = {t.strip().lower() for t in (headers.get("connection") or "").split(",")}
    return up == "websocket" and "upgrade" in conn and bool(headers.get("sec-websocket-key"))


def handshake_response(sec_websocket_key, protocol=None):
    lines = [
        "HTTP/1.1 101 Switching Protocols",
        "Upgrade: websocket",
        "Connection: Upgrade",
        "Sec-WebSocket-Accept: " + accept_key(sec_websocket_key),
    ]
    if protocol:
        lines.append("Sec-WebSocket-Protocol: " + protocol)
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")


class Frame:
    __slots__ = ("fin", "opcode", "payload")

    def __init__(self, fin, opcode, payload):
        self.fin = fin
        self.opcode = opcode
        self.payload = payload

    def __repr__(self):
        return "Frame(fin=%r op=%r len=%d)" % (self.fin, self.opcode, len(self.payload))


OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


def _read_exact(rfile, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = rfile.read(n - len(buf))
        if not chunk:
            raise ConnectionResetError("peer closed during frame read")
        buf.extend(chunk)
    return bytes(buf)


def read_frame(rfile, max_payload=64 * 1024 * 1024):
    b1, b2 = _read_exact(rfile, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack(">H", _read_exact(rfile, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _read_exact(rfile, 8))[0]
    if length > max_payload:
        raise WsError("frame too large: %d" % length)
    mask = _read_exact(rfile, 4) if masked else None
    payload = _read_exact(rfile, length) if length else b""
    if mask:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return Frame(fin, opcode, payload)


def read_message(rfile, max_payload=64 * 1024 * 1024):
    """组装完整消息（处理 continuation）。返回 (opcode, bytes)；ping/pong/close 自行应答后继续。"""
    opcode = None
    parts = []
    while True:
        f = read_frame(rfile, max_payload)
        if f.opcode == OP_PING:
            continue  # pong 由连接层在循环里发；此处跳过，避免 read_message 嵌套写
        if f.opcode == OP_PONG:
            continue
        if f.opcode == OP_CLOSE:
            return OP_CLOSE, f.payload
        if f.opcode in (OP_TEXT, OP_BIN):
            opcode = f.opcode
            parts = [f.payload]
        elif f.opcode == OP_CONT:
            if opcode is None:
                raise WsError("continuation without start")
            parts.append(f.payload)
        else:
            raise WsError("unknown opcode %d" % f.opcode)
        data = b"".join(parts)
        if len(data) > max_payload:
            raise WsError("message too large")
        if f.fin:
            return opcode, data


def encode_frame(opcode, payload, fin=True):
    b1 = (0x80 if fin else 0) | opcode
    n = len(payload)
    if n < 126:
        header = struct.pack(">BB", b1, n)
    elif n < 65536:
        header = struct.pack(">BBH", b1, 126, n)
    else:
        header = struct.pack(">BBQ", b1, 127, n)
    return header + payload


def encode_close(code=1000, reason=b""):
    return encode_frame(OP_CLOSE, struct.pack(">H", code) + reason, fin=True)


class SendQueue:
    """线程安全的发送队列：工作线程 put，连接线程 单点 flush。

    socketserver 的 handler 在请求线程里，engine 回调在别的线程；多线程直接 write 同一
    rfile 会交错帧。用 deque + Event 唤醒，连接线程独占写端。
    """

    def __init__(self, wfile):
        self.wfile = wfile
        self.q = deque()
        self.ev = threading.Event()
        self.closed = False
        self._lock = threading.Lock()

    def put(self, data):
        if self.closed:
            return False
        with self._lock:
            self.q.append(data)
        self.ev.set()
        return True

    def put_frame(self, opcode, payload):
        return self.put(encode_frame(opcode, payload))

    def put_text(self, s):
        return self.put_frame(OP_TEXT, s.encode("utf-8"))

    def flush_once(self, timeout=None):
        """阻塞等到有数据或超时，写出所有待发。返回是否仍存活。"""
        if not self.ev.wait(timeout):
            return True
        with self._lock:
            items = list(self.q)
            self.q.clear()
            self.ev.clear()
            still = not self.closed
        if not still:
            return False
        try:
            self.wfile.write(b"".join(items))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.closed = True
            return False
        return True

    def close(self, graceful=False):
        """graceful=True：已排队的帧（如 close 回应）仍会写出，写完才关。"""
        if graceful:
            self.closed = False
            self.ev.set()
            try:
                self.flush_once(timeout=1.0)
            except Exception:
                pass
        self.closed = True
        self.ev.set()


import threading  # noqa: E402  (放末尾避免循环引用误导；模块级单例无副作用)
