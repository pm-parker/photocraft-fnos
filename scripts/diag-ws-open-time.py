#!/usr/bin/env python3
"""经 server.py 的 /ws（studio 协议 {"t":...,"ref":n}）直连测 open/render 耗时。
被测链路与原版 UI ?open= 走的引擎链路同源（engine.py -> photocraft-cli serve）。"""
import base64, json, os, socket, struct, sys, time

SOCK = "/vol1/@appcenter/photocraft/app.sock"
s = socket.socket(socket.AF_UNIX); s.settimeout(150)
s.connect(SOCK)
key = base64.b64encode(os.urandom(16)).decode()
s.sendall(("GET /app/photocraft/studio/ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
           "X-Trim-Userid: 1000\r\nX-Trim-Username: admin\r\n\r\n").encode())
buf = b""
while b"\r\n\r\n" not in buf:
    buf += s.recv(4096)
print("handshake:", buf.split(b"\r\n")[0].decode())

def send_json(o):
    data = (json.dumps(o) + "\n").encode()
    mask = os.urandom(4)
    hdr = b"\x81"
    n = len(data)
    if n < 126: hdr += bytes([0x80 | n])
    elif n < 65536: hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
    else: hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
    s.sendall(hdr + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))

def recv_msg(tmo=150):
    s.settimeout(tmo)
    h = s.recv(2)
    op = h[0] & 0x0F
    n = h[1] & 0x7F
    if n == 126: n = struct.unpack(">H", s.recv(2))[0]
    elif n == 127: n = struct.unpack(">Q", s.recv(8))[0]
    data = b""
    while len(data) < n:
        data += s.recv(n - len(data))
    if op == 1: return data.decode(errors="replace")
    return f"<binary {n} bytes>"

print("ready:", recv_msg(20)[:80])
t0 = time.time()
send_json({"t": "open", "path": "/vol1/1000/Photos/45.psd", "approveHighMemory": True, "ref": 1})
r = recv_msg()
print("open %.2fs: %.140s" % (time.time() - t0, r))
t0 = time.time()
send_json({"t": "render", "view": {"x": 0, "y": 0, "w": 900, "h": 700}, "scale": 0.5, "rev": -1, "ref": 2})
r2 = recv_msg()
print("render %.2fs: %d bytes" % (time.time() - t0, len(r2)))
